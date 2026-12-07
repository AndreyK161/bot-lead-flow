"""Statistics boundaries, ownership and independent source failures."""
import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient
from apps.planner.backend import api
from apps.planner.backend.store import Store
from apps.planner.backend import sales_statistics as stats


class SalesStatisticsTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.settings = SimpleNamespace(megafon_bitrix_users={'101': '110', '102': '50'},
            track_deal_category_id='0', bitrix_webhook_url='https://crm.example/rest/1/SECRET/')
        p = patch.object(stats, 'get_settings', return_value=self.settings)
        p.start(); self.addCleanup(p.stop)
        self.crm = SimpleNamespace(get_lead_statuses=AsyncMock(return_value=[{'STATUS_ID':'NEW','NAME':'Не обработан'}]),
            get_deal_stages=AsyncMock(return_value=[{'STATUS_ID':'WON','NAME':'Победа','SEMANTICS':'S'}]),
            get_user_deals=AsyncMock(return_value=[]), _call_all=AsyncMock(return_value=[]), _call_payload=AsyncMock())
        self.service = stats.SalesStatistics(self.crm)
        self.start = self.end = date(2026,12,7)

    async def test_calls_moscow_bounds_outcomes_dedup_and_extension_scope(self):
        def row(id, at, direction='out', duration=0, status='failed', phone='89991234567'):
            return dict(call_id=id,started_at=at,direction=direction,duration_seconds=duration,call_status=status,client_phone=phone)
        values = [row('before','2026-12-06T20:59:59Z'), row('a','2026-12-06T21:00:00Z',duration=180),
            row('a','2026-12-06T21:00:00Z',duration=180), row('b','2026-12-07T20:59:59Z',phone='+7 (999) 123-45-67'),
            row('after','2026-12-07T21:00:00Z'),row('c','2026-12-07T09:00:00Z','in'),
            row('d','2026-12-07T10:00:00Z','incoming',duration=20)]
        with patch.object(stats.store,'rows',return_value=values) as rows:
            result = await self.service.calls(110,self.start,self.end)
        self.assertEqual(rows.call_args.args[1][0], '101')
        self.assertNotIn('102',rows.call_args.args[1])
        self.assertEqual({k: result[k] for k in ['total','outbound','answered','missed','incoming','incoming_missed','long_calls','duration_seconds','average_seconds','unique_numbers']},
            dict(total=4,outbound=2,answered=1,missed=1,incoming=2,incoming_missed=1,long_calls=1,duration_seconds=180,average_seconds=180,unique_numbers=1))
        self.assertEqual(result['daily']['2026-12-07'],dict(total=4,outbound=2,answered=1))

    async def test_unmapped_phone_has_no_query_or_fake_configured_zero(self):
        with patch.object(stats.store,'rows') as rows:
            result = await self.service.calls(999,self.start,self.end)
        self.assertFalse(result['configured']); rows.assert_not_called()

    async def test_processed_first_manager_date_bounds_and_stored_labels(self):
        self.crm.get_lead_statuses.side_effect = RuntimeError('SECRET')
        values = [dict(entity_id='1',current_stage_id='X',current_stage_name='Недозвон',processed_at='2026-12-06T21:00:00Z'),
            dict(entity_id='2',current_stage_id='X',current_stage_name='Недозвон',processed_at='2026-12-07T21:00:00Z')]
        with patch.object(stats.store,'rows',return_value=values+values) as rows:
            result = await self.service.processed(110,self.start,self.end)
        self.assertIn('processed_by_id=?',rows.call_args.args[0]); self.assertEqual(rows.call_args.args[1],('110',))
        self.assertEqual(result['processed'],1); self.assertEqual(result['stages'],{'Недозвон':1})
        self.assertFalse(result['stage_labels_live'])

    async def test_live_workload_rechecks_owner_and_closed_deals(self):
        lead = dict(ID='1',ASSIGNED_BY_ID='110',STATUS_ID='NEW',STATUS_SEMANTIC_ID='P')
        self.crm._call_all.return_value=[lead,lead,{**lead,'ID':'2','ASSIGNED_BY_ID':'50'},{**lead,'ID':'3','STATUS_SEMANTIC_ID':'S'}]
        result = await self.service.live_leads(110)
        self.assertEqual(result,dict(total=1,unprocessed=1,stages={'Не обработан':1}))
        deal = dict(ID='1',ASSIGNED_BY_ID='110',CATEGORY_ID='0',STAGE_ID='NEW')
        self.crm.get_user_deals.return_value=[deal,deal,{**deal,'ID':'2','CATEGORY_ID':'2'},
            {**deal,'ID':'3','ASSIGNED_BY_ID':'50'},{**deal,'ID':'4','STAGE_ID':'WON'},{**deal,'ID':'5','CLOSED':'Y'}]
        self.assertEqual((await self.service.live_deals(110))['total'],1)

    async def test_tasks_paginate_recheck_owner_and_deadline_and_hide_credentials(self):
        now = datetime.now(stats.MOSCOW)
        past = (now-timedelta(days=1)).isoformat()
        future = (now+timedelta(days=2)).isoformat()
        task = dict(id='1',title='Позвонить',deadline=past,responsibleId='110',status='2')
        self.crm._call_payload.side_effect=[{'result':{'tasks':[task,{**task,'id':'2','responsibleId':'50'},
            {**task,'id':'3','status':'5'},{**task,'id':'4','deadline':future}]},'next':50},
            {'result':{'tasks':[task,{**task,'id':'5'}]}}]
        result=await self.service.tasks(110)
        self.assertEqual(result['overdue'],2); self.assertEqual(result['due_today'],0)
        self.assertEqual(self.crm._call_payload.call_args.args[1]['start'],50)
        self.assertEqual(result['items'][0]['url'],'https://crm.example/company/personal/user/110/tasks/task/view/1/')
        self.assertNotIn('SECRET',str(result))

    async def test_repeated_task_cursor_is_a_failure_not_partial_success(self):
        self.crm._call_payload.return_value={'result':{'tasks':[]},'next':0}
        with self.assertRaises(ValueError): await self.service.tasks(110)

    async def test_partial_failure_keeps_other_sections_and_null_daily_values(self):
        self.service.calls=AsyncMock(side_effect=RuntimeError('SECRET'))
        self.service.processed=AsyncMock(return_value={'processed':2,'stages':{'NEW':2},'daily':{'2026-12-07':2},'stage_labels_live':True})
        self.service.live_leads=AsyncMock(return_value={'total':0,'stages':{},'unprocessed':0})
        self.service.live_deals=AsyncMock(side_effect=TimeoutError())
        self.service.tasks=AsyncMock(return_value={'due_today':0,'overdue':0,'items':[]})
        with patch.object(stats,'collect_contracts_report',AsyncMock(return_value={'count':0,'revenue':{},'sources':[],'missing_amount':0})):
            result=await self.service.collect(110,self.start,self.end)
        self.assertTrue(result['available']); self.assertIsNone(result['calls'])
        self.assertEqual(result['daily'],[dict(day='2026-12-07',outbound=None,answered=None,processed=2)])
        self.assertEqual(set(result['errors']),{'calls','live_deals'})
        self.assertNotIn('SECRET',str(result))


class SalesStatisticsApiTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        previous=api.store; api.store=Store(Path(self.tmp.name)/'planner.sqlite3'); api.store.initialize()
        self.addCleanup(lambda: setattr(api,'store',previous)); api._sales_statistics_cache.clear()
        self.addCleanup(api._sales_statistics_cache.clear)
        self.client=TestClient(api.create_app()); self.addCleanup(self.client.close)
        self.headers={'Authorization':'tgweb token'}
        for name,value in [('get_settings',SimpleNamespace(telegram_bot_token='secret')),
            ('validate_web_session',7939114214),('access_registry.authorized_identity',{'role':'manager','bitrix_user_id':'110'}),('today','2026-12-07')]:
            p=patch(f'apps.planner.backend.api.{name}',return_value=value);p.start();self.addCleanup(p.stop)
        p=patch.object(stats,'BitrixClient');p.start();self.addCleanup(p.stop)
        self.collect=AsyncMock(return_value={'available':True,'period':{'start':'2026-12-01','end':'2026-12-07'},'errors':{}})
        p=patch.object(stats.SalesStatistics,'collect',self.collect);p.start();self.addCleanup(p.stop)
        self.path='/api/sales/statistics?start=2026-12-01&end=2026-12-07'

    def test_manager_uses_verified_identity_and_cached_results_with_refresh(self):
        first=self.client.get(self.path,headers=self.headers)
        self.assertEqual(first.status_code,200)
        self.collect.assert_awaited_once_with(110,date(2026,12,1),date(2026,12,7))
        self.assertEqual(self.client.get(self.path,headers=self.headers).status_code,200)
        self.assertEqual(self.collect.await_count,1)
        self.client.get(self.path+'&refresh=true',headers=self.headers)
        self.assertEqual(self.collect.await_count,2)

    def test_other_employee_forbidden_even_when_cache_is_warm(self):
        self.client.get(self.path,headers=self.headers)
        with api.store.connection() as conn:
            other=conn.execute('SELECT id FROM employees WHERE bitrix_id=50').fetchone()[0]
        self.assertEqual(self.client.get(self.path+f'&employee_id={other}',headers=self.headers).status_code,403)
        self.assertEqual(self.collect.await_count,1)

    def test_unauthenticated_invalid_future_and_inverted_ranges(self):
        self.assertEqual(self.client.get(self.path).status_code,401)
        for period in ['start=bad&end=2026-12-07','start=2026-12-07&end=2026-12-01',
            'start=2026-12-01&end=2026-12-08','start=2025-01-01&end=2026-12-07']:
            self.assertIn(self.client.get('/api/sales/statistics?'+period,headers=self.headers).status_code,(400,422))
        self.collect.assert_not_awaited()

    def test_partial_failures_are_not_cached(self):
        self.collect.return_value={**self.collect.return_value,'errors':{'tasks':'Недоступно'}}
        for _ in range(2): self.client.get(self.path,headers=self.headers)
        self.assertEqual(self.collect.await_count,2)

    def test_supervisor_can_explicitly_select_another_employee(self):
        with patch.object(api, 'validate_web_session', return_value=1073597301), patch.object(
            api.access_registry, 'authorized_identity', return_value={'role':'supervisor','bitrix_user_id':None}):
            with api.store.connection() as conn:
                selected=conn.execute('SELECT id FROM employees WHERE bitrix_id=50').fetchone()[0]
            response=self.client.get(self.path+f'&employee_id={selected}',headers=self.headers)
        self.assertEqual(response.status_code,200)
        self.assertEqual(response.json()['employee']['id'],selected)
        self.collect.assert_awaited_once_with(50,date(2026,12,1),date(2026,12,7))
