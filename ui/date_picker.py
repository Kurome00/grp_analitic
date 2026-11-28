"""Поле даты с кнопкой календаря.

Обычный ``tk.Entry`` требует набирать дату вручную, а форматы в программе
допускаются разные («2020-01-15», «15.01.2020», «01.2020»). Здесь рядом с
полем появляется кнопка: по нажатию открывается календарь на стандартном
модуле ``calendar``, и выбранный день записывается в поле как ДД.ММ.ГГГГ.

``DateEntry`` остаётся совместимым с ``tk.Entry`` для остального кода: методы
``get``, ``insert``, ``delete`` и ``bind`` перенаправляются во внутреннее поле,
а ``grid``/``pack`` размещают всю пару «поле + кнопка».
"""
import calendar
import re
import tkinter as tk
from datetime import date

from core.lifetimes import date_key, parse_date

MONTHS = (
    'Январь', 'Февраль', 'Март', 'Апрель', 'Май', 'Июнь',
    'Июль', 'Август', 'Сентябрь', 'Октябрь', 'Ноябрь', 'Декабрь',
)
WEEKDAYS = ('Пн', 'Вт', 'Ср', 'Чт', 'Пт', 'Сб', 'Вс')

ACCENT = '#546E7A'
ACCENT_DARK = '#37474F'
CARD = '#ffffff'
MUTED = '#6c757d'
LINE = '#cfd8dc'
TODAY_BG = '#e8eef2'
_CLICK_WATCHER = None


def _dispatch_click(event):
    """Закрыть открытый календарь при клике вне его.

    Привязка ``all`` ставится один раз на всё приложение и не снимается:
    снять одну привязку из ``bind_all`` в tkinter нельзя, а снимать все
    нельзя — там могут быть чужие обработчики. Когда календарь закрыт,
    обработчик просто ничего не делает.
    """
    popup = CalendarPopup._open
    if popup is not None and not popup._closed:
        popup._on_click_anywhere(event)


def _current_date(text: str):
    """Дата из поля: полная дата, месяц или сегодняшний день."""
    parsed = parse_date(text.strip()) if text else None
    if parsed is not None:
        return parsed.date() if hasattr(parsed, 'date') else parsed
    key = date_key(text)
    if key and isinstance(key, tuple) and len(key) >= 2:
        try:
            return date(int(key[0]), int(key[1]), 1)
        except ValueError:
            pass
    return date.today()


class CalendarPopup(tk.Toplevel):
    """Небольшой календарь на месяц; выбор дня пишется в поле.

    Окно намеренно не берёт ``grab``: календарь — подсказка, а не модальный
    диалог. Глобальный захват ввода делал бы всё приложение недоступным,
    пока открыт календарь (а если окно оказалось вне экрана — «зависало»
    без возможности закрыть программу). Вместо этого календарь закрывается
    по клику в любом другом месте и по уходу фокуса.
    """

    _open = None

    def __init__(self, master, entry: tk.Entry):
        if CalendarPopup._open is not None:
            CalendarPopup._open.close()
        super().__init__(master)
        CalendarPopup._open = self
        self._closed = False
        self.entry = entry
        self.selected = _current_date(entry.get())
        self.year = self.selected.year
        self.month = self.selected.month

        self.overrideredirect(True)
        self.configure(bg=LINE)
        try:
            self.transient(master.winfo_toplevel())
        except tk.TclError:
            pass

        outer = tk.Frame(self, bg=CARD, padx=6, pady=6)
        outer.pack(padx=1, pady=1)

        head = tk.Frame(outer, bg=CARD)
        head.pack(fill=tk.X)
        self._nav_button(head, '◀', -1).pack(side=tk.LEFT)
        self.month_label = tk.Label(head, bg=CARD, fg=ACCENT_DARK,
                                    font=('Arial', 10, 'bold'), width=16)
        self.month_label.pack(side=tk.LEFT, expand=True)
        self._nav_button(head, '▶', 1).pack(side=tk.LEFT)
        close = tk.Button(head, text='✕', command=self.close, bg=CARD,
                          fg=MUTED, activebackground=CARD, activeforeground='#000',
                          font=('Arial', 9), bd=0, relief='flat', cursor='hand2',
                          padx=4)
        close.pack(side=tk.RIGHT)

        self.days = tk.Frame(outer, bg=CARD)
        self.days.pack(pady=(6, 2))
        self._build_days()

        footer = tk.Frame(outer, bg=CARD)
        footer.pack(fill=tk.X, pady=(2, 0))
        tk.Button(footer, text='Сегодня', command=self._pick_today, bg=TODAY_BG,
                  fg=ACCENT_DARK, activebackground=LINE, bd=0, relief='flat',
                  font=('Arial', 9), padx=8, cursor='hand2').pack(side=tk.LEFT)
        tk.Button(footer, text='Очистить', command=self._clear, bg=CARD,
                  fg=MUTED, activebackground=TODAY_BG, bd=0, relief='flat',
                  font=('Arial', 9), padx=8, cursor='hand2').pack(side=tk.RIGHT)

        self._render()
        self.bind('<Escape>', lambda _e: self.close())
        self.bind('<Left>', lambda _e: self._shift(-1))
        self.bind('<Right>', lambda _e: self._shift(1))
        self.bind('<Prior>', lambda _e: self._shift(-12))
        self.bind('<Next>', lambda _e: self._shift(12))
        self.bind('<FocusOut>', self._on_focus_out, add='+')
        # На Windows lift() у окна без рамки сбрасывает позицию в +0+0,
        # поэтому поднимаем окно до расчёта места, а не после.
        self.lift()
        self._place()
        try:
            self.focus_set()
        except tk.TclError:
            pass
        # Клик по любому месту приложения вне календаря закрывает его.
        global _CLICK_WATCHER
        if _CLICK_WATCHER is not self.tk:
            self.bind_all('<Button-1>', _dispatch_click, add='+')
            _CLICK_WATCHER = self.tk

    # ---------------------------------------------------------- закрытие
    def close(self):
        if self._closed:
            return
        self._closed = True
        if CalendarPopup._open is self:
            CalendarPopup._open = None
        try:
            self.destroy()
        except tk.TclError:
            pass

    def destroy(self):
        if not self._closed:
            self._closed = True
            if CalendarPopup._open is self:
                CalendarPopup._open = None
        super().destroy()

    def _inside(self, widget) -> bool:
        while widget is not None:
            if widget is self:
                return True
            widget = getattr(widget, 'master', None)
        return False

    def _on_click_anywhere(self, event):
        if self._closed:
            return
        # Кнопка календаря сама переключает окно — ей не мешаем.
        owner = getattr(self.entry, 'master', None)
        if getattr(owner, 'button', None) is event.widget:
            return
        try:
            left = self.winfo_rootx()
            top = self.winfo_rooty()
            inside = (left <= event.x_root < left + self.winfo_width()
                      and top <= event.y_root < top + self.winfo_height())
        except tk.TclError:
            inside = False
        if not inside:
            self.close()

    def _on_focus_out(self, _event):
        if not self._closed:
            self.after_idle(self._close_if_focus_lost)

    def _close_if_focus_lost(self):
        if self._closed:
            return
        try:
            focused = self.focus_get()
        except (tk.TclError, KeyError):
            focused = None
        if focused is None or not self._inside(focused):
            self.close()

    def _nav_button(self, parent, text, delta):
        return tk.Button(parent, text=text, command=lambda: self._shift(delta),
                         bg=CARD, fg=ACCENT, activebackground=TODAY_BG,
                         activeforeground=ACCENT_DARK, font=('Arial', 9),
                         bd=0, relief='flat', cursor='hand2', padx=6)

    def _shift(self, months: int):
        index = self.year * 12 + (self.month - 1) + months
        self.year, self.month = divmod(index, 12)
        self.month += 1
        self._render()

    def _build_days(self):
        """Сетка календаря создаётся один раз и потом только обновляется.

        Пересоздание полусотни кнопок при каждом листании месяца заметно
        подтормаживало окно, поэтому ячейки переиспользуются.
        """
        for column, name in enumerate(WEEKDAYS):
            tk.Label(self.days, text=name, bg=CARD, fg=MUTED,
                     font=('Arial', 8), width=4).grid(
                row=0, column=column, padx=0, pady=(0, 2))
        self.day_buttons = []
        self._day_dates = [None] * 42
        for index in range(42):
            row, column = divmod(index, 7)
            button = tk.Button(
                self.days, text='', width=3, bg=CARD,
                activebackground=ACCENT_DARK, activeforeground='#ffffff',
                bd=0, relief='flat', font=('Arial', 9), cursor='hand2',
                command=lambda i=index: self._pick_index(i))
            button.grid(row=row + 1, column=column, padx=1, pady=1)
            self.day_buttons.append(button)

    def _render(self):
        self.month_label.config(text=f'{MONTHS[self.month - 1]} {self.year}')
        today = date.today()
        weeks = calendar.Calendar(firstweekday=0).monthdayscalendar(
            self.year, self.month)
        days = [day for week in weeks for day in week]
        days += [0] * (42 - len(days))
        for index, button in enumerate(self.day_buttons):
            day = days[index]
            if not day:
                self._day_dates[index] = None
                button.configure(text='', state=tk.DISABLED, bg=CARD)
                continue
            current = date(self.year, self.month, day)
            self._day_dates[index] = current
            chosen = (current == self.selected)
            bg = ACCENT if chosen else (TODAY_BG if current == today else CARD)
            fg = '#ffffff' if chosen else '#263238'
            button.configure(text=str(day), state=tk.NORMAL, bg=bg, fg=fg)

    def _pick_index(self, index: int):
        value = self._day_dates[index] if index < len(self._day_dates) else None
        if value is not None:
            self._pick(value)

    def _place(self):
        """Поставить календарь под полем, не вылезая за экран."""
        self.update_idletasks()
        width, height = self.winfo_reqwidth(), self.winfo_reqheight()
        screen_w = self.winfo_screenwidth()
        screen_h = self.winfo_screenheight()
        try:
            x = self.entry.winfo_rootx()
            below = self.entry.winfo_rooty() + self.entry.winfo_height() + 2
            above = self.entry.winfo_rooty() - height - 2
        except tk.TclError:
            x, below, above = 0, 0, 0
        y = above if below + height > screen_h else below
        # Окно должно быть целиком на экране: иначе оно оказалось бы
        # невидимым и недоступным для закрытия.
        x = max(0, min(x, screen_w - width))
        y = max(0, min(y, screen_h - height))
        self.geometry(f'{width}x{height}+{x}+{y}')

    def _write(self, value: str):
        self.entry.delete(0, tk.END)
        self.entry.insert(0, value)
        self.close()
        self.entry.focus_set()
        # Фильтры таблиц пересчитываются по <KeyRelease>: выбранная в
        # календаре дата должна обновить список так же, как набранная вручную.
        self.entry.event_generate('<KeyRelease>')

    def _pick(self, value: date):
        self._write(value.strftime('%d.%m.%Y'))

    def _pick_today(self):
        self._pick(date.today())

    def _clear(self):
        self._write('')


class DateEntry(tk.Frame):
    """Поле ввода даты с кнопкой календаря.

    Параметры ширины и оформления относятся к самому полю, поэтому
    ``DateEntry(parent, width=25)`` выглядит как прежний ``tk.Entry``.
    """

    def __init__(self, parent, width: int = 20, **kwargs):
        super().__init__(parent)
        self.entry = tk.Entry(self, width=width, **kwargs)
        self.entry.pack(side=tk.LEFT)
        self.button = tk.Button(
            self, text='📅', command=self.open_calendar, bd=0, relief='flat',
            bg='#ECEFF1', fg=ACCENT_DARK, activebackground=LINE,
            font=('Segoe UI Emoji', 9), cursor='hand2', padx=3, takefocus=0)
        self.button.pack(side=tk.LEFT, padx=(3, 0))
        self._popup = None
        initial = self.entry.get()
        if initial and self._mask(initial) != initial:
            self.insert(0, initial)
        self.entry.bind('<KeyPress>', self._on_key_press, add='+')

    @staticmethod
    def _mask(text: str) -> str:
        value = str(text or '').strip()
        full = re.match(r'^(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})$', value)
        if full:
            return f'{int(full.group(3)):02d}.{int(full.group(2)):02d}.{full.group(1)}'
        month = re.match(r'^(\d{4})[-/.](\d{1,2})$', value)
        if month:
            return f'{int(month.group(2)):02d}.{month.group(1)}'
        short = re.match(r'^(\d{1,2})[-/.](\d{4})$', value)
        if short:
            return f'{int(short.group(1)):02d}.{short.group(2)}'
        digits = re.sub(r'\D', '', value)[:8]
        if len(digits) <= 2:
            return digits
        if len(digits) <= 4:
            return f'{digits[:2]}.{digits[2:]}'
        return f'{digits[:2]}.{digits[2:4]}.{digits[4:]}'

    def _on_key_press(self, event):
        if event.state & 0x0004:
            return
        if event.keysym in ('BackSpace', 'Delete', 'Home', 'End', 'Left',
                            'Right', 'Tab', 'Return', 'Escape', 'Up', 'Down',
                            'Prior', 'Next'):
            return
        if event.char and (event.char.isdigit() or event.char == '.'):
            self.insert(tk.INSERT, event.char)
            return 'break'
        if event.char:
            return 'break'

    def insert(self, index, text):
        current = self.entry.get()
        try:
            position = self.entry.index(index)
        except (tk.TclError, ValueError):
            position = len(current)
        combined = current[:position] + str(text) + current[position:]
        masked = self._mask(combined)
        self.entry.delete(0, tk.END)
        self.entry.insert(0, masked)
        self.entry.icursor(tk.END)

    def open_calendar(self):
        """Открыть календарь; повторное нажатие на кнопку закрывает его."""
        popup = self._popup
        if popup is not None:
            try:
                alive = bool(popup.winfo_exists())
            except tk.TclError:
                alive = False
            if alive:
                popup.close()
                self._popup = None
                return
        self._popup = CalendarPopup(self, self.entry)

    def focus_set(self):
        self.entry.focus_set()

    def __getattr__(self, name):
        # get/insert/delete/bind и прочее — у настоящего поля ввода.
        entry = self.__dict__.get('entry')
        if entry is not None:
            return getattr(entry, name)
        raise AttributeError(name)
