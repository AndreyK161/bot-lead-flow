"""CRM workplace. Stage changes are confirmed by a fresh read from Bitrix."""
from __future__ import annotations

import asyncio
import re
from weakref import WeakValueDictionary
from html import unescape
from html.parser import HTMLParser
from urllib.parse import urlsplit

from apps.bot.backend.bitrix_client import BitrixClient, BitrixApiError, BitrixTransportError
from apps.bot.backend.config import get_settings
from .store import DomainError

_stage_locks: WeakValueDictionary = WeakValueDictionary()

FIELDS = ["ID", "TITLE", "NAME", "LAST_NAME", "SECOND_NAME", "PHONE", "EMAIL",
          "ASSIGNED_BY_ID", "STATUS_ID", "STATUS_SEMANTIC_ID", "SOURCE_ID",
          "SOURCE_DESCRIPTION", "DATE_CREATE", "DATE_MODIFY"]


class _Text(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts = []

    def handle_data(self, data):
        self.parts.append(data)

    def handle_starttag(self, tag, attrs):
        if tag in {"br", "p", "div", "li"}:
            self.parts.append("\n")


def plain(value) -> str:
    parser = _Text()
    parser.feed(str(value or ""))
    return re.sub(r"\[/?(?:b|i|u|s|url|quote|size|color)(?:=[^\]]*)?\]", "",
                  unescape("".join(parser.parts)), flags=re.I).strip()


def qualification_stage(name: str) -> bool:
    return " ".join(str(name).split()).casefold() == "качественный лид"


def _get(item, upper, camel):
    return item.get(upper, item.get(camel))


class LeadWorkplace:
    entity_type = "lead"
    binding_prefix = "L"

    def __init__(self, client=None):
        self.client = client or BitrixClient()
        parsed = urlsplit(get_settings().bitrix_webhook_url)
        # Never pass the webhook path or its credentials to the browser.
        if parsed.scheme not in {"https", "http"} or not parsed.hostname or parsed.username:
            raise BitrixApiError("Invalid CRM portal address")
        self.portal = f"{parsed.scheme}://{parsed.netloc}"

    async def stages(self):
        rows = await self.client.get_lead_statuses()
        return [{"id": str(row["STATUS_ID"]), "name": str(row["NAME"]),
                 "semantics": str(row.get("SEMANTICS") or "P"), "qualifies_lead": qualification_stage(row["NAME"])}
                for row in sorted(rows, key=lambda row: int(row.get("SORT") or 0))]

    def lead(self, row, stages):
        stage_id = str(row.get("STATUS_ID") or "")
        names = {stage["id"]: stage["name"] for stage in stages}
        semantics = str(row.get("STATUS_SEMANTIC_ID" if self.entity_type == "lead" else "STAGE_SEMANTIC_ID")
                        or next((stage["semantics"] for stage in stages if stage["id"] == stage_id), "P"))
        qualified = self.entity_type == "lead" and (qualification_stage(names.get(stage_id, "")) or semantics == "S")
        return {
            "qualified": qualified,
            "first_name": str(row.get("NAME") or ""),
            "id": str(row["ID"]), "title": str(row.get("TITLE") or f"Лид #{row['ID']}"),
            "name": " ".join(str(row.get(key) or "").strip() for key in
                             ("LAST_NAME", "NAME", "SECOND_NAME")).strip(),
            "stage_id": stage_id, "stage_name": names.get(stage_id, stage_id),
            "stage_semantics": semantics,
            "phones": [str(item["VALUE"]) for item in (row.get("PHONE") or []) if item.get("VALUE")],
            "emails": [str(item["VALUE"]) for item in (row.get("EMAIL") or []) if item.get("VALUE")],
            "source": str(row.get("SOURCE_DESCRIPTION") or row.get("SOURCE_ID") or ""),
            "created_at": str(row.get("DATE_CREATE") or ""),
            "updated_at": str(row.get("DATE_MODIFY") or ""),
            "url": f"{self.portal}/crm/{self.entity_type}/details/{int(row['ID'])}/",
        }

    async def listing(self, bitrix_id: int, stage: str | None, start: int, search: str = ""):
        filters = {"ASSIGNED_BY_ID": str(bitrix_id), "STATUS_SEMANTIC_ID": "P"}
        if search.strip():
            filters["%TITLE"] = search.strip()
        if stage:
            filters["STATUS_ID"] = stage
        payload, stages = await asyncio.gather(
            self.client._call_payload("crm.lead.list", {
                "filter": filters, "select": FIELDS, "order": {"ID": "DESC"}, "start": start,
            }), self.stages(),
        )
        # Independently enforce ownership even if CRM responds outside its filter.
        items = [self.lead(row, stages) for row in payload["result"]
                 if str(row.get("ASSIGNED_BY_ID")) == str(bitrix_id)
                 and row.get("STATUS_SEMANTIC_ID") == "P"
                 and (not stage or str(row.get("STATUS_ID")) == stage)]
        return {"items": items, "stages": stages, "next": payload.get("next"),
                "total": int(payload.get("total", len(items)))}

    def check_category(self, row):
        pass

    async def expand(self, row):
        return row

    async def owned_row(self, bitrix_id: int, entity_id: int):
        row = await self.client._call(f"crm.{self.entity_type}.get", {"id": entity_id})
        if str(row.get("ASSIGNED_BY_ID")) != str(bitrix_id):
            raise DomainError("Клиент не найден или назначен другому менеджеру.", 404)
        self.check_category(row)
        return row

    def stage_field(self):
        return "STATUS_ID" if self.entity_type == "lead" else "STAGE_ID"

    async def move_stage(self, bitrix_id: int, entity_id: int, stage_id: str,
                         expected_stage_id: str, expected_updated_at: str = "", *, qualification: dict | None = None):
        key = (self.entity_type, entity_id)
        lock = _stage_locks.get(key)
        if lock is None:
            lock = asyncio.Lock()
            _stage_locks[key] = lock
        # One application worker is supported. External CRM changes are also
        # checked immediately before writing; Bitrix has no compare-and-set API.
        async with lock:
            row = await self.owned_row(bitrix_id, entity_id)
            stages = await self.stages()
            if stage_id not in {stage["id"] for stage in stages}:
                raise DomainError("Эта стадия отсутствует в текущей воронке. Обновите карточку.", 422)
            qualifying = self.entity_type == "lead" and any(stage["id"] == stage_id and qualification_stage(stage["name"]) for stage in stages)
            if qualifying and sum(qualification_stage(stage["name"]) for stage in stages) != 1:
                raise DomainError("В Битриксе несколько стадий «Качественный лид». Уточните настройку воронки перед переходом.", 409)
            if qualification is not None and not qualifying:
                raise DomainError("Поля квалификации допустимы только для стадии «Качественный лид».", 422)
            field = self.stage_field()
            row = await self.owned_row(bitrix_id, entity_id)
            actual = str(row.get(field) or "")
            if actual == stage_id or (qualifying and self.lead(row, stages)["stage_semantics"] == "S"):
                return {"record": self.lead(await self.expand(row), stages), "changed": False}
            if actual != expected_stage_id or (expected_updated_at and str(row.get("DATE_MODIFY") or "") != expected_updated_at):
                raise DomainError("Карточка уже изменилась в Битриксе. Обновите её перед сменой стадии.", 409)
            if not (getattr(get_settings(), "planner_crm_stage_validation_confirmed", False)
                    or (qualifying and getattr(get_settings(), "planner_lead_qualification_enabled", False))):
                raise DomainError("Смена стадий пока не включена: администратор должен проверить обязательные поля Битрикса.", 409)
            fields = {field: stage_id}
            if qualifying:
                # This portal uses a single employee field consumed by its deal robots.
                # Always derive it from the freshly checked lead, never the request body.
                name = str((qualification or {}).get("name", row.get("NAME") or "")).strip()
                phones = [dict(phone) for phone in (row.get("PHONE") or [])]
                phone = str((qualification or {}).get("phone", phones[0].get("VALUE", "") if phones else "")).strip()
                if not name or len(name) > 255:
                    raise DomainError("Для квалификации укажите имя клиента.", 422)
                if not re.fullmatch(r"\+?[0-9() .-]+", phone) or not 7 <= len(re.sub(r"\D", "", phone)) <= 15:
                    raise DomainError("Для квалификации укажите корректный телефон клиента (7–15 цифр).", 422)
                if phones:
                    phones[0]["VALUE"] = phone
                else:
                    phones = [{"VALUE": phone, "VALUE_TYPE": "WORK"}]
                fields.update(NAME=name, PHONE=phones, UF_CRM_1769504290=str(row["ASSIGNED_BY_ID"]))
            try:
                if self.entity_type == "lead":
                    # Fields and stage are sent together so robots see the completed card.
                    await self.client.update_lead(entity_id, fields)
                else:
                    await self.client.update_deal(entity_id, {field: stage_id})
            except BitrixTransportError:
                raise DomainError("Битрикс не подтвердил переход. Изменение могло сохраниться: обновите карточку перед повтором.", 503) from None
            except BitrixApiError as error:
                # Provider descriptions may contain credential-bearing links.
                message = plain(str(error).split(": ", 1)[-1])
                for part in urlsplit(get_settings().bitrix_webhook_url).path.split("/"):
                    if part and part not in {"rest", "api"} and not part.isdigit():
                        message = message.replace(part, "[скрыто]")
                message = re.sub(r"https?://[^\s<>]+", "[ссылка скрыта]", message)
                message = re.sub(r"(?i)(auth|token|key|secret)\s*[:=]\s*[^\s;,]+", r"\1=[скрыто]", message)
                raise DomainError("Битрикс не подтвердил переход. Проверьте обязательные поля и обновите карточку. " + message[:350], 422) from None
            try:
                confirmed = await self.owned_row(bitrix_id, entity_id)
            except (BitrixApiError, DomainError):
                raise DomainError("Переход отправлен, но карточка стала недоступна. Обновите список в Битриксе перед повтором.", 409) from None
            if str(confirmed.get(field) or "") != stage_id and not (qualifying and self.lead(confirmed, stages)["stage_semantics"] == "S"):
                raise DomainError("Битрикс не подтвердил выбранную стадию. Обновите карточку: проверьте обязательные поля и результат работы роботов.", 409)
            record = self.lead(await self.expand(confirmed), stages)
            return {"record": record, "changed": True}

    async def qualification(self, bitrix_id: int, lead_id: int):
        row = await self.owned_row(bitrix_id, lead_id)
        stages = await self.stages()
        if not self.lead(row, stages)["qualified"]:
            return {"state": "not_qualified", "deals": [], "message": "Лид ещё не квалифицирован."}
        category = str(get_settings().track_deal_category_id)
        rows = await self.client.get_deals_by_lead_ids([str(lead_id)], category_id=category)
        # Never guess by phone/contact: only an explicit LEAD_ID binding counts.
        deals = [{"id": str(item["ID"]), "title": str(item.get("TITLE") or f"Сделка #{item['ID']}"),
                  "url": f"{self.portal}/crm/deal/details/{int(item['ID'])}/"}
                 for item in rows if str(item.get("LEAD_ID")) == str(lead_id)
                 and str(item.get("ASSIGNED_BY_ID")) == str(bitrix_id)
                 and str(item.get("CATEGORY_ID")) == category]
        if deals:
            return {"state": "ready", "deals": deals, "message": "Связанная сделка найдена в Битриксе."}
        return {"state": "waiting", "deals": [],
                "message": "Сделка пока не найдена. Ожидаем результат роботов Битрикса."}

    async def detail(self, bitrix_id: int, lead_id: int):
        row = await self.client._call(f"crm.{self.entity_type}.get", {"id": lead_id})
        if str(row.get("ASSIGNED_BY_ID")) != str(bitrix_id):
            raise DomainError("Клиент не найден или назначен другому менеджеру.", 404)
        self.check_category(row)
        row = await self.expand(row)
        stages = await self.stages()
        result = {self.entity_type: self.lead(row, stages), "description": plain(row.get("COMMENTS")),
                  "stages": stages, "stage_editing_enabled": bool(getattr(get_settings(), "planner_crm_stage_validation_confirmed", False)),
                  "qualification_enabled": self.entity_type == "lead" and bool(
                      getattr(get_settings(), "planner_crm_stage_validation_confirmed", False)
                      or getattr(get_settings(), "planner_lead_qualification_enabled", False))
                      and sum(qualification_stage(stage["name"]) for stage in stages) == 1}

        async def comments():
            payload = await self.client._call_payload("crm.timeline.comment.list", {
                "filter": {"ENTITY_ID": lead_id, "ENTITY_TYPE": self.entity_type},
                "select": ["ID", "COMMENT", "CREATED", "AUTHOR_ID"],
                "order": {"ID": "DESC"}, "start": 0,
            })
            return {"items": [{"id": str(item["ID"]), "text": plain(item.get("COMMENT")),
                               "created_at": str(item.get("CREATED") or ""),
                               "author_id": str(item.get("AUTHOR_ID") or "")}
                              for item in payload["result"]], "more": payload.get("next") is not None}

        async def tasks():
            payload = await self.client._call_payload("tasks.task.list", {
                "filter": {"RESPONSIBLE_ID": bitrix_id, "UF_CRM_TASK": f"{self.binding_prefix}_{lead_id}", "!STATUS": [5, 7]},
                "select": ["ID", "TITLE", "STATUS", "DEADLINE", "RESPONSIBLE_ID", "UF_CRM_TASK"],
                "order": {"DEADLINE": "ASC", "ID": "ASC"}, "start": 0,
            })
            items = []
            for item in payload["result"]["tasks"]:
                bindings = _get(item, "UF_CRM_TASK", "ufCrmTask") or []
                if isinstance(bindings, str):
                    bindings = [bindings]
                if (str(_get(item, "RESPONSIBLE_ID", "responsibleId")) != str(bitrix_id)
                        or f"{self.binding_prefix}_{lead_id}" not in bindings
                        or str(_get(item, "STATUS", "status")) in {"5", "7"}):
                    continue
                task_id = str(_get(item, "ID", "id"))
                items.append({"id": task_id, "title": str(_get(item, "TITLE", "title") or "Задача"),
                              "status": str(_get(item, "STATUS", "status") or ""),
                              "deadline": str(_get(item, "DEADLINE", "deadline") or ""),
                              "url": f"{self.portal}/company/personal/user/{bitrix_id}/tasks/task/view/{int(task_id)}/"})
            return {"items": items, "more": payload.get("next") is not None}

        # Task permissions may be missing while CRM itself is available. Report
        # that failure explicitly rather than showing a misleading empty section.
        sections = await asyncio.gather(comments(), tasks(), return_exceptions=True)
        for name, section in zip(("comments", "tasks"), sections):
            if isinstance(section, Exception):
                result[name] = {"items": [], "more": False, "error": "Не удалось загрузить. Повторите или откройте Битрикс24."}
            else:
                result[name] = section
        return result


class DealWorkplace(LeadWorkplace):
    """The configured sales pipeline only; contacts come from the linked CRM contact."""
    entity_type = "deal"
    binding_prefix = "D"
    fields = ["ID", "TITLE", "CATEGORY_ID", "STAGE_ID", "STAGE_SEMANTIC_ID", "ASSIGNED_BY_ID",
              "CONTACT_ID", "SOURCE_ID", "SOURCE_DESCRIPTION", "DATE_CREATE", "DATE_MODIFY",
              "OPPORTUNITY", "CURRENCY_ID"]

    def __init__(self, client=None):
        super().__init__(client)
        self.category_id = str(get_settings().track_deal_category_id)

    def check_category(self, row):
        if str(row.get("CATEGORY_ID")) != self.category_id:
            raise DomainError("Сделка не найдена в воронке продаж.", 404)

    async def stages(self):
        rows = await self.client.get_deal_stages(self.category_id)
        return [{"id": str(row["STATUS_ID"]), "name": str(row["NAME"]),
                 "semantics": str(row.get("SEMANTICS") or "P")}
                for row in sorted(rows, key=lambda row: int(row.get("SORT") or 0))]

    def with_contact(self, row, contact):
        return {**row, "STATUS_ID": row.get("STAGE_ID"),
                **{key: contact.get(key) for key in ("NAME", "LAST_NAME", "SECOND_NAME", "PHONE", "EMAIL")}}

    async def expand(self, row):
        contact_id = str(row.get("CONTACT_ID") or "0")
        contact = await self.client.get_contact(contact_id) if contact_id != "0" else {}
        return self.with_contact(row, contact)

    def lead(self, row, stages):
        return {**super().lead(row, stages), "amount": str(row.get("OPPORTUNITY") or "0"),
                "currency": str(row.get("CURRENCY_ID") or "RUB")}

    async def listing(self, bitrix_id: int, stage: str | None, start: int, search: str = ""):
        filters = {"ASSIGNED_BY_ID": str(bitrix_id), "CATEGORY_ID": self.category_id, "STAGE_SEMANTIC_ID": "P"}
        if stage:
            filters["STAGE_ID"] = stage
        if search.strip():
            filters["%TITLE"] = search.strip()
        payload, stages = await asyncio.gather(self.client._call_payload("crm.deal.list", {
            "filter": filters, "select": self.fields, "order": {"ID": "DESC"}, "start": start,
        }), self.stages())
        rows = [row for row in payload["result"] if str(row.get("ASSIGNED_BY_ID")) == str(bitrix_id)
                and str(row.get("CATEGORY_ID")) == self.category_id and row.get("STAGE_SEMANTIC_ID") == "P"
                and (not stage or str(row.get("STAGE_ID")) == stage)]
        ids = list({str(row["CONTACT_ID"]) for row in rows if row.get("CONTACT_ID") and str(row["CONTACT_ID"]) != "0"})
        contacts = {str(c["ID"]): c for c in await self.client.get_contacts_full_by_ids(ids)} if ids else {}
        items = [self.lead(self.with_contact(row, contacts.get(str(row.get("CONTACT_ID")), {})), stages) for row in rows]
        return {"items": items, "stages": stages, "next": payload.get("next"),
                "total": int(payload.get("total", len(items)))}
