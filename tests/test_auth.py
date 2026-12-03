"""Тесты хэширования паролей, имени пользователя и учётных записей в БД."""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.auth import (  # noqa: E402
    BOOTSTRAP_ADMIN_USER,
    hash_password,
    is_admin,
    normalize_username,
    verify_password,
)
from db.database_pg import DatabasePG  # noqa: E402


class TestAuth(unittest.TestCase):
    def test_hash_verify(self):
        encoded = hash_password('Пароль 123')
        self.assertTrue(encoded.startswith('pbkdf2_sha256$'))
        self.assertTrue(verify_password('Пароль 123', encoded))
        self.assertFalse(verify_password('Пароль 1234', encoded))

    def test_salt_is_unique(self):
        self.assertNotEqual(hash_password('same'), hash_password('same'))

    def test_broken_hash_does_not_raise(self):
        for encoded in ('', 'garbage', 'pbkdf2_sha256$1$xx$yy', None):
            self.assertFalse(verify_password('any', encoded))

    def test_username_is_normalized(self):
        self.assertEqual(normalize_username('  Admin '), 'admin')
        self.assertEqual(normalize_username(None), '')

    def test_admin_rights_only_for_admin_logins(self):
        self.assertTrue(is_admin('Dzana'))
        self.assertTrue(is_admin('  ADMIN '))
        self.assertFalse(is_admin('dzana2'))
        self.assertFalse(is_admin(None))


class FakeCursor:
    def __init__(self):
        self.calls = []
        self.row = None
        self.rows = []
        self.rowcount = 1

    def execute(self, sql, params=None):
        self.calls.append((sql, params))

    def fetchone(self):
        return self.row

    def fetchall(self):
        return self.rows


class FakeConnection:
    def __init__(self, cursor):
        self.cursor_obj = cursor

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def cursor(self):
        return self.cursor_obj


class TestUserDatabase(unittest.TestCase):
    def setUp(self):
        self.cursor = FakeCursor()
        self.connection = FakeConnection(self.cursor)
        self.db = DatabasePG.__new__(DatabasePG)
        self.db.get_connection = lambda: self.connection

    def test_add_user_normalizes_name_and_hashes_password(self):
        self.assertTrue(self.db.add_user(' Admin ', 'Пароль 123'))
        sql, params = self.cursor.calls[-1]
        self.assertIn('INSERT INTO users', sql)
        self.assertEqual(params[0], 'admin')
        self.assertTrue(verify_password('Пароль 123', params[1]))

    def test_add_user_reports_taken_login(self):
        self.cursor.rowcount = 0
        self.assertFalse(self.db.add_user('admin', 'secret'))

    def test_authenticate_returns_normalized_login_only_for_valid_password(self):
        self.cursor.row = (hash_password('secret'),)
        self.assertEqual(self.db.authenticate_user(' ADMIN ', 'secret'), 'admin')
        self.assertIsNone(self.db.authenticate_user('admin', 'wrong'))
        self.cursor.row = None
        self.assertIsNone(self.db.authenticate_user('admin', 'secret'))

    def test_change_password_stores_a_new_hash(self):
        self.assertTrue(self.db.change_password('Admin', 'newpass'))
        sql, params = self.cursor.calls[-1]
        self.assertIn('UPDATE users', sql)
        self.assertEqual(params[1], 'admin')
        self.assertTrue(verify_password('newpass', params[0]))

    def test_list_users_returns_id_and_login(self):
        self.cursor.rows = [(1, 'admin'), (2, 'user')]
        self.assertEqual(self.db.list_users(), [(1, 'admin'), (2, 'user')])

    def test_bootstrap_creates_admin_with_default_password(self):
        self.db._ensure_bootstrap_admin(self.cursor)
        select, insert = self.cursor.calls
        self.assertIn('SELECT', select[0])
        self.assertEqual(insert[1][0], BOOTSTRAP_ADMIN_USER)
        self.assertTrue(verify_password('Dzana', insert[1][1]))

    def test_bootstrap_does_not_overwrite_existing_admin(self):
        self.cursor.row = (1,)
        self.db._ensure_bootstrap_admin(self.cursor)
        self.assertEqual(len(self.cursor.calls), 1)


if __name__ == '__main__':
    unittest.main()
