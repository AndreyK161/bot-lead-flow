import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from apps.planner.backend.leads import LeadWorkplace
from apps.planner.backend.store import DomainError


class LeadQualificationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        settings = SimpleNamespace(bitrix_webhook_url="https://crm.example/rest/1/secret/", track_deal_category_id="0", planner_crm_stage_validation_confirmed=True)
        p = patch("apps.planner.backend.leads.get_settings", return_value=settings)
        p.start(); self.addCleanup(p.stop)
        self.stages = [{"STATUS_ID": "NEW", "NAME": "Не обработан"},
                       {"STATUS_ID": "CUSTOM_42", "NAME": "Качественный лид"},
                       {"STATUS_ID": "CONVERTED", "NAME": "Сконвертирован", "SEMANTICS": "S"}]
        self.client = SimpleNamespace(_call=AsyncMock(), update_lead=AsyncMock(),
            get_lead_statuses=AsyncMock(return_value=self.stages), get_deals_by_lead_ids=AsyncMock(return_value=[]))
        self.service = LeadWorkplace(self.client)

    def row(self, stage="CUSTOM_42", **fields):
        return {"ID": "42", "TITLE": "Лид", "NAME": "Иван", "PHONE": [{"VALUE": "+79990000000", "VALUE_TYPE": "WORK"}], "ASSIGNED_BY_ID": "110", "STATUS_ID": stage,
                "STATUS_SEMANTIC_ID": "S" if stage == "CONVERTED" else "P", **fields}

    async def test_real_named_stage_is_used_and_only_the_lead_is_updated(self):
        self.client._call.side_effect = [self.row("NEW"), self.row("NEW"), self.row()]
        value = await self.service.move_stage(110, 42, "CUSTOM_42", "NEW")
        self.assertTrue(value["record"]["qualified"])
        self.client.update_lead.assert_awaited_once_with(42, {"STATUS_ID": "CUSTOM_42", "NAME": "Иван", "PHONE": [{"VALUE": "+79990000000", "VALUE_TYPE": "WORK"}], "UF_CRM_1769504290": "110"})
        self.client.get_deals_by_lead_ids.assert_not_awaited()
        self.assertTrue((await self.service.stages())[1]["qualifies_lead"])

    async def test_fast_robot_conversion_counts_as_confirmed_qualification(self):
        self.client._call.side_effect = [self.row("NEW"), self.row("NEW"), self.row("CONVERTED")]
        value = await self.service.move_stage(110, 42, "CUSTOM_42", "NEW")
        self.assertTrue(value["changed"])
        self.assertTrue(value["record"]["qualified"])
        self.assertEqual(value["record"]["stage_id"], "CONVERTED")
        self.client.update_lead.assert_awaited_once()

    async def test_retry_after_conversion_never_moves_lead_back_or_restarts_robots(self):
        self.client._call.return_value = self.row("CONVERTED")
        result = await self.service.move_stage(110, 42, "CUSTOM_42", "NEW")
        self.assertFalse(result["changed"])
        self.assertTrue(result["record"]["qualified"])
        self.client.update_lead.assert_not_awaited()

    async def test_waits_until_a_related_deal_exists_and_never_creates_one(self):
        self.client._call.return_value = self.row()
        result = await self.service.qualification(110, 42)
        self.assertEqual(result["state"], "waiting")
        self.assertEqual(result["deals"], [])
        self.client.get_deals_by_lead_ids.assert_awaited_once_with(["42"], category_id="0")
        self.client.update_lead.assert_not_awaited()
        self.client._call.assert_awaited_once_with("crm.lead.get", {"id": 42})

    async def test_only_own_explicitly_linked_sales_deals_are_returned(self):
        self.client._call.return_value = self.row("CONVERTED")
        valid = {"ID": "77", "TITLE": "Продажа", "LEAD_ID": "42", "CATEGORY_ID": "0", "ASSIGNED_BY_ID": "110"}
        self.client.get_deals_by_lead_ids.return_value = [valid, {**valid, "ID": "78", "ASSIGNED_BY_ID": "999"},
            {**valid, "ID": "79", "CATEGORY_ID": "2"}, {**valid, "ID": "80", "LEAD_ID": "99"}]
        result = await self.service.qualification(110, 42)
        self.assertEqual(result["state"], "ready")
        self.assertEqual(result["deals"], [{"id": "77", "title": "Продажа", "url": "https://crm.example/crm/deal/details/77/"}])

    async def test_foreign_and_unqualified_leads_do_not_expose_deals(self):
        self.client._call.return_value = self.row(ASSIGNED_BY_ID="999")
        with self.assertRaises(DomainError) as error:
            await self.service.qualification(110, 42)
        self.assertEqual(error.exception.status, 404)
        self.client._call.return_value = self.row("NEW")
        self.assertEqual((await self.service.qualification(110, 42))["state"], "not_qualified")
        self.client.get_deals_by_lead_ids.assert_not_awaited()

    async def test_qualification_saves_fields_and_owner_together_preserving_other_phones(self):
        phones = [{"ID": "8", "VALUE": "+79990000000", "VALUE_TYPE": "MOBILE"},
                  {"ID": "9", "VALUE": "+78880000000", "VALUE_TYPE": "WORK"}]
        self.client._call.side_effect = [self.row("NEW", PHONE=phones), self.row("NEW", PHONE=phones), self.row()]
        await self.service.move_stage(110, 42, "CUSTOM_42", "NEW", qualification={"name": " Анна ", "phone": "+7 (999) 123-45-67"})
        self.client.update_lead.assert_awaited_once_with(42, {"STATUS_ID": "CUSTOM_42", "NAME": "Анна",
            "PHONE": [{"ID": "8", "VALUE": "+7 (999) 123-45-67", "VALUE_TYPE": "MOBILE"}, phones[1]], "UF_CRM_1769504290": "110"})
        self.assertEqual(phones[0]["VALUE"], "+79990000000")

    async def test_missing_and_invalid_fields_never_change_stage(self):
        self.client._call.return_value = self.row("NEW", NAME="", PHONE=[])
        for fields in (None, {"name": " ", "phone": "+79990000000"}, {"name": "Иван", "phone": "+7"},
                       {"name": "Иван", "phone": "call79990000000"}):
            with self.assertRaises(DomainError) as error:
                await self.service.move_stage(110, 42, "CUSTOM_42", "NEW", qualification=fields)
            self.assertEqual(error.exception.status, 422)
        self.client.update_lead.assert_not_awaited()

    async def test_empty_lead_can_be_completed_without_creating_a_deal(self):
        self.client._call.side_effect = [self.row("NEW", NAME="", PHONE=[]), self.row("NEW", NAME="", PHONE=[]), self.row()]
        await self.service.move_stage(110, 42, "CUSTOM_42", "NEW", qualification={"name": "Иван", "phone": "+79990000000"})
        self.assertEqual(self.client.update_lead.call_args.args[1]["PHONE"], [{"VALUE": "+79990000000", "VALUE_TYPE": "WORK"}])
        self.client.get_deals_by_lead_ids.assert_not_awaited()

    async def test_qualification_fields_rejected_for_other_stages(self):
        self.client._call.return_value = self.row()
        with self.assertRaises(DomainError):
            await self.service.move_stage(110, 42, "NEW", "CUSTOM_42", qualification={"name": "Иван", "phone": "+79990000000"})
        self.client.update_lead.assert_not_awaited()

    async def test_request_cannot_supply_a_different_deal_manager(self):
        from pydantic import ValidationError
        from apps.planner.backend.models import StageChangeInput
        with self.assertRaises(ValidationError):
            StageChangeInput(stage_id="CUSTOM_42", expected_stage_id="NEW", qualification={"name": "Иван", "phone": "+79990000000", "UF_CRM_1769504290": "999"})

    async def test_handoff_can_be_enabled_without_unlocking_other_stage_changes(self):
        settings=SimpleNamespace(bitrix_webhook_url="https://crm.example/rest/1/secret/",
            track_deal_category_id="0", planner_crm_stage_validation_confirmed=False,
            planner_lead_qualification_enabled=True)
        with patch("apps.planner.backend.leads.get_settings",return_value=settings):
            self.client._call.side_effect=[self.row("NEW"),self.row("NEW"),self.row()]
            result=await self.service.move_stage(110,42,"CUSTOM_42","NEW",qualification={"name":"Иван","phone":"+79990000000"})
            self.assertTrue(result["record"]["qualified"])
            self.client._call.side_effect=None
            self.client._call.return_value=self.row()
            with self.assertRaises(DomainError) as error:
                await self.service.move_stage(110,42,"NEW","CUSTOM_42")
            self.assertEqual(error.exception.status,409)
            self.assertEqual(self.client.update_lead.await_count,1)
            detail=await self.service.detail(110,42)
            self.assertTrue(detail["qualification_enabled"])
            self.assertFalse(detail["stage_editing_enabled"])

    async def test_handoff_disabled_until_explicitly_enabled(self):
        self.client._call.return_value=self.row("NEW")
        with patch("apps.planner.backend.leads.get_settings",return_value=SimpleNamespace(
            bitrix_webhook_url="https://crm.example/rest/1/secret/", planner_crm_stage_validation_confirmed=False)):
            with self.assertRaises(DomainError) as error:
                await self.service.move_stage(110,42,"CUSTOM_42","NEW",qualification={"name":"Иван","phone":"+79990000000"})
        self.assertEqual(error.exception.status,409)
        self.client.update_lead.assert_not_awaited()

    async def test_ambiguous_quality_stages_do_not_start_robots(self):
        self.client.get_lead_statuses.return_value=self.stages+[{"STATUS_ID":"OTHER_QUALIFIED","NAME":"  Качественный   лид  "}]
        self.client._call.return_value=self.row("NEW")
        with self.assertRaises(DomainError) as error:
            await self.service.move_stage(110,42,"CUSTOM_42","NEW",qualification={"name":"Иван","phone":"+79990000000"})
        self.assertEqual(error.exception.status,409)
        self.client.update_lead.assert_not_awaited()

    async def test_reassigned_lead_cannot_be_handed_off_from_stale_card(self):
        self.client._call.side_effect=[self.row("NEW"),self.row("NEW",ASSIGNED_BY_ID="999")]
        with self.assertRaises(DomainError):
            await self.service.move_stage(110,42,"CUSTOM_42","NEW",qualification={"name":"Иван","phone":"+79990000000"})
        self.client.update_lead.assert_not_awaited()

    async def test_full_stage_changes_still_work_without_qualification_fields(self):
        from apps.planner.backend.leads import DealWorkplace
        names=['Недозвон','Неудобно говорить','Маленький долг/не подходит по ситуации',
            'Работает с другой компанией','Приоритет','Думает','Возражение','Ушли в игнор',
            'Возврат на первую линию','Ждём паспорт','Договор составлен, ждём подписания','Прогрев']
        choices=[{'STATUS_ID':'NEW','NAME':'Не обработан'}]+[
            {'STATUS_ID':f'STAGE_{i}','NAME':name} for i,name in enumerate(names)]
        self.client.get_lead_statuses.return_value=choices
        self.client.get_deal_stages=AsyncMock(return_value=choices)
        self.client.update_deal=AsyncMock()
        for service in (self.service,DealWorkplace(self.client)):
            for stage in choices[1:]:
                with self.subTest(kind=service.entity_type,stage=stage['NAME']):
                    current=self.row('NEW',CATEGORY_ID='0',STAGE_ID='NEW',CONTACT_ID='0')
                    field=service.stage_field()
                    updated={**current,field:stage['STATUS_ID']}
                    self.client._call.side_effect=[current,current,updated]
                    result=await service.move_stage(110,42,stage['STATUS_ID'],'NEW')
                    self.assertTrue(result['changed'])
                    self.assertEqual(result['record']['stage_id'],stage['STATUS_ID'])
                    writer=self.client.update_lead if service.entity_type=='lead' else self.client.update_deal
                    self.assertEqual(writer.call_args.args,(42,{field:stage['STATUS_ID']}))
