"""Client-care ledger. PostgreSQL uses its own outreach schema, never planner tables.

SQLite is supported only alongside the existing local SQLite development setup.
All writes serialize claim/check/save steps; CRM synchronization never replaces history.
"""
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from pathlib import Path
import hashlib
import json
import re
import sqlite3
import threading
import time
from uuid import uuid4
from zoneinfo import ZoneInfo

from ..store import DomainError

MOSCOW = ZoneInfo("Europe/Moscow")
LOCK = 718245019605


def today():
    return datetime.now(MOSCOW).date().isoformat()


def encoded(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def call_status(client, latest, day=None):
    day = day or today()
    if client["do_not_contact"]:
        return {"kind": "stopped", "label": "Не звонить", "next_date": None}
    if not client["sales_owner"]:
        return {"kind": "review" if client["sales_owner_raw"] else "queue",
                "label": "Уточнить продажника" if client["sales_owner_raw"] else "Общая очередь", "next_date": None}
    next_day = day if not latest else None
    if latest and latest["result"] in {"reached", "missed"}:
        next_day = (date.fromisoformat(latest["call_date"]) + timedelta(days=30 if latest["result"] == "reached" else 2)).isoformat()
    if next_day is None:
        return {"kind": "review", "label": "Требует уточнения", "next_date": None}
    kind = "overdue" if next_day < day else "today" if next_day == day else "planned"
    return {"kind": kind, "label": {"overdue": "Просрочен", "today": "Сегодня", "planned": "Запланирован"}[kind], "next_date": next_day}


SCHEMA = [
    """CREATE TABLE IF NOT EXISTS metadata (singleton BIGINT PRIMARY KEY CHECK(singleton=1), version BIGINT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS clients (
        id TEXT PRIMARY KEY, contact_id TEXT NOT NULL DEFAULT '', name TEXT NOT NULL, phone TEXT NOT NULL DEFAULT '',
        region TEXT NOT NULL DEFAULT '', stage TEXT NOT NULL DEFAULT '', sales_owner TEXT NOT NULL DEFAULT '',
        sales_owner_raw TEXT NOT NULL DEFAULT '', sales_owner_id TEXT NOT NULL DEFAULT '', crm_responsible_id TEXT NOT NULL DEFAULT '',
        crm_url TEXT NOT NULL DEFAULT '', in_funnel BIGINT NOT NULL DEFAULT 1,
        do_not_contact BIGINT NOT NULL DEFAULT 0, restriction_reason TEXT NOT NULL DEFAULT '',
        claimed_by BIGINT, claimed_name TEXT NOT NULL DEFAULT '', claimed_until BIGINT NOT NULL DEFAULT 0,
        synced_at BIGINT NOT NULL DEFAULT 0)""",
    """CREATE TABLE IF NOT EXISTS calls (
        id TEXT PRIMARY KEY, client_id TEXT NOT NULL REFERENCES clients(id), employee_id BIGINT NOT NULL,
        employee_name TEXT NOT NULL, report_group TEXT NOT NULL, call_date TEXT NOT NULL,
        result TEXT NOT NULL CHECK(result IN ('reached','missed','not_called')), stage_at_call TEXT NOT NULL,
        previous_contact BIGINT NOT NULL DEFAULT 0, previous_date TEXT,
        recommendations TEXT NOT NULL, comment TEXT NOT NULL, created_at BIGINT NOT NULL,
        request_key TEXT NOT NULL, payload_hash TEXT NOT NULL, UNIQUE(employee_id,request_key))""",
    "CREATE INDEX IF NOT EXISTS calls_client_date ON calls(client_id,call_date DESC,created_at DESC,id)",
    "CREATE INDEX IF NOT EXISTS calls_period ON calls(call_date,employee_id)",
    """CREATE TABLE IF NOT EXISTS referrals (
        id TEXT PRIMARY KEY, client_id TEXT NOT NULL REFERENCES clients(id), call_id TEXT NOT NULL REFERENCES calls(id),
        employee_id BIGINT NOT NULL, employee_name TEXT NOT NULL, report_group TEXT NOT NULL,
        name TEXT NOT NULL, phone TEXT NOT NULL, given_date TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'new')""",
    """CREATE TABLE IF NOT EXISTS profiles (
        employee_id BIGINT PRIMARY KEY, sales_owner TEXT NOT NULL DEFAULT '', report_group TEXT NOT NULL DEFAULT 'main',
        distribution_enabled BIGINT NOT NULL DEFAULT 0, can_confirm BIGINT NOT NULL DEFAULT 0)""",
    """CREATE TABLE IF NOT EXISTS events (
        id TEXT PRIMARY KEY, employee_id BIGINT NOT NULL, action TEXT NOT NULL,
        entity_id TEXT NOT NULL, payload TEXT NOT NULL, created_at BIGINT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS sync_runs (
        id TEXT PRIMARY KEY, started_at BIGINT NOT NULL, finished_at BIGINT,
        status TEXT NOT NULL, records BIGINT NOT NULL DEFAULT 0, message TEXT NOT NULL DEFAULT '')""",
    """CREATE TABLE IF NOT EXISTS calculations (
        id TEXT PRIMARY KEY, employee_id BIGINT NOT NULL, workday TEXT NOT NULL,
        expires_at BIGINT NOT NULL, payload TEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS distributions (
        id TEXT PRIMARY KEY, calculation_id TEXT NOT NULL UNIQUE REFERENCES calculations(id), workday TEXT NOT NULL UNIQUE,
        employee_id BIGINT NOT NULL, confirmed_at BIGINT NOT NULL, payload TEXT NOT NULL)""",
]


class CareStore:
    def __init__(self, planner):
        self.planner = planner
        self.database_url = planner.database_url
        self.path = None if self.database_url else planner.path.with_name(planner.path.stem + '-outreach.sqlite3')
        self._ready = False
        self._init_lock = threading.Lock()

    @contextmanager
    def connection(self, write=False, bootstrap=False):
        if self.database_url:
            import psycopg
            from psycopg.rows import dict_row
            from ..postgres import _Queries
            with psycopg.connect(self.database_url, row_factory=dict_row, connect_timeout=5) as conn:
                conn.execute("SET TRANSACTION ISOLATION LEVEL READ COMMITTED " + ("READ WRITE" if write else "READ ONLY"))
                conn.execute("SET LOCAL lock_timeout='10s'")
                conn.execute("SET LOCAL statement_timeout='30s'")
                if write:
                    conn.execute("SELECT pg_advisory_xact_lock(%s)", (LOCK,))
                if bootstrap:
                    conn.execute("CREATE SCHEMA IF NOT EXISTS outreach")
                conn.execute("SET LOCAL search_path TO outreach, pg_catalog")
                yield _Queries(conn)
        else:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            conn = sqlite3.connect(self.path, timeout=10)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA foreign_keys=ON")
            try:
                conn.execute("BEGIN IMMEDIATE" if write else "BEGIN")
                yield conn
                conn.commit()
            except BaseException:
                conn.rollback()
                raise
            finally:
                conn.close()

    def initialize(self):
        with self._init_lock:
            if self._ready:
                return
            with self.connection(True, bootstrap=True) as db:
                if self.database_url:
                    names = {row["relname"] for row in db.execute("SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname='outreach' AND c.relkind IN ('r','p','v','m','f')")}
                    expected = {"metadata", "clients", "calls", "referrals", "profiles", "events", "sync_runs", "calculations", "distributions"}
                    if names and names != expected:
                        raise RuntimeError("Outreach requires its own empty PostgreSQL schema")
                for sql in SCHEMA:
                    db.execute(sql)
                if self.database_url:
                    db.execute("""CREATE OR REPLACE FUNCTION reject_immutable_change() RETURNS trigger LANGUAGE plpgsql AS $$
                        BEGIN RAISE EXCEPTION 'Immutable outreach snapshot' USING ERRCODE='23514'; END; $$""")
                    for table in ("distributions", "events"):
                        trigger = "immutable_"+table
                        if not db.execute("SELECT 1 FROM pg_trigger t JOIN pg_class c ON c.oid=t.tgrelid JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname='outreach' AND t.tgname=?", (trigger,)).fetchone():
                            db.execute(f"CREATE TRIGGER {trigger} BEFORE UPDATE OR DELETE OR TRUNCATE ON {table} FOR EACH STATEMENT EXECUTE FUNCTION reject_immutable_change()")
                else:
                    for table in ("distributions", "events"):
                        for operation in ("UPDATE", "DELETE"):
                            db.execute(f"CREATE TRIGGER IF NOT EXISTS immutable_{table}_{operation.lower()} BEFORE {operation} ON {table} BEGIN SELECT RAISE(ABORT,'Immutable outreach snapshot'); END")
                db.execute("INSERT INTO metadata(singleton,version) VALUES(1,1) ON CONFLICT(singleton) DO NOTHING")
                if db.execute("SELECT version FROM metadata WHERE singleton=1").fetchone()["version"] != 1:
                    raise RuntimeError("Unsupported outreach schema version")
            self._ready = True

    @staticmethod
    def supervisor(actor):
        if actor["role"] != "supervisor":
            raise DomainError("Действие доступно руководителю.", 403)

    @staticmethod
    def event(db, actor, action, entity_id, payload):
        db.execute("INSERT INTO events VALUES(?,?,?,?,?,?)", (str(uuid4()), actor["id"], action, str(entity_id), encoded(payload), int(time.time())))

    @staticmethod
    def client(db, client_id, active=True):
        row = db.execute("SELECT * FROM clients WHERE id=?" + (" AND in_funnel=1" if active else ""), (client_id,)).fetchone()
        if row is None:
            raise DomainError("Клиент не найден или вышел из воронки сопровождения.", 404)
        return dict(row)

    def profile(self, actor):
        with self.connection() as db:
            row = db.execute("SELECT * FROM profiles WHERE employee_id=?", (actor["id"],)).fetchone()
        return dict(row) if row else {"employee_id": actor["id"], "sales_owner": "", "report_group": "main", "distribution_enabled": 0, "can_confirm": 0}

    def staff(self, actor):
        self.supervisor(actor)
        with self.planner.connection() as db:
            employees = [dict(row) for row in db.execute("SELECT id,name,telegram_id,bitrix_id,active,role FROM employees ORDER BY name")]
        with self.connection() as db:
            profiles = {row["employee_id"]: dict(row) for row in db.execute("SELECT * FROM profiles")}
        return [{**employee, **profiles.get(employee["id"], {"sales_owner": "", "report_group": "main", "distribution_enabled": 0, "can_confirm": 0})} for employee in employees]

    def save_profile(self, actor, employee_id, data):
        self.supervisor(actor)
        with self.planner.connection() as db:
            employee = db.execute("SELECT id,bitrix_id FROM employees WHERE id=? AND active=1", (employee_id,)).fetchone()
        if not employee:
            raise DomainError("Активный сотрудник не найден.", 404)
        if data["distribution_enabled"] and not employee["bitrix_id"]:
            raise DomainError("Сначала укажите ID Битрикса в разделе сотрудников.", 422)
        with self.connection(True) as db:
            db.execute("""INSERT INTO profiles(employee_id,sales_owner,report_group,distribution_enabled,can_confirm)
                VALUES(?,?,?,?,?) ON CONFLICT(employee_id) DO UPDATE SET sales_owner=excluded.sales_owner,
                report_group=excluded.report_group,distribution_enabled=excluded.distribution_enabled,can_confirm=excluded.can_confirm""",
                (employee_id, data["sales_owner"], data["report_group"], int(data["distribution_enabled"]), int(data["can_confirm"])))
            self.event(db, actor, "profile_saved", employee_id, data)
        return {"ok": True}

    def listing(self, actor, *, view="all", search="", owner="", stage="", offset=0, mine=False, limit=50):
        # Latest handover explicitly permits browsing other salespeople's clients.
        with self.connection() as db:
            rows = [dict(row) for row in db.execute("""SELECT c.*, lc.id AS last_call_id, lc.call_date AS last_call_date,
                lc.result AS last_result, lc.employee_name AS last_employee_name
                FROM clients c LEFT JOIN calls lc ON lc.id=(SELECT ca.id FROM calls ca WHERE ca.client_id=c.id
                ORDER BY ca.call_date DESC,ca.created_at DESC,ca.id DESC LIMIT 1) WHERE c.in_funnel=1 ORDER BY c.name,c.id""")]
            last_sync = db.execute("SELECT * FROM sync_runs ORDER BY started_at DESC,id DESC LIMIT 1").fetchone()
        owners = sorted({row["sales_owner"] for row in rows if row["sales_owner"]})
        stages = sorted({row["stage"] for row in rows if row["stage"]})
        profile = self.profile(actor)
        filtered = []
        for row in rows:
            latest = {"call_date": row["last_call_date"], "result": row["last_result"]} if row["last_call_id"] else None
            row["task"] = call_status(row, latest)
            row["claimed"] = bool(row["claimed_by"] and row["claimed_by"] != actor["id"] and row["claimed_until"] > time.time())
            if mine and not ((actor.get("bitrix_id") and row["sales_owner_id"] == str(actor["bitrix_id"])) or (profile["sales_owner"] and row["sales_owner"] == profile["sales_owner"])):
                continue
            if owner and row["sales_owner"] != owner or stage and row["stage"] != stage:
                continue
            text_match = search.casefold() in " ".join(str(row[key]) for key in ("id", "name", "phone", "region")).casefold()
            digits = re.sub(r"\D", "", search)
            phone_match = len(digits) >= 3 and digits in re.sub(r"\D", "", row["phone"])
            if not text_match and not phone_match:
                continue
            if view == "planned" and row["task"]["kind"] not in {"today", "overdue", "planned"}:
                continue
            if view == "queue" and row["task"]["kind"] != "queue":
                continue
            filtered.append(row)
        if view == "planned":
            filtered.sort(key=lambda row: (row["task"]["next_date"], row["name"], row["id"]))
        return {"items": filtered[offset:offset+limit] if limit is not None else filtered, "total": len(filtered), "next": offset+limit if limit is not None and offset+limit < len(filtered) else None,
                "owners": owners, "stages": stages, "today": today(), "sync": dict(last_sync) if last_sync else None}

    def detail(self, actor, client_id):
        with self.connection() as db:
            client = self.client(db, client_id)
            calls = [dict(row) for row in db.execute("SELECT * FROM calls WHERE client_id=? ORDER BY call_date DESC,created_at DESC,id DESC LIMIT 200", (client_id,))]
            referrals = [dict(row) for row in db.execute("SELECT * FROM referrals WHERE client_id=? ORDER BY given_date DESC,id DESC LIMIT 200", (client_id,))]
        client["task"] = call_status(client, calls[0] if calls else None)
        return {"client": client, "calls": calls, "referrals": referrals, "today": today()}

    def claim(self, actor, client_id, release=False):
        with self.connection(True) as db:
            client = self.client(db, client_id)
            now = int(time.time())
            if release:
                db.execute("UPDATE clients SET claimed_by=NULL,claimed_name='',claimed_until=0 WHERE id=? AND claimed_by=?", (client_id, actor["id"]))
            else:
                if client["do_not_contact"]:
                    raise DomainError("Для клиента действует запрет звонков.", 409)
                if client["claimed_by"] and client["claimed_by"] != actor["id"] and client["claimed_until"] > now:
                    raise DomainError("Клиент уже в работе у коллеги. Выберите другого.", 409)
                db.execute("UPDATE clients SET claimed_by=?,claimed_name=?,claimed_until=? WHERE id=?", (actor["id"], actor["name"], now+900, client_id))
        return {"ok": True, "claimed_until": 0 if release else now+900}

    def save_call(self, actor, client_id, data):
        payload_hash = hashlib.sha256(encoded({"client_id": client_id, **data}).encode()).hexdigest()
        profile = self.profile(actor)
        with self.connection(True) as db:
            duplicate = db.execute("SELECT id,payload_hash FROM calls WHERE employee_id=? AND request_key=?", (actor["id"], data["request_key"])).fetchone()
            if duplicate:
                if duplicate["payload_hash"] != payload_hash:
                    raise DomainError("Этот запрос уже сохранён с другими данными. Обновите карточку.", 409)
                return {"ok": True, "id": duplicate["id"], "duplicate": True}
            client = self.client(db, client_id)
            if client["do_not_contact"]:
                raise DomainError("Для клиента действует запрет звонков.", 409)
            if client["claimed_by"] != actor["id"] or client["claimed_until"] <= time.time():
                raise DomainError("Закрепление карточки истекло. Откройте её для работы повторно.", 409)
            if data["call_date"] > today() or data.get("previous_date") and data["previous_date"] > data["call_date"]:
                raise DomainError("Проверьте даты общения.", 422)
            if data["result"] == "not_called" and not data["previous_contact"]:
                raise DomainError("Для «Не звонил» подтвердите предыдущее общение по этой теме.", 422)
            call_id = str(uuid4())
            db.execute("INSERT INTO calls VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (
                call_id, client_id, actor["id"], actor["name"], profile["report_group"], data["call_date"], data["result"], client["stage"],
                int(data["previous_contact"]), data.get("previous_date"), data["recommendations"], data["comment"], time.time_ns()//1000,
                data["request_key"], payload_hash,
            ))
            for referral in data["referrals"]:
                db.execute("INSERT INTO referrals VALUES(?,?,?,?,?,?,?,?,?,'new')", (str(uuid4()), client_id, call_id,
                    actor["id"], actor["name"], profile["report_group"], referral["name"], referral["phone"], data["call_date"]))
            if data["result"] == "not_called":
                db.execute("UPDATE clients SET do_not_contact=1,restriction_reason=? WHERE id=?", ("Ранее общались по этой теме; повторно не беспокоить", client_id))
            db.execute("UPDATE clients SET claimed_by=NULL,claimed_name='',claimed_until=0 WHERE id=?", (client_id,))
            self.event(db, actor, "call_saved", client_id, {"call_id": call_id, "result": data["result"], "referrals": len(data["referrals"])})
        return {"ok": True, "id": call_id, "duplicate": False}

    def restriction(self, actor, client_id, blocked, reason):
        with self.connection(True) as db:
            client = self.client(db, client_id)
            if not blocked:
                self.supervisor(actor)
            if blocked and not reason.strip():
                raise DomainError("Укажите причину запрета звонков.", 422)
            db.execute("UPDATE clients SET do_not_contact=?,restriction_reason=?,claimed_by=NULL,claimed_name='',claimed_until=0 WHERE id=?", (int(blocked), reason, client_id))
            self.event(db, actor, "restriction_changed", client_id, {"before": client["do_not_contact"], "blocked": blocked, "reason": reason})
        return {"ok": True}

    def referrals(self, actor, offset=0, search=""):
        with self.connection() as db:
            scope = "" if actor["role"] == "supervisor" else " WHERE r.employee_id=?"
            args = () if not scope else (actor["id"],)
            rows = [dict(row) for row in db.execute("SELECT r.*,c.name AS client_name FROM referrals r JOIN clients c ON c.id=r.client_id" + scope + " ORDER BY r.given_date DESC,r.id DESC", args)]
        rows = [row for row in rows if search.casefold() in " ".join((row["name"], row["phone"], row["client_name"], row["employee_name"])).casefold()]
        return {"items": rows[offset:offset+50], "total": len(rows), "next": offset+50 if offset+50 < len(rows) else None}

    def stats(self, actor, start, end):
        if start > end:
            raise DomainError("Начало периода позже окончания.", 422)
        args = (start, end) if actor["role"] == "supervisor" else (start, end, actor["id"])
        scope = "" if actor["role"] == "supervisor" else " AND ca.employee_id=?"
        with self.connection() as db:
            calls = [dict(row) for row in db.execute("""SELECT ca.employee_id,ca.employee_name,ca.report_group,ca.result,
                ca.recommendations,ca.client_id,ca.stage_at_call,cl.region FROM calls ca JOIN clients cl ON cl.id=ca.client_id
                WHERE ca.call_date BETWEEN ? AND ?"""+scope, args)]
            leads = [dict(row) for row in db.execute("SELECT ca.employee_id,ca.employee_name,ca.report_group FROM referrals ca WHERE ca.given_date BETWEEN ? AND ?"+scope, args)]
            clients = [dict(row) for row in db.execute("""SELECT c.*,lc.result AS last_result,lc.call_date AS last_call_date FROM clients c
                LEFT JOIN calls lc ON lc.id=(SELECT ca.id FROM calls ca WHERE ca.client_id=c.id ORDER BY ca.call_date DESC,ca.created_at DESC,ca.id DESC LIMIT 1)
                WHERE c.in_funnel=1""")]
        profile = self.profile(actor)
        if actor["role"] != "supervisor":
            clients = [row for row in clients if (actor.get("bitrix_id") and row["sales_owner_id"] == str(actor["bitrix_id"])) or (profile["sales_owner"] and row["sales_owner"] == profile["sales_owner"])]
        overdue = [row for row in clients if call_status(row, {"result": row["last_result"], "call_date": row["last_call_date"]} if row["last_result"] else None)["kind"] == "overdue"]
        groups = {}
        def add(row):
            key = (row["employee_id"], row["report_group"])
            return groups.setdefault(key, {"employee_id": row["employee_id"], "name": row["employee_name"], "report_group": row["report_group"],
                "calls": 0, "records": 0, "reached": 0, "missed": 0, "not_called": 0, "referrals": 0, "recommendations_discussed": 0})
        for row in calls:
            group = add(row); group["records"] += 1; group[row["result"]] += 1
            group["calls"] += int(row["result"] != "not_called")
            group["recommendations_discussed"] += int(row["recommendations"] != "not_discussed")
        for row in leads:
            add(row)["referrals"] += 1
        def counted(values):
            result = {}
            for value in values:
                value = value or "Не указано"
                result[value] = result.get(value, 0)+1
            return result
        summaries, breakdown = {}, {}
        for name in ("main", "separate", "all"):
            selected = [row for row in calls if name == "all" or row["report_group"] == name]
            actual = [row for row in selected if row["result"] != "not_called"]
            selected_leads = [row for row in leads if name == "all" or row["report_group"] == name]
            summaries[name] = {"calls": len(actual), "records": len(selected), "unique_clients": len({row["client_id"] for row in actual}),
                "reached": sum(row["result"] == "reached" for row in actual), "referrals": len(selected_leads), "overdue": len(overdue)}
            breakdown[name] = {"stages": counted(row["stage_at_call"] for row in actual),
                "regions": counted(re.sub(r"\s[+−-]\d+$", "", row["region"]) for row in actual),
                "recommendations": counted(row["recommendations"] for row in actual),
                "overdue": counted(row["sales_owner"] for row in overdue)}
        return {"start": start, "end": end, "items": sorted(groups.values(), key=lambda row: (row["report_group"], row["name"])),
                "summary": summaries, "breakdown": breakdown}

    def sync_snapshot(self, actor, clients):
        # Called only after all pages/contacts are read successfully.
        with self.connection(True) as db:
            db.execute("UPDATE clients SET in_funnel=0")
            for row in clients:
                keys = ["id", "contact_id", "name", "phone", "region", "stage", "sales_owner", "sales_owner_raw", "sales_owner_id", "crm_responsible_id", "crm_url"]
                db.execute("INSERT INTO clients("+",".join(keys)+",synced_at) VALUES("+",".join("?" for _ in range(len(keys)+1))+
                    ") ON CONFLICT(id) DO UPDATE SET "+",".join(key+"=excluded."+key for key in keys if key != "id")+",synced_at=excluded.synced_at,in_funnel=1",
                    tuple(row[key] for key in keys)+(int(time.time()),))
            self.event(db, actor, "crm_synced", "clients", {"records": len(clients)})
        return {"ok": True, "records": len(clients)}
