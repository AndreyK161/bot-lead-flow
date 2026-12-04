import asyncio
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient
from apps.bot.backend.bitrix_client import BitrixApiError
from apps.planner.backend import api
from apps.planner.backend.leads import LeadWorkplace, plain
from apps.planner.backend.store import Store, DomainError


def lead(id="10", owner="110", stage="NEW", semantics="P"):
    return {"ID": id, "TITLE": f"Лид {id}", "NAME": "Иван", "ASSIGNED_BY_ID": owner,
            "STATUS_ID": stage, "STATUS_SEMANTIC_ID": semantics,
            "PHONE": [{"VALUE": "+79990000000"}]}


class LeadWorkplaceTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.settings = patch("apps.planner.backend.leads.get_settings", return_value=SimpleNamespace(
            bitrix_webhook_url="https://crm.example/rest/1/secret/"))
        self.settings.start()
        self.addCleanup(self.settings.stop)
        self.client = SimpleNamespace(_call=AsyncMock(), _call_payload=AsyncMock(),
                                      get_lead_statuses=AsyncMock(return_value=[
                                          {"STATUS_ID": "NEW", "NAME": "Не обработан", "SORT": "10"},
                                          {"STATUS_ID": "DONE", "NAME": "Качественный лид", "SEMANTICS": "S", "SORT": "20"}]))
        self.service = LeadWorkplace(self.client)

    async def test_pagination_filters_owner_and_working_status(self):
        self.client._call_payload.return_value = {"result": [lead(), lead("11", "999"),
            lead("12", semantics="S"), lead("13", stage="OTHER")], "next": 100, "total": 80}
        result = await self.service.listing(110, "NEW", 50)
        self.assertEqual([x["id"] for x in result["items"]], ["10"])
        self.assertEqual(result["next"], 100)
        self.assertEqual(result["total"], 80)
        method, params = self.client._call_payload.call_args.args
        self.assertEqual(method, "crm.lead.list")
        self.assertEqual(params["filter"], {"ASSIGNED_BY_ID": "110", "STATUS_SEMANTIC_ID": "P", "STATUS_ID": "NEW"})
        self.assertEqual(params["start"], 50)
        self.assertNotIn("secret", str(result))
        self.assertEqual(result["items"][0]["url"], "https://crm.example/crm/lead/details/10/")

    async def test_detail_denies_other_manager_before_loading_history(self):
        self.client._call.return_value = lead(owner="999")
        with self.assertRaises(DomainError) as error:
            await self.service.detail(110, 10)
        self.assertEqual(error.exception.status, 404)
        self.client._call_payload.assert_not_awaited()

    async def test_detail_tasks_ownership_binding_completed_and_comments(self):
        self.client._call.return_value = {**lead(), "COMMENTS": "<p>Описание</p>"}
        task = {"id": "4", "title": "Позвонить", "status": "2", "responsibleId": "110", "ufCrmTask": ["L_10"]}
        async def payload(method, params):
            if method == "tasks.task.list":
                self.assertEqual(params["filter"]["UF_CRM_TASK"], "L_10")
                return {"result": {"tasks": [task, {**task, "id": "5", "responsibleId": "999"},
                         {**task, "id": "6", "ufCrmTask": ["L_99"]}, {**task, "id": "7", "status": "5"}]}, "next": 50}
            self.assertEqual(params["filter"], {"ENTITY_ID": 10, "ENTITY_TYPE": "lead"})
            return {"result": [{"ID": "9", "COMMENT": "<b>01.12 Иван</b> — недозвон", "AUTHOR_ID": "110"}]}
        self.client._call_payload.side_effect = payload
        result = await self.service.detail(110, 10)
        self.assertEqual([x["id"] for x in result["tasks"]["items"]], ["4"])
        self.assertTrue(result["tasks"]["more"])
        self.assertEqual(result["comments"]["items"][0]["text"], "01.12 Иван — недозвон")
        self.assertEqual(result["description"], "Описание")

    async def test_task_permission_failure_is_not_an_empty_success(self):
        self.client._call.return_value = lead()
        async def payload(method, params):
            if method == "tasks.task.list":
                raise BitrixApiError("permission denied; secret")
            return {"result": []}
        self.client._call_payload.side_effect = payload
        result = await self.service.detail(110, 10)
        self.assertIn("error", result["tasks"])
        self.assertNotIn("error", result["comments"])
        self.assertNotIn("secret", str(result))

    async def test_search_is_forwarded_to_crm_with_owner_stage_and_pagination(self):
        self.client._call_payload.return_value = {"result": [], "total": 0}
        await self.service.listing(110, "NEW", 50, "  Заявка Иванова  ")
        params = self.client._call_payload.call_args.args[1]
        self.assertEqual(params["filter"]["%TITLE"], "Заявка Иванова")
        self.assertEqual(params["filter"]["ASSIGNED_BY_ID"], "110")
        self.assertEqual(params["filter"]["STATUS_ID"], "NEW")
        self.assertEqual(params["start"], 50)
        await self.service.listing(110, None, 0, "   ")
        self.assertNotIn("%TITLE", self.client._call_payload.call_args.args[1]["filter"])

    async def test_empty_last_page_and_actual_stage_names(self):
        self.client._call_payload.return_value = {"result": [], "total": 0}
        result = await self.service.listing(110, None, 0)
        self.assertIsNone(result["next"])
        self.assertEqual(result["items"], [])
        self.assertEqual(result["stages"][0]["name"], "Не обработан")

    def test_comment_text_is_never_html(self):
        self.assertEqual(plain("<p>[b]Текст[/b]<br>Продолжение</p>"), "Текст\nПродолжение")


class LeadWorkplaceApiTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        previous = api.store
        api.store = Store(Path(self.tmp.name) / "planner.sqlite3")
        api.store.initialize()
        self.addCleanup(lambda: setattr(api, "store", previous))
        self.addCleanup(self.tmp.cleanup)
        self.client = TestClient(api.create_app())
        self.addCleanup(self.client.close)
        self.headers = {"Authorization": "tgweb token"}
        for name, value in [
            ("get_settings", SimpleNamespace(telegram_bot_token="secret")),
            ("validate_web_session", 7939114214),
            ("access_registry.authorized_identity", {"role": "manager", "bitrix_user_id": "110"}),
        ]:
            p = patch(f"apps.planner.backend.api.{name}", return_value=value)
            p.start(); self.addCleanup(p.stop)
        self.workplace = SimpleNamespace(listing=AsyncMock(return_value={"items": [], "next": None, "total": 0, "stages": []}),
                                         detail=AsyncMock(return_value={"lead": {"id": "10"}}))
        p = patch("apps.planner.backend.api.LeadWorkplace", return_value=self.workplace)
        p.start(); self.addCleanup(p.stop)

    def test_authenticated_manager_uses_server_bitrix_identity(self):
        response = self.client.get("/api/leads?stage=NEW&start=50", headers=self.headers)
        self.assertEqual(response.status_code, 200)
        self.workplace.listing.assert_awaited_once_with(110, "NEW", 50, "")

    def test_search_endpoint_trims_query_and_limits_length(self):
        response = self.client.get("/api/leads", params={"q": "  Иванов  ", "stage": "NEW", "start": 50}, headers=self.headers)
        self.assertEqual(response.status_code, 200)
        self.workplace.listing.assert_awaited_once_with(110, "NEW", 50, "Иванов")
        self.assertEqual(self.client.get("/api/leads", params={"q": "x" * 201}, headers=self.headers).status_code, 422)

    def test_cannot_read_other_employees_leads(self):
        with api.store.connection() as conn:
            other = conn.execute("SELECT id FROM employees WHERE bitrix_id=50").fetchone()[0]
        response = self.client.get(f"/api/leads?employee_id={other}", headers=self.headers)
        self.assertEqual(response.status_code, 403)
        response = self.client.get(f"/api/leads/10?employee_id={other}", headers=self.headers)
        self.assertEqual(response.status_code, 403)
        self.workplace.listing.assert_not_awaited()
        self.workplace.detail.assert_not_awaited()

    def test_unauthenticated_and_invalid_inputs(self):
        self.assertEqual(self.client.get("/api/leads").status_code, 401)
        self.assertEqual(self.client.get("/api/leads?start=-1", headers=self.headers).status_code, 422)
        self.assertEqual(self.client.get("/api/leads/0", headers=self.headers).status_code, 404)
        self.assertEqual(self.client.post("/api/leads/10", headers=self.headers, json={}).status_code, 405)

    def test_crm_failure_does_not_expose_webhook(self):
        self.workplace.listing.side_effect = BitrixApiError("https://crm.example/rest/secret/")
        response = self.client.get("/api/leads", headers=self.headers)
        self.assertEqual(response.status_code, 503)
        self.assertNotIn("secret", response.text)

    def test_unbound_manager_fails_before_crm_request(self):
        with api.store.connection(True) as conn:
            conn.execute("UPDATE employees SET bitrix_id=NULL WHERE telegram_id=?", (7939114214,))
        # Registry rejects a changed binding before the endpoint reaches CRM.
        self.assertEqual(self.client.get("/api/leads", headers=self.headers).status_code, 403)
        self.workplace.listing.assert_not_awaited()


    def test_create_workplace_queue_uses_verified_identity(self):
        from datetime import date
        with patch("apps.planner.backend.api.dialer.create_session", AsyncMock(return_value={"ok": True})) as create:
            response = self.client.post("/api/leads/dialer/sessions", headers=self.headers,
                json={"lead_ids": [10, 11], "auto_advance": False})
        self.assertEqual(response.status_code, 201)
        args = create.call_args.kwargs
        self.assertEqual(args["bitrix_user_id"], "110")
        self.assertEqual(args["lead_ids"], ["10", "11"])
        self.assertFalse(args["auto_advance"])
        for body in ({"lead_ids": []}, {"lead_ids": [0]}, {"lead_ids": [10], "employee_id": 999}):
            self.assertEqual(self.client.post("/api/leads/dialer/sessions", headers=self.headers, json=body).status_code, 422)

    def test_result_comment_is_forwarded_to_durable_dialer(self):
        with patch("apps.planner.backend.api.dialer.resolve", AsyncMock(return_value={"ok": True})) as resolve:
            response = self.client.post("/api/dialer/sessions/test-session/result", headers=self.headers,
                json={"item_id": 1, "result": "answered", "comment": "  Позвонить завтра  "})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(resolve.call_args.kwargs["note"], "Позвонить завтра")

    def test_dialer_config_reports_missing_settings_without_secrets(self):
        from apps.bot.backend.dialer import DialerError
        with patch("apps.planner.backend.api.dialer._dialer_config", side_effect=DialerError("Телефония не настроена", 503)):
            response = self.client.get("/api/leads/dialer/config", headers=self.headers)
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.json()["available"])


    def test_deals_endpoint_uses_verified_identity_and_denies_another_employee(self):
        with patch("apps.planner.backend.api.DealWorkplace", return_value=self.workplace):
            response = self.client.get("/api/deals?q=Продажа&stage=NEW&start=50", headers=self.headers)
            self.assertEqual(response.status_code, 200)
            self.workplace.listing.assert_awaited_once_with(110, "NEW", 50, "Продажа")
            with api.store.connection() as conn:
                other = conn.execute("SELECT id FROM employees WHERE bitrix_id=50").fetchone()[0]
            self.assertEqual(self.client.get(f"/api/deals/77?employee_id={other}", headers=self.headers).status_code, 403)
            self.workplace.detail.assert_not_awaited()

    def test_deal_queue_category_is_server_controlled(self):
        settings = SimpleNamespace(telegram_bot_token="secret", track_deal_category_id="0")
        with patch("apps.planner.backend.api.get_settings", return_value=settings), patch("apps.planner.backend.api.dialer.create_session", AsyncMock(return_value={"ok": True})) as create:
            response = self.client.post("/api/dialer/workplace/sessions", headers=self.headers, json={"entity_type": "deal", "entity_ids": [77]})
            self.assertEqual(response.status_code, 201)
            self.assertEqual(create.call_args.kwargs["category_id"], "0")
            self.assertEqual(create.call_args.kwargs["entity_ids"], ["77"])
            self.assertEqual(create.call_args.kwargs["bitrix_user_id"], "110")
            self.assertEqual(self.client.post("/api/dialer/workplace/sessions", headers=self.headers, json={"entity_type": "deal", "entity_ids": [77], "category_id": "2"}).status_code, 422)


    def test_stage_endpoints_use_verified_manager_and_validate_body(self):
        self.workplace.move_stage = AsyncMock(return_value={"record": {}, "changed": True})
        for endpoint, factory in (("leads", "LeadWorkplace"), ("deals", "DealWorkplace")):
            with patch(f"apps.planner.backend.api.{factory}", return_value=self.workplace):
                result = self.client.post(f"/api/{endpoint}/42/stage", headers=self.headers,
                    json={"stage_id": "MISSED", "expected_stage_id": "NEW"})
                self.assertEqual(result.status_code, 200)
        self.assertEqual(self.workplace.move_stage.call_args.args, (110, 42, "MISSED", "NEW", ""))
        for body in ({"stage_id": "MISSED"}, {"stage_id": "MISSED", "expected_stage_id": "NEW", "ASSIGNED_BY_ID": 999}):
            self.assertEqual(self.client.post("/api/leads/42/stage", headers=self.headers, json=body).status_code, 422)
        self.assertEqual(self.client.post("/api/leads/42/stage", json={"stage_id": "MISSED", "expected_stage_id": "NEW"}).status_code, 401)


    def test_qualification_check_is_read_only_and_uses_verified_identity(self):
        self.workplace.qualification = AsyncMock(return_value={"state": "waiting", "deals": [], "message": "Ожидаем"})
        response = self.client.get("/api/leads/42/qualification", headers=self.headers)
        self.assertEqual(response.status_code, 200)
        self.workplace.qualification.assert_awaited_once_with(110, 42)
        self.assertEqual(self.client.get("/api/leads/42/qualification").status_code, 401)
        self.assertEqual(self.client.get("/api/leads/0/qualification", headers=self.headers).status_code, 404)

    def test_qualification_fields_reach_stage_service_without_a_client_supplied_manager(self):
        self.workplace.move_stage = AsyncMock(return_value={"record": {}, "changed": True})
        fields = {"name": "Анна", "phone": "+79990000000"}
        response = self.client.post("/api/leads/42/stage", headers=self.headers,
            json={"stage_id": "QUALIFIED", "expected_stage_id": "NEW", "qualification": fields})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.workplace.move_stage.call_args.kwargs, {"qualification": fields})
        self.assertEqual(self.workplace.move_stage.call_args.args[0], 110)
        self.assertEqual(self.client.post("/api/leads/42/stage", headers=self.headers,
            json={"stage_id": "QUALIFIED", "expected_stage_id": "NEW", "qualification": {**fields, "manager_id": 999}}).status_code, 422)
