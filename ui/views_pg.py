import os
import re
import tempfile
import tkinter as tk
from tkinter import ttk, messagebox, Toplevel, filedialog
from datetime import datetime
from typing import List, Optional

from core.config import DB_CONFIG, part_norm
from core import diagnostic_log
from core import equipment_card
from core import failure_log
from core import grp_passport
from core import repair_journal
from core.lifetimes import DAYS_IN_YEAR, date_key, parse_date
from core.models import Equipment
from core.timefmt import DurationError, parse_years_strict, years_to_text
from db.database_pg import DatabasePG
from integration import excel_sync, word_report_pg
from logic.documentary_analyzer import DocumentaryAnalyzer

from .algorithms_view import AlgorithmsWindow
from .auth_view import PasswordDialog, UsersDialog
from .date_picker import DateEntry
from .diagnostics_chart import DiagnosticsChartWindow
from .widgets_calc import Pane, attach_table_filter
from .window_utils import fit_window, resize_root

# Варианты вида работ при замене запасной части (как в образце Лида.xlsx)
WORK_TYPES = [
    "При ТР",
    "ТР. Замена по графику",
    "Ремонт. Замена после ТО",
    "Ремонт. Замена после аварийной заявки",
    "Ремонт. Замена перед диагностики",
    "Замена после диагностики",
    "Замена по графику",
    "Замена после аварийной заявки",
]
# Подписи «без ограничения» в фильтрах таблиц: выбираются наравне со
# значениями из записей и означают «показывать всё».
ALL_REASONS = "Все причины"
ALL_EQUIPMENT = "Всё оборудование"
ALL_EQUIPMENT_TYPES = "Все типы"
ALL_PARAMETERS = "Все параметры"


def _equipment_type(row) -> str:
    """Тип записи каталога: из паспорта, а если не задан — из наименования."""
    return (equipment_card.value(row, 'equip_type').strip()
            or equipment_card.infer_type(row[1] or ''))


# Палитра кнопок: цвет в норме → цвет при наведении.
# Интерфейс выполнен в единой серой гамме (голубовато-серый).
BTN_COLORS = {
    'primary': ('#546E7A', '#455A64'),
    'success': ('#546E7A', '#455A64'),
    'warning': ('#607D8B', '#455A64'),
    'danger':  ('#37474F', '#263238'),
    'info':    ('#607D8B', '#455A64'),
    'purple':  ('#546E7A', '#455A64'),
    'indigo':  ('#546E7A', '#455A64'),
    'brown':   ('#607D8B', '#455A64'),
    'neutral': ('#607D8B', '#455A64'),
}

# Меню слева: (заголовок группы, [(пункт, команда, доступность)]).
# доступность: 'always' — всегда активен, 'grp' — только при выбранном ГРП.
MENU_STRUCTURE = [
    ("ГРП", [
        ("📋 Список ГРП", "choose_grp", "always"),
    ]),
    ("Действия с выбранным ГРП", [
        ("🔩 Оборудование и запчасти", "view_equipment", "grp"),
        ("🛠 Ремонтный журнал", "view_repairs", "always"),
        ("⚠ Информация по отказам", "view_failures", "grp"),
        ("📏 Отчёт по ГРП (Word)", "view_report", "grp"),
        ("🧮 Расчёт остаточного ресурса", "open_algorithms", "grp"),
        ("📋 Техническое диагностирование", "view_diagnostics", "grp"),
    ]),
    # Обновление файла Excel — не пункт меню: это кнопка «📤 Экспорт данных»
    # в ремонтном журнале. Файл Excel, кроме того, перезаписывается сам при
    # каждой правке замен.
    ("Справочники", [
        ("📦 Каталог оборудования", "view_catalog", "always"),
    ]),
    ("Учётная запись", [
        ("🔑 Сменить пароль", "change_password", "always"),
        ("👥 Пользователи", "manage_users", "admin"),
    ]),
]


# ------------------------------------------------------------------ форма ГРП

def _grp_passport_form(frame, values: dict = None):
    """Поля паспорта ГРП в сетке формы → {ключ: виджет}.

    Одна колонка — все поля видны при открытом левом меню.
    Подписи и порядок берутся из core.grp_passport.
    """
    values = values or {}
    fields = list(grp_passport.FORM_FIELDS)
    widgets = {}
    for row, (key, label, kind) in enumerate(fields):
        caption = tk.Label(frame, text=label + ':', font=("Arial", 10),
                           wraplength=320, justify=tk.LEFT, anchor=tk.W)
        caption.grid(row=row, column=0, sticky=tk.W, pady=4, padx=(0, 10))
        current = values.get(key, '')
        if kind == 'choice':
            widget = ttk.Combobox(frame, width=28, state='readonly',
                                  values=list(grp_passport.COATING_CHOICES))
            widget.set(current)
        elif key in ('accept_date', 'commission_date'):
            widget = DateEntry(frame, width=32)
            widget.insert(0, current)
        else:
            widget = tk.Entry(frame, width=32)
            widget.insert(0, current)
        widget.grid(row=row, column=1, sticky='ew', pady=4, padx=(0, 8))
        widgets[key] = widget
    frame.grid_columnconfigure(0, weight=0)
    frame.grid_columnconfigure(1, weight=1)
    return widgets


def _grp_passport_values(widgets) -> dict:
    """Сведения паспорта из формы: {ключ: строка} — как их принимает база."""
    result = {}
    for key, widget in widgets.items():
        result[key] = widget.get().strip()
    return result


class AutocompleteCombobox(ttk.Combobox):
    """Комбобокс с фильтрацией по мере ввода: буквы отсекают несовпадения."""

    def __init__(self, parent, values=(), *args, **kwargs):
        super().__init__(parent, *args, **kwargs)
        self.set_values(values)
        self.bind('<KeyRelease>', self._on_keyrelease)

    def set_values(self, values):
        """Заменить подсказки, сохранив полный список для фильтрации."""
        self._all_values = sorted(set(values))
        self['values'] = self._all_values

    def _on_keyrelease(self, event):
        if event.keysym in ('Up', 'Down', 'Left', 'Right', 'Escape', 'Return', 'Tab'):
            return
        text = self.get().strip()
        if not text:
            self['values'] = self._all_values
        else:
            low = text.lower()
            self['values'] = [v for v in self._all_values if low in v.lower()]


def _equipment_row_dialog(app, item=None, can_delete=False):
    """Форма одной единицы оборудования ГРП.

    Поля и их порядок задаёт core.equipment_card.FORM_FIELDS — тот же
    перечень, по которому строится таблица оборудования, поэтому ввести можно
    ровно то, что потом видно в списке.

    Возвращает {'name', 'install_date', 'removal_date'} и паспортные сведения
    (тип, изготовитель, ДУ, количество, номер по схеме, назначенный срок и
    наработки, примечание) — или None при отказе. Наименование подсказывается
    из каталога: по нему подтянутся запчасти.

    Даты снятия в форме нет: её ставит приложение при замене единицы целиком,
    и в форме она не показывается — но значение переносится без изменений,
    иначе правка паспорта отменила бы снятие с учёта.

    При can_delete в форме правки появляется кнопка удаления: отдельной
    кнопки на списке оборудования нет. Удалённая единица возвращается как
    {'deleted': True}, отмена — None.
    """
    catalog_id = app._catalog_grp_id()
    catalog_rows = app.db.get_equipment_by_grp(catalog_id) if catalog_id else []
    names = sorted({(equipment_card.value(e, 'name').strip() or (e[1] or '').strip())
                    for e in catalog_rows
                    if (equipment_card.value(e, 'name').strip() or (e[1] or '').strip())})
    if not names:
        names = sorted(set(app.db.get_all_equipment_names()))

    type_to_names = {}
    name_to_type = {}
    for e in catalog_rows:
        nm = (equipment_card.value(e, 'name').strip() or (e[1] or '').strip())
        tp = equipment_card.value(e, 'equip_type').strip() or equipment_card.infer_type(nm)
        if nm:
            name_to_type.setdefault(nm, tp)
            if tp:
                type_to_names.setdefault(tp, set()).add(nm)
    # fallback: infer from all names if catalog not tagged
    for nm in names:
        tp = name_to_type.get(nm) or equipment_card.infer_type(nm)
        if nm and tp:
            name_to_type.setdefault(nm, tp)
            type_to_names.setdefault(tp, set()).add(nm)
    type_to_names = {tp: sorted(vals) for tp, vals in type_to_names.items()}

    item = item or {}
    window = Toplevel(app.root)
    window.title("Оборудование в составе ГРП")
    window.transient(app.root)
    window.grab_set()

    tk.Label(window, text="🔩 Единица оборудования",
             font=("Arial", 12, "bold"), fg="#546E7A").pack(pady=(12, 6))

    frame = tk.Frame(window)
    frame.pack(padx=16, pady=6)

    widgets = {}
    row = 0
    for key, label, hint in equipment_card.FORM_FIELDS:
        tk.Label(frame, text=label + ':', font=("Arial", 10)).grid(
            row=row, column=0, sticky=tk.W, pady=3, padx=(0, 10))
        if key == 'name':
            widget = AutocompleteCombobox(frame, values=names, width=46)
        elif key == 'equip_type':
            widget = ttk.Combobox(frame, values=list(equipment_card.EQUIPMENT_TYPES), width=46)
        elif key == 'install_date':
            widget = DateEntry(frame, width=46)
        else:
            widget = tk.Entry(frame, width=48)
        widget.grid(row=row, column=1, sticky=tk.W, pady=3)
        widgets[key] = widget
        row += 1
        if hint:
            tk.Label(frame, text=hint, font=("Arial", 8), fg="#6c757d").grid(
                row=row, column=1, sticky=tk.W)
            row += 1

    widgets['name'].set(item.get('name') or '')
    widgets['install_date'].insert(
        0, item.get('install_date') or datetime.now().strftime('%Y-%m-%d'))
    for key, current in equipment_card.details(item).items():
        if key in widgets and current:
            if hasattr(widgets[key], 'set') and not isinstance(widgets[key], DateEntry):
                widgets[key].set(current)
            else:
                widgets[key].insert(0, current)
    if 'assigned_life' in widgets and not widgets['assigned_life'].get().strip():
        widgets['assigned_life'].insert(0, equipment_card.DEFAULT_ASSIGNED_LIFE)

    def on_type_change(*_):
        tp = widgets.get('equip_type').get().strip() if 'equip_type' in widgets else ''
        if 'name' not in widgets:
            return
        if tp:
            filtered = type_to_names.get(tp, [])
            widgets['name']['values'] = filtered
            if hasattr(widgets['name'], '_all_values'):
                widgets['name']._all_values = list(filtered)
            if widgets['name'].get().strip() and widgets['name'].get().strip() not in filtered:
                widgets['name'].set('')
        else:
            widgets['name']['values'] = names
            if hasattr(widgets['name'], '_all_values'):
                widgets['name']._all_values = list(names)

    def on_name_change(*_):
        if 'name' not in widgets or 'equip_type' not in widgets:
            return
        nm = widgets['name'].get().strip()
        tp = name_to_type.get(nm) or equipment_card.infer_type(nm)
        if tp and widgets['equip_type'].get().strip() != tp:
            widgets['equip_type'].set(tp)
            on_type_change()
            widgets['name'].set(nm)

    if 'equip_type' in widgets:
        widgets['equip_type'].bind('<<ComboboxSelected>>', on_type_change)
    if 'name' in widgets:
        widgets['name'].bind('<<ComboboxSelected>>', on_name_change)
        widgets['name'].bind('<FocusOut>', on_name_change)
    on_type_change()

    result = {}
    deleted = False

    def delete():
        nonlocal deleted
        equip_id = item.get('id')
        if not equip_id:
            return
        name = widgets['name'].get().strip() or item.get('name') or ''
        if not messagebox.askyesno(
                "Подтверждение", f"Удалить оборудование '{name}'?",
                parent=window):
            return
        app.db.delete_equipment(equip_id)
        deleted = True
        window.destroy()

    def save():
        missing = [
            label.rstrip('*')
            for key, label, _hint in equipment_card.FORM_FIELDS
            if label.endswith('*') and not widgets[key].get().strip()
        ]
        if missing:
            messagebox.showerror(
                "Ошибка", "Заполните обязательные поля:\n• " + "\n• ".join(missing),
                parent=window)
            return
        name = widgets['name'].get().strip()
        install = widgets['install_date'].get().strip()
        if parse_date(install) is None:
            messagebox.showerror("Ошибка", "Дата монтажа непонятна.\n"
                                           "Пример: 15.01.2020", parent=window)
            return
        try:
            assigned_life = equipment_card.parse_life(
                widgets['assigned_life'].get())
            assigned_hours = equipment_card.parse_hours(
                widgets['assigned_hours'].get())
        except DurationError as e:
            messagebox.showerror("Ошибка", str(e), parent=window)
            return
        # Дата снятия не спрашивается, а переносится как есть: единицу снимает
        # с учёта замена оборудования целиком, а не правка паспорта.
        result.update({'name': name, 'install_date': install,
                       'removal_date': item.get('removal_date') or None})
        result.update({
            key: widgets[key].get().strip()
            for key, _label, _hint in equipment_card.FORM_FIELDS
            if key not in ('name', 'install_date')})
        result['assigned_life'] = assigned_life
        result['assigned_hours'] = assigned_hours
        window.destroy()

    buttons = tk.Frame(window)
    buttons.pack(pady=14)
    app._btn(buttons, "💾 Сохранить", save, color='success',
             font_size=10, padx=20).pack(side=tk.LEFT, padx=10)
    app._btn(buttons, "❌ Отмена", window.destroy, color='danger',
              font_size=10, padx=20).pack(side=tk.LEFT, padx=10)
    if can_delete and item.get('id'):
        app._btn(buttons, "🗑 Удалить", delete, color='danger',
                 font_size=10, padx=20).pack(side=tk.LEFT, padx=10)
    fit_window(window, min_width=700, min_height=620)

    app.root.wait_window(window)
    if deleted:
        return {'deleted': True}
    return result or None


class EquipmentListEditor:
    """Список оборудования ГРП внутри форм «Создать ГРП» и «Редактировать ГРП».

    Строка списка — одна единица оборудования: {'id', 'name', 'install_date',
    'removal_date'} и паспортные сведения (ключи core.equipment_card).
    id равно None у ещё не сохранённой единицы; номер строки 1..n нигде не
    хранится — это место единицы в списке.
    """

    COLUMNS = ("№",) + tuple(label for _key, label, _width in
                             equipment_card.TABLE_COLUMNS)
    WIDTHS = {"№": 40}
    WIDTHS.update({label: width for _key, label, width in
                   equipment_card.TABLE_COLUMNS})

    def __init__(self, app, parent, grid_row: int):
        self.app = app
        self.items = []

        self.card = tk.LabelFrame(parent, text="Оборудование в составе ГРП",
                                  font=("Arial", 10, "bold"), padx=10, pady=8)
        self.card.grid(row=grid_row, column=0, columnspan=4, sticky="we",
                       pady=(12, 0))

        buttons = tk.Frame(self.card)
        buttons.pack(fill=tk.X, pady=(0, 4))
        app._btn(buttons, "➕ Добавить оборудование", self.add, color='success',
                 font_size=9, padx=10).pack(side=tk.LEFT, padx=4)
        app._btn(buttons, "✏ Изменить", self.edit, color='warning',
                 font_size=9, padx=10).pack(side=tk.LEFT, padx=4)
        app._btn(buttons, "🗑 Убрать", self.remove, color='danger',
                 font_size=9, padx=10).pack(side=tk.LEFT, padx=4)

        self.tree = app._scroll_table(self.card, self.COLUMNS, self.WIDTHS,
                                      height=5)
        self.tree.bind('<Double-1>', lambda e: self.edit())

        tk.Label(self.card,
                 text="💡 Отметьте оборудование, которое стоит внутри ГРП. "
                      "Запчасти подтянутся из каталога по названию "
                      "оборудования.",
                 font=("Arial", 8), fg="#6c757d", anchor=tk.W,
                 justify=tk.LEFT).pack(anchor=tk.W, pady=(4, 0))

    def load(self, items):
        """Заполнить список единицами оборудования (см. описание класса)."""
        self.items = [dict(item) for item in items]
        self._refresh()

    def values(self):
        return [dict(item) for item in self.items]

    def _refresh(self):
        for row in self.tree.get_children():
            self.tree.delete(row)
        for number, item in enumerate(self.items, start=1):
            self.tree.insert('', tk.END,
                             values=[number] + equipment_card.table_cells(item))

    def _selected_index(self):
        selected = self.tree.selection()
        if not selected:
            messagebox.showwarning("Внимание", "Выберите оборудование в списке!")
            return None
        return self.tree.index(selected[0])

    def add(self):
        item = _equipment_row_dialog(self.app)
        if item is None:
            return
        item['id'] = None
        self.items.append(item)
        self._refresh()
        self.tree.selection_set(self.tree.get_children()[-1])

    def edit(self):
        index = self._selected_index()
        if index is None:
            return
        item = _equipment_row_dialog(self.app, self.items[index])
        if item is None:
            return
        item['id'] = self.items[index]['id']
        self.items[index] = item
        self._refresh()

    def remove(self):
        index = self._selected_index()
        if index is None:
            return
        name = self.items[index]['name']
        if not messagebox.askyesno("Подтверждение",
                                   f"Убрать '{name}' из состава ГРП?"):
            return
        del self.items[index]
        self._refresh()


class GRPAppPG:
    """Главный класс приложения с PostgreSQL"""

    def __init__(self, root, db=None, current_user=None):
        self.root = root
        self.db = db if db is not None else DatabasePG(DB_CONFIG)
        self.current_user = current_user or ''
        self.doc_analyzer = DocumentaryAnalyzer(self.db)
        self.current_grp_id: Optional[int] = None
        self.current_grp_name: str = ""
        # Экраны основной области. Часть собирается один раз при запуске
        # (setup_*_tab), часть — заново при каждом открытии: форма ГРП и расчёт
        # зависят от текущего ГРП и от свежих данных базы.
        self.tabs = {}
        self._embedded = {}
        self._current_view: Optional[str] = None
        self.setup_ui()
        self.update_catalog_combo()
        self.sync_excel(silent=True)

    def _to_equipment_list(self, equipment_rows: List[tuple]) -> List[Equipment]:
        """Преобразование строк из БД в список объектов Equipment."""
        return [
            Equipment(
                name=e[1],
                install_date=e[2],
                removal_date=e[3],
                id=e[0]
            )
            for e in equipment_rows
        ]

    def _parts_aware_norm(self, equip: Equipment) -> Optional[float]:
        """Норма оборудования по заменяемым запчастям (слабое звено)."""
        return self.doc_analyzer.get_norm_for_equipment(
            equip.name,
            getattr(equip, 'id', None),
            equip.install_date if hasattr(equip, 'install_date') else None
        )

    def _btn(self, parent, text, command, color='primary', font_size=9, padx=10, **extra):
        """Единая цветная кнопка интерфейса с эффектом наведения."""
        c1, c2 = BTN_COLORS.get(color, BTN_COLORS['primary'])
        btn = tk.Button(
            parent, text=text, command=command, bg=c1, fg="white",
            font=("Arial", font_size, "bold"), padx=padx,
            bd=0, relief="flat", cursor="hand2",
            activebackground=c2, activeforeground="white", **extra
        )
        btn.bind("<Enter>", lambda e, b=btn, bg=c2: b.config(bg=bg))
        btn.bind("<Leave>", lambda e, b=btn, bg=c1: b.config(bg=bg))
        return btn

    def _scroll_table(self, parent, columns, widths, height=10, headings=None,
                      show_filter=True):
        """Таблица с вертикальным и горизонтальным ползунками.

        Нижний ползунок нужен всегда: набор граф шире окна, а без него
        правые графы просто обрезались бы. Ползунки ставятся сеткой, чтобы
        занимать только края, а не отнимать место у самой таблицы.
        `headings` — подписи граф, если они отличаются от служебных имён.
        """
        box = tk.Frame(parent)
        box.pack(fill=tk.BOTH, expand=True)

        search = None
        if show_filter:
            filter_row = tk.Frame(box)
            filter_row.pack(fill=tk.X, pady=(0, 4))
            tk.Label(filter_row, text="Фильтр:", font=("Arial", 9),
                     fg="#546E7A").pack(side=tk.LEFT, padx=(0, 6))
            search = tk.Entry(filter_row, width=28, font=("Arial", 9))
            search.pack(side=tk.LEFT, fill=tk.X, expand=True)

        inner = tk.Frame(box)
        inner.pack(fill=tk.BOTH, expand=True)
        inner.grid_rowconfigure(0, weight=1)
        inner.grid_columnconfigure(0, weight=1)

        tree = ttk.Treeview(inner, columns=columns, show="headings", height=height)
        for col in columns:
            tree.heading(col, text=(headings or {}).get(col, col))
            tree.column(col, width=widths.get(col, 100), minwidth=40)

        vsb = ttk.Scrollbar(inner, orient=tk.VERTICAL, command=tree.yview)
        hsb = ttk.Scrollbar(inner, orient=tk.HORIZONTAL, command=tree.xview)
        tree.configure(yscrollcommand=vsb.set, xscrollcommand=hsb.set)

        tree.grid(row=0, column=0, sticky="nsew")
        vsb.grid(row=0, column=1, sticky="ns")
        hsb.grid(row=1, column=0, sticky="ew")
        attach_table_filter(tree, search)
        return tree

    def setup_ui(self):
        self.root.title("🏭 Система анализа ГРП (PostgreSQL)")

        # Настройка стилей
        style = ttk.Style()
        style.configure('Header.TLabel', font=('Arial', 12, 'bold'))
        style.configure('Info.TLabel', font=('Arial', 9), foreground='#6c757d')
        style.configure('Success.TButton', font=('Arial', 10, 'bold'))

        # === Верхняя панель ===
        self.top_bar = tk.Frame(self.root, bg="#263238", height=52)
        self.top_bar.pack(side=tk.TOP, fill=tk.X)
        self.top_bar.pack_propagate(False)

        # Значок открытия меню
        self.menu_btn = tk.Button(
            self.top_bar, text="☰", font=("Arial", 16, "bold"),
            bg="#263238", fg="white", bd=0, activebackground="#455a64",
            activeforeground="white", cursor="hand2", command=self.toggle_sidebar
        )
        self.menu_btn.pack(side=tk.LEFT, padx=(14, 6), pady=6)

        # Надпись выбранного ГРП (слева сверху): белый текст, без рамки
        self.grp_badge_label = tk.Label(
            self.top_bar, text="ГРП не выбран",
            font=("Arial", 11, "bold"), bg="#263238", fg="#90a4ae"
        )
        self.grp_badge_label.pack(side=tk.LEFT, padx=(10, 0))

        # Значок справки
        self.help_btn = tk.Button(
            self.top_bar, text="❓", font=("Arial", 16, "bold"),
            bg="#263238", fg="white", bd=0, activebackground="#455a64",
            activeforeground="white", cursor="hand2", command=self.show_help
        )
        self.help_btn.pack(side=tk.RIGHT, padx=14, pady=6)

        self.user_label = tk.Label(
            self.top_bar, text=f"👤 {self.current_user or '—'}",
            font=("Arial", 10, "bold"), bg="#263238", fg="#cfd8dc"
        )
        self.user_label.pack(side=tk.RIGHT, padx=(6, 0))

        # === Основная область: серое меню слева + контент ===
        self.body = tk.Frame(self.root, bg="#eceff1")
        self.body.pack(side=tk.TOP, fill=tk.BOTH, expand=True)

        self.sidebar = tk.Frame(self.body, bg="#263238", width=250)
        self.sidebar.pack_propagate(False)
        self.sidebar.pack(side=tk.LEFT, fill=tk.Y)

        self.content = tk.Frame(self.body, bg="#ffffff")
        self.content.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        # Статусбар
        self.statusbar = tk.Label(self.root, text="Готов к работе",
                                  relief=tk.SUNKEN, anchor=tk.W, font=("Arial", 9))
        self.statusbar.pack(side=tk.BOTTOM, fill=tk.X)

        # === Представления (экраны приложения) ===
        views = [
            ("grp", "🏗️  Рабочее ГРП", self.setup_grp_tab),
            ("catalog", "📦  Каталог оборудования", self.setup_catalog_tab),
            ("repairs", "🛠️  Ремонтный журнал", self.setup_replacements_tab),
            ("failures", "⚠️  Информация по отказам", self.setup_failures_tab),
            ("diagnostics", "📋  Техническое диагностирование",
             self.setup_diagnostics_tab),
        ]

        for key, _title, builder in views:
            frame = ttk.Frame(self.content)
            setattr(self, f"{key}_tab", frame)
            self.tabs[key] = frame
            builder()

        self._build_menu()

        # Стартовый экран — список ГРП: отсюда выбирают или создают объект.
        self.choose_grp()

        # Окно по содержимому, но не больше экрана
        self.root.after(60, lambda: resize_root(self.root, min_width=1100, min_height=700))

    def _build_menu(self):
        """Сборка серого меню слева из MENU_STRUCTURE."""
        self.menu_buttons = {}
        for section, items in MENU_STRUCTURE:
            tk.Label(
                self.sidebar, text=section.upper(),
                font=("Arial", 8, "bold"), bg="#263238", fg="#90a4ae",
                anchor=tk.W, padx=8
            ).pack(fill=tk.X, padx=10, pady=(12, 3))

            for label, cmd, scope in items:
                btn = tk.Button(
                    self.sidebar, text=label, font=("Arial", 10),
                    bg="#37474f", fg="#eceff1", bd=0, anchor=tk.W,
                    padx=16, pady=7, cursor="hand2",
                    activebackground="#546e7a", activeforeground="white",
                    command=lambda c=cmd: self._dispatch(c)
                )
                btn.bind("<Enter>", lambda e, b=btn: b.config(bg="#546e7a"))
                btn.bind("<Leave>", lambda e, b=btn: b.config(bg="#37474f" if b["state"] != "disabled" else "#37474f"))
                btn.pack(fill=tk.X, padx=4, pady=1)
                self.menu_buttons[cmd] = (btn, scope)

        self._set_menu_grp_state(False)

    def _dispatch(self, cmd: str):
        handler = getattr(self, cmd, None)
        if handler:
            handler()

    def _set_menu_grp_state(self, enabled: bool):
        """Включает пункты по выбранному ГРП и правам текущего пользователя."""
        for cmd, (btn, scope) in self.menu_buttons.items():
            if scope == 'grp':
                btn.config(state="normal" if enabled else "disabled")
            elif scope == 'admin':
                allowed = self.current_user == 'admin'
                btn.config(state="normal" if allowed else "disabled")

    def change_password(self):
        """Сменить пароль текущего пользователя."""
        if PasswordDialog.show(self.root, self.db, self.current_user):
            self.statusbar.config(text="Пароль изменён")

    def manage_users(self):
        """Управление учётными записями (доступно администратору)."""
        if self.current_user != 'admin':
            messagebox.showwarning(
                "Недостаточно прав", "Управление пользователями доступно "
                "только администратору.", parent=self.root)
            return
        UsersDialog.show(self.root, self.db, self.current_user)

    def toggle_sidebar(self):
        """Открыть/закрыть серое меню.

        Меню всегда возвращается СЛЕВА: pack() размещает виджет после уже
        упакованных, поэтому без before=self.content повторное открытие
        уводило панель вправо от контента.
        """
        if self.sidebar.winfo_manager():
            self.sidebar.pack_forget()
            return
        try:
            self.sidebar.pack(side=tk.LEFT, fill=tk.Y, before=self.content)
        except tk.TclError:
            self.sidebar.pack(side=tk.LEFT, fill=tk.Y)

    def show_view(self, key: str):
        """Переключение представления в основной области."""
        if key != self._current_view:
            # Уходя с экрана, отпускаем то, что было в него встроено: расчёт
            # держит свою тему ttk, и без возврата она осталась бы на всём окне.
            self._release_view(self._current_view)
        for _k, frame in self.tabs.items():
            frame.pack_forget()
        frame = self.tabs.get(key)
        if frame is not None:
            frame.pack(fill=tk.BOTH, expand=True)
        self._current_view = key
        self._grow_for_view()

    def _grow_for_view(self):
        """Подрастить окно, если экран в него не влезает.

        Расчёт раньше открывался отдельным окном по содержимому; в главном окне
        то же место даёт подросшее окно — обрезать таблицы хуже, чем занять
        почти весь экран. Окно только растёт: при возврате на низкий экран оно
        не сжимается и не дёргается.
        """
        try:
            self.root.update_idletasks()
            need = self.content.winfo_reqheight()
            have = self.content.winfo_height()
            if need <= have:
                return
            height = min(self.root.winfo_height() + (need - have),
                         int(self.root.winfo_screenheight() * 0.96))
            if height > self.root.winfo_height():
                self.root.geometry(f"{self.root.winfo_width()}x{height}")
        except tk.TclError:
            # Окно уже закрывается — подгонять нечего.
            pass

    def _release_view(self, key: Optional[str]):
        """Отпустить встроенный экран: вернуть тему ttk, снять обработчики."""
        view = self._embedded.pop(key, None)
        if view is None:
            return
        close = getattr(view, 'close', None)
        if close is not None:
            close()

    def _dynamic_view(self, key: str, builder, scroll: bool = False):
        """Экран, который собирается заново при каждом открытии.

        Формы ГРП, отчёт и расчёт зависят от текущего ГРП и от
        свежих данных базы, поэтому построенными с запуска они не держатся.
        builder может вернуть объект с методом close() — его вызовут, когда
        пользователь уйдёт с экрана.

        `scroll=True` для экранов выше окна: содержимое кладётся в листаемую
        панель. Экранам, которые растягиваются (таблицы, расчёт), прокрутка
        не нужна — она отняла бы у них растяжение.
        """
        self._release_view(key)
        frame = self.tabs.get(key)
        if frame is None:
            # tk.Frame, а не ttk: экран расчёта перекрашивает контейнер под себя.
            frame = tk.Frame(self.content, bg="#ffffff")
            self.tabs[key] = frame
        for child in frame.winfo_children():
            child.destroy()
        holder = frame
        if scroll:
            pane = Pane(frame, bg="#ffffff")
            pane.pack(fill=tk.BOTH, expand=True)
            holder = pane.body
        view = builder(holder)
        if view is not None:
            self._embedded[key] = view
        return frame

    # === Состояние выбранного ГРП ===

    def set_current_grp(self, grp_id: int):
        """Выбрать ГРП: обновляет бейдж, включает пункты меню, загружает таблицу."""
        grp = self.db.get_grp_by_id(grp_id)
        if not grp:
            return
        self.current_grp_id = grp[0]
        self.current_grp_name = grp[1]
        self.grp_badge_label.config(text=self.current_grp_name, fg="#ffffff")
        self._set_menu_grp_state(True)
        self.show_view("grp")
        self.load_home()
        self.statusbar.config(text=f"Выбран ГРП: {self.current_grp_name} (ID={self.current_grp_id})")

    def clear_current_grp(self):
        """Сбросить выбор ГРП: меню гаснет, таблица очищается."""
        self.current_grp_id = None
        self.current_grp_name = ""
        self.grp_badge_label.config(text="ГРП не выбран", fg="#90a4ae")
        self._set_menu_grp_state(False)
        self.info_name_label.config(text="ГРП не выбран", fg="#90a4ae")
        self.load_home()

    def _current_grp(self) -> Optional[tuple]:
        """(id, name) текущего ГРП или None, если не выбран."""
        if self.current_grp_id is None:
            messagebox.showwarning("Внимание", "Сначала выберите ГРП в меню «☰» → «Список ГРП»!")
            return None
        return (self.current_grp_id, self.current_grp_name)

    def _grp_rows(self) -> list:
        """Рабочие ГРП: каталог оборудования — служебный, в список не входит."""
        return [g for g in self.db.get_all_grp()
                if not self._is_catalog_grp_name(g[1])]

    def _build_grp_list(self, frame, action: str = 'manage'):
        """Список ГРП: выбор текущего, создание, редактирование и удаление."""
        card = tk.LabelFrame(frame, text="Список ГРП", font=("Arial", 10, "bold"),
                             padx=12, pady=10)
        card.pack(fill=tk.BOTH, expand=True, padx=12, pady=12)

        tk.Label(card, text="Двойной клик по строке — открыть ГРП как текущий.",
                 font=("Arial", 9), fg="#6c757d").pack(anchor=tk.W)

        buttons = tk.Frame(card)
        buttons.pack(fill=tk.X, pady=(6, 0))

        table_frame = tk.Frame(card)
        table_frame.pack(fill=tk.BOTH, expand=True, pady=6)

        columns = ("ID", "Тип объекта", "Линии редуц.",
                   "Оборудование", "Рем. журнал")
        widths = {"ID": 50, "Тип объекта": 250, "Линии редуц.": 90,
                  "Оборудование": 100, "Рем. журнал": 90}
        tree = self._scroll_table(table_frame, columns, widths)

        def fill():
            tree.delete(*tree.get_children())
            for g in self._grp_rows():
                tree.insert('', tk.END, values=(
                    g[0], g[1], g[2],
                    len(self.db.get_equipment_by_grp(g[0])),
                    self.db.count_replacements_by_grp(g[0]),
                ))
            if not tree.get_children():
                self.statusbar.config(text="Список ГРП пуст — нажмите «Создать»")

        def selected_grp() -> Optional[tuple]:
            sel = tree.selection()
            if not sel:
                messagebox.showwarning("Внимание", "Выберите ГРП из списка!")
                return None
            return self.db.get_grp_by_id(int(tree.item(sel[0])['values'][0]))

        def pick():
            grp = selected_grp()
            if grp is not None:
                self.set_current_grp(grp[0])

        def edit():
            grp = selected_grp()
            if grp is not None:
                self._open_edit_grp(grp[0])

        def remove():
            grp = selected_grp()
            if grp is None:
                return
            if self._is_catalog_grp_name(grp[1]):
                messagebox.showwarning(
                    "Внимание",
                    "Каталог оборудования — служебный справочник, "
                    "удалить его нельзя.")
                return
            if not messagebox.askyesno(
                    "Подтверждение",
                    f"Удалить ГРП '{grp[1]}' (ID={grp[0]})?\n"
                    f"Оборудование и история диагностик будут удалены!"):
                return
            try:
                self.db.delete_grp(grp[0])
            except Exception as e:
                messagebox.showerror("Ошибка", f"Не удалось удалить ГРП:\n{e}")
                return
            if grp[0] == self.current_grp_id:
                self.clear_current_grp()
            self.statusbar.config(text=f"ГРП '{grp[1]}' удалён")
            fill()

        tree.bind('<Double-1>', lambda e: pick())
        self._btn(buttons, "➕ Создать", self.add_grp, color='success',
                  font_size=10, padx=14).pack(side=tk.LEFT, padx=(0, 6))
        self._btn(buttons, "✏ Редактировать", edit, color='warning',
                  font_size=10, padx=14).pack(side=tk.LEFT, padx=6)
        self._btn(buttons, "🗑 Удалить", remove, color='danger',
                  font_size=10, padx=14).pack(side=tk.LEFT, padx=6)
        self._btn(buttons, "🗂 Выбрать", pick, color='primary',
                  font_size=10, padx=14).pack(side=tk.LEFT, padx=6)
        fill()

    def choose_grp(self):
        """Экран «Список ГРП»."""
        self._dynamic_view('grp_list', self._build_grp_list)
        self.show_view('grp_list')
        self.statusbar.config(text="Список ГРП")

    def _open_edit_grp(self, grp_id: int):
        """Открыть форму редактирования выбранного из списка ГРП."""
        grp_data = self.db.get_grp_by_id(grp_id)
        if not grp_data:
            messagebox.showerror("Ошибка", f"ГРП #{grp_id} не найден в базе")
            return
        self._dynamic_view('grp_edit',
                           lambda frame: self._build_grp_form(frame, grp_data),
                           scroll=True)
        self.show_view('grp_edit')
        self.statusbar.config(text=f"Редактирование ГРП «{grp_data[1]}»")

    def show_help(self):
        """Справка для новых пользователей."""
        messagebox.showinfo(
            "❓ Справка",
            "Быстрый старт:\n\n"
             "1. Меню «☰» слева. Откройте «📋 Список ГРП».\n"
             "   Там можно создать, отредактировать, удалить и выбрать ГРП.\n"

            "2. Выбранный ГРП показывается вверху слева.\n"
            "3. Каждый пункт меню открывает свой экран в этом же окне.\n"
            "   Все действия применяются к выбранному ГРП: оборудование\n"
            "   и запчасти, замены, расчёт остаточного ресурса, отчёт.\n"
            "4. «Справочники» — каталог моделей оборудования: из него\n"
            "   подтягиваются запчасти. Тип и срок модели задаются кнопкой\n"
            "   «✏ Редактировать» в каталоге.\n"
            "5. Ремонтный журнал автоматически пишется в файл «Замены.xlsx»;\n"
            "   пересобрать его вручную — кнопка «📤 Экспорт данных» на экране «Ремонтный журнал»."
        )

    def setup_grp_tab(self):
        """Рабочий экран: карточка информации, оборудование и его запчасти в одном окне."""
        self.info_card = tk.LabelFrame(self.grp_tab, text="Информация о ГРП",
                                       font=("Arial", 10, "bold"), padx=12, pady=10)
        self.info_card.pack(fill=tk.X, padx=12, pady=(12, 6))

        self.info_name_label = tk.Label(
            self.info_card, text="ГРП не выбран",
            font=("Arial", 15, "bold"), fg="#90a4ae", anchor=tk.W
        )
        self.info_name_label.pack(anchor=tk.W)

        self.info_label = tk.Label(
            self.info_card,
            text="",
            font=("Arial", 10), fg="#6c757d", justify=tk.LEFT, anchor=tk.W, wraplength=1050
        )
        self.info_label.pack(anchor=tk.W, pady=(4, 0))

        # === Оборудование текущего ГРП ===
        equip_card = tk.LabelFrame(self.grp_tab, text="Оборудование",
                                   font=("Arial", 10, "bold"), padx=12, pady=8)
        equip_card.pack(fill=tk.X, padx=12, pady=(0, 6))

        equip_buttons = tk.Frame(equip_card)
        equip_buttons.pack(fill=tk.X, pady=(0, 4))
        self._btn(equip_buttons, "➕ Добавить оборудование", self._add_equipment_to_grp, color='success', font_size=9, padx=10).pack(side=tk.LEFT, padx=4)
        self._btn(equip_buttons, "✏ Редактировать", self._edit_selected_equipment, color='warning', font_size=9, padx=10).pack(side=tk.LEFT, padx=4)

        # Фильтр работает по загруженному списку оборудования: база не
        # опрашивается, таблица перестраивается сразу при вводе.
        filter_frame = tk.Frame(equip_card)
        filter_frame.pack(fill=tk.X, pady=(0, 4))
        tk.Label(filter_frame, text="Тип:", font=("Arial", 9)).pack(side=tk.LEFT)
        self.equip_type_var = tk.StringVar(value=ALL_EQUIPMENT_TYPES)
        self.equip_type_combo = ttk.Combobox(
            filter_frame, textvariable=self.equip_type_var, state='readonly',
            width=18, values=[ALL_EQUIPMENT_TYPES])
        self.equip_type_combo.pack(side=tk.LEFT, padx=(5, 10))
        self.equip_type_combo.bind('<<ComboboxSelected>>',
                                   lambda _e: self._refresh_equipment_tree())
        tk.Label(filter_frame, text="Поиск по названию:", font=("Arial", 9)).pack(side=tk.LEFT)
        self.equip_filter_var = tk.StringVar()
        self.equip_filter_var.trace_add('write', lambda *_: self._refresh_equipment_tree())
        tk.Entry(filter_frame, textvariable=self.equip_filter_var, width=26).pack(side=tk.LEFT, padx=6)
        tk.Label(filter_frame, text="№ по схеме:", font=("Arial", 9)).pack(side=tk.LEFT)
        self.equip_scheme_var = tk.StringVar()
        self.equip_scheme_var.trace_add('write', lambda *_: self._refresh_equipment_tree())
        tk.Entry(filter_frame, textvariable=self.equip_scheme_var, width=10).pack(side=tk.LEFT, padx=6)
        self._btn(filter_frame, "✖ Сбросить фильтр", self._reset_equipment_filter,
                  color='neutral', font_size=9, padx=8).pack(side=tk.LEFT)

        date_filter_frame = tk.Frame(equip_card)
        date_filter_frame.pack(fill=tk.X, pady=(0, 4))
        tk.Label(date_filter_frame, text="Дата монтажа с:", font=("Arial", 9)).pack(side=tk.LEFT)
        self.equip_date_from_var = tk.StringVar()
        self.equip_date_from = DateEntry(date_filter_frame, width=12,
                                         textvariable=self.equip_date_from_var)
        self.equip_date_from.pack(side=tk.LEFT, padx=(5, 8))
        tk.Label(date_filter_frame, text="по:", font=("Arial", 9)).pack(side=tk.LEFT)
        self.equip_date_to_var = tk.StringVar()
        self.equip_date_to = DateEntry(date_filter_frame, width=12,
                                       textvariable=self.equip_date_to_var)
        self.equip_date_to.pack(side=tk.LEFT, padx=(5, 4))
        tk.Label(date_filter_frame, text="(ДД.ММ.ГГГГ)", fg="#6c757d",
                 font=("Arial", 8)).pack(side=tk.LEFT)
        for var in (self.equip_date_from_var, self.equip_date_to_var):
            var.trace_add('write', lambda *_: self._refresh_equipment_tree())
        self._all_equipment_rows = []

        # Графы — паспортные сведения единицы (core.equipment_card): первой
        # идёт «№», то есть место единицы в списке. Идентификатор записи
        # пользователю не показывается — он хранится в iid строки.
        columns = ("№",) + tuple(label for _key, label, _width
                                 in equipment_card.TABLE_COLUMNS)
        widths = {"№": 45}
        widths.update({label: width for _key, label, width
                       in equipment_card.TABLE_COLUMNS})
        self.home_tree = self._scroll_table(equip_card, columns, widths, height=7)

        # === Запчасти выбранного оборудования ===
        self.parts_card = tk.LabelFrame(self.grp_tab, text="🔩 Запчасти выбранного оборудования",
                                        font=("Arial", 10, "bold"), padx=12, pady=8)
        self.parts_card.pack(fill=tk.BOTH, expand=True, padx=12, pady=(0, 6))

        parts_toolbar = tk.Frame(self.parts_card)
        parts_toolbar.pack(fill=tk.X, pady=(0, 4))
        self._btn(parts_toolbar, "➕ Добавить запчасть", self._add_part_to_selected,
                  color='success', font_size=9, padx=10).pack(side=tk.LEFT, padx=4)
        self._btn(parts_toolbar, "🕒 Срок службы запчасти",
                  self._edit_selected_part_norm, color='warning',
                  font_size=9, padx=10).pack(side=tk.LEFT, padx=4)
        self._btn(parts_toolbar, "🗑 Удалить", self._remove_selected_part,
                  color='danger', font_size=9, padx=10).pack(side=tk.LEFT, padx=4)

        parts_frame = tk.Frame(self.parts_card)
        parts_frame.pack(fill=tk.BOTH, expand=True)

        pcolumns = ("№", "Запчасть", "Замен.", "Дата последней замены")
        pwidths = {"№": 45, "Запчасть": 320, "Замен.": 55,
                   "Дата последней замены": 160}
        self.parts_tree = self._scroll_table(parts_frame, pcolumns, pwidths,
                                              height=7)


        self.home_tree.bind('<<TreeviewSelect>>', self._on_home_select)
        self.home_tree.bind('<Double-1>', lambda e: self._select_equipment_parts())

    def _current_selected_equip(self):
        """Выбранное в главной таблице оборудование: (id, name, install) или None.

        Идентификатор берётся из iid строки: в графах таблицы его нет —
        первой графой идёт номер строки 1..n.
        """
        sel = self.home_tree.selection()
        if not sel:
            return None
        values = self.home_tree.item(sel[0])['values']
        install = values[equipment_card.table_index('install_date')]
        return (int(sel[0]), values[1], install)

    def _select_equipment_parts(self):
        """Показать запчасти выбранного оборудования в нижней панели."""
        ctx = self._current_selected_equip()
        if ctx is None:
            return
        self._refresh_parts_panel(ctx[0], ctx[1], ctx[2])

    def _refresh_parts_panel(self, equip_id: int, equip_name: str, equip_install: Optional[str]):
        """Заполнение нижней панели запчастями выбранного оборудования."""
        for row in self.parts_tree.get_children():
            self.parts_tree.delete(row)

        parts = self.db.get_equipment_parts_full(equip_id)
        install_txt = equip_install or "—"
        self.parts_card.config(text=f"🔩 Запчасти: {equip_name}  (срок от даты установки: {install_txt})")

        number = 0
        for ep in parts:
            if ep[5]:  # снятая запись (история замены) — в составе не показываем
                continue
            number += 1
            zam = "✓" if ep[7] else "—"
            # Срок запчасти считается от даты её установки, а если она не задана —
            # от даты установки оборудования.
            inst_date = ep[4] or equip_install
            # Идентификатор записи — в iid строки: в графах его нет, первой
            # графой идёт номер строки.
            self.parts_tree.insert('', tk.END, iid=str(ep[0]), values=(
                number, ep[2], zam, inst_date or "—"))

    def _selected_part_row(self):
        """Строка выбранной запчасти из нижней панели: (ep_id, name) или None."""
        sel = self.parts_tree.selection()
        if not sel:
            messagebox.showwarning("Внимание", "Сначала выберите запчасть в списке!")
            return None
        values = self.parts_tree.item(sel[0])['values']
        return (int(sel[0]), values[1])

    def _add_part_to_selected(self):
        ctx = self._current_selected_equip()
        if ctx is None:
            messagebox.showwarning("Внимание", "Сначала выберите оборудование в таблице!")
            return
        equip_id, _equip_name, equip_install = ctx
        self._add_equipment_part_dialog(equip_id, equip_install)

    def _add_equipment_part_dialog(self, equip_id: int, equip_install: Optional[str]):
        """Диалог добавления запчасти в состав выбранного оборудования.

        Даты снятия в форме нет: добавляемая запчасть стоит в оборудовании,
        а снятие ставит замена (или кнопка «Даты» в списке запчастей) — при
        добавлении спрашивать её не о чем.
        """
        all_parts = self.db.get_all_parts()
        if not all_parts:
            messagebox.showwarning("Внимание", "Справочник запчастей пуст. Добавьте запчасти через импорт PDF-альбома или вручную.")
            return

        add_window = Toplevel(self.root)
        add_window.title("Добавить запчасть")
        add_window.transient(self.root)
        add_window.grab_set()

        tk.Label(add_window, text="➕ Добавление запчасти в состав",
                 font=("Arial", 12, "bold")).pack(pady=10)

        frame = tk.Frame(add_window)
        frame.pack(pady=8)

        tk.Label(frame, text="Запчасть:", font=("Arial", 10)).grid(row=0, column=0, sticky=tk.W, pady=5)
        part_combo = ttk.Combobox(frame, width=42,
                                  values=[f"{p[0]} - {p[1]} ({p[2]} лет){(' — зам.)' if p[3] else '')}" for p in all_parts])
        part_combo.grid(row=0, column=1, pady=5)

        tk.Label(frame, text="Дата установки:", font=("Arial", 10)).grid(row=1, column=0, sticky=tk.W, pady=5)
        p_install = DateEntry(frame, width=25)
        p_install.grid(row=1, column=1, sticky=tk.W, pady=5)
        tk.Label(frame, text="пусто = как у оборудования", font=("Arial", 8), fg="#6c757d").grid(row=2, column=1, sticky=tk.W)

        def do_add():
            selection = part_combo.get()
            if not selection:
                messagebox.showwarning("Внимание", "Выберите запчасть!")
                return
            part_id = int(selection.split(" - ")[0])
            self.db.add_equipment_part(
                equip_id, part_id,
                p_install.get().strip() or None,
                None
            )
            add_window.destroy()
            ctx = self._current_selected_equip()
            if ctx:
                self._refresh_parts_panel(ctx[0], ctx[1], ctx[2])

        btn_frame = tk.Frame(add_window)
        btn_frame.pack(pady=12)
        self._btn(btn_frame, "💾 Добавить", do_add, color='success', font_size=10, padx=15).pack(side=tk.LEFT, padx=8)
        self._btn(btn_frame, "❌ Отмена", add_window.destroy, color='danger', font_size=10, padx=15).pack(side=tk.LEFT, padx=8)
        fit_window(add_window, min_width=560, min_height=240)

    def _edit_selected_part_dates(self):
        ctx = self._current_selected_equip()
        if ctx is None:
            messagebox.showwarning("Внимание", "Сначала выберите оборудование в таблице!")
            return
        equip_id, _equip_name, equip_install = ctx
        sel = self._selected_part_row()
        if sel is None:
            return
        ep_id, name = sel
        ep_data = next((ep for ep in self.db.get_equipment_parts_full(equip_id) if ep[0] == ep_id), None)
        if not ep_data:
            return
        self._edit_part_dates_dialog(equip_id, ep_id, name, equip_install, ep_data)

    def _edit_part_dates_dialog(self, equip_id: int, ep_id: int, name: str,
                                equip_install: Optional[str], ep_data: tuple):
        """Диалог изменения даты установки (замены) запчасти.

        Даты снятия в форме нет: снятие ставит замена — и запчастью, и
        единицей оборудования целиком. Значение при этом переносится как
        есть (removal_date записи): иначе правка даты установки отменила бы
        снятие с учёта.
        """
        default_install = equip_install if not ep_data[4] else ep_data[4]
        removal_date = ep_data[5]

        edit_window = Toplevel(self.root)
        edit_window.title("Изменить дату установки запчасти")
        edit_window.transient(self.root)
        edit_window.grab_set()

        tk.Label(edit_window, text=f"✏ Дата установки: {name}",
                 font=("Arial", 12, "bold")).pack(pady=10)

        frame = tk.Frame(edit_window)
        frame.pack(pady=8)

        install_entry = DateEntry(frame, width=25)
        install_entry.insert(0, default_install or "")

        tk.Label(frame, text="Дата установки:", font=("Arial", 10)).grid(row=0, column=0, sticky=tk.W, pady=5)
        install_entry.grid(row=0, column=1, sticky=tk.W, pady=5)
        tk.Label(frame, text="пусто = как у оборудования", font=("Arial", 8),
                 fg="#6c757d").grid(row=1, column=1, sticky=tk.W)

        def save():
            self.db.update_equipment_part(
                ep_id,
                install_entry.get().strip() or None,
                removal_date
            )
            edit_window.destroy()
            ctx = self._current_selected_equip()
            if ctx:
                self._refresh_parts_panel(ctx[0], ctx[1], ctx[2])

        btn_frame = tk.Frame(edit_window)
        btn_frame.pack(pady=12)
        self._btn(btn_frame, "💾 Сохранить", save, color='success', font_size=10, padx=15).pack(side=tk.LEFT, padx=8)
        self._btn(btn_frame, "❌ Отмена", edit_window.destroy, color='danger', font_size=10, padx=15).pack(side=tk.LEFT, padx=8)
        fit_window(edit_window, min_width=480, min_height=220)

    def _edit_selected_part_norm(self):
        ctx = self._current_selected_equip()
        if ctx is None:
            messagebox.showwarning("Внимание", "Сначала выберите оборудование в таблице!")
            return
        equip_id, _equip_name, _install = ctx
        sel = self._selected_part_row()
        if sel is None:
            return
        ep_id, name = sel
        ep_data = next((ep for ep in self.db.get_equipment_parts_full(equip_id) if ep[0] == ep_id), None)
        if not ep_data:
            return
        self._edit_part_norm_dialog(ep_data)

    def _edit_part_norm_dialog(self, ep_data: tuple):
        """Диалог изменения нормы (срока службы) запчасти."""
        norm_window = Toplevel(self.root)
        norm_window.title("Срок службы запчасти")
        norm_window.transient(self.root)
        norm_window.grab_set()

        tk.Label(norm_window, text=f"✏ Срок службы запчасти: {ep_data[2]}",
                 font=("Arial", 12, "bold")).pack(pady=10)

        frame = tk.Frame(norm_window)
        frame.pack(pady=8)

        tk.Label(frame, text="Срок службы:", font=("Arial", 10)).grid(row=0, column=0, sticky=tk.W, pady=5)
        years_entry = tk.Entry(frame, width=16)
        years_entry.insert(0, years_to_text(ep_data[3]))
        years_entry.grid(row=0, column=1, sticky=tk.W, pady=5)
        tk.Label(frame, text="например: 7 лет 4 мес или 7,3",
                 font=("Arial", 8), fg="#6c757d").grid(row=1, column=1, sticky=tk.W)

        def save_norm():
            try:
                years = parse_years_strict(years_entry.get(), "срок службы")
                if years <= 0:
                    raise DurationError("Срок службы должен быть больше нуля.")
                self.db.update_part(ep_data[1], ep_data[2], years)
                norm_window.destroy()
                ctx = self._current_selected_equip()
                if ctx:
                    self._refresh_parts_panel(ctx[0], ctx[1], ctx[2])
                self.statusbar.config(
                    text=f"Норма '{ep_data[2]}' = {years_to_text(years)}")
            except DurationError as e:
                messagebox.showerror("Ошибка", str(e))

        btn_frame = tk.Frame(norm_window)
        btn_frame.pack(pady=12)
        self._btn(btn_frame, "💾 Сохранить", save_norm, color='success', font_size=10, padx=15).pack(side=tk.LEFT, padx=8)
        self._btn(btn_frame, "❌ Отмена", norm_window.destroy, color='danger', font_size=10, padx=15).pack(side=tk.LEFT, padx=8)
        fit_window(norm_window, min_width=480, min_height=250)

    def _toggle_selected_part_replaceable(self):
        ctx = self._current_selected_equip()
        if ctx is None:
            messagebox.showwarning("Внимание", "Сначала выберите оборудование в таблице!")
            return
        equip_id, _equip_name, _install = ctx
        sel = self._selected_part_row()
        if sel is None:
            return
        ep_id, name = sel
        ep_data = next((ep for ep in self.db.get_equipment_parts_full(equip_id) if ep[0] == ep_id), None)
        if not ep_data:
            return
        flag = not bool(ep_data[7])
        self.db.update_part_replaceable(ep_data[1], flag)
        self._refresh_parts_panel(equip_id, ctx[1], ctx[2])
        mark = (f'заменяемая ({part_norm(flag):g} лет)' if flag
                else f'не заменяемая ({part_norm(flag):g} лет)')
        self.statusbar.config(text=f"Запчасть '{ep_data[2]}' — {mark}")

    def _remove_selected_part(self):
        ctx = self._current_selected_equip()
        if ctx is None:
            messagebox.showwarning("Внимание", "Сначала выберите оборудование в таблице!")
            return
        equip_id, equip_name, equip_install = ctx
        sel = self._selected_part_row()
        if sel is None:
            return
        ep_id, name = sel
        if messagebox.askyesno("Подтверждение", f"Удалить '{name}' из состава оборудования?"):
            self.db.remove_equipment_part(ep_id)
            self._refresh_parts_panel(equip_id, equip_name, equip_install)

    def _add_equipment_to_grp(self):
        """Добавить единицу оборудования прямо на рабочем экране.

        Паспортные сведения вводятся той же формой, что и в составе ГРП, —
        второй формы с другим набором полей не заводится. Запчасти, как и при
        создании ГРП, подтягиваются из каталога по наименованию.
        """
        if self._current_grp() is None:
            return
        item = _equipment_row_dialog(self)
        if item is None:
            return
        name = item['name']
        equip_id = self.db.add_equipment(
            self.current_grp_id, name, item['install_date'],
            item.get('removal_date') or None,
            details=equipment_card.details(item))
        linked = self._auto_link_parts_from_catalog(equip_id, name)
        self.load_home()
        self.statusbar.config(
            text=f"Оборудование '{name}' добавлено "
                 f"(запчастей из каталога: {linked})")

    def _edit_selected_equipment(self):
        """Изменить единицу оборудования, выбранную в таблице."""
        ctx = self._current_selected_equip()
        if ctx is None:
            messagebox.showwarning("Внимание", "Выберите оборудование для правки!")
            return
        equip_id, equip_name, _install = ctx
        row = next((e for e in self.db.get_equipment_by_grp(self.current_grp_id)
                    if e[0] == equip_id), None)
        if row is None:
            return
        item = _equipment_row_dialog(self, equipment_card.form_item(row),
                                     can_delete=True)
        if item is None:
            return
        if item.get('deleted'):
            self.load_home()
            self.statusbar.config(text=f"Оборудование '{equip_name}' удалено")
            return
        self.db.update_equipment(
            equip_id, item['name'], item['install_date'],
            item.get('removal_date') or None,
            details=equipment_card.details(item))
        row = self._reload_equipment_keeping(equip_id)
        if row is not None:
            self._refresh_parts_panel(equip_id, row[1], row[2])
        self.statusbar.config(text=f"Оборудование '{equip_name}' изменено")

    def _check_selected_norm(self):
        ctx = self._current_selected_equip()
        if ctx is None:
            messagebox.showwarning("Внимание", "Выберите оборудование!")
            return
        equip_id, equip_name, install_date = ctx
        remaining = self.doc_analyzer.get_remaining_life(equip_id, install_date)
        if remaining is not None:
            if remaining < 0:
                status = "❌ СРОК ИСТЁК, требуется замена!"
                note = f"⚠️ Просрочено на {years_to_text(-remaining)}"
            elif remaining < 1:
                status = "⚠️ Требует внимания"
                note = f"⏰ Осталось {years_to_text(remaining)}"
            else:
                status = "✅ В пределах срока"
                note = f"⏰ Остаток {years_to_text(remaining)}"
            messagebox.showinfo("Проверка срока",
                                f"📌 Оборудование: {equip_name}\n"
                                f"📅 Установлено: {install_date}\n"
                                f"🔧 Срок определяется по запчастям\n"
                                f"📆 Мин. остаток среди запчастей: {years_to_text(remaining)}\n"
                                f"📊 Статус: {status}\n({note})")
        else:
            messagebox.showwarning("Нет запчастей", f"Для '{equip_name}' нет запчастей.\n"
                                                    f"Срока у оборудования нет.\n"
                                                    f"Внесите оборудование (запчасти), чтобы появился срок.")

    def _on_home_select(self, event):
        ctx = self._current_selected_equip()
        if ctx is None:
            return
        row = self.home_tree.index(self.home_tree.selection()[0]) + 1
        self.statusbar.config(text=f"Оборудование №{row}: {ctx[1]}")
        self._refresh_parts_panel(ctx[0], ctx[1], ctx[2])

    def load_home(self):
        """Обновление рабочего экрана для текущего ГРП (таблица пуста, если ГРП не выбран)."""
        for row in self.home_tree.get_children():
            self.home_tree.delete(row)
        for row in self.parts_tree.get_children():
            self.parts_tree.delete(row)

        if self.current_grp_id is None:
            self.info_name_label.config(text="ГРП не выбран", fg="#90a4ae")
            self.info_label.config(text="")
            self.parts_card.config(text="🔩 Запчасти выбранного оборудования")
            self._all_equipment_rows = []
            self._home_grp = None
            self._refresh_equipment_types()
            return

        grp = self.db.get_grp_by_id(self.current_grp_id)
        if not grp:
            return

        equipment = self.db.get_equipment_by_grp(grp[0])
        repl_count = self.db.count_replacements_by_grp(grp[0])

        self.info_name_label.config(text=grp[1], fg="#37474F")
        self._home_grp = grp
        self._home_replacements = repl_count

        self._all_equipment_rows = list(equipment)
        self._refresh_equipment_types()
        self._refresh_equipment_tree()

        self.parts_card.config(text="🔩 Запчасти выбранного оборудования")

    def _home_info_text(self, shown=None):
        grp = getattr(self, '_home_grp', None)
        if not grp:
            return ""
        passport = grp_passport.values(grp)
        total = len(getattr(self, '_all_equipment_rows', []))
        count = (f"Оборудование: {total} шт." if shown is None or shown == total
                 else f"Оборудование: {shown} из {total} шт. (фильтр)")
        return (
            f"Линии: {grp[2]}   |   {count}   |   "
            f"Ремонтный журнал: {getattr(self, '_home_replacements', 0)}\n"
            f"Адрес: {passport.get('address') or '—'}   |   "
            f"Рег. №: {passport.get('reg_number') or '—'}"
        )

    def _refresh_equipment_types(self):
        """Типы в фильтре — из оборудования текущего ГРП."""
        if not hasattr(self, 'equip_type_combo'):
            return
        types = sorted({equipment_card.value(e, 'equip_type')
                        or equipment_card.infer_type(
                            equipment_card.value(e, 'name'))
                        for e in self._all_equipment_rows} - {''})
        values = [ALL_EQUIPMENT_TYPES] + types
        self.equip_type_combo.config(values=values)
        if self.equip_type_var.get() not in values:
            self.equip_type_var.set(ALL_EQUIPMENT_TYPES)

    def _refresh_equipment_tree(self):
        """Перерисовать таблицу оборудования под текущие фильтры."""
        if not hasattr(self, 'home_tree'):
            return
        for row in self.home_tree.get_children():
            self.home_tree.delete(row)
        equip_type = (self.equip_type_var.get()
                      if hasattr(self, 'equip_type_var') else ALL_EQUIPMENT_TYPES)
        name = self.equip_filter_var.get() if hasattr(self, 'equip_filter_var') else ''
        scheme = self.equip_scheme_var.get() if hasattr(self, 'equip_scheme_var') else ''
        date_from = self._filter_date(self.equip_date_from) if hasattr(self, 'equip_date_from') else None
        date_to = self._filter_date(self.equip_date_to) if hasattr(self, 'equip_date_to') else None
        rows = getattr(self, '_all_equipment_rows', [])
        matched = equipment_card.filter_rows(
            rows,
            '' if equip_type == ALL_EQUIPMENT_TYPES else equip_type,
            name, scheme, date_from, date_to,
        )
        for number, e in enumerate(matched, start=1):
            self.home_tree.insert('', tk.END, iid=str(e[0]),
                                  values=[number] + equipment_card.table_view(e))
        active = any((equip_type != ALL_EQUIPMENT_TYPES, name, scheme,
                      date_from is not None, date_to is not None))
        self.info_label.config(text=self._home_info_text(
            len(matched) if active else None))
        if self.current_grp_id is not None:
            self.statusbar.config(text=(
                f"Оборудование: показано {len(matched)} из {len(rows)}"
                if active else f"Оборудование: {len(rows)} шт."))

    def _reload_equipment_keeping(self, equip_id: int):
        self._all_equipment_rows = list(
            self.db.get_equipment_by_grp(self.current_grp_id))
        self._refresh_equipment_tree()
        if self.home_tree.exists(str(equip_id)):
            self.home_tree.selection_set(str(equip_id))
            return next((row for row in self._all_equipment_rows
                         if row[0] == equip_id), None)
        return None

    def _reset_equipment_filter(self):
        """Снять все фильтры списка оборудования — показать весь состав ГРП."""
        self.equip_type_var.set(ALL_EQUIPMENT_TYPES)
        self.equip_filter_var.set('')
        self.equip_scheme_var.set('')
        self.equip_date_from.delete(0, tk.END)
        self.equip_date_to.delete(0, tk.END)
        self._refresh_equipment_tree()

    def view_repairs(self):
        """Открыть ремонтный журнал; ГРП выбирается прямо на этом экране."""
        self.show_view("repairs")
        self._refresh_repair_grp_combo()
        self._reset_repair_editor_state()
        if self.current_grp_id is None:
            self._repairs_rows = []
            self._refresh_repairs_view()
            self.statusbar.config(text="Ремонтный журнал: сначала выберите ГРП")
            return
        self.load_replacements()

    def view_failures(self):
        """Перейти к информации по отказам выбранного ГРП."""
        if self._current_grp() is None:
            return
        self.show_view("failures")
        self.load_failures()

    def view_diagnostics(self):
        """Перейти к техническому диагностированию выбранного ГРП."""
        if self._current_grp() is None:
            return
        self.show_view("diagnostics")
        self.load_diagnostics()

    def view_catalog(self):
        """Открыть каталог оборудования: список всегда перечитывается из базы."""
        self.show_view("catalog")
        self.load_catalog()

    # === РАЗДЕЛ «КАТАЛОГ ОБОРУДОВАНИЯ» ===

    def setup_catalog_tab(self):
        select_frame = tk.Frame(self.catalog_tab)
        select_frame.pack(pady=10)

        tk.Label(select_frame, text="Каталог:", font=("Arial", 10, "bold")).pack(side=tk.LEFT, padx=5)
        self.catalog_grp_combo = ttk.Combobox(select_frame, width=36)
        self.catalog_grp_combo.pack(side=tk.LEFT, padx=5)
        self.catalog_grp_combo.bind('<<ComboboxSelected>>', lambda e: self.load_catalog())

        tk.Label(select_frame, text="Тип:", font=("Arial", 10)).pack(side=tk.LEFT, padx=(10, 5))
        self.catalog_type_var = tk.StringVar(value=ALL_EQUIPMENT_TYPES)
        self.catalog_type_combo = ttk.Combobox(
            select_frame, textvariable=self.catalog_type_var, state='readonly',
            width=22, values=[ALL_EQUIPMENT_TYPES])
        self.catalog_type_combo.pack(side=tk.LEFT, padx=5)
        self.catalog_type_combo.bind('<<ComboboxSelected>>', lambda e: self.load_catalog())

        self._btn(select_frame, "➕ Оборудование", self.add_catalog_equipment, color='success', font_size=9, padx=10).pack(side=tk.LEFT, padx=5)
        self._btn(select_frame, "✏ Редактировать", self.edit_catalog_equipment,
                  color='warning', font_size=9, padx=10).pack(side=tk.LEFT, padx=5)

        table_frame = tk.Frame(self.catalog_tab)
        table_frame.pack(fill=tk.BOTH, expand=True, padx=10, pady=(10, 5))

        # Модели каталога нумеруются по порядку: идентификатор записи
        # пользователю не показывается, он хранится в iid строки.
        columns = ("№", "Наименование", "Тип", "Срок службы")
        col_widths = {"№": 45, "Наименование": 400, "Тип": 160,
                      "Срок службы": 140}
        self.catalog_tree = self._scroll_table(table_frame, columns, col_widths, height=12)

        # Запчасти выбранной модели — встроенная панель (без отдельного окна)
        self.catalog_parts_card = tk.LabelFrame(self.catalog_tab, text="🔩 Запчасти модели",
                                                font=("Arial", 10, "bold"), padx=10, pady=6)
        self.catalog_parts_card.pack(fill=tk.BOTH, expand=True, padx=10, pady=(0, 5))

        catalog_parts_toolbar = tk.Frame(self.catalog_parts_card)
        catalog_parts_toolbar.pack(fill=tk.X, pady=(0, 4))
        self._btn(catalog_parts_toolbar, "➕ Добавить запчасть", self._catalog_inline_add_part, color='success', font_size=9, padx=10).pack(side=tk.LEFT, padx=4)
        self._btn(catalog_parts_toolbar, "🕒 Срок службы запчасти", self._catalog_inline_edit_part, color='warning', font_size=9, padx=10).pack(side=tk.LEFT, padx=4)
        self._btn(catalog_parts_toolbar, "🗑 Удалить", self._catalog_inline_remove_part, color='danger', font_size=9, padx=10).pack(side=tk.LEFT, padx=4)

        cpf = tk.Frame(self.catalog_parts_card)
        cpf.pack(fill=tk.BOTH, expand=True)
        # У модели каталога остатка быть не может: отсчёт идёт от даты
        # установки в ГРП, а её у каталожной позиции нет — поэтому и графы нет.
        cat_cols = ("№", "Запчасть", "Замен.")
        cat_w = {"№": 45, "Запчасть": 420, "Замен.": 55}
        self.catalog_parts_tree = self._scroll_table(cpf, cat_cols, cat_w,
                                                      height=6)


        # Выбор строки или двойной клик — показать запчасти модели
        self.catalog_tree.bind('<<TreeviewSelect>>', lambda e: self._catalog_show_parts())
        self.catalog_tree.bind('<Double-1>', lambda e: self._catalog_show_parts())

    def _is_catalog_grp_name(self, name: str) -> bool:
        """Признак служебного ГРП-каталога (не выводится в списке ГРП)."""
        return bool(name and 'каталог' in name.lower())

    def _auto_link_parts_from_catalog(self, equipment_id: int, equip_name: str) -> int:
        """Копирует запчасти из каталога с тем же названием оборудования.

        Возвращает количество привязанных запчастей (0 — модели нет в каталоге).
        Даты запчастей не задаём (по умолчанию — дата установки оборудования),
        срок каждой запчасти — 5 лет. Срок оборудования = мин. остаток среди них.
        """
        catalog_id = self._catalog_grp_id()
        if not catalog_id:
            return 0
        catalog_equipment = self.db.get_equipment_by_grp(catalog_id)
        template = next((e for e in catalog_equipment if e[1].strip() == equip_name.strip()), None)
        if not template:
            token = equip_name.strip().split()[-1]
            matches = [e for e in catalog_equipment if e[1].strip().split()[-1] == token]
            if len(matches) == 1:
                template = matches[0]
        if not template:
            return 0
        parts = self.db.get_equipment_parts_full(template[0])
        for part in parts:
            self.db.add_equipment_part(equipment_id, part[1], None, None, part[6])
        return len(parts)

    def _catalog_grp_id(self) -> Optional[int]:
        """ID выбранного ГРП-каталога (или ближайшего по имени)."""
        if self.catalog_grp_combo.get():
            return int(self.catalog_grp_combo.get().split(" - ")[0])
        grps = self.db.get_all_grp()
        if not grps:
            return None
        for g in grps:
            if 'каталог' in g[1].lower():
                return g[0]
        return grps[0][0]

    def _refresh_catalog_types(self, equipment):
        """Подсказки фильтра: все типы плюс типы, уже есть в каталоге."""
        if not hasattr(self, 'catalog_type_combo'):
            return
        found = {_equipment_type(e) for e in equipment}
        found.discard('')
        values = [ALL_EQUIPMENT_TYPES] + list(equipment_card.EQUIPMENT_TYPES)
        values += sorted(found - set(values))
        self.catalog_type_combo.config(values=values)
        if self.catalog_type_var.get() not in values:
            self.catalog_type_var.set(ALL_EQUIPMENT_TYPES)

    def load_catalog(self):
        grp_id = self._catalog_grp_id()
        if grp_id is None:
            return

        for row in self.catalog_tree.get_children():
            self.catalog_tree.delete(row)

        equipment = self.db.get_equipment_by_grp(grp_id)
        self._refresh_catalog_types(equipment)
        wanted = (self.catalog_type_var.get()
                  if hasattr(self, 'catalog_type_var') else ALL_EQUIPMENT_TYPES)
        if wanted != ALL_EQUIPMENT_TYPES:
            equipment = [e for e in equipment if _equipment_type(e) == wanted]

        for number, e in enumerate(equipment, start=1):
            own_life = equipment_card.value(e, 'assigned_life').strip()
            norm_view = own_life
            if not norm_view:
                equip = self._to_equipment_list([e])[0]
                norm = self._parts_aware_norm(equip)
                norm_view = years_to_text(norm) if norm else "—"
            self.catalog_tree.insert('', tk.END, iid=str(e[0]), values=(
                number, e[1], _equipment_type(e) or "—", norm_view
            ))
        self.statusbar.config(text=f"Каталог: {len(equipment)} единиц оборудования")

    def _build_pdf_import(self, frame):
        """Экран импорта альбома: что произойдёт и кнопка выбора файла."""
        card = tk.LabelFrame(frame, text="📂 Импорт из PDF-альбома",
                             font=("Arial", 10, "bold"), padx=14, pady=10)
        card.pack(fill=tk.X, padx=12, pady=12)

        tk.Label(card, text="Из альбома запчастей читаются модели оборудования "
                            "и их состав запчастей.",
                 font=("Arial", 11, "bold"), fg="#546E7A", anchor=tk.W).pack(anchor=tk.W)

        steps = [
            "1. Разбор таблиц альбома: модели оборудования и их запчасти.",
            "2. Пополнение справочника запчастей (норма заменяемых — 5 лет).",
            "3. Создание моделей в каталоге оборудования.",
            "4. Привязка запчастей к моделям каталога.",
            "Страницы разборки узлов моделями не становятся.",
        ]
        for step in steps:
            tk.Label(card, text=step, font=("Arial", 9), anchor=tk.W,
                     justify=tk.LEFT).pack(anchor=tk.W, pady=1)

        grp_name = (self.catalog_grp_combo.get().split(" - ", 1)[1]
                    if self.catalog_grp_combo.get() else "Каталог оборудования")
        tk.Label(card, text=f"Каталог: {grp_name}", font=("Arial", 9),
                 fg="#6c757d", anchor=tk.W).pack(anchor=tk.W, pady=(8, 0))

        buttons = tk.Frame(frame)
        buttons.pack(fill=tk.X, padx=12, pady=6)
        self._btn(buttons, "📂 Выбрать PDF-альбом",
                  self._run_pdf_import, color='primary', font_size=10,
                  padx=20).pack(side=tk.LEFT)
        self._btn(buttons, "📦 Открыть каталог", self.view_catalog,
                  color='neutral', font_size=10, padx=20).pack(side=tk.LEFT, padx=8)

    def view_pdf_import(self):
        """Экран импорта альбома запчастей из PDF."""
        self._dynamic_view('pdf_import', self._build_pdf_import)
        self.show_view('pdf_import')
        self.statusbar.config(text="Импорт из PDF-альбома")

    def _run_pdf_import(self):
        """Выбор файла альбома и импорт: справочник, каталог, привязка."""
        try:
            from integration.pdf_parts_import import scan_pdf, import_to_db, create_catalog_equipment
        except ImportError:
            messagebox.showerror("Ошибка", "Модуль integration.pdf_parts_import не найден")
            return

        filename = filedialog.askopenfilename(
            title="Выберите PDF-альбом запчастей",
            filetypes=[("PDF файлы", "*.pdf"), ("Все файлы", "*.*")]
        )
        if not filename:
            return

        self.statusbar.config(text="⏳ Чтение PDF и импорт...")
        self.root.update_idletasks()

        try:
            units = scan_pdf(filename)

            # Пополняем справочник запчастей (без привязки)
            import_to_db(self.db, units, link_to_equipment=False)

            # Добавляем оборудование в выбранный ГРП-каталог
            grp_name = self.catalog_grp_combo.get().split(" - ", 1)[1] if self.catalog_grp_combo.get() else "Каталог оборудования"
            create_catalog_equipment(self.db, units, grp_name)

            # Привязываем запчасти к оборудованию каталога
            import_to_db(self.db, units, link_to_equipment=True)

            self.update_catalog_combo()
            self.load_catalog()

            messagebox.showinfo(
                "✅ Импорт завершён",
                f"Из альбома прочитано единиц оборудования: {len(units)}\n"
                f"Запчасти добавлены в справочник и привязаны к оборудованию каталога.\n\n"
                f"Источник: {filename}"
            )
        except Exception as e:
            messagebox.showerror("Ошибка импорта", str(e))
        finally:
            self.statusbar.config(text="Готов к работе")

    def add_catalog_equipment(self):
        grp_id = self._catalog_grp_id()
        if grp_id is None:
            messagebox.showwarning("Внимание", "Сначала создайте ГРП-каталог!")
            return
        grp_name = next((g[1] for g in self.db.get_all_grp() if g[0] == grp_id), "")

        window = Toplevel(self.root)
        window.title(f"Добавить оборудование в каталог: {grp_name}")
        window.transient(self.root)
        window.grab_set()

        tk.Label(window, text=f"➕ Оборудование в каталог: {grp_name}",
                 font=("Arial", 12, "bold"), fg="#546E7A").pack(pady=10)

        frame = tk.Frame(window)
        frame.pack(pady=10)

        tk.Label(frame, text="Наименование (модель):", font=("Arial", 10)).grid(row=0, column=0, sticky=tk.W, pady=5)
        # Списка готовых наименований здесь нет: каталог — перечень моделей
        # предприятия, и выбирать модель из чужого каталога нечего. Вместо
        # подсказки — проверка, что такая единица в каталоге уже не заведена.
        name_entry = tk.Entry(frame, width=45)
        name_entry.grid(row=0, column=1, sticky=tk.W, pady=5)

        tk.Label(frame, text="Тип:", font=("Arial", 10)).grid(
            row=1, column=0, sticky=tk.W, pady=5)
        type_combo = ttk.Combobox(
            frame, values=list(equipment_card.EQUIPMENT_TYPES), width=43,
            state='readonly')
        type_combo.grid(row=1, column=1, sticky=tk.W, pady=5)
        inferred = equipment_card.infer_type(name_entry.get().strip())
        type_combo.set(inferred or equipment_card.EQUIPMENT_TYPES[0])
        type_touched = [False]

        def on_name_key(_event):
            if type_touched[0]:
                return
            guess = equipment_card.infer_type(name_entry.get().strip())
            if guess:
                type_combo.set(guess)

        def on_type_selected(_event):
            type_touched[0] = True

        name_entry.bind('<KeyRelease>', on_name_key)
        type_combo.bind('<<ComboboxSelected>>', on_type_selected)

        tk.Label(frame, text="💡 Даты не нужны — срок службы можно задать при редактировании",
                 font=("Arial", 8), fg="#6c757d").grid(row=2, column=1, sticky=tk.W)

        def save():
            try:
                name = name_entry.get().strip()
                if not name:
                    messagebox.showerror("Ошибка", "Введите наименование!")
                    return
                equip_type = type_combo.get().strip()
                if not equip_type:
                    messagebox.showerror("Ошибка", "Выберите тип оборудования!")
                    return
                same = self._catalog_same_equipment(grp_id, name)
                if same is not None:
                    messagebox.showerror(
                        "Ошибка",
                        f"Такое оборудование в каталоге уже есть: "
                        f"«{same[1]}» (строка №{same[0]}).\n"
                        "Откройте его и добавьте запчасти либо впишите другое "
                        "наименование.")
                    return
                details = equipment_card.details({'equip_type': equip_type})
                self.db.add_equipment(grp_id, name, None, None, details=details)
                messagebox.showinfo("Успех", "✅ Оборудование добавлено в каталог!")
                window.destroy()
                self.catalog_type_var.set(ALL_EQUIPMENT_TYPES)
                self.load_catalog()
            except Exception as e:
                messagebox.showerror("Ошибка", str(e))

        btn_frame = tk.Frame(window)
        btn_frame.pack(pady=15)
        self._btn(btn_frame, "💾 Сохранить", save, color='success', font_size=10, padx=20).pack(side=tk.LEFT, padx=10)
        self._btn(btn_frame, "❌ Отмена", window.destroy, color='danger', font_size=10, padx=20).pack(side=tk.LEFT, padx=10)
        fit_window(window, min_width=560, min_height=300)

    def _catalog_same_equipment(self, grp_id: int, name: str,
                                exclude_id: int = None):
        """Такая же модель уже есть в каталоге? → (номер строки, название).

        Номер — место записи в списке каталога (как в графе «№»), а не
        идентификатор в базе: по нему запись и находят на экране. Сравнение
        наименований — в core.equipment_card: «РДС-32» и «рдс-32» это одна
        модель, и заводить её второй раз незачем.
        """
        equipment = [e for e in self.db.get_equipment_by_grp(grp_id)
                     if e[0] != exclude_id]
        twin = equipment_card.find_by_name(equipment, name)
        if twin is None:
            return None
        number = [row[0] for row in equipment].index(twin[0]) + 1
        return number, equipment_card.value(twin, 'name')

    def edit_catalog_equipment(self):
        """Правка модели каталога: название, тип, срок службы и удаление."""
        selected = self.catalog_tree.selection()
        if not selected:
            messagebox.showwarning("Внимание", "Выберите оборудование в каталоге!")
            return
        equip_id = int(selected[0])
        grp_id = self._catalog_grp_id()
        row = next((e for e in self.db.get_equipment_by_grp(grp_id)
                    if e[0] == equip_id), None)
        if row is None:
            return
        current_name = equipment_card.value(row, 'name')
        current_type = _equipment_type(row)
        current_life = equipment_card.value(row, 'assigned_life')

        window = Toplevel(self.root)
        window.title("Редактирование оборудования каталога")
        window.transient(self.root)
        window.grab_set()
        tk.Label(window, text="✏ Оборудование каталога",
                 font=("Arial", 12, "bold"), fg="#546E7A").pack(pady=10)
        frame = tk.Frame(window)
        frame.pack(padx=16, pady=6)

        tk.Label(frame, text="Наименование:", font=("Arial", 10)).grid(
            row=0, column=0, sticky=tk.W, pady=5, padx=(0, 10))
        name_entry = tk.Entry(frame, width=42)
        name_entry.insert(0, current_name)
        name_entry.grid(row=0, column=1, sticky=tk.W, pady=5)

        tk.Label(frame, text="Тип:", font=("Arial", 10)).grid(
            row=1, column=0, sticky=tk.W, pady=5, padx=(0, 10))
        choices = list(equipment_card.EQUIPMENT_TYPES)
        if current_type and current_type not in choices:
            choices.append(current_type)
        combo = ttk.Combobox(frame, values=choices, width=40, state='readonly')
        combo.set(current_type)
        combo.grid(row=1, column=1, sticky=tk.W, pady=5)

        tk.Label(frame, text="Срок службы:", font=("Arial", 10)).grid(
            row=2, column=0, sticky=tk.W, pady=5, padx=(0, 10))
        life_entry = tk.Entry(frame, width=42)
        life_entry.insert(0, current_life or equipment_card.DEFAULT_ASSIGNED_LIFE)
        life_entry.grid(row=2, column=1, sticky=tk.W, pady=5)
        tk.Label(frame, text="например: 20 лет", font=("Arial", 8),
                 fg="#6c757d").grid(row=3, column=1, sticky=tk.W)

        def save():
            try:
                name = name_entry.get().strip()
                if not name:
                    messagebox.showerror("Ошибка", "Введите наименование!",
                                         parent=window)
                    return
                equip_type = combo.get().strip()
                if not equip_type:
                    messagebox.showerror("Ошибка", "Выберите тип!", parent=window)
                    return
                life = equipment_card.parse_life(life_entry.get().strip())
                twin = self._catalog_same_equipment(grp_id, name, equip_id)
                if twin is not None:
                    messagebox.showerror(
                        "Ошибка",
                        f"Такое оборудование уже есть: «{twin[1]}» (строка №{twin[0]}).",
                        parent=window)
                    return
                details = {key: equipment_card.value(row, key)
                           for key in equipment_card.DETAIL_COLUMNS}
                details.update({'equip_type': equip_type, 'assigned_life': life})
                self.db.update_equipment(equip_id, name, row[2], row[3],
                                         details=details)
                window.destroy()
                self.load_catalog()
                if self.catalog_tree.exists(str(equip_id)):
                    self.catalog_tree.selection_set(str(equip_id))
                    self._catalog_show_parts()
            except DurationError as e:
                messagebox.showerror("Ошибка", str(e), parent=window)
            except Exception as e:
                messagebox.showerror("Ошибка", str(e), parent=window)

        def delete():
            if not messagebox.askyesno(
                    "Подтверждение",
                    f"Удалить оборудование «{current_name}» из каталога?",
                    parent=window):
                return
            self.db.delete_equipment(equip_id)
            window.destroy()
            for part_row in self.catalog_parts_tree.get_children():
                self.catalog_parts_tree.delete(part_row)
            self.catalog_parts_card.config(text="🔩 Запчасти модели")
            self.load_catalog()

        buttons = tk.Frame(window)
        buttons.pack(pady=12)
        self._btn(buttons, "💾 Сохранить", save, color='success',
                  font_size=10, padx=20).pack(side=tk.LEFT, padx=10)
        self._btn(buttons, "🗑 Удалить", delete, color='danger',
                  font_size=10, padx=20).pack(side=tk.LEFT, padx=10)
        self._btn(buttons, "❌ Отмена", window.destroy, color='neutral',
                  font_size=10, padx=20).pack(side=tk.LEFT, padx=10)
        fit_window(window, min_width=520, min_height=320)

    def _catalog_show_parts(self):
        """Показать запчасти выбранной модели в встроенной панели каталога."""
        selected = self.catalog_tree.selection()
        if not selected:
            return
        values = self.catalog_tree.item(selected[0])['values']
        self._catalog_refresh_parts(int(selected[0]), values[1])

    def _catalog_refresh_parts(self, equip_id: int, equip_name: str):
        """Заполнение нижней панели каталога запчастями модели."""
        for row in self.catalog_parts_tree.get_children():
            self.catalog_parts_tree.delete(row)

        self.catalog_parts_card.config(text=f"🔩 Запчасти модели: {equip_name}")
        parts = self.db.get_equipment_parts_full(equip_id)
        number = 0
        for ep in parts:
            if ep[5]:  # история замен — не показываем
                continue
            number += 1
            zam = "✓" if ep[7] else "—"
            self.catalog_parts_tree.insert('', tk.END, iid=str(ep[0]), values=(
                number, ep[2], zam))

    def _catalog_selected_equip(self):
        """Выбранная модель каталога: (equip_id, name) или None."""
        selected = self.catalog_tree.selection()
        if not selected:
            messagebox.showwarning("Внимание", "Выберите модель в каталоге!")
            return None
        values = self.catalog_tree.item(selected[0])['values']
        return (int(selected[0]), values[1])

    def _catalog_selected_part(self):
        """Выбранная запчасть модели: (ep_id, name) или None."""
        sel = self.catalog_parts_tree.selection()
        if not sel:
            messagebox.showwarning("Внимание", "Сначала выберите запчасть в списке!")
            return None
        values = self.catalog_parts_tree.item(sel[0])['values']
        return (int(sel[0]), values[1])

    def _catalog_inline_add_part(self):
        sel = self._catalog_selected_equip()
        if sel is None:
            return
        equip_id, equip_name = sel
        self._add_equipment_part_dialog(equip_id, None)
        self._catalog_refresh_parts(equip_id, equip_name)

    def _catalog_inline_edit_part(self):
        sel = self._catalog_selected_equip()
        if sel is None:
            return
        equip_id, equip_name = sel
        part = self._catalog_selected_part()
        if part is None:
            return
        ep_id, name = part
        ep_data = next((ep for ep in self.db.get_equipment_parts_full(equip_id)
                        if ep[0] == ep_id), None)
        if not ep_data:
            return

        editor = Toplevel(self.root)
        editor.title(f"Редактирование запчасти: {name}")
        editor.transient(self.root)
        editor.grab_set()

        tk.Label(editor, text=f"✏ {name}", font=("Arial", 12, "bold")).pack(
            pady=(10, 6))

        frame = tk.Frame(editor)
        frame.pack(padx=14, pady=6)

        tk.Label(frame, text="Срок службы:", font=("Arial", 10)).grid(
            row=0, column=0, sticky=tk.W, pady=5)
        norm_entry = tk.Entry(frame, width=28)
        norm_entry.insert(0, years_to_text(ep_data[3]))
        norm_entry.grid(row=0, column=1, sticky=tk.W, pady=5)

        tk.Label(frame, text="Дата установки:", font=("Arial", 10)).grid(
            row=1, column=0, sticky=tk.W, pady=5)
        install_entry = DateEntry(frame, width=25)
        install_entry.insert(0, ep_data[4] or "")
        install_entry.grid(row=1, column=1, sticky=tk.W, pady=5)

        replace_var = tk.BooleanVar(value=bool(ep_data[7]))
        tk.Checkbutton(frame, text="Заменяемая запчасть",
                       variable=replace_var).grid(row=2, column=1, sticky=tk.W,
                                                  pady=5)

        hint = tk.Label(editor, text="", font=("Arial", 8), fg="#6c757d")
        hint.pack(anchor=tk.W, padx=14)

        delete_state = {"armed": False}

        def save():
            try:
                years = parse_years_strict(norm_entry.get().strip(), "срок службы")
                if years <= 0:
                    raise DurationError("Срок службы должен быть больше нуля.")
            except DurationError as e:
                messagebox.showerror("Ошибка", str(e))
                return
            flag = bool(replace_var.get())
            if flag != bool(ep_data[7]):
                self.db.update_part_replaceable(ep_data[1], flag)
                years = part_norm(flag)
            self.db.update_part(ep_data[1], ep_data[2], years)
            self.db.update_equipment_part(
                ep_id, install_entry.get().strip() or None, ep_data[5])
            editor.destroy()
            self._catalog_refresh_parts(equip_id, equip_name)
            self.load_catalog()
            self.statusbar.config(text=f"Запчасть '{name}' обновлена")

        def delete():
            if not delete_state["armed"]:
                delete_state["armed"] = True
                delete_btn.config(text="✖ Подтвердить удаление")
                hint.config(text="Нажмите ещё раз, чтобы удалить запчасть")
                return
            self.db.remove_equipment_part(ep_id)
            editor.destroy()
            self._catalog_refresh_parts(equip_id, equip_name)
            self.load_catalog()
            self.statusbar.config(text=f"Запчасть '{name}' удалена из состава")

        btn_frame = tk.Frame(editor)
        btn_frame.pack(pady=10)
        self._btn(btn_frame, "💾 Сохранить", save, color='success',
                  font_size=10, padx=15).pack(side=tk.LEFT, padx=6)
        delete_btn = self._btn(btn_frame, "🗑 Удалить запчасть", delete,
                               color='danger', font_size=10, padx=15)
        delete_btn.pack(side=tk.LEFT, padx=6)
        self._btn(btn_frame, "❌ Отмена", editor.destroy, color='neutral',
                  font_size=10, padx=15).pack(side=tk.LEFT, padx=6)
        fit_window(editor, min_width=520, min_height=280)

    def _catalog_inline_edit_dates(self):
        sel = self._catalog_selected_equip()
        if sel is None:
            return
        equip_id, equip_name = sel
        part = self._catalog_selected_part()
        if part is None:
            return
        ep_id, name = part
        ep_data = next((ep for ep in self.db.get_equipment_parts_full(equip_id) if ep[0] == ep_id), None)
        if not ep_data:
            return
        self._edit_part_dates_dialog(equip_id, ep_id, name, None, ep_data)
        self._catalog_refresh_parts(equip_id, equip_name)

    def _catalog_inline_edit_norm(self):
        sel = self._catalog_selected_equip()
        if sel is None:
            return
        equip_id, equip_name = sel
        part = self._catalog_selected_part()
        if part is None:
            return
        ep_id, name = part
        ep_data = next((ep for ep in self.db.get_equipment_parts_full(equip_id) if ep[0] == ep_id), None)
        if not ep_data:
            return
        self._edit_part_norm_dialog(ep_data)
        self._catalog_refresh_parts(equip_id, equip_name)

    def _catalog_inline_toggle_replaceable(self):
        sel = self._catalog_selected_equip()
        if sel is None:
            return
        equip_id, equip_name = sel
        part = self._catalog_selected_part()
        if part is None:
            return
        ep_id, name = part
        ep_data = next((ep for ep in self.db.get_equipment_parts_full(equip_id) if ep[0] == ep_id), None)
        if not ep_data:
            return
        flag = not bool(ep_data[7])
        self.db.update_part_replaceable(ep_data[1], flag)
        self.load_catalog()
        if self.catalog_tree.exists(str(equip_id)):
            self.catalog_tree.selection_set(str(equip_id))
        self._catalog_refresh_parts(equip_id, equip_name)
        mark = (f'заменяемая ({part_norm(flag):g} лет)' if flag
                else f'не заменяемая ({part_norm(flag):g} лет)')
        self.statusbar.config(text=f"Запчасть '{ep_data[2]}' — {mark}")

    def _catalog_inline_remove_part(self):
        sel = self._catalog_selected_equip()
        if sel is None:
            return
        equip_id, equip_name = sel
        part = self._catalog_selected_part()
        if part is None:
            return
        ep_id, name = part
        if messagebox.askyesno("Подтверждение", f"Удалить '{name}' из состава модели?"):
            self.db.remove_equipment_part(ep_id)
            self._catalog_refresh_parts(equip_id, equip_name)

    def _catalog_open_parts(self):
        self._catalog_show_parts()

    def setup_replacements_tab(self):
        """Ремонтный журнал: сначала выбор ГРП, затем список записей и форма."""
        select_frame = tk.Frame(self.repairs_tab)
        select_frame.pack(fill=tk.X, padx=10, pady=(10, 0))

        tk.Label(select_frame, text="ГРП (поиск):",
                 font=("Arial", 10, "bold")).pack(side=tk.LEFT)
        self.repairs_grp_var = tk.StringVar()
        self.repairs_grp_combo = AutocompleteCombobox(
            select_frame, textvariable=self.repairs_grp_var, width=42)
        self.repairs_grp_combo.pack(side=tk.LEFT, padx=(5, 8))
        for event in ('<<ComboboxSelected>>', '<Return>', '<FocusOut>'):
            self.repairs_grp_combo.bind(event, self._on_repair_grp_select)

        self._btn(select_frame, "➕ Новая замена", self.add_replacement,
                  color='success', font_size=9, padx=10).pack(side=tk.LEFT, padx=4)
        self._btn(select_frame, "✏ Редактировать", self.edit_replacement,
                  color='warning', font_size=9, padx=10).pack(side=tk.LEFT, padx=4)
        self._btn(select_frame, "📤 Экспорт данных",
                  lambda: self.sync_excel(silent=True), color='indigo',
                  font_size=9, padx=10).pack(side=tk.LEFT, padx=4)

        # Фильтр работает по уже загруженным записям: при смене причины или
        # даты база не опрашивается, таблица перестраивается сразу.
        filter_frame = tk.Frame(self.repairs_tab)
        filter_frame.pack(fill=tk.X, padx=10, pady=(4, 0))

        tk.Label(filter_frame, text="Причина:", font=("Arial", 10)).pack(side=tk.LEFT)
        self.repairs_reason_var = tk.StringVar(value=ALL_REASONS)
        self.repairs_reason_combo = ttk.Combobox(
            filter_frame, textvariable=self.repairs_reason_var, state='readonly',
            width=32, values=[ALL_REASONS])
        self.repairs_reason_combo.pack(side=tk.LEFT, padx=(5, 14))
        self.repairs_reason_combo.bind('<<ComboboxSelected>>',
                                       lambda _e: self._refresh_repairs_view())

        tk.Label(filter_frame, text="Дата с:", font=("Arial", 10)).pack(side=tk.LEFT)
        self.repairs_date_from = DateEntry(filter_frame, width=12)
        self.repairs_date_from.pack(side=tk.LEFT, padx=(5, 8))
        tk.Label(filter_frame, text="по:", font=("Arial", 10)).pack(side=tk.LEFT)
        self.repairs_date_to = DateEntry(filter_frame, width=12)
        self.repairs_date_to.pack(side=tk.LEFT, padx=(5, 4))
        tk.Label(filter_frame, text="(ДД.ММ.ГГГГ)", fg="#6c757d",
                 font=("Arial", 8)).pack(side=tk.LEFT, padx=(0, 12))
        for entry in (self.repairs_date_from, self.repairs_date_to):
            entry.entry.bind('<KeyRelease>', lambda _e: self._refresh_repairs_view())

        self._btn(filter_frame, "✖ Сбросить фильтр", self._reset_repairs_filter,
                  color='neutral', font_size=9, padx=8).pack(side=tk.LEFT)

        # Записи текущего ГРП кэшируются: фильтрация — это перерисовка
        # таблицы, а не новый запрос к базе.
        self._repairs_rows = []
        self._repairs_columns = repair_journal.DETAILED_COLUMNS
        self._repairs_detailed = True
        self._repairs_effectful = 0
        self._edit_repair_record = None

        self.repairs_table_frame = tk.LabelFrame(
            self.repairs_tab, text="Ремонтный журнал", padx=10, pady=10)
        self.repairs_table_frame.pack(fill=tk.BOTH, expand=True, padx=10, pady=10)

        # Графы и их порядок — в core.repair_journal: тот же список читает
        # строка выборки, поэтому подписи и порядок не разъезжаются.
        columns = ("№",) + tuple(label for _key, label, _width
                                 in repair_journal.TABLE_COLUMNS)
        col_widths = {"№": 38}
        col_widths.update({label: width for _key, label, width
                           in repair_journal.TABLE_COLUMNS})
        self.repairs_tree = self._scroll_table(
            self.repairs_table_frame, columns, col_widths, height=8)
        ttk.Style().configure('Repairs.Treeview', rowheight=26)
        self.repairs_tree.configure(style='Repairs.Treeview')
        self.repairs_tree.bind('<<TreeviewSelect>>', self._on_repair_row_select)
        self.repairs_tree.tag_configure('even', background='#FAFAFA')

        self.repairs_detail = tk.LabelFrame(
            self.repairs_tab, text="Выбранная запись",
            font=("Arial", 10, "bold"), padx=10, pady=6)
        self.repairs_detail.pack(fill=tk.X, padx=10, pady=(0, 6))
        self._build_repair_details()

        self.repairs_hint_label = tk.Label(
            self.repairs_tab,
            text="Кнопка «Экспорт данных» переписывает файл «Замены.xlsx»; "
                 "примечания записей со сбросом срока помечены ⚠.",
            fg="#6c757d", font=("Arial", 9), justify=tk.CENTER)
        self.repairs_hint_label.pack(pady=5)


    def _repairs_status(self, text: str, error: bool = False):
        """Сообщения журнала — в строке состояния, без всплывающих окон."""
        self.statusbar.config(text=text, fg='#C62828' if error else '#000000')

    @staticmethod
    def _to_iso_date(value: str) -> Optional[str]:
        """'ГГГГ-ММ-ДД' / 'ДД.ММ.ГГГГ' / 'ММ.ГГГГ' → 'ГГГГ-ММ-ДД'."""
        value = (value or '').strip()
        m = re.match(r'^(\d{4})-(\d{1,2})-(\d{1,2})', value)
        if m:
            year, month, day = m.group(1), int(m.group(2)), int(m.group(3))
            return f'{year}-{month:02d}-{day:02d}'
        m = re.match(r'^(\d{1,2})[.\-](\d{1,2})[.\-](\d{2,4})', value)
        if m:
            day, month, year = int(m.group(1)), int(m.group(2)), m.group(3)
            if len(year) == 2:
                year = '20' + year
            return f'{year}-{month:02d}-{day:02d}'
        m = re.match(r'^(\d{1,2})[.\-](\d{2,4})$', value)
        if m:
            month, year = int(m.group(1)), m.group(2)
            if len(year) == 2:
                year = '20' + year
            return f'{year}-{month:02d}-01'
        return None

    @staticmethod
    def _equipment_type_by_model(model: str) -> str:
        low = (model or '').lower()
        if 'пск' in low or 'сбросн' in low:
            return 'ПСК'
        if 'пзк' in low or 'запорн' in low:
            return 'ПЗК'
        if 'фильтр' in low:
            return 'Фильтр'
        return 'Регулятор'

    def _auto_hours_before(self, equip, replace_date: str):
        if not equip:
            return None
        install = (equipment_card.value(equip, 'install_date')
                   or (equip[2] if len(equip) > 2 else ''))
        start = parse_date(install)
        end = parse_date(replace_date)
        if start is None or end is None:
            return None
        try:
            hours = float(equipment_card.value(equip, 'assigned_hours') or 0)
            life = parse_years_strict(
                equipment_card.value(equip, 'assigned_life')
                or equipment_card.DEFAULT_ASSIGNED_LIFE, 'срок службы')
        except (DurationError, ValueError, TypeError):
            return None
        if hours <= 0 or life <= 0:
            return None
        days = max(0, (end - start).days)
        return str(int(round(hours * days / (life * DAYS_IN_YEAR))))

    def _build_repair_details(self):
        self.repairs_detail_values = {}
        self.repairs_detail_title = tk.Label(
            self.repairs_detail, text="Выберите запись в таблице",
            font=("Arial", 10, "bold"), fg="#546E7A", anchor=tk.W)
        self.repairs_detail_title.grid(
            row=0, column=0, columnspan=4, sticky=tk.W, pady=(0, 5))
        for index, (key, label, _width) in enumerate(
                repair_journal.TABLE_COLUMNS):
            row = 1 + index // 2
            col = (index % 2) * 2
            tk.Label(self.repairs_detail, text=f"{label}:",
                     font=("Arial", 9, "bold"), fg="#37474F",
                     anchor=tk.W).grid(row=row, column=col, sticky=tk.W,
                                       padx=(0, 6), pady=2)
            cell = tk.Label(self.repairs_detail, text=repair_journal.EMPTY,
                            wraplength=420, justify=tk.LEFT, anchor=tk.W,
                            font=("Arial", 9))
            cell.grid(row=row, column=col + 1, sticky=tk.W,
                      padx=(0, 16), pady=2)
            self.repairs_detail_values[key] = cell
        self.repairs_detail.grid_columnconfigure(1, weight=1)
        self.repairs_detail.grid_columnconfigure(3, weight=1)

    def _on_repair_row_select(self, _event=None):
        self._show_repair_details()

    def _show_repair_details(self):
        selected = self.repairs_tree.selection()
        record = (next((row for row in self._repairs_rows
                        if str(row[0]) == selected[0]), None)
                  if selected else None)
        if record is None:
            self.repairs_detail_title.config(text="Выберите запись в таблице")
            for cell in self.repairs_detail_values.values():
                cell.config(text=repair_journal.EMPTY, fg='#263238')
            return
        if self._repairs_detailed:
            cells = repair_journal.table_cells(record, self._repairs_columns)
        else:
            cells = repair_journal.table_cells(
                dict(zip(repair_journal.BY_GRP_COLUMNS, record)),
                repair_journal.BY_GRP_COLUMNS)
        self.repairs_detail_title.config(text=f"Запись №{record[0]}")
        effect = repair_journal.value(record, 'effect', self._repairs_columns)
        for (key, _label, _width), text in zip(
                repair_journal.TABLE_COLUMNS, cells):
            cell = self.repairs_detail_values[key]
            cell.config(text=text)
            if key == 'note':
                color = ('#E65100' if effect == 'equipment'
                         else '#1B5E20' if effect == 'part' else '#263238')
                cell.config(fg=color)

    def _reset_repair_editor_state(self):
        """Сбросить состояние правки записи."""
        self._edit_repair_record = None

    def _refresh_repair_grp_combo(self):
        """Список ГРП в журнале — только рабочие, каталог не показываем."""
        rows = self._grp_rows()
        values = [f"{g[0]} — {g[1]}" for g in rows]
        self.repairs_grp_combo.set_values(values)
        current = (f"{self.current_grp_id} — {self.current_grp_name}"
                   if self.current_grp_id is not None else '')
        self.repairs_grp_var.set(current if current in values else '')

    def _on_repair_grp_select(self, _event=None):
        """Выбрать ГРП прямо в журнале, не уходя на рабочий экран."""
        text = self.repairs_grp_var.get().strip()
        if not text:
            return
        values = list(self.repairs_grp_combo['values'])
        if text not in values:
            low = text.lower()
            matches = [value for value in values if low in value.lower()]
            exact = next((value for value in matches
                          if value.lower().startswith(low)),
                         matches[0] if matches else '')
            if exact:
                text = exact
                self.repairs_grp_var.set(exact)
        try:
            grp_id = int(text.split(' — ', 1)[0])
        except ValueError:
            return
        grp = self.db.get_grp_by_id(grp_id)
        if not grp:
            return
        self.current_grp_id = grp[0]
        self.current_grp_name = grp[1]
        self.grp_badge_label.config(text=grp[1], fg="#ffffff")
        self._set_menu_grp_state(True)
        self._reset_repair_editor_state()
        self.load_home()
        self.load_replacements()

    def load_replacements(self):
        grp = self._current_grp()
        if grp is None:
            return None
        self._refresh_repair_grp_combo()

        detailed = getattr(self.db, 'get_replacements_detailed', None)
        rows = detailed(grp[0]) if detailed else self.db.get_replacements_by_grp(grp[0])
        self._repairs_rows = list(rows or [])
        self._repairs_detailed = bool(detailed)
        self._repairs_columns = (repair_journal.DETAILED_COLUMNS if detailed
                                 else repair_journal.BY_GRP_COLUMNS)
        self._repairs_effectful = sum(
            1 for row in self._repairs_rows
            if repair_journal.value(row, 'effect', self._repairs_columns))
        self._refresh_repairs_reasons()
        self._refresh_repairs_view()
        return grp[0]

    def _refresh_repairs_reasons(self):
        """Список причин в фильтре — из записей текущего ГРП."""
        reasons = sorted(
            {repair_journal.value(row, 'reason', self._repairs_columns)
             for row in self._repairs_rows} - {''})
        values = [ALL_REASONS] + reasons
        self.repairs_reason_combo.config(values=values)
        if self.repairs_reason_var.get() not in values:
            self.repairs_reason_var.set(ALL_REASONS)

    def _filter_date(self, entry):
        """Граница диапазона дат из поля фильтра: (год, месяц, день) или None.

        Пустое поле — граница не задана. Нераспознанная дата не применяется,
        а поле подсвечивается: молча отфильтровать не тем числом хуже, чем
        показать, что ввод не понят.
        """
        field = getattr(entry, 'entry', entry)
        text = entry.get().strip()
        if not text:
            field.config(bg='white')
            return None
        key = date_key(text)
        field.config(bg='white' if key else '#fbeaea')
        return key

    def _refresh_repairs_view(self):
        """Показать записи журнала под текущий фильтр причины и дат."""
        tree = self.repairs_tree
        tree.delete(*tree.get_children())

        reason = self.repairs_reason_var.get()
        matched = repair_journal.filter_rows(
            self._repairs_rows,
            '' if reason == ALL_REASONS else reason,
            self._filter_date(self.repairs_date_from),
            self._filter_date(self.repairs_date_to),
            self._repairs_columns)

        for number, row in enumerate(matched, start=1):
            if self._repairs_detailed:
                cells = repair_journal.table_cells(row, self._repairs_columns)
            else:
                cells = repair_journal.table_cells(
                    dict(zip(repair_journal.BY_GRP_COLUMNS, row)),
                    repair_journal.BY_GRP_COLUMNS)
            tags = ['even'] if number % 2 == 0 else []
            tree.insert('', tk.END, iid=str(row[0]), values=[number] + cells,
                        tags=tags)

        if tree.get_children() and not tree.selection():
            tree.selection_set(tree.get_children()[0])
        self._show_repair_details()
        total = len(self._repairs_rows)
        shown = (f"{total} записей" if len(matched) == total
                 else f"{len(matched)} из {total} записей")
        if self.current_grp_id is None:
            self.statusbar.config(text="Ремонтный журнал: сначала выберите ГРП")
            return
        extra = (f", со сбросом срока: {self._repairs_effectful}"
                 if self._repairs_effectful else "")
        self.statusbar.config(
            text=(f"Ремонтный журнал ГРП «{self.current_grp_name}» "
                  f"(#{self.current_grp_id}): {shown}{extra}"))

    def _reset_repairs_filter(self):
        """Снять фильтр причины и дат — показать весь журнал."""
        self.repairs_reason_var.set(ALL_REASONS)
        self.repairs_date_from.delete(0, tk.END)
        self.repairs_date_to.delete(0, tk.END)
        self._refresh_repairs_view()

    def add_replacement(self):
        """Новая запись открывается прямо на экране журнала."""
        self._open_repair_dialog()

    def _open_repair_dialog(self, record=None):
        """Встроенная форма записи: работа → оборудование → запчасти.

        Слева список запчастей оборудования, справа таблица «В журнал».
        Новая запись создаётся на каждую перенесённую запчасть; правка меняет
        только сведения журнала, физическая замена не повторяется.
        """
        if self.current_grp_id is None:
            self._repairs_status("Сначала выберите ГРП", error=True)
            return
        grp = self._current_grp()
        if grp is None:
            return
        is_edit = record is not None
        self.repairs_table_frame.pack_forget()
        self.repairs_detail.pack_forget()
        self.repairs_hint_label.pack_forget()
        editor = tk.LabelFrame(
            self.repairs_tab,
            text=(f"Редактирование записи №{record[0]}" if is_edit
                  else "Новая запись о ремонте"),
            font=("Arial", 11, "bold"), padx=10, pady=8)
        editor.pack(fill=tk.BOTH, expand=True, padx=10, pady=10)
        rec_cols = repair_journal.RECORD_COLUMNS
        det_cols = repair_journal.DETAILED_COLUMNS

        def rec(key):
            return repair_journal.value(record, key, rec_cols) if is_edit else ''

        def det(key):
            return repair_journal.value(record, key, det_cols) if is_edit else ''

        self._edit_repair_record = record

        def close_editor():
            editor.destroy()
            self._edit_repair_record = None
            self.repairs_table_frame.pack(
                fill=tk.BOTH, expand=True, padx=10, pady=10)
            self.repairs_detail.pack(fill=tk.X, padx=10, pady=(0, 6))
            self.repairs_hint_label.pack(pady=5)

        # === 1. Работа: дата, причина, ФИО, документ и примечание ===
        work = tk.LabelFrame(editor, text="1. Работа", font=("Arial", 10, "bold"),
                             padx=8, pady=4)
        work.pack(fill=tk.X, pady=(0, 4))

        field_width = 28
        work_entry = tk.Entry(work, width=field_width)
        work_entry.insert(0, rec('work_type') or WORK_TYPES[0])
        date_entry = DateEntry(work, width=field_width)
        date_entry.insert(0, (repair_journal.date_text(rec('replace_date'))
                              if is_edit else datetime.now().strftime('%d.%m.%Y')))
        reason_entry = tk.Entry(work, width=field_width)
        reason_entry.insert(0, rec('reason'))
        fio_entry = tk.Entry(work, width=field_width)
        fio_entry.insert(0, rec('supervisor'))
        doc_entry = tk.Entry(work, width=field_width)
        doc_entry.insert(0, rec('document'))
        note_entry = tk.Entry(work, width=field_width)
        note_entry.insert(0, rec('note'))

        def wctrl(row, col, label, widget):
            tk.Label(work, text=label, font=("Arial", 9)).grid(
                row=row, column=col, sticky=tk.E, padx=(4, 2), pady=3)
            widget.grid(row=row, column=col + 1, sticky=tk.W, pady=3)

        wctrl(0, 0, "Вид работ:", work_entry)
        wctrl(0, 2, "Дата ремонта:", date_entry)
        wctrl(1, 0, "Причина замены:", reason_entry)
        wctrl(1, 2, "ФИО:", fio_entry)
        wctrl(2, 0, "Документ — основание:", doc_entry)
        wctrl(2, 2, "Примечание:", note_entry)
        tk.Label(work, text="Наработка до замены:", font=("Arial", 9)).grid(
            row=3, column=0, sticky=tk.E, padx=(4, 2), pady=3)
        auto_hours_label = tk.Label(work, text="—", font=("Arial", 9, "bold"))
        auto_hours_label.grid(row=3, column=1, sticky=tk.W, pady=3)

        # === 2. Оборудование ГРП и перенос запчастей ===
        place = tk.LabelFrame(editor, text="2. Оборудование и запчасти",
                              font=("Arial", 10, "bold"), padx=8, pady=4)
        place.pack(fill=tk.X)
        place.grid_columnconfigure(0, weight=1)
        place.grid_columnconfigure(2, weight=1)

        equipment = [e for e in self.db.get_equipment_by_grp(grp[0])
                     if not e[3] and str(e[1] or '').strip()]
        eq_id_text = rec('equipment_id')
        if is_edit and eq_id_text:
            old = next((e for e in self.db.get_equipment_by_grp(grp[0])
                        if str(e[0]) == eq_id_text), None)
            if (old and str(old[1] or '').strip()
                    and all(e[0] != old[0] for e in equipment)):
                equipment.append(old)
        eq_by_name = {e[1]: e for e in equipment}
        eq_var = tk.StringVar()
        eq_combo = AutocompleteCombobox(
            place, values=list(eq_by_name), textvariable=eq_var,
            width=field_width)
        tk.Label(place, text="Оборудование (поиск):", font=("Arial", 9)).grid(
            row=0, column=0, sticky=tk.W)
        eq_combo.grid(row=0, column=1, columnspan=2, sticky=tk.W, pady=(0, 4))

        def refresh_hours():
            eq = eq_by_name.get(eq_var.get().strip())
            hours = self._auto_hours_before(eq, self._to_iso_date(date_entry.get()))
            auto_hours_label.config(text=f'{hours} ч' if hours else '—')

        date_entry.entry.bind('<KeyRelease>', lambda _e: refresh_hours(), add='+')

        source = tk.LabelFrame(place, text="Запчасти оборудования",
                               font=("Arial", 9), padx=5, pady=3)
        source.grid(row=1, column=0, sticky="nsew", padx=(0, 6))
        parts_tree = self._scroll_table(
            source, ("Оборудование", "Запчасть"),
            {"Оборудование": 180, "Запчасть": 220}, height=6)

        move = tk.Frame(place)
        move.grid(row=1, column=1, padx=4)

        target = tk.LabelFrame(place, text="В журнал (что менялось)",
                               font=("Arial", 9), padx=5, pady=3)
        target.grid(row=1, column=2, sticky="nsew", padx=(6, 0))
        target_tree = self._scroll_table(
            target, ("Оборудование", "Запчасть"),
            {"Оборудование": 180, "Запчасть": 220}, height=6)

        parts = {}
        selected = {}
        counter = {'n': 0}

        def load_parts():
            for iid in parts_tree.get_children():
                parts_tree.delete(iid)
            parts.clear()
            eq = eq_by_name.get(eq_var.get())
            if not eq:
                return
            for ep in self.db.get_equipment_parts_full(eq[0]):
                if ep[5]:
                    continue
                ep_id, part_id, name, _norm, _inst, _removal, pnum, _is_repl = ep
                parts[str(ep_id)] = {'eq': eq, 'part_id': part_id,
                                     'name': name, 'number': pnum or '',
                                     'effect': 'part'}
                parts_tree.insert('', tk.END, iid=str(ep_id),
                                  values=(eq[1], name))

        def choose_eq(_event=None):
            text = eq_var.get().strip()
            if text and text not in eq_by_name:
                low = text.lower()
                matches = [name for name in eq_by_name if low in name.lower()]
                exact = next((name for name in matches
                              if name.lower().startswith(low)),
                             matches[0] if matches else '')
                if exact:
                    text = exact
                    eq_var.set(exact)
            if is_edit and selected:
                for iid in list(target_tree.get_children()):
                    target_tree.delete(iid)
                selected.clear()
            load_parts()
            refresh_hours()

        def add_parts():
            if is_edit and selected:
                for iid in list(target_tree.get_children()):
                    target_tree.delete(iid)
                selected.clear()
            for iid in parts_tree.selection():
                info = parts.get(iid)
                if not info:
                    continue
                counter['n'] += 1
                key = f"row{counter['n']}"
                selected[key] = info
                target_tree.insert('', tk.END, iid=key,
                                   values=(info['eq'][1], info['name']))
            self._repairs_status(f"В журнале {len(selected)} запчастей")

        def remove_parts():
            for iid in target_tree.selection():
                target_tree.delete(iid)
                selected.pop(iid, None)
            self._repairs_status(f"В журнале {len(selected)} запчастей")

        self._btn(move, "➡ В журнал", add_parts, color='success',
                  font_size=9, padx=6).pack(pady=3)
        self._btn(move, "⬅ Убрать", remove_parts, color='danger',
                  font_size=9, padx=6).pack(pady=3)
        for event in ('<<ComboboxSelected>>', '<Return>', '<FocusOut>'):
            eq_combo.bind(event, choose_eq)

        if is_edit:
            eq = next((e for e in equipment if str(e[0]) == eq_id_text), None)
            if eq:
                eq_var.set(eq[1])
                load_parts()
            else:
                eq_var.set(det('equipment_name') or rec('model'))
            part_id = rec('part_id')
            effect = rec('effect')
            part_name = (det('part_name') or rec('part_number') or
                         ('полная замена оборудования' if effect == 'equipment'
                          else '—'))
            eq = eq or (int(eq_id_text) if eq_id_text.isdigit() else None,
                        eq_var.get(), '', None)
            counter['n'] += 1
            key = f"row{counter['n']}"
            selected[key] = {
                'eq': eq,
                'part_id': int(part_id) if part_id.isdigit() else None,
                'name': part_name, 'number': rec('part_number'),
                'effect': effect,
            }
            target_tree.insert('', tk.END, iid=key,
                               values=(eq_var.get(), part_name))
        elif equipment:
            eq_var.set(equipment[0][1])
            load_parts()
        refresh_hours()

        def save():
            date_input = date_entry.get().strip()
            iso = self._to_iso_date(date_input)
            if not iso:
                self._repairs_status("Укажите дату ремонта: ДД.ММ.ГГГГ",
                                     error=True)
                return
            if not selected:
                self._repairs_status(
                    "Перенесите запчасть из списка в таблицу «В журнал»",
                    error=True)
                return
            if is_edit and len(selected) != 1:
                self._repairs_status(
                    "Для правки выберите одну запчасть в таблице «В журнал»",
                    error=True)
                return
            reason = reason_entry.get().strip()
            work_type = work_entry.get().strip() or WORK_TYPES[0]
            fio = fio_entry.get().strip()
            journal_text = {'document': doc_entry.get().strip(),
                            'note': note_entry.get().strip()}
            try:
                if is_edit:
                    info = next(iter(selected.values()))
                    if not info['part_id']:
                        self._repairs_status(
                            "Выберите запчасть оборудования для записи",
                            error=True)
                        return
                    eq = info['eq']
                    journal = repair_journal.form_values(record, rec_cols)
                    journal.update(journal_text)
                    journal['hours_before'] = (self._auto_hours_before(eq, iso)
                                               or '')
                    data = (iso, info['number'] or None,
                            self._equipment_type_by_model(eq[1]), eq[1], None,
                            work_type, reason or None, fio or None)
                    self.db.update_replacement(
                        record[0], *data,
                        equipment_id=eq[0],
                        part_id=info['part_id'],
                        effect='part',
                        extras=repair_journal.extras(journal))
                    saved = 1
                else:
                    for info in selected.values():
                        eq = info['eq']
                        if info['part_id']:
                            self.db.replace_equipment_part(
                                eq[0], info['part_id'], iso)
                        extras = dict(journal_text)
                        extras['hours_before'] = (self._auto_hours_before(eq, iso)
                                                  or '')
                        data = (
                            iso, info['number'] or None,
                            self._equipment_type_by_model(eq[1]), eq[1], None,
                            work_type, reason or None, fio or None)
                        self.db.add_replacement(
                            grp[0], *data,
                            equipment_id=eq[0] if eq[0] else None,
                            part_id=info['part_id'],
                            effect='part' if info['part_id'] else '',
                            extras=repair_journal.extras(extras))
                    saved = len(selected)
            except Exception as e:
                self._repairs_status(f"Ошибка сохранения: {e}", error=True)
                return
            close_editor()
            self.load_replacements()
            self.load_home()
            self.sync_excel(silent=True)
            self._repairs_status(
                f"Записей сохранено: {saved}. Ремонтный журнал обновлён.")

        buttons = tk.Frame(editor)
        buttons.pack(fill=tk.X, pady=(6, 0))
        self._btn(buttons, "💾 Сохранить", save, color='success',
                  font_size=10, padx=18).pack(side=tk.LEFT, padx=6)
        self._btn(buttons, "✖ Отмена", close_editor,
                  color='danger', font_size=10, padx=18).pack(side=tk.LEFT, padx=6)

        delete_hint = tk.Label(editor, text="", font=("Arial", 8), fg="#c62828")
        delete_hint.pack(anchor=tk.W, padx=10)
        if is_edit:
            delete_armed = {'yes': False}
            repl_id = int(repair_journal.value(
                record, 'id', repair_journal.RECORD_COLUMNS))

            def ask_delete():
                if not delete_armed['yes']:
                    delete_armed['yes'] = True
                    delete_hint.config(
                        text=f"Нажмите ещё раз, чтобы удалить запись №{repl_id}")
                    delete_btn.config(text="✖ Подтвердить удаление")
                    return
                if self._delete_repair_record(repl_id):
                    close_editor()

            delete_btn = self._btn(buttons, "🗑 Удалить запись", ask_delete,
                                   color='danger', font_size=10, padx=12)
            delete_btn.pack(side=tk.LEFT, padx=6)

    def edit_replacement(self):
        """Правка выбранной записи — во встроенной форме журнала."""
        selected = self.repairs_tree.selection()
        if not selected:
            self._repairs_status("Выберите запись в журнале", error=True)
            return
        record = self.db.get_replacement(int(selected[0]))
        if not record:
            self._repairs_status("Запись не найдена в базе", error=True)
            return
        self._open_repair_dialog(record)

    def _delete_repair_record(self, repl_id):
        """Удалить запись журнала и отменить её влияние на срок службы."""
        rec_cols = repair_journal.RECORD_COLUMNS
        det_cols = repair_journal.DETAILED_COLUMNS
        record = self.db.get_replacement(repl_id)
        effect = (repair_journal.value(record, 'effect', rec_cols)
                  if record else '')
        part = (repair_journal.value(record, 'part_name', det_cols)
                or repair_journal.value(record, 'part_number', rec_cols)
                or 'запись') if record else 'запись'
        try:
            restored = self.db.revert_replacement_effect(repl_id)
        except AttributeError:
            restored = ''
        except Exception as e:
            self._repairs_status(f"Ошибка удаления: {e}", error=True)
            return False
        try:
            self.db.delete_replacement(repl_id)
        except Exception as e:
            self._repairs_status(f"Ошибка удаления: {e}", error=True)
            return False
        self.load_replacements()
        self.load_home()
        self.sync_excel(silent=True)
        note = f", {restored}" if restored else ""
        effect_note = " (сброс срока отменён)" if effect else ""
        self._repairs_status(
            f"Запись №{repl_id} («{part}») удалена{effect_note}{note}")
        return True


    # === РАЗДЕЛ «ИНФОРМАЦИЯ ПО ОТКАЗАМ» ===

    def setup_failures_tab(self):
        """Экран «Информация по отказам»: список отказов текущего ГРП."""
        select_frame = tk.Frame(self.failures_tab)
        select_frame.pack(pady=10)

        tk.Label(select_frame, text="Текущий ГРП:", font=("Arial", 10, "bold")).pack(side=tk.LEFT, padx=5)
        self.failures_grp_label = tk.Label(select_frame, text="—", font=("Arial", 10, "bold"), fg="#546E7A")
        self.failures_grp_label.pack(side=tk.LEFT, padx=8)

        self._btn(select_frame, "➕ Добавить отказ", self.add_failure, color='success', font_size=9, padx=10).pack(side=tk.LEFT, padx=5)
        self._btn(select_frame, "✏ Редактировать", self.edit_failure, color='warning', font_size=9, padx=10).pack(side=tk.LEFT, padx=5)
        self._btn(select_frame, "🗑 Удалить", self.delete_failure, color='danger', font_size=9, padx=10).pack(side=tk.LEFT, padx=5)
        self._btn(select_frame, "📷 Открыть фото", self.open_failure_photo, color='info', font_size=9, padx=10).pack(side=tk.LEFT, padx=5)

        table_frame = tk.LabelFrame(self.failures_tab, text="Информация по отказам",
                                    padx=10, pady=10)
        table_frame.pack(fill=tk.BOTH, expand=True, padx=10, pady=10)

        # Графы и их порядок — в core.failure_log: тот же список читает строка
        # выборки, поэтому подписи и порядок не разъезжаются.
        columns = ("№",) + tuple(label for _key, label, _width
                                 in failure_log.TABLE_COLUMNS)
        col_widths = {"№": 38}
        col_widths.update({label: width for _key, label, width
                           in failure_log.TABLE_COLUMNS})
        self.failures_tree = self._scroll_table(table_frame, columns,
                                                col_widths, height=12)

        tk.Label(self.failures_tab,
                 text="💡 Отказы хранятся в БД по каждому ГРП.\n"
                      "В примечания вписывают номер акта и рекомендации, а снимок "
                      "прикладывают кнопкой — фото хранится вместе с записью.",
                 fg="#6c757d", font=("Arial", 9), justify=tk.CENTER).pack(pady=5)

    def load_failures(self):
        """Заполнить таблицу отказов текущего ГРП (свежие сверху)."""
        grp = self._current_grp()
        if grp is None:
            return None
        grp_id, grp_name = grp[0], grp[1]
        self.failures_grp_label.config(text=grp_name)

        for row in self.failures_tree.get_children():
            self.failures_tree.delete(row)

        rows = self.db.get_failures_by_grp(grp_id)
        for number, row in enumerate(rows, start=1):
            # Идентификатор записи — в iid строки: в графах его нет, первой
            # графой идёт номер записи.
            self.failures_tree.insert('', tk.END, iid=str(row[0]),
                                      values=[number] + failure_log.table_cells(row))

        photos = sum(1 for row in rows if failure_log.has_photo(row))
        extra = f", с фото: {photos}" if photos else ""
        self.statusbar.config(
            text=f"Отказы ГРП «{grp_name}» (#{grp_id}): {len(rows)} записей{extra}")
        return grp_id

    def _selected_failure(self):
        """Запись об отказе, выбранная в таблице (или None с предупреждением)."""
        selected = self.failures_tree.selection()
        if not selected:
            messagebox.showwarning("Внимание", "Выберите отказ из списка!")
            return None
        return int(selected[0])

    def add_failure(self):
        """Кнопка «➕ Добавить отказ»: всплывающее окно новой записи."""
        grp = self._current_grp()
        if grp is None:
            return
        self._failure_dialog(grp[0], grp[1])

    def edit_failure(self):
        """Кнопка «✏ Редактировать»: правка выбранной записи об отказе."""
        grp = self._current_grp()
        if grp is None:
            return
        failure_id = self._selected_failure()
        if failure_id is None:
            return
        # Запись берётся из базы целиком: в таблице нет отметки о фото, без
        # неё правка потеряла бы приложенный снимок.
        record = self.db.get_failure(failure_id)
        if not record:
            messagebox.showerror("Ошибка", f"Запись #{failure_id} не найдена в базе.")
            return
        self._failure_dialog(grp[0], grp[1], record)

    def delete_failure(self):
        """Кнопка «🗑 Удалить»: удаление выбранного отказа вместе с фото."""
        selected = self.failures_tree.selection()
        if not selected:
            messagebox.showwarning("Внимание", "Выберите отказ из списка!")
            return
        failure_id = int(selected[0])
        # Номера граф считаются по описанию отказов, а не пишутся числом:
        # порядок граф задан заказчиком и может меняться.
        values = self.failures_tree.item(selected[0])['values']
        number = values[0]
        event = values[failure_log.table_index('event_type')]
        if not messagebox.askyesno(
                "Подтверждение",
                f"Удалить отказ №{number} «{event}»?\n\n"
                f"Приложенное фото будет удалено вместе с записью."):
            return
        self.db.delete_failure(failure_id)
        self.load_failures()
        self.statusbar.config(text=f"Отказ №{number} ('{event}') удалён")

    def open_failure_photo(self):
        """Кнопка «📷 Открыть фото»: показать снимок выбранного отказа."""
        failure_id = self._selected_failure()
        if failure_id is None:
            return
        data = self.db.get_failure_photo(failure_id)
        if not data:
            messagebox.showinfo("Фото", "К этому отказу фото не приложено.")
            return
        self._open_attached(data, failure_id)
        self.statusbar.config(
            text=f"Фото отказа №{self.failures_tree.item(str(failure_id))['values'][0]} "
                 f"открыто во внешней программе")

    @staticmethod
    def _open_attached(data: bytes, failure_id: int) -> str:
        """Показать приложенный файл во внешней программе.

        Фото хранится в базе, а система открывает файл с диска и по
        расширению выбирает программу. Поэтому на время просмотра данные
        пишутся во временный файл, а расширение определяется по содержимому:
        имя приложенного файла в базе не хранится.
        """
        path = os.path.join(
            tempfile.gettempdir(),
            f'grp_failure_{failure_id}{failure_log.photo_extension(data)}')
        with open(path, 'wb') as handle:
            handle.write(data)
        os.startfile(path)          # Windows: открыть программой по умолчанию
        return path

    def _failure_dialog(self, grp_id: int, grp_name: str,
                        record: Optional[tuple] = None):
        """Окно добавления/редактирования отказа. record — строка из БД или None."""
        window = Toplevel(self.root)
        window.title(f"Отказ — ГРП {grp_name}")
        window.transient(self.root)
        window.grab_set()

        is_edit = record is not None
        failure_id = record[0] if is_edit else None
        title = "✏ Редактирование отказа" if is_edit else "➕ Добавление отказа"
        tk.Label(window, text=f"{title}\nГРП #{grp_id}: {grp_name}",
                 font=("Arial", 12, "bold"), fg="#546E7A").pack(pady=10)

        body = tk.Frame(window)
        body.pack(fill=tk.BOTH, expand=True, padx=12)

        # Поля строятся по описанию отказов (core.failure_log): подписи,
        # порядок и виды полей заданы там же, где графы таблицы.
        current = failure_log.form_values(record) if is_edit else {}
        entries = {}
        for row, (key, label, kind, hint) in enumerate(failure_log.FORM_FIELDS):
            tk.Label(body, text=f"{label}:", font=("Arial", 10)).grid(
                row=row, column=0, sticky=tk.W, pady=5)
            if kind == 'criticality':
                widget = ttk.Combobox(body, width=32, state='readonly',
                                      values=('',) + failure_log.CRITICALITY_LEVELS)
            elif kind == 'yes_no':
                widget = ttk.Combobox(body, width=32, state='readonly',
                                      values=('',) + failure_log.YES_NO)
            elif kind == 'choice':
                widget = ttk.Combobox(body, width=32,
                                      values=failure_log.EVENT_TYPES)
            elif kind == 'date':
                widget = DateEntry(body, width=34)
            else:
                widget = tk.Entry(body, width=34)
            text = current.get(key, '')
            if not is_edit and key == 'document':
                text = failure_log.DEFAULT_DOCUMENT
            if isinstance(widget, ttk.Combobox):
                widget.set(text)
            else:
                widget.insert(0, text)
            widget.grid(row=row, column=1, sticky=tk.W, pady=5)
            tk.Label(body, text=hint, font=("Arial", 8),
                     fg="#6c757d").grid(row=row, column=2, sticky=tk.W, padx=6)
            entries[key] = widget

        # === Фото записи ===
        # Байты читаются из базы только при показе и при сохранении: держать
        # снимок в памяти формы незачем, а 'changed' отмечает, что его
        # тронули, — иначе сохранение текста перезаписало бы фото пустотой.
        photo = {'data': None, 'changed': False}
        photo_frame = tk.LabelFrame(window, text="📷 Фото отказа",
                                    font=("Arial", 10, "bold"), padx=10, pady=6)
        photo_frame.pack(fill=tk.X, padx=12, pady=(8, 0))

        def photo_state() -> str:
            if photo['changed']:
                data = photo['data']
                if data is None:
                    return 'фото будет убрано'
                return f'приложено ({len(data) // 1024 + 1} КБ) — сохранится с записью'
            if is_edit and failure_log.has_photo(record):
                return 'фото приложено'
            return 'фото не приложено'

        photo_label = tk.Label(photo_frame, text=photo_state(),
                               font=("Arial", 9), fg="#546E7A")

        def attach_photo():
            path = filedialog.askopenfilename(
                title="Выберите фото отказа", parent=window,
                filetypes=[("Изображения", "*.png *.jpg *.jpeg *.gif *.bmp *.webp"),
                           ("Скан акта (PDF)", "*.pdf"),
                           ("Все файлы", "*.*")])
            if not path:
                return
            try:
                with open(path, 'rb') as handle:
                    data = handle.read()
            except OSError as e:
                messagebox.showerror("Ошибка",
                                     f"Не удалось прочитать файл:\n{e}",
                                     parent=window)
                return
            photo['data'] = data
            photo['changed'] = True
            photo_label.config(text=photo_state())

        def remove_photo():
            attached = (photo['data'] is not None if photo['changed']
                        else bool(is_edit and failure_log.has_photo(record)))
            if not attached:
                messagebox.showinfo("Фото", "К отказу фото не приложено.",
                                    parent=window)
                return
            photo['data'] = None
            photo['changed'] = True
            photo_label.config(text=photo_state())

        def view_photo():
            if photo['changed']:
                data = photo['data']
            else:
                data = self.db.get_failure_photo(failure_id) if is_edit else None
            if not data:
                messagebox.showinfo("Фото", "К отказу фото не приложено.",
                                    parent=window)
                return
            self._open_attached(data, failure_id or 0)

        self._btn(photo_frame, "📷 Приложить фото", attach_photo,
                  color='info', font_size=9, padx=8).pack(side=tk.LEFT, padx=4)
        self._btn(photo_frame, "👁 Посмотреть", view_photo,
                  color='info', font_size=9, padx=8).pack(side=tk.LEFT, padx=4)
        self._btn(photo_frame, "🗑 Убрать фото", remove_photo,
                  color='danger', font_size=9, padx=8).pack(side=tk.LEFT, padx=4)
        photo_label.pack(side=tk.LEFT, padx=10)

        def save():
            entered = {key: widget.get().strip()
                       for key, widget in entries.items()}
            # Слова в графах проверяются: «средняя (устранено)» в графе
            # критичности неотличимо от описки.
            try:
                entered['event_type'] = failure_log.parse_event(entered['event_type'])
                entered['criticality'] = failure_log.parse_criticality(
                    entered['criticality'])
                entered['resolved'] = failure_log.parse_resolved(entered['resolved'])
            except failure_log.FailureError as e:
                messagebox.showerror("Ошибка", str(e), parent=window)
                return
            # Дату храним в ISO: по ней список показывает свежие отказы сверху.
            raw_date = entered['detected_date']
            entered['detected_date'] = self._to_iso_date(raw_date) or raw_date

            values = failure_log.values(entered)
            try:
                if is_edit:
                    self.db.update_failure(failure_id, values)
                    target = failure_id
                else:
                    target = self.db.add_failure(grp_id, values)
                if photo['changed']:
                    self.db.set_failure_photo(target, photo['data'])
            except Exception as e:
                messagebox.showerror("Ошибка", str(e), parent=window)
                return

            window.destroy()
            self.load_failures()
            note = ""
            if photo['changed']:
                note = ", фото приложено" if photo['data'] else ", фото убрано"
            self.statusbar.config(
                text=f"{'Отказ изменён' if is_edit else 'Отказ добавлен'}"
                     f" — ГРП «{grp_name}»{note}")

        btn_frame = tk.Frame(window)
        btn_frame.pack(pady=10)
        self._btn(btn_frame, "💾 Сохранить", save, color='success',
                  font_size=10, padx=20).pack(side=tk.LEFT, padx=10)
        self._btn(btn_frame, "❌ Отмена", window.destroy, color='danger',
                  font_size=10, padx=20).pack(side=tk.LEFT, padx=10)
        fit_window(window, min_width=820, min_height=580)

    def sync_excel(self, silent: bool = False):
        """Перезаписать файл «Замены.xlsx» из БД."""
        try:
            filename = excel_sync.sync_replacements_workbook(self.db)
            self.statusbar.config(text=f"Excel обновлён: {os.path.basename(filename)}")
            return filename
        except Exception as e:
            msg = f"Не удалось обновить файл Excel:\n{e}"
            if silent:
                self.statusbar.config(text=f"⚠️ {msg}")
            else:
                messagebox.showwarning("Excel", msg)
            return None

    def _build_excel_sync(self, frame):
        """Экран обновления файла «Замены.xlsx»."""
        path = excel_sync.default_filename()
        card = tk.LabelFrame(frame, text="📤 Обновить файл Excel",
                             font=("Arial", 10, "bold"), padx=14, pady=10)
        card.pack(fill=tk.X, padx=12, pady=12)

        tk.Label(card, text="Листы «Ремонт …» пересоздаются из базы: по листу "
                            "на каждый рабочий ГРП.",
                 font=("Arial", 11, "bold"), fg="#546E7A", anchor=tk.W).pack(anchor=tk.W)
        tk.Label(card, text=f"Файл: {path}", font=("Arial", 9), fg="#6c757d",
                 anchor=tk.W, wraplength=860, justify=tk.LEFT).pack(anchor=tk.W, pady=(6, 2))
        tk.Label(card, text="Посторонние листы файла сохраняются; каталог "
                            "оборудования в файл не пишется.",
                 font=("Arial", 9), fg="#6c757d", anchor=tk.W).pack(anchor=tk.W)

        self._excel_status = tk.Label(card, text="", font=("Arial", 10, "bold"),
                                      fg="#546E7A", anchor=tk.W)
        self._excel_status.pack(anchor=tk.W, pady=(8, 0))

        def run():
            filename = self.sync_excel()
            self._excel_status.config(
                text=(f"✅ Обновлено: {os.path.basename(filename)}"
                      if filename else "⚠️ Не удалось обновить файл"),
                fg="#2E7D32" if filename else "#C62828")

        buttons = tk.Frame(frame)
        buttons.pack(fill=tk.X, padx=12, pady=6)
        self._btn(buttons, "📤 Обновить файл Excel", run, color='indigo',
                  font_size=10, padx=20).pack(side=tk.LEFT)

    def view_excel_sync(self):
        """Экран синхронизации журнала замен с файлом Excel."""
        self._dynamic_view('excel', self._build_excel_sync)
        self.show_view('excel')
        self.statusbar.config(text="Обновление файла Excel")

    def _save_equipment(self, grp_id: int, items) -> tuple:
        """Записать набранное в форме ГРП оборудование.

        Возвращает (единиц оборудования, привязанных запчастей): запчасти
        берутся из каталога по названию модели, дальше их срок считает расчёт.
        """
        linked = 0
        for item in items:
            equip_id = self.db.add_equipment(
                grp_id, item['name'], item['install_date'],
                item.get('removal_date') or None,
                details=equipment_card.details(item))
            linked += self._auto_link_parts_from_catalog(equip_id, item['name'])
        return len(items), linked

    def _sync_equipment(self, grp_id: int, items, original) -> str:
        """Привести состав оборудования ГРП к набранному в форме правки.

        original — оборудование на момент открытия формы. Убранное оборудование
        удаляется только после подтверждения: вместе с ним уходит его состав
        запчастей.
        """
        originals = {row[0]: row for row in original}
        kept, added, changed = set(), 0, 0
        for item in items:
            equip_id = item['id']
            row = originals.get(equip_id)
            if row is None:
                new_id = self.db.add_equipment(
                    grp_id, item['name'], item['install_date'],
                    item.get('removal_date') or None,
                    details=equipment_card.details(item))
                self._auto_link_parts_from_catalog(new_id, item['name'])
                added += 1
                continue
            kept.add(equip_id)
            was = (row[1], row[2], row[3] or None, equipment_card.values(row))
            now = (item['name'], item['install_date'],
                   item.get('removal_date') or None, equipment_card.details(item))
            if now != was:
                self.db.update_equipment(
                    equip_id, item['name'], item['install_date'],
                    item.get('removal_date') or None,
                    details=equipment_card.details(item))
                changed += 1

        removed = [row for row in original if row[0] not in kept]
        if removed:
            names = "\n".join(f"• {row[1]}" for row in removed)
            if messagebox.askyesno(
                    "Подтверждение",
                    f"Убрать из ГРП оборудование:\n{names}\n\n"
                    f"Вместе с ним удалится его состав запчастей."):
                for row in removed:
                    self.db.delete_equipment(row[0])
            else:
                removed = []

        done = []
        if added:
            done.append(f"добавлено: {added}")
        if changed:
            done.append(f"изменено: {changed}")
        if removed:
            done.append(f"убрано: {len(removed)}")
        return ", ".join(done) if done else "состав не изменился"

    def _build_grp_form(self, frame, grp_data=None):
        """Форма ГРП в основном окне: паспорт объекта.

        grp_data — строка ГРП из базы при редактировании, None при создании.
        Оборудование добавляется отдельно на рабочем экране выбранного ГРП.
        """
        editing = grp_data is not None
        grp_id = grp_data[0] if editing else None
        values = grp_passport.values(grp_data) if editing else {}

        btn_frame = tk.Frame(frame)
        btn_frame.pack(side=tk.BOTTOM, pady=14)

        tk.Label(frame, text=(f"✏ Редактирование ГРП #{grp_id}" if editing
                              else "🏗️ Новый ГРП"),
                 font=("Arial", 14, "bold"), fg="#546E7A").pack(pady=(14, 8))

        form = tk.Frame(frame)
        form.pack(fill=tk.X, padx=16, pady=6)
        form.grid_columnconfigure(1, weight=1)

        def field(row, label, width=20, initial=''):
            tk.Label(form, text=label, font=("Arial", 10)).grid(
                row=row, column=0, sticky=tk.W, pady=5)
            entry = tk.Entry(form, width=width)
            if initial:
                entry.insert(0, initial)
            entry.grid(row=row, column=1, pady=5)
            return entry

        type_entry = field(0, "Тип объекта:", 35, grp_data[1] if editing else '')
        lines_entry = field(1, "Количество линий редуцирования:",
                            initial=str(grp_data[2]) if editing else '')

        tk.Label(form, text="Сведения о ГРП (паспорт объекта)",
                 font=("Arial", 11, "bold"), fg="#546E7A").grid(
            row=2, column=0, columnspan=4, sticky=tk.W, pady=(12, 2))
        passport_holder = tk.Frame(form)
        passport_holder.grid(row=3, column=0, columnspan=4, sticky='ew',
                             pady=(0, 4))
        passport_widgets = _grp_passport_form(passport_holder, values=values)

        def read_fields():
            """Поля формы → (тип, линии) или None."""
            grp_type = type_entry.get().strip()
            if not grp_type:
                messagebox.showerror("Ошибка", "Введите тип объекта!")
                return None
            try:
                lines = int(lines_entry.get().strip())
            except ValueError:
                messagebox.showerror("Ошибка", "Количество линий — целое число!")
                return None
            return grp_type, lines

        def save():
            try:
                fields = read_fields()
                if fields is None:
                    return
                grp_type, lines = fields
                # Старые колонки actual_life/design_life больше не показываем,
                # но при правке сохраняем их значения, чтобы не терять данные.
                actual = grp_data[3] if editing else 0
                design = grp_data[4] if editing else 0
                passport = {**values, **_grp_passport_values(passport_widgets)}

                if editing:
                    self.db.update_grp(grp_id, grp_type, lines, actual, design,
                                       passport=passport)
                    self.set_current_grp(grp_id)
                    self.statusbar.config(text=f"ГРП #{grp_id} обновлён")
                    messagebox.showinfo("Успех", "ГРП обновлён!")
                    return

                new_id = self.db.add_grp(grp_type, lines, actual, design,
                                         passport=passport)
                self.set_current_grp(new_id)
                self.statusbar.config(text=f"Создан ГРП: {grp_type}")
                messagebox.showinfo("Успех", "ГРП создан и сохранён!")
            except DurationError as e:
                messagebox.showerror("Ошибка", str(e))
            except Exception as e:
                messagebox.showerror("Ошибка", str(e))

        self._btn(btn_frame, "💾 Сохранить", save, color='success',
                  font_size=10, padx=20).pack(side=tk.LEFT, padx=10)
        self._btn(btn_frame, "✖ Закрыть", self.choose_grp,
                  color='neutral', font_size=10, padx=20).pack(side=tk.LEFT, padx=10)

    def _back_to_grp(self):
        """Вернуться с формы ГРП на рабочий экран."""
        self.show_view("grp")
        self.load_home()

    def add_grp(self):
        """Экран создания ГРП."""
        self._dynamic_view('grp_new', lambda frame: self._build_grp_form(frame),
                           scroll=True)
        self.show_view('grp_new')
        self.statusbar.config(text="Новый ГРП: заполните поля")

    def edit_grp(self):
        """Экран редактирования текущего ГРП."""
        grp = self._current_grp()
        if grp is None:
            return
        self._open_edit_grp(grp[0])

    def delete_grp(self):
        """Экран списка ГРП (управление/удаление)."""
        self.choose_grp()

    def view_equipment(self):
        """Показать оборудование и запчасти в главном окне (выбранный ГРП)."""
        if self._current_grp() is None:
            return
        self.show_view("grp")
        self.load_home()
        self.statusbar.config(text=f"Оборудование и запчасти ГРП «{self.current_grp_name}»")

    def _export_grp_word(self, grp_id: int, grp_name: str):
        """Диалог сохранения и сборка .docx по текущему ГРП."""
        filename = filedialog.asksaveasfilename(
            defaultextension=".docx",
            filetypes=[("Word документы", "*.docx")],
            initialfile="Отчёт_ГРП.docx"
        )
        if not filename:
            return

        try:
            saved = word_report_pg.generate_grp_docx(
                self.db, grp_id, grp_name, filename)
            messagebox.showinfo("Успех", f"Отчёт по ГРП «{grp_name}» сохранён:\n{saved}")
            self.statusbar.config(text=f"Word-отчёт по ГРП {grp_name} сохранён")
        except Exception as e:
            messagebox.showerror("Ошибка", f"Не удалось сформировать отчёт:\n{e}")

    def _build_report(self, frame, grp_id: int, grp_name: str):
        """Экран отчёта: что попадёт в документ, и кнопка его сборки."""
        card = tk.LabelFrame(frame, text="📏 Отчёт по ГРП (Word)",
                             font=("Arial", 10, "bold"), padx=14, pady=10)
        card.pack(fill=tk.X, padx=12, pady=(12, 6))

        tk.Label(card, text=f"ГРП «{grp_name}»  (ID={grp_id})",
                 font=("Arial", 13, "bold"), fg="#546E7A", anchor=tk.W).pack(anchor=tk.W)

        equipment = self.db.get_equipment_by_grp(grp_id)
        checks = self.db.get_diagnostic_checks(grp_id)
        rows = [
            ("Шаблон", "Технический отчёт, протокол и акт — по файлу «Грп пример отчета.docx»"),
            ("Раздел 1", "Исходные данные: паспорт, оборудование и давления из диагностики"),
            ("Разделы 2-4", "Диагностирование, заключение и рекомендации"),
            ("Оборудование", f"{len(equipment)} ед."),
            ("Проверок", f"{len(checks)}"),
            ("Записей в ремонтном журнале", f"{self.db.count_replacements_by_grp(grp_id)}"),
        ]
        for name, value in rows:
            line = tk.Frame(card)
            line.pack(fill=tk.X, pady=1)
            tk.Label(line, text=name + ':', font=("Arial", 9, "bold"),
                     width=20, anchor=tk.W).pack(side=tk.LEFT)
            tk.Label(line, text=value, font=("Arial", 9), anchor=tk.W,
                     wraplength=760, justify=tk.LEFT).pack(side=tk.LEFT)

        buttons = tk.Frame(frame)
        buttons.pack(fill=tk.X, padx=12, pady=6)
        self._btn(buttons, "📄 Сформировать Word-отчёт",
                  lambda: self._export_grp_word(grp_id, grp_name),
                  color='success', font_size=10, padx=20).pack(side=tk.LEFT)
        self._btn(buttons, "✖ Закрыть", self._back_to_grp, color='danger',
                  font_size=10, padx=20).pack(side=tk.LEFT, padx=8)

    def view_report(self):
        """Экран формирования Word-отчёта по выбранному ГРП."""
        grp = self._current_grp()
        if grp is None:
            return
        self._dynamic_view(
            'report', lambda frame: self._build_report(frame, grp[0], grp[1]))
        self.show_view('report')
        self.statusbar.config(text=f"Отчёт по ГРП «{grp[1]}»")

    # === РАЗДЕЛ «ТЕХНИЧЕСКОЕ ДИАГНОСТИРОВАНИЕ» (ПРОТОКОЛ ПРОВЕРОК) ===

    def setup_diagnostics_tab(self):
        """Экран «Техническое диагностирование»: протокол проверок текущего ГРП."""
        select_frame = tk.Frame(self.diagnostics_tab)
        select_frame.pack(pady=10)

        tk.Label(select_frame, text="Текущий ГРП:", font=("Arial", 10, "bold")).pack(side=tk.LEFT, padx=5)
        self.diagnostics_grp_label = tk.Label(select_frame, text="—", font=("Arial", 10, "bold"), fg="#546E7A")
        self.diagnostics_grp_label.pack(side=tk.LEFT, padx=8)

        self._btn(select_frame, "➕ Добавить проверку", self.add_diagnostic_check,
                  color='success', font_size=9, padx=10).pack(side=tk.LEFT, padx=5)
        self._btn(select_frame, "✏ Редактировать", self.edit_diagnostic_check,
                  color='warning', font_size=9, padx=10).pack(side=tk.LEFT, padx=5)
        self._btn(select_frame, "🗑 Удалить", self.delete_diagnostic_check,
                  color='danger', font_size=9, padx=10).pack(side=tk.LEFT, padx=5)
        self._btn(select_frame, "📈 График изменений", self.open_diagnostics_chart,
                  color='info', font_size=9, padx=10).pack(side=tk.LEFT, padx=5)

        # Фильтр работает по уже загруженным проверкам: смена оборудования,
        # параметра или дат перерисовывает таблицу без запроса к базе.
        filter_frame = tk.Frame(self.diagnostics_tab)
        filter_frame.pack(fill=tk.X, padx=10, pady=(4, 0))

        tk.Label(filter_frame, text="Оборудование:", font=("Arial", 10)).pack(side=tk.LEFT)
        self.diag_equipment_var = tk.StringVar(value=ALL_EQUIPMENT)
        self.diag_equipment_combo = ttk.Combobox(
            filter_frame, textvariable=self.diag_equipment_var, state='readonly',
            width=24, values=[ALL_EQUIPMENT])
        self.diag_equipment_combo.pack(side=tk.LEFT, padx=(5, 12))
        self.diag_equipment_combo.bind('<<ComboboxSelected>>',
                                       lambda _e: self._refresh_diagnostics_view())

        tk.Label(filter_frame, text="Параметр:", font=("Arial", 10)).pack(side=tk.LEFT)
        self.diag_parameter_var = tk.StringVar(value=ALL_PARAMETERS)
        self.diag_parameter_combo = ttk.Combobox(
            filter_frame, textvariable=self.diag_parameter_var, state='readonly',
            width=26, values=[ALL_PARAMETERS])
        self.diag_parameter_combo.pack(side=tk.LEFT, padx=(5, 12))
        self.diag_parameter_combo.bind('<<ComboboxSelected>>',
                                       lambda _e: self._refresh_diagnostics_view())

        tk.Label(filter_frame, text="Дата с:", font=("Arial", 10)).pack(side=tk.LEFT)
        self.diag_date_from = DateEntry(filter_frame, width=12)
        self.diag_date_from.pack(side=tk.LEFT, padx=(5, 8))
        tk.Label(filter_frame, text="по:", font=("Arial", 10)).pack(side=tk.LEFT)
        self.diag_date_to = DateEntry(filter_frame, width=12)
        self.diag_date_to.pack(side=tk.LEFT, padx=(5, 4))
        tk.Label(filter_frame, text="(ДД.ММ.ГГГГ)", fg="#6c757d",
                 font=("Arial", 8)).pack(side=tk.LEFT, padx=(0, 12))
        for entry in (self.diag_date_from, self.diag_date_to):
            entry.entry.bind('<KeyRelease>', lambda _e: self._refresh_diagnostics_view())

        self._btn(filter_frame, "✖ Сбросить фильтр",
                  self._reset_diagnostics_filter, color='neutral',
                  font_size=9, padx=8).pack(side=tk.LEFT)

        # Проверки текущего ГРП кэшируются для фильтра и графика.
        self._diag_rows = []

        table_frame = tk.LabelFrame(self.diagnostics_tab,
                                    text="Техническое диагностирование",
                                    padx=10, pady=10)
        table_frame.pack(fill=tk.BOTH, expand=True, padx=10, pady=10)

        # Графы и их порядок — в core.diagnostic_log: тот же список читает
        # строка выборки, поэтому подписи и порядок не разъезжаются.
        columns = ("№",) + tuple(label for _key, label, _width
                                 in diagnostic_log.TABLE_COLUMNS)
        col_widths = {"№": 38}
        col_widths.update({label: width for _key, label, width
                           in diagnostic_log.TABLE_COLUMNS})
        self.diag_tree = self._scroll_table(table_frame, columns, col_widths,
                                            height=12)

        tk.Label(self.diagnostics_tab,
                 text="💡 Запись — итог одной проверки одного параметра: «режим» — "
                      "значение параметра при проверке, «допуск мин/макс» — границы\n"
                      "по документации, «факт мин/макс» — что показала проверка.\n"
                      "Результат выводится по числам: факт в допуске — «норма», "
                      "вышел за границу — «отклонение от нормы».",
                 fg="#6c757d", font=("Arial", 9), justify=tk.CENTER).pack(pady=5)

    def load_diagnostics(self):
        """Заполнить таблицу проверок текущего ГРП (свежие сверху)."""
        grp = self._current_grp()
        if grp is None:
            return None
        grp_id, grp_name = grp[0], grp[1]
        self.diagnostics_grp_label.config(text=grp_name)

        self._diag_rows = list(self.db.get_diagnostic_checks(grp_id) or [])
        self._refresh_diagnostics_values()
        self._refresh_diagnostics_view()
        return grp_id

    def _refresh_diagnostics_values(self):
        """Списки оборудования и параметров в фильтре — из самих проверок."""
        equipment = sorted({diagnostic_log.value(row, 'equipment')
                            for row in self._diag_rows} - {''})
        parameters = sorted({diagnostic_log.value(row, 'parameter')
                             for row in self._diag_rows} - {''})

        equipment_values = [ALL_EQUIPMENT] + equipment
        self.diag_equipment_combo.config(values=equipment_values)
        if self.diag_equipment_var.get() not in equipment_values:
            self.diag_equipment_var.set(ALL_EQUIPMENT)

        parameter_values = [ALL_PARAMETERS] + parameters
        self.diag_parameter_combo.config(values=parameter_values)
        if self.diag_parameter_var.get() not in parameter_values:
            self.diag_parameter_var.set(ALL_PARAMETERS)

    def _refresh_diagnostics_view(self):
        """Показать проверки под текущий фильтр оборудования, параметра и дат."""
        tree = self.diag_tree
        tree.delete(*tree.get_children())

        equipment = self.diag_equipment_var.get()
        parameter = self.diag_parameter_var.get()
        matched = diagnostic_log.filter_checks(
            self._diag_rows,
            '' if equipment == ALL_EQUIPMENT else equipment,
            '' if parameter == ALL_PARAMETERS else parameter,
            self._filter_date(self.diag_date_from),
            self._filter_date(self.diag_date_to))

        for number, row in enumerate(matched, start=1):
            # Идентификатор записи — в iid строки: в графах его нет, первой
            # графой идёт номер записи.
            tree.insert('', tk.END, iid=str(row[0]),
                        values=[number] + diagnostic_log.table_cells(row))

        grp = self._current_grp()
        grp_name = grp[1] if grp else ''
        grp_id = grp[0] if grp else ''
        total = len(self._diag_rows)
        shown = (f"{total} записей" if len(matched) == total
                 else f"{len(matched)} из {total} записей")
        self.statusbar.config(
            text=f"Техническое диагностирование ГРП «{grp_name}» (#{grp_id}): "
                 f"{shown}")

    def _reset_diagnostics_filter(self):
        """Снять фильтр оборудования, параметра и дат — показать всё."""
        self.diag_equipment_var.set(ALL_EQUIPMENT)
        self.diag_parameter_var.set(ALL_PARAMETERS)
        self.diag_date_from.delete(0, tk.END)
        self.diag_date_to.delete(0, tk.END)
        self._refresh_diagnostics_view()

    def open_diagnostics_chart(self):
        """Окно графика изменений проверяемого параметра по датам."""
        grp = self._current_grp()
        if grp is None:
            return
        rows = getattr(self, '_diag_rows', [])
        if not rows:
            messagebox.showinfo("График изменений",
                                "У этого ГРП ещё нет записей диагностирования.")
            return
        DiagnosticsChartWindow(self.root, rows, grp[1])

    def _selected_diagnostic_check(self):
        """Запись проверки, выбранная в таблице (или None с предупреждением)."""
        selected = self.diag_tree.selection()
        if not selected:
            messagebox.showwarning("Внимание", "Выберите проверку из списка!")
            return None
        return int(selected[0])

    def add_diagnostic_check(self):
        """Кнопка «➕ Добавить проверку»: всплывающее окно новой записи."""
        grp = self._current_grp()
        if grp is None:
            return
        self._diagnostic_check_dialog(grp[0], grp[1])

    def edit_diagnostic_check(self):
        """Кнопка «✏ Редактировать»: правка выбранной проверки."""
        grp = self._current_grp()
        if grp is None:
            return
        check_id = self._selected_diagnostic_check()
        if check_id is None:
            return
        record = self.db.get_diagnostic_check(check_id)
        if not record:
            messagebox.showerror("Ошибка",
                                 f"Запись #{check_id} не найдена в базе.")
            return
        self._diagnostic_check_dialog(grp[0], grp[1], record)

    def delete_diagnostic_check(self):
        """Кнопка «🗑 Удалить»: удаление выбранной проверки."""
        selected = self.diag_tree.selection()
        if not selected:
            messagebox.showwarning("Внимание", "Выберите проверку из списка!")
            return
        check_id = int(selected[0])
        # Номера граф считаются по описанию проверок, а не пишутся числом:
        # порядок граф задан заказчиком и может меняться.
        values = self.diag_tree.item(selected[0])['values']
        number = values[0]
        parameter = values[diagnostic_log.table_index('parameter')]
        if not messagebox.askyesno(
                "Подтверждение",
                f"Удалить проверку №{number} «{parameter}»?"):
            return
        self.db.delete_diagnostic_check(check_id)
        self.load_diagnostics()
        self.statusbar.config(
            text=f"Проверка №{number} ('{parameter}') удалена")

    def _diagnostic_check_dialog(self, grp_id: int, grp_name: str,
                                 record: Optional[tuple] = None):
        """Окно добавления/редактирования проверки. record — строка из БД или None."""
        window = Toplevel(self.root)
        window.title(f"Техническое диагностирование — ГРП {grp_name}")
        window.transient(self.root)
        window.grab_set()

        is_edit = record is not None
        check_id = record[0] if is_edit else None
        title = "✏ Редактирование проверки" if is_edit else "➕ Добавление проверки"
        tk.Label(window, text=f"{title}\nГРП #{grp_id}: {grp_name}",
                 font=("Arial", 12, "bold"), fg="#546E7A").pack(pady=10)

        body = tk.Frame(window)
        body.pack(fill=tk.BOTH, expand=True, padx=12)

        # Поля строятся по описанию проверок (core.diagnostic_log): подписи,
        # порядок и виды полей заданы там же, где графы таблицы.
        current = diagnostic_log.form_values(record) if is_edit else {}
        if is_edit:
            # В базе дата лежит в ISO (по ней список ставит свежие сверху), а
            # в форме показывается как в документах — и правится тоже.
            current['check_date'] = diagnostic_log.date_text(current['check_date'])
        labels = {key: label for key, label, _kind, _hint
                  in diagnostic_log.FORM_FIELDS}
        # Оборудование выбирается из состава ГРП, но список открытый: единицу
        # могли снять, а запись проверки должна читаться и после этого.
        equipment_values = tuple(row[1] for row
                                 in self.db.get_equipment_by_grp(grp_id))
        entries = {}
        pressure_vars = {}
        for row, (key, label, kind, hint) in enumerate(diagnostic_log.FORM_FIELDS):
            tk.Label(body, text=f"{label}:", font=("Arial", 10)).grid(
                row=row, column=0, sticky=tk.W, pady=5)
            text = current.get(key, '')
            if kind in ('equipment', 'choice'):
                widget = ttk.Combobox(
                    body, width=32,
                    values=(equipment_values if kind == 'equipment'
                            else diagnostic_log.PARAMETERS))
                widget.set(text)
            elif kind == 'result':
                widget = ttk.Combobox(body, width=32, state='readonly',
                                      values=('',) + diagnostic_log.RESULTS)
                widget.set(text)
            else:
                var = tk.StringVar(value=text)
                if kind == 'date':
                    widget = DateEntry(body, width=32, textvariable=var)
                else:
                    widget = tk.Entry(body, width=34, textvariable=var)
                if kind == 'pressure':
                    pressure_vars[key] = var
            widget.grid(row=row, column=1, sticky=tk.W, pady=5)
            tk.Label(body, text=hint, font=("Arial", 8),
                     fg="#6c757d").grid(row=row, column=2, sticky=tk.W, padx=6)
            entries[key] = widget

        # Результат подставляется по числам, но выбранный вручную не
        # переписывается: выход за допуск могли признать допустимым. Помним,
        # что именно вывела программа: пока в графе стоит её значение, его
        # можно пересчитать, а вписанное человеком — нет.
        auto = {'result': ''}
        if is_edit:
            stored = current.get('result', '')
            if stored and stored == diagnostic_log.suggested_result(
                    current.get('tolerance_min'), current.get('tolerance_max'),
                    current.get('fact_min'), current.get('fact_max')):
                auto['result'] = stored

        def refresh_result(*_args):
            """Пересчитать результат по четырём числам в кПа."""
            suggested = diagnostic_log.suggested_result(
                *[pressure_vars[key].get()
                  for key in diagnostic_log.RESULT_FIELDS])
            shown = entries['result'].get()
            if shown and shown != auto['result']:
                return                      # выбрано вручную — не трогаем
            if shown != suggested:
                entries['result'].set(suggested)
            auto['result'] = suggested

        for var in pressure_vars.values():
            var.trace_add('write', refresh_result)

        tk.Label(window,
                 text="Результат: пока факт укладывается в допуск — «норма», "
                      "как только выходит за границу — «отклонение от нормы».",
                 fg="#6c757d", font=("Arial", 9), justify=tk.LEFT,
                 wraplength=680).pack(anchor=tk.W, padx=14, pady=(8, 0))

        def save():
            entered = {key: widget.get().strip()
                       for key, widget in entries.items()}
            # Числа в кПа и слова проверяются: описка в графе допуска
            # неотличима от значения, а по ней выводится результат.
            try:
                entered['parameter'] = diagnostic_log.parse_parameter(
                    entered['parameter'])
                for key in diagnostic_log.PRESSURE_FIELDS:
                    entered[key] = diagnostic_log.parse_pressure(
                        entered[key], labels[key])
                entered['result'] = diagnostic_log.parse_result(
                    entered['result'])
            except diagnostic_log.DiagnosticError as e:
                messagebox.showerror("Ошибка", str(e), parent=window)
                return
            # Дату храним в ISO: по ней список показывает свежие проверки сверху.
            raw_date = entered['check_date']
            entered['check_date'] = self._to_iso_date(raw_date) or raw_date

            values = diagnostic_log.values(entered)
            try:
                if is_edit:
                    self.db.update_diagnostic_check(check_id, values)
                else:
                    self.db.add_diagnostic_check(grp_id, values)
            except Exception as e:
                messagebox.showerror("Ошибка", str(e), parent=window)
                return

            window.destroy()
            self.load_diagnostics()
            self.statusbar.config(
                text=f"{'Проверка изменена' if is_edit else 'Проверка добавлена'}"
                     f" — ГРП «{grp_name}», {entered['parameter']}")

        btn_frame = tk.Frame(window)
        btn_frame.pack(pady=10)
        self._btn(btn_frame, "💾 Сохранить", save, color='success',
                  font_size=10, padx=20).pack(side=tk.LEFT, padx=10)
        self._btn(btn_frame, "❌ Отмена", window.destroy, color='danger',
                  font_size=10, padx=20).pack(side=tk.LEFT, padx=10)
        fit_window(window, min_width=820, min_height=560)

    def update_catalog_combo(self):
        """Обновление списка ГРП-каталогов в разделе «Каталог оборудования»."""
        grps = self.db.get_all_grp()
        catalog_grps = [g for g in grps if self._is_catalog_grp_name(g[1])]
        catalog_names = [f"{g[0]} - {g[1]}" for g in catalog_grps]
        if not catalog_names:
            catalog_names = [f"{g[0]} - {g[1]}" for g in grps]

        if hasattr(self, 'catalog_grp_combo'):
            default = next((n for n in catalog_names if 'каталог' in n.lower()),
                           catalog_names[0] if catalog_names else "")
            self.catalog_grp_combo['values'] = catalog_names
            self.catalog_grp_combo.set(default)
            self.load_catalog()

    def open_algorithms(self):
        """Показать расчёт остаточного ресурса для выбранного ГРП."""
        grp = self._current_grp()
        if grp is None:
            return

        grp_id, grp_name = grp[0], grp[1]
        equipment_data = self.db.get_equipment_by_grp(grp_id)

        if not equipment_data:
            messagebox.showinfo("Информация", "У данного ГРП нет оборудования для расчёта")
            return

        try:
            def build(frame):
                return AlgorithmsWindow(
                    self.root, self.db, grp_id, equipment_data, grp_name,
                    container=frame, on_close=self._close_algorithms)

            self._dynamic_view('algorithms', build)
            self.show_view('algorithms')
            self.statusbar.config(text=f"Расчёт остаточного ресурса для ГРП: {grp_name}")
        except Exception as e:
            messagebox.showerror("Ошибка", f"Ошибка при открытии расчёта: {e}")

    def _close_algorithms(self):
        """Вернуться с расчёта на рабочий экран ГРП."""
        self.show_view("grp")
        self.load_home()
