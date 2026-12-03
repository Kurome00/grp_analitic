"""Встроенный PostgreSQL для установки «под ключ».

В готовой сборке рядом с программой лежит папка ``pgsql/`` с сервером
PostgreSQL. При запуске программа сама:

1. создаёт кластер в ``%LOCALAPPDATA%\\GRP_Analyzer\\pgdata`` (только при
   первом запуске);
2. поднимает сервер на свободном локальном порту (по умолчанию 55432) и
   слушает только ``127.0.0.1``;
3. прописывает параметры подключения в переменные окружения, из которых
   их читает ``core.config``;
4. останавливает сервер при выходе, если это последний экземпляр программы.

Пользователю не нужно устанавливать PostgreSQL, придумывать пароль и
импортировать дамп: база и таблицы создаются автоматически, как и раньше.

Если папки ``pgsql/`` нет (запуск из исходников), модуль ничего не делает —
приложение подключается к обычному PostgreSQL по переменным окружения.
Явно заданный ``GRP_DB_HOST`` тоже отключает встроенный сервер: так можно
направить программу на общий сервер организации.
"""
from __future__ import annotations

import atexit
import ctypes
import hashlib
import locale
import os
import socket
import subprocess
import sys
import time
from dataclasses import dataclass
from typing import Optional

APP_DATA_NAME = 'GRP_Analyzer'
DEFAULT_PORT = 55432
PORT_ATTEMPTS = 8
START_TIMEOUT = 60
STOP_TIMEOUT = 30

# Имя объекта-мьютекса Windows: по нему видно, работает ли ещё один
# экземпляр программы. Нужно, чтобы последний закрывшийся экземпляр
# остановил сервер, а не оборвал соединение у соседнего окна.
_MUTEX_NAME = 'Local\\GRP_Analyzer_Instance'
_mutex_handle = None

# Заполняется bootstrap(); повторный вызов возвращает тот же результат.
_status: Optional['EmbeddedStatus'] = None
_started_by_us = False

# Кэш путей PostgreSQL: {исходный путь: ASCII-путь (8.3 или junction)}.
_ascii_dirs = {}


@dataclass
class EmbeddedStatus:
    """Итог запуска встроенной базы."""

    active: bool = False        # используется встроенный сервер
    started: bool = False       # сервер поднят именно этим запуском
    port: Optional[int] = None
    error: str = ''             # непустая строка — показать пользователю

    @property
    def ok(self) -> bool:
        return not self.error


# --------------------------------------------------------------------- пути

def app_dir() -> str:
    """Папка программы: рядом с .exe в сборке, корень проекта в исходниках."""
    if getattr(sys, 'frozen', False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def pgsql_dir() -> str:
    """Папка с дистрибутивом PostgreSQL (bin/, lib/, share/)."""
    override = os.environ.get('GRP_PGSQL_DIR')
    if override:
        return os.path.abspath(override)
    local = os.path.join(app_dir(), 'pgsql')
    if os.path.isfile(os.path.join(local, 'bin', 'pg_ctl.exe')):
        return local
    # При запуске из исходников используем pgsql установленного приложения,
    # если он есть (чтобы не зависеть от системной службы PostgreSQL).
    base = os.environ.get('LOCALAPPDATA') or os.path.expanduser('~')
    installed = os.path.join(base, 'Programs', 'GRP Analyzer', 'pgsql')
    if os.path.isfile(os.path.join(installed, 'bin', 'pg_ctl.exe')):
        return installed
    return local


def data_dir() -> str:
    """Кластер с данными. Лежит в профиле пользователя, а не в Program Files."""
    override = os.environ.get('GRP_PG_DATA')
    if override:
        return os.path.abspath(override)
    base = os.environ.get('LOCALAPPDATA') or os.path.expanduser('~')
    return os.path.join(base, APP_DATA_NAME, 'pgdata')


def log_dir() -> str:
    """Папка журналов приложения и сервера."""
    base = os.environ.get('LOCALAPPDATA') or os.path.expanduser('~')
    return os.path.join(base, APP_DATA_NAME, 'logs')


def _is_ascii_path(path: str) -> bool:
    try:
        path.encode('ascii')
    except UnicodeEncodeError:
        return False
    return True


def _windows_short_path(path: str) -> str:
    """Короткое 8.3-имя пути, если Windows его знает и оно ASCII."""
    try:
        kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
        kernel32.GetShortPathNameW.argtypes = [
            ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_uint32]
        kernel32.GetShortPathNameW.restype = ctypes.c_uint32
        size = kernel32.GetShortPathNameW(path, None, 0)
        if not size:
            return path
        buffer = ctypes.create_unicode_buffer(size)
        if not kernel32.GetShortPathNameW(path, buffer, size):
            return path
        short = buffer.value
        return short if _is_ascii_path(short) else path
    except Exception:  # noqa: BLE001 — WinAPI недоступен, оставляем как есть
        return path


def _ascii_link(path: str) -> str:
    """ASCII-junction на каталог, когда 8.3-имён нет.

    Саму папку не копируем: junction занимает байты и абсолютно прозрачен
    для PostgreSQL. Ссылка создаётся в первой ASCII-папке из окружения
    (C:\\Users\\Public или C:\\ProgramData) — они доступны обычному
    пользователю, права администратора не нужны.
    """
    digest = hashlib.sha1(
        path.encode('utf-8', 'surrogatepass')).hexdigest()[:12]
    bases = []
    for variable in ('PUBLIC', 'PROGRAMDATA'):
        base = os.environ.get(variable)
        if base and _is_ascii_path(base):
            bases.append(os.path.join(base, APP_DATA_NAME))
    local = os.environ.get('LOCALAPPDATA')
    if local and _is_ascii_path(local):
        bases.append(os.path.join(local, APP_DATA_NAME))
    temp = os.environ.get('TEMP')
    if temp and _is_ascii_path(temp):
        bases.append(temp)

    for base in bases:
        link = os.path.join(base, 'pgsql-' + digest)
        if os.path.isdir(link):
            return link
        try:
            os.makedirs(base, exist_ok=True)
        except OSError:
            continue
        if os.path.lexists(link):
            # Висячая ссылка от удалённой установки: убираем и делаем заново.
            try:
                os.rmdir(link)
            except OSError:
                continue
        # Пути целиком в кавычках: так cmd не примет «&» и пробелы в имени
        # папки за разделители команд. «%» экранируем, иначе cmd раскроет
        # переменную окружения прямо внутри кавычек.
        command = 'mklink /J "{}" "{}"'.format(
            link.replace('%', '%%'), path.replace('%', '%%'))
        try:
            proc = subprocess.run(
                command, shell=True, capture_output=True, timeout=30,
                creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        except (OSError, subprocess.SubprocessError):
            continue
        if proc.returncode == 0 and os.path.isdir(link):
            return link
    return path


def _ascii_dir(path: str) -> str:
    """Путь без не-ASCII символов — требование PostgreSQL на Windows.

    PostgreSQL 16 не запускается, если в пути к его bin/ или share/ есть
    кириллица: initdb передаёт путь в UTF-8 и падает с «invalid byte
    sequence for encoding UTF8». Сначала пробуем короткое 8.3-имя, затем
    junction в ASCII-папке. Кэшируем результат: проверка не бесплатная,
    а pg_ctl/initdb вызываются многократно.
    """
    if os.name != 'nt' or _is_ascii_path(path) or not os.path.isdir(path):
        return path
    resolved = _ascii_dirs.get(path)
    if resolved is not None:
        return resolved
    resolved = _windows_short_path(path)
    if not _is_ascii_path(resolved):
        resolved = _ascii_link(path)
    if not _is_ascii_path(resolved):
        resolved = path
    _ascii_dirs[path] = resolved
    return resolved


def _bin(name: str) -> str:
    return os.path.join(_ascii_dir(pgsql_dir()), 'bin', name + '.exe')


def available() -> bool:
    """Есть ли рядом распакованный PostgreSQL."""
    return all(os.path.isfile(_bin(name))
               for name in ('initdb', 'pg_ctl', 'pg_isready'))


# ------------------------------------------------------------- служебное

def _decode(raw: bytes) -> str:
    """Текст вывода pg_ctl/initdb: UTF-8 или кодировка консоли Windows.

    Служебные программы PostgreSQL на русской Windows пишут в OEM-кодировке
    (cp866), но сообщения бывают и в cp1251, и в UTF-8. Однобайтовые
    кодировки «успешно» декодируют чужие байты, поэтому выбираем вариант,
    в котором больше обычных русских букв и меньше символов псевдографики.
    """
    if not raw:
        return ''
    encodings = ['utf-8', 'cp866', 'cp1251']
    try:
        encodings.append(locale.getpreferredencoding(False))
    except Exception:  # noqa: BLE001 — локаль может быть не настроена
        pass

    best, best_score = None, None
    seen = set()
    for encoding in encodings:
        if encoding in seen:
            continue
        seen.add(encoding)
        try:
            text = raw.decode(encoding)
        except (UnicodeDecodeError, LookupError):
            continue
        score = _text_score(text)
        if best_score is None or score > best_score:
            best, best_score = text, score
    return best if best is not None else raw.decode('utf-8', 'replace')


_RUSSIAN = set('абвгдеёжзийклмнопрстуфхцчшщъыьэюя'
               'АБВГДЕЁЖЗИЙКЛМНОПРСТУФХЦЧШЩЪЫЬЭЮЯ')
_RUSSIAN_COMMON = set('оеаинтсрвлкмдпуяОЕАИНТСРВЛКМДПУЯ')
_PUNCTUATION = set(' \t\r\n.,:;!?-—–«»…()[]{}<>/\\|@#$%^&*+=_\"\'')


def _text_score(text: str) -> int:
    """Насколько текст похож на нормальный русский, а не на кракозябры."""
    score = 0
    for char in text:
        if char in _RUSSIAN:
            score += 2 if char in _RUSSIAN_COMMON else 1
        elif char.isascii() or char in _PUNCTUATION:
            continue
        else:
            # Буквы других алфавитов, псевдографика и символы замены —
            # признак того, что байты разобрали не той кодировкой.
            score -= 3
    return score


def _child_env() -> dict:
    """Окружение служебных программ PostgreSQL с английскими сообщениями.

    На русской Windows pg_isready печатает «принимает подключение», и любая
    проверка по английскому тексту ломается. Служебным программам локаль не
    нужна, поэтому принудительно включаем C — заодно журналы перестают быть
    кракозябрами.
    """
    env = dict(os.environ)
    env['LANG'] = 'C'
    env['LC_ALL'] = 'C'
    env['LANGUAGE'] = 'C'
    env['LC_MESSAGES'] = 'C'
    return env


def _run(exe: str, args, timeout: int = 120):
    """Запуск служебной программы без чёрного окна консоли."""
    creationflags = 0
    if os.name == 'nt':
        creationflags = subprocess.CREATE_NO_WINDOW
    try:
        proc = subprocess.run(
            [exe, *args], capture_output=True, timeout=timeout,
            creationflags=creationflags, env=_child_env())
    except (OSError, subprocess.SubprocessError) as exc:
        return 1, '', str(exc)
    return proc.returncode, _decode(proc.stdout), _decode(proc.stderr)


def _run_to_file(exe: str, args, path: str, timeout: int = 120):
    """Запуск с выводом в файл.

    Для ``pg_ctl start`` нельзя использовать capture_output: сервер
    наследует трубы и держит их открытыми, поэтому subprocess.run ждал бы
    не только pg_ctl, но и сам postgres — то есть до закрытия программы.
    Файл этой проблемы не создаёт: run ждёт только прямого потомка.
    """
    creationflags = 0
    if os.name == 'nt':
        creationflags = subprocess.CREATE_NO_WINDOW
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, 'ab') as output:
            proc = subprocess.run(
                [exe, *args], stdout=output, stderr=subprocess.STDOUT,
                timeout=timeout, creationflags=creationflags,
                env=_child_env())
    except (OSError, subprocess.SubprocessError) as exc:
        return 1, str(exc)
    return proc.returncode, ''


def _writable_log(path: str) -> str:
    """Файл журнала, который точно открывается на запись.

    ``postgres.log`` может остаться занятым другим экземпляром сервера: на
    Windows такой файл не открыть на запись, и pg_ctl завершается с
    «Permission denied», хотя база уже поднята. Берём свободное имя.
    """
    base, ext = os.path.splitext(path)
    for candidate in [path] + [f'{base}-{index}{ext}' for index in range(1, 6)]:
        try:
            with open(candidate, 'ab'):
                return candidate
        except OSError:
            continue
    return path


def _tail(path: str, lines: int = 12) -> str:
    """Последние строки журнала — для текста ошибки.

    pg_ctl.log пишется в кодировке консоли (cp866/cp1251), postgres.log —
    обычно в UTF-8. Читаем байты и разбираем тем же ``_decode``.
    """
    try:
        with open(path, 'rb') as file:
            content = _decode(file.read()).splitlines()
    except OSError:
        return ''
    return '\n'.join(content[-lines:])


def is_admin() -> bool:
    """Запущена ли программа с правами администратора.

    PostgreSQL на Windows отказывается работать под такой учётной записью,
    поэтому встроенную базу в этом случае поднять нельзя.
    """
    if os.name != 'nt':
        return False
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:  # noqa: BLE001 — проверка не критична
        return False


def _port_is_free(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.25)
        return sock.connect_ex(('127.0.0.1', port)) != 0


def _pid_file_port() -> Optional[int]:
    """Порт из postmaster.pid (четвёртая строка)."""
    try:
        with open(os.path.join(data_dir(), 'postmaster.pid'),
                  'r', encoding='utf-8') as file:
            lines = file.read().splitlines()
        return int(lines[3])
    except (OSError, ValueError, IndexError):
        return None


def _port_file() -> str:
    return os.path.join(data_dir(), 'grp_port')


def _write_port(port: int):
    # Файл порта — только подсказка для следующего запуска: если диск занят
    # или переполнен, работающую базу это не должно ронять.
    try:
        with open(_port_file(), 'w', encoding='ascii') as file:
            file.write(str(port))
    except OSError:
        pass


def _read_port() -> Optional[int]:
    """Порт работающего сервера.

    postmaster.pid отражает текущий запуск и важнее файла grp_port, который
    мог остаться от прошлого запуска на другом порту.
    """
    port = _pid_file_port()
    if port:
        return port
    try:
        with open(_port_file(), 'r', encoding='ascii') as file:
            return int(file.read().strip())
    except (OSError, ValueError):
        return None


def _cluster_exists() -> bool:
    return os.path.isfile(os.path.join(data_dir(), 'PG_VERSION'))


def _is_running() -> bool:
    """Запущен ли сервер этого кластера (pg_ctl смотрит postmaster.pid)."""
    if not _cluster_exists():
        return False
    code, _out, _err = _run(_bin('pg_ctl'), ['-D', data_dir(), 'status'],
                            timeout=15)
    return code == 0


def _ready(port: int) -> bool:
    """Принимает ли сервер подключения.

    Текст pg_isready локализован (на русской Windows — «принимает
    подключение»), поэтому ориентируемся только на код возврата:
    0 — принимает, 1 — отвергает, 2 — не отвечает, 3 — нет попытки.
    """
    code, _out, _err = _run(
        _bin('pg_isready'), ['-h', '127.0.0.1', '-p', str(port),
                             '-U', 'postgres'], timeout=10)
    return code == 0


def _choose_port() -> int:
    """Свободный локальный порт, начиная с 55432.

    Если занят весь запасной диапазон, просим свободный порт у самой Windows:
    на машине с чужим PostgreSQL или другими программами это обычная
    ситуация, и программа не должна из-за неё отказываться запускаться.
    """
    for offset in range(PORT_ATTEMPTS):
        port = DEFAULT_PORT + offset
        if _port_is_free(port):
            return port
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(('127.0.0.1', 0))
        return int(sock.getsockname()[1])


# ------------------------------------------------------------------ запуск

def _device_hint(details: str) -> str:
    """Пояснение к системной ошибке о недоступном устройстве.

    «Указано несуществующее устройство» приходит от Windows, а не от
    PostgreSQL: так система сообщает, что диск или устройство, на котором
    лежат данные, пропало. Пользователю нужен понятный следующий шаг.
    """
    if 'несуществующее устройство' in details.lower():
        return ('\n\nWindows не видит устройство или диск с папкой данных. '
                'Проверьте, что диск подключён, профиль пользователя доступен '
                'на запись и антивирус не блокирует PostgreSQL.')
    return ''


def _init_cluster() -> str:
    """initdb в пустую папку. Возвращает текст ошибки или пустую строку."""
    path = data_dir()
    try:
        not_empty = os.path.isdir(path) and bool(os.listdir(path))
    except OSError as exc:
        details = str(exc)
        return ('Не удалось прочитать папку данных.\n\n'
                + details + _device_hint(details))
    if not_empty:
        return (f'Папка данных {path} не пуста, но не похожа на кластер '
                'PostgreSQL. Удалите её вручную и запустите программу снова.')
    try:
        os.makedirs(path, exist_ok=True)
    except OSError as exc:
        details = str(exc)
        return ('Не удалось создать папку данных.\n\n'
                + details + _device_hint(details))
    code, out, err = _run(
        _bin('initdb'),
        ['-D', path, '-U', 'postgres', '-A', 'trust', '-E', 'UTF8',
         '--no-locale'],
        timeout=180)
    if code != 0:
        details = (err or out).strip()
        return ('Не удалось создать локальную базу данных.\n\n'
                + details + _device_hint(details))
    return ''


def _mark_started():
    """Запомнить, что сервер поднят нами, и зарегистрировать остановку.

    Регистрация нужна до проверки готовности: если проверка не пройдёт и
    программа закроется, сервер не должен остаться висеть сиротой.
    """
    global _started_by_us
    if _started_by_us:
        return
    _started_by_us = True
    atexit.register(_shutdown)


def _start(port: int) -> str:
    """Поднять сервер и дождаться готовности. Ошибка — текстом."""
    try:
        os.makedirs(log_dir(), exist_ok=True)
    except OSError as exc:
        details = str(exc)
        return ('Не удалось создать папку журналов.\n\n'
                + details + _device_hint(details))
    log = _writable_log(os.path.join(log_dir(), 'postgres.log'))
    ctl_log = _writable_log(os.path.join(log_dir(), 'pg_ctl.log'))
    code, message = _run_to_file(
        _bin('pg_ctl'),
        ['-D', data_dir(), '-l', log, '-w', '-t', str(START_TIMEOUT),
         '-o', f'-p {port} -h 127.0.0.1', 'start'],
        ctl_log, timeout=START_TIMEOUT + 15)
    if code == 0:
        _mark_started()
    else:
        # Второй экземпляр программы мог поднять сервер первым. Тогда pg_ctl
        # ругается на занятый файл журнала или на уже запущенный postmaster,
        # но база уже принимает подключения — это успех. Порт берём из
        # postmaster.pid: второй экземпляр мог выбрать соседний свободный.
        for candidate in (_pid_file_port(), _read_port(), port):
            if candidate and _ready(candidate):
                _write_port(candidate)
                return ''
        details = (message or _tail(ctl_log)).strip()
        tail = _tail(log)
        if tail:
            details = (details + '\n\n' + tail).strip()
        return ('Не удалось запустить локальную базу данных.\n\n'
                + details + _device_hint(details))

    for _attempt in range(20):
        if _ready(port):
            _write_port(port)
            return ''
        time.sleep(0.25)
    return ('Локальная база данных запустилась, но не принимает подключения.\n\n'
            + _tail(os.path.join(log_dir(), 'postgres.log')))


def _create_instance_mutex():
    """Держим именованный мьютекс, пока работает программа."""
    global _mutex_handle
    if os.name != 'nt':
        return
    try:
        kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
        kernel32.CreateMutexW.restype = ctypes.c_void_p
        kernel32.CreateMutexW.argtypes = [
            ctypes.c_void_p, ctypes.c_int, ctypes.c_wchar_p]
        _mutex_handle = kernel32.CreateMutexW(None, False, _MUTEX_NAME)
    except Exception:  # noqa: BLE001 — без мьютекса просто остановим сервер
        _mutex_handle = None


def _is_last_instance() -> bool:
    """Правда ли, что других экземпляров программы больше нет."""
    global _mutex_handle
    if os.name != 'nt' or not _mutex_handle:
        return True
    try:
        kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
        kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
        kernel32.OpenMutexW.restype = ctypes.c_void_p
        kernel32.OpenMutexW.argtypes = [
            ctypes.c_uint32, ctypes.c_int, ctypes.c_wchar_p]
        kernel32.CloseHandle(_mutex_handle)
        _mutex_handle = None
        # Синхронизируемся с объектом: если он ещё существует, значит
        # мьютекс держит другое открытое окно программы.
        handle = kernel32.OpenMutexW(0x00100000, False, _MUTEX_NAME)
        if handle:
            kernel32.CloseHandle(handle)
            return False
        return True
    except Exception:  # noqa: BLE001 — не рискуем гасить сервер
        _mutex_handle = None
        return False


def _shutdown():
    """Остановить сервер при выходе последнего экземпляра."""
    global _started_by_us
    if not _started_by_us:
        return
    _started_by_us = False
    if not _is_last_instance():
        return
    if not _is_running():
        return
    _run(_bin('pg_ctl'),
         ['-D', data_dir(), '-m', 'fast', '-w', '-t', str(STOP_TIMEOUT),
          'stop'],
         timeout=STOP_TIMEOUT + 10)


# ------------------------------------------------------------------- вход

def bootstrap() -> EmbeddedStatus:
    """Подготовить встроенную базу и прописать переменные окружения.

    Возвращает статус. Ошибка не бросает исключение: вызывающий код
    показывает её пользователю понятным текстом.
    """
    global _status, _started_by_us
    if _status is not None:
        return _status
    _status = EmbeddedStatus()

    # Явно заданный сервер или запуск из исходников — встроенная база
    # не нужна, приложение работает как раньше.
    if os.environ.get('GRP_DB_HOST'):
        return _status
    if not available():
        return _status

    if is_admin():
        _status.error = (
            'Встроенный PostgreSQL не запускается с правами администратора '
            '(так устроен сам PostgreSQL).\n\n'
            'Закройте программу и запустите её обычным двойным щелчком — '
            'без «Запуск от имени администратора».')
        return _status

    _create_instance_mutex()

    if _is_running():
        port = _read_port() or DEFAULT_PORT
        # Сервер уже работает — второй postmaster на том же каталоге данных
        # поднимать нельзя. Даём ему время ответить и показываем журналы,
        # если он действительно завис.
        for _attempt in range(20):
            if _ready(port):
                break
            time.sleep(0.25)
        else:
            details = _tail(os.path.join(log_dir(), 'postgres.log'))
            _status.error = (
                'Локальная база данных запущена, но не отвечает на '
                f'127.0.0.1:{port}.\n\n' + details)
            return _status
    else:
        error = _init_cluster() if not _cluster_exists() else ''
        if error:
            _status.error = error
            return _status
        port = _choose_port()
        error = _start(port)
        if error:
            _status.error = error
            return _status
        _started_by_us = True

    os.environ['GRP_DB_HOST'] = '127.0.0.1'
    os.environ['GRP_DB_PORT'] = str(port)
    os.environ.setdefault('GRP_DB_USER', 'postgres')
    os.environ.setdefault('GRP_DB_PASSWORD', 'postgres')
    os.environ.setdefault('GRP_DB_NAME', 'grp_analyzer')

    _status.active = True
    _status.started = _started_by_us
    _status.port = port
    return _status
