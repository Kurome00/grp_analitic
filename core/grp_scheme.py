"""Схемы ГРП: отдельная папка для PDF-файлов и работа с ними.

Сам файл лежит на диске рядом с программой, а в базе хранится только его
имя. Так схему можно открыть внешней программой или скопировать себе, не
вытаскивая байты из PostgreSQL.
"""
import os
import shutil
import sys
from typing import Optional

from core.config import PROJECT_ROOT

FOLDER_NAME = 'Схемы ГРП'


def scheme_dir() -> str:
    """Папка схем: рядом с программой, с возможностью задать её переменной."""
    folder = os.environ.get('GRP_SCHEME_DIR') or os.path.join(
        PROJECT_ROOT, FOLDER_NAME)
    os.makedirs(folder, exist_ok=True)
    return folder


def filename(grp_id: int) -> str:
    """Имя файла схемы: по идентификатору ГРП, без имени пользователя."""
    return f'ГРП_{int(grp_id)}_схема.pdf'


def validate_pdf(source: str) -> None:
    """Проверить, что выбранный файл — PDF, и он доступен для чтения."""
    if not os.path.isfile(source):
        raise ValueError(f'Файл не найден: {source}')
    if os.path.splitext(source)[1].lower() != '.pdf':
        raise ValueError('Схема должна быть файлом PDF')
    with open(source, 'rb') as stream:
        if b'%PDF-' not in stream.read(1024):
            raise ValueError('Файл не является PDF: нет заголовка %PDF-')


def save(grp_id: int, source: str) -> str:
    """Скопировать выбранный PDF в папку схем, вернуть имя файла в базу."""
    validate_pdf(source)
    name = filename(grp_id)
    destination = os.path.join(scheme_dir(), name)
    temporary = destination + '.tmp'
    shutil.copyfile(source, temporary)
    os.replace(temporary, destination)
    return name


def path(stored_name) -> Optional[str]:
    """Полный путь к файлу по имени из базы; None — имени нет или оно чужое."""
    if not stored_name:
        return None
    name = str(stored_name)
    if not name or os.path.basename(name) != name:
        return None
    return os.path.join(scheme_dir(), name)


def exists(stored_name) -> bool:
    """Есть ли файл схемы на диске."""
    file = path(stored_name)
    return bool(file and os.path.isfile(file))


def remove(stored_name) -> None:
    """Удалить файл схемы, если он есть."""
    file = path(stored_name)
    if file and os.path.isfile(file):
        os.remove(file)


def copy_to(stored_name, target: str) -> str:
    """Скачать схему: скопировать файл в выбранное пользователем место."""
    file = path(stored_name)
    if not file or not os.path.isfile(file):
        raise FileNotFoundError('Файл схемы не найден')
    shutil.copyfile(file, target)
    return target


def open_file(stored_name) -> None:
    """Открыть схему в программе просмотра PDF по умолчанию."""
    file = path(stored_name)
    if not file or not os.path.isfile(file):
        raise FileNotFoundError('Файл схемы не найден')
    if hasattr(os, 'startfile'):
        os.startfile(file)
    else:
        import subprocess
        if sys.platform == 'darwin':
            subprocess.Popen(['open', file])
        else:
            subprocess.Popen(['xdg-open', file])
