import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'scripts/weekly_report'))
import report_storage as storage
import run_v2_release


class StorageTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        state_patch = patch.object(storage, 'STATE', self.root / 'shared-state')
        state_patch.start()
        self.addCleanup(state_patch.stop)

    @unittest.skipUnless(sys.platform == 'darwin', 'APFS integration')
    def test_compressed_history_and_clone_are_independent(self):
        history = self.root / 'dated.html'
        latest = self.root / 'latest.html'
        data = '<p>report ✓</p>' * 100000
        storage.write_text_shared(history, data, immutable=True)
        self.assertLess(history.stat().st_blocks * 512, history.stat().st_size)
        storage.write_text_shared(latest, data)
        self.assertNotEqual(history.stat().st_ino, latest.stat().st_ino)
        self.assertEqual(latest.read_bytes(), data.encode())
        latest.write_text('new')
        self.assertEqual(history.read_bytes(), data.encode())

    def test_corrupt_compression_preserves_prior_output(self):
        p = self.root / 'latest.html'
        p.write_text('previous')
        def corrupt(argv, **kwargs):
            Path(argv[-1]).write_bytes(b'bad')
        with patch.object(storage.sys, 'platform', 'darwin'), patch.object(
                storage.subprocess, 'run', side_effect=corrupt):
            with self.assertRaisesRegex(ValueError, 'read-back'):
                storage.write_text_shared(p, 'x' * 500000)
        self.assertEqual(p.read_text(), 'previous')
        self.assertFalse(list(self.root.glob('.storage-*')))

    def test_unavailable_compressor_and_non_html(self):
        data = b'x' * 500000
        with patch.object(storage.sys, 'platform', 'darwin'), patch.object(
                storage.subprocess, 'run', side_effect=FileNotFoundError) as run:
            storage._atomic_bytes(self.root / 'receipt.json', data)
            run.assert_not_called()
            storage._atomic_bytes(self.root / 'report.html', data)
            run.assert_called_once()
        self.assertEqual((self.root / 'report.html').read_bytes(), data)

    def test_snapshot_producer_preserves_exact_json_and_path(self):
        import build_snapshot
        import datetime
        data = {'ces': ['São Paulo'] * 50000, 'bucket1_fluctuations': [],
                'date': datetime.date(2026, 11, 29)}
        with patch.object(build_snapshot, 'OUT_DIR', self.root):
            path = build_snapshot._write(data, 'test', data['date'])
        self.assertEqual(path, self.root / 'snapshot_test_2026-11-29.json')
        self.assertEqual(path.read_bytes(), json.dumps(data, indent=2, default=str).encode())
        if sys.platform == 'darwin':
            self.assertLess(path.stat().st_blocks * 512, path.stat().st_size)
        with self.assertRaises(ValueError):
            storage.write_snapshot_bytes(self.root / 'ledger.json', b'{}')

    def test_capacity_boundary_and_no_emergency_pruning(self):
        with patch.object(storage.shutil, 'disk_usage') as disk:
            disk.return_value.free = 50 * storage.GIB
            self.assertTrue(storage.preflight([self.root])['capacity_pass'])
            disk.return_value.free -= 1
            result = storage.preflight([self.root])
            self.assertFalse(result['capacity_pass'])
            self.assertEqual(result['volumes'][0]['estimated_verified_reclaimable_bytes'], 0)
            self.assertFalse(result['emergency_deletion'])

    def test_estimate_cannot_lower_floor_or_be_invalid(self):
        for value in (-1, float('nan'), float('inf')):
            with self.assertRaises(ValueError):
                storage.preflight([self.root], working_bytes=value)
        self.assertEqual(storage.preflight([self.root], working_bytes=1)['volumes'][0]['required_bytes'], 50 * storage.GIB)

    def test_same_volume_counted_once(self):
        self.assertEqual(len(storage.preflight([self.root, self.root / 'future'])['volumes']), 1)

    def test_shared_lock_rejects_concurrent_writer_and_releases(self):
        lock = self.root / 'writer.lock'
        with storage.writer_lock('weekly', lock):
            with self.assertRaises(RuntimeError):
                with storage.writer_lock('monthly', lock):
                    self.fail('concurrent writer admitted')
        with storage.writer_lock('retention', lock):
            self.assertTrue(lock.exists())

    def test_shared_lock_blocks_an_independent_process(self):
        lock = self.root / 'writer.lock'
        command = [sys.executable, '-c',
                   'import sys; sys.path.insert(0, sys.argv[1]); import report_storage as s; '
                   'from pathlib import Path;\n'
                   'try:\n with s.writer_lock("monthly", Path(sys.argv[2])): pass\n'
                   'except RuntimeError: sys.exit(42)\n',
                   str(ROOT / 'scripts/weekly_report'), str(lock)]
        with storage.writer_lock('weekly', lock):
            self.assertEqual(subprocess.run(command, capture_output=True).returncode, 42)
        self.assertEqual(subprocess.run(command, capture_output=True).returncode, 0)

    def test_release_audit_runs_under_shared_lock_before_work(self):
        lock = self.root / 'lock'
        def audit(label):
            self.assertEqual(label, 'weekly:fixture')
            with self.assertRaises(RuntimeError):
                with storage.writer_lock('retention', lock):
                    self.fail('audit did not hold shared lock')
            return {'deletion_enabled': False}
        with patch.object(storage, 'record_retention_audit', side_effect=audit) as checked:
            with storage.release_guard('weekly:fixture', [self.root], lock_path=lock, audit=True) as result:
                checked.assert_called_once()
                self.assertFalse(result['retention_audit']['deletion_enabled'])

    def test_low_disk_stops_before_lock_creation(self):
        with patch.object(storage.shutil, 'disk_usage') as disk:
            disk.return_value.free = 49 * storage.GIB
            with self.assertRaises(RuntimeError):
                with storage.release_guard('weekly', [self.root], lock_path=self.root / 'lock'):
                    self.fail('low disk admitted')
        self.assertFalse((self.root / 'lock').exists())

    def test_symlinks_rejected(self):
        (self.root / 'link').symlink_to(self.root, target_is_directory=True)
        with self.assertRaises(ValueError):
            storage.preflight([self.root / 'link' / 'future'])

    def test_retired_ancestor_blocks_deployment(self):
        (self.root / storage.RETIRED).write_text('{}')
        with self.assertRaises(ValueError):
            storage.deployable(self.root / 'notebook')

    def test_copy_has_independent_mutation_and_inode(self):
        source, target = self.root / 'source.html', self.root / 'target.html'
        source.write_bytes(b'original' * 10000)
        result = storage.copy_independent(source, target)
        self.assertIn(result, ('clone', 'copy'))
        self.assertEqual(source.read_bytes(), target.read_bytes())
        self.assertNotEqual(source.stat().st_ino, target.stat().st_ino)
        target.write_text('changed')
        self.assertEqual(source.read_bytes(), b'original' * 10000)

    def test_copy_fallback_and_atomic_error_preserves_target(self):
        source, target = self.root / 'source', self.root / 'target'
        source.write_text('source'); target.write_text('previous')
        with patch.object(storage, '_clone', return_value=False):
            self.assertEqual(storage.copy_independent(source, target), 'copy')
        target.write_text('previous')
        with patch.object(storage, '_clone', side_effect=OSError('full')):
            with self.assertRaises(OSError):
                storage.copy_independent(source, target)
        self.assertEqual(target.read_text(), 'previous')

    def test_notebook_copy_preserves_nested_bytes_without_inode_sharing(self):
        source, target = self.root / 'base', self.root / 'stage'
        (source / 'api').mkdir(parents=True)
        (source / 'api/review.js').write_bytes(b'unchanged mini audit')
        storage.copy_notebook(source, target)
        self.assertEqual((source / 'api/review.js').read_bytes(), (target / 'api/review.js').read_bytes())
        self.assertNotEqual((source / 'api/review.js').stat().st_ino, (target / 'api/review.js').stat().st_ino)
        with self.assertRaises(FileExistsError):
            storage.copy_notebook(source, target)

    def test_estimate_ignores_only_non_deployed_build_cache(self):
        (self.root / 'node_modules').mkdir()
        (self.root / 'node_modules/link').symlink_to('/unavailable')
        (self.root / 'history.html').write_text('history')
        self.assertEqual(storage.tree_bytes(self.root, exclude_build_cache=True), 7)
        with self.assertRaises(ValueError):
            storage.tree_bytes(self.root)

    def test_canonical_v2_renders_once_and_keeps_baseline_gate(self):
        plan = run_v2_release.build_plan('2026-09-27', self.root)
        for step in plan:
            if step.name in ('build-markets', 'build-headout'):
                self.assertEqual(step.command[step.command.index('--renderer') + 1], 'snapshots')
        self.assertEqual(sum(s.name == 'combined-v2-gate' for s in plan), 1)
        self.assertEqual(plan[0].name, 'baseline')

    def test_shared_derivative_skips_identical_write_and_keeps_independent_inode(self):
        index = self.root / 'index'
        first, retry = self.root / 'one.html', self.root / 'retry.html'
        payload = '<html>same report and Mini Audit bytes</html>'
        self.assertEqual(storage.write_text_shared(first, payload, index_dir=index), 'written')
        original = first.stat()
        self.assertEqual(storage.write_text_shared(first, payload, index_dir=index), 'unchanged')
        self.assertEqual((first.stat().st_ino, first.stat().st_mtime_ns),
                         (original.st_ino, original.st_mtime_ns))
        method = storage.write_text_shared(retry, payload, index_dir=index)
        self.assertIn(method, ('clone', 'copy'))
        self.assertNotEqual(first.stat().st_ino, retry.stat().st_ino)
        retry.write_text('changed independently')
        self.assertEqual(first.read_text(), payload)
        self.assertEqual(sum(p.stat().st_size for p in index.iterdir()) < 2048, True)

    def test_shared_derivative_rejects_immutable_changes_and_symlinks(self):
        path = self.root / 'archive.html'
        index = self.root / 'index'
        storage.write_text_shared(path, 'historical', immutable=True, index_dir=index)
        with self.assertRaisesRegex(ValueError, 'Immutable'):
            storage.write_text_shared(path, 'different', immutable=True, index_dir=index)
        self.assertEqual(path.read_text(), 'historical')
        link = self.root / 'link.html'
        link.symlink_to(path)
        with self.assertRaises(ValueError):
            storage.write_text_shared(link, 'historical', index_dir=index)

    def test_shared_derivative_stale_keeper_and_full_copy_fallback(self):
        index = self.root / 'index'
        first, retry, third = (self.root / n for n in ('one.html', 'two.html', 'three.html'))
        storage.write_text_shared(first, 'payload', index_dir=index)
        first.write_text('stale')
        self.assertEqual(storage.write_text_shared(retry, 'payload', index_dir=index), 'written')
        with patch.object(storage, '_clone', return_value=False):
            self.assertEqual(storage.write_text_shared(third, 'payload', index_dir=index), 'copy')
        self.assertEqual(third.read_text(), 'payload')
        self.assertEqual(first.read_text(), 'stale')

    def test_retired_keeper_is_only_a_hint_and_cannot_block_new_output(self):
        index = self.root / 'index'
        source = self.root / 'old' / 'report.html'
        storage.write_text_shared(source, 'payload', index_dir=index)
        (source.parent / storage.RETIRED).write_text('{}')
        target = self.root / 'new' / 'report.html'
        self.assertEqual(storage.write_text_shared(target, 'payload', index_dir=index), 'written')
        self.assertEqual(source.read_text(), target.read_text())

    def test_shared_derivative_changed_keeper_cannot_replace_existing_output(self):
        index = self.root / 'index'
        source, target = self.root / 'one.html', self.root / 'two.html'
        storage.write_text_shared(source, 'desired', index_dir=index)
        target.write_text('previous')
        def changed_keeper(source, temp):
            temp.write_text('changed while cloning')
            return 'clone'
        with patch.object(storage, 'copy_independent', side_effect=changed_keeper):
            with self.assertRaisesRegex(ValueError, 'changed during reuse'):
                storage.write_text_shared(target, 'desired', index_dir=index)
        self.assertEqual(target.read_text(), 'previous')
        self.assertFalse(list(self.root.glob('.storage-derivative-*')))

    def test_sequential_forecast_catches_monthly_after_weekly_and_no_reclaim_credit(self):
        g = storage.GIB
        result = storage.capacity_forecast(55*g, 7*g, [
            {'cadence': 'weekly', 'baseline_growth_bytes': .5*g, 'retained_growth_bytes': 2*g},
            {'cadence': 'monthly', 'baseline_growth_bytes': .5*g, 'retained_growth_bytes': 1.5*g}])
        self.assertTrue(result['stages'][0]['scenario_capacity_pass'])
        self.assertFalse(result['stages'][1]['scenario_capacity_pass'])
        self.assertFalse(result['scenario_capacity_pass'])
        self.assertEqual(result['reclaim_credited_bytes'], 0)
        self.assertFalse(result['release_authorized'])
        self.assertEqual(result['stages'][1]['required_bytes'], 54*g)

    def test_capacity_observation_does_not_hide_original_release_failure(self):
        baseline = self.root / 'base'
        baseline.mkdir()
        with patch.object(storage, '_atomic_bytes', side_effect=OSError('receipt disk failure')):
            with self.assertRaisesRegex(RuntimeError, 'original failure'):
                with storage.release_guard('fixture', [self.root], baseline=baseline,
                                           lock_path=self.root / 'lock'):
                    raise RuntimeError('original failure')

    def test_capacity_without_model_is_unknown_and_failure_still_records_exit(self):
        with self.assertRaises(RuntimeError):
            with storage.release_guard('fixture', [self.root], lock_path=self.root / 'lock'):
                raise RuntimeError('interrupted')
        reports = [json.loads(p.read_text()) for p in (storage.STATE / 'capacity').glob('*.json')]
        self.assertEqual({r['phase'] for r in reports}, {'start', 'exit'})
        self.assertTrue(all(r['forecast_status'] == 'unknown' for r in reports))

    def test_capacity_rejects_invalid_estimates_and_changed_evidence(self):
        for value in (-1, float('nan'), float('inf')):
            with self.assertRaises(ValueError):
                storage.capacity_forecast(value, 0, [])
        evidence = self.root / 'model-evidence.json'
        evidence.write_text('{}')
        storage.STATE.mkdir()
        (storage.STATE / 'capacity-scenario.json').write_text(json.dumps({
            'schema': 'report-capacity-planning-model/v1', 'review_before': storage.time.time()+86400, 'evidence': [
                {'path': str(evidence), 'sha256': 'wrong'}], 'stages': []}))
        baseline = self.root / 'base'; baseline.mkdir()
        result = storage.record_capacity_observation('fixture', [self.root], baseline=baseline, phase='test')
        self.assertEqual(result['forecast_status'], 'unknown')

    def test_capacity_model_expiry_cannot_be_reported_as_pass(self):
        evidence = self.root / 'evidence.json'; evidence.write_text('{}')
        storage.STATE.mkdir()
        (storage.STATE / 'capacity-scenario.json').write_text(json.dumps({
            'schema': 'report-capacity-planning-model/v1', 'review_before': 1,
            'evidence': [{'path': str(evidence), 'sha256': storage.sha256(evidence)}],
            'stages': [{'cadence': 'monthly', 'baseline_growth_bytes': 0, 'retained_growth_bytes': 0}]}))
        base = self.root / 'base'; base.mkdir()
        result = storage.record_capacity_observation('fixture', [self.root], baseline=base, phase='test')
        self.assertEqual(result['forecast_status'], 'unknown')
        self.assertIn('expired', result['error'])

    def test_capacity_notification_is_deduplicated_without_claiming_delivery(self):
        with patch.dict(os.environ, {'REPORT_DISABLE_NOTIFICATIONS': '0'}), \
             patch.object(storage.shutil, 'which', return_value='/usr/bin/osascript'), \
             patch.object(subprocess, 'run') as run:
            run.return_value.returncode = 0
            first = storage.notify_capacity_warning(storage.STATE)
            second = storage.notify_capacity_warning(storage.STATE)
        self.assertTrue(first['attempted'])
        self.assertFalse(first['delivery_confirmed'])
        self.assertFalse(second['attempted'])
        run.assert_called_once()

    def test_capacity_notification_failure_is_recorded_and_can_retry(self):
        with patch.dict(os.environ, {'REPORT_DISABLE_NOTIFICATIONS': '0'}), \
             patch.object(storage.shutil, 'which', return_value='/usr/bin/osascript'), \
             patch.object(subprocess, 'run', side_effect=subprocess.TimeoutExpired('osascript', 5)):
            result = storage.notify_capacity_warning(storage.STATE)
        self.assertTrue(result['attempted'])
        self.assertEqual(result['error'], 'TimeoutExpired')
        self.assertFalse(result['delivery_confirmed'])
        self.assertFalse(list((storage.STATE / 'capacity').glob('notification-*.json')))


if __name__ == '__main__':
    unittest.main()
