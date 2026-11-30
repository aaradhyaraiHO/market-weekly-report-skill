from __future__ import annotations

import gzip
from copy import deepcopy
import importlib.util
import json
import sys
import tempfile
import unittest
from unittest import mock
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
REPORT_DIR = ROOT / "scripts" / "weekly_report"
ALERT_V2 = ROOT / "alert" / "v2" / "weekly_alert_v2.py"
OKR_BUILDER_V2 = ROOT / "alert" / "v2" / "build_market_okr_results.py"
READINESS_V2 = ROOT / "alert" / "v2" / "check_readiness.py"
DENSE_FIXTURE = Path(__file__).parent / "fixtures" / "captured" / "snapshot_dense_2026-08-02.json.gz"

sys.path.insert(0, str(REPORT_DIR))
import headline_v2  # noqa: E402


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(module)
    return module


weekly_alert_v2 = _load("weekly_alert_v2_contract", ALERT_V2)
build_market_okr_results = _load("build_market_okr_results_contract", OKR_BUILDER_V2)
check_readiness = _load("check_readiness_contract", READINESS_V2)


class WeeklyAlertV2Contract(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with gzip.open(DENSE_FIXTURE, "rt") as fixture:
            cls.market = json.load(fixture)
        trend = cls.market["market_summary"]["headlines"]["week_header"]["trend"]
        ce_ids = [str(row["ce_id"]) for row in trend["top_gainers"] + trend["top_droppers"]]
        goal = {
            "month": "2026-08",
            "monthly_goal": 2_000_000,
            "mtd_revenue": 600_000,
            "forecast_revenue": 1_800_000,
            "as_of": "2026-08-08",
            "ce_target_pacing": {
                ce_id: {"mtd_gap": -1_000, "mtd_gap_pct": -10.0, "monthly_goal": 20_000}
                for ce_id in ce_ids
            },
        }
        cls.headline = headline_v2.build_headline_view(cls.market, goal)
        cls.bgms = {"markets": {cls.headline["market_slug"]: {"slack_user_ids": ["U123ABC"]}}}

    def test_two_message_shape_uses_v2_headline_and_no_v1_tables(self):
        payload = weekly_alert_v2.build_payload(self.headline, self.bgms)

        self.assertEqual(len(payload["messages"]), 2)
        self.assertEqual(payload["messages"][0]["threads"], [])
        top, bottom = weekly_alert_v2.report_movers(self.headline)
        self.assertEqual(len(payload["messages"][1]["threads"]), len({
            str(row["ce_id"]) for row in top + bottom
        }))
        self.assertEqual(payload["_v2"]["headline_source"], "codex/v2-market-headlines")
        self.assertEqual(payload["_v2"]["format_version"], "2026-08-17.2")
        self.assertTrue(payload["_v2"]["format_locked"])
        rendered = json.dumps(payload, ensure_ascii=False)
        self.assertIn("<@U123ABC>", rendered)
        tables = [
            block for block in payload["messages"][0]["blocks"]
            if block.get("type") == "table"
        ]
        self.assertEqual(len(tables), 3)
        self.assertNotIn("|KPI|Actual|", rendered)
        self.assertIn(":bar_chart: *Revenue*", rendered)
        self.assertIn("*Overall*", rendered)
        self.assertIn("*Paid · Google Search + Bing*", rendered)
        self.assertIn("calculated-CM fallback before Sep 2025", rendered)
        self.assertIn('"text": "Revenue"', rendered)
        self.assertIn('"text": "Overall ROI"', rendered)
        self.assertIn('"text": "AOV"', rendered)
        self.assertIn('"text": "Take rate"', rendered)
        self.assertIn('"text": "Paid ROI"', rendered)
        self.assertIn('"text": "Paid clicks"', rendered)
        self.assertIn('"text": "Paid CVR"', rendered)
        self.assertIn("Open this market's weekly report", rendered)
        self.assertNotIn("F0BKPP4C7GC", rendered)
        self.assertNotIn("Add report feedback", rendered)
        self.assertIn("Top 5", rendered)
        self.assertIn("Bottom 5", rendered)
        self.assertNotIn("Losing Money", rendered)
        self.assertNotIn("RPC Fluctuations", rendered)

        alert_1_blocks = payload["messages"][0]["blocks"]
        self.assertIn("Open this market's weekly report", alert_1_blocks[1]["text"]["text"])
        alert_2_blocks = payload["messages"][1]["blocks"]
        self.assertIn("Open the weekly report", alert_2_blocks[1]["text"]["text"])
        expected_url = (
            "https://market-notebook.vercel.app/weekly-report-"
            f"{weekly_alert_v2.LEDGER_SLUG.get(self.headline['market_slug'], self.headline['market_slug'].replace('_', '-'))}-"
            f"{self.headline['week_start']}"
        )
        self.assertIn(expected_url, rendered)

    def test_explicit_report_url_is_preserved(self):
        explicit = "https://example.test/report"
        payload = weekly_alert_v2.build_payload(
            self.headline, self.bgms, report_url=explicit
        )
        self.assertIn(explicit, json.dumps(payload))

    def test_market_and_headout_default_keep_report_link_without_feedback_canvas(self):
        for slug, label in ((self.headline['market_slug'], self.headline['market']), ('headout', 'Headout (all markets)')):
            with self.subTest(slug=slug):
                headline = deepcopy(self.headline)
                headline.update(market_slug=slug, market=label)
                bgms = {'markets': {slug: {'slack_user_ids': ['U123ABC']}}}
                payload = weekly_alert_v2.build_payload(headline, bgms)
                first = json.dumps(payload['messages'][0], ensure_ascii=False)
                self.assertIn('Open this market\'s weekly report', first)
                self.assertIn('<@U123ABC>', first)
                self.assertNotIn('Add report feedback', first)
                self.assertNotIn('slack.com/docs/', first)

    def test_explicit_feedback_opt_in_changes_only_first_ping_link_block(self):
        for slug in (self.headline['market_slug'], 'headout'):
            with self.subTest(slug=slug):
                headline = deepcopy(self.headline)
                headline['market_slug'] = slug
                bgms = {'markets': {slug: {'slack_user_ids': ['U123ABC']}}}
                default = weekly_alert_v2.build_payload(headline, bgms)
                explicit = weekly_alert_v2.build_payload(headline, bgms, feedback_canvas_url='https://headout.slack.com/docs/T029AQ5LB/F0BKPP4C7GC')
                self.assertIn('Add report feedback', explicit['messages'][0]['blocks'][1]['text']['text'])
                explicit['messages'][0]['blocks'][1] = deepcopy(default['messages'][0]['blocks'][1])
                self.assertEqual(default, explicit)

    def test_cli_default_omits_feedback_for_market_and_headout(self):
        with tempfile.TemporaryDirectory() as directory:
            for slug in (self.headline['market_slug'], 'headout'):
                with self.subTest(slug=slug):
                    headline = deepcopy(self.headline)
                    headline['market_slug'] = slug
                    bgms = {'_growth_recipients_resolved': True, 'markets': {slug: {'slack_user_ids': ['U123ABC']}}}
                    output = Path(directory) / (slug + '.json')
                    with mock.patch.object(weekly_alert_v2, 'load_headline', return_value=headline), mock.patch.object(weekly_alert_v2, '_read_json', return_value=bgms), mock.patch.object(sys, 'argv', ['weekly_alert_v2.py', '--file', 'unused.html', '--out', str(output)]):
                        weekly_alert_v2.main()
                    payload = json.loads(output.read_text())
                    self.assertNotIn('Add report feedback', json.dumps(payload))
                    self.assertIn('Open this market\'s weekly report', json.dumps(payload))

    def test_uk_and_benelux_tag_uday_as_the_bgm(self):
        configured = json.loads(weekly_alert_v2.DEFAULT_BGMS.read_text())["markets"]
        self.assertEqual(configured["united_kingdom"]["slack_user_ids"], ["U044MT6TCEN"])
        self.assertEqual(configured["benelux"]["slack_user_ids"], ["U044MT6TCEN"])

    def test_alert_1_uses_native_table_cells_for_each_v1_kpi(self):
        payload = weekly_alert_v2.build_payload(self.headline, self.bgms)
        tables = [
            block for block in payload["messages"][0]["blocks"]
            if block.get("type") == "table"
        ]
        by_key = {row["key"]: row for row in self.headline["detail"]["metrics"]}

        self.assertEqual([len(table["rows"]) for table in tables], [2, 4, 4])
        cells = [
            cell["text"]
            for table in tables
            for row in table["rows"]
            for cell in row
        ]
        self.assertTrue(all(cell.get("type") == "raw_text" for table in tables for row in table["rows"] for cell in row))
        self.assertIn(weekly_alert_v2.fmt_attainment(by_key["roi1"]["w0"], 2), cells)
        self.assertIn(weekly_alert_v2.fmt_attainment(by_key["paid_roi"]["w0"], 2), cells)
        self.assertIn(weekly_alert_v2.fmt_money(by_key["aov"]["w0"]), cells)
        self.assertIn(weekly_alert_v2.fmt_attainment(by_key["tr_pct"]["w0"], 2), cells)
        self.assertIn(weekly_alert_v2.fmt_count(by_key["paid_clicks"]["w0"]), cells)
        self.assertIn(weekly_alert_v2.fmt_attainment(by_key["paid_cvr"]["w0"], 2), cells)
        self.assertTrue(any("projected" in value for value in cells))
        self.assertEqual(cells.count("KPI"), 3)
        for key in ("roi1", "aov", "tr_pct", "paid_roi", "paid_clicks", "paid_cvr"):
            self.assertIn(weekly_alert_v2.fmt_delta(by_key[key]["yoy_pct"], 1), cells)

    def test_optional_restored_metrics_render_unavailable_without_breaking_alert(self):
        headline = dict(self.headline)
        headline["detail"] = {"metrics": []}

        payload = weekly_alert_v2.build_payload(headline, self.bgms)
        tables = [
            block for block in payload["messages"][0]["blocks"]
            if block.get("type") == "table"
        ]
        rows = {
            row[0]["text"]: [cell["text"] for cell in row[1:]]
            for table in tables for row in table["rows"][1:]
        }
        for label in ("Overall ROI", "Paid ROI", "Paid clicks", "Paid CVR"):
            self.assertEqual(rows[label], ["—", "—", "—"])

    def test_movers_preserve_v2_order_and_thread_order(self):
        top, bottom = weekly_alert_v2.report_movers(self.headline)
        payload = weekly_alert_v2.build_payload(self.headline, self.bgms)
        expected = []
        for row in top + bottom:
            ce_id = str(row["ce_id"])
            if ce_id not in expected:
                expected.append(ce_id)

        self.assertEqual(payload["_rca"]["ce_ids"], expected)
        self.assertEqual(
            [thread["$rca"] for thread in payload["messages"][1]["threads"]],
            expected,
        )

    def test_movers_render_as_native_slack_tables(self):
        payload = weekly_alert_v2.build_payload(self.headline, self.bgms)
        top, bottom = weekly_alert_v2.report_movers(self.headline)
        tables = [
            block for block in payload["messages"][1]["blocks"]
            if block.get("type") == "table"
        ]

        self.assertEqual(len(tables), 2)
        self.assertEqual([len(table["rows"]) for table in tables], [len(top) + 1, len(bottom) + 1])
        self.assertEqual(
            [cell["text"] for cell in tables[0]["rows"][0]],
            ["CE", "Revenue", "vs LW", "vs L4W", "vs LY", "Target"],
        )
        self.assertTrue(all(
            cell["type"] == "raw_text"
            for table in tables
            for row in table["rows"]
            for cell in row
        ))
        self.assertIn(str(top[0]["ce_id"]), tables[0]["rows"][1][0]["text"])
        self.assertIn(str(bottom[0]["ce_id"]), tables[1]["rows"][1][0]["text"])

    def test_mover_target_without_pacing_renders_unavailable(self):
        row = dict(self.headline["movers"]["gains"][0])
        row["monthly_target"] = 20_000
        row["target_mtd_attainment_pct"] = None

        rendered = weekly_alert_v2._mover_line(row, "top")

        self.assertIn("Target Unavailable", rendered)
        self.assertNotIn("Target No target", rendered)

    def test_schema_v1_html_is_rejected_as_a_fallback(self):
        html = '<script id="report-data" type="application/json">{"schema_version":1,"markets":[]}</script>'
        with tempfile.TemporaryDirectory(prefix="alert-v2-") as tmp:
            path = Path(tmp) / "v1.html"
            path.write_text(html)
            with self.assertRaisesRegex(ValueError, "V1 report-data is not a fallback"):
                weekly_alert_v2.load_headline(path, "north_america")

    def test_missing_bgm_and_stale_target_fail_closed(self):
        with self.assertRaisesRegex(ValueError, "No BGM Slack IDs"):
            weekly_alert_v2.build_payload(self.headline, {"markets": {}})

        stale = dict(self.headline)
        stale["monthly"] = {"state": "stale"}
        with self.assertRaisesRegex(ValueError, "no current approved target"):
            weekly_alert_v2.build_payload(stale, self.bgms)

    def test_okr_is_optional_until_selection_is_finalized(self):
        pending = weekly_alert_v2.build_payload(self.headline, self.bgms)
        configured = weekly_alert_v2.build_payload(
            self.headline,
            self.bgms,
            {"markets": {self.headline["market_slug"]: [
                {"label": "Grow Pro+ CEs", "current": "48", "target": "53", "status": "At risk"}
            ]}},
        )

        self.assertEqual(pending["_v2"]["okr_selection_status"], "pending")
        self.assertEqual(configured["_v2"]["okr_selection_status"], "configured")
        self.assertIn("Grow Pro+ CEs", json.dumps(configured))

    def test_okr_block_links_tracker_and_keeps_methodology_out_of_scan_copy(self):
        rows = build_market_okr_results.build_results(
            [{
                "market": "North America",
                "pro_plus_ces": 43,
                "new_pro_plus_mature_on_pace": 7,
                "new_pro_plus_mature_reached": 4,
                "new_pro_plus_emerging_growth_on_pace": 5,
                "new_pro_plus_emerging_growth_reached": 2,
                "gel_revenue_ty": 125000,
                "gel_revenue_ly": 100000,
                "gel_yoy_pct": 25.0,
            }],
            {self.headline["market_slug"]: "North America"},
            self.headline["week_start"],
        )
        for row, status in zip(rows["markets"][self.headline["market_slug"]], [
            ":large_green_circle: On track",
            ":large_yellow_circle: At risk",
            ":large_yellow_circle: At risk",
            ":large_green_circle: On track",
        ]):
            row["status"] = status

        payload = weekly_alert_v2.build_payload(self.headline, self.bgms, rows)
        okr_block = next(
            block["text"]["text"]
            for block in payload["messages"][0]["blocks"]
            if block.get("type") == "section"
            and isinstance(block.get("text"), dict)
            and "Selected OKRs" in block["text"].get("text", "")
        )

        self.assertIn("<https://central-tracking.vercel.app/okr-tracker|Selected OKRs>", okr_block)
        self.assertIn("*New Pro+ CEs · Mature* — 7 on pace (4 reached)", okr_block)
        self.assertIn("*New Pro+ CEs · Emerging & Growth* — 5 on pace (2 reached)", okr_block)
        self.assertIn("*Non-POI GEL revenue* — +25.0% YoY QTD", okr_block)
        self.assertNotIn("L92 predicted revenue", okr_block)
        self.assertNotIn("prior 4 quarters", okr_block)

    def test_okr_sidecar_week_must_match_headline(self):
        stale = {
            "week_start": "2026-07-26",
            "markets": {self.headline["market_slug"]: [
                {"label": "Grow cumulative Pro+ CEs", "current": "42 CEs"}
            ]},
        }
        with self.assertRaisesRegex(ValueError, "does not match headline week"):
            weekly_alert_v2.build_payload(self.headline, self.bgms, stale)


class MarketOKRBuilderContract(unittest.TestCase):
    def test_market_result_has_exact_four_selected_krs(self):
        rows = [{
            "market": "North America",
            "pro_plus_ces": 43,
            "new_pro_plus_mature_on_pace": 7,
            "new_pro_plus_mature_reached": 4,
            "new_pro_plus_emerging_growth_on_pace": 5,
            "new_pro_plus_emerging_growth_reached": 2,
            "gel_revenue_ty": 125000,
            "gel_revenue_ly": 100000,
            "gel_yoy_pct": 25.0,
        }]
        payload = build_market_okr_results.build_results(
            rows, {"north_america": "North America"}, "2026-08-02"
        )
        results = payload["markets"]["north_america"]

        self.assertEqual([row["id"] for row in results], list(build_market_okr_results.OKR_IDS))
        self.assertEqual(results[0]["current"], "43 CEs")
        self.assertEqual(results[1]["current"], "7 on pace")
        self.assertEqual(results[1]["reached"], 4)
        self.assertEqual(results[2]["current"], "5 on pace")
        self.assertEqual(results[2]["reached"], 2)
        self.assertEqual(results[3]["current"], "+25.0% YoY")
        self.assertEqual(
            [row["status"] for row in results],
            ["Status unavailable"] * 4,
        )
        self.assertEqual(results[3]["status_reason"], "market_target_unavailable")
        self.assertEqual(payload["week_end"], "2026-08-08")

    def test_company_result_adds_q3_targets_without_leaking_them_to_markets(self):
        rows = [{
            "market": "Headout",
            "pro_plus_ces": 477,
            "new_pro_plus_mature_on_pace": 49,
            "new_pro_plus_mature_reached": 23,
            "new_pro_plus_emerging_growth_on_pace": 24,
            "new_pro_plus_emerging_growth_reached": 14,
            "gel_revenue_ty": 5_400_000,
            "gel_revenue_ly": 2_800_000,
            "gel_yoy_pct": 95.3,
        }]
        payload = build_market_okr_results.build_results(
            rows, {"headout": "Headout"}, "2026-08-16"
        )

        self.assertEqual(
            [row["target"] for row in payload["markets"]["headout"]],
            ["500 CEs", "55 CEs", "35 CEs", "+100% YoY"],
        )

    def gel_result(self, value, week="2026-10-25", market="Headout", baseline=100000):
        slug = {"Headout":"headout", "Italy":"italy", "France":"france",
                "Iberia":"iberia", "United Kingdom":"united_kingdom"}[market]
        return build_market_okr_results.build_results([{
            "market": market, "gel_revenue_ty": 148979.45579592678,
            "gel_revenue_ly": baseline, "gel_yoy_pct": value,
        }], {slug: market}, week)["markets"][slug][3]

    def test_published_49_percent_regression_is_at_risk_not_fixed_green(self):
        row = self.gel_result(48.979455795926775)
        self.assertEqual(row["current"], "+49.0% YoY")
        self.assertEqual(row["value"], 48.979455795926775)
        self.assertEqual(row["target"], "+90% YoY")
        self.assertEqual(row["status"], ":large_yellow_circle: At risk")
        self.assertEqual(row["status_as_of"], "2026-10-31")
        self.assertEqual(row["status_weeks_elapsed"], 4)
        self.assertEqual(row["status_weeks_total"], 13)
        self.assertEqual(row["status_grain"], "company")
        self.assertEqual(row["status_target_cell"], "G30")
        self.assertAlmostEqual(row['status_attainment_pct'], row['value'] / 90 * 100)
        self.assertEqual(row["status_rule"], "central-okr/flowrev-progress-v1")
        text = weekly_alert_v2._okr_line(row, "headout")
        self.assertIn("+49.0% YoY QTD vs +90% YoY target", text)
        self.assertIn("At risk", text)
        self.assertNotIn("On track", text)

    def test_growth_status_threshold_uses_unrounded_value(self):
        for value, expected in ((-20, "At risk"), (0, "At risk"),
                                (89.99, "At risk"), (90, "On track"),
                                (150, "On track")):
            with self.subTest(value=value):
                self.assertTrue(self.gel_result(value)["status"].endswith(expected))

    def test_early_quarter_neutral_matches_central_tracker(self):
        for week in ("2026-10-04", "2026-10-11", "2026-10-18"):
            for value in (49, 150):
                with self.subTest(week=week, value=value):
                    row = self.gel_result(value, week=week)
                    self.assertEqual(row["status"], "Tracking")
                    self.assertEqual(row["status_reason"], "early_quarter")

    def test_missing_invalid_or_zero_baseline_is_never_green_or_at_risk(self):
        for value in (None, float("nan"), float("inf"), -float("inf"), True, "bad"):
            with self.subTest(value=value):
                row = self.gel_result(value)
                self.assertEqual(row["status"], "Status unavailable")
                self.assertEqual(row["current"], "unavailable")
                self.assertIsNone(row["value"])
        for baseline in (None, 0, -1, float("nan")):
            with self.subTest(baseline=baseline):
                self.assertEqual(self.gel_result(150, baseline=baseline)["status"],
                                 "Status unavailable")

    def test_company_target_never_classifies_unallocated_market_contributions(self):
        for value in (-4.6, 49, 150):
            row = self.gel_result(value, market="United Kingdom")
            self.assertNotIn("target", row)
            self.assertEqual(row["status"], "Status unavailable")
            self.assertEqual(row["status_reason"], "market_target_unavailable")

    def test_verified_market_target_drives_its_own_status_not_company_status(self):
        italy = self.gel_result(95, market='Italy')
        self.assertEqual(italy['target'], '+90% YoY')
        self.assertEqual(italy['status'], ':large_green_circle: On track')
        self.assertAlmostEqual(italy['status_attainment_pct'], 95 / 90 * 100)
        self.assertEqual(italy['status_grain'], 'market')
        self.assertEqual(italy['status_target_cell'], 'G82')
        self.assertEqual(italy['status_target_verified_on'], '2026-11-22')
        text = weekly_alert_v2._okr_line(italy, 'italy')
        self.assertIn('vs +90% YoY target', text)
        # A market can lag its own goal while the company meets its different goal.
        self.assertEqual(self.gel_result(110, market='France')['status'], ':large_yellow_circle: At risk')
        self.assertEqual(self.gel_result(110)['status'], ':large_green_circle: On track')

    def test_headout_uses_q3_and_q4_goals_without_quarter_leakage(self):
        q3 = self.gel_result(95, week='2026-08-02')
        q4 = self.gel_result(95)
        self.assertEqual(q3['target'], '+100% YoY')
        self.assertEqual(q3['status'], ':large_yellow_circle: At risk')
        self.assertEqual(q3['status_target_cell'], 'F30')
        self.assertEqual(q4['target'], '+90% YoY')
        self.assertEqual(q4['status'], ':large_green_circle: On track')

    def test_market_growth_target_is_quarter_specific(self):
        q3 = self.gel_result(80, market='Italy', week='2026-08-02')
        q4 = self.gel_result(80, market='Italy')
        self.assertEqual(q3['target'], '+70% YoY')
        self.assertEqual(q3['status'], ':large_green_circle: On track')
        self.assertEqual(q4['target'], '+90% YoY')
        self.assertEqual(q4['status'], ':large_yellow_circle: At risk')
        future = self.gel_result(150, market='Italy', week='2027-10-24')
        self.assertNotIn('target', future)
        self.assertEqual(future['status'], 'Status unavailable')

    def test_three_exact_market_allocations_and_no_shared_group_fallback(self):
        names = {'italy':'Italy','france':'France','iberia':'Iberia',
                 'united_kingdom':'United Kingdom','benelux':'Benelux',
                 'csee':'CSEE','nordics':'Nordics','uae':'United Arab Emirates',
                 'sea':'South East Asia','north_america':'North America'}
        rows = [{'market':name,'gel_yoy_pct':150,'gel_revenue_ly':100,
                 'gel_revenue_ty':250} for name in names.values()]
        payload = build_market_okr_results.build_results(rows,names,'2026-10-25')
        targets = {'italy':90,'france':120,'iberia':200}
        for slug, records in payload['markets'].items():
            row = records[3]
            with self.subTest(slug=slug):
                if slug in targets:
                    self.assertEqual(row['target'], f'+{targets[slug]}% YoY')
                    expected = 'At risk' if slug=='iberia' else 'On track'
                    self.assertTrue(row['status'].endswith(expected))
                    self.assertEqual(row['target_provenance']['quarter'],'2026-Q4')
                else:
                    self.assertNotIn('target',row)
                    self.assertEqual(row['status'],'Status unavailable')

    def test_missing_invalid_or_wrong_grain_market_target_is_neutral(self):
        import copy
        allocations = json.loads(OKR_BUILDER_V2.with_name('okr_market_targets.json').read_text())
        changes = [lambda x:x.update(unit='usd'),
                   lambda x:x.update(kr_id='grow_cumulative_pro_plus_ces'),
                   lambda x:x['markets']['italy'].update(grain='region'),
                   lambda x:x['markets']['italy'].update(source_market='France'),
                   lambda x:x['markets']['italy']['periods'].pop('2026-Q4'),
                   lambda x:x['markets']['italy']['periods']['2026-Q4'].update(value=100),
                   lambda x:x['source'].update(verified_on='2099-01-01'),
                   lambda x:x['source'].pop('url')]
        for change in changes:
            with self.subTest(change=change):
                bad = copy.deepcopy(allocations); change(bad)
                row = build_market_okr_results.build_results(
                    [{'market':'Italy','gel_yoy_pct':150,'gel_revenue_ly':100}],
                    {'italy':'Italy'},'2026-10-25',market_targets=bad)['markets']['italy'][3]
                self.assertNotIn('target',row)
                self.assertEqual(row['status'],'Status unavailable')

    def test_2026_targets_are_not_silently_reused_in_future_years(self):
        row = self.gel_result(150, week="2027-10-24")
        self.assertNotIn("target", row)
        self.assertEqual(row["status"], "Status unavailable")

    def test_frozen_evidence_is_not_mutated_by_status_projection(self):
        source = {"market": "Headout", "pro_plus_ces": 477,
                  "gel_revenue_ty": 148979.45579592678,
                  "gel_revenue_ly": 100000, "gel_yoy_pct": 48.979455795926775,
                  "gel_ce_ids": "1,2,3"}
        original = dict(source)
        row = build_market_okr_results.build_results(
            [source], {"headout": "Headout"}, "2026-10-25"
        )["markets"]["headout"][3]
        self.assertEqual(source, original)
        self.assertEqual(row["drilldown"]["ce_ids"], ["1", "2", "3"])
        self.assertEqual(row["value"], source["gel_yoy_pct"])

    def test_sql_preserves_current_engine_definitions_and_market_grain(self):
        sql = build_market_okr_results.MARKET_OKR_SQL
        self.assertIn("sum_revenue_predicted", sql)
        self.assertIn("INTERVAL 84 DAY", sql)
        self.assertIn("max_prior_4q_revenue, 0) < 10000", sql)
        self.assertIn("INTERVAL 27 DAY", sql)
        self.assertIn("projected_quarter_revenue >= 10000", sql)
        self.assertIn("evolution_bucket = 'Mature'", sql)
        self.assertIn("evolution_bucket IN ('Emerging', 'Growth')", sql)
        self.assertIn("category != 'POI/ Attractions'", sql)
        self.assertIn("management_type IN ('Managed', 'Managed Lite')", sql)
        self.assertIn("INTERVAL 1 YEAR", sql)
        self.assertNotIn("INTERVAL 364 DAY", sql)
        self.assertNotIn("weekly_kr_metrics", sql)
        self.assertIn("FROM UNNEST(@markets)", sql)

    def test_missing_configured_market_fails_instead_of_guessing_zero(self):
        with self.assertRaisesRegex(ValueError, "returned no row"):
            build_market_okr_results.build_results(
                [], {"north_america": "North America"}, "2026-08-02"
            )


class AlertV2ReadinessContract(unittest.TestCase):
    def test_finalized_market_readiness_is_ready(self):
        result = check_readiness.check()

        self.assertTrue(result["ready"])
        self.assertEqual(result["format_version"], "2026-08-17.2")
        self.assertEqual(result["blockers"]["missing_bgm_assignments"], [])
        for key, values in result["blockers"].items():
            if key != "missing_bgm_assignments":
                self.assertEqual(values, [], key)

    def test_headout_is_an_explicit_extra_readiness_scope(self):
        result = check_readiness.check(include_headout=True)

        self.assertTrue(result["ready"])
        self.assertEqual(result["blockers"]["missing_bgm_assignments"], [])


if __name__ == "__main__":
    unittest.main()
