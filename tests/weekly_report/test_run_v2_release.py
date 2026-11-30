from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
MODULE_PATH = ROOT / "scripts" / "weekly_report" / "run_v2_release.py"
SPEC = importlib.util.spec_from_file_location("run_v2_release", MODULE_PATH)
assert SPEC and SPEC.loader
release = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = release
SPEC.loader.exec_module(release)

PUBLISH_MODULE_PATH = ROOT / "scripts" / "weekly_report" / "publish_weekly.py"
PUBLISH_SPEC = importlib.util.spec_from_file_location("publish_weekly", PUBLISH_MODULE_PATH)
assert PUBLISH_SPEC and PUBLISH_SPEC.loader
publisher = importlib.util.module_from_spec(PUBLISH_SPEC)
sys.modules[PUBLISH_SPEC.name] = publisher
PUBLISH_SPEC.loader.exec_module(publisher)


class RunV2ReleaseTests(unittest.TestCase):
    def setUp(self) -> None:
        self.week = "2026-08-09"
        self.notebook = ROOT / ".cache" / "weekly_report" / "test-notebook"

    def test_default_plan_is_complete_and_external_write_free(self) -> None:
        plan = release.build_plan(self.week, self.notebook)
        names = [step.name for step in plan]
        self.assertEqual(
            names,
            [
                "baseline",
                "dependency-readiness",
                "source-version-preflight",
                "ads-source-version-preflight",
                "source-anomaly-preflight",
                "predicted-paid-source-preflight",
                "seed-notebook",
                "build-markets",
                "build-headout",
                "build-market-okrs",
                "combined-v2-gate",
                "build-shared-market-report",
                "alert-readiness",
                "source-reconciliation",
                "predicted-paid-reconciliation",
                "stage-notebook",
                "alerts-dry-run",
                "artifact-integrity",
            ],
        )
        self.assertFalse(any(step.external_write for step in plan))
        self.assertFalse(any("--post" in step.command for step in plan))
        self.assertFalse(any(step.command[0] == "vercel" for step in plan))

    def test_combined_gate_contains_every_market_and_headout_snapshot(self) -> None:
        plan = release.build_plan(self.week, self.notebook)
        gate = next(step for step in plan if step.name == "combined-v2-gate")
        snapshots = [arg for arg in gate.command if "snapshot_" in arg]
        self.assertEqual(len(snapshots), len(release.config.MARKETS) + 1)
        for slug in (*release.config.MARKETS, "headout"):
            self.assertTrue(any(f"snapshot_{slug}_{self.week}.json" in item for item in snapshots))
        self.assertIn("--okr-results", gate.command)

    def test_notebook_stage_never_writes_perf_sheet(self) -> None:
        plan = release.build_plan(self.week, self.notebook)
        stage = next(step for step in plan if step.name == "stage-notebook")
        self.assertIn("--skip-perf-sheet", stage.command)
        self.assertEqual(stage.env, {"MMR_NOTEBOOK_DIR": str(self.notebook),
            "REPORT_CES_CONTEXT": str(release.CACHE / f'v2_package_{self.week}' / 'source_epoch.json'),
            "REPORT_ADS_CONTEXT": str(release.CACHE / f'v2_package_{self.week}' / 'ads_source_epoch.json')})

    def test_shared_market_report_is_staged_to_current_and_dated_routes(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            reports = root / "reports"
            deploy = root / "deploy"
            reports.mkdir()
            deploy.mkdir()
            source = reports / f"report_csee_nordics_{self.week}.html"
            source.write_text("shared CSEE + Nordics")

            staged = publisher.stage_market_groups(self.week, deploy, reports)

            current = deploy / "weekly-report-csee-nordics.html"
            dated = deploy / f"weekly-report-csee-nordics-{self.week}.html"
            self.assertEqual(staged, [current, dated])
            self.assertEqual(current.read_text(), "shared CSEE + Nordics")
            self.assertEqual(dated.read_text(), "shared CSEE + Nordics")

    def test_v2_publisher_stages_isolated_review_and_action_proxies(self) -> None:
        notes = ROOT / "scripts" / "weekly_report" / "notes"
        with tempfile.TemporaryDirectory() as directory:
            deploy = Path(directory)
            review_target, actions_target = publisher.stage_v2_proxies(deploy)

            self.assertEqual(review_target, deploy / "api" / "review.js")
            self.assertEqual(actions_target, deploy / "api" / "actions.js")
            self.assertEqual(review_target.read_bytes(), (notes / "review_proxy_api.js").read_bytes())
            self.assertEqual(actions_target.read_bytes(), (notes / "actions_proxy_api.js").read_bytes())

        review_source = (notes / "review_proxy_api.js").read_text()
        actions_source = (notes / "actions_proxy_api.js").read_text()
        self.assertIn("REVIEW_MODE_APPS_SCRIPT_URL", review_source)
        self.assertIn("REVIEW_MODE_PROXY_SECRET", review_source)
        self.assertIn("review action required", review_source)
        self.assertNotIn("ACTIONS_PROXY_SECRET", review_source)
        self.assertIn("ACTIONS_PROXY_SECRET", actions_source)
        self.assertIn('new Set(["action_list", "action_upsert", "action_delete"])', actions_source)
        self.assertNotIn("process.env.REVIEW_MODE_", actions_source)

    def test_live_steps_are_explicit_and_ordered(self) -> None:
        plan = release.build_plan(
            self.week, self.notebook, deploy=True, post_alerts=True
        )
        self.assertEqual([step.name for step in plan][-4:], ["deploy-vercel", "verify-live-reports", "retain-production-baseline", "post-alerts"])
        self.assertTrue(plan[-4].external_write)
        self.assertFalse(plan[-2].external_write)
        self.assertTrue(plan[-1].external_write)
        self.assertIn("--verified-release", plan[-1].command)

    def test_alert_post_requires_deployment(self) -> None:
        with self.assertRaisesRegex(ValueError, "requires --deploy"):
            release.build_plan(self.week, self.notebook, post_alerts=True)

    def test_plan_cli_is_no_write_json(self) -> None:
        result = subprocess.run(
            (
                sys.executable,
                str(MODULE_PATH),
                "--week",
                self.week,
                "--plan",
            ),
            cwd=ROOT,
            text=True,
            capture_output=True,
            check=True,
        )
        payload = json.loads(result.stdout)
        self.assertEqual(payload["week"], self.week)
        self.assertEqual(len(payload["markets"]), len(release.config.MARKETS) + 1)
        self.assertEqual(payload["steps"][-1]["name"], "artifact-integrity")

    def test_browser_pause_keeps_resume_commands_without_sending(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            cache = Path(directory).resolve()
            observations = cache / 'observations.json'
            plan = [
                release.Step('deploy-vercel', ('deploy-placeholder',), str(ROOT), external_write=True),
                release.Step('verify-live-reports', ('verify-placeholder', '--observations', str(observations)), str(ROOT)),
                release.Step('post-alerts', ('frozen-delivery-placeholder',), str(ROOT), external_write=True),
            ]
            with patch.object(release, 'CACHE', cache), patch.object(release, 'git_metadata', return_value={}), \
                    patch.object(release.report_release, 'run_bounded') as run:
                receipt_path = release.execute(plan, self.week, cache / 'notebook')
            receipt = json.loads(receipt_path.read_text())
            self.assertEqual(receipt['status'], 'awaiting_browser_verification')
            self.assertEqual([s['name'] for s in receipt['planned_steps']], [s.name for s in plan])
            self.assertEqual(receipt['planned_steps'][-1]['command'], ['frozen-delivery-placeholder'])
            self.assertEqual([s['name'] for s in receipt['steps']], ['deploy-vercel', 'verify-live-reports'])
            self.assertEqual(run.call_count, 1)
            self.assertEqual(run.call_args.args[0], ('deploy-placeholder',))

    def test_failed_transport_preflight_never_starts_generation(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            cache = Path(directory).resolve()
            plan = [
                release.Step('deployment-transport-preflight', ('check-upload-tool',), str(ROOT)),
                release.Step('build-markets', ('must-not-query',), str(ROOT)),
            ]
            with patch.object(release, 'CACHE', cache), patch.object(release, 'git_metadata', return_value={}), \
                    patch.object(release.report_release, 'run_bounded', side_effect=subprocess.CalledProcessError(1, 'check-upload-tool')) as run:
                with self.assertRaises(subprocess.CalledProcessError):
                    release.execute(plan, self.week, cache / 'notebook')
            self.assertEqual(run.call_count, 1)
            self.assertEqual(run.call_args.args[0], ('check-upload-tool',))
            receipt = json.loads((cache / f'v2_run_{self.week}.json').read_text())
            self.assertEqual(receipt['status'], 'failed')
            self.assertEqual([s['name'] for s in receipt['steps']], ['deployment-transport-preflight'])


if __name__ == "__main__":
    unittest.main()
