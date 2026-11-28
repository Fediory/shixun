import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from engine.api import calculate_metrics, detect_gaps, solve_gaps
from engine.database import build_demo_database, load_demo_state
from engine.fixtures import make_demo_state


class DemoDatabaseTests(unittest.TestCase):
    def test_database_round_trip_and_engine_integration(self):
        expected = make_demo_state()
        with tempfile.TemporaryDirectory() as directory:
            path = build_demo_database(Path(directory) / 'demo.sqlite3')
            with closing(sqlite3.connect(str(path))) as db:
                self.assertEqual(db.execute('PRAGMA integrity_check').fetchone(), ('ok',))
                self.assertEqual(db.execute('PRAGMA foreign_key_check').fetchall(), [])
                self.assertEqual(db.execute('SELECT COUNT(*) FROM employees').fetchone(), (400,))
                self.assertEqual(db.execute('SELECT COUNT(*) FROM shifts').fetchone(), (len(expected['shifts']),))
                self.assertEqual(db.execute('SELECT COUNT(*) FROM worked_time').fetchone(), (len(expected['worked_time']),))
            state = load_demo_state(path)
            self.assertEqual(state, expected)
            self.assertEqual(state, load_demo_state())
            gaps = detect_gaps(state)
            proposal, = solve_gaps(state, gaps)['assignments']
            self.assertEqual(proposal['employee_id'], 'E2')
            self.assertEqual(calculate_metrics(state)['replacement_increment'], 0)
            with self.assertRaises(FileExistsError):
                build_demo_database(path)
