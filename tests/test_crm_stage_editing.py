import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from apps.bot.backend.bitrix_client import BitrixApiError, BitrixTransportError
from apps.planner.backend.leads import LeadWorkplace, DealWorkplace
from apps.planner.backend.store import DomainError


class StageEditingTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.settings = SimpleNamespace(bitrix_webhook_url="https://crm.example/rest/1/webhook-secret/", track_deal_category_id="0", planner_crm_stage_validation_confirmed=True)
        p = patch("apps.planner.backend.leads.get_settings", return_value=self.settings)
        p.start(); self.addCleanup(p.stop)
        self.stages = [{"STATUS_ID": "NEW", "NAME": "Не обработан"}, {"STATUS_ID": "MISSED", "NAME": "Недозвон"}, {"STATUS_ID": "DONE", "NAME": "Качественный лид", "SEMANTICS": "S"}]
        self.client = SimpleNamespace(_call=AsyncMock(), update_lead=AsyncMock(), update_deal=AsyncMock(), get_contact=AsyncMock(), get_lead_statuses=AsyncMock(return_value=self.stages), get_deal_stages=AsyncMock(return_value=self.stages))

    def row(self, kind, stage="NEW", **extra):
        return {"ID": "42", "TITLE": "Клиент", "NAME": "Иван", "PHONE": [{"VALUE": "+79990000000"}], "ASSIGNED_BY_ID": "110", "CATEGORY_ID": "0", "CONTACT_ID": "0", "STATUS_ID": stage, "STAGE_ID": stage, "DATE_MODIFY": "2026-12-02T10:00:00+03:00", **extra}

    async def test_updates_only_stage_field_and_confirms_actual_state_for_both_types(self):
        for kind, factory, field in (("lead", LeadWorkplace, "STATUS_ID"), ("deal", DealWorkplace, "STAGE_ID")):
            self.client._call.side_effect = [self.row(kind), self.row(kind), self.row(kind, "MISSED")]
            result = await factory(self.client).move_stage(110, 42, "MISSED", "NEW", "2026-12-02T10:00:00+03:00")
            self.assertTrue(result["changed"])
            self.assertEqual(result["record"]["stage_name"], "Недозвон")
            getattr(self.client, "update_" + kind).assert_awaited_once_with(42, {field: "MISSED"})

    async def test_foreign_clients_and_other_deal_pipeline_cannot_be_modified(self):
        for factory, fields in ((LeadWorkplace, {"ASSIGNED_BY_ID": "999"}), (DealWorkplace, {"CATEGORY_ID": "2"})):
            self.client._call.side_effect = None
            self.client._call.return_value = self.row("lead", **fields)
            with self.assertRaises(DomainError) as error:
                await factory(self.client).move_stage(110, 42, "MISSED", "NEW")
            self.assertEqual(error.exception.status, 404)
        self.client.update_lead.assert_not_awaited(); self.client.update_deal.assert_not_awaited()

    async def test_stale_stage_and_revision_are_rejected_before_writing(self):
        for row in (self.row("lead", "DONE"), self.row("lead", DATE_MODIFY="2026-12-02T11:00:00+03:00")):
            self.client._call.side_effect = [self.row("lead"), row]
            with self.assertRaises(DomainError) as error:
                await LeadWorkplace(self.client).move_stage(110, 42, "MISSED", "NEW", "2026-12-02T10:00:00+03:00")
            self.assertEqual(error.exception.status, 409)
        self.client.update_lead.assert_not_awaited()

    async def test_noop_retry_does_not_run_robots_again(self):
        self.client._call.return_value = self.row("lead", "MISSED")
        result = await LeadWorkplace(self.client).move_stage(110, 42, "MISSED", "NEW")
        self.assertFalse(result["changed"])
        self.client.update_lead.assert_not_awaited()

    async def test_disabled_gate_and_unknown_stage_do_not_write(self):
        self.client._call.return_value = self.row("lead")
        self.settings.planner_crm_stage_validation_confirmed = False
        for stage, status in (("MISSED", 409), ("OTHER_PIPELINE", 422)):
            with self.assertRaises(DomainError) as error:
                await LeadWorkplace(self.client).move_stage(110, 42, stage, "NEW")
            self.assertEqual(error.exception.status, status)
        self.client.update_lead.assert_not_awaited()

    async def test_required_field_error_is_reported_without_webhook_credentials(self):
        self.client._call.return_value = self.row("lead")
        self.client.update_lead.side_effect = BitrixApiError("crm.lead.update: REQUIRED_FIELD — Заполните сумму https://crm.example/rest/1/webhook-secret/ auth=webhook-secret")
        with self.assertRaises(DomainError) as error:
            await LeadWorkplace(self.client).move_stage(110, 42, "DONE", "NEW")
        self.assertEqual(error.exception.status, 422)
        self.assertIn("Заполните сумму", error.exception.message)
        self.assertNotIn("webhook-secret", error.exception.message)
        self.assertNotIn("https://", error.exception.message)

    async def test_transport_timeout_is_ambiguous_and_does_not_retry_write(self):
        self.client._call.return_value = self.row("lead")
        self.client.update_lead.side_effect = BitrixTransportError("timeout")
        with self.assertRaises(DomainError) as error:
            await LeadWorkplace(self.client).move_stage(110, 42, "MISSED", "NEW")
        self.assertEqual(error.exception.status, 503)
        self.assertIn("могло сохраниться", error.exception.message)
        self.client.update_lead.assert_awaited_once()

    async def test_http_success_without_actual_transition_is_not_success(self):
        self.client._call.return_value = self.row("lead")
        with self.assertRaises(DomainError) as error:
            await LeadWorkplace(self.client).move_stage(110, 42, "MISSED", "NEW")
        self.assertEqual(error.exception.status, 409)
        self.client.update_lead.assert_awaited_once()

    async def test_concurrent_repeated_transition_performs_one_write(self):
        import asyncio
        row = self.row("lead")
        async def read(*args): return dict(row)
        async def update(id, fields):
            await asyncio.sleep(0)
            row.update(fields)
        self.client._call.side_effect = read
        self.client.update_lead.side_effect = update
        service = LeadWorkplace(self.client)
        results = await asyncio.gather(service.move_stage(110, 42, "MISSED", "NEW"), service.move_stage(110, 42, "MISSED", "NEW"))
        self.assertEqual(sum(result["changed"] for result in results), 1)
        self.client.update_lead.assert_awaited_once()
