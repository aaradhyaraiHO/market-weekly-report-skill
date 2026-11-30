import copy
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'scripts/weekly_report'))
import report_ads_source as ads
import report_runtime as runtime
import report_release
import run_v2_release
from google.cloud import bigquery


def view_sql():
    quoted = lambda name: '.'.join('`' + part + '`' for part in name.split('.'))
    return ('WITH reported AS (SELECT * FROM ' + quoted(ads.DEPENDENCIES[1]) +
            ' UNION ALL SELECT * FROM `' + ads.DEPENDENCIES[2] +
            '` UNION ALL SELECT * FROM `' + ads.DEPENDENCIES[0] +
            '`) SELECT reported.*, GREATEST(p.cm1, reported.cm1) AS predicted '
            'FROM reported LEFT JOIN `' + ads.DEPENDENCIES[3] +
            '` p USING (campaign_id)')


def context_row():
    row = {'schema': 'report-ads-source/v1', 'table': ads.TABLE,
           'as_of': '2026-11-30T05:30:00+00:00', 'view_sql': view_sql(),
           'view_sha256': hashlib.sha256(view_sql().encode()).hexdigest(),
           'dependencies': {name: {'table_type': 'TABLE'} for name in ads.DEPENDENCIES}}
    row['version_sha256'] = ads.digest(row)
    return row


class AdsSourceVersionTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(ads, 'VIEW_SHA256', context_row()['view_sha256']))
    def test_exact_view_expressions_preserved_and_every_physical_scan_pinned(self):
        row = context_row(); sql = ads.expanded_view(row)
        self.assertEqual(sql.count('FOR SYSTEM_TIME AS OF'), 4)
        self.assertIn('GREATEST(p.cm1, reported.cm1)', sql)
        self.assertIn('USING (campaign_id)', sql)
        for name in ads.DEPENDENCIES:
            self.assertIn('FROM `' + name + '` FOR SYSTEM_TIME', sql)
        outer = f'SELECT a.predicted FROM `{ads.TABLE}` a WHERE report_date BETWEEN @s AND @e'
        pinned = ads.pin_sql(outer, row)
        self.assertTrue(pinned.endswith(') a WHERE report_date BETWEEN @s AND @e'))

    def test_literals_comments_aliases_and_non_ads_queries_are_unchanged(self):
        row = context_row()
        for sql in [f"SELECT '`{ads.TABLE}`' AS text", f'-- FROM `{ads.TABLE}`\nSELECT 1',
                    'SELECT * FROM `p.d.other`']:
            self.assertEqual(ads.pin_sql(sql, row), sql)
        self.assertIn('AS ads_campaign_stats', ads.pin_sql(f'SELECT * FROM `{ads.TABLE}`', row))
        self.assertTrue(ads.pin_sql(f'SELECT a.x FROM `{ads.TABLE}` `a` WHERE a.x > 0',row).endswith(') `a` WHERE a.x > 0'))
        segmented = '.'.join('`' + p + '`' for p in ads.TABLE.split('.'))
        self.assertIn('FOR SYSTEM_TIME', ads.pin_sql('SELECT * FROM ' + segmented, row))
        for sql in [f'SELECT * FROM {ads.TABLE}',
                    'SELECT * FROM `headout-analytics`.analytics_reporting.ads_campaign_stats',
                    f'SELECT * FROM `{ads.TABLE}` FOR SYSTEM_TIME AS OF @old']:
            with self.assertRaises(ValueError):
                ads.pin_sql(sql, row)

    def test_changed_view_dependency_or_invalid_timestamp_cannot_fall_back_live(self):
        for mutate in [lambda r: r.update(as_of="x'); SELECT 1; --"),
                       lambda r: r.update(view_sql=r['view_sql'] + ' WHERE FALSE'),
                       lambda r: r['dependencies'].pop(ads.DEPENDENCIES[0]),
                       lambda r: r['dependencies'][ads.DEPENDENCIES[0]].update(table_type='VIEW')]:
            row = context_row(); mutate(row)
            with self.assertRaises(ValueError): ads.expanded_view(row)
        row = context_row(); row['view_sql'] += ' UNION ALL SELECT * FROM `p.d.unreviewed`'
        row['view_sha256'] = hashlib.sha256(row['view_sql'].encode()).hexdigest()
        with patch.object(ads, 'VIEW_SHA256', row['view_sha256']):
            with self.assertRaisesRegex(ValueError, 'Unreviewed'): ads.expanded_view(row)

    def test_absent_context_keeps_monthly_live_missing_or_corrupt_context_blocks(self):
        sql = f'SELECT * FROM `{ads.TABLE}`'
        with patch.dict(os.environ, {}, clear=True): self.assertEqual(ads.pin_sql(sql), sql)
        with tempfile.TemporaryDirectory() as folder:
            p = Path(folder).resolve() / 'context.json'
            with patch.dict(os.environ, {ads.ENV: str(p)}):
                with self.assertRaises(FileNotFoundError): ads.pin_sql(sql)
                row = context_row(); row['as_of'] = '2026-11-30T06:00:00+00:00'
                p.write_text(json.dumps(row))
                with self.assertRaisesRegex(ValueError, 'identity'): ads.context()
                p.unlink(); p.symlink_to(Path(folder) / 'missing')
                with self.assertRaises(ValueError): ads.context()

    def test_capture_refuses_refresh_race_overwrite_and_failed_physical_version(self):
        now = dt.datetime(2026, 11, 30, 5, 30, tzinfo=dt.timezone.utc)
        def table(name):
            return Mock(table_type='VIEW' if name == ads.TABLE else 'TABLE',
                        view_query=view_sql() if name == ads.TABLE else None,
                        modified=now-dt.timedelta(minutes=2), created=now-dt.timedelta(days=1),
                        schema=[bigquery.SchemaField('campaign_id', 'STRING')])
        tables = {name: table(name) for name in [ads.TABLE, *ads.DEPENDENCIES]}
        bq = Mock(); bq.get_table.side_effect = lambda name, **kw: tables[name]
        bq.query.return_value.result.return_value = [{'stamp': now}]
        with tempfile.TemporaryDirectory() as folder, patch('bq.client', return_value=bq):
            path = Path(folder).resolve() / 'context.json'
            row = ads.capture(path)
            self.assertEqual(row['as_of'], ads.timestamp(now.isoformat()))
            calls = bq.query.call_args_list
            self.assertTrue(calls[-1].kwargs['job_config'].dry_run)
            self.assertEqual(calls[-1].args[0].count('FOR SYSTEM_TIME'), 4)
            self.assertEqual(calls[-1].kwargs['job_config'].maximum_bytes_billed, 80*1024**3)
            with self.assertRaisesRegex(ValueError, 'already exists'): ads.capture(path)
            path.unlink()
            bq.query.side_effect = [bq.query.return_value, RuntimeError('version no longer available')]
            with self.assertRaisesRegex(RuntimeError, 'version no longer'): ads.capture(path)
            self.assertFalse(path.exists())
            bq.query.side_effect = None
            before = [copy.deepcopy(tables[n]) for n in [ads.TABLE, *ads.DEPENDENCIES]]
            changed = [copy.deepcopy(t) for t in before]
            changed[1].modified = now
            bq.get_table.side_effect = before + changed
            with self.assertRaisesRegex(ValueError, 'refreshed'): ads.capture(path)
            self.assertFalse(path.exists())

    def test_plan_pins_all_producers_and_independent_guards_before_generation(self):
        plan = run_v2_release.build_plan('2026-11-22', Path('/stage'), deploy=True,
                                       post_alerts=True, base_notebook=Path('/base'))
        names = [s.name for s in plan]
        self.assertLess(names.index('ads-source-version-preflight'), names.index('predicted-paid-source-preflight'))
        for step in plan:
            if step.name in ('build-markets', 'build-headout', 'combined-v2-gate', 'alerts-dry-run',
                             'source-reconciliation', 'pre-deploy-source-reconciliation',
                             'predicted-paid-source-preflight', 'predicted-paid-reconciliation',
                             'pre-deploy-predicted-paid-reconciliation'):
                self.assertTrue(step.env[ads.ENV].endswith('/ads_source_epoch.json'))
        baseline = next(s for s in plan if s.name == 'baseline')
        _, env, _ = report_release.execution(baseline, Path('/pkg'), {ads.ENV: '/old'})
        self.assertNotIn(ads.ENV, env)

    def test_authority_allows_data_refresh_but_rejects_definition_or_schema_changes(self):
        now = dt.datetime(2026,11,30,5,30,tzinfo=dt.timezone.utc)
        tables = {name: Mock(table_type='VIEW' if name==ads.TABLE else 'TABLE',
                            view_query=view_sql() if name==ads.TABLE else None,
                            modified=now,created=now-dt.timedelta(days=1),
                            schema=[bigquery.SchemaField('campaign_id','STRING')])
                  for name in [ads.TABLE,*ads.DEPENDENCIES]}
        row=context_row();row['dependencies']={name:ads.metadata(tables[name]) for name in ads.DEPENDENCIES}
        bq=Mock();bq.get_table.side_effect=lambda name,**kw:tables[name]
        tables[ads.DEPENDENCIES[0]].modified=now+dt.timedelta(minutes=5)
        ads.verify_authority(row,bq)
        tables[ads.DEPENDENCIES[0]].schema=[bigquery.SchemaField('different','INTEGER')]
        with self.assertRaisesRegex(ValueError,'schema/type'):ads.verify_authority(row,bq)
        tables[ads.TABLE].view_query += ' WHERE FALSE'
        with self.assertRaisesRegex(ValueError,'definition'):ads.verify_authority(row,bq)

    def test_live_refresh_does_not_change_sql_version_and_independent_checks_stay_fresh(self):
        original = bigquery.Client.query; result = bigquery.QueryJob.result
        if getattr(bigquery.Client, '_report_runtime_installed', False): self.skipTest('already guarded')
        with tempfile.TemporaryDirectory() as folder:
            p = Path(folder).resolve() / 'context.json'; p.write_text(json.dumps(context_row()))
            calls = []; live_value = [200]
            def backend(client, sql, cfg, original, kwargs):
                calls.append((sql, cfg))
                return 100 if sql.count('FOR SYSTEM_TIME AS OF') == 4 else live_value[0]
            try:
                with patch.dict(os.environ, {ads.ENV: str(p)}), patch.object(runtime, 'harden_http'), \
                     patch.object(runtime, 'submit', side_effect=backend):
                    runtime.install(); fake = Mock(default_query_job_config=None)
                    self.assertEqual(bigquery.Client.query(fake, f'SELECT SUM(predicted) FROM `{ads.TABLE}`'),100)
                    # A later independent read uses no producer journal and the same
                    # version, even though the live dependencies may have refreshed.
                    step = Mock(); step.name = 'predicted-paid-reconciliation'; step.command = ('python3', 'gate.py')
                    _, env, _ = report_release.execution(step, Path('/pkg'),
                        {ads.ENV: str(p), 'REPORT_QUERY_JOURNAL': '/producer'})
                    self.assertNotIn('REPORT_QUERY_JOURNAL', env)
                    live_value[0] = 300
                    self.assertEqual(bigquery.Client.query(fake, f'SELECT SUM(predicted) FROM `{ads.TABLE}`'),100)
                    with patch.dict(os.environ, {ads.ENV:''}):
                        self.assertEqual(bigquery.Client.query(fake, f'SELECT SUM(predicted) FROM `{ads.TABLE}`'),300)
                self.assertEqual(calls[0][0], calls[1][0])
                self.assertTrue(all(cfg.use_query_cache is False for _, cfg in calls[:2]))
                self.assertEqual(calls[0][0].count('FOR SYSTEM_TIME'), 4)
            finally:
                bigquery.Client.query = original; bigquery.QueryJob.result = result
                if hasattr(bigquery.Client, '_report_runtime_installed'):
                    delattr(bigquery.Client, '_report_runtime_installed')
