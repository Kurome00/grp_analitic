# -*- coding: utf-8 -*-
"""Схемы ГРП: отдельная папка, проверка PDF и работа с файлом схемы."""
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core import grp_scheme  # noqa: E402

PDF = b'%PDF-1.4\n1 0 obj\n<<>>\nendobj\n%%EOF\n'


class SchemeFolderTests(unittest.TestCase):
    """Файл живёт в своей папке, имя в базе — только имя файла."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        patcher = mock.patch.dict(os.environ,
                                  {'GRP_SCHEME_DIR': self.tmp.name})
        patcher.start()
        self.addCleanup(patcher.stop)

    def _source(self, data=PDF, suffix='.pdf'):
        fd, name = tempfile.mkstemp(suffix=suffix)
        self.addCleanup(lambda: os.path.exists(name) and os.remove(name))
        with os.fdopen(fd, 'wb') as stream:
            stream.write(data)
        return name

    def test_folder_is_created(self):
        folder = os.path.join(self.tmp.name, 'nested', 'schemes')
        with mock.patch.dict(os.environ, {'GRP_SCHEME_DIR': folder}):
            self.assertEqual(grp_scheme.scheme_dir(), folder)
        self.assertTrue(os.path.isdir(folder))

    def test_save_uses_the_grp_id_as_the_name(self):
        stored = grp_scheme.save(7, self._source())
        self.assertEqual(stored, 'ГРП_7_схема.pdf')
        self.assertEqual(os.path.basename(grp_scheme.path(stored)), stored)
        with open(grp_scheme.path(stored), 'rb') as stream:
            self.assertEqual(stream.read(), PDF)

    def test_save_replaces_the_previous_scheme(self):
        grp_scheme.save(7, self._source())
        grp_scheme.save(7, self._source(PDF + b'new\n'))
        with open(grp_scheme.path('ГРП_7_схема.pdf'), 'rb') as stream:
            self.assertIn(b'new', stream.read())

    def test_only_pdf_can_be_attached(self):
        with self.assertRaises(ValueError):
            grp_scheme.save(7, self._source(PDF, '.txt'))
        with self.assertRaises(ValueError):
            grp_scheme.save(7, self._source(b'not pdf', '.pdf'))
        with self.assertRaises(ValueError):
            grp_scheme.save(7, os.path.join(self.tmp.name, 'нет.pdf'))

    def test_path_rejects_a_foreign_path(self):
        self.assertIsNone(grp_scheme.path(None))
        self.assertIsNone(grp_scheme.path(''))
        self.assertIsNone(grp_scheme.path('../чужой.pdf'))

    def test_exists_remove_and_copy(self):
        stored = grp_scheme.save(3, self._source())
        self.assertTrue(grp_scheme.exists(stored))
        target = os.path.join(self.tmp.name, 'скачано.pdf')
        self.assertEqual(grp_scheme.copy_to(stored, target), target)
        with open(target, 'rb') as stream:
            self.assertEqual(stream.read(), PDF)

        grp_scheme.remove(stored)
        self.assertFalse(grp_scheme.exists(stored))
        with self.assertRaises(FileNotFoundError):
            grp_scheme.copy_to(stored, target)


if __name__ == '__main__':
    unittest.main()
