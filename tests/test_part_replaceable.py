import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.config import part_norm  # noqa: E402
from db.database_pg import DatabasePG  # noqa: E402


class FakeCursor:
    def __init__(self):
        self.calls = []

    def execute(self, sql, params):
        self.calls.append((sql, params))


class FakeConnection:
    def __init__(self):
        self.cursor_obj = FakeCursor()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def cursor(self):
        return self.cursor_obj


class ReplaceableToggleTests(unittest.TestCase):
    def setUp(self):
        self.connection = FakeConnection()
        self.db = DatabasePG.__new__(DatabasePG)
        self.db.get_connection = lambda: self.connection

    def test_flag_to_true_sets_five_year_norm(self):
        self.db.update_part_replaceable(17, True)
        sql, params = self.connection.cursor_obj.calls[-1]
        self.assertIn('is_replaceable', sql)
        self.assertIn('norm_years', sql)
        self.assertEqual(params, (True, part_norm(True), 17))

    def test_flag_to_false_sets_full_check_norm(self):
        self.db.update_part_replaceable(17, False)
        _sql, params = self.connection.cursor_obj.calls[-1]
        self.assertEqual(params, (False, part_norm(False), 17))


if __name__ == '__main__':
    unittest.main()
