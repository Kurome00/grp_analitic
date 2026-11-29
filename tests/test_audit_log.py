"""Тесты журнала изменений данных пользователями."""
import os
import re
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.audit_log import audit_change, write  # noqa: E402


class TestAuditLog(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = os.path.join(folder.name, 'changes.log')
        env = patch.dict(os.environ, {'GRP_AUDIT_LOG': self.path})
        env.start()
        self.addCleanup(env.stop)

    def log_text(self):
        if not os.path.exists(self.path):
            return ''
        with open(self.path, encoding='utf-8') as file:
            return file.read()

    def test_write_format(self):
        write('ivan', 'Изменён ГРП', ['ГРП=3', 'тип ГРП=ГРП-1'])
        line = self.log_text()
        self.assertRegex(
            line,
            r'^\[\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}\] '
            r'ivan: Изменён ГРП — ГРП=3; тип ГРП=ГРП-1\n$')

    def test_no_records_without_user(self):
        class Dummy:
            current_user = ''

            @audit_change('Изменён ГРП')
            def update(self, grp_id: int):
                return grp_id

        self.assertEqual(Dummy().update(5), 5)
        self.assertEqual(self.log_text(), '')

    def test_no_record_when_nothing_changed(self):
        class Dummy:
            current_user = 'admin'

            @audit_change('Создан пользователь')
            def add(self, username: str):
                return False

        self.assertFalse(Dummy().add('ivan'))
        self.assertEqual(self.log_text(), '')

    def test_decorator_logs_change_and_hides_secrets(self):
        class Dummy:
            def __init__(self, user):
                self.current_user = user

            @audit_change('Изменён ГРП')
            def update(self, grp_id: int, name: str, password: str = None,
                       photo: bytes = None):
                return grp_id

        self.assertEqual(Dummy('admin').update(
            7, 'ГРП-1', password='secret', photo=b'bytes'), 7)
        text = self.log_text()
        self.assertIn('admin: Изменён ГРП — ГРП=7; наименование=ГРП-1', text)
        self.assertNotIn('secret', text)
        self.assertNotIn('bytes', text)

    def test_sanitizes_newlines_and_bytes(self):
        write('iva\nn', 'Действие\nновое', ['примечание\nв две строки',
                                          b'\x89PNG\r\n'])
        text = self.log_text()
        self.assertEqual(len(text.splitlines()), 1)
        self.assertIn('iva n: Действие новое', text)
        self.assertIn('bytes: 6 байт', text)


if __name__ == '__main__':
    unittest.main()
