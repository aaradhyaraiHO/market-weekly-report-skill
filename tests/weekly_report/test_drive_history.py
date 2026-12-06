import json
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'scripts/weekly_report'))
import drive_history as a


class Fake:
    remote = None
    def folder(self):
        pass

    def find(self, name):
        return 'object' if self.remote else None

    def meta(self, fid):
        return {'name': self.remote.name, 'sha256Checksum': a.storage.sha256(self.remote),
                'size': self.remote.stat().st_size}

    def download(self, fid, path, digest, size):
        shutil.copyfile(self.remote, path)


class History(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.file = self.root / 'original'
        self.file.write_bytes(b'test report')
        self.entries = {'reports/test.html': (self.file, a.storage.sha256(self.file))}
        self.drive = Fake()
        self.args = self.drive, '2026-10-04', self.entries, self.root
        space = patch.object(a.shutil, 'disk_usage')
        space.start().return_value.free = 100 * 2**30
        self.addCleanup(space.stop)

    def upload(self):
        pending = Path(a.archive(*self.args, prepare=True).removeprefix('UPLOAD '))
        (self.root / 'remote').mkdir()
        self.drive.remote = self.root / 'remote' / pending.name
        shutil.copyfile(pending, self.drive.remote)
        return pending

    def test_private_folder(self):
        owner = dict(type='user', role='owner', emailAddress=a.OWNER)
        a.private(dict(trashed=False, permissions=[owner]))
        for bad in [[], [owner, dict(type='domain')], [dict(owner, emailAddress='other')]]:
            with self.assertRaises(ValueError):
                a.private(dict(trashed=False, permissions=bad))

    def test_replay_and_independent_restore(self):
        pending = self.upload()
        self.assertEqual(a.archive(*self.args, drill=True), 'restored')
        self.assertEqual(a.archive(*self.args), 'rechecked')
        self.assertFalse(pending.exists())
        self.assertEqual(self.file.read_bytes(), b'test report')
        self.file.unlink()
        with patch.object(a, 'STATE', self.root):
            receipt = next(self.root.glob('*.json'))
            a.recover(self.drive, receipt, self.root / 'restore')
            self.assertEqual((self.root / 'restore/reports/test.html').read_bytes(), b'test report')
            with self.assertRaises(FileExistsError):
                a.recover(self.drive, receipt, self.root / 'restore')
        self.drive.remote = None
        with self.assertRaises(ValueError):
            a.archive(*self.args, prepare=True)

    def test_corrupt_upload_preserves_spool(self):
        pending = self.upload()
        self.drive.remote.write_bytes(b'bad')
        with self.assertRaises(ValueError):
            a.archive(*self.args)
        self.assertTrue(pending.exists())
        self.assertFalse(list(self.root.glob('*.json')))

    def test_changed_input_never_packaged(self):
        self.file.write_bytes(b'changed')
        with self.assertRaises(ValueError):
            a.archive(*self.args, prepare=True)
        self.assertFalse(list(self.root.glob('pending/*.zip')))

    def test_no_path_escape(self):
        entries = {'cache/../../escape': next(iter(self.entries.values()))}
        with self.assertRaises(ValueError):
            a.archive(self.drive, '2026-10-04', entries, self.root, prepare=True)

    def test_separate_corrections_and_future_reports(self):
        entries = dict.fromkeys(['reports/r.html', 'cache/snapshot_x.json',
                                 'cache/recoveries/a/data/snapshot_x.json'])
        for week, count in [('2026-11-01', 2), ('2026-11-29', 3)]:
            parts = list(a.batches(week, entries))
            self.assertEqual(len(parts), count)
            self.assertEqual(sorted(k for part in parts for k in part), sorted(entries))

    def test_lost_receipt_requires_download(self):
        self.upload()
        a.archive(*self.args)
        next(self.root.glob('*.json')).unlink()
        with patch.object(self.drive, 'download', side_effect=ValueError('offline')):
            with self.assertRaisesRegex(ValueError, 'offline'):
                a.archive(*self.args)
        self.assertFalse(list(self.root.glob('*.json')))
