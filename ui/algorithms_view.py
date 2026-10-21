"""Окно «Алгоритмы» — расчёт остаточного ресурса ГРП по методике.

Окно не показывает «магическое» число: рядом с результатом всегда видно,
из каких данных он получен, какая формула применена и какие данные отсутствовали
(с явной пометкой, что соответствующий коэффициент принят равным 1).
"""
import tkinter as tk
from tkinter import messagebox, ttk

from core.config import FULL_CHECK_TERM
from core import diagnostic_log
from core.lifetimes import expiry_date
from core.timefmt import years_to_text
from ui.window_utils import fit_window
from ui.widgets_calc import (
    ACCENT,
    BAD,
    BG,
    CARD,
    F_BODY,
    F_HERO,
    F_TABLE_B,
    GOOD,
    LINE,
    SUB,
    TEXT,
    TINT_BAD,
    TINT_GOOD,
    TINT_PART,
    TINT_SKIP,
    TINT_WARN,
    WARN,
    Pane,
    calc_theme,
    card,
    card_title,
    fit_table,
    head_row,
    restore_theme,
    table,
)
from logic.algorithms import (
    ALGORITHM_SHORT,
    ALGORITHM_TITLES,
    DAMAGE_MARKERS,
    DEADLINE_ALGORITHMS,
    FAILURE_MARKERS,
    POOR_REPAIR_MARKERS,
    PRIMARY_ALGORITHM,
    AlgorithmParams,
    algo_label,
    calculate_all_algorithms,
    classify_critical,
    critical_short_title,
    critical_title,
    num,
    weak_link_elements,
)

# Ширина ленты методик. Плитка должна вмещать «Алгоритм N», короткое имя и
# остаток в одну строку каждое, иначе лента растёт в высоту и методики
# начинают уезжать за нижний край окна.
RAIL_W = 244

# Предел горизонта на ползунке «Срок замены»: пять лет — норма заменяемых
# запчастей, дальше смотреть бессмысленно, там всё равно всё просрочено.
HORIZON_MAX = 5.0
# Ползунок щёлкает по месяцам: подписанный срок всегда получается ровным
# («2 года 5 мес»), а не «2 года 5 мес 2 дн» из-за дробного шага мыши.
HORIZON_SNAP = 1.0 / 12.0
CONSERVATIVE_NOTE = (
    f'Сроки по {algo_label(DEADLINE_ALGORITHMS[0])} и {algo_label(DEADLINE_ALGORITHMS[1])} '
    'показываются раздельно: сводить их в одну величину '
    'нельзя — они считают разные величины (по заменяемым запчастям и по '
    'календарному сроку оборудования), поэтому расхождение между ними ожидаемо.'
)

def _btn(parent, text, command, color=ACCENT, font_size=10, padx=14):
    """Плоская кнопка с подсветкой при наведении."""
    palette = {
        'success': (GOOD, _darken(GOOD)),
        'danger': (BAD, _darken(BAD)),
        'muted': (SUB, _darken(SUB)),
    }
    bg, bg_hover = palette.get(color, (color, _darken(color)))
    btn = tk.Button(
        parent, text=text, command=command, bg=bg, fg='#ffffff',
        font=('Segoe UI', font_size), padx=padx, pady=6,
        bd=0, relief='flat', cursor='hand2', activebackground=bg_hover,
        activeforeground='#ffffff', highlightthickness=0,
    )
    btn.bind('<Enter>', lambda e, b=btn, c=bg_hover: b.config(bg=c))
    btn.bind('<Leave>', lambda e, b=btn, c=bg: b.config(bg=c))
    return btn


def _darken(hex_color, factor=0.85):
    """Затемняет цвет для эффекта наведения."""
    try:
        r, g, b = (int(hex_color[i:i + 2], 16) for i in (1, 3, 5))
    except (ValueError, IndexError):
        return hex_color
    return '#%02x%02x%02x' % (int(r * factor), int(g * factor), int(b * factor))


def _part_residual(part):
    """Остаток заменяемой запчасти: заданный методикой, иначе норма минус возраст."""
    if not part:
        return None
    z = part.get('z_base')
    if z is None:
        z = (part.get('norm') or 0.0) - (part.get('age') or 0.0)
    return z


def _plural(count, one, few, many):
    """Русское склонение числительного: 1 год, 2 года, 5 лет."""
    tail = abs(count) % 100
    if 11 <= tail <= 14:
        return many
    tail %= 10
    if tail == 1:
        return one
    if 2 <= tail <= 4:
        return few
    return many


def _horizon_text(value):
    """Горизонт ползунка в виде срока.

    Ползунок щёлкает по месяцам, а years_to_text переводит в дни и печатает
    «6 мес 2 дн» вместо «6 мес». Здесь считаем целые месяцы сами, чтобы
    подпись всегда была ровной: «1 год 6 мес».
    """
    if not value or value <= 0:
        return '0 лет'
    months = int(round(value * 12))
    years, rest = divmod(months, 12)
    if not rest:
        return f'{years} {_plural(years, "год", "года", "лет")}'
    head = f'{years} {_plural(years, "год", "года", "лет")} ' if years else ''
    return f'{head}{rest} мес'


def _counted_parts(element):
    """Запчасти элемента, которые методика действительно учитывает (норма 5 лет)."""
    return [d for d in (element.details or []) if _is_counted_part(d)]


def _pick_parts(element):
    """Запчасть, которая держит ресурс элемента: с наименьшим остатком.

    Её же показывает отчёт как «определяющую». Остальные запчасти истекают
    позже и в карточке «Скоро нужно менять» не дублируются — полный список
    замен к выбранному горизонту есть на вкладке «Срок замены».
    """
    parts = _counted_parts(element)
    return sorted(parts, key=_part_residual)[:1]


def _last_replacement_on(journal):
    """Самая поздняя дата замены в журнале ('ГГГГ-ММ-ДД').

    Журнал замен ведётся по типам оборудования, а не по запчастям, поэтому дата
    последнего ремонта — единственный ориентир для запчастей без собственной даты
    установки. Допущение выносится в замечания к расчёту, чтобы пользователь
    видел, откуда взялась дата.
    """
    best = None
    for record in (journal or {}).values():
        for entry in record.get('entries') or []:
            value = entry.get('date')
            if not value:
                continue
            text = str(value).strip()[:10]
            if len(text) == 10 and (best is None or text > best):
                best = text
    return best


def _tree_hier(parent, columns, widths, height=8):
    """Дерево с раскрываемыми строками: оборудование → его запчасти."""
    return table(parent, columns, widths, height=height, expand=False,
                 tree=True, tree_width=300)


def _is_counted_part(detail):
    """Запчасть входит в методику: норма ровно 5 лет."""
    if not detail:
        return False
    norm = detail.get('norm', detail.get('norm_years'))
    try:
        return abs(float(norm) - PART_NORM_YEARS) < 0.01
    except (TypeError, ValueError):
        return False


def _due_date(years):
    """Дата истечения срока, отсчитанная от сегодняшней даты.

    Считается в core.lifetimes: по этой же дате ядро сравнивает сроки
    элементов, когда выбирает слабое звено. Своя арифметика здесь разошлась бы
    с ядром на сутки — и «одновременно истекающие» элементы перестали бы
    совпадать в отчёте и на экране.
    """
    return expiry_date(years).isoformat()


def _canvas_round_rect(canvas, x1, y1, x2, y2, radius, **kwargs):
    """Скруглённый прямоугольник на Canvas — у Tkinter нет create_round_rect."""
    radius = max(0.0, min(radius, (x2 - x1) / 2.0, (y2 - y1) / 2.0))
    points = [
        x1 + radius, y1, x2 - radius, y1,
        x2, y1, x2, y1 + radius,
        x2, y2 - radius, x2, y2,
        x2 - radius, y2, x1 + radius, y2,
        x1, y2, x1, y2 - radius,
        x1, y1 + radius, x1, y1,
    ]
    return canvas.create_polygon(points, smooth=True, splinesteps=16, **kwargs)


# Норма заменяемой запчасти, которую методика действительно учитывает. Запчасти
# с другой нормой в расчёт не попадают, поэтому и в списки на замену их
# показывать нельзя — иначе список будет врать про сроки.
PART_NORM_YEARS = 5.0
# «Скоро нужно менять»: остаток меньше года. Плюс всегда показывается
# слабое звено, даже если оно дальше года — иначе на календарной шкале
# (Алгоритм 4, где остаток измеряется годами до полной проверки) список был
# бы пустым и выглядел бы как ошибка.
SOON_HORIZON = 1.0

CONSERVATIVE_SCALE = (
    'Это срок до полной проверки оборудования (норма элемента '
    f'{num(FULL_CHECK_TERM, 0)} лет), а не срок службы запчасти: поэтому '
    'здесь он и больше 5 лет.'
)

HORIZON_LEVELS = {
    'none': (GOOD, 'ничего не просрочено'),
    'some': (WARN, 'часть просрочена'),
    'all': (BAD, 'почти всё просрочено'),
}


class HorizonSlider(tk.Frame):
    """Ползунок горизонта: рисуется сам, тянется мышью, щёлкает по месяцам.

    Стандартный ttk.Scale на этой теме выглядит серой полоской без ручки и без
    делений, а деления здесь несут смысл: по ним видно, где «через год» и
    «через три». Поэтому трек, заливка, ручка и деления рисуются на Canvas.
    """

    PADDING_X = 18
    TRACK_H = 8
    HANDLE_W = 22
    HANDLE_H = 30
    TICK_H = 7
    LABEL_H = 18
    HEIGHT = 78

    def __init__(self, parent, maximum: float, snap: float, command=None):
        super().__init__(parent, bg=CARD, height=self.HEIGHT)
        self.maximum = float(maximum)
        self.snap = float(snap) or 0.01
        self._command = command
        self._value = float(maximum)
        self._level = 'none'
        self._dragging = False
        self._hover = False

        self.canvas = tk.Canvas(self, bg=CARD, height=self.HEIGHT,
                                highlightthickness=0, bd=0)
        self.canvas.pack(fill=tk.BOTH, expand=True)
        self.canvas.bind('<Configure>', lambda _e: self.redraw())
        self.canvas.bind('<Button-1>', self._on_press)
        self.canvas.bind('<B1-Motion>', self._on_drag)
        self.canvas.bind('<ButtonRelease-1>', self._on_release)
        self.canvas.bind('<Enter>', self._on_enter)
        self.canvas.bind('<Leave>', self._on_leave)
        self.canvas.bind('<Key>', self._on_key)
        self.canvas.configure(cursor='hand2', takefocus=True)

    # ------------------------------------------------------------- значения

    def get(self) -> float:
        return self._value

    def set(self, value: float, notify: bool = False):
        """Ставит значение с привязкой к шагу; notify=True — вызвать обработчик."""
        snapped = self._clamp(self._snap(float(value)))
        changed = abs(snapped - self._value) > 1e-9
        self._value = snapped
        self.redraw()
        if notify and changed and self._command:
            self._command(snapped)

    def step(self, months: int):
        self.set(self._value + months / 12.0, notify=True)

    def set_level(self, level: str):
        """Подсветка по срочности: никого / часть / всё."""
        if level not in HORIZON_LEVELS or level == self._level:
            return
        self._level = level
        self.redraw()

    def _snap(self, value: float) -> float:
        return round(value / self.snap) * self.snap

    def _clamp(self, value: float) -> float:
        return max(0.0, min(self.maximum, value))

    # -------------------------------------------------------------- события

    def _on_press(self, event):
        self._dragging = True
        self.canvas.focus_set()
        self._apply_x(event.x)

    def _on_drag(self, event):
        if self._dragging:
            self._apply_x(event.x)

    def _on_release(self, _event):
        self._dragging = False

    def _on_enter(self, _event):
        self._hover = True
        self.redraw()

    def _on_leave(self, _event):
        self._hover = False
        self._dragging = False
        self.redraw()

    def _on_key(self, event):
        if event.keysym in ('Left', 'Down'):
            self.step(-1)
            return 'break'
        if event.keysym in ('Right', 'Up'):
            self.step(1)
            return 'break'
        if event.keysym == 'Home':
            self.set(0.0, notify=True)
            return 'break'
        if event.keysym == 'End':
            self.set(self.maximum, notify=True)
            return 'break'
        return None

    def _apply_x(self, x: int):
        self.set(self._value_from_x(x), notify=True)

    # ------------------------------------------------------------ геометрия

    def _left(self) -> float:
        return float(self.PADDING_X + self.HANDLE_W / 2.0)

    def _right(self) -> float:
        return float(self.canvas.winfo_width() - self.PADDING_X - self.HANDLE_W / 2.0)

    def _value_from_x(self, x: float) -> float:
        left, right = self._left(), self._right()
        if right <= left:
            return 0.0
        return self._clamp((x - left) / (right - left) * self.maximum)

    def _x_from_value(self, value: float) -> float:
        left, right = self._left(), self._right()
        return left + (value / self.maximum) * (right - left) if self.maximum else left

    # --------------------------------------------------------------- отрисовка

    def redraw(self):
        canvas = self.canvas
        canvas.delete('all')
        width = canvas.winfo_width()
        if width <= 1:
            return

        left, right = self._left(), self._right()
        span = max(1.0, right - left)
        track_y = 22 + self.TRACK_H / 2.0
        color, _note = HORIZON_LEVELS.get(self._level, HORIZON_LEVELS['none'])
        handle_x = self._x_from_value(self._value)

        # Дорожка: серая «рельса» + заливка пройденного.
        canvas.create_line(left, track_y, right, track_y, fill='#dde3ec',
                           width=self.TRACK_H, capstyle=tk.ROUND)
        canvas.create_line(left, track_y, handle_x, track_y, fill=color,
                           width=self.TRACK_H, capstyle=tk.ROUND)

        # Деления по годам: мелкие — по месяцам, крупные — по годам.
        months = int(round(self.maximum * 12))
        for month in range(months + 1):
            x = left + span * (month / 12.0) / self.maximum
            if month % 12 == 0:
                canvas.create_line(x, track_y + self.TRACK_H / 2 + 3,
                                   x, track_y + self.TRACK_H / 2 + 3 + self.TICK_H,
                                   fill='#8e99a8', width=2)
                label = _horizon_text(float(month // 12))
                canvas.create_text(x, track_y + self.TRACK_H / 2 + 3 + self.TICK_H
                                   + self.LABEL_H / 2 + 1, text=label,
                                   fill=SUB, font=('Segoe UI', 9))
            elif month % 3 == 0:
                canvas.create_line(x, track_y + self.TRACK_H / 2 + 4,
                                   x, track_y + self.TRACK_H / 2 + 3 + self.TICK_H - 1,
                                   fill='#cfd6de', width=1)

        # Ручка: тень, корпус, белая полоска-метка.
        height = self.HANDLE_H + (4 if self._hover or self._dragging else 0)
        top = track_y - height / 2.0
        _canvas_round_rect(canvas, handle_x - self.HANDLE_W / 2 + 1, top + 2,
                           handle_x + self.HANDLE_W / 2 + 1, top + height + 2,
                           7, fill='#c7ced8', outline='')
        _canvas_round_rect(canvas, handle_x - self.HANDLE_W / 2, top,
                           handle_x + self.HANDLE_W / 2, top + height,
                           7, fill='#ffffff', outline=color, width=2)
        canvas.create_line(handle_x, top + height / 2 - 3,
                           handle_x, top + height / 2 + 3, fill=color, width=2)


class AlgorithmsWindow:
    """Расчёт и разбор остаточного ресурса ГРП по всем алгоритмам.

    Строится либо в отдельном окне (`container` не задан), либо прямо в экране
    главного окна — так расчёт открывается из меню, как и остальные разделы.
    `on_close` вызывается кнопкой «Закрыть»: встроенному расчёту нужно не
    уничтожить себя, а вернуть главное окно на рабочий экран.
    """

    def __init__(self, parent, db, grp_id, equipment_data, grp_name=None,
                 container=None, on_close=None):
        self.parent = parent
        self.db = db
        self.grp_id = grp_id
        self.grp_name = grp_name or f'ГРП №{grp_id}'
        self.equipment_data = equipment_data or []
        self._on_close = on_close
        # Коэффициенты методики фиксированы значениями по умолчанию: в окне
        # нет полей для их ручной правки.
        self.params = AlgorithmParams()
        self.results = {}
        self.warnings = []
        self._closed = False

        # Таблицы рисуются темой clam: тема Windows не даёт задать им цвет.
        # Тема в интерпретаторе общая, поэтому её нужно вернуть при выходе —
        # иначе главное окно останется в чужом оформлении.
        self._theme_saved = calc_theme()

        self._toplevel = container is None
        if self._toplevel:
            self.window = tk.Toplevel(parent)
            self.window.title(f'Остаточный ресурс · {self.grp_name}')
            self.window.configure(bg=BG)
            self.window.transient(parent)
            self.window.grab_set()
            self.window.bind('<Destroy>', self._on_destroy, add='+')
        else:
            self.window = container
            try:
                self.window.configure(bg=BG)
            except tk.TclError:
                # Контейнер ttk не знает опции -bg: фон задаёт сам экран.
                pass

        self._build_ui()
        self.calculate_and_display()
        if self._toplevel:
            # Окно по содержимому: широкие таблицы требуют места, но на ноутбуке
            # 1560x900 не влезало — размер считается от запроса виджетов и экрана.
            fit_window(self.window, min_width=900, min_height=560)

    def _on_destroy(self, event=None):
        # <Destroy> прилетает и от дочерних виджетов: реакция нужна только на
        # закрытие самого окна.
        if event is not None and event.widget is not self.window:
            return
        self.close()

    def close(self):
        """Вернуть тему ttk. Для отдельного окна — закрыть его."""
        if self._closed:
            return
        self._closed = True
        restore_theme(self._theme_saved)
        if self._toplevel:
            self.window.destroy()

    def _close_requested(self):
        """Кнопка «Закрыть»: встроенный расчёт уступает место рабочему экрану."""
        if self._on_close is not None:
            self._on_close()
        elif self._toplevel:
            self.window.destroy()

    # ------------------------------------------------------------------ UI

    def _build_ui(self):
        self._build_header()
        self.notebook = ttk.Notebook(self.window, style='Calc.TNotebook')
        self.notebook.pack(fill=tk.BOTH, expand=True, padx=14, pady=(12, 14))

        # Методики переключаются вертикальной лентой слева, а не вкладками
        # ноутбука: их пять, они равноправны и должны быть видны одновременно,
        # чтобы можно было сравнивать остаток не переключаясь туда-сюда.
        self.tab_algorithms = tk.Frame(self.notebook, bg=BG)
        self.notebook.add(self.tab_algorithms, text='  Алгоритмы  ')

        self.tab_horizon = tk.Frame(self.notebook, bg=BG)
        self.notebook.add(self.tab_horizon, text='  Срок замены  ')

        self._build_algorithms_tab()
        self._build_horizon_tab()

    def _build_header(self):
        header = tk.Frame(self.window, bg='#ffffff', highlightbackground=LINE,
                          highlightthickness=1, bd=0)
        header.pack(fill=tk.X, side=tk.TOP)

        inner = tk.Frame(header, bg='#ffffff')
        inner.pack(fill=tk.X, padx=18, pady=12)

        left = tk.Frame(inner, bg=CARD)
        left.pack(side=tk.LEFT)
        tk.Label(left, text='Остаточный ресурс ГРП', bg=CARD, fg=TEXT,
                 font=('Segoe UI', 18, 'bold')).pack(anchor=tk.W)
        self.header_sub = tk.Label(left, text=self.grp_name, bg=CARD, fg=SUB,
                                   font=F_BODY)
        self.header_sub.pack(anchor=tk.W)

        right = tk.Frame(inner, bg=CARD)
        right.pack(side=tk.RIGHT)
        _btn(right, 'Пересчитать', self.calculate_and_display,
             color='success').pack(side=tk.RIGHT, padx=(8, 0))
        _btn(right, 'Закрыть', self._close_requested, color='muted').pack(side=tk.RIGHT)

    def _algo_choices(self):
        """Подписи методик для выпадающих списков: пять штук, номера 1-5."""
        return [f'{algo_label(i)} · {ALGORITHM_TITLES[i]}' for i in range(5)]

    # ------------------------------------------------- Вертикальные вкладки

    def _build_algorithms_tab(self):
        """Лента методик слева и панель выбранной методики справа."""
        wrap = tk.Frame(self.tab_algorithms, bg=BG)
        wrap.pack(fill=tk.BOTH, expand=True, padx=14, pady=10)

        self.algo_values, self.algo_metas, self.algo_notes = {}, {}, {}
        self.algo_trees, self.algo_recommends = {}, {}
        self.soon_trees, self.soon_counts = {}, {}
        self.algo_panes, self.algo_tabs = [], []
        # Панели методик собираются при первом показе: пять панелей с
        # таблицами раскладываются около секунды, и экран открывался с
        # заметным зависанием. Лента, значения и расчёт готовы сразу.
        self._built_panes = set()
        self._selected_algorithm = PRIMARY_ALGORITHM
        self._payload = []
        self._coefficients_now = {}

        # Лента методик. Плитки компактные и не переносятся: пять методик
        # должны помещаться в ленту целиком при любой высоте окна, иначе
        # последняя методика просто уезжает за нижний край и её не видно.
        rail = tk.Frame(wrap, bg=BG, width=RAIL_W)
        rail.pack(side=tk.LEFT, fill=tk.Y)
        rail.pack_propagate(False)
        for number in range(5):
            self.algo_tabs.append(self._build_vertical_tab(rail, number))

        holder = tk.Frame(wrap, bg=BG)
        holder.pack(side=tk.LEFT, fill=tk.BOTH, expand=True, padx=(12, 0))
        for _number in range(5):
            self.algo_panes.append(Pane(holder, pady=(0, 14)))
        self._build_pane(PRIMARY_ALGORITHM)
        self._select_algorithm(PRIMARY_ALGORITHM)

    def _build_pane(self, number):
        """Собрать панель методики при первом показе.

        Остальные панели остаются пустыми, пока пользователь не перейдёт на
        них: строить и раскладывать пять панелей заранее — это секунда
        ожидания при каждом открытии расчёта.
        """
        if number in self._built_panes:
            return
        self._build_algorithm_pane(self.algo_panes[number], number)
        self._built_panes.add(number)
        if self.results:
            self._render_algorithm_pane(number)

    def _build_vertical_tab(self, parent, number):
        """Плитка методики в ленте: номер, короткое имя и остаток."""
        outer = tk.Frame(parent, bg=BG)
        outer.pack(fill=tk.X, pady=(0, 5))

        active = tk.Frame(outer, bg=BG, width=4)
        active.pack(side=tk.LEFT, fill=tk.Y)

        tile = tk.Frame(outer, bg=CARD, highlightbackground=LINE,
                        highlightthickness=1, bd=0, cursor='hand2')
        tile.pack(side=tk.LEFT, fill=tk.BOTH, expand=True, padx=(4, 0))

        top = tk.Frame(tile, bg=CARD, cursor='hand2')
        top.pack(fill=tk.X, padx=12, pady=(8, 0))
        number_label = tk.Label(top, text=algo_label(number), bg=CARD, fg=ACCENT,
                                font=('Segoe UI', 11, 'bold'), cursor='hand2')
        number_label.pack(side=tk.LEFT)
        badge = tk.Label(top, text='—', bg=CARD, fg=SUB,
                         font=F_TABLE_B, cursor='hand2')
        badge.pack(side=tk.RIGHT)

        # Короткое имя методики: длинное не помещается в плитку в одну строку,
        # а перенос съедал бы высоту, которой ленте и так не хватает.
        title = tk.Label(tile, text=ALGORITHM_SHORT[number], bg=CARD, fg=SUB,
                         font=F_BODY, anchor=tk.W, justify=tk.LEFT,
                         cursor='hand2')
        title.pack(fill=tk.X, padx=12, pady=(1, 8))

        widgets = (outer, active, tile, top, number_label, badge, title)
        for widget in widgets:
            widget.bind('<Button-1>',
                        lambda _e, n=number: self._select_algorithm(n))
            widget.bind('<Enter>', lambda _e, n=number: self._hover_tab(n, True))
            widget.bind('<Leave>', lambda _e, n=number: self._hover_tab(n, False))
        return {'outer': outer, 'active': active, 'card': tile, 'head': top,
                'number': number_label, 'badge': badge, 'title': title}

    def _hover_tab(self, number, active):
        """Подсветка плитки под курсором, если она не выбрана."""
        if number == self._selected_algorithm:
            return
        self.algo_tabs[number]['card'].config(bg='#eaf0fd' if active else CARD)

    def _select_algorithm(self, number):
        """Показывает панель методики и перекрашивает ленту."""
        self._selected_algorithm = number
        self._build_pane(number)
        for pane in self.algo_panes:
            pane.pack_forget()
        self.algo_panes[number].pack(fill=tk.BOTH, expand=True)
        self.algo_panes[number].to_top()
        self._paint_algo_tabs()

    def _update_algo_badge(self, number):
        """Остаток методики в ленте.

        Лента показывает все пять методик сразу, поэтому её значение
        обновляется, даже если панель методики ещё не открывали и не собирали.
        """
        badge = self.algo_tabs[number]['badge']
        result = self.results.get(number) if self.results else None
        if result is None:
            badge.config(text='—', fg=SUB)
        elif result.error:
            badge.config(text='ошибка', fg=BAD)
        else:
            badge.config(text=years_to_text(result.result),
                         fg=self._color(result.result))

    def _paint_algo_tabs(self):
        """Активная методика — белой плиткой с полосой, остальные приглушены."""
        for number, tab in enumerate(self.algo_tabs):
            selected = number == self._selected_algorithm
            tile, active = tab['card'], tab['active']
            bg = CARD if selected else '#f1f4f9'
            tile.config(bg=bg,
                        highlightbackground=ACCENT if selected else LINE)
            active.config(bg=ACCENT if selected else BG)
            tab['head'].config(bg=bg)
            tab['badge'].config(bg=bg)
            tab['number'].config(
                bg=bg,
                fg=ACCENT if selected else SUB,
                font=('Segoe UI', 11, 'bold') if selected else ('Segoe UI', 11))
            tab['title'].config(bg=bg, fg=TEXT if selected else SUB)

    def _build_algorithm_pane(self, tab, number):
        """Панель одной методики: остаток, список замен и разбор расчёта."""
        body = tab.body

        top = card(body)
        top.pack(fill=tk.X)
        head_row(top).pack_forget()
        caption = tk.Frame(top, bg=CARD)
        caption.pack(fill=tk.X, padx=18, pady=(12, 0))
        card_title(caption, f'{algo_label(number)} · {ALGORITHM_TITLES[number]}').pack(
            side=tk.LEFT)

        row = tk.Frame(top, bg=CARD)
        row.pack(fill=tk.X, padx=18, pady=(4, 14))
        self.algo_values[number] = tk.Label(row, text='—', bg=CARD, fg=TEXT,
                                           font=F_HERO)
        self.algo_values[number].pack(side=tk.LEFT, anchor=tk.W)
        info = tk.Frame(row, bg=CARD)
        info.pack(side=tk.LEFT, fill=tk.BOTH, expand=True, padx=(26, 0),
                  anchor=tk.W)
        self.algo_metas[number] = tk.Label(info, text='', bg=CARD, fg=TEXT,
                                          font=F_TABLE_B, justify=tk.LEFT,
                                          anchor=tk.W)
        self.algo_metas[number].pack(anchor=tk.W)
        self.algo_notes[number] = tk.Label(info, text='', bg=CARD, fg=SUB,
                                          font=F_BODY, justify=tk.LEFT,
                                          anchor=tk.W)
        self.algo_notes[number].pack(anchor=tk.W, pady=(6, 0))

        self._build_soon_card(body, number)
        self._build_elements_card(body, number)

    # ------------------------------------------------- Скоро нужно менять

    def _build_soon_card(self, parent, number):
        """Список того, что скоро придётся менять, с запчастями внутри строки."""
        box = card(parent)
        box.pack(fill=tk.X, pady=(12, 0))
        head = head_row(box)
        card_title(head, 'Скоро нужно менять').pack(side=tk.LEFT)
        self.soon_counts[number] = tk.Label(head, text='', bg=CARD, fg=SUB,
                                            font=F_TABLE_B)
        self.soon_counts[number].pack(side=tk.RIGHT)

        self.soon_trees[number] = _tree_hier(
            box,
            columns=('Категория', 'Норма', 'Возраст', 'Осталось', 'Истекает'),
            widths={'Категория': 150, 'Норма': 85, 'Возраст': 95, 'Осталось': 115,
                    'Истекает': 110},
            height=5,
        )
        for tag, color in (('soon', TINT_WARN), ('over', TINT_BAD),
                           ('part', TINT_PART)):
            self.soon_trees[number].tag_configure(tag, background=color)

    def _render_soon_card(self, number):
        """Заполняет список замен: строка — элемент, вложенные — его запчасти."""
        tree = self.soon_trees[number]
        tree.delete(*tree.get_children())
        result = self.results.get(number)
        if result is None or result.error:
            self.soon_counts[number].config(text='', fg=SUB)
            fit_table(tree, 0)
            return

        used = result.used_elements
        if not used:
            self.soon_counts[number].config(text='нет элементов в расчёте', fg=BAD)
            fit_table(tree, 0)
            return
        # В списке — всё, что истекает в пределах горизонта, и слабое звено
        # целиком (минимум со всем, что совпало с ним по дате): на календарной
        # методике ресурс измеряется годами до полной проверки, и без минимума
        # список был бы пустым и выглядел бы как ошибка расчёта.
        weak = weak_link_elements(used)
        due = [e for e in used if e.z_element <= SOON_HORIZON or e in weak]

        rows = 0
        for element in sorted(due, key=lambda e: (e.z_element, e.name)):
            tag = 'over' if element.z_element <= 0 else 'soon'
            parent = tree.insert('', tk.END, open=True, tags=(tag,), text=(
                element.name[:80]), values=(
                critical_title(element.critical_key) if element.critical_key else '—',
                years_to_text(element.norm),
                years_to_text(element.age),
                years_to_text(element.z_element),
                _due_date(element.z_element),
            ))
            rows += 1
            # Внутри строки — только та запчасть, которая держит ресурс
            # элемента: остальные истекают позже и срока не двигают.
            parts = _pick_parts(element)
            if not parts:
                tree.insert(parent, tk.END, tags=('part',),
                            text='нет запчастей с нормой 5 лет в расчёте',
                            values=('', '—', '—', '—', ''))
                rows += 1
                continue
            for detail in parts:
                left = _part_residual(detail)
                tree.insert(parent, tk.END, tags=('part',), text=(
                    f'    {detail.get("name", "запчасть")}'), values=(
                    'запчасть', years_to_text(detail.get('norm')),
                    years_to_text(detail.get('age')), years_to_text(left),
                    _due_date(left),
                ))
                rows += 1

        self.soon_counts[number].config(
            text=f'{len(due)} из {len(used)} элементов', fg=BAD if due else GOOD)
        fit_table(tree, rows)

    # ----------------------------------------------- Элементы и коэффициенты

    def _build_elements_card(self, parent, number):
        """Разбор расчёта по элементам: база, коэффициенты, остаток."""
        box = card(parent)
        box.pack(fill=tk.X, pady=(12, 0))
        head_row(box).pack_forget()
        card_title(box, 'Как посчитано: элементы и коэффициенты').pack(
            anchor=tk.W, padx=18, pady=(12, 4))
        self.algo_trees[number] = table(
            box,
            columns=('Элемент', 'Категория', 'Норма', 'Возраст', 'Z база',
                     'K сост', 'K эксл', 'K рем', 'k повр', 'Осталось'),
            widths={'Элемент': 300, 'Категория': 135, 'Норма': 90, 'Возраст': 100,
                    'Z база': 90, 'K сост': 85, 'K эксл': 85, 'K рем': 85,
                    'k повр': 85, 'Осталось': 135},
            height=5,
            expand=False,
        )
        for tag, color in (('good', TINT_GOOD), ('warn', TINT_WARN),
                           ('bad', TINT_BAD), ('skip', TINT_SKIP)):
            self.algo_trees[number].tag_configure(tag, background=color)
        self.algo_recommends[number] = tk.Label(
            box, text='', bg=CARD, fg=ACCENT, font=('Segoe UI', 11, 'bold'),
justify=tk.LEFT, wraplength=1400)
        self.algo_recommends[number].pack(anchor=tk.W, padx=18, pady=(10, 14))

    def _render_algorithm_pane(self, number):
        """Заполняет панель методики по свежему результату расчёта."""
        result = self.results.get(number)
        value_label = self.algo_values[number]
        meta_label = self.algo_metas[number]
        note_label = self.algo_notes[number]
        tree = self.algo_trees[number]
        recommend = self.algo_recommends[number]

        tree.delete(*tree.get_children())

        if result is None:
            value_label.config(text='—', fg=BAD)
            meta_label.config(text='методика не рассчитана')
            note_label.config(text='')
            recommend.config(text='')
            self._update_algo_badge(number)
            fit_table(tree, 0)
            self._render_soon_card(number)
            return

        if result.error:
            value_label.config(text='—', fg=BAD)
            meta_label.config(text=result.error)
            note_label.config(text='')
            recommend.config(text='')
            self._update_algo_badge(number)
            fit_table(tree, 0)
            self._render_soon_card(number)
            return

        value_label.config(text=years_to_text(result.result),
                           fg=self._color(result.result))
        meta_label.config(text=f'{self._rating(result.result)}\n'
                               f'T диагн. = {years_to_text(result.next_diagnosis)}\n'
                               f'элементов в расчёте: {len(result.used_elements)} '
                               f'из {len(result.elements)}')
        self._update_algo_badge(number)

        skipped = [e for e in result.elements if not e.used]
        note = ''
        if number in (3, 4):
            note = CONSERVATIVE_NOTE + '  '
        note += (CONSERVATIVE_SCALE if number == 4 else '')
        if skipped:
            note += (f'не вошло в расчёт: {len(skipped)} '
                     f'({skipped[0].skip_reason})')
        note_label.config(text=note)

        for element in sorted(result.elements,
                              key=lambda e: (not e.used, e.z_element)):
            tag = ('skip' if not element.used
                   else 'bad' if element.z_element <= 0
                   else 'warn' if element.z_element < 1.0 else 'good')
            tree.insert('', tk.END, tags=(tag,), values=(
                element.name[:70],
                critical_short_title(element.critical_key) if element.critical_key else '—',
                years_to_text(element.norm),
                years_to_text(element.age),
                num(element.z_base, 2),
                num(element.k_state, 3),
                num(element.k_cond, 3),
                num(element.k_repair, 3),
                num(element.k_fail, 3),
                '—' if not element.used else years_to_text(element.z_element),
            ))
        recommend.config(text=result.recommendation or '')

        self._render_soon_card(number)

    # ------------------------------------------------------- Срок замены

    def _build_horizon_tab(self):
        """Ползунок горизонта 0-5 лет и список того, что к нему истекает.

        Вкладка прокручивается целиком: на невысоком окне ползунок, подпись и
        таблица вместе выше экрана, и без прокрутки низ списка было не достать.
        """
        pane = Pane(self.tab_horizon)
        pane.pack(fill=tk.BOTH, expand=True)
        wrap = pane.body

        top = card(wrap)
        top.pack(fill=tk.X)

        head = head_row(top, padx=18)
        card_title(head, 'Что нужно заменить').pack(side=tk.LEFT)
        chooser = ttk.Combobox(head, state='readonly', width=48,
                               values=self._algo_choices(),
                               font=F_BODY, style='Calc.TCombobox')
        chooser.current(PRIMARY_ALGORITHM)
        chooser.bind('<<ComboboxSelected>>', self._on_horizon_algorithm)
        chooser.pack(side=tk.RIGHT)
        self._combo_horizon_algo = chooser

        slider_row = tk.Frame(top, bg=CARD)
        slider_row.pack(fill=tk.X, padx=18, pady=(10, 0))
        self.horizon_slider = HorizonSlider(slider_row, HORIZON_MAX,
                                            HORIZON_SNAP,
                                            command=self._on_horizon_changed)
        self.horizon_slider.pack(fill=tk.X, expand=True)

        readout = tk.Frame(top, bg=CARD)
        readout.pack(fill=tk.X, padx=18, pady=(2, 14))
        self.horizon_label = tk.Label(readout, text='', bg=CARD, fg=TEXT,
                                      font=('Segoe UI', 16, 'bold'))
        self.horizon_label.pack(side=tk.LEFT)
        self.horizon_count = tk.Label(readout, text='', bg=CARD, fg=TEXT,
                                      font=F_BODY, justify=tk.LEFT, anchor=tk.W)
        self.horizon_count.pack(side=tk.LEFT, padx=(20, 0))

        box = card(wrap)
        box.pack(fill=tk.X, pady=(12, 0))
        self.tree_horizon = _tree_hier(
            box,
            columns=('Тип', 'Норма', 'Возраст', 'Осталось', 'Истекает'),
            widths={'Тип': 150, 'Норма': 90, 'Возраст': 100, 'Осталось': 130,
                    'Истекает': 115},
            height=12,
        )
        for tag, color in (('warn', TINT_WARN), ('bad', TINT_BAD),
                           ('part', TINT_PART)):
            self.tree_horizon.tag_configure(tag, background=color)

    def _on_horizon_algorithm(self, _event=None):
        index = self._combo_horizon_algo.current()
        if index < 0:
            return
        self.render_horizon()

    def _on_horizon_changed(self, _value=None):
        self.render_horizon()

    def _horizon_number(self) -> int:
        index = self._combo_horizon_algo.current()
        return index if index >= 0 else PRIMARY_ALGORITHM

    def render_horizon(self):
        """Перерисовывает список замен под текущий горизонт и методику."""
        number = self._horizon_number()
        horizon = float(self.horizon_slider.get())
        result = self.results.get(number)
        tree = self.tree_horizon
        tree.delete(*tree.get_children())

        self.horizon_label.config(
            text=f'Горизонт {_horizon_text(horizon)}',
            fg=self._color(horizon) if horizon < 1.0 else TEXT)

        if result is None or result.error:
            self.horizon_count.config(
                text=result.error if result else 'методика не рассчитана', fg=BAD)
            self.horizon_slider.set_level('none')
            fit_table(tree, 0)
            return

        # Группы «оборудование → запчасти, которые надо заменить к горизонту».
        # Раньше строка была одна на элемент и показывала только запчасть,
        # держащую ресурс; из-за этого при сдвиге ползунка было не видно, что
        # у узла истекает несколько запчастей и какие именно.
        groups, shown_parts, nearest = [], 0, None
        for element in result.used_elements:
            due_parts = []
            for part in _counted_parts(element):
                left = _part_residual(part)
                if left is None:
                    continue
                if nearest is None or left < nearest:
                    nearest = left
                if left <= horizon:
                    due_parts.append(part)
            if nearest is None or element.z_element < nearest:
                nearest = element.z_element
            if element.z_element <= horizon or due_parts:
                groups.append((element, sorted(due_parts, key=_part_residual)))

        groups.sort(key=lambda item: (item[0].z_element, item[0].name))
        rows = 0
        for element, due_parts in groups:
            tag = ('bad' if element.z_element <= 0
                   else 'warn' if element.z_element <= horizon else '')
            parent = tree.insert(
                '', tk.END, open=True, tags=(tag,) if tag else (), text=(
                    element.name[:80]), values=(
                    critical_title(element.critical_key)
                    if element.critical_key else '—',
                    years_to_text(element.norm),
                    years_to_text(element.age),
                    years_to_text(element.z_element),
                    _due_date(element.z_element),
                ))
            rows += 1
            if not due_parts:
                tree.insert(
                    parent, tk.END, tags=('part',),
                    text='    заменяемых запчастей к этому сроку не истекает',
                    values=('—', '—', '—', '—', ''))
                rows += 1
                continue
            for part in due_parts:
                left = _part_residual(part)
                ptag = 'bad' if left <= 0 else 'warn'
                tree.insert(
                    parent, tk.END, tags=(ptag,), text=(
                        f'    {part.get("name", "запчасть")}'), values=(
                        'запчасть',
                        years_to_text(part.get('norm')),
                        years_to_text(part.get('age')),
                        years_to_text(left),
                        _due_date(left),
                    ))
                rows += 1
                shown_parts += 1

        total = len(result.used_elements)
        due_count = len(groups)
        if not groups:
            self.horizon_slider.set_level('none')
            text = (f'к {_horizon_text(horizon)} не истекает ни оборудование, '
                    f'ни запчасти: ближайший срок — '
                    f'{years_to_text(nearest) if nearest is not None else "—"}')
            color = GOOD
        else:
            self.horizon_slider.set_level('all' if due_count >= total else 'some')
            text = (f'к {_horizon_text(horizon)}: {due_count} из {total} '
                    f'ед. оборудования, {shown_parts} запчастей к замене')
            color = BAD if due_count >= total else WARN
        self.horizon_count.config(text=text, fg=color)
        # Высота таблицы по числу строк: вкладка прокручивается целиком, и
        # длинный список должен быть доступен по прокрутке страницы.
        fit_table(tree, rows, minimum=4, cap=24)

    # ------------------------------------------------------------- Расчёт

    def calculate_and_display(self):
        """Собирает данные из БД, считает все алгоритмы и обновляет вкладки."""
        try:
            coefficients = self._coefficients()
            payload, self.warnings = self._collect_input(coefficients)
            self.results = calculate_all_algorithms(
                payload,
                params=self.params,
                coefficients=coefficients,
            )
            self._payload = payload
            self._coefficients_now = coefficients
        except Exception as exc:  # noqa: BLE001 — окно не должно падать
            messagebox.showerror('Ошибка расчёта', f'Не удалось выполнить расчёт:\n{exc}')
            return

        self._audit_results()
        for number in range(5):
            # Лента показывает итог всех методик, а заполняются только уже
            # открытые панели: остальные соберутся и заполнятся при переходе.
            self._update_algo_badge(number)
            if number in self._built_panes:
                self._render_algorithm_pane(number)
        self.render_horizon()
        self._update_header()

    def _row_to_dict(self, row):
        """Кортеж БД → словарь элемента."""
        row = list(row) + [None] * 4
        return {
            'name': row[1] or '',
            'equipment_id': row[0],
            'install_date': row[2],
            'removal_date': row[3],
        }

    def _collect_input(self, coefficients):
        """Готовит вход для расчёта и список замечаний по данным."""
        journal = self._load_journal()
        checks = self._load_checks()
        parts_by_equipment = self._load_parts_by_equipment()
        grp_renewed = _last_replacement_on(journal)
        payload, warnings = [], []

        for row in self.equipment_data:
            equip = self._row_to_dict(row)
            equip['details'] = self._load_details(equip, warnings,
                                                  parts_by_equipment)
            equip['state_params'] = self._load_state_params(equip, checks)
            record = self._match_journal(equip, journal)
            if record:
                equip['failures'] = record['fail']
                equip['damages'] = record['damage']
                if record['poor']:
                    equip['repair'] = {'quality': 'poor'}
                elif record['total']:
                    equip['repair'] = {'quality': 'new'}
                # Дата последней замены по этому элементу: от неё считается
                # возраст заменяемых запчастей без собственной даты установки.
                equip['replaced_on'] = (_last_replacement_on({'x': record})
                                        or grp_renewed)
            else:
                equip['replaced_on'] = grp_renewed
            payload.append(equip)

        critical = [e for e in payload if classify_critical(e['name'])]
        if not critical:
            warnings.append(
                'Ни один элемент не распознан как критический (регулятор, ПЗК, ПСК, '
                'фильтр, запорная арматура) — проверьте наименования в справочнике.')
        if not any(e['details'] for e in payload):
            warnings.append(
                'Нет данных о запчастях и нормативных сроках службы. Заведите запчасти '
                'с нормами (вкладка «Запчасти») или укажите срок службы вручную — '
                'иначе используется упрощённый календарный вариант.')
        if not coefficients:
            warnings.append(
                f'Журнал технической диагностики пуст: в {algo_label(1)} общий '
                'коэффициент Kобщ = 1, оценка получается завышенной.')
        counted = [e for e in payload if e.get('state_params')]
        if not checks:
            warnings.append(
                'Проверок технического диагностирования нет: K_сост = 1 для всех '
                'элементов (вкладка «Техническое диагностирование»).')
        elif not counted:
            warnings.append(
                'Проверки технического диагностирования не сопоставлены ни с одним '
                'элементом: оборудование в протоколах должно называться так же, как '
                'в справочнике (регулятор, ПЗК, ПСК, фильтр, краны) — иначе K_сост = 1.')
        if not journal:
            warnings.append(
                'Журнал замен пуст: Nотказ = 0 и Nповрежд = 0, поэтому kповр = 1 для '
                'всех элементов.')
        else:
            covered = sum(1 for e in payload
                          if self._match_journal(e, journal))
            if covered < len(payload):
                warnings.append(
                    f'Записи журнала замен найдены только для {covered} из '
                    f'{len(payload)} элементов (сопоставление по типу оборудования).')
        dated = sum(1 for e in payload for d in (e.get('details') or [])
                    if d.get('is_replaceable') and not d.get('install_date'))
        if dated and grp_renewed:
            warnings.append(
                f'У {dated} заменяемых запчастей не указана дата установки — принята '
                f'дата последней замены по ГРП ({grp_renewed}). Укажите дату в '
                f'вкладке «Запчасти», если запчасть менялась отдельно.')
        return payload, warnings

    def _load_checks(self):
        """Проверки технического диагностирования ГРП для K_сост."""
        try:
            rows = self.db.get_diagnostic_checks(self.grp_id) or []
        except Exception:  # noqa: BLE001 — без проверок K_сост = 1
            return []
        return [diagnostic_log.form_values(row) for row in rows]

    def _load_state_params(self, equip, checks):
        """Проверки этого элемента — вход K_сост (шаг 3 расчёта).

        Протокол называет оборудование коротко («Регулятор», «ПЗК», «Кран на
        входе»), а единица в базе — подробно («Клапан предохранительный
        запорный ПКН-50»), поэтому сопоставление идёт по отнесению к
        критическому элементу: тем же признаком элемент опознан и в расчёте.

        Каждая строка протокола даёт до двух проверок — по факту минимума и по
        факту максимума: в расчётном файле паспорта 10 строк регулятора
        считаются как 20 проверок. Строка без фактического значения (в
        протоколе — «герметичность», «норма» словами) проверок не даёт;
        отклонение считается от режима проверки, поэтому строка без режима
        отмечается как непригодная.
        """
        key = classify_critical(equip.get('name') or '')
        if not key:
            return []
        params = []
        for row in checks:
            if classify_critical(row.get('equipment') or '') != key:
                continue
            date = diagnostic_log.date_text(row.get('check_date'))
            parameter = row.get('parameter') or 'Параметр'
            for fact_key, side in (('fact_min', 'мин'), ('fact_max', 'макс')):
                actual = diagnostic_log.to_number(row.get(fact_key))
                if actual is None:
                    continue
                params.append({
                    'name': f'{date} {parameter} ({side})',
                    'nominal': diagnostic_log.to_number(row.get('mode')),
                    'actual': actual,
                    'tol_min': diagnostic_log.to_number(row.get('tolerance_min')),
                    'tol_max': diagnostic_log.to_number(row.get('tolerance_max')),
                })
        return params

    def _load_parts_by_equipment(self):
        """Запчасти всего оборудования ГРП одним запросом.

        Раньше на каждый элемент открывалось своё соединение с базой, и на ГРП
        из двух десятков единиц расчёт тратил на это около секунды. None —
        запрос недоступен или не удался; тогда запчасти читаются по одной.
        """
        loader = getattr(self.db, 'get_equipment_parts_full_by_grp', None)
        if loader is None:
            return None
        try:
            return loader(self.grp_id)
        except Exception:  # noqa: BLE001 — запчасти не критичны для расчёта
            return None

    def _load_details(self, equip, warnings, parts_by_equipment=None):
        """Активные запчасти элемента для варианта Б2 базового ресурса."""
        eq_id = equip.get('equipment_id')
        if eq_id is None:
            return []
        try:
            if parts_by_equipment is not None:
                rows = parts_by_equipment.get(eq_id) or []
            else:
                rows = self.db.get_equipment_parts_full(eq_id) or []
        except Exception as exc:  # noqa: BLE001
            warnings.append(f'Не удалось загрузить запчасти «{equip["name"]}»: {exc}')
            return []

        details = []
        for row in rows:
            row = list(row) + [None] * 8
            norm_years, install_date, removal_date, replaceable = row[3], row[4], row[5], row[7]
            if removal_date or not norm_years or float(norm_years) <= 0:
                continue
            details.append({
                'name': row[2] or 'Запчасть',
                'norm_years': float(norm_years),
                # Своя дата установки запчасти: если её нет, расчёт берёт дату
                # последней замены из журнала, а подставлять сюда дату
                # оборудования нельзя — запчасть с 5-летней нормой выглядела бы
                # просроченной на все годы эксплуатации ГРП.
                'install_date': install_date,
                'equip_install_date': equip.get('install_date'),
                'is_replaceable': bool(replaceable),
            })
        replaceable = [d for d in details if d['is_replaceable']]
        return replaceable or details

    def _load_journal(self):
        """Журнал замен, сгруппированный по типу оборудования."""
        index = {}
        try:
            rows = self.db.get_replacements_by_grp(self.grp_id) or []
        except Exception:  # noqa: BLE001 — журнал не критичен для расчёта
            return {}
        for row in rows:
            row = list(row) + [None] * 9
            replace_date, part_number, equipment_type = row[1], row[2], row[3]
            model, work_type, reason = row[4], row[6], row[7]
            haystack = ' '.join(str(v or '') for v in
                                (work_type, reason, model, part_number)).lower()
            key = str(equipment_type or '').strip().lower()
            record = index.setdefault(key, {'fail': 0, 'damage': 0, 'poor': 0,
                                            'total': 0, 'entries': []})
            record['total'] += 1
            record['entries'].append({'date': replace_date, 'part': part_number,
                                      'work': work_type, 'reason': reason})
            if any(marker in haystack for marker in FAILURE_MARKERS):
                record['fail'] += 1
            if any(marker in haystack for marker in DAMAGE_MARKERS):
                record['damage'] += 1
            if any(marker in haystack for marker in POOR_REPAIR_MARKERS):
                record['poor'] += 1
        return index

    @staticmethod
    def _match_journal(equip, journal):
        """Находит записи журнала для элемента по типу оборудования."""
        name = str(equip.get('name') or '').strip().lower()
        for key, record in journal.items():
            if not key:
                continue
            if key == name or key in name or name in key:
                return record
        return None

    def _coefficients(self):
        """Актуальная запись журнала диагностики: A, B, C → Kобщ."""
        try:
            rows = self.db.get_technical_coefficients(self.grp_id) or []
        except Exception:  # noqa: BLE001
            return {}
        if not rows:
            return {}
        row = list(rows[0]) + [None] * 10
        return {'a': row[2], 'b': row[3], 'c': row[4],
                'source': f'журнал диагностики от {row[1]}',
                'k_db': row[5], 'date': row[1]}

    def _audit_results(self):
        """Добавляет замечания, которые видны только после самого расчёта."""
        result = self._result(PRIMARY_ALGORITHM)
        if result is None or result.error:
            return

        overdue, exhausted, no_data, skipped = [], [], [], []
        for element in result.elements:
            if element is None:
                continue
            if not element.used:
                skipped.append(element.name)
                continue
            if (element.z_base or 0) > 0 and element.z_element <= 0:
                exhausted.append(element.name)
            for detail in element.details:
                if (detail.get('z_base') is not None
                        and detail['z_base'] <= 0 < detail['age']):
                    overdue.append(f'{detail["name"]} ({element.name})')

        if overdue:
            self.warnings.append(
                f'Нормативный срок отработан запчастями ({len(overdue)}): '
                + ', '.join(overdue[:4])
                + ('…' if len(overdue) > 4 else '')
                + ' — их ресурс принят равным нулю.')
        if exhausted:
            self.warnings.append(
                f'Ресурс исчерпан поправками у элементов: {", ".join(exhausted)}.')
        if skipped:
            self.warnings.append(
                f'Не вошли в расчёт как некритические: {len(skipped)} элементов '
                f'(учитываются только в {algo_label(0)} и {algo_label(1)}).')

    # ---------------------------------------------------------- Рендеринг

    def _result(self, number):
        return self.results.get(number)

    def _rating(self, value):
        if value <= 0:
            return 'РЕСУРС ИСЧЕРПАН'
        if value < 1:
            return 'КРИТИЧЕСКИЙ · менее 1 года'
        if value < 3:
            return 'НИЗКИЙ · 1-3 года'
        if value < 5:
            return 'СРЕДНИЙ · 3-5 лет'
        return 'ВЫСОКИЙ · более 5 лет'

    def _color(self, value):
        if value <= 0:
            return BAD
        if value < 1:
            return BAD
        if value < 3:
            return WARN
        if value < 5:
            return '#b8860b'
        return GOOD

    def _update_header(self):
        result = self._result(PRIMARY_ALGORITHM)
        used = len(result.used_elements) if result else 0
        self.header_sub.config(
            text=f'{self.grp_name}  ·  элементов в расчёте: {used}'
                 f'  ·  методика: {algo_label(PRIMARY_ALGORITHM)}')

