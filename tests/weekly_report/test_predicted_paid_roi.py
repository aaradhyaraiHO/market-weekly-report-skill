import copy
import datetime as dt
import json
import gzip
import importlib.util
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import pandas as pd

ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT/'scripts/weekly_report'))
import config
import fetch
import paid_roi
import paid_roi_guard as guard
from build_snapshot import _weekly_metrics
from headline_v2 import _metric_views, _aggregate_weekly, _metric_blocks, _ce_drawer_metrics
from headline_v2 import build_headline_view
from paid_platforms import attach_aggregate_platforms
from run_v2_release import build_plan


class PredictedPaidROI(unittest.TestCase):
    def source(self):
        return dict(cm1=120,cm1_predicted=150,spend=100,coupon_wallet=10,
            cm1_g=80,cm1_predicted_g=100,spend_g=60,coupon_wallet_g=5,
            conversions=10,conversions_g=6,paid_clicks=100,paid_clicks_g=60,
            paid_impressions=1000,offline_revenue=130,offline_revenue_g=90,
            sis_impr=600,sis_elig=1200,conv_value_gbv=500)

    def test_addition_preserves_every_reported_business_and_bucket_operand(self):
        source=self.source();old={k:v for k,v in source.items() if not k.startswith('cm1_predicted')}
        before=_weekly_metrics(None,old);after=_weekly_metrics(None,source)
        self.assertAlmostEqual(after['roi_predicted_pct'],150/110*100)
        for key,value in before.items():
            if key!='paid_platforms':self.assertEqual(after[key],value,key)
        self.assertEqual(after['roi_pct'],before['roi_pct'])
        self.assertEqual(after['paid_cvr_pct'],10)
        self.assertEqual(after['paid_platforms']['google']['roi_pct'],before['paid_platforms']['google']['roi_pct'])

    def test_sum_then_divide_and_platforms(self):
        source=self.source();row={};frame=pd.DataFrame([source,source])
        paid_roi.attach_frame(row,frame);attach_aggregate_platforms(row,frame)
        self.assertAlmostEqual(row['roi_predicted_pct'],300/220*100)
        p=row['paid_platforms'];self.assertAlmostEqual(p['google']['roi_predicted_pct'],200/130*100)
        self.assertAlmostEqual(p['bing']['roi_predicted_pct'],100/90*100)
        frame.loc[1,'cm1_predicted']=None
        paid_roi.attach_frame(row,frame);self.assertIsNone(row['roi_predicted_pct'])

    def test_null_invalid_and_zero_cost_are_not_guessed(self):
        for value in (None,float('nan'),float('inf'),True):
            self.assertIsNone(paid_roi.ratio(value,100,10))
        self.assertIsNone(paid_roi.ratio(100,0,0))
        self.assertIsNone(paid_roi.ratio(100,100,None))

    def test_headline_comparison_never_mixes_reported_and_predicted(self):
        rows=[dict(week='2026-11-15',roi_pct=80,roi_predicted_pct=110),
              dict(week='2026-11-22',roi_pct=90,roi_predicted_pct=130)]
        block={'paid_roi':dict(field='roi_predicted_pct',ly_field='roi_predicted_pct',label=paid_roi.LABEL,
                              w0=130,wm1=110,delta_abs=20,delta_pct=100*(130/110-1))}
        ly=[dict(week='2026-11-22',roi_pct=200,roi_predicted_pct=125)]
        view=_metric_views({'key_metrics':block},rows,ly)[0]
        self.assertEqual(view['ly_w0'],125);self.assertEqual(view['series'][-1]['ty'],130)
        self.assertAlmostEqual(view['yoy_pct'],4);self.assertEqual(view['basis'],paid_roi.VERSION)
        # An old snapshot still uses its original report definition.
        block['paid_roi']['field']='roi_pct'
        self.assertEqual(_metric_views({'key_metrics':block},rows,ly)[0]['ly_w0'],200)

    def test_actual_headline_and_alert_consume_same_predicted_values(self):
        path=ROOT/'tests/weekly_report/fixtures/captured/snapshot_dense_2026-08-02.json.gz'
        with gzip.open(path,'rt') as handle:snapshot=json.load(handle)
        original=copy.deepcopy(snapshot)
        weekly=snapshot['market_summary']['weekly']
        ly=snapshot['market_summary']['weekly_ly']
        for rows in (weekly,ly):
            for row in rows:
                row['paid_roi_basis']=paid_roi.VERSION
                row['roi_predicted_pct']=125 if rows is ly else 130
        weekly[-2]['roi_predicted_pct']=110
        snapshot['market_summary']['headlines']['key_metrics']['paid_roi']={
            'label':paid_roi.LABEL,'field':'roi_predicted_pct','ly_field':'roi_predicted_pct',
            'w0':130,'wm1':110,'delta_abs':20,'delta_pct':100*(130/110-1),'has_ly':True}
        headline=build_headline_view(snapshot)
        metric=next(r for r in headline['detail']['metrics'] if r['key']=='paid_roi')
        self.assertEqual((metric['w0'],metric['wm1'],metric['ly_w0']),(130,110,125))
        module_spec=importlib.util.spec_from_file_location('predicted_roi_alert',ROOT/'alert/v2/weekly_alert_v2.py')
        alert=importlib.util.module_from_spec(module_spec);module_spec.loader.exec_module(alert)
        blocks=alert.alert_1_kpi_blocks(headline,dict(revenue=100,vs_lw_pct=1,vs_ly_pct=2,
            target_attainment_pct=90,forecast_revenue=900,monthly_goal=1000))
        serialized=json.dumps(blocks)
        self.assertIn('Paid ROI (Predicted)',serialized)
        self.assertIn('130.00%',serialized)
        self.assertIn('reported inputs',serialized)
        self.assertEqual(snapshot['ces'],original['ces'])
        for row,before in zip(weekly,original['market_summary']['weekly']):
            for key,value in before.items():self.assertEqual(row[key],value,key)

    def test_country_aggregation_uses_complete_predicted_operands(self):
        row={**_weekly_metrics(None,self.source()),'week':'2026-11-22'}
        rows=_aggregate_weekly([{'ce_id':'1','weekly':[row]},{'ce_id':'2','weekly':[row]}],'weekly')
        self.assertAlmostEqual(rows[0]['roi_predicted_pct'],150/110*100)
        self.assertEqual(_metric_blocks(rows,rows)['paid_roi']['field'],'roi_predicted_pct')
        metrics=_ce_drawer_metrics([row],[row])['paid']
        self.assertIn('Paid ROI (Predicted)',[r['label'] for r in metrics])
        self.assertIn('Paid ROI (Reported)',[r['label'] for r in metrics])

    def test_query_fails_closed_for_missing_or_invalid_prediction_evidence(self):
        for frame in (pd.DataFrame([self.source()]),pd.DataFrame([{**self.source(),'predicted_missing_rows':1}])):
            with patch.object(fetch,'query_df',return_value=frame):
                with self.assertRaisesRegex(ValueError,'Incomplete predicted'):
                    fetch.ce_weekly_ads(None,dt.date(2026,11,22),dt.date(2026,11,28))

    def source_rows(self):
        rows=[]
        for market in config.MARKETS.values():
            for offset in (0,-7,-364):
                for day in range(7):
                    for platform in ('Google Ads','Microsoft Ads'):
                        rows.append(dict(report_date=str(dt.date(2026,11,22)+dt.timedelta(days=offset+day)),
                            market=market,ad_platform=platform,source_rows=1,missing_rows=0,
                            cm1_predicted=150.,spend=100.,coupon_wallet=10.))
        return rows

    def test_source_gate_checks_all_eighteen_scopes_and_historical_windows(self):
        rows=self.source_rows();result=guard.check('2026-11-22',source=rows)
        self.assertEqual(result['status'],'passed');self.assertEqual(len(result['markets']),18)
        self.assertTrue(all(len(v)==3 for v in result['markets'].values()))
        rows[0]['missing_rows']=1
        self.assertEqual(guard.check('2026-11-22',source=rows)['status'],'failed')
        self.assertEqual(guard.check('2026-11-22',source=[])['status'],'failed')

    def test_independent_reconciliation_blocks_wrong_basis_and_stale_operands(self):
        source=self.source_rows();expected=guard.check('2026-11-22',source=source)
        with tempfile.TemporaryDirectory() as folder:
            paths=[]
            for slug,facts in expected['markets'].items():
                weekly=[];ly=[]
                for fact in facts:
                    row={k:fact[k] for k in ('cm1_predicted','spend','coupon_wallet','roi_predicted_pct')}
                    row.update(week='2026-11-22' if fact['period']=='LY' else fact['start'],paid_roi_basis=paid_roi.VERSION)
                    scalar=len(config.MARKETS) if slug=='headout' else 1
                    row['paid_platforms']={p:dict(cm1_predicted=1050.*scalar,spend=700.*scalar,coupon_wallet=70.*scalar,
                        roi_predicted_pct=150/110*100) for p in ('google','bing')}
                    (ly if fact['period']=='LY' else weekly).append(row)
                metric=dict(field='roi_predicted_pct',ly_field='roi_predicted_pct',w0=150/110*100,wm1=150/110*100)
                snap=dict(meta=dict(week_start='2026-11-22',market_slug=slug,market=config.MARKETS.get(slug,'Headout')),
                    market_summary=dict(weekly=weekly,weekly_ly=ly,headlines=dict(key_metrics=dict(paid_roi=metric))))
                path=Path(folder)/f'{slug}.json';path.write_text(json.dumps(snap));paths.append(path)
            self.assertEqual(guard.check('2026-11-22',paths,source)['status'],'passed')
            snap=json.loads(paths[0].read_text());snap['market_summary']['headlines']['key_metrics']['paid_roi']['field']='roi_pct'
            snap['market_summary']['weekly'][0]['cm1_predicted']+=10
            paths[0].write_text(json.dumps(snap))
            result=guard.check('2026-11-22',paths,source)
            self.assertEqual(result['status'],'failed')
            self.assertTrue(any('headline' in x for x in result['failures']))
            self.assertTrue(any('independent source' in x for x in result['failures']))
            self.assertEqual(guard.check('2026-11-22',paths[:-1],source)['status'],'failed')

    def test_gate_precedes_copy_staging_and_deployment(self):
        steps=build_plan('2026-11-22',Path('/test/notebook'),deploy=True,post_alerts=True)
        names=[s.name for s in steps]
        for a,b in [('predicted-paid-source-preflight','seed-notebook'),('predicted-paid-reconciliation','stage-notebook'),
                    ('pre-deploy-predicted-paid-reconciliation','deploy-vercel')]:
            self.assertLess(names.index(a),names.index(b))
        self.assertTrue(all(not s.external_write for s in steps if 'predicted-paid' in s.name))


if __name__=='__main__':unittest.main()
