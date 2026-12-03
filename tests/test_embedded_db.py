"""Встроенный PostgreSQL: пути, разбор вывода, отключение по GRP_DB_HOST.

Тесты не запускают сервер и не требуют установленного PostgreSQL: проверяются
только безопасные части модуля — выбор папок, декодирование сообщений
pg_ctl/initdb, чтение порта из postmaster.pid и ранний выход, когда
пользователь явно указал внешний сервер.
"""

import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core import embedded_db  # noqa: E402


class PathTests(unittest.TestCase):
    def test_pgsql_dir_can_be_overridden(self):
        with mock.patch.dict(os.environ, {'GRP_PGSQL_DIR': r'D:\postgress'}):
            self.assertEqual(embedded_db.pgsql_dir(), r'D:\postgress')

    def test_pgsql_dir_is_next_to_the_program_by_default(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            expected = os.path.join(embedded_db.app_dir(), 'pgsql')
            self.assertEqual(embedded_db.pgsql_dir(), expected)

    def test_data_dir_can_be_overridden(self):
        with mock.patch.dict(os.environ, {'GRP_PG_DATA': r'C:\temp\pgdata'}):
            self.assertEqual(embedded_db.data_dir(), r'C:\temp\pgdata')

    def test_data_dir_lives_in_the_user_profile(self):
        with mock.patch.dict(os.environ,
                             {'LOCALAPPDATA': r'C:\Users\user\AppData\Local'},
                             clear=True):
            self.assertEqual(
                embedded_db.data_dir(),
                os.path.join(r'C:\Users\user\AppData\Local',
                             'GRP_Analyzer', 'pgdata'))

    def test_missing_pgsql_folder_means_no_embedded_database(self):
        with tempfile.TemporaryDirectory() as folder:
            with mock.patch.dict(os.environ, {'GRP_PGSQL_DIR': folder}):
                self.assertFalse(embedded_db.available())


class AsciiPathTests(unittest.TestCase):
    def setUp(self):
        embedded_db._ascii_dirs.clear()

    def tearDown(self):
        embedded_db._ascii_dirs.clear()

    def test_ascii_path_detection(self):
        self.assertTrue(embedded_db._is_ascii_path(r'C:\Users\User\pgsql'))
        self.assertFalse(
            embedded_db._is_ascii_path(r'C:\Пользователь\pgsql'))

    def test_ascii_and_missing_paths_are_not_redirected(self):
        self.assertEqual(embedded_db._ascii_dir(r'D:\pgsql'), r'D:\pgsql')
        missing = r'D:\нет такого\pgsql'
        with mock.patch.object(embedded_db, '_windows_short_path') as short:
            self.assertEqual(embedded_db._ascii_dir(missing), missing)
            short.assert_not_called()

    @unittest.skipUnless(os.name == 'nt', 'Windows-only')
    def test_short_name_is_preferred(self):
        with tempfile.TemporaryDirectory() as base:
            folder = os.path.join(base, 'Каталог')
            os.mkdir(folder)
            with mock.patch.object(embedded_db, '_windows_short_path',
                                   return_value=r'C:\SHORT'):
                with mock.patch.object(embedded_db, '_ascii_link') as link:
                    self.assertEqual(
                        embedded_db._ascii_dir(folder), r'C:\SHORT')
                    link.assert_not_called()

    @unittest.skipUnless(os.name == 'nt', 'Windows-only')
    def test_junction_is_used_when_short_name_is_not_ascii(self):
        with tempfile.TemporaryDirectory() as base:
            folder = os.path.join(base, 'Каталог')
            os.mkdir(folder)
            with mock.patch.object(embedded_db, '_windows_short_path',
                                   return_value=folder):
                with mock.patch.object(embedded_db, '_ascii_link',
                                       return_value=r'C:\LINK') as link:
                    self.assertEqual(
                        embedded_db._ascii_dir(folder), r'C:\LINK')
                    link.assert_called_once_with(folder)

    @unittest.skipUnless(os.name == 'nt', 'Windows-only')
    def test_resolved_path_is_cached(self):
        with tempfile.TemporaryDirectory() as base:
            folder = os.path.join(base, 'Каталог')
            os.mkdir(folder)
            with mock.patch.object(embedded_db, '_windows_short_path',
                                   return_value=r'C:\SHORT') as short:
                embedded_db._ascii_dir(folder)
                embedded_db._ascii_dir(folder)
                short.assert_called_once_with(folder)


class DecodeTests(unittest.TestCase):
    def test_utf8_output_is_read_as_is(self):
        self.assertEqual(embedded_db._decode('Готово'.encode('utf-8')),
                         'Готово')

    def test_console_output_of_russian_windows_is_readable(self):
        """pg_ctl на русской Windows пишет в OEM-кодировке cp866."""
        self.assertEqual(embedded_db._decode('Ошибка'.encode('cp866')),
                         'Ошибка')

    def test_cp1251_output_is_readable_too(self):
        self.assertEqual(embedded_db._decode('Ошибка'.encode('cp1251')),
                         'Ошибка')

    def test_empty_output_is_empty(self):
        self.assertEqual(embedded_db._decode(b''), '')


class ReadyTests(unittest.TestCase):
    def test_zero_exit_is_ready_even_with_russian_text(self):
        """На русской Windows pg_isready пишет по-русски, код 0 — главное."""
        with mock.patch.object(
                embedded_db, '_run',
                return_value=(0, '127.0.0.1:55432 - принимает подключение',
                              '')):
            self.assertTrue(embedded_db._ready(55432))

    def test_nonzero_exit_is_not_ready(self):
        with mock.patch.object(
                embedded_db, '_run',
                return_value=(2, '127.0.0.1:55432 - нет ответа', '')):
            self.assertFalse(embedded_db._ready(55432))


class TailTests(unittest.TestCase):
    def test_windows_console_log_is_readable(self):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, 'pg_ctl.log')
            with open(path, 'wb') as file:
                file.write('Ошибка запуска'.encode('cp1251'))
            self.assertEqual(embedded_db._tail(path), 'Ошибка запуска')

    def test_utf8_log_is_readable(self):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, 'postgres.log')
            with open(path, 'wb') as file:
                file.write('база готова'.encode('utf-8'))
            self.assertEqual(embedded_db._tail(path), 'база готова')


class ChildEnvTests(unittest.TestCase):
    def test_service_programs_get_english_messages(self):
        env = embedded_db._child_env()
        self.assertEqual(env['LANG'], 'C')
        self.assertEqual(env['LC_ALL'], 'C')


class WritableLogTests(unittest.TestCase):
    def test_busy_log_name_gets_a_free_one(self):
        """Занятый журнал не должен срывать запуск сервера."""
        with tempfile.TemporaryDirectory() as folder:
            busy = os.path.join(folder, 'postgres.log')
            os.mkdir(busy)  # открыть такой путь на запись нельзя
            chosen = embedded_db._writable_log(busy)
            self.assertNotEqual(chosen, busy)
            self.assertTrue(os.path.basename(chosen).startswith('postgres-'))
            with open(chosen, 'ab'):
                pass


class StartTests(unittest.TestCase):
    def test_server_already_ready_counts_as_success(self):
        """pg_ctl может ругаться на занятый журнал, но база уже работает.

        Именно это случилось на чужом компьютере: в журнале PostgreSQL
        «ready to accept connections», а окно показывало ошибку.
        """
        with tempfile.TemporaryDirectory() as folder:
            with mock.patch.dict(os.environ, {'GRP_PG_DATA': folder}):
                with mock.patch.object(embedded_db, 'log_dir',
                                       return_value=folder):
                    with mock.patch.object(embedded_db, '_run_to_file',
                                           return_value=(1, 'Permission denied')):
                        with mock.patch.object(embedded_db, '_ready',
                                               return_value=True):
                            error = embedded_db._start(55432)
            self.assertEqual(error, '')
            with open(os.path.join(folder, 'grp_port'), encoding='ascii') as file:
                self.assertEqual(file.read(), '55432')

    def test_actual_port_is_taken_from_postmaster_pid(self):
        """Соседний экземпляр мог занять другой порт — берём его из pid-файла."""
        with tempfile.TemporaryDirectory() as folder:
            with open(os.path.join(folder, 'postmaster.pid'), 'w',
                      encoding='utf-8') as file:
                file.write('1234\n%s\n2026-10-17 10:00:00\n55433\n'
                           '127.0.0.1\n' % folder)
            with mock.patch.dict(os.environ, {'GRP_PG_DATA': folder}):
                with mock.patch.object(embedded_db, 'log_dir',
                                       return_value=folder):
                    with mock.patch.object(embedded_db, '_run_to_file',
                                           return_value=(1, 'Permission denied')):
                        with mock.patch.object(
                                embedded_db, '_ready',
                                side_effect=lambda value: value == 55433):
                            error = embedded_db._start(55432)
            self.assertEqual(error, '')
            with open(os.path.join(folder, 'grp_port'), encoding='ascii') as file:
                self.assertEqual(file.read(), '55433')

    def test_not_ready_server_still_reports_the_error(self):
        with tempfile.TemporaryDirectory() as folder:
            with mock.patch.dict(os.environ, {'GRP_PG_DATA': folder}):
                with mock.patch.object(embedded_db, 'log_dir',
                                       return_value=folder):
                    with mock.patch.object(embedded_db, '_run_to_file',
                                           return_value=(1, 'Permission denied')):
                        with mock.patch.object(embedded_db, '_ready',
                                               return_value=False):
                            error = embedded_db._start(55432)
            self.assertIn('Не удалось запустить', error)
            self.assertIn('Permission denied', error)


class PortChoiceTests(unittest.TestCase):
    def test_first_free_port_of_the_range_is_used(self):
        with mock.patch.object(embedded_db, '_port_is_free',
                               side_effect=lambda value: value == 55434):
            self.assertEqual(embedded_db._choose_port(), 55434)

    def test_any_free_port_when_the_whole_range_is_busy(self):
        """Чужой PostgreSQL или другие программы заняли 55432–55439."""
        with mock.patch.object(embedded_db, '_port_is_free',
                               return_value=False):
            port = embedded_db._choose_port()
        self.assertGreater(port, 0)
        self.assertTrue(embedded_db._port_is_free(port))


class PidPortTests(unittest.TestCase):
    def test_port_is_read_from_postmaster_pid(self):
        with tempfile.TemporaryDirectory() as folder:
            with open(os.path.join(folder, 'postmaster.pid'), 'w',
                      encoding='utf-8') as file:
                file.write('1234\n%s\n2026-10-17 10:00:00\n55433\n'
                           '127.0.0.1\n' % folder)
            with mock.patch.dict(os.environ, {'GRP_PG_DATA': folder}):
                self.assertEqual(embedded_db._pid_file_port(), 55433)

    def test_running_pid_file_wins_over_stale_port_file(self):
        with tempfile.TemporaryDirectory() as folder:
            with open(os.path.join(folder, 'postmaster.pid'), 'w',
                      encoding='utf-8') as file:
                file.write('1234\n%s\n2026-10-17 10:00:00\n55433\n'
                           '127.0.0.1\n' % folder)
            with open(os.path.join(folder, 'grp_port'), 'w',
                      encoding='ascii') as file:
                file.write('55432')
            with mock.patch.dict(os.environ, {'GRP_PG_DATA': folder}):
                self.assertEqual(embedded_db._read_port(), 55433)

    def test_port_file_is_used_without_pid_file(self):
        with tempfile.TemporaryDirectory() as folder:
            with open(os.path.join(folder, 'grp_port'), 'w',
                      encoding='ascii') as file:
                file.write('55435')
            with mock.patch.dict(os.environ, {'GRP_PG_DATA': folder}):
                self.assertEqual(embedded_db._read_port(), 55435)

    def test_broken_pid_file_gives_nothing(self):
        with tempfile.TemporaryDirectory() as folder:
            with open(os.path.join(folder, 'postmaster.pid'), 'w',
                      encoding='utf-8') as file:
                file.write('not a pid file')
            with mock.patch.dict(os.environ, {'GRP_PG_DATA': folder}):
                self.assertIsNone(embedded_db._pid_file_port())


class BootstrapTests(unittest.TestCase):
    def test_explicit_host_disables_the_embedded_server(self):
        """GRP_DB_HOST означает «есть свой сервер» — встроенный не трогаем."""
        env = {'GRP_DB_HOST': 'db.example.local'}
        with mock.patch.dict(os.environ, env):
            with mock.patch.object(embedded_db, '_status', None):
                status = embedded_db.bootstrap()
        self.assertFalse(status.active)
        self.assertTrue(status.ok)

    def test_error_text_is_kept_for_the_window(self):
        status = embedded_db.EmbeddedStatus(error='нет базы')
        self.assertFalse(status.ok)
        self.assertEqual(status.error, 'нет базы')


if __name__ == '__main__':
    unittest.main()
