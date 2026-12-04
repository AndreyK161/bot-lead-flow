"""Opt-in PostgreSQL contract tests. Never accepts a production connection string."""
import os
import tempfile
from pathlib import Path
import unittest
import test_outreach as contract
from apps.planner.backend.outreach.api import get_care

URL = os.environ.get('PLANNER_TEST_DATABASE_URL','')


@unittest.skipUnless(URL,'Set PLANNER_TEST_DATABASE_URL for disposable local PostgreSQL')
class CarePostgresTests(contract.CareStoreTests):
    @classmethod
    def setUpClass(cls):
        import psycopg
        from psycopg.conninfo import conninfo_to_dict
        info=conninfo_to_dict(URL)
        if info.get('dbname') != 'planner_test' or info.get('host') not in ('localhost','127.0.0.1','planner-postgres-test'):
            raise RuntimeError('Only a disposable local planner_test database is allowed')
        cls.psycopg=psycopg
        with psycopg.connect(URL) as db:
            db.execute('CREATE TABLE IF NOT EXISTS public.outreach_sentinel(id BIGINT PRIMARY KEY,value TEXT NOT NULL)')
            db.execute("INSERT INTO public.outreach_sentinel VALUES(1,'existing bot data') ON CONFLICT(id) DO NOTHING")

    def setUp(self):
        from apps.planner.backend.postgres import PostgresStore
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        with self.psycopg.connect(URL) as db:
            db.execute('DROP SCHEMA IF EXISTS outreach CASCADE')
            db.execute('DROP SCHEMA IF EXISTS planner CASCADE')
        self.planner=PostgresStore(URL);self.planner.initialize()
        with self.planner.connection() as db:
            staff=[dict(row) for row in db.execute('SELECT * FROM employees ORDER BY id')]
        self.admin=next(row for row in staff if row['role']=='supervisor')
        self.manager,self.other=[row for row in staff if row['role']=='manager' and row['bitrix_id']][:2]
        self.care=get_care(self.planner);self.care.sync_snapshot(self.admin,[contract.customer()])

    def test_pagination_filters_and_local_storage_do_not_change_planner_schema(self):
        self.care.sync_snapshot(self.admin,[contract.customer(str(i),name=f'Клиент {i:03d}') for i in range(60)])
        self.assertEqual(len(self.care.listing(self.manager)['items']),50)
        self.assertEqual(len(self.care.listing(self.manager,offset=50)['items']),10)
        self.assertEqual(self.care.listing(self.manager,search='Клиент 059')['items'][0]['id'],'59')
        with self.psycopg.connect(URL) as db:
            self.assertEqual(db.execute('SELECT value FROM public.outreach_sentinel WHERE id=1').fetchone()[0],'existing bot data')
            self.assertEqual(db.execute("SELECT COUNT(*) FROM pg_tables WHERE schemaname='planner' AND tablename='clients'").fetchone()[0],0)
        self.planner.initialize()  # Additional schema must not break strict planner initialization.
        self.care.initialize()
