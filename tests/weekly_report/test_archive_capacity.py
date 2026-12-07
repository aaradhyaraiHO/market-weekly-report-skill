import sys
import unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'scripts/weekly_report'))
import archive_capacity as ac

G = ac.storage.GIB


class ArchiveCapacityTests(unittest.TestCase):
    def test_no_space_credited_and_second_week_warning(self):
        f = ac.project(60*G, 8*G, 8*G, {'reports': G//3, 'cache': G//3})
        self.assertEqual([s['margin_bytes'] for s in f['stages']], [2.5*G, -G])
        self.assertFalse(f['scenario_capacity_pass'])
        self.assertFalse(f['release_authorized'])
        self.assertEqual(f['reclaim_credited_bytes'], 0)

    def test_growth_exceeds_floor(self):
        f = ac.project(80*G, 10*G, 8*G, {'reports': G, 'cache': G})
        self.assertEqual(f['stages'][0]['required_bytes'], 66*G)
        self.assertEqual(f['stages'][0]['projected_free_bytes'], 76*G)
