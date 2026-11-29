"""График изменений проверяемого параметра по датам.

Окно открывается из раздела «Техническое диагностирование». Точки — это
проверки одного параметра одного оборудования (или всего оборудования ГРП,
если выбрано «Всё оборудование»), разложенные по датам. Значение выбирается
из тех, что записаны в проверке: «Факт макс», «Факт мин» или «Режим».

Отклонения от допуска выделяются красным, а при выборе одного оборудования
на графике видны и сами границы допуска — пунктиром. График рисуется на
Canvas без внешних библиотек: приложению не нужна matplotlib ради одного
экрана, а шрифты и цвета остаются общими с остальным интерфейсом.
"""
import tkinter as tk
from datetime import date
from tkinter import ttk
from typing import List, Tuple

from core import diagnostic_log
from ui.widgets_calc import BAD, CARD, LINE, SUB, TEXT, WARN, F_BODY
from ui.window_utils import fit_window

ALL_EQUIPMENT = 'Всё оборудование'

# Цвета линий оборудования: соседние оттенки различимы и на белом фоне,
# и в распечатке.
SERIES_COLORS = ('#2158d4', '#0d8a4e', '#a86a00', '#7b3fb5', '#0a7c8a',
                 '#b45309', '#5a6678', '#9a3b6a')

# Поля графика: слева — подписи значений, снизу — даты, сверху — поля под
# легенду и подпись выбранного значения.
PAD_LEFT = 74
PAD_RIGHT = 22
PAD_TOP = 42
PAD_BOTTOM = 62
Y_TICKS = 5
X_TICKS = 7
POINT_RADIUS = 4


def number_text(value: float) -> str:
    """Число в кПа для подписи: «1,3», «300», «0,75»."""
    text = f'{value:.2f}'.rstrip('0').rstrip('.')
    return text.replace('.', ',')


def _date_label(key: Tuple[int, int, int]) -> str:
    """Дата точки на оси: «12.01.24» — коротко, чтобы подписи не слипались."""
    return date(*key).strftime('%d.%m.%y')


def _default_selection(rows) -> Tuple[str, str]:
    """Что показать при открытии: (параметр, графа значения).

    Берётся сочетание с наибольшим числом числовых точек. Проверки
    герметичности записывают «герметично» вместо числа, и если выбирать
    только по частоте, график открывался бы пустым.
    """
    best = ('', diagnostic_log.CHART_VALUES[0][0])
    best_count = 0
    for key, _label in diagnostic_log.CHART_VALUES:
        counts = {}
        for row in rows:
            name = diagnostic_log.value(row, 'parameter')
            if name and diagnostic_log.to_number(
                    diagnostic_log.value(row, key)) is not None:
                counts[name] = counts.get(name, 0) + 1
        for name, count in counts.items():
            if count > best_count:
                best, best_count = (name, key), count

    if best[0]:
        return best
    names = sorted({diagnostic_log.value(row, 'parameter') for row in rows} - {''})
    return (names[0] if names else '', best[1])


class DiagnosticsChartWindow:
    """Окно «График изменений»: параметр по датам, по одному ГРП."""

    def __init__(self, parent, rows, grp_name: str = ''):
        self.rows = list(rows or [])
        self.grp_name = grp_name or 'ГРП'
        self._redraw_job = None
        self._hit_points = []          # (x, y, точка) — для подсказки под курсором
        self._last_width = 0
        self._last_height = 0

        self.window = tk.Toplevel(parent)
        self.window.title(f'График изменений · {self.grp_name}')
        self.window.configure(bg=CARD)
        self.window.transient(parent)
        self.window.bind('<Destroy>', self._on_destroy, add='+')

        self.parameters = sorted(
            {diagnostic_log.value(row, 'parameter') for row in self.rows} - {''})
        self.value_keys = list(diagnostic_log.CHART_VALUES)

        self._build_ui()
        self.window.update_idletasks()
        fit_window(self.window, parent, min_width=760, min_height=460)
        self._redraw()

    # ------------------------------------------------------------------ UI

    def _build_ui(self):
        header = tk.Frame(self.window, bg=CARD)
        header.pack(fill=tk.X, padx=16, pady=(14, 0))
        tk.Label(header, text='График изменений параметра', bg=CARD, fg=TEXT,
                 font=('Segoe UI', 14, 'bold')).pack(anchor=tk.W)
        tk.Label(header, text=f'{self.grp_name} · значения проверок по датам',
                 bg=CARD, fg=SUB, font=F_BODY).pack(anchor=tk.W, pady=(2, 0))

        controls = tk.Frame(self.window, bg=CARD)
        controls.pack(fill=tk.X, padx=16, pady=(10, 6))

        tk.Label(controls, text='Параметр:', bg=CARD, fg=TEXT,
                 font=F_BODY).pack(side=tk.LEFT)
        initial_parameter, initial_key = _default_selection(self.rows)
        self.parameter_var = tk.StringVar(value=initial_parameter)
        self.parameter_combo = ttk.Combobox(
            controls, textvariable=self.parameter_var, state='readonly',
            width=34, values=self.parameters or ['—'])
        _configure_combo_dropdown(self.parameter_combo, min_width=34)
        self.parameter_combo.pack(side=tk.LEFT, padx=(5, 14))
        self.parameter_combo.bind('<<ComboboxSelected>>',
                                  self._on_parameter_changed)

        tk.Label(controls, text='Оборудование:', bg=CARD, fg=TEXT,
                 font=F_BODY).pack(side=tk.LEFT)
        self.equipment_var = tk.StringVar(value=ALL_EQUIPMENT)
        self.equipment_combo = ttk.Combobox(
            controls, textvariable=self.equipment_var, state='readonly',
            width=24, values=[ALL_EQUIPMENT])
        _configure_combo_dropdown(self.equipment_combo, min_width=24)
        self.equipment_combo.pack(side=tk.LEFT, padx=(5, 14))
        self.equipment_combo.bind('<<ComboboxSelected>>', self._schedule_redraw)

        tk.Label(controls, text='Значение:', bg=CARD, fg=TEXT,
                 font=F_BODY).pack(side=tk.LEFT)
        initial_label = next(label for key, label in self.value_keys
                             if key == initial_key)
        self.value_var = tk.StringVar(value=initial_label)
        self.value_combo = ttk.Combobox(
            controls, textvariable=self.value_var, state='readonly', width=14,
            values=[label for _key, label in self.value_keys])
        _configure_combo_dropdown(self.value_combo, min_width=14)
        self.value_combo.pack(side=tk.LEFT, padx=(5, 0))
        self.value_combo.bind('<<ComboboxSelected>>', self._schedule_redraw)

        self.canvas = tk.Canvas(self.window, bg=CARD, highlightthickness=1,
                                highlightbackground=LINE, bd=0)
        self.canvas.pack(fill=tk.BOTH, expand=True, padx=16, pady=(0, 4))
        self.canvas.bind('<Configure>', self._on_resize)
        self.canvas.bind('<Motion>', self._on_motion)
        self.canvas.bind('<Leave>', lambda _e: self._set_hover(''))

        self.hover = tk.Label(self.window, text='', bg=CARD, fg=SUB,
                              font=F_BODY, anchor=tk.W, justify=tk.LEFT)
        self.hover.pack(fill=tk.X, padx=16, pady=(0, 10))

        self._refresh_equipment_values()
        self._set_hover('Наведите курсор на точку — покажу дату, оборудование '
                        'и значение.')

    def _refresh_equipment_values(self):
        """Список оборудования — того, у которого есть проверки параметра."""
        parameter = self.parameter_var.get()
        values = sorted({
            diagnostic_log.value(row, 'equipment') for row in self.rows
            if diagnostic_log.value(row, 'parameter') == parameter
            and diagnostic_log.value(row, 'equipment')
        })
        options = [ALL_EQUIPMENT] + values
        self.equipment_combo.config(values=options)
        if self.equipment_var.get() not in options:
            self.equipment_var.set(ALL_EQUIPMENT)

    def _value_key(self) -> str:
        label = self.value_var.get()
        for key, text in self.value_keys:
            if text == label:
                return key
        return self.value_keys[0][0]

    def _on_parameter_changed(self, _event=None):
        self._refresh_equipment_values()
        self._schedule_redraw()

    # ------------------------------------------------------------- рисование

    def _schedule_redraw(self, _event=None):
        if self._redraw_job is not None:
            try:
                self.window.after_cancel(self._redraw_job)
            except tk.TclError:
                pass
        self._redraw_job = self.window.after(60, self._redraw)

    def _on_resize(self, event=None):
        """Перерисовать при изменении размера окна.

        Событие <Configure> при лете приходит десятки раз подряд, поэтому
        перерисовка откладывается: иначе окно дёргается при перетаскивании.
        """
        if event is not None and (event.width, event.height) == (
                self._last_width, self._last_height):
            return
        if event is not None:
            self._last_width, self._last_height = event.width, event.height
        self._schedule_redraw()

    def _points(self) -> List[dict]:
        parameter = self.parameter_var.get()
        equipment = self.equipment_var.get()
        return diagnostic_log.chart_points(
            self.rows, parameter, self._value_key(),
            '' if equipment == ALL_EQUIPMENT else equipment)

    def _redraw(self):
        self._redraw_job = None
        canvas = self.canvas
        try:
            canvas.delete('all')
        except tk.TclError:                 # окно уже закрыто
            return
        self._hit_points = []

        width = canvas.winfo_width()
        height = canvas.winfo_height()
        if width <= PAD_LEFT + PAD_RIGHT + 10 or height <= PAD_TOP + PAD_BOTTOM + 10:
            return

        points = self._points()
        if not points:
            self._draw_empty(width, height)
            return

        left, right = PAD_LEFT, width - PAD_RIGHT
        top, bottom = PAD_TOP, height - PAD_BOTTOM
        self._draw_legend(points, left, right)

        ordinals = [date(*point['date']).toordinal() for point in points]
        x_low, x_high = min(ordinals), max(ordinals)
        if x_low == x_high:
            x_low, x_high = x_low - 1, x_high + 1

        values = [point['value'] for point in points]
        equipment = self.equipment_var.get()
        single = equipment != ALL_EQUIPMENT
        if single:
            bounds = ([point['tol_min'] for point in points if point['tol_min'] is not None]
                      + [point['tol_max'] for point in points if point['tol_max'] is not None])
            values += bounds
        y_low, y_high = self._y_bounds(min(values), max(values))

        def to_x(point):
            return left + (date(*point['date']).toordinal() - x_low) / (x_high - x_low) * (right - left)

        def to_y(value):
            return bottom - (value - y_low) / (y_high - y_low) * (bottom - top)

        self._draw_axes(left, right, top, bottom, x_low, x_high, y_low, y_high,
                        points)
        if single:
            self._draw_tolerance(points, left, right, to_y, top, bottom)

        self._draw_series(points, to_x, to_y, self.value_var.get())

    def _y_bounds(self, low: float, high: float) -> Tuple[float, float]:
        """Границы по вертикали с запасом, чтобы крайние точки не липли к рамке."""
        if abs(high - low) < 1e-9:
            pad = max(abs(high) * 0.1, 1.0)
        else:
            pad = (high - low) * 0.08
        return low - pad, high + pad

    def _draw_axes(self, left, right, top, bottom, x_low, x_high, y_low, y_high,
                   points):
        canvas = self.canvas
        # Горизонтальная сетка и подписи значений по оси Y.
        for index in range(Y_TICKS + 1):
            value = y_low + (y_high - y_low) * index / Y_TICKS
            y = bottom - (bottom - top) * index / Y_TICKS
            canvas.create_line(left, y, right, y, fill=LINE)
            canvas.create_text(left - 8, y, text=number_text(value), anchor=tk.E,
                               fill=SUB, font=('Segoe UI', 9))

        # Вертикальная ось и подпись единиц.
        canvas.create_line(left, top, left, bottom, fill='#9aa6b5')
        canvas.create_text(12, top - 24, text='кПа', anchor=tk.W, fill=SUB,
                           font=('Segoe UI', 9, 'bold'))

        # Подписи дат: если точек больше, чем помещается подписей, берём
        # равномерную выборку уникальных дат.
        dates = sorted({point['date'] for point in points})
        if len(dates) > X_TICKS:
            step = (len(dates) - 1) / (X_TICKS - 1)
            dates = [dates[round(index * step)] for index in range(X_TICKS)]
        for key in dates:
            ordinal = date(*key).toordinal()
            x = left + (ordinal - x_low) / (x_high - x_low) * (right - left)
            canvas.create_line(x, bottom, x, bottom + 5, fill='#9aa6b5')
            canvas.create_text(x, bottom + 18, text=_date_label(key),
                               fill=SUB, font=('Segoe UI', 9))

    def _draw_tolerance(self, points, left, right, to_y, top, bottom):
        """Границы допуска пунктиром — только для одного оборудования.

        У разных единиц допуски могут быть разными, и общая линия на всех
        вводила бы в заблуждение, поэтому для «Всё оборудование» она не
        рисуется.
        """
        canvas = self.canvas
        low = min((point['tol_min'] for point in points
                   if point['tol_min'] is not None), default=None)
        high = max((point['tol_max'] for point in points
                    if point['tol_max'] is not None), default=None)
        for value, label in ((low, 'допуск мин'), (high, 'допуск макс')):
            if value is None:
                continue
            y = to_y(value)
            if not (top <= y <= bottom):
                continue
            canvas.create_line(left, y, right, y, fill=WARN, dash=(6, 4))
            canvas.create_text(right - 4, y - 9, text=f'{label} {number_text(value)}',
                               anchor=tk.E, fill=WARN, font=('Segoe UI', 9))

    def _draw_series(self, points, to_x, to_y, value_label):
        canvas = self.canvas
        # Подписи значений — только на разреженном графике: при сотне точек
        # числа наезжают друг на друга и закрывают сами линии.
        show_values = len(points) <= 24
        grouped = {}
        for point in points:
            grouped.setdefault(point['equipment'], []).append(point)

        for index, (equipment, series) in enumerate(grouped.items()):
            color = SERIES_COLORS[index % len(SERIES_COLORS)]
            series = sorted(series, key=lambda point: point['date'])
            coordinates = [(to_x(point), to_y(point['value'])) for point in series]
            if len(coordinates) > 1:
                canvas.create_line(
                    [coordinate for pair in coordinates for coordinate in pair],
                    fill=color, width=2, smooth=False)
            for point, (x, y) in zip(series, coordinates):
                deviation = (point['result'].strip().lower()
                             == diagnostic_log.RESULT_DEVIATION)
                canvas.create_oval(
                    x - POINT_RADIUS, y - POINT_RADIUS,
                    x + POINT_RADIUS, y + POINT_RADIUS,
                    fill=BAD if deviation else color,
                    outline=BAD if deviation else color, width=1)
                self._hit_points.append((x, y, point, value_label))
                # Число над точкой: на графике из нескольких точек важна
                # каждая, а наводить курсор на все подряд неудобно.
                if show_values:
                    canvas.create_text(x, y - 10, text=number_text(point['value']),
                                       fill=BAD if deviation else color,
                                       font=('Segoe UI', 9))

    def _draw_legend(self, points, left, right):
        """Легенда по оборудованию — короткими подписями в верхней строке."""
        canvas = self.canvas
        equipment = []
        for point in points:
            if point['equipment'] not in equipment:
                equipment.append(point['equipment'])
        x = left
        y = 18
        for index, name in enumerate(equipment[:6]):
            color = SERIES_COLORS[index % len(SERIES_COLORS)]
            canvas.create_line(x, y, x + 18, y, fill=color, width=3)
            text = name if len(name) <= 24 else name[:23] + '…'
            item = canvas.create_text(x + 23, y, text=text, anchor=tk.W,
                                      fill=TEXT, font=('Segoe UI', 9))
            bounds = canvas.bbox(item)
            x = (bounds[2] if bounds else x + 120) + 18
            if x > right:
                break
        if len(equipment) > 6:
            canvas.create_text(right, y, text=f'и ещё {len(equipment) - 6}',
                               anchor=tk.E, fill=SUB, font=('Segoe UI', 9))

    def _draw_empty(self, width, height):
        self.canvas.create_text(
            width // 2, height // 2,
            text='Нет числовых значений для выбранного параметра и вида.\n'
                 'Проверьте, что в записях заполнены «факт» или «режим».',
            fill=SUB, font=F_BODY, justify=tk.CENTER)

    # ------------------------------------------------------------ подсказка

    def _set_hover(self, text: str):
        try:
            self.hover.config(text=text or 'Наведите курсор на точку — покажу '
                                           'дату, оборудование и значение.')
        except tk.TclError:
            pass

    def _on_motion(self, event):
        nearest = None
        distance = 12
        for x, y, point, value_label in self._hit_points:
            found = ((event.x - x) ** 2 + (event.y - y) ** 2) ** 0.5
            if found <= distance:
                distance = found
                nearest = (point, value_label)
        if nearest is None:
            self._set_hover('')
            return
        point, value_label = nearest
        result = point['result'] or 'результат не указан'
        self._set_hover(
            f'{point["date_text"]} · {point["equipment"]} · '
            f'{value_label}: {number_text(point["value"])} кПа · {result}')

    def _on_destroy(self, event=None):
        if event is not None and event.widget is not self.window:
            return
        if self._redraw_job is not None:
            try:
                self.window.after_cancel(self._redraw_job)
            except tk.TclError:
                pass
            self._redraw_job = None

    def close(self):
        try:
            self.window.destroy()
        except tk.TclError:
            pass
