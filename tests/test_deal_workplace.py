import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from apps.planner.backend.leads import DealWorkplace
from apps.planner.backend.store import DomainError


def deal(id="77", **fields):
    return {"ID": id, "TITLE": f"Продажа #{id}", "ASSIGNED_BY_ID": "110", "CATEGORY_ID": "0",
            "STAGE_ID": "NEW", "STAGE_SEMANTIC_ID": "P", "CONTACT_ID": "9",
            "OPPORTUNITY": "100000.50", "CURRENCY_ID": "RUB", **fields}


class DealWorkplaceTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        p = patch("apps.planner.backend.leads.get_settings", return_value=SimpleNamespace(
            bitrix_webhook_url="https://crm.example/rest/1/secret/", track_deal_category_id="0"))
        p.start(); self.addCleanup(p.stop)
        self.client = SimpleNamespace(_call=AsyncMock(), _call_payload=AsyncMock(), get_contact=AsyncMock(),
            get_contacts_full_by_ids=AsyncMock(return_value=[{"ID": "9", "NAME": "Иван", "PHONE": [{"VALUE": "+79991234567"}]}]),
            get_deal_stages=AsyncMock(return_value=[{"STATUS_ID": "NEW", "NAME": "Приоритет", "SORT": "10"}]))
        self.service = DealWorkplace(self.client)

    async def test_list_filters_owner_pipeline_semantics_and_joins_contacts(self):
        self.client._call_payload.return_value = {"result": [deal(), deal("78", ASSIGNED_BY_ID="999"),
            deal("79", CATEGORY_ID="2"), deal("80", STAGE_SEMANTIC_ID="S")], "total": 51, "next": 50}
        result = await self.service.listing(110, "NEW", 0, " Продажа ")
        self.assertEqual([x["id"] for x in result["items"]], ["77"])
        item = result["items"][0]
        self.assertEqual(item["name"], "Иван")
        self.assertEqual(item["phones"], ["+79991234567"])
        self.assertEqual(item["stage_name"], "Приоритет")
        self.assertEqual(item["amount"], "100000.50")
        self.assertEqual(item["url"], "https://crm.example/crm/deal/details/77/")
        self.assertNotIn("secret", str(result))
        self.assertEqual(result["next"], 50)
        method, params = self.client._call_payload.call_args.args
        self.assertEqual(method, "crm.deal.list")
        self.assertEqual(params["filter"], {"ASSIGNED_BY_ID": "110", "CATEGORY_ID": "0", "STAGE_SEMANTIC_ID": "P", "STAGE_ID": "NEW", "%TITLE": "Продажа"})

    async def test_foreign_or_other_pipeline_detail_does_not_read_contacts_or_history(self):
        for fields in ({"ASSIGNED_BY_ID": "999"}, {"CATEGORY_ID": "2"}):
            self.client._call.return_value = deal(**fields)
            with self.assertRaises(DomainError) as error:
                await self.service.detail(110, 77)
            self.assertEqual(error.exception.status, 404)
        self.client.get_contact.assert_not_awaited()
        self.client._call_payload.assert_not_awaited()

    async def test_detail_uses_deal_bindings_and_timeline(self):
        self.client._call.return_value = {**deal(), "COMMENTS": "<p>Договор на подготовке</p>"}
        self.client.get_contact.return_value = {"ID": "9", "NAME": "Иван", "EMAIL": [{"VALUE": "test@example.invalid"}]}
        async def payload(method, params):
            if method == "tasks.task.list":
                self.assertEqual(params["filter"]["UF_CRM_TASK"], "D_77")
                return {"result": {"tasks": [{"id": "4", "title": "Позвонить", "status": "2", "responsibleId": "110", "ufCrmTask": ["D_77"]},
                    {"id": "5", "title": "Задача лида", "status": "2", "responsibleId": "110", "ufCrmTask": ["L_77"]}]}}
            self.assertEqual(params["filter"], {"ENTITY_ID": 77, "ENTITY_TYPE": "deal"})
            return {"result": [{"ID": "1", "COMMENT": "Думает"}]}
        self.client._call_payload.side_effect = payload
        result = await self.service.detail(110, 77)
        self.assertEqual(result["deal"]["emails"], ["test@example.invalid"])
        self.assertEqual([x["id"] for x in result["tasks"]["items"]], ["4"])
        self.assertEqual(result["description"], "Договор на подготовке")
        self.assertEqual(result["comments"]["items"][0]["text"], "Думает")

    async def test_missing_contact_is_visible_without_an_invalid_contact_request(self):
        self.client._call_payload.return_value = {"result": [deal(CONTACT_ID="0")], "total": 1}
        result = await self.service.listing(110, None, 50)
        self.assertEqual(result["items"][0]["phones"], [])
        self.client.get_contacts_full_by_ids.assert_not_awaited()
        self.assertEqual(self.client._call_payload.call_args.args[1]["start"], 50)
