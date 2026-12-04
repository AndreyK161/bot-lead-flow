"""Durable manager call queue backed by the Lead Flow database."""
from __future__ import annotations

import asyncio
import time as system_time
import hashlib
import json
import logging
import uuid
from datetime import date, datetime, time, timedelta
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

import httpx

from apps.bot.backend import store
from apps.bot.backend.bitrix_client import BitrixClient
from apps.bot.backend.config import get_settings

logger = logging.getLogger(__name__)
FINAL_ITEM_STATUSES = {
    "answered", "no_answer", "busy", "unavailable", "voicemail", "skipped", "postponed",
}
ACTIVE_ITEM_STATUSES = {"starting", "calling", "connected", "awaiting_confirmation"}
HISTORY_RESULT = {
    "success": "awaiting_confirmation",
    "missed": "no_answer",
    "busy": "busy",
    "notavailable": "unavailable",
}


class DialerError(RuntimeError):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.message = message
        self.status = status


def _phone(value: object) -> str:
    digits = "".join(char for char in str(value or "") if char.isdigit())
    if len(digits) < 10:
        return ""
    return "7" + digits[-10:]


def _first_phone(item: dict) -> str:
    values = item.get("PHONE") or item.get("phone") or []
    if isinstance(values, str):
        return _phone(values)
    for value in values:
        raw = value.get("VALUE") if isinstance(value, dict) else value
        normalized = _phone(raw)
        if normalized:
            return normalized
    return ""


def _name(item: dict) -> str:
    full = " ".join(
        str(item.get(key) or "").strip()
        for key in ("NAME", "SECOND_NAME", "LAST_NAME")
        if str(item.get(key) or "").strip()
    )
    return full or str(item.get("TITLE") or f"Клиент #{item.get('ID', '')}").strip()


def _dialer_config(bitrix_user_id: str) -> dict[str, str]:
    settings = get_settings()
    config = settings.megafon_dialer_user_map.get(str(bitrix_user_id), {})
    if not settings.megafon_vats_api_url or not settings.megafon_vats_api_key:
        raise DialerError("CRM API МегаФона ещё не настроен.", 503)
    if not config.get("user") and not config.get("group"):
        raise DialerError("Для менеджера не настроен пользователь или группа МегаФона.", 409)
    return config


async def make_call(bitrix_user_id: str, phone: str) -> str:
    settings = get_settings()
    config = _dialer_config(bitrix_user_id)
    payload: dict[str, object] = {"phone": phone, "show_phone": True}
    if config.get("user"):
        payload["user"] = config["user"]
    else:
        payload["group"] = config["group"]
    if config.get("clid"):
        payload["clid"] = config["clid"]
    headers = {"Content-Type": "application/json"}
    params: dict[str, str] = {}
    if settings.megafon_vats_auth_mode == "header":
        headers[settings.megafon_vats_auth_header] = settings.megafon_vats_api_key
    elif settings.megafon_vats_auth_mode == "query":
        params["auth"] = settings.megafon_vats_api_key
    elif settings.megafon_vats_auth_mode == "body":
        payload["auth"] = settings.megafon_vats_api_key
    else:
        raise DialerError("Некорректный режим авторизации CRM API МегаФона.", 500)
    try:
        async with httpx.AsyncClient(timeout=30.0) as client:
            response = await client.post(
                settings.megafon_vats_api_url.rstrip("/") + "/makecall",
                json=payload, headers=headers, params=params,
            )
            response.raise_for_status()
            data = response.json()
    except httpx.HTTPStatusError as exc:
        raise DialerError(f"МегаФон отклонил запуск звонка (HTTP {exc.response.status_code}).", 502) from None
    except (httpx.RequestError, ValueError):
        raise DialerError("CRM API МегаФона не ответил корректно.", 502) from None
    call_id = str(data.get("callid") or "") if isinstance(data, dict) else ""
    if not call_id:
        raise DialerError("МегаФон не вернул идентификатор звонка.", 502)
    return call_id


async def filters() -> dict:
    client = BitrixClient()
    leads = await client.get_lead_statuses()
    deal_zero = await client.get_deal_stages("0")
    deal_two = await client.get_deal_stages("2")

    def stages(values: list[dict]) -> list[dict[str, str]]:
        return [
            {"id": str(value.get("STATUS_ID") or ""), "name": str(value.get("NAME") or "")}
            for value in values if value.get("STATUS_ID") and value.get("NAME")
        ]

    return {"lead": stages(leads), "deal": {"0": stages(deal_zero), "2": stages(deal_two)}}


async def create_session(
    *, telegram_id: int, bitrix_user_id: str, manager_name: str,
    entity_type: str, date_from: date, date_to: date,
    category_id: str | None, stage_ids: list[str], auto_advance: bool, lead_ids: list[str] | None = None, entity_ids: list[str] | None = None,
) -> dict:
    if entity_ids is not None and not 1 <= len(entity_ids) <= 100:
        raise DialerError("Выберите от 1 до 100 клиентов.")
    if entity_ids is not None and entity_type == "lead":
        lead_ids = entity_ids
    workplace = lead_ids is not None or entity_ids is not None
    if lead_ids is not None and (entity_type != "lead" or not 1 <= len(lead_ids) <= 100):
        raise DialerError("Выберите от 1 до 100 лидов.")
    if entity_type not in {"lead", "deal"}:
        raise DialerError("Выберите лиды или сделки.")
    if date_from > date_to or (date_to - date_from).days > 366:
        raise DialerError("Выберите корректный период не больше 367 дней.")
    _dialer_config(bitrix_user_id)
    existing = store.rows(
        "SELECT id FROM dialer_sessions WHERE telegram_id=? AND status IN ('active','paused') LIMIT 1",
        (telegram_id,),
    )
    if existing:
        raise DialerError("Сначала завершите или отмените текущую очередь.", 409)

    zone = ZoneInfo(get_settings().daily_stats_timezone)
    start = datetime.combine(date_from, time.min, zone).isoformat()
    end = datetime.combine(date_to + timedelta(days=1), time.min, zone).isoformat()
    client = BitrixClient()
    if entity_type == "lead":
        if lead_ids is None:
            raw_items = await client.get_dialer_leads(bitrix_user_id, start, end, stage_ids)
        else:
            requested = list(dict.fromkeys(str(value) for value in lead_ids))
            rows = await client.get_leads_by_ids(requested)
            by_id = {str(row["ID"]): row for row in rows}
            if any(value not in by_id or str(by_id[value].get("ASSIGNED_BY_ID")) != bitrix_user_id
                   or by_id[value].get("STATUS_SEMANTIC_ID") != "P" for value in requested):
                raise DialerError("Один из лидов уже закрыт, недоступен или передан другому менеджеру. Обновите список.", 409)
            raw_items = [by_id[value] for value in requested]
        stage_values = await client.get_lead_statuses()
    else:
        category_id = str(category_id or "0")
        if entity_ids is None and category_id not in {"0", "2"}:
            raise DialerError("Для обзвона доступны категории сделок 0 и 2.")
        if entity_ids is None:
            raw_items = await client.get_dialer_deals(bitrix_user_id, category_id, start, end, stage_ids)
        else:
            requested = list(dict.fromkeys(str(value) for value in entity_ids))
            rows = await client.get_deals_by_ids(requested, select=["ID", "TITLE", "CATEGORY_ID", "STAGE_ID",
                "STAGE_SEMANTIC_ID", "ASSIGNED_BY_ID", "CONTACT_ID", "SOURCE_ID"])
            by_id = {str(row["ID"]): row for row in rows}
            if any(value not in by_id or str(by_id[value].get("ASSIGNED_BY_ID")) != bitrix_user_id
                   or str(by_id[value].get("CATEGORY_ID")) != category_id
                   or by_id[value].get("STAGE_SEMANTIC_ID") != "P" for value in requested):
                raise DialerError("Одна из сделок закрыта, недоступна, передана другому менеджеру или находится в другой воронке.", 409)
            raw_items = [by_id[value] for value in requested]
        stage_values = await client.get_deal_stages(category_id)
    stage_names = {
        str(value.get("STATUS_ID") or ""): str(value.get("NAME") or "")
        for value in stage_values
    }
    contact_ids = [str(item.get("CONTACT_ID")) for item in raw_items if item.get("CONTACT_ID")]
    contacts = {
        str(item.get("ID")): item
        for item in await client.get_contacts_full_by_ids(contact_ids)
    }
    portal = urlparse(get_settings().bitrix_webhook_url).netloc
    prepared: list[dict] = []
    for item in raw_items:
        phone = _first_phone(item)
        contact = contacts.get(str(item.get("CONTACT_ID") or ""), {})
        if not phone:
            phone = _first_phone(contact)
        if not phone:
            continue
        stage_id = str(item.get("STATUS_ID" if entity_type == "lead" else "STAGE_ID") or "")
        entity_id = str(item.get("ID") or "")
        prepared.append({
            "entity_id": entity_id,
            "client_name": _name(contact) if contact else _name(item),
            "phone": phone,
            "stage_id": stage_id,
            "stage_name": stage_names.get(stage_id, stage_id),
            "source_name": str(item.get("SOURCE_ID") or ""),
            "bitrix_url": f"https://{portal}/crm/{entity_type}/details/{entity_id}/",
        })
    if workplace and len(prepared) != len(raw_items):
        raise DialerError("У одного из выбранных клиентов нет корректного номера телефона.", 409)
    session_id = str(uuid.uuid4())
    with store.db() as conn:
        # A write to this actor's guard row serializes creators across workers
        # in both PostgreSQL and SQLite. No CRM request runs while it is held.
        conn.execute(
            "INSERT INTO dialer_session_locks(telegram_id) VALUES (?) "
            "ON CONFLICT(telegram_id) DO UPDATE SET telegram_id=excluded.telegram_id",
            (telegram_id,),
        )
        existing = conn.execute(
            "SELECT id FROM dialer_sessions WHERE telegram_id=? AND status IN ('active','paused') LIMIT 1",
            (telegram_id,),
        ).fetchone()
        if existing:
            raise DialerError("Сначала завершите или отмените текущую очередь.", 409)
        conn.execute(
            """INSERT INTO dialer_sessions(
               id,telegram_id,bitrix_user_id,manager_name,entity_type,date_from,date_to,
               category_id,stage_ids_json,status,auto_advance)
               VALUES(?,?,?,?,?,?,?,?,?,'active',?)""",
            (
                session_id, telegram_id, bitrix_user_id, manager_name, entity_type,
                date_from.isoformat(), date_to.isoformat(), category_id,
                json.dumps(stage_ids, ensure_ascii=False), int(auto_advance),
            ),
        )
        if workplace:
            conn.execute("INSERT INTO dialer_workplace_sessions(session_id) VALUES (?)", (session_id,))
        for position, item in enumerate(prepared, 1):
            conn.execute(
                """INSERT INTO dialer_queue_items(
                   session_id,position,entity_type,entity_id,client_name,phone,stage_id,
                   stage_name,source_name,bitrix_url)
                   VALUES(?,?,?,?,?,?,?,?,?,?)""",
                (
                    session_id, position, entity_type, item["entity_id"], item["client_name"],
                    item["phone"], item["stage_id"], item["stage_name"],
                    item["source_name"], item["bitrix_url"],
                ),
            )
        if not prepared:
            conn.execute("UPDATE dialer_sessions SET status='completed' WHERE id=?", (session_id,))
    return session_payload(session_id, telegram_id)


def _owned_session(session_id: str, telegram_id: int | None = None) -> dict:
    sql = "SELECT * FROM dialer_sessions WHERE id=?"
    params: tuple[object, ...] = (session_id,)
    if telegram_id is not None:
        sql += " AND telegram_id=?"
        params += (telegram_id,)
    rows = store.rows(sql, params)
    if not rows:
        raise DialerError("Очередь не найдена.", 404)
    return rows[0]


def _summary(items: list[dict]) -> dict:
    return {
        "total": len(items),
        "completed": sum(item["status"] in FINAL_ITEM_STATUSES for item in items),
        "answered": sum(item["status"] == "answered" for item in items),
        "failed": sum(item["status"] in {"no_answer", "busy", "unavailable", "voicemail", "error"} for item in items),
        "remaining": sum(item["status"] in ({"pending", "error"} | ACTIVE_ITEM_STATUSES) for item in items),
    }


def session_payload(session_id: str, telegram_id: int | None = None) -> dict:
    session = _owned_session(session_id, telegram_id)
    items = store.rows(
        "SELECT * FROM dialer_queue_items WHERE session_id=? ORDER BY position,id", (session_id,),
    )
    current = next((item for item in items if item["status"] in ACTIVE_ITEM_STATUSES), None)
    if current is None:
        current = next((item for item in items if item["status"] in {"pending", "error"}), None)
    comments = store.rows("SELECT item_id,body,status,last_error FROM dialer_comment_outbox WHERE session_id=?", (session_id,))
    return {"session": session, "summary": _summary(items), "current": current, "items": items,
            "comments": comments}


def current_session(telegram_id: int) -> dict | None:
    rows = store.rows(
        """SELECT id FROM dialer_sessions WHERE telegram_id=?
           ORDER BY CASE status WHEN 'active' THEN 0 WHEN 'paused' THEN 1 ELSE 2 END,
           created_at DESC LIMIT 1""",
        (telegram_id,),
    )
    return session_payload(rows[0]["id"], telegram_id) if rows else None


async def start_next(session_id: str, telegram_id: int | None = None) -> dict:
    session = _owned_session(session_id, telegram_id)
    if telegram_id is None and not int(session["auto_advance"]):
        return session_payload(session_id)
    if session["status"] in {"completed", "cancelled"}:
        raise DialerError("Очередь уже завершена.", 409)
    active = store.rows(
        """SELECT * FROM dialer_queue_items WHERE session_id=?
           AND status IN ('starting','calling','connected','awaiting_confirmation')
           ORDER BY position LIMIT 1""",
        (session_id,),
    )
    if active:
        return session_payload(session_id, telegram_id)
    candidates = store.rows(
        """SELECT * FROM dialer_queue_items WHERE session_id=? AND status IN ('pending','error')
           ORDER BY position,id LIMIT 1""",
        (session_id,),
    )
    if not candidates:
        store.execute(
            "UPDATE dialer_sessions SET status='completed',updated_at=CURRENT_TIMESTAMP WHERE id=? AND status IN ('active','paused')",
            (session_id,),
        )
        return session_payload(session_id, telegram_id)
    item = candidates[0]
    if store.rows("SELECT session_id FROM dialer_workplace_sessions WHERE session_id=?", (session_id,)):
        try:
            lead = await (BitrixClient().get_lead(item["entity_id"]) if item["entity_type"] == "lead" else BitrixClient().get_deal(item["entity_id"]))
        except Exception:
            raise DialerError("Не удалось проверить актуальность клиента в Битриксе. Звонок не запущен.", 503) from None
        semantic = "STATUS_SEMANTIC_ID" if item["entity_type"] == "lead" else "STAGE_SEMANTIC_ID"
        if (str(lead.get("ASSIGNED_BY_ID")) != str(session["bitrix_user_id"]) or lead.get(semantic) != "P"
                or (item["entity_type"] == "deal" and str(lead.get("CATEGORY_ID")) != str(session["category_id"]))):
            raise DialerError("Клиент уже закрыт, передан другому менеджеру или находится в другой воронке. Пропустите его в очереди.", 409)
        phone = _first_phone(lead)
        if not phone and lead.get("CONTACT_ID") and str(lead["CONTACT_ID"]) != "0":
            contacts = await BitrixClient().get_contacts_full_by_ids([str(lead["CONTACT_ID"])])
            phone = _first_phone(contacts[0]) if contacts else ""
        if phone != item["phone"]:
            raise DialerError("Номер клиента изменился. Пересоздайте очередь с актуальными данными.", 409)
    with store.db() as conn:
        cursor = conn.execute(
            """UPDATE dialer_queue_items SET status='starting',updated_at=CURRENT_TIMESTAMP
               WHERE id=? AND status IN ('pending','error')""",
            (item["id"],),
        )
        if cursor.rowcount != 1:
            return session_payload(session_id, telegram_id)
        conn.execute(
            """INSERT INTO dialer_call_attempts(item_id,session_id,status)
               VALUES(?,?,'starting')""",
            (item["id"], session_id),
        )
        claimed = conn.execute(
            "UPDATE dialer_sessions SET status='active',updated_at=CURRENT_TIMESTAMP "
            "WHERE id=? AND status IN ('active','paused')",
            (session_id,),
        )
        if claimed.rowcount != 1:
            raise DialerError("Очередь уже завершена.", 409)
    try:
        call_id = await make_call(str(session["bitrix_user_id"]), str(item["phone"]))
    except DialerError as exc:
        with store.db() as conn:
            conn.execute(
                """UPDATE dialer_queue_items SET status='error',last_result=?,updated_at=CURRENT_TIMESTAMP
                   WHERE id=?""", (exc.message, item["id"]),
            )
            conn.execute(
                """UPDATE dialer_call_attempts SET status='error',error_text=?,finished_at=CURRENT_TIMESTAMP,
                   updated_at=CURRENT_TIMESTAMP WHERE item_id=? AND call_id IS NULL""",
                (exc.message, item["id"]),
            )
        raise
    with store.db() as conn:
        conn.execute(
            """UPDATE dialer_queue_items SET status='calling',last_call_id=?,attempts_count=attempts_count+1,
               updated_at=CURRENT_TIMESTAMP WHERE id=?""", (call_id, item["id"]),
        )
        conn.execute(
            """UPDATE dialer_call_attempts SET call_id=?,status='calling',updated_at=CURRENT_TIMESTAMP
               WHERE item_id=? AND call_id IS NULL""", (call_id, item["id"]),
        )
    return session_payload(session_id, telegram_id)


async def _comment(item: dict, manager_name: str, result: str) -> None:
    labels = {
        "no_answer": "не ответил", "busy": "занято", "unavailable": "номер недоступен",
        "voicemail": "автоответчик", "failed": "не дозвонились",
    }
    label = labels.get(result)
    if not label:
        return
    try:
        await BitrixClient().add_crm_timeline_comment(
            str(item["entity_type"]), str(item["entity_id"]),
            f"Результат обзвона Lead Flow: {label}. Менеджер: {manager_name}.",
        )
    except Exception:
        logger.exception("Dialer Bitrix comment failed entity=%s:%s", item["entity_type"], item["entity_id"])


async def resolve(
    session_id: str, item_id: int, result: str, telegram_id: int, note: str = "",
) -> dict:
    session = _owned_session(session_id, telegram_id)
    note = note.strip()
    if len(note) > 4000:
        raise DialerError("Комментарий не должен превышать 4000 символов.")
    if session["status"] in {"completed", "cancelled"}:
        raise DialerError("Очередь уже завершена.", 409)
    allowed = {"answered", "failed", "voicemail", "skipped", "postponed", "retry"}
    if result not in allowed:
        raise DialerError("Неизвестный результат звонка.")
    rows = store.rows(
        "SELECT * FROM dialer_queue_items WHERE id=? AND session_id=?", (item_id, session_id),
    )
    if not rows:
        raise DialerError("Клиент не найден в очереди.", 404)
    item = rows[0]
    if result in {"answered", "failed", "voicemail"} and item["status"] != "awaiting_confirmation":
        raise DialerError("Результат звонка уже изменился. Обновите очередь.", 409)
    if result in {"skipped", "postponed"} and item["status"] not in {"pending", "error", "awaiting_confirmation"}:
        raise DialerError("Состояние клиента уже изменилось. Обновите очередь.", 409)
    if result == "retry":
        new_status = "pending"
        stored_result = "retry"
    elif result == "failed":
        new_status = "no_answer"
        stored_result = "failed"
    else:
        new_status = result
        stored_result = result
    with store.db() as conn:
        # Compare the state read by this request inside the UPDATE. A second
        # tab must not overwrite a result that another request already saved.
        updated = conn.execute(
            """UPDATE dialer_queue_items SET status=?,last_result=?,updated_at=CURRENT_TIMESTAMP
               WHERE id=? AND session_id=? AND status=?
               AND COALESCE(last_call_id,'')=COALESCE(?,'')
               AND NOT EXISTS (
                   SELECT 1 FROM dialer_queue_items other
                   WHERE other.session_id=? AND other.id<>?
                   AND other.status IN ('starting','calling','connected','awaiting_confirmation')
               )""",
            (new_status, stored_result, item_id, session_id, item["status"],
             item.get("last_call_id"), session_id, item_id),
        )
        if updated.rowcount != 1:
            raise DialerError("Очередь уже изменилась. Обновите её и повторите действие.", 409)
        if item.get("last_call_id"):
            conn.execute(
                """UPDATE dialer_call_attempts SET status='completed',result=?,finished_at=CURRENT_TIMESTAMP,
                   updated_at=CURRENT_TIMESTAMP WHERE call_id=?""",
                (stored_result, item["last_call_id"]),
            )
        changed = conn.execute(
            "UPDATE dialer_sessions SET status=?,updated_at=CURRENT_TIMESTAMP WHERE id=? AND status IN ('active','paused')",
            ("paused" if result == "answered" else "active", session_id),
        )
        if changed.rowcount != 1:
            raise DialerError("Очередь уже завершена.", 409)
        if note:
            # Preserve a note entered while resuming a queue from the old UI.
            conn.execute("INSERT INTO dialer_workplace_sessions(session_id) VALUES (?) ON CONFLICT(session_id) DO NOTHING", (session_id,))
        workplace = _queue_workplace_comment(conn, session_id, item_id, stored_result, note)
    if not workplace:
        await _comment(item, str(session["manager_name"]), stored_result)
    session = _owned_session(session_id, telegram_id)
    if result != "answered" and int(session["auto_advance"]):
        return await start_next(session_id, telegram_id)
    _complete_if_exhausted(session_id)
    return session_payload(session_id, telegram_id)


def cancel(session_id: str, telegram_id: int) -> dict:
    _owned_session(session_id, telegram_id)
    store.execute(
        "UPDATE dialer_sessions SET status='cancelled',updated_at=CURRENT_TIMESTAMP WHERE id=?",
        (session_id,),
    )
    return session_payload(session_id, telegram_id)


async def _apply_callback(data: dict) -> bool:
    call_id = str(data.get("callid") or data.get("call_id") or data.get("callId") or "").strip()
    if not call_id:
        return False
    attempts = store.rows(
        "SELECT * FROM dialer_call_attempts WHERE call_id=? LIMIT 1", (call_id,),
    )
    if not attempts:
        return False
    attempt = attempts[0]
    command = str(data.get("cmd") or "").strip().lower()
    event_type = str(data.get("type") or "").strip()
    direction = str(data.get("direction") or "").strip().lower()
    history_status = str(data.get("status") or "").strip()
    fingerprint = json.dumps(
        [call_id, command, event_type, direction, history_status, str(data.get("start") or ""), str(data.get("duration") or "")],
        ensure_ascii=False, separators=(",", ":"),
    )
    event_key = hashlib.sha256(fingerprint.encode()).hexdigest()
    result = HISTORY_RESULT.get(history_status.casefold(), "no_answer")
    try:
        duration = max(0, int(float(data.get("duration") or 0)))
    except (TypeError, ValueError, OverflowError):
        duration = 0
    # Recording the event and applying it are one transaction. An old attempt
    # may finish in history, but only the current call can change the queue.
    with store.db() as conn:
        inserted = conn.execute(
            """INSERT INTO dialer_call_events(event_key,call_id,command,event_type,direction,status)
               VALUES(?,?,?,?,?,?) ON CONFLICT(event_key) DO NOTHING""",
            (event_key, call_id, command, event_type, direction, history_status),
        )
        if inserted.rowcount != 1:
            return True
        if command == "event" and event_type.upper() == "ACCEPTED":
            connected = conn.execute(
                """UPDATE dialer_call_attempts SET status='connected',connected_at=COALESCE(connected_at,CURRENT_TIMESTAMP),
                   updated_at=CURRENT_TIMESTAMP WHERE call_id=? AND status IN ('starting','calling','connected')""",
                (call_id,),
            )
            if connected.rowcount:
                conn.execute(
                    """UPDATE dialer_queue_items SET status='connected',updated_at=CURRENT_TIMESTAMP
                       WHERE id=? AND last_call_id=? AND status='calling'""",
                    (attempt["item_id"], call_id),
                )
            return True
        if command != "history":
            return True
        completed = conn.execute(
            """UPDATE dialer_call_attempts SET status='completed',result=?,duration_seconds=?,
               finished_at=CURRENT_TIMESTAMP,updated_at=CURRENT_TIMESTAMP
               WHERE call_id=? AND status IN ('starting','calling','connected')""",
            (history_status or result, duration, call_id),
        )
        if completed.rowcount != 1:
            return True
        updated = conn.execute(
            """UPDATE dialer_queue_items SET status=?,last_result=?,updated_at=CURRENT_TIMESTAMP
               WHERE id=? AND last_call_id=? AND status IN ('calling','connected')""",
            (result, history_status or result, attempt["item_id"], call_id),
        )
        if updated.rowcount != 1:
            return True
        conn.execute(
            "UPDATE dialer_sessions SET status=?,updated_at=CURRENT_TIMESTAMP WHERE id=? AND status IN ('active','paused')",
            ("paused" if result == "awaiting_confirmation" else "active", attempt["session_id"]),
        )
        workplace = _queue_workplace_comment(conn, str(attempt["session_id"]), int(attempt["item_id"]), result, "")
    if result != "awaiting_confirmation":
        item = store.rows("SELECT * FROM dialer_queue_items WHERE id=?", (attempt["item_id"],))[0]
        session = _owned_session(str(attempt["session_id"]))
        if not workplace:
            await _comment(item, str(session["manager_name"]), result)
        if int(session["auto_advance"]) and session["status"] in {"active", "paused"}:
            try:
                await start_next(str(attempt["session_id"]))
            except DialerError:
                logger.exception("Dialer automatic next call failed session=%s", attempt["session_id"])
        _complete_if_exhausted(str(attempt["session_id"]))
    return True


def _callback_payload(data: dict) -> dict:
    # Store only call metadata, never webhook credentials or arbitrary fields.
    return {
        "callid": str(data.get("callid") or data.get("call_id") or data.get("callId") or "").strip(),
        "cmd": str(data.get("cmd") or "").strip().lower(),
        "type": str(data.get("type") or "").strip(),
        "direction": str(data.get("direction") or "").strip().lower(),
        "status": str(data.get("status") or "").strip(),
        "start": str(data.get("start") or ""),
        "duration": str(data.get("duration") or ""),
    }


async def process_callback(data: dict) -> bool:
    payload = _callback_payload(data)
    call_id = payload["callid"]
    if not call_id:
        return False
    fingerprint = json.dumps(list(payload.values()), ensure_ascii=False, separators=(",", ":"))
    event_key = hashlib.sha256(fingerprint.encode()).hexdigest()
    attempts = store.rows("SELECT id FROM dialer_call_attempts WHERE call_id=? LIMIT 1", (call_id,))
    if not attempts:
        if payload["cmd"] != "history" and not (payload["cmd"] == "event" and payload["type"].upper() == "ACCEPTED"):
            return False
        with store.db() as conn:
            conn.execute(
                """INSERT INTO dialer_pending_callbacks(event_key,call_id,payload,received_at)
                   SELECT ?,?,?,? WHERE EXISTS (
                       SELECT 1 FROM dialer_call_attempts WHERE status='starting' AND call_id IS NULL
                   ) ON CONFLICT(event_key) DO NOTHING""",
                (event_key, call_id, json.dumps(payload, ensure_ascii=False), int(system_time.time())),
            )
        # The HTTP response may have bound the call while we were saving it.
        attempts = store.rows("SELECT id FROM dialer_call_attempts WHERE call_id=? LIMIT 1", (call_id,))
        if not attempts:
            return bool(store.rows("SELECT 1 FROM dialer_pending_callbacks WHERE event_key=?", (event_key,)))
    handled = await _apply_callback(payload)
    if handled:
        store.execute("DELETE FROM dialer_pending_callbacks WHERE event_key=?", (event_key,))
    return handled


async def replay_pending_callbacks() -> None:
    # Unrelated telephony calls buffered during the HTTP window expire. Bound
    # events survive retries and process restarts until successfully handled.
    store.execute(
        """DELETE FROM dialer_pending_callbacks WHERE received_at<? AND NOT EXISTS (
               SELECT 1 FROM dialer_call_attempts a WHERE a.call_id=dialer_pending_callbacks.call_id
           )""",
        (int(system_time.time()) - 3600,),
    )
    pending = store.rows(
        """SELECT p.payload FROM dialer_pending_callbacks p
           WHERE EXISTS (SELECT 1 FROM dialer_call_attempts a WHERE a.call_id=p.call_id)
           ORDER BY p.received_at,p.event_key LIMIT 100"""
    )
    for row in pending:
        try:
            await process_callback(json.loads(row["payload"]))
        except Exception:
            logger.exception("Dialer pending callback will be retried")


async def callback_recovery_loop() -> None:
    while True:
        try:
            await replay_pending_callbacks()
            await deliver_pending_comments()
        except Exception:
            logger.exception("Dialer callback recovery temporarily unavailable")
        await asyncio.sleep(2)


def _queue_workplace_comment(conn, session_id: str, item_id: int, result: str, note: str) -> bool:
    if not conn.execute("SELECT 1 FROM dialer_workplace_sessions WHERE session_id=?", (session_id,)).fetchone():
        return False
    labels = {"answered": "клиент ответил", "failed": "недозвон", "no_answer": "недозвон",
              "busy": "занято", "unavailable": "номер недоступен", "voicemail": "автоответчик"}
    if result not in labels:
        return True
    item = dict(conn.execute("SELECT * FROM dialer_queue_items WHERE id=?", (item_id,)).fetchone())
    session = dict(conn.execute("SELECT * FROM dialer_sessions WHERE id=?", (session_id,)).fetchone())
    key = hashlib.sha256(f"{session_id}:{item_id}:{item.get('last_call_id')}:{result}".encode()).hexdigest()
    stamp = datetime.now(ZoneInfo("Europe/Moscow")).strftime("%d.%m")
    body = f"{stamp} ({session['manager_name']}) — {labels[result]}" + (f". {note}" if note else "")
    conn.execute("""INSERT INTO dialer_comment_outbox(event_key,session_id,item_id,entity_id,body)
        VALUES(?,?,?,?,?) ON CONFLICT(event_key) DO NOTHING""", (key, session_id, item_id, item["entity_id"], body))
    return True


async def deliver_pending_comments(session_id: str | None = None) -> None:
    now = int(system_time.time())
    where = " AND o.session_id=?" if session_id else ""
    params = (now, now, session_id) if session_id else (now, now)
    rows = store.rows("""SELECT o.*,q.entity_type FROM dialer_comment_outbox o JOIN dialer_queue_items q ON q.id=o.item_id
        WHERE ((o.status='pending' AND o.next_attempt<=?) OR (o.status='sending' AND o.leased_until<=?))"""
        + where + " ORDER BY event_key LIMIT 20", params)
    for row in rows:
        with store.db() as conn:
            claimed = conn.execute("""UPDATE dialer_comment_outbox SET status='sending',leased_until=?,attempts=attempts+1
                WHERE event_key=? AND ((status='pending' AND next_attempt<=?) OR (status='sending' AND leased_until<=?))""",
                (now + 120, row["event_key"], now, now))
        if claimed.rowcount != 1:
            continue
        try:
            await asyncio.wait_for(BitrixClient().add_crm_timeline_comment(row["entity_type"], row["entity_id"], row["body"]), timeout=8)
        except Exception:
            store.execute("""UPDATE dialer_comment_outbox SET status='pending',next_attempt=?,last_error=?
                WHERE event_key=?""", (now + min(300, 2 ** min(int(row["attempts"]) + 1, 8)),
                "Битрикс не подтвердил запись. Комментарий сохранён локально и будет отправлен повторно.", row["event_key"]))
        else:
            store.execute("UPDATE dialer_comment_outbox SET status='sent',last_error='' WHERE event_key=?", (row["event_key"],))


def set_auto_advance(session_id: str, telegram_id: int, enabled: bool) -> dict:
    _owned_session(session_id, telegram_id)
    with store.db() as conn:
        changed = conn.execute("""UPDATE dialer_sessions SET auto_advance=?,updated_at=CURRENT_TIMESTAMP
            WHERE id=? AND telegram_id=? AND status IN ('active','paused')""", (int(enabled), session_id, telegram_id))
        if changed.rowcount != 1:
            raise DialerError("Очередь уже завершена.", 409)
    return session_payload(session_id, telegram_id)


def _complete_if_exhausted(session_id: str) -> None:
    store.execute("""UPDATE dialer_sessions SET status='completed',updated_at=CURRENT_TIMESTAMP
        WHERE id=? AND status IN ('active','paused') AND NOT EXISTS (
            SELECT 1 FROM dialer_queue_items WHERE session_id=?
            AND status IN ('pending','error','starting','calling','connected','awaiting_confirmation'))""",
        (session_id, session_id))
