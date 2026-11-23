import datetime as dt
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
sys.path.insert(0,str(Path(__file__).resolve().parents[2]/'scripts/weekly_report'))
import report_source as s
import report_paths as paths

class SourceVersionTests(unittest.TestCase):
    def row(self):
        return {'schema':'report-ces-source/v1','table':s.TABLE,'as_of':'2026-11-23T06:00:00+00:00'}

    def test_expressions_predicates_aliases_and_other_tables_unchanged(self):
        table='`'+s.TABLE+'`'
        sql=f'SELECT stats.x, SUM(other.y) FROM {table} AS stats JOIN `p.d.other` other ON stats.id=other.id WHERE stats.x > @minimum GROUP BY 1'
        actual=s.pin_sql(sql,self.row())
        replacement=f"(SELECT * FROM {table} FOR SYSTEM_TIME AS OF TIMESTAMP('2026-11-23T06:00:00.000000+00:00'))"
        self.assertEqual(actual,sql.replace(table,replacement))
        self.assertEqual(actual.count('FOR SYSTEM_TIME AS OF'),1)

    def test_implicit_alias_comma_and_repeated_references(self):
        table='`'+s.TABLE+'`'
        sql=f'SELECT combined_entity_stats.x FROM {table}, params UNION ALL SELECT q.x FROM {table} q'
        out=s.pin_sql(sql,self.row())
        self.assertIn('AS combined_entity_stats, params',out)
        self.assertIn("')) q",out)
        self.assertEqual(out.count('FOR SYSTEM_TIME AS OF'),2)

    def test_no_replacement_in_strings_comments_or_unrelated_queries(self):
        table='`'+s.TABLE+'`'
        for sql in [f"SELECT '{table}' AS text",f'SELECT "{table}" AS text',
                    f"SELECT '''{table}''' AS text",f'-- FROM {table}\nSELECT 1',
                    f'/* JOIN {table} */ SELECT 1','SELECT * FROM `p.d.other`']:
            self.assertEqual(s.pin_sql(sql,self.row()),sql)

    def test_preexisting_time_travel_and_unquoted_reference_fail_closed(self):
        with self.assertRaises(ValueError):s.pin_sql('SELECT * FROM `'+s.TABLE+'` FOR SYSTEM_TIME AS OF @old',self.row())
        with self.assertRaises(ValueError):s.pin_sql('SELECT * FROM '+s.TABLE,self.row())
        with self.assertRaises(ValueError):s.pin_sql('SELECT `'+s.TABLE+'`',self.row())

    def test_invalid_timestamp_never_interpolates(self):
        for value in ['2026-11-23',"x'); DROP TABLE x; --",'2026-11-23T00:00:00+05:30']:
            with self.assertRaises(ValueError):s.pin_sql('SELECT * FROM `'+s.TABLE+'`',{**self.row(),'as_of':value})

    def test_missing_wrong_or_symlink_context_is_not_a_live_fallback(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d).resolve()/'context.json'
            with patch.dict(os.environ,{s.ENV:str(p)}):
                with self.assertRaises(FileNotFoundError):s.pin_sql('SELECT * FROM `'+s.TABLE+'`')
                p.write_text(json.dumps({**self.row(),'table':'other'}))
                with self.assertRaises(ValueError):s.pin_sql('SELECT * FROM `'+s.TABLE+'`')
                p.unlink();p.symlink_to(Path(d)/'missing')
                with self.assertRaises(ValueError):s.context()

    def test_capture_uses_server_time_and_refuses_refresh_race_or_overwrite(self):
        now=dt.datetime(2026,11,23,6,tzinfo=dt.timezone.utc)
        first=Mock(table_type='TABLE',modified=now-dt.timedelta(minutes=2))
        second=Mock(table_type='TABLE',modified=now-dt.timedelta(minutes=1))
        bq=Mock();bq.query.return_value.result.return_value=[{'stamp':now}]
        with tempfile.TemporaryDirectory() as d,patch('bq.client',return_value=bq):
            p=Path(d).resolve()/'source.json';bq.get_table.side_effect=[first,second]
            with self.assertRaisesRegex(ValueError,'refreshed'):s.capture(p)
            self.assertFalse(p.exists())
            bq.get_table.side_effect=[first,first];row=s.capture(p)
            self.assertEqual(row['as_of'],s.timestamp(now.isoformat()))
            self.assertEqual(bq.query.call_args.kwargs['job_config'].maximum_bytes_billed,80*1024**3)
            with self.assertRaisesRegex(ValueError,'already exists'):s.capture(p)

    def test_isolated_paths_never_target_the_original_attempt(self):
        root=paths.ROOT/'.cache/weekly_report/recoveries/example'
        with patch.dict(os.environ,{'REPORT_WORKSPACE':str(root)}):
            self.assertEqual(paths.cache_dir(),root/'data')
            self.assertEqual(paths.reports_dir(),root/'reports')
        for value in ['/tmp/recovery','relative','.cache/weekly_report']:
            with patch.dict(os.environ,{'REPORT_WORKSPACE':value}):
                with self.assertRaises(ValueError):paths.workspace()

    def test_source_context_applies_to_producers_and_independent_guards(self):
        import run_v2_release as r
        plan=r.build_plan('2026-11-15',Path('/stage'),deploy=True,post_alerts=True,base_notebook=Path('/base'))
        names=[x.name for x in plan]
        self.assertLess(names.index('source-version-preflight'),names.index('source-anomaly-preflight'))
        for step in plan:
            if step.name in ['build-markets','build-headout','build-market-okrs','combined-v2-gate','alerts-dry-run','source-reconciliation','pre-deploy-source-reconciliation']:
                self.assertTrue(step.env[s.ENV].endswith('/source_epoch.json'))

    def test_isolation_keeps_prior_history_and_slack_context_read_only(self):
        root=paths.ROOT/'.cache/weekly_report/recoveries/example'
        with patch.dict(os.environ,{'REPORT_WORKSPACE':str(root)}):
            self.assertEqual(paths.history_dir(root/'data'),paths.ROOT/'.cache/weekly_report')
            self.assertEqual(paths.context_file(root/'data/slack_context_example.json'),paths.ROOT/'.cache/weekly_report/slack_context_example.json')

    def test_existing_receipt_cannot_be_overwritten(self):
        import run_v2_release as r
        with tempfile.TemporaryDirectory() as d:
            root=Path(d).resolve();receipt=root/'v2_run_2026-11-15.json';receipt.write_text('original failed receipt')
            with patch.object(r,'CACHE',root):
                with self.assertRaisesRegex(ValueError,'Existing release attempt'):r.execute([], '2026-11-15',root/'new-notebook')
            self.assertEqual(receipt.read_text(),'original failed receipt')
            self.assertFalse((root/'new-notebook').exists())

    def test_independent_guard_refuses_a_snapshot_from_another_source_version(self):
        import source_guard as g
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/'snapshot.json';p.write_text(json.dumps({'meta':{'week_start':'2026-11-15','ces_source_as_of':'older'}}))
            with patch.object(s,'context',return_value=self.row()),patch.object(g,'read_daily',return_value=[{}]),patch.object(g,'anomalies',return_value=[]):
                r=g.check('2026-11-15',[p])
            self.assertEqual(r['status'],'failed')
            self.assertIn('snapshot CES source timestamp differs',r['failures'][0])

    def test_runtime_interception_is_scoped_and_disables_query_result_cache(self):
        # Isolate the class patch so other suites retain the normal SDK class.
        import report_runtime as rt
        from google.cloud import bigquery
        original=bigquery.Client.query;result=bigquery.QueryJob.result
        marker=getattr(bigquery.Client,'_report_runtime_installed',None)
        if marker:self.skipTest('runtime already installed by enclosing test process')
        with tempfile.TemporaryDirectory() as d:
            p=Path(d).resolve()/'context.json';p.write_text(json.dumps(self.row()))
            captured=[]
            def submit(client,query,cfg,original,kwargs):captured.append((query,cfg));return 'job'
            try:
                with patch.dict(os.environ,{s.ENV:str(p)}),patch.object(rt,'submit',side_effect=submit),patch.object(rt,'harden_http'):
                    rt.install();fake=Mock(default_query_job_config=None)
                    self.assertEqual(bigquery.Client.query(fake,'SELECT * FROM `'+s.TABLE+'`'),'job')
                self.assertIn('FOR SYSTEM_TIME AS OF',captured[0][0])
                self.assertFalse(captured[0][1].use_query_cache)
                self.assertEqual(captured[0][1].maximum_bytes_billed,80*1024**3)
            finally:
                bigquery.Client.query=original;bigquery.QueryJob.result=result
                if hasattr(bigquery.Client,'_report_runtime_installed'):delattr(bigquery.Client,'_report_runtime_installed')

    def test_recovery_plan_keeps_the_global_delivery_journal(self):
        import run_v2_release as r
        with patch.object(r,'CACHE',r.ROOT/'.cache/weekly_report/recoveries/example/data'):
            plan=r.build_plan('2026-11-15',Path('/stage'),deploy=True,post_alerts=True,base_notebook=Path('/base'))
        delivery=next(x for x in plan if x.name=='post-alerts').command
        self.assertEqual(delivery[delivery.index('--state-dir')+1],str(r.ROOT/'.cache/weekly_report/delivery_state'))
        self.assertEqual(delivery[delivery.index('--ledger')+1],str(r.ROOT/'alert/posted_ledger.json'))
