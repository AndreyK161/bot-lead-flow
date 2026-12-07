"""Private manager-mode Planner API mounted inside Lead Flow."""
from __future__ import annotations

import asyncio
import logging
import hashlib
import time
from datetime import date
from pathlib import Path

from fastapi import Body, Cookie, Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
import httpx

from apps.bot.backend.config import get_settings
from apps.bot.backend import dialer, planner_access as access_registry

from .leads import DealWorkplace, LeadWorkplace
from apps.bot.backend.bitrix_client import BitrixApiError

from .auth import InvalidInitData, InvalidTelegramLogin, issue_web_session, validate_init_data, validate_login_widget, validate_web_session
from .integrations import CRM_STATUS, PlannerCRM
from .models import StageChangeInput, WorkplaceDialerInput, DialerAutoInput, LeadDialerInput, DecisionInput, DialerResultInput, DialerSessionInput, EmployeeInput, EmployeePatch, GoalInput, MoveInput, PlanInput, TaskInput, TaskPatch, TimerInput
from .storage_errors import DATABASE_ERRORS, INTEGRITY_ERRORS
from .store import configured_store, DomainError, Store, today

WORKDAY = {"start": "10:00", "end": "19:00", "timezone": "Europe/Moscow", "reminders_enabled": False}
logger = logging.getLogger(__name__)
CRM_CACHE_SECONDS = 60
_crm_cache: dict[tuple[int, str], tuple[float, dict]] = {}
_performance_cache: dict[tuple[int, str, str], tuple[float, dict]] = {}
_sales_statistics_cache: dict[tuple[int, str, str], tuple[float, dict]] = {}
_web_identity_cache: dict[str, tuple[float, dict]] = {}
WEB_IDENTITY_CACHE_SECONDS = 15
TELEGRAM_SESSION_COOKIE = "planner_telegram_session"

CACHE_MAX_ENTRIES = 512


def _prune_cache(cache: dict, ttl: float) -> None:
    now = time.monotonic()
    for key, (created, _) in list(cache.items()):
        if now - created >= ttl:
            del cache[key]


def _cache_get(cache: dict, key, ttl: float):
    _prune_cache(cache, ttl)
    entry = cache.get(key)
    return entry[1] if entry is not None else None


def _cache_put(cache: dict, key, value: dict, ttl: float) -> None:
    _prune_cache(cache, ttl)
    cache.pop(key, None)
    while len(cache) >= CACHE_MAX_ENTRIES:
        del cache[next(iter(cache))]
    cache[key] = (time.monotonic(), value)



static_path = Path(__file__).resolve().parent.parent / "static"
# Configuration is deliberately not loaded at import time: the main test suite
# patches it after import. No database is opened before initialize().
store = Store(Path("data/manager_planner.sqlite3"))


def initialize() -> None:
    """Create/migrate only the isolated Lead Flow planner database."""
    global store
    settings = get_settings()
    configured_path = Path(settings.manager_planner_database_path)
    database_url = str(getattr(settings, "manager_planner_database_url", "") or "").strip()
    if store.database_url != database_url or (not database_url and store.path != configured_path):
        store = configured_store(configured_path, database_url)
    store.initialize()


def create_app() -> FastAPI:
    app = FastAPI(title="План дня · Lead Flow", docs_url=None, redoc_url=None, openapi_url=None)
    app.state.store = store

    @app.exception_handler(DomainError)
    async def domain_error(request, exc):
        return JSONResponse({"detail": exc.message}, status_code=exc.status)

    async def conflict(request, exc):
        return JSONResponse({"detail": "Запись уже существует или конфликтует с другим изменением. Обновите данные."}, status_code=409)

    async def database_error(request, exc):
        return JSONResponse({"detail": "Хранилище временно недоступно. Повторите позже."}, status_code=503)

    for error_class in DATABASE_ERRORS:
        app.add_exception_handler(error_class, database_error)
    for error_class in INTEGRITY_ERRORS:
        app.add_exception_handler(error_class, conflict)

    @app.exception_handler(RequestValidationError)
    async def invalid_input(request, exc):
        return JSONResponse({"detail": "Проверьте заполнение полей и допустимые значения."}, status_code=422)

    @app.middleware("http")
    async def security_headers(request, call_next):
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Cache-Control"] = "no-store"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; script-src 'self' https://telegram.org; style-src 'self' 'unsafe-inline'; "
            "img-src 'self' data:; connect-src 'self'; object-src 'none'; base-uri 'none'; "
            "frame-src https://oauth.telegram.org https://telegram.org; "
            "frame-ancestors 'self' https://web.telegram.org https://*.telegram.org"
        )
        return response

    def telegram_actor(telegram_id: int) -> dict:
        identity = access_registry.authorized_identity(telegram_id)
        if identity is None:
            raise HTTPException(403, "Доступ к Planner пока не открыт.")
        user = store.actor(telegram_id)
        if identity["role"] == "owner":
            # The owner deliberately shares one Telegram account between the
            # manager and supervisor views. The selected mode is persisted by
            # the bot and is authoritative; never accept a client role flag.
            if access_registry.owner_ui_mode(telegram_id) == "supervisor":
                user = {**user, "role": "supervisor"}
            return user
        if identity["role"] != "owner" and user["role"] != identity["role"]:
            raise HTTPException(403, "Роль Planner не совпадает с перенесённой ролью.")
        if identity["role"] == "manager" and str(user.get("bitrix_id") or "") != str(identity["bitrix_user_id"] or ""):
            raise HTTPException(403, "Привязка менеджера к Bitrix не совпадает.")
        return user

    @app.get("/api/auth/telegram/config")
    async def telegram_auth_config():
        settings = get_settings()
        username = settings.telegram_bot_username.strip().lstrip("@")
        if not username:
            raise HTTPException(503, "Вход через Telegram пока не настроен.")
        return {
            "bot_username": username,
            "auth_url": settings.planner_public_url.rstrip("/") + "/manager/api/auth/telegram/callback",
        }

    @app.post("/api/auth/telegram")
    async def telegram_auth(payload: dict = Body(...)):
        settings = get_settings()
        try:
            telegram_id = validate_login_widget(
                payload, settings.telegram_bot_token,
                max_age=settings.telegram_login_max_age_seconds,
            )
        except InvalidTelegramLogin as exc:
            raise HTTPException(401, str(exc)) from None
        telegram_actor(telegram_id)
        return {
            "access_token": issue_web_session(
                telegram_id, settings.telegram_bot_token,
                ttl=settings.telegram_web_session_seconds,
            ),
            "token_type": "telegram",
            "expires_in": settings.telegram_web_session_seconds,
        }

    @app.get("/api/auth/telegram/callback")
    async def telegram_auth_callback(request: Request):
        settings = get_settings()
        payload = dict(request.query_params)
        try:
            telegram_id = validate_login_widget(
                payload, settings.telegram_bot_token,
                max_age=settings.telegram_login_max_age_seconds,
            )
            telegram_actor(telegram_id)
        except (InvalidTelegramLogin, HTTPException):
            return RedirectResponse("/manager/?telegram_error=auth", status_code=303)
        session = issue_web_session(
            telegram_id, settings.telegram_bot_token,
            ttl=settings.telegram_web_session_seconds,
        )
        response = RedirectResponse("/manager/", status_code=303)
        response.set_cookie(
            TELEGRAM_SESSION_COOKIE, session,
            max_age=settings.telegram_web_session_seconds,
            httponly=True, secure=True, samesite="lax", path="/manager",
        )
        return response

    async def actor(
        authorization: str | None = Header(default=None),
        telegram_session: str | None = Cookie(default=None, alias=TELEGRAM_SESSION_COOKIE),
    ):
        settings = get_settings()
        if authorization and authorization.startswith("tma "):
            try:
                telegram_id = validate_init_data(authorization[4:], settings.telegram_bot_token)
            except InvalidInitData as exc:
                raise HTTPException(401, str(exc)) from None
            return telegram_actor(telegram_id)
        if authorization and authorization.startswith("tgweb "):
            try:
                telegram_id = validate_web_session(authorization[6:].strip(), settings.telegram_bot_token)
            except InvalidTelegramLogin as exc:
                raise HTTPException(401, str(exc)) from None
            return telegram_actor(telegram_id)
        # Explicit credentials select the identity; cookies are used only
        # when no Authorization header was supplied. Never fall back on failure.
        if telegram_session and authorization is None:
            try:
                telegram_id = validate_web_session(telegram_session, settings.telegram_bot_token)
            except InvalidTelegramLogin as exc:
                raise HTTPException(401, str(exc)) from None
            return telegram_actor(telegram_id)
        if not authorization or not authorization.startswith("Bearer "):
            raise HTTPException(401, "Войдите через Telegram, Lead Flow или откройте приложение из бота.")
        if not settings.leadflow_web_auth_url:
            raise HTTPException(503, "Веб-вход Planner пока не включён.")
        token = authorization[7:].strip()
        if not token:
            raise HTTPException(401, "Токен входа отсутствует.")
        cache_key = hashlib.sha256(token.encode()).hexdigest()
        web_user = _cache_get(_web_identity_cache, cache_key, WEB_IDENTITY_CACHE_SECONDS)
        if web_user is None:
            try:
                async with httpx.AsyncClient(timeout=settings.leadflow_web_auth_timeout_seconds) as client:
                    response = await client.get(
                        settings.leadflow_web_auth_url,
                        headers={"Authorization": f"Bearer {token}"},
                    )
            except httpx.RequestError:
                raise HTTPException(503, "Сервис авторизации Lead Flow временно недоступен.") from None
            if response.status_code == 401:
                raise HTTPException(401, "Сессия истекла. Войдите снова.")
            if response.status_code != 200:
                raise HTTPException(403, "Доступ к Planner не подтверждён.")
            try:
                web_user = response.json()
            except ValueError:
                raise HTTPException(502, "Сервис авторизации вернул некорректный ответ.") from None
            if not isinstance(web_user, dict) or not web_user.get("is_active"):
                raise HTTPException(403, "Учётная запись отключена.")
            _cache_put(_web_identity_cache, cache_key, web_user, WEB_IDENTITY_CACHE_SECONDS)
        web_user_id = web_user.get("id")
        if type(web_user_id) is not int or not 0 < web_user_id < 2**63:
            raise HTTPException(502, "Сервис авторизации вернул некорректный ID аккаунта.")
        role = str(web_user.get("role") or "")
        with store.connection() as connection:
            if role == "manager":
                bitrix_id = str(web_user.get("bitrix_user_id") or "")
                row = connection.execute(
                    "SELECT * FROM employees WHERE role='manager' AND active=1 AND bitrix_id=?",
                    (bitrix_id,),
                ).fetchone() if bitrix_id else None
            elif role in {"admin", "supervisor"}:
                bindings = getattr(settings, "planner_web_supervisor_bindings", {})
                telegram_id = bindings.get(str(web_user_id))
                row = connection.execute(
                    "SELECT * FROM employees WHERE role='supervisor' AND active=1 AND telegram_id=?",
                    (telegram_id,),
                ).fetchone() if telegram_id else None
            else:
                row = None
        if row is None:
            raise HTTPException(403, "Учётная запись Lead Flow не привязана к сотруднику Planner.")
        user = dict(row)
        user["name"] = str(web_user.get("full_name") or user["name"])
        user["web_user_id"] = web_user_id
        user["auth_transport"] = "web"
        return user

    @app.get("/api/auth/telegram/session")
    async def telegram_auth_session(user=Depends(actor)):
        return {"authenticated": True, "telegram_id": user.get("telegram_id")}

    @app.post("/api/auth/logout")
    async def auth_logout():
        response = JSONResponse({"ok": True})
        response.delete_cookie(TELEGRAM_SESSION_COOKIE, path="/manager")
        return response

    async def sync_plan_tasks(user: dict, plan: dict) -> None:
        if plan["status"] == "closed":
            return
        employee = store.employee(user, plan["employee_id"])
        if not employee.get("bitrix_id"):
            return
        try:
            external = await PlannerCRM().tasks(int(employee["bitrix_id"]), plan["day"])
            store.sync_external_tasks(plan["id"], external)
        except Exception:
            # Bitrix availability never blocks the employee's manual plan.
            logger.exception(
                "Planner Bitrix task sync failed employee_id=%s day=%s",
                employee["id"], plan["day"],
            )

    @app.get("/api/me")
    def me(user=Depends(actor)):
        return {"user": user, "today": today(), "timezone": "Europe/Moscow", "workday": WORKDAY, "crm": CRM_STATUS}

    @app.get("/healthz", include_in_schema=False)
    def health():
        try:
            with store.connection() as connection:
                connection.execute("SELECT 1 FROM plans LIMIT 1").fetchone()
        except DATABASE_ERRORS:
            return JSONResponse({"status": "unavailable"}, status_code=503)
        return {"status": "ok"}

    @app.get("/api/employees")
    def employees(user=Depends(actor)):
        return store.employees(user)

    @app.get("/api/distributions")
    def distributions(employee_id: int | None = None, user=Depends(actor)):
        from .sync import distribution_notices
        return distribution_notices(store, user, employee_id)

    @app.post("/api/employees", status_code=201)
    def add_employee(body: EmployeeInput, user=Depends(actor)):
        return store.save_employee(user, body.model_dump())

    @app.patch("/api/employees/{employee_id}")
    def edit_employee(employee_id: int, body: EmployeePatch, user=Depends(actor)):
        return store.save_employee(user, body.model_dump(), employee_id)

    @app.get("/api/plans")
    def plans(employee_id: int | None = None, day: date | None = None, user=Depends(actor)):
        return store.list_plans(user, employee_id, day.isoformat() if day else None)

    @app.post("/api/plans", status_code=201)
    async def add_plan(body: PlanInput, user=Depends(actor)):
        result = store.create_plan(user, body.day.isoformat(), body.employee_id, body.from_previous)
        await sync_plan_tasks(user, result)
        return store.get_plan(user, result["id"])

    @app.get("/api/plans/{plan_id}")
    async def plan(plan_id: int, user=Depends(actor)):
        result = store.get_plan(user, plan_id)
        await sync_plan_tasks(user, result)
        return store.get_plan(user, plan_id)

    async def lead_operation(operation):
        try:
            return await asyncio.wait_for(operation, timeout=12)
        except (BitrixApiError, TimeoutError):
            raise HTTPException(503, "Битрикс24 временно недоступен. Повторите загрузку.") from None

    def lead_employee(user, employee_id):
        employee = store.employee(user, employee_id)
        if not employee.get("bitrix_id"):
            raise HTTPException(409, "Сотрудник не привязан к Битрикс24.")
        return int(employee["bitrix_id"])

    @app.get("/api/leads")
    async def leads(employee_id: int | None = None, stage: str | None = Query(None, max_length=100),
                    start: int = Query(0, ge=0, le=1000000), q: str = Query("", max_length=200), user=Depends(actor)):
        bitrix_id = lead_employee(user, employee_id)
        return await lead_operation(LeadWorkplace().listing(bitrix_id, stage, start, q.strip()))

    @app.get("/api/leads/{lead_id}")
    async def lead_detail(lead_id: int, employee_id: int | None = None, user=Depends(actor)):
        bitrix_id = lead_employee(user, employee_id)
        if lead_id <= 0:
            raise HTTPException(404, "Лид не найден.")
        return await lead_operation(LeadWorkplace().detail(bitrix_id, lead_id))

    @app.get("/api/leads/{lead_id}/qualification")
    async def lead_qualification(lead_id: int, user=Depends(actor)):
        bitrix_id = lead_employee(user, None)
        if lead_id <= 0:
            raise HTTPException(404, "Лид не найден.")
        return await lead_operation(LeadWorkplace().qualification(bitrix_id, lead_id))

    @app.get("/api/deals")
    async def deals(employee_id: int | None = None, stage: str | None = Query(None, max_length=100),
                    start: int = Query(0, ge=0, le=1000000), q: str = Query("", max_length=200), user=Depends(actor)):
        bitrix_id = lead_employee(user, employee_id)
        return await lead_operation(DealWorkplace().listing(bitrix_id, stage, start, q.strip()))

    @app.get("/api/deals/{deal_id}")
    async def deal_detail(deal_id: int, employee_id: int | None = None, user=Depends(actor)):
        bitrix_id = lead_employee(user, employee_id)
        if deal_id <= 0:
            raise HTTPException(404, "Сделка не найдена.")
        return await lead_operation(DealWorkplace().detail(bitrix_id, deal_id))

    async def change_crm_stage(service, entity_id, body, user):
        bitrix_id = lead_employee(user, None)
        if entity_id <= 0:
            raise HTTPException(404, "Клиент не найден.")
        try:
            return await asyncio.wait_for(service.move_stage(bitrix_id, entity_id, body.stage_id,
                body.expected_stage_id, body.expected_updated_at,
                qualification=body.qualification.model_dump() if body.qualification else None), timeout=12)
        except (BitrixApiError, TimeoutError):
            raise HTTPException(503, "Битрикс не подтвердил изменение. Обновите карточку перед повторной отправкой.") from None

    @app.post("/api/leads/{lead_id}/stage")
    async def lead_stage(lead_id: int, body: StageChangeInput, user=Depends(actor)):
        return await change_crm_stage(LeadWorkplace(), lead_id, body, user)

    @app.post("/api/deals/{deal_id}/stage")
    async def deal_stage(deal_id: int, body: StageChangeInput, user=Depends(actor)):
        return await change_crm_stage(DealWorkplace(), deal_id, body, user)

    @app.get("/api/crm/summary")
    async def crm_summary(employee_id: int | None = None, day: date | None = None, user=Depends(actor)):
        employee = store.employee(user, employee_id)
        selected_day = (day or date.fromisoformat(today())).isoformat()
        if not employee.get("bitrix_id"):
            return {
                "available": False, "day": selected_day,
                "message": "Сотрудник не привязан к Bitrix24.",
            }
        key = (int(employee["bitrix_id"]), selected_day)
        cached = _cache_get(_crm_cache, key, CRM_CACHE_SECONDS)
        if cached is not None:
            return cached
        try:
            result = await PlannerCRM().summary(key[0], key[1])
        except Exception:
            logger.exception("Planner CRM summary failed bitrix_id=%s day=%s", *key)
            return {
                "available": False, "day": selected_day,
                "message": "Bitrix24 временно недоступен. План продолжает работать.",
            }
        _cache_put(_crm_cache, key, result, CRM_CACHE_SECONDS)
        return result

    @app.get("/api/crm/performance")
    async def crm_performance(
        employee_id: int | None = None,
        start: date | None = None,
        end: date | None = None,
        user=Depends(actor),
    ):
        # Store.employee enforces ownership: managers can only resolve themselves.
        employee = store.employee(user, employee_id)
        last_day = end or date.fromisoformat(today())
        first_day = start or last_day
        if first_day > last_day or (last_day - first_day).days > 366:
            raise HTTPException(400, "Выберите корректный период не больше 367 дней.")
        period = {"start": first_day.isoformat(), "end": last_day.isoformat()}
        if not employee.get("bitrix_id"):
            return {
                "available": False, "period": period,
                "message": "Сотрудник не привязан к Bitrix24.",
            }
        key = (int(employee["bitrix_id"]), period["start"], period["end"])
        cached = _cache_get(_performance_cache, key, CRM_CACHE_SECONDS)
        if cached is not None:
            return cached
        try:
            result = await PlannerCRM().performance(*key)
        except Exception:
            logger.exception(
                "Planner CRM performance failed bitrix_id=%s start=%s end=%s", *key,
            )
            return {
                "available": False, "period": period,
                "message": "Bitrix24 временно недоступен. Повторите загрузку позже.",
            }
        result["employee"] = {"id": employee["id"], "name": employee["name"]}
        _cache_put(_performance_cache, key, result, CRM_CACHE_SECONDS)
        return result

    @app.get("/api/sales/statistics")
    async def sales_statistics(start: date, end: date, employee_id: int | None = None,
                               refresh: bool = False, user=Depends(actor)):
        employee = store.employee(user, employee_id)
        if start > end or (end-start).days > 366 or end > date.fromisoformat(today()):
            raise HTTPException(400, "Выберите прошедший или текущий период не больше 367 дней.")
        if not employee.get("bitrix_id"):
            return {"available": False, "period": {"start": start.isoformat(), "end": end.isoformat()},
                    "message": "Сотрудник не привязан к Битрикс24."}
        key = (int(employee["bitrix_id"]), start.isoformat(), end.isoformat())
        result = None if refresh else _cache_get(_sales_statistics_cache, key, CRM_CACHE_SECONDS)
        if result is None:
            from .sales_statistics import SalesStatistics
            result = await SalesStatistics().collect(key[0], start, end)
            if result["available"] and not result["errors"]:
                _cache_put(_sales_statistics_cache, key, result, CRM_CACHE_SECONDS)
        return {**result, "employee": {"id": employee["id"], "name": employee["name"]}}

    def dialer_actor_id(user):
        value = user.get("telegram_id")
        if not value:
            raise HTTPException(409, "Для звонков привяжите Telegram к вашей учётной записи.")
        return int(value)

    @app.get("/api/leads/dialer/config")
    def lead_dialer_config(user=Depends(actor)):
        bitrix_id = lead_employee(user, None)
        if not user.get("telegram_id"):
            return {"available": False, "message": "Для звонков привяжите Telegram к вашей учётной записи."}
        try:
            dialer._dialer_config(str(bitrix_id))
        except dialer.DialerError as exc:
            return {"available": False, "message": exc.message}
        return {"available": True, "message": "Звонок поступит на ваш телефон МегаФона, затем клиенту."}

    @app.post("/api/leads/dialer/sessions", status_code=201)
    async def lead_dialer_create(body: LeadDialerInput, user=Depends(actor)):
        bitrix_id = lead_employee(user, None)
        try:
            day = date.fromisoformat(today())
            return await dialer.create_session(
                telegram_id=dialer_actor_id(user), bitrix_user_id=str(bitrix_id), manager_name=user["name"],
                entity_type="lead", date_from=day, date_to=day, category_id=None, stage_ids=[],
                auto_advance=body.auto_advance, lead_ids=[str(value) for value in body.lead_ids],
            )
        except dialer.DialerError as exc:
            raise HTTPException(exc.status, exc.message) from None
        except BitrixApiError:
            raise HTTPException(503, "Не удалось загрузить лиды из Битрикса. Очередь не создана.") from None

    @app.post("/api/dialer/workplace/sessions", status_code=201)
    async def workplace_dialer_create(body: WorkplaceDialerInput, user=Depends(actor)):
        bitrix_id = lead_employee(user, None)
        try:
            day = date.fromisoformat(today())
            return await dialer.create_session(
                telegram_id=dialer_actor_id(user), bitrix_user_id=str(bitrix_id), manager_name=user["name"],
                entity_type=body.entity_type, date_from=day, date_to=day,
                category_id=str(get_settings().track_deal_category_id) if body.entity_type == "deal" else None,
                stage_ids=[], auto_advance=body.auto_advance,
                entity_ids=[str(value) for value in body.entity_ids],
            )
        except dialer.DialerError as exc:
            raise HTTPException(exc.status, exc.message) from None
        except BitrixApiError:
            raise HTTPException(503, "Не удалось загрузить клиентов из Битрикса. Очередь не создана.") from None

    @app.post("/api/dialer/sessions/{session_id}/auto")
    def dialer_auto(session_id: str, body: DialerAutoInput, user=Depends(actor)):
        try:
            return dialer.set_auto_advance(session_id, dialer_actor_id(user), body.enabled)
        except dialer.DialerError as exc:
            raise HTTPException(exc.status, exc.message) from None

    @app.get("/api/dialer/filters")
    async def dialer_filters(user=Depends(actor)):
        try:
            return await dialer.filters()
        except Exception:
            logger.exception("Dialer filters failed")
            raise HTTPException(502, "Не удалось получить стадии из Bitrix24.") from None

    @app.get("/api/dialer/session")
    def dialer_session(user=Depends(actor)):
        return dialer.current_session(dialer_actor_id(user))

    @app.post("/api/dialer/sessions", status_code=201)
    async def create_dialer_session(body: DialerSessionInput, user=Depends(actor)):
        employee = store.employee(user, body.employee_id)
        if not employee.get("bitrix_id"):
            raise HTTPException(409, "Менеджер не привязан к пользователю Bitrix24.")
        try:
            return await dialer.create_session(
                telegram_id=dialer_actor_id(user),
                bitrix_user_id=str(employee["bitrix_id"]),
                manager_name=str(employee["name"]),
                entity_type=body.entity_type,
                date_from=body.date_from,
                date_to=body.date_to,
                category_id=body.category_id,
                stage_ids=body.stage_ids,
                auto_advance=body.auto_advance,
            )
        except dialer.DialerError as exc:
            raise HTTPException(exc.status, exc.message) from None

    @app.post("/api/dialer/sessions/{session_id}/start")
    async def start_dialer_session(session_id: str, user=Depends(actor)):
        try:
            return await dialer.start_next(session_id, dialer_actor_id(user))
        except dialer.DialerError as exc:
            raise HTTPException(exc.status, exc.message) from None

    @app.post("/api/dialer/sessions/{session_id}/result")
    async def dialer_result(session_id: str, body: DialerResultInput, user=Depends(actor)):
        try:
            return await dialer.resolve(
                session_id, body.item_id, body.result, dialer_actor_id(user), note=body.comment,
            )
        except dialer.DialerError as exc:
            raise HTTPException(exc.status, exc.message) from None

    @app.post("/api/dialer/sessions/{session_id}/cancel")
    def cancel_dialer_session(session_id: str, user=Depends(actor)):
        try:
            return dialer.cancel(session_id, dialer_actor_id(user))
        except dialer.DialerError as exc:
            raise HTTPException(exc.status, exc.message) from None

    @app.post("/api/plans/{plan_id}/approve")
    def approve(plan_id: int, user=Depends(actor)):
        return store.approve_plan(user, plan_id)

    @app.post("/api/plans/{plan_id}/confirm")
    def confirm(plan_id: int, user=Depends(actor)):
        return store.confirm_plan(user, plan_id)

    @app.post("/api/plans/{plan_id}/close")
    def close(plan_id: int, user=Depends(actor)):
        return store.close_plan(user, plan_id)

    @app.get("/api/plans/{plan_id}/report")
    def report(plan_id: int, user=Depends(actor)):
        return store.report(user, plan_id)

    @app.get("/api/plans/{plan_id}/history")
    def history(plan_id: int, user=Depends(actor)):
        return store.history(user, plan_id)

    @app.post("/api/plans/{plan_id}/tasks", status_code=201)
    def add_task(plan_id: int, body: TaskInput, user=Depends(actor)):
        return store.add_task(user, plan_id, body.model_dump())

    @app.patch("/api/tasks/{task_id}")
    def edit_task(task_id: int, body: TaskPatch, user=Depends(actor)):
        return store.patch_task(user, task_id, body.model_dump(exclude_unset=True))

    @app.post("/api/tasks/{task_id}/timer")
    def timer(task_id: int, body: TimerInput, user=Depends(actor)):
        return store.timer(user, task_id, body.action)

    @app.post("/api/tasks/{task_id}/move")
    def move(task_id: int, body: MoveInput, user=Depends(actor)):
        return store.move(user, task_id, body.day.isoformat(), body.reason, body.revision)

    @app.post("/api/tasks/{task_id}/requests", status_code=201)
    def goal_request(task_id: int, body: GoalInput, user=Depends(actor)):
        return store.request_goal(user, task_id, body.model_dump())

    @app.get("/api/requests")
    def requests(user=Depends(actor)):
        return store.requests(user)

    @app.post("/api/requests/{request_id}/decision")
    def decision(request_id: int, body: DecisionInput, user=Depends(actor)):
        return store.decide(user, request_id, body.decision, body.comment)

    from .outreach.api import register as register_outreach
    register_outreach(app, actor, lambda: store)

    if static_path.is_dir():
        app.mount("/", StaticFiles(directory=static_path, html=True), name="planner-web")
    return app


app = create_app()
