import datetime as dt
from pathlib import Path
import sys
import unittest
sys.path.insert(0,str(Path(__file__).resolve().parents[2]/'scripts/weekly_report'))
import report_contract as c

class ContractTests(unittest.TestCase):
    def test_independent_omni_operand_inventory(self):
        # Literal reviewed source inventory; does not derive expectations from producer constants.
        expected={'sum_google_ads_spend','sum_google_split_ads_spend','sum_google_brand_ads_spend',
            'sum_google_remarketing_ads_spend','sum_pmax_ads_spend','sum_travel_ads_spend',
            'sum_microsoft_ads_spend','sum_microsoft_split_ads_spend','sum_microsoft_brand_ads_spend',
            'sum_microsoft_remarketing_ads_spend','sum_facebook_ads_spend','sum_facebook_split_ads_spend',
            'sum_facebook_remarketing_ads_spend','sum_apple_ads_spend','sum_criteo_remarketing_ads_spend'}
        self.assertEqual(set(c.AD_COSTS),expected); self.assertEqual(len(c.AD_COSTS),15)
        self.assertIn('COALESCE(sum_microsoft_brand_ads_spend, 0)',c.ad_cost_sql(null_policy='bing_only'))
        self.assertNotIn('COALESCE(sum_google_ads_spend',c.ad_cost_sql(null_policy='bing_only'))
        self.assertEqual(c.ad_cost_sql(null_policy='all_zero').count('COALESCE('),15)

    def test_q4_company_goal_is_90_and_no_2027_target_inferred(self):
        self.assertEqual(c.COMPANY_TARGETS[4][c.OKR_IDS[3]],'+90% YoY')
        self.assertEqual(c.COMPANY_GEL_TARGET_SOURCE['source_cells'][4],'G30')

    def test_status_needs_target_baseline_and_complete_week_progress(self):
        kw=dict(cutoff=dt.date(2026,11,14),value=49,revenue_ly=100,target=90)
        self.assertEqual(c.gel_progress(**kw)['status'],'At risk')
        self.assertEqual(c.gel_progress(**{**kw,'target':None})['status'],'Status unavailable')
        self.assertEqual(c.gel_progress(**{**kw,'revenue_ly':0})['status'],'Status unavailable')
        self.assertEqual(c.gel_progress(**{**kw,'cutoff':dt.date(2026,10,10)})['status'],'Tracking')

    def test_market_target_provenance_matches_verified_sheet_rows(self):
        import json
        root=Path(__file__).resolve().parents[2]
        source=json.loads((root/'tests/weekly_report/fixtures/okr_market_target_source_2026-11-22.json').read_text())
        targets=json.loads((root/'alert/v2/okr_market_targets.json').read_text())
        rows={r['row']:r for r in source['rows']}
        self.assertEqual(targets['source']['spreadsheet_id'], source['spreadsheet_id'])
        self.assertEqual(targets['source']['sheet_id'], source['sheet_id'])
        self.assertEqual(targets['source']['verified_on'], source['observed_on'])
        self.assertEqual(rows[int(targets['source']['kr_cell'][1:])]['label'],targets['source']['kr_text'])
        for record in targets['markets'].values():
            for quarter,period in record['periods'].items():
                self.assertEqual(period['cell'][0], {'Q3':'F','Q4':'G'}[quarter[-2:]])
                row=rows[int(period['cell'][1:])]
                self.assertEqual(row['label'],record['source_market'])
                self.assertEqual(row[quarter[-2:]],period['raw'])
                self.assertEqual(float(row[quarter[-2:]].strip('%')),period['value'])
        self.assertEqual(set(targets['markets']),{'france','italy','iberia'})
        for record in targets['excluded_ownership_targets']:
            row=rows[int(record['cell'][1:])]
            self.assertEqual(row['label'], record['source_market'])
            self.assertEqual(row['Q4'], record['q4_raw'])
