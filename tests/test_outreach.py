"""Client care rules and API tests use isolated local stores; no real CRM calls."""
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from uuid import uuid4
import itertools
import random
import tempfile
import unittest

from fastapi.testclient import TestClient
from fastapi import FastAPI
from apps.planner.backend.store import Store, DomainError
from apps.planner.backend.outreach.store import CareStore, call_status, today
from apps.planner.backend.outreach.distribution import balance
from apps.planner.backend.outreach.api import register, get_care, CallInput
from apps.planner.backend.outreach.crm import CareCRM


def customer(id="77", **extra):
    return {"id": id, "contact_id": "12", "name": "Тестовый клиент", "phone": "+79990000000", "region": "Москва",
        "stage": "Реализация", "sales_owner": "Менеджер", "sales_owner_raw": "110", "sales_owner_id": "110",
        "crm_responsible_id": "110", "crm_url": "https://example.invalid/crm/deal/details/77/", **extra}


def call_data(**extra):
    return {"request_key": str(uuid4()), "call_date": today(), "result": "reached", "previous_contact": False,
        "previous_date": None, "recommendations": "not_discussed", "comment": "Обсудили ситуацию", "referrals": [], **extra}


class CareFixture(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(); self.addCleanup(self.temp.cleanup)
        self.planner = Store(Path(self.temp.name)/'planner.sqlite3'); self.planner.initialize()
        with self.planner.connection() as db:
            staff = [dict(row) for row in db.execute("SELECT * FROM employees ORDER BY id")]
        self.admin = next(row for row in staff if row['role'] == 'supervisor')
        self.manager, self.other = [row for row in staff if row['role'] == 'manager' and row['bitrix_id']][:2]
        self.care = get_care(self.planner)
        self.care.sync_snapshot(self.admin, [customer()])


class CareStoreTests(CareFixture):
    def test_calendar_rules_and_unresolved_owner(self):
        client = {**customer(), "do_not_contact": 0}
        self.assertEqual(call_status(client, {"result": "reached", "call_date": "2026-11-01"}, "2026-12-01")["next_date"], "2026-12-01")
        self.assertEqual(call_status(client, {"result": "missed", "call_date": "2026-11-30"}, "2026-12-01")["next_date"], "2026-12-02")
        self.assertEqual(call_status({**client, "sales_owner": "", "sales_owner_raw": ""}, None)["kind"], "queue")
        self.assertEqual(call_status({**client, "sales_owner": "", "sales_owner_raw": "999"}, None)["kind"], "review")
        self.assertEqual(call_status({**client, "do_not_contact": 1}, None)["kind"], "stopped")

    def test_claim_prevents_simultaneous_work_and_can_be_released(self):
        self.care.claim(self.manager, '77')
        with self.assertRaises(DomainError) as error: self.care.claim(self.other, '77')
        self.assertEqual(error.exception.status, 409)
        self.care.claim(self.other, '77', release=True)
        with self.assertRaises(DomainError): self.care.claim(self.other, '77')
        self.care.claim(self.manager, '77', release=True)
        self.care.claim(self.other, '77')
        self.assertEqual(self.care.detail(self.other,'77')['client']['claimed_by'],self.other['id'])

    def test_concurrent_claim_has_one_winner(self):
        def claim(actor):
            try: self.care.claim(actor, '77'); return True
            except DomainError: return False
        with ThreadPoolExecutor(2) as pool:
            outcomes = list(pool.map(claim, [self.manager, self.other]))
        self.assertEqual(sum(outcomes), 1)

    def test_save_is_atomic_idempotent_and_preserves_agent_contacts(self):
        self.care.claim(self.manager, '77')
        data = call_data(recommendations='given', referrals=[{"name": "Анна", "phone": "+79991112233"}])
        result = self.care.save_call(self.manager, '77', data)
        self.assertFalse(result['duplicate'])
        self.assertTrue(self.care.save_call(self.manager,'77',data)['duplicate'])
        detail = self.care.detail(self.manager,'77')
        self.assertEqual(len(detail['calls']), 1); self.assertEqual(len(detail['referrals']), 1)
        self.assertEqual(detail['referrals'][0]['call_id'], result['id'])
        self.assertEqual(detail['client']['task']['next_date'], (date.fromisoformat(today())+timedelta(days=30)).isoformat())
        with self.assertRaises(DomainError): self.care.save_call(self.manager,'77',{**data,'comment':'Changed'})

    def test_no_claim_expired_claim_and_future_dates_never_write(self):
        with self.assertRaises(DomainError): self.care.save_call(self.manager,'77',call_data())
        self.care.claim(self.manager,'77')
        with self.assertRaises(DomainError): self.care.save_call(self.manager,'77',call_data(call_date='2999-01-01'))
        with self.care.connection(True) as db: db.execute('UPDATE clients SET claimed_until=0')
        with self.assertRaises(DomainError): self.care.save_call(self.manager,'77',call_data())
        self.assertEqual(self.care.detail(self.manager,'77')['calls'],[])

    def test_not_called_blocks_next_contacts_and_only_supervisor_unblocks(self):
        self.care.claim(self.manager, '77')
        with self.assertRaises(DomainError): self.care.save_call(self.manager,'77',call_data(result='not_called'))
        self.care.save_call(self.manager,'77',call_data(result='not_called',previous_contact=True))
        self.assertEqual(self.care.detail(self.manager,'77')['client']['task']['kind'],'stopped')
        with self.assertRaises(DomainError): self.care.claim(self.manager,'77')
        with self.assertRaises(DomainError): self.care.restriction(self.manager,'77',False,'')
        self.care.restriction(self.admin,'77',False,'По согласованию')
        self.assertEqual(self.care.detail(self.manager,'77')['client']['do_not_contact'],0)

    def test_sync_preserves_history_restrictions_and_exited_clients(self):
        self.care.claim(self.manager,'77'); self.care.save_call(self.manager,'77',call_data())
        self.care.restriction(self.manager,'77',True,'Просьба клиента')
        self.care.sync_snapshot(self.admin,[customer(name='Новое имя')])
        detail=self.care.detail(self.manager,'77')
        self.assertEqual(detail['client']['name'],'Новое имя');self.assertEqual(detail['client']['do_not_contact'],1)
        self.assertEqual(len(detail['calls']),1)
        self.care.sync_snapshot(self.admin,[])
        self.assertEqual(self.care.listing(self.manager)['total'],0)
        with self.care.connection() as db: self.assertEqual(db.execute('SELECT COUNT(*) AS n FROM calls').fetchone()['n'],1)
        self.care.sync_snapshot(self.admin,[customer()]);self.assertEqual(len(self.care.detail(self.manager,'77')['calls']),1)

    def test_browsing_other_owners_is_intentional_but_stats_and_referrals_are_scoped(self):
        self.care.sync_snapshot(self.admin,[customer(),customer('78',sales_owner='Другой')])
        self.assertEqual(self.care.listing(self.manager)['total'],2)
        self.care.claim(self.manager,'77');self.care.save_call(self.manager,'77',call_data(referrals=[{'name':'Контакт','phone':'+79991112233'}]))
        self.assertEqual(self.care.referrals(self.other)['total'],0)
        self.assertEqual(self.care.stats(self.other,today(),today())['items'],[])
        self.assertEqual(self.care.referrals(self.admin)['total'],1)

    def test_separate_group_is_snapshotted_at_call_time(self):
        self.care.save_profile(self.admin,self.manager['id'],{'sales_owner':'Менеджер','report_group':'separate','distribution_enabled':True,'can_confirm':False})
        self.care.claim(self.manager,'77');self.care.save_call(self.manager,'77',call_data())
        self.care.save_profile(self.admin,self.manager['id'],{'sales_owner':'Менеджер','report_group':'main','distribution_enabled':True,'can_confirm':False})
        self.assertEqual(self.care.stats(self.admin,today(),today())['items'][0]['report_group'],'separate')
        with self.assertRaises(DomainError): self.care.save_profile(self.manager,self.other['id'],{'sales_owner':'','report_group':'main','distribution_enabled':False,'can_confirm':True})

    def test_pagination_filters_and_local_storage_do_not_change_planner_schema(self):
        self.care.sync_snapshot(self.admin,[customer(str(i),name=f'Клиент {i:03d}') for i in range(60)])
        page=self.care.listing(self.manager);self.assertEqual(len(page['items']),50);self.assertEqual(page['next'],50)
        self.assertEqual(len(self.care.listing(self.manager,offset=50)['items']),10)
        self.assertEqual(self.care.listing(self.manager,search='Клиент 059')['items'][0]['id'],'59')
        with self.planner.connection() as db:
            self.assertIsNone(db.execute("SELECT name FROM sqlite_master WHERE name='clients'").fetchone())

    def test_not_called_is_excluded_from_actual_calls_and_separate_group_has_own_totals(self):
        self.care.claim(self.manager,'77')
        self.care.save_call(self.manager,'77',call_data(result='reached'))
        self.care.claim(self.manager,'77')
        self.care.save_call(self.manager,'77',call_data(result='not_called',previous_contact=True))
        self.care.restriction(self.admin,'77',False,'По согласованию')
        self.care.save_profile(self.admin,self.manager['id'],{'sales_owner':'','report_group':'separate','distribution_enabled':False,'can_confirm':False})
        self.care.claim(self.manager,'77')
        self.care.save_call(self.manager,'77',call_data(result='missed'))
        stats=self.care.stats(self.admin,today(),today())
        self.assertEqual(stats['summary']['main']['calls'],1)
        self.assertEqual(stats['summary']['main']['records'],2)
        self.assertEqual(stats['summary']['separate']['calls'],1)
        self.assertEqual(stats['summary']['all']['calls'],2)
        self.assertEqual(stats['summary']['all']['unique_clients'],1)
        self.assertEqual(stats['breakdown']['main']['stages'],{'Реализация':1})
        self.assertEqual(stats['breakdown']['main']['regions'],{'Москва':1})

    def test_phone_search_ignores_formatting(self):
        self.care.sync_snapshot(self.admin,[customer(phone='+7 (999) 111-22-33')])
        self.assertEqual(self.care.listing(self.manager,search='7999111')['total'],1)


    def test_confirmed_distributions_cannot_be_changed_in_the_database(self):
        from apps.planner.backend.storage_errors import INTEGRITY_ERRORS
        with self.care.connection(True) as db:
            db.execute("INSERT INTO calculations VALUES('calc',?,? ,9999999999,'{}')", (self.admin['id'],today()))
            db.execute("INSERT INTO distributions VALUES('run','calc',?,?,1,'{}')", (today(),self.admin['id']))
        for statement in ("UPDATE distributions SET payload='changed'", "DELETE FROM distributions"):
            with self.assertRaises(INTEGRITY_ERRORS):
                with self.care.connection(True) as db:db.execute(statement)
        with self.care.connection() as db:self.assertEqual(db.execute("SELECT payload FROM distributions WHERE id='run'").fetchone()['payload'],'{}')


class BalanceTests(unittest.TestCase):
    def test_small_random_partitions_match_exhaustive_search(self):
        rng=random.Random(12)
        for size in (1,2,3,4):
            managers=[{'id':i,'name':str(i),'bitrix_id':i+10} for i in range(size)]
            for _ in range(8):
                values=[rng.randint(1,20) for _ in range(5)]
                counts={f'2026-11-{i+1:02d}':n for i,n in enumerate(values)}
                optimum=min((max(loads)-min(loads),sum(x*x for x in loads)) for choice in itertools.product(range(size),repeat=5)
                    for loads in [[sum(n for i,n in enumerate(values) if choice[i]==j) for j in range(size)]])
                result=balance(counts,managers)
                self.assertTrue(result['variants'])
                for variant in result['variants']:
                    loads=[row['count'] for row in variant['assignments']]
                    self.assertEqual((max(loads)-min(loads),sum(x*x for x in loads)),optimum)
                    self.assertEqual(sorted(day for row in variant['assignments'] for day in row['dates']),sorted(counts))

    def test_empty_days_and_more_than_six_labeled_optima(self):
        result=balance({'a':5,'b':5,'c':5,'d':5,'empty':0},[{'id':i,'name':str(i),'bitrix_id':i+10} for i in range(4)])
        self.assertEqual(len(result['variants']),6);self.assertTrue(result['has_more']);self.assertEqual(result['spread'],0)
        self.assertEqual(balance({'empty':0},[{'id':1,'name':'A','bitrix_id':1}])['variants'],[])


class CareApiTests(CareFixture):
    def setUp(self):
        super().setUp()
        self.actor=self.manager
        def actor(): return self.actor
        self.app=FastAPI()
        @self.app.exception_handler(DomainError)
        async def handler(request,error):
            from fastapi.responses import JSONResponse
            return JSONResponse({'detail':error.message},status_code=error.status)
        register(self.app,actor,lambda:self.planner)
        self.client=TestClient(self.app)

    def test_calls_validate_body_and_never_accept_actor_or_crm_ids(self):
        self.assertEqual(self.client.post('/api/outreach/clients/77/claim').status_code,200)
        data=call_data(referrals=[{'name':'Анна','phone':'+79990000000'}])
        response=self.client.post('/api/outreach/clients/77/calls',json=data)
        self.assertEqual(response.status_code,201,response.text)
        self.assertEqual(self.client.post('/api/outreach/clients/77/calls',json=data).status_code,201)
        for extra in ({'employee_id':999},{'ASSIGNED_BY_ID':999},{'referrals':[{'phone':'xxx'}]}):
            self.assertEqual(self.client.post('/api/outreach/clients/77/calls',json={**call_data(),**extra}).status_code,422)
        self.assertEqual(len(self.client.get('/api/outreach/clients/77').json()['calls']),1)

    def test_privileged_routes_reject_manager_and_bad_period(self):
        self.assertEqual(self.client.get('/api/outreach/staff').status_code,403)
        self.assertEqual(self.client.post('/api/outreach/sync').status_code,403)
        body={'period':3,'dates':['2026-11-01','2026-11-02','2026-11-03'],'stage_ids':['IN_PROCESS'],'employee_ids':[self.manager['id']]}
        self.assertEqual(self.client.post('/api/outreach/distributions/calculate',json=body).status_code,403)
        self.actor=self.admin
        self.assertEqual(self.client.post('/api/outreach/distributions/calculate',json={**body,'period':99}).status_code,422)
        self.assertEqual(self.client.get('/api/outreach/stats?start=2026-12-02&end=2026-11-01').status_code,422)

    def test_calculate_confirm_idempotency_and_stale_crm(self):
        self.actor=self.admin
        for employee in (self.manager,self.other):
            self.care.save_profile(self.admin,employee['id'],{'sales_owner':'','report_group':'main','distribution_enabled':True,'can_confirm':False})
        days=['2026-11-01','2026-11-02','2026-11-03']
        leads=[{'id':str(i),'created_at':day+'T12:00:00+03:00','created_date':day,'stage_id':'IN_PROCESS','assigned_by_id':'0'} for i,day in enumerate(days)]
        crm=SimpleNamespace(distribution_leads=AsyncMock(return_value=leads),client=SimpleNamespace(_call_all=AsyncMock(return_value=[{'ID':str(row['bitrix_id']),'ACTIVE':True} for row in (self.manager,self.other)])))
        with patch('apps.planner.backend.outreach.api.CareCRM',return_value=crm):
            response=self.client.post('/api/outreach/distributions/calculate',json={'period':3,'dates':days,'stage_ids':['IN_PROCESS'],'employee_ids':[self.manager['id'],self.other['id']]})
            self.assertEqual(response.status_code,200,response.text)
            id=response.json()['id'];url=f'/api/outreach/distributions/{id}/confirm'
            crm.distribution_leads.return_value=[]
            self.assertEqual(self.client.post(url,json={'variant_index':0}).status_code,409)
            crm.distribution_leads.return_value=leads
            self.assertEqual(self.client.post(url,json={'variant_index':0}).status_code,201)
            self.assertTrue(self.client.post(url,json={'variant_index':0}).json()['duplicate'])
            self.assertEqual(self.client.post(url,json={'variant_index':1}).status_code,409)
        self.assertEqual(len(self.client.get('/api/outreach/distributions').json()['items']),1)

    def test_telegram_access_opens_for_manager_and_cannot_replace_owner_identity(self):
        import sqlite3
        from contextlib import contextmanager, closing
        from apps.bot.backend import store as registry
        path=Path(self.temp.name)/'registry.sqlite3'
        with closing(sqlite3.connect(path)) as db:
            db.execute("CREATE TABLE planner_access(telegram_id BIGINT PRIMARY KEY,bitrix_user_id TEXT,display_name TEXT,role TEXT,active INT,login_enabled INT,source TEXT,updated_at TEXT)")
        @contextmanager
        def connection():
            db=sqlite3.connect(path);db.row_factory=sqlite3.Row
            try:
                with db:yield db
            finally:db.close()
        url=f'/api/outreach/staff/{self.manager["id"]}/access'
        self.assertEqual(self.client.post(url,json={'enabled':True}).status_code,403)
        self.actor=self.admin
        with patch.object(registry,'db',connection), patch('apps.planner.backend.outreach.api.validate_private_recipient',new=AsyncMock()):
            self.assertEqual(self.client.post(url,json={'enabled':True}).status_code,200)
            identity=registry.planner_access(self.manager['telegram_id'])
            self.assertEqual(identity['role'],'manager');self.assertEqual(identity['login_enabled'],1)
            self.assertEqual(identity['bitrix_user_id'],str(self.manager['bitrix_id']))
            self.assertEqual(self.client.post(url,json={'enabled':False}).status_code,200)
            self.assertEqual(registry.planner_access(self.manager['telegram_id'])['login_enabled'],0)
            with connection() as db:db.execute("UPDATE planner_access SET role='owner',login_enabled=1")
            self.assertEqual(self.client.post(url,json={'enabled':True}).status_code,409)
            self.assertEqual(registry.planner_access(self.manager['telegram_id'])['role'],'owner')


    def test_inaccessible_telegram_account_does_not_get_login_access(self):
        from apps.bot.backend import store as registry
        from apps.bot.backend.telegram_client import TelegramRecipientUnavailable
        self.actor=self.admin
        with patch('apps.planner.backend.outreach.api.validate_private_recipient',new=AsyncMock(side_effect=TelegramRecipientUnavailable('Неверный ID'))), patch.object(registry,'db') as db:
            response=self.client.post(f'/api/outreach/staff/{self.manager["id"]}/access',json={'enabled':True})
        self.assertEqual(response.status_code,422)
        db.assert_not_called()

    def test_employee_changed_during_telegram_validation_does_not_get_stale_access(self):
        from apps.bot.backend import store as registry
        self.actor=self.admin
        async def changed(telegram_id):
            with self.planner.connection(True) as db:
                db.execute("UPDATE employees SET telegram_id=? WHERE id=?",(999001122,self.manager['id']))
        with patch('apps.planner.backend.outreach.api.validate_private_recipient',new=AsyncMock(side_effect=changed)),patch.object(registry,'db') as db:
            response=self.client.post(f'/api/outreach/staff/{self.manager["id"]}/access',json={'enabled':True})
        self.assertEqual(response.status_code,409)
        db.assert_not_called()


class CareCRMTests(unittest.IsolatedAsyncioTestCase):
    async def test_reads_only_accompaniment_and_does_not_confuse_salesperson_with_responsible(self):
        async def call(method, params=None):
            if method=='crm.category.list':return {'categories':[{'id':2,'name':'Сопровождение'}]}
            if method=='crm.deal.fields':return {'UF_SALES':{'type':'employee','listLabel':'Продажник'},'UF_REGION':{'type':'string','formLabel':'Фактический регион проживания'}}
            self.fail(method)
        client=SimpleNamespace(_call=AsyncMock(side_effect=call),_call_all=AsyncMock(return_value=[{'ID':'77','CATEGORY_ID':'2','CONTACT_ID':'12','ASSIGNED_BY_ID':'99','UF_SALES':'110','UF_REGION':'Москва','STAGE_ID':'C2:NEW'}]),get_deal_stages=AsyncMock(return_value=[{'STATUS_ID':'C2:NEW','NAME':'Реализация'}]),get_contact=AsyncMock(return_value={'NAME':'Анна','PHONE':[{'VALUE':'+79990000000'}]}),get_user_name=AsyncMock(return_value='Иван'))
        with patch('apps.planner.backend.outreach.crm.get_settings',return_value=SimpleNamespace(bitrix_webhook_url='https://crm.example/rest/1/secret/')):
            rows=await CareCRM(client).clients()
        self.assertEqual(rows[0]['sales_owner_id'],'110');self.assertEqual(rows[0]['crm_responsible_id'],'99')
        self.assertEqual(rows[0]['name'],'Анна');self.assertNotIn('secret',rows[0]['crm_url'])
        self.assertEqual(client._call_all.call_args.args[1]['filter'],{'CATEGORY_ID':'2'})

    async def test_missing_sales_field_stops_before_reading_any_client_snapshot(self):
        client=SimpleNamespace(_call=AsyncMock(side_effect=[{'categories':[{'id':2,'name':'Сопровождение'}]},{}]),_call_all=AsyncMock())
        with self.assertRaises(DomainError):await CareCRM(client).clients()
        client._call_all.assert_not_awaited()
