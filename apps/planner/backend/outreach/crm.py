"""Read-only Bitrix adapter for the accompaniment funnel and lead snapshots."""
import asyncio
from datetime import datetime
from urllib.parse import urlsplit

from apps.bot.backend.bitrix_client import BitrixClient
from apps.bot.backend.config import get_settings
from ..store import DomainError
from .store import MOSCOW


def label_code(fields, label):
    for code, field in fields.items():
        if any(str(field.get(key) or "").strip().casefold() == label.casefold() for key in ("title", "listLabel", "formLabel")):
            return code
    return None


def field_value(value, field):
    if isinstance(value, list):
        value = value[0] if value else ""
    if value is None:
        return ""
    for item in field.get("items", []):
        if str(item.get("ID")) == str(value):
            return str(item.get("VALUE") or "")
    return str(value)


class CareCRM:
    def __init__(self, client=None):
        self.client = client or BitrixClient()

    async def clients(self):
        categories = await self.client._call("crm.category.list", {"entityTypeId": 2})
        categories = categories.get("categories", categories) if isinstance(categories, dict) else categories
        target = [item for item in categories if str(item.get("name", item.get("NAME", ""))).strip().casefold() == "сопровождение"]
        if len(target) != 1:
            raise DomainError("Не найдена единственная воронка «Сопровождение». Синхронизация отменена.", 422)
        category = str(target[0].get("id", target[0].get("ID")))
        fields = await self.client._call("crm.deal.fields")
        sales_code = label_code(fields, "Продажник")
        region_code = label_code(fields, "Фактический регион проживания")
        if not sales_code:
            raise DomainError("В Битриксе не найдено поле «Продажник». Синхронизация отменена.", 422)
        statuses = await self.client.get_deal_stages(category)
        names = {str(row["STATUS_ID"]): str(row["NAME"]) for row in statuses}
        deals = await self.client._call_all("crm.deal.list", {"filter": {"CATEGORY_ID": category},
            "select": ["ID", "CONTACT_ID", "TITLE", "ASSIGNED_BY_ID", "CATEGORY_ID", "STAGE_ID", sales_code] + ([region_code] if region_code else [])})
        if any(str(row.get("CATEGORY_ID")) != category for row in deals):
            raise DomainError("Битрикс вернул сделки из другой воронки. Синхронизация отменена.", 502)
        contact_ids = sorted({str(row["CONTACT_ID"]) for row in deals if str(row.get("CONTACT_ID") or "0").isdigit() and int(row.get("CONTACT_ID") or 0) > 0})
        semaphore = asyncio.Semaphore(4)
        async def contact(contact_id):
            async with semaphore:
                return contact_id, await self.client.get_contact(contact_id)
        contacts = dict(await asyncio.gather(*(contact(i) for i in contact_ids)))
        employee_type = fields[sales_code].get("type") in {"employee", "user"}
        owner_ids = {field_value(row.get(sales_code), fields[sales_code]) for row in deals} if employee_type else set()
        owners = {}
        for owner_id in sorted(owner_ids):
            if owner_id and owner_id != "0":
                owners[owner_id] = await self.client.get_user_name(owner_id) or ""
        parsed = urlsplit(get_settings().bitrix_webhook_url)
        portal = f"{parsed.scheme}://{parsed.netloc}"
        result = []
        for row in deals:
            contact_id = str(row.get("CONTACT_ID") or "")
            person = contacts.get(contact_id) or {}
            sales_raw = field_value(row.get(sales_code), fields[sales_code])
            if sales_raw == "0":
                sales_raw = ""
            sales_owner = owners.get(sales_raw, "") if employee_type else sales_raw
            result.append({"id": str(row["ID"]), "contact_id": contact_id if contact_id in contacts else "",
                "name": " ".join(str(person.get(key) or "").strip() for key in ("LAST_NAME", "NAME", "SECOND_NAME")).strip() or str(row.get("TITLE") or f"Сделка {row['ID']}"),
                "phone": next((str(phone["VALUE"]) for phone in person.get("PHONE", []) if phone.get("VALUE")), ""),
                "stage": names.get(str(row.get("STAGE_ID")), str(row.get("STAGE_ID") or "")),
                "region": field_value(row.get(region_code), fields[region_code]) if region_code else "",
                "sales_owner": sales_owner, "sales_owner_raw": sales_raw,
                "sales_owner_id": sales_raw if employee_type and sales_owner else "",
                "crm_responsible_id": str(row.get("ASSIGNED_BY_ID") or ""),
                "crm_url": f"{portal}/crm/deal/details/{int(row['ID'])}/"})
        if len({row["id"] for row in result}) != len(result):
            raise DomainError("Битрикс вернул повторные сделки. Синхронизация отменена.", 502)
        return result

    async def distribution_leads(self, dates, stage_ids):
        # Dates are interpreted in Moscow, matching the source application.
        start, end = min(dates), max(dates)
        rows = await self.client._call_all("crm.lead.list", {"filter": {
            ">=DATE_CREATE": start+"T00:00:00+03:00", "<=DATE_CREATE": end+"T23:59:59+03:00",
            "STATUS_ID": stage_ids}, "select": ["ID", "DATE_CREATE", "STATUS_ID", "ASSIGNED_BY_ID"], "order": {"ID": "ASC"}})
        result = []
        for row in rows:
            try:
                stamp = datetime.fromisoformat(str(row["DATE_CREATE"]).replace("Z", "+00:00"))
                if stamp.tzinfo is None:
                    raise ValueError("Missing timezone")
                day = stamp.astimezone(MOSCOW).date().isoformat()
            except (ValueError, KeyError):
                raise DomainError("В Битриксе обнаружена некорректная дата лида. Расчёт отменён.", 502) from None
            if day in dates and str(row.get("STATUS_ID")) in stage_ids:
                result.append({"id": str(row["ID"]), "created_at": str(row["DATE_CREATE"]), "created_date": day,
                    "stage_id": str(row["STATUS_ID"]), "assigned_by_id": str(row.get("ASSIGNED_BY_ID") or "")})
        if len({row["id"] for row in result}) != len(result):
            raise DomainError("Повторные лиды в ответе Битрикса. Расчёт отменён.", 502)
        return sorted(result, key=lambda row: row["id"])
