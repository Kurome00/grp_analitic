"""Точка входа приложения.

В готовой сборке рядом с программой лежит папка ``pgsql/`` — встроенный
PostgreSQL. Он поднимается до импорта ``core.config``: конфигурация читает
параметры подключения из переменных окружения в момент импорта, поэтому
порядок здесь важен.

Первый запуск сам создаёт базу, таблицы, справочник запчастей и каталог
оборудования из альбома в ``docs/``. Пользователю не нужно ничего
импортировать; демонстрационные ГРП добавляются отдельной командой
``--demo`` (ярлык в меню «Пуск»).
"""
import os
import sys
import tkinter as tk
import traceback
from datetime import datetime
from tkinter import messagebox

from core.embedded_db import EmbeddedStatus, bootstrap


def _db_help(db_config) -> str:
    return (
        "Не удалось подключиться к PostgreSQL.\n\n"
        "В готовой сборке рядом с программой должна лежать папка «pgsql» — "
        "встроенная база данных. Проверьте, что папка не удалена.\n\n"
        "Если программа настроена на внешний сервер, проверьте по порядку:\n"
        f"1. Запущен ли PostgreSQL (хост {db_config['host']}, "
        f"порт {db_config['port']}).\n"
        f"2. Верен ли пароль пользователя «{db_config['user']}».\n"
        "   Пароль задаётся переменными окружения GRP_DB_PASSWORD, "
        "GRP_DB_USER, GRP_DB_HOST, GRP_DB_PORT.\n"
        f"3. Есть ли право создать базу «{db_config['database']}».\n\n"
        "Подробная инструкция — в README.md."
    )


def _log_path() -> str:
    base = os.path.join(
        os.environ.get('LOCALAPPDATA') or os.path.expanduser('~'),
        'GRP_Analyzer', 'logs')
    return os.path.join(base, 'app.log')


def _redirect_output():
    """В оконной сборке stdout/stderr отсутствуют — пишем их в журнал.

    Без этого первый запуск, импортирующий каталог, падал бы на print():
    в сборке без консоли потоки вывода равны None.
    """
    if not getattr(sys, 'frozen', False):
        return
    try:
        os.makedirs(os.path.dirname(_log_path()), exist_ok=True)
        stream = open(_log_path(), 'a', encoding='utf-8', buffering=1)
    except OSError:
        return
    sys.stdout = stream
    sys.stderr = stream


def _log_error(title: str, exc: BaseException = None):
    """Записать причину сбоя в app.log — даже если консоли нет.

    На чужом компьютере пользователь видит только окно с ошибкой; без этой
    записи причину не восстановить. Журнал лежит в
    %LOCALAPPDATA%\\GRP_Analyzer\\logs\\app.log.
    """
    lines = [f'\n[{datetime.now():%Y-%m-%d %H:%M:%S}] {title}']
    if exc is not None:
        lines.append(''.join(traceback.format_exception(
            type(exc), exc, exc.__traceback__)).rstrip())
    text = '\n'.join(lines) + '\n'
    try:
        os.makedirs(os.path.dirname(_log_path()), exist_ok=True)
        with open(_log_path(), 'a', encoding='utf-8') as file:
            file.write(text)
    except OSError:
        pass
    # В консольной сборке traceback тоже полезен; в оконной stderr уже
    # указывает на этот же файл, и повторять запись не нужно.
    try:
        if getattr(sys.stderr, 'name', None) != _log_path():
            print(text, file=sys.stderr, end='')
    except Exception:  # noqa: BLE001 — потока может не быть вовсе
        pass


class _Splash:
    """Небольшое окно «Подготовка базы данных…» на время первого запуска."""

    def __init__(self, root, text: str):
        self.window = tk.Toplevel(root)
        self.window.overrideredirect(True)
        self.window.configure(bg='#ECEFF1')
        self.label = tk.Label(
            self.window, text=text, bg='#ECEFF1', fg='#37474F',
            font=('Segoe UI', 10), justify=tk.LEFT, wraplength=360,
            padx=28, pady=24)
        self.label.pack()
        self.window.update_idletasks()
        width = max(420, self.window.winfo_reqwidth())
        height = max(110, self.window.winfo_reqheight())
        x = (self.window.winfo_screenwidth() - width) // 2
        y = (self.window.winfo_screenheight() - height) // 2
        self.window.geometry(f'{width}x{height}+{x}+{y}')
        self.window.update()

    def text(self, value: str):
        try:
            self.label.config(text=value)
            self.window.update()
        except tk.TclError:
            pass

    def close(self):
        try:
            self.window.destroy()
        except tk.TclError:
            pass


def _prepare_database(progress=None):
    """Создать базу, таблицы, справочник запчастей и каталог оборудования.

    Всё идемпотентно: при следующих запусках проверяются только наличие
    таблиц и каталога. Импорт PDF-альбома выполняется один раз — когда
    каталог пуст (на это уходит до минуты).
    """
    from core.config import DB_CONFIG
    from db.database_pg import DatabasePG
    import seed

    if progress:
        progress('Проверяю базу данных…')
    db = DatabasePG(DB_CONFIG)

    if progress:
        progress('Проверяю справочник запчастей…')
    seed.seed_parts()
    seed.align_part_norms()

    if progress:
        progress('Проверяю каталог оборудования.\n'
                 'При первом запуске импорт альбома занимает до минуты…')
    try:
        seed.ensure_catalog(db)
    except Exception as exc:  # noqa: BLE001 — без каталога программа работает
        print('Каталог оборудования не подготовлен:', exc)


def _set_app_icon(root: tk.Tk, resource_path):
    """Иконка окна: icon.ico (приоритет) или icon.png из папки ресурсов."""
    ico = resource_path("icon.ico")
    if os.path.isfile(ico):
        try:
            root.iconbitmap(ico)
            return
        except tk.TclError:
            pass

    png = resource_path("icon.png")
    if os.path.isfile(png):
        try:
            img = tk.PhotoImage(file=png)
            root.iconphoto(True, img)
            root._icon_ref = img
        except tk.TclError:
            pass


def main():
    _redirect_output()
    _log_error(
        f'Запуск: Python {sys.version.split()[0]}, '
        f'frozen={getattr(sys, "frozen", False)}, exe={sys.executable}')

    root = tk.Tk()
    root.withdraw()
    root.report_callback_exception = (
        lambda exc, value, tb: _log_error(
            'Ошибка в обработчике интерфейса', value))

    try:
        status = bootstrap()
    except Exception as exc:  # noqa: BLE001 — на пустом компьютере бывает всё
        _log_error('Запуск встроенной базы данных не удался', exc)
        status = EmbeddedStatus(
            error='Не удалось подготовить локальную базу данных.\n\n'
                  f'{exc}\n\nПодробности записаны в журнал:\n{_log_path()}')
    if not status.ok:
        _log_error('Встроенная база данных недоступна: ' + status.error)
        messagebox.showerror("База данных недоступна", status.error, parent=root)
        root.destroy()
        return

    from core.config import DB_CONFIG, resource_path
    _set_app_icon(root, resource_path)

    args = sys.argv[1:]
    demo = '--demo' in args or '--reset-demo' in args
    if demo or '--prepare-db' in args:
        splash = _Splash(root, 'Подготовка базы данных…')
        try:
            _prepare_database(splash.text)
            if demo:
                import seed
                splash.text('Добавляю демонстрационные ГРП…')
                seed.seed_examples(reset='--reset-demo' in args)
        except Exception as exc:  # noqa: BLE001 — показываем причину
            _log_error('Подготовка базы данных не удалась', exc)
            splash.close()
            messagebox.showerror("База данных недоступна",
                                 _db_help(DB_CONFIG) + f"\n\nПричина: {exc}",
                                 parent=root)
            root.destroy()
            return
        splash.close()
        messagebox.showinfo(
            "Готово",
            "Демонстрационные данные добавлены." if demo
            else "База данных готова.", parent=root)
        root.destroy()
        return

    splash = _Splash(root, 'Подготовка базы данных…')
    try:
        _prepare_database(splash.text)
    except Exception as exc:  # noqa: BLE001 — показываем понятную инструкцию
        _log_error('Подготовка базы данных не удалась', exc)
        splash.close()
        messagebox.showerror("База данных недоступна",
                             _db_help(DB_CONFIG) + f"\n\nПричина: {exc}",
                             parent=root)
        root.destroy()
        return
    splash.close()

    from db.database_pg import DatabasePG
    from ui.auth_view import LoginDialog
    from ui.views_pg import GRPAppPG

    try:
        db = DatabasePG(DB_CONFIG)
        user = LoginDialog.show(root, db)
    except Exception as exc:  # noqa: BLE001 — показываем понятную инструкцию
        _log_error('Не удалось открыть окно входа', exc)
        messagebox.showerror("База данных недоступна",
                             _db_help(DB_CONFIG) + f"\n\nПричина: {exc}",
                             parent=root)
        root.destroy()
        return
    if not user:
        root.destroy()
        return
    db.current_user = user

    try:
        app = GRPAppPG(root, db=db, current_user=user)
    except Exception as exc:  # noqa: BLE001 — показываем понятную инструкцию
        # База недоступна: показываем понятную инструкцию вместо трассировки.
        _log_error('Не удалось открыть главное окно', exc)
        messagebox.showerror("База данных недоступна",
                             _db_help(DB_CONFIG) + f"\n\nПричина: {exc}",
                             parent=root)
        root.destroy()
        return
    root.deiconify()
    root.mainloop()


def _fatal_error(exc: BaseException):
    """Последний рубеж: записать сбой и показать его пользователю."""
    _log_error('Необработанная ошибка при запуске', exc)
    text = (f'{exc}\n\nПодробности записаны в журнал:\n{_log_path()}')
    try:
        root = tk.Tk()
        root.withdraw()
        messagebox.showerror("Ошибка запуска", text, parent=root)
        root.destroy()
        return
    except Exception:  # noqa: BLE001 — Tk мог не создаться вовсе
        pass
    if os.name == 'nt':
        try:
            import ctypes
            ctypes.windll.user32.MessageBoxW(
                None, text, "Ошибка запуска", 0x10)
        except Exception:  # noqa: BLE001 — хоть как-то, но не роняем молча
            pass


if __name__ == '__main__':
    try:
        main()
    except Exception as exc:  # noqa: BLE001 — показываем причину, а не молчим
        _fatal_error(exc)
