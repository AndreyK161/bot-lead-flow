import json
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from apps.bot.backend import main


class BotHealthTests(unittest.IsolatedAsyncioTestCase):
    async def check(self, queue, *, rows=None, tasks=None, queue_error=None):
        def read(sql,*args):
            if rows is not None:raise rows
            return [] if 'metadata' in sql else [{'ok':1}]
        with patch.object(main.store,'rows',side_effect=read),patch.object(main,'get_settings',return_value=SimpleNamespace(reconcile_interval_seconds=300)),patch.object(main.app.state,'background_tasks',tasks or {},create=True),patch('apps.bot.backend.telegram_queue.health',return_value=queue,side_effect=queue_error):
            return await main.health()

    async def test_failed_messages_do_not_fail_readiness_and_remain_visible(self):
        result=await self.check({'status':'ok','failed':4,'workers':1,'queued':0,'scheduled':0,'delivery_status':'degraded'})
        self.assertIsInstance(result,dict)
        self.assertEqual(result['status'],'ok')
        self.assertEqual(result['checks']['telegram_queue']['failed'],4)
        self.assertEqual(result['warnings'],['telegram_delivery_failed'])

    async def test_no_delivery_warning_when_there_are_no_failures(self):
        result=await self.check({'status':'ok','failed':0,'workers':1})
        self.assertEqual(result['warnings'],[])

    async def test_redis_worker_database_or_background_failure_still_returns_503(self):
        cases=[({'status':'unavailable','failed':0,'workers':0},{}),
               ({'status':'ok','failed':0},{'queue_error':ConnectionError('redis')}),
               ({'status':'ok','failed':0},{'rows':RuntimeError('database')}),
               ({'status':'ok','failed':0},{'tasks':{'loop':SimpleNamespace(done=lambda:True)}})]
        for queue,options in cases:
            response=await self.check(queue,**options)
            self.assertEqual(response.status_code,503)
            self.assertEqual(json.loads(response.body)['status'],'unavailable')
