"""Authenticated accompaniment routes. All CRM operations here are reads."""
import asyncio
from datetime import date
import hashlib
import json
import logging
import re
import time
from typing import Annotated, Literal
from uuid import UUID, uuid4

from fastapi import Depends, Query
from pydantic import Field, field_validator
from apps.bot.backend.bitrix_client import BitrixApiError
from apps.bot.backend.telegram_client import validate_private_recipient, TelegramRecipientUnavailable, TelegramRecipientCheckFailed
from ..models import Input, Id
from ..store import DomainError
from .store import CareStore, encoded, today
from .crm import CareCRM
from .distribution import balance, PERIODS, STAGES

logger = logging.getLogger(__name__)


class Referral(Input):
    name: Annotated[str, Field(max_length=160)] = ""
    phone: Annotated[str, Field(min_length=1, max_length=80)]

    @field_validator("phone")
    @classmethod
    def valid_phone(cls, value):
        digits = re.sub(r"\D", "", value)
        if not re.fullmatch(r"\+?[0-9() .-]+", value) or not 10 <= len(digits) <= 15:
            raise ValueError("Invalid phone")
        return value


class CallInput(Input):
    request_key: UUID
    call_date: date
    result: Literal["reached", "missed", "not_called"]
    previous_contact: bool = False
    previous_date: date | None = None
    recommendations: Literal["not_discussed", "discussed", "promised", "given"] = "not_discussed"
    comment: Annotated[str, Field(max_length=5000)] = ""
    referrals: list[Referral] = Field(default_factory=list, max_length=20)


class Restriction(Input):
    blocked: bool
    reason: Annotated[str, Field(max_length=500)] = ""


class Profile(Input):
    sales_owner: Annotated[str, Field(max_length=160)] = ""
    report_group: Literal["main", "separate"] = "main"
    distribution_enabled: bool = False
    can_confirm: bool = False


class AccessInput(Input):
    enabled: bool


class Calculation(Input):
    period: int
    dates: list[date] = Field(min_length=3, max_length=20)
    stage_ids: list[Literal["IN_PROCESS", "PROCESSED", "NEW"]] = Field(min_length=1, max_length=3)
    employee_ids: list[Id] = Field(min_length=1, max_length=4)


class ReplaceDate(Input):
    day: date


class Confirm(Input):
    variant_index: Annotated[int, Field(strict=True, ge=0, le=5)]


def get_care(planner):
    if not hasattr(planner, "_outreach"):
        planner._outreach = CareStore(planner)
    care = planner._outreach
    care.initialize()
    return care


async def sync_clients(care, actor=None):
    actor = actor or {"id": 0, "name": "Система", "role": "supervisor"}
    run_id = str(uuid4())
    with care.connection(True) as db:
        now = int(time.time())
        active = db.execute("SELECT 1 FROM sync_runs WHERE status='running' AND started_at>?", (now-600,)).fetchone()
        if active:
            raise DomainError("Синхронизация уже выполняется.", 409)
        db.execute("UPDATE sync_runs SET status='interrupted',finished_at=?,message='Предыдущая попытка прервана' WHERE status='running'", (now,))
        db.execute("INSERT INTO sync_runs(id,started_at,status) VALUES(?,?,'running')", (run_id, now))
    try:
        clients = await asyncio.wait_for(CareCRM().clients(), timeout=300)
        result = await asyncio.to_thread(care.sync_snapshot, actor, clients)
    except BaseException:
        with care.connection(True) as db:
            db.execute("UPDATE sync_runs SET status='error',finished_at=?,message=? WHERE id=?", (int(time.time()), "Синхронизация не завершена. Рабочие данные сохранены.", run_id))
        raise
    with care.connection(True) as db:
        db.execute("UPDATE sync_runs SET status='done',finished_at=?,records=? WHERE id=?", (int(time.time()), len(clients), run_id))
    return result


async def sync_loop(planner, interval=900):
    care = await asyncio.to_thread(get_care, planner)
    while True:
        try:
            await sync_clients(care)
        except asyncio.CancelledError:
            raise
        except Exception as error:
            # Never log credential-bearing provider responses.
            logger.warning("Outreach synchronization failed: %s", type(error).__name__)
        await asyncio.sleep(interval)


def register(app, actor_dependency, planner_provider):
    def storage():
        return get_care(planner_provider())

    def permission(care, actor):
        if actor["role"] != "supervisor" and not care.profile(actor)["can_confirm"]:
            raise DomainError("Для подтверждения распределения нужны отдельные права.", 403)

    def managers(care, ids):
        # Use the same employee identity and Bitrix binding as the rest of Planner.
        with care.planner.connection() as db:
            rows = {row["id"]: dict(row) for row in db.execute("SELECT id,name,bitrix_id FROM employees WHERE active=1 AND role='manager'")}
        with care.connection() as db:
            enabled = {row["employee_id"] for row in db.execute("SELECT employee_id FROM profiles WHERE distribution_enabled=1")}
        if len(set(ids)) != len(ids) or any(i not in rows or i not in enabled or not rows[i]["bitrix_id"] for i in ids):
            raise DomainError("Проверьте участников распределения и их привязку к Битриксу.", 422)
        return [rows[i] for i in ids]

    async def crm_read(operation):
        try:
            return await asyncio.wait_for(operation, timeout=90)
        except (BitrixApiError, TimeoutError):
            raise DomainError("Не удалось прочитать данные Битрикса. Попробуйте позже.", 503) from None

    @app.get("/api/outreach/config")
    def config(user=Depends(actor_dependency), care=Depends(storage)):
        return {"today": today(), "profile": care.profile(user), "periods": PERIODS, "stages": STAGES,
                "can_confirm": user["role"] == "supervisor" or bool(care.profile(user)["can_confirm"])}

    @app.get("/api/outreach/clients")
    def clients(view: Literal["all", "planned", "queue"] = "all", q: str = Query("", max_length=200),
                owner: str = Query("", max_length=160), stage: str = Query("", max_length=160), mine: bool = False,
                offset: int = Query(0, ge=0, le=1000000), user=Depends(actor_dependency), care=Depends(storage)):
        return care.listing(user, view=view, search=q, owner=owner, stage=stage, offset=offset, mine=mine)

    @app.get("/api/outreach/export")
    def export(view: Literal["all", "planned", "queue"] = "all", q: str = Query("", max_length=200),
               owner: str = Query("", max_length=160), stage: str = Query("", max_length=160), mine: bool = False,
               user=Depends(actor_dependency), care=Depends(storage)):
        data = care.listing(user, view=view, search=q, owner=owner, stage=stage, mine=mine, limit=None)
        rows = [["ID сделки", "Клиент", "Телефон", "Продажник", "Стадия", "Регион", "Следующий контакт", "Статус"]]
        rows += [[row["id"], row["name"], row["phone"], row["sales_owner"], row["stage"], row["region"], row["task"]["next_date"] or "", row["task"]["label"]] for row in data["items"]]
        return {"rows": rows}

    @app.get("/api/outreach/clients/{client_id}")
    def detail(client_id: str, user=Depends(actor_dependency), care=Depends(storage)):
        return care.detail(user, client_id)

    @app.post("/api/outreach/clients/{client_id}/claim")
    def claim(client_id: str, user=Depends(actor_dependency), care=Depends(storage)):
        return care.claim(user, client_id)

    @app.delete("/api/outreach/clients/{client_id}/claim")
    def release(client_id: str, user=Depends(actor_dependency), care=Depends(storage)):
        return care.claim(user, client_id, release=True)

    @app.post("/api/outreach/clients/{client_id}/calls", status_code=201)
    def call(client_id: str, body: CallInput, user=Depends(actor_dependency), care=Depends(storage)):
        return care.save_call(user, client_id, body.model_dump(mode="json"))

    @app.patch("/api/outreach/clients/{client_id}/restriction")
    def restriction(client_id: str, body: Restriction, user=Depends(actor_dependency), care=Depends(storage)):
        return care.restriction(user, client_id, body.blocked, body.reason)

    @app.get("/api/outreach/referrals")
    def referrals(offset: int = Query(0, ge=0, le=1000000), q: str = Query("", max_length=200), user=Depends(actor_dependency), care=Depends(storage)):
        return care.referrals(user, offset, q)

    @app.get("/api/outreach/stats")
    def stats(start: date, end: date, user=Depends(actor_dependency), care=Depends(storage)):
        return care.stats(user, start.isoformat(), end.isoformat())

    @app.get("/api/outreach/staff")
    def staff(user=Depends(actor_dependency), care=Depends(storage)):
        return {"items": care.staff(user)}

    @app.patch("/api/outreach/staff/{employee_id}")
    def profile(employee_id: int, body: Profile, user=Depends(actor_dependency), care=Depends(storage)):
        return care.save_profile(user, employee_id, body.model_dump())

    @app.post("/api/outreach/staff/{employee_id}/access")
    async def access(employee_id: int, body: AccessInput, user=Depends(actor_dependency), care=Depends(storage)):
        care.supervisor(user)
        with care.planner.connection() as db:
            person = db.execute("SELECT id,name,telegram_id,bitrix_id,active,role FROM employees WHERE id=?", (employee_id,)).fetchone()
        if not person or person["role"] != "manager" or not person["telegram_id"] or not person["bitrix_id"] or body.enabled and not person["active"]:
            raise DomainError("Для входа нужен активный менеджер с Telegram ID и ID Битрикса. Укажите их в разделе сотрудников.", 422)
        if body.enabled:
            try:
                await validate_private_recipient(person["telegram_id"])
            except TelegramRecipientUnavailable as error:
                raise DomainError(str(error), 422) from None
            except TelegramRecipientCheckFailed as error:
                raise DomainError(str(error), 503) from None
            with care.planner.connection() as db:
                current = db.execute("SELECT id,name,telegram_id,bitrix_id,active,role FROM employees WHERE id=?", (employee_id,)).fetchone()
            if current is None or dict(current) != dict(person):
                raise DomainError("Данные сотрудника изменились во время проверки. Обновите список и повторите действие.", 409)
        from apps.bot.backend import store as registry
        # A supervisor can grant only manager access, never replace owner/supervisor identities.
        with registry.db() as db:
            row = db.execute("""INSERT INTO planner_access(telegram_id,bitrix_user_id,display_name,role,active,login_enabled,source,updated_at)
                VALUES(?,?,?,'manager',?,?,'workplace-access',CURRENT_TIMESTAMP)
                ON CONFLICT(telegram_id) DO UPDATE SET bitrix_user_id=excluded.bitrix_user_id,display_name=excluded.display_name,
                active=excluded.active,login_enabled=excluded.login_enabled,source=excluded.source,updated_at=CURRENT_TIMESTAMP
                WHERE planner_access.role='manager' RETURNING telegram_id""",
                (person["telegram_id"], str(person["bitrix_id"]), person["name"], int(person["active"]), int(body.enabled))).fetchone()
            if row is None:
                raise DomainError("Этот Telegram ID имеет привилегированную роль. Изменять её здесь нельзя.", 409)
        with care.connection(True) as db:
            care.event(db, user, "manager_login_changed", employee_id, {"enabled": body.enabled})
        return {"ok": True}

    @app.post("/api/outreach/sync", status_code=202)
    async def sync(user=Depends(actor_dependency), care=Depends(storage)):
        care.supervisor(user)
        running = getattr(app.state, "outreach_sync_task", None)
        if running is not None and not running.done():
            return {"ok": True, "started": True}
        async def run():
            try:
                await sync_clients(care, user)
            except asyncio.CancelledError:
                raise
            except Exception as error:
                logger.warning("Manual outreach synchronization failed: %s", type(error).__name__)
        app.state.outreach_sync_task = asyncio.create_task(run(), name="outreach_manual_sync")
        return {"ok": True, "started": True}

    @app.get("/api/outreach/distributions")
    def distributions(user=Depends(actor_dependency), care=Depends(storage)):
        with care.connection() as db:
            rows = [dict(row) for row in db.execute("SELECT * FROM distributions ORDER BY confirmed_at DESC LIMIT 100")]
        if user["role"] != "supervisor":
            for row in rows:
                payload = json.loads(row["payload"])
                payload["variant"]["assignments"] = [a for a in payload["variant"]["assignments"] if a["employee_id"] == user["id"]]
                payload.pop("leads", None)
                payload.pop("managers", None)
                row["payload"] = encoded(payload)
        return {"items": [{**row, "payload": json.loads(row["payload"])} for row in rows]}

    @app.get("/api/outreach/participants")
    def participants(user=Depends(actor_dependency), care=Depends(storage)):
        with care.planner.connection() as db:
            rows = [dict(row) for row in db.execute("SELECT id,name,bitrix_id FROM employees WHERE active=1 AND role='manager' ORDER BY name")]
        with care.connection() as db:
            enabled = {row["employee_id"] for row in db.execute("SELECT employee_id FROM profiles WHERE distribution_enabled=1")}
        return {"items": [row for row in rows if row["id"] in enabled and row["bitrix_id"]]}

    async def calculate(care, user, dates, stages, selected_managers):
        rows = await crm_read(CareCRM().distribution_leads(dates, stages))
        counts = {day: sum(row["created_date"] == day for row in rows) for day in dates}
        result = await asyncio.to_thread(balance, counts, selected_managers)
        payload = {"dates": dates, "stage_ids": stages, "managers": selected_managers, "leads": rows,
            "counts": counts, **result}
        calculation_id = str(uuid4())
        with care.connection(True) as db:
            db.execute("INSERT INTO calculations VALUES(?,?,?,?,?)", (calculation_id, user["id"], today(), int(time.time())+1800, encoded(payload)))
        return {"id": calculation_id, **{key: value for key, value in payload.items() if key != "leads"}}

    @app.post("/api/outreach/distributions/calculate")
    async def calculation(body: Calculation, user=Depends(actor_dependency), care=Depends(storage)):
        permission(care, user)
        dates = sorted(day.isoformat() for day in body.dates)
        if body.period not in PERIODS or len(dates) != body.period or len(set(dates)) != len(dates) or any(day >= today() for day in dates) or len(set(body.stage_ids)) != len(body.stage_ids):
            raise DomainError("Выберите допустимый период, неповторяющиеся прошедшие даты и стадии.", 422)
        return await calculate(care, user, dates, body.stage_ids, managers(care, body.employee_ids))

    def read_calculation(care, user, calculation_id):
        with care.connection() as db:
            row = db.execute("SELECT * FROM calculations WHERE id=?", (calculation_id,)).fetchone()
        if not row or user["role"] != "supervisor" and row["employee_id"] != user["id"]:
            raise DomainError("Расчёт не найден.", 404)
        if row["workday"] != today() or row["expires_at"] < time.time():
            raise DomainError("Расчёт устарел. Рассчитайте распределение заново.", 409)
        return dict(row), json.loads(row["payload"])

    @app.post("/api/outreach/distributions/{calculation_id}/replace-date")
    async def replace_date(calculation_id: str, body: ReplaceDate, user=Depends(actor_dependency), care=Depends(storage)):
        permission(care, user)
        _, payload = read_calculation(care, user, calculation_id)
        empty = [day for day in payload["dates"] if payload["counts"][day] == 0]
        replacement = body.day.isoformat()
        if not empty or replacement >= today() or replacement in payload["dates"]:
            raise DomainError("Выберите другую прошедшую дату для замены пустой.", 422)
        dates = sorted([day for day in payload["dates"] if day != empty[0]]+[replacement])
        return await calculate(care, user, dates, payload["stage_ids"], managers(care, [row["id"] for row in payload["managers"]]))

    @app.post("/api/outreach/distributions/{calculation_id}/confirm", status_code=201)
    async def confirm(calculation_id: str, body: Confirm, user=Depends(actor_dependency), care=Depends(storage)):
        permission(care, user)
        row, payload = read_calculation(care, user, calculation_id)
        with care.connection() as db:
            prior = db.execute("SELECT * FROM distributions WHERE calculation_id=?", (calculation_id,)).fetchone()
        if prior:
            saved = json.loads(prior["payload"])
            if saved["variant_index"] != body.variant_index:
                raise DomainError("Этот расчёт уже подтверждён с другим вариантом.", 409)
            return {"ok": True, "id": prior["id"], "duplicate": True}
        if body.variant_index >= len(payload["variants"]):
            raise DomainError("Вариант расчёта не найден.", 422)
        current = managers(care, [manager["id"] for manager in payload["managers"]])
        if current != payload["managers"]:
            raise DomainError("Состав участников изменился. Повторите расчёт.", 409)
        active_users = await crm_read(CareCRM().client._call_all("user.get", {"FILTER": {"ACTIVE": True}}))
        active_ids = {str(user["ID"]) for user in active_users if user.get("ACTIVE") not in (False, "N", 0)}
        if any(str(manager["bitrix_id"]) not in active_ids for manager in current):
            raise DomainError("Получатель больше не активен в Битриксе. Повторите расчёт.", 409)
        fresh = await crm_read(CareCRM().distribution_leads(payload["dates"], payload["stage_ids"]))
        if encoded(fresh) != encoded(payload["leads"]):
            raise DomainError("Лиды в Битриксе изменились. Повторите расчёт.", 409)
        saved = {"dates": payload["dates"], "stage_ids": payload["stage_ids"], "managers": current,
            "leads": fresh, "variant_index": body.variant_index, "variant": payload["variants"][body.variant_index]}
        run_id = str(uuid4())
        with care.connection(True) as db:
            # Permission may have been revoked during the CRM requests.
            if user["role"] != "supervisor":
                allowed = db.execute("SELECT can_confirm FROM profiles WHERE employee_id=?", (user["id"],)).fetchone()
                if not allowed or not allowed["can_confirm"]:
                    raise DomainError("Право подтверждения распределения отозвано.", 403)
            if care.database_url:
                current_staff = {person["id"]: dict(person) for person in db.execute(
                    "SELECT id,name,bitrix_id FROM planner.employees WHERE active=1 AND role='manager'")}
            else:
                with care.planner.connection() as planner_db:
                    current_staff = {person["id"]: dict(person) for person in planner_db.execute(
                        "SELECT id,name,bitrix_id FROM employees WHERE active=1 AND role='manager'")}
            enabled = {person["employee_id"] for person in db.execute("SELECT employee_id FROM profiles WHERE distribution_enabled=1")}
            if any(person["id"] not in enabled or current_staff.get(person["id"]) != person for person in payload["managers"]):
                raise DomainError("Участники распределения изменились. Повторите расчёт.", 409)
            # Recheck after network reads; one immutable run per Moscow workday.
            prior = db.execute("SELECT * FROM distributions WHERE workday=?", (today(),)).fetchone()
            if prior:
                if prior["calculation_id"] == calculation_id and json.loads(prior["payload"])["variant_index"] == body.variant_index:
                    return {"ok": True, "id": prior["id"], "duplicate": True}
                raise DomainError("На сегодня уже подтверждено распределение.", 409)
            if row["expires_at"] < time.time() or row["workday"] != today():
                raise DomainError("Расчёт устарел. Повторите расчёт.", 409)
            db.execute("INSERT INTO distributions VALUES(?,?,?,?,?,?)", (run_id, calculation_id, today(), user["id"], int(time.time()), encoded(saved)))
            care.event(db, user, "distribution_confirmed", run_id, {"calculation_id": calculation_id, "variant_index": body.variant_index})
        return {"ok": True, "id": run_id, "duplicate": False}
