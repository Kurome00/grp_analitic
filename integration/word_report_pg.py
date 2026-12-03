# -*- coding: utf-8 -*-
"""Word-отчёт по ГРП: сведения о ГРП и форма 6.2 расчёта остаточного ресурса.

Отчёт — приложение к паспорту ГРП, поэтому в нём только то, что переносится в
паспорт:

* титульный лист;
* раздел 1 — «Сведения о ГРП»: таблица по полям, которые пользователь ввёл в
  карточке ГРП (см. core.grp_passport);
* раздел 2 — форма 6.2 «Результаты расчёта остаточного ресурса»;
* подписи исполнителей.

Форму 6.2 собирает чистая функция form62_rows: она же проверяется тестами,
поэтому числа в отчёте не могут разойтись с тем, что пользователь видит в
окне расчёта.
"""
import os
from copy import deepcopy
from datetime import date, datetime
from typing import Dict, Iterator, List, Optional

from docx import Document
from docx.enum.section import WD_ORIENT, WD_SECTION
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt, RGBColor

from core import diagnostic_log, equipment_card, failure_log, grp_passport
from core.config import PROJECT_ROOT, resource_path
from core.grp_passport import report_rows
from core.lifetimes import expiry_date, parse_date
from core.timefmt import month_year_text, parse_years, years_to_text
from logic.algorithms import (
    DAMAGE_MARKERS,
    FAILURE_MARKERS,
    POOR_REPAIR_MARKERS,
    PRIMARY_ALGORITHM,
    AlgorithmParams,
    ElementResult,
    calculate_all_algorithms,
    num,
)

# ---------------------------------------------------------------------------
# Реквизиты документа (заполняются под конкретную организацию)
# ---------------------------------------------------------------------------

REPORT_META = {
    'organization': 'Гроднооблгаз',
    'department': 'Производственно-технический отдел',
    'city': 'г. Гродно',
    'doc_code': 'ГРО',
    'report_kind': 'ОТЧЁТ',
    'report_title': 'о результатах расчёта остаточного ресурса\n'
                    'оборудования газорегуляторного пункта',
}

# Шаблон отчёта: готовый файл примера, который заполняется данными ГРП.
REPORT_TEMPLATE = 'Грп пример отчета.docx'

# Цветовая схема
INK = (0, 0, 0)
GREY = (89, 89, 89)
RED = (176, 0, 0)

FILL_HEADER = 'D9E2F3'      # шапка таблицы
FILL_TOTAL = 'E8EDF5'        # чередование строк

BODY_FONT = 'Times New Roman'
BODY_SIZE = 14
TABLE_SIZE = 9


# ---------------------------------------------------------------------------
# Низкоуровневые помощники OOXML
# ---------------------------------------------------------------------------

def _shade(cell, fill):
    """Заливка ячейки таблицы."""
    properties = cell._tc.get_or_add_tcPr()
    shading = OxmlElement('w:shd')
    shading.set(qn('w:val'), 'clear')
    shading.set(qn('w:color'), 'auto')
    shading.set(qn('w:fill'), fill)
    properties.append(shading)


def _field(paragraph, instruction, size=BODY_SIZE, bold=False):
    """Вставляет поле Word (PAGE, NUMPAGES)."""
    run = paragraph.add_run()
    run.font.name = BODY_FONT
    run.font.size = Pt(size)
    run.font.bold = bold
    begin = OxmlElement('w:fldChar')
    begin.set(qn('w:fldCharType'), 'begin')
    instr = OxmlElement('w:instrText')
    instr.set(qn('xml:space'), 'preserve')
    instr.text = instruction
    separate = OxmlElement('w:fldChar')
    separate.set(qn('w:fldCharType'), 'separate')
    placeholder = OxmlElement('w:t')
    placeholder.text = '1'
    end = OxmlElement('w:fldChar')
    end.set(qn('w:fldCharType'), 'end')
    for node in (begin, instr, separate, placeholder, end):
        run._r.append(node)
    return run


def _page_border(section, size='12', space='24'):
    """Рамка вокруг страницы — оформление титульного листа."""
    borders = OxmlElement('w:pgBorders')
    borders.set(qn('w:offsetFrom'), 'page')
    for edge in ('top', 'left', 'bottom', 'right'):
        element = OxmlElement(f'w:{edge}')
        element.set(qn('w:val'), 'single')
        element.set(qn('w:sz'), size)
        element.set(qn('w:space'), space)
        element.set(qn('w:color'), '000000')
        borders.append(element)
    section._sectPr.append(borders)


def _horizontal_rule(paragraph, size='8'):
    """Горизонтальная линия-разделитель (нижняя граница абзаца)."""
    properties = paragraph._p.get_or_add_pPr()
    borders = OxmlElement('w:pBdr')
    bottom = OxmlElement('w:bottom')
    bottom.set(qn('w:val'), 'single')
    bottom.set(qn('w:sz'), size)
    bottom.set(qn('w:space'), '1')
    bottom.set(qn('w:color'), '808080')
    borders.append(bottom)
    properties.append(borders)


# ---------------------------------------------------------------------------
# Разметка страницы и стили
# ---------------------------------------------------------------------------

def _setup_section(section):
    """A4 с полями по ГОСТ: слева 30 мм, справа 15, сверху 20, снизу 20."""
    section.orientation = WD_ORIENT.PORTRAIT
    section.page_width, section.page_height = Cm(21.0), Cm(29.7)
    section.left_margin, section.right_margin = Cm(3.0), Cm(1.5)
    section.top_margin, section.bottom_margin = Cm(2.0), Cm(2.0)
    section.header_distance, section.footer_distance = Cm(1.0), Cm(1.0)


def _setup_styles(doc):
    """Единые стили документа."""
    normal = doc.styles['Normal']
    normal.font.name = BODY_FONT
    normal.font.size = Pt(BODY_SIZE)
    normal.font.color.rgb = RGBColor(*INK)
    paragraph_format = normal.paragraph_format
    paragraph_format.line_spacing = 1.5
    paragraph_format.space_after = Pt(0)
    paragraph_format.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY

    for level, size, align, before, after in (
            (1, BODY_SIZE, WD_ALIGN_PARAGRAPH.CENTER, 18, 12),
            (2, 13, WD_ALIGN_PARAGRAPH.LEFT, 14, 8)):
        style = doc.styles[f'Heading {level}']
        style.font.name = BODY_FONT
        style.font.size = Pt(size)
        style.font.bold = True
        style.font.color.rgb = RGBColor(*INK)
        style.font.italic = False
        style.paragraph_format.alignment = align
        style.paragraph_format.space_before = Pt(before)
        style.paragraph_format.space_after = Pt(after)
        style.paragraph_format.keep_with_next = True
        style.paragraph_format.line_spacing = 1.15

    caption = doc.styles['Caption']
    caption.font.name = BODY_FONT
    caption.font.size = Pt(12)
    caption.font.bold = False
    caption.font.italic = True
    caption.font.color.rgb = RGBColor(*INK)
    caption.paragraph_format.alignment = WD_ALIGN_PARAGRAPH.LEFT
    caption.paragraph_format.space_before = Pt(8)
    caption.paragraph_format.space_after = Pt(4)
    caption.paragraph_format.keep_with_next = True


# ---------------------------------------------------------------------------
# Текстовые блоки
# ---------------------------------------------------------------------------

def _body(doc, text, bold=False, color=INK, size=BODY_SIZE, align=None,
          indent=True, space_after=0, italic=False):
    paragraph = doc.add_paragraph()
    run = paragraph.add_run(text)
    run.font.name = BODY_FONT
    run.font.size = Pt(size)
    run.font.bold = bold
    run.font.italic = italic
    run.font.color.rgb = RGBColor(*color)
    if align is not None:
        paragraph.alignment = align
    if indent and align is None:
        paragraph.paragraph_format.first_line_indent = Cm(1.25)
    paragraph.paragraph_format.space_after = Pt(space_after)
    return paragraph


def _note(doc, text, color=GREY, space_after=6):
    """Примечание меньшим кеглем."""
    return _body(doc, text, color=color, size=11, indent=False, italic=True,
                 space_after=space_after)


def _section_title(doc, text):
    return doc.add_heading(text, level=1)


# ---------------------------------------------------------------------------
# Таблицы
# ---------------------------------------------------------------------------

def _cell_text(cell, text, bold=False, size=TABLE_SIZE, color=INK,
               align=WD_ALIGN_PARAGRAPH.CENTER, fill=None, italic=False):
    cell.text = ''
    paragraph = cell.paragraphs[0]
    paragraph.alignment = align
    paragraph.paragraph_format.space_before = Pt(2)
    paragraph.paragraph_format.space_after = Pt(2)
    paragraph.paragraph_format.line_spacing = 1.0
    run = paragraph.add_run(str(text) if text is not None else '—')
    run.font.name = BODY_FONT
    run.font.size = Pt(size)
    run.font.bold = bold
    run.font.italic = italic
    run.font.color.rgb = RGBColor(*color)
    if fill:
        _shade(cell, fill)


def _fix_widths(table, widths):
    """Фиксированная ширина колонок (иначе Word пересчитывает по содержимому)."""
    table.autofit = False
    layout = OxmlElement('w:tblLayout')
    layout.set(qn('w:type'), 'fixed')
    table._tbl.tblPr.append(layout)
    for row in table.rows:
        for index, width in enumerate(widths):
            if index < len(row.cells):
                row.cells[index].width = Cm(width)


def _repeat_header(row):
    """Повторять строку шапки на каждой странице."""
    properties = row._tr.get_or_add_trPr()
    header = OxmlElement('w:tblHeader')
    header.set(qn('w:val'), 'true')
    properties.append(header)


def _keep_together(row):
    """Запретить разрыв строки между страницами."""
    properties = row._tr.get_or_add_trPr()
    cant_split = OxmlElement('w:cantSplit')
    properties.append(cant_split)


def _table_caption(doc, number, title):
    paragraph = doc.add_paragraph(style='Caption')
    run = paragraph.add_run(f'Таблица {number} — {title}')
    run.font.name = BODY_FONT
    run.font.size = Pt(12)
    run.font.italic = True
    run.font.color.rgb = RGBColor(*INK)
    return paragraph


def _build_table(doc, headers, rows, widths, aligns=None, size=TABLE_SIZE,
                 header_size=None):
    """Таблица с повторяющейся шапкой и чередованием строк."""
    table = doc.add_table(rows=1 + len(rows), cols=len(headers))
    table.style = 'Table Grid'
    table.alignment = WD_TABLE_ALIGNMENT.CENTER

    for index, header in enumerate(headers):
        _cell_text(table.rows[0].cells[index], header, bold=True,
                   size=header_size or size, fill=FILL_HEADER)
    _repeat_header(table.rows[0])
    _keep_together(table.rows[0])

    for row_index, row in enumerate(rows, start=1):
        fill = FILL_TOTAL if row_index % 2 == 0 else None
        for column, value in enumerate(row):
            align = (aligns[column] if aligns and column < len(aligns)
                     else WD_ALIGN_PARAGRAPH.CENTER)
            _cell_text(table.rows[row_index].cells[column], value, size=size,
                       align=align, fill=fill)
        _keep_together(table.rows[row_index])

    _fix_widths(table, widths)
    return table


# ---------------------------------------------------------------------------
# Титульный лист и подписи
# ---------------------------------------------------------------------------

def _title_page(doc, grp_name, grp_id, generated_at):
    """Титульный лист с рамкой и реквизитами."""
    section = doc.sections[0]
    _setup_section(section)
    _page_border(section)

    _body(doc, REPORT_META['organization'], bold=True, size=14,
          align=WD_ALIGN_PARAGRAPH.CENTER, indent=False)
    _body(doc, REPORT_META['department'], size=12,
          align=WD_ALIGN_PARAGRAPH.CENTER, indent=False, color=GREY)
    rule = doc.add_paragraph()
    rule.paragraph_format.space_before = Pt(6)
    rule.paragraph_format.space_after = Pt(6)
    _horizontal_rule(rule)

    _body(doc, REPORT_META['report_kind'], bold=True, size=26,
          align=WD_ALIGN_PARAGRAPH.CENTER, indent=False, space_after=10)
    for line in REPORT_META['report_title'].split('\n'):
        _body(doc, line, bold=True, size=16, align=WD_ALIGN_PARAGRAPH.CENTER,
              indent=False, space_after=2)

    for _ in range(4):
        doc.add_paragraph()

    details = [
        ('Объект оценки', f'ГРП «{grp_name}»'),
        ('Идентификатор объекта в системе', f'№ {grp_id}'),
        ('Шифр документа', REPORT_META['doc_code']),
        ('Редакция', '1.0'),
        ('Дата формирования', generated_at.strftime('%d.%m.%Y')),
        ('Режим доступа', 'Для служебного пользования'),
    ]
    table = doc.add_table(rows=len(details), cols=2)
    table.alignment = WD_TABLE_ALIGNMENT.CENTER
    for index, (label, value) in enumerate(details):
        _cell_text(table.rows[index].cells[0], label, align=WD_ALIGN_PARAGRAPH.RIGHT,
                   size=12, color=GREY)
        _cell_text(table.rows[index].cells[1], value, align=WD_ALIGN_PARAGRAPH.LEFT,
                   size=12, bold=True)
    _fix_widths(table, [8.0, 7.5])

    for _ in range(5):
        doc.add_paragraph()

    rule = doc.add_paragraph()
    rule.paragraph_format.space_before = Pt(6)
    rule.paragraph_format.space_after = Pt(6)
    _horizontal_rule(rule)

    _body(doc, REPORT_META['city'], size=13, align=WD_ALIGN_PARAGRAPH.CENTER,
          indent=False, space_after=2)
    _body(doc, str(generated_at.year), size=13, bold=True,
          align=WD_ALIGN_PARAGRAPH.CENTER, indent=False)


def _page_footer(section):
    """Колонтитул с номером страницы по центру (без наследования)."""
    section.footer.is_linked_to_previous = False
    footer = section.footer
    for paragraph in footer.paragraphs[1:]:
        paragraph._p.getparent().remove(paragraph._p)
    paragraph = footer.paragraphs[0]
    for run in list(paragraph.runs):
        run._r.getparent().remove(run._r)
    paragraph.alignment = WD_ALIGN_PARAGRAPH.CENTER
    run = paragraph.add_run('— ')
    run.font.name = BODY_FONT
    run.font.size = Pt(11)
    _field(paragraph, 'PAGE', size=11)
    run = paragraph.add_run(' —')
    run.font.name = BODY_FONT
    run.font.size = Pt(11)


def _signatures(doc, generated_at):
    """Подписи исполнителей."""
    _body(doc, '', indent=False)
    table = doc.add_table(rows=4, cols=3)
    table.alignment = WD_TABLE_ALIGNMENT.CENTER
    rows = [
        ('Исполнитель', '', '_____________________'),
        ('Проверил', '', '_____________________'),
        ('Утвердил', '', '_____________________'),
        ('Дата выдачи', generated_at.strftime('%d.%m.%Y'), ''),
    ]
    for index, (label, value, signature) in enumerate(rows):
        _cell_text(table.rows[index].cells[0], label, align=WD_ALIGN_PARAGRAPH.LEFT,
                   size=12, bold=True)
        _cell_text(table.rows[index].cells[1], value, align=WD_ALIGN_PARAGRAPH.LEFT,
                   size=12, color=GREY)
        _cell_text(table.rows[index].cells[2], signature,
                   align=WD_ALIGN_PARAGRAPH.LEFT, size=12)
    _fix_widths(table, [4.5, 6.0, 5.0])


# ---------------------------------------------------------------------------
# Подготовка данных расчёта
# ---------------------------------------------------------------------------

def _match_journal(name, journal):
    """Записи журнала замен для типа оборудования."""
    low = str(name or '').strip().lower()
    for key, record in journal.items():
        if key and (key == low or key in low or low in key):
            return record
    return None


def _load_journal(db, grp_id):
    """Журнал замен, сгруппированный по типу оборудования.

    Отказы, повреждения и качество ремонта из журнала — вход расчёта
    (k_повр и K_рем), а не только украшение отчёта, поэтому читается всегда.
    """
    journal = {}
    try:
        rows = db.get_replacements_by_grp(grp_id) or []
    except Exception:  # noqa: BLE001 — журнал не критичен для отчёта
        return journal
    for row in rows:
        row = list(row) + [None] * 9
        haystack = ' '.join(str(v or '') for v in
                            (row[6], row[7], row[4], row[2])).lower()
        key = str(row[3] or '').strip().lower()
        record = journal.setdefault(key, {'fail': 0, 'damage': 0, 'poor': 0, 'total': 0})
        record['total'] += 1
        if any(marker in haystack for marker in FAILURE_MARKERS):
            record['fail'] += 1
        if any(marker in haystack for marker in DAMAGE_MARKERS):
            record['damage'] += 1
        if any(marker in haystack for marker in POOR_REPAIR_MARKERS):
            record['poor'] += 1
    return journal


def _calc_inputs(db, grp_id, equipment_rows, journal):
    """Входные данные для расчёта остаточного ресурса."""
    payload = []
    for row in equipment_rows:
        row = list(row) + [None] * 4
        equip = {'name': row[1] or '', 'equipment_id': row[0],
                 'install_date': row[2], 'removal_date': row[3]}

        details = []
        try:
            parts = db.get_equipment_parts_full(row[0]) or []
        except Exception:  # noqa: BLE001
            parts = []
        for part in parts:
            part = list(part) + [None] * 8
            norm_years, removal, replaceable = part[3], part[5], part[7]
            if removal or not norm_years or float(norm_years) <= 0:
                continue
            details.append({'name': part[2] or 'Запчасть',
                            'norm_years': float(norm_years),
                            'install_date': part[4] or row[2],
                            'is_replaceable': bool(replaceable)})
        replaceable = [d for d in details if d['is_replaceable']]
        equip['details'] = replaceable or details

        record = _match_journal(equip['name'], journal)
        if record:
            equip['failures'] = record['fail']
            equip['damages'] = record['damage']
            if record['poor']:
                equip['repair'] = {'quality': 'poor'}
            elif record['total']:
                equip['repair'] = {'quality': 'new'}
        payload.append(equip)
    return payload


# ---------------------------------------------------------------------------
# Форма 6.2
# ---------------------------------------------------------------------------

# Вариант расчёта, по которому печатается форма 6.2.
FORM62_ALGORITHMS = (PRIMARY_ALGORITHM,)

# Категории критических элементов в порядке формы 6.2:
# (ключ расчёта, слово в подписи, обозначение в форме).
FORM62_CATEGORIES = (
    ('regulator', 'регулятор', 'рег'),
    ('pzk', 'ПЗК', 'пзк'),
    ('psk', 'ПСК', 'пск'),
    ('filter', 'фильтр', 'фильтр'),
    ('valve', 'арматура', 'арматура'),
)

FORM62_KEYS = tuple(key for key, _word, _abbr in FORM62_CATEGORIES)

FORM62_HEADERS = ('Параметр', 'Обозначение', 'Значение', 'Ед. изм.', 'Примечание')

EMPTY = '—'


def _usable(result) -> bool:
    """Выполнен ли расчёт: у неудачного результата заполнено поле error."""
    return result is not None and not result.error


def _trim_num(value, digits: int = 3) -> str:
    """Число без хвостовых нулей: «2,000» → «2», «10,000» → «10».

    Так печатается базовый ресурс: он приходит из норматива целым, и «2,000»
    в форме читалось бы как измеренное значение. Нераспознанное число («—»)
    возвращается как есть.
    """
    text = num(value, digits)
    if text == EMPTY or ',' not in text:
        return text
    return text.rstrip('0').rstrip(',') or text


def _z_text(value) -> str:
    """Ресурс в годах: три знака, хвостовые нули срезаны, но не все.

    «1,388» и «9,198» печатаются как есть, а «10,000» — как «10,0»: один знак
    остаётся всегда, иначе целое терялось бы среди дробных значений колонки.
    """
    text = num(value, 3)
    if text == EMPTY or ',' not in text:
        return text
    trimmed = text.rstrip('0')
    return trimmed if not trimmed.endswith(',') else trimmed + '0'


def _category_elements(result) -> Dict[str, ElementResult]:
    """По одному элементу на категорию формы 6.2 — определяющему её ресурс.

    Это элемент с наименьшим ресурсом (при равенстве — тот, чьё имя идёт
    раньше: тот же порядок, что у слабого звена в расчёте). Минимум по этим
    элементам равен ресурсу ГРП: в расчёт входят только критические
    элементы, и каждый попадает ровно в одну категорию.
    """
    chosen: Dict[str, ElementResult] = {}
    if not _usable(result):
        return chosen
    for element in result.elements:
        key = element.critical_key
        if not element.used or key not in FORM62_KEYS:
            continue
        current = chosen.get(key)
        if current is None or (element.z_element, element.name) < (
                current.z_element, current.name):
            chosen[key] = element
    return chosen


def _governing(chosen: Dict[str, ElementResult]) -> Optional[ElementResult]:
    """Элемент, задающий срок ГРП: минимум ресурса среди категорий."""
    if not chosen:
        return None
    return min(chosen.values(), key=lambda e: (e.z_element, e.name))


def _base_note(element: Optional[ElementResult]) -> str:
    """Откуда взят базовый ресурс элемента.

    ЭО — экспертная оценка. Приписка «min(Zбаза d)» ставится, когда база взята
    минимумом по заменяемым деталям: каскад вариантов расчёта строит такую базу
    формулой, начинающейся с «min(», и по ней это и видно.
    """
    if element is None:
        return EMPTY
    return 'ЭО min(Zбаза d)' if 'min(' in (element.z_base_formula or '') else 'ЭО'


def _product(element: Optional[ElementResult]) -> str:
    """Примечание к итоговому ресурсу: база и поправки произведением.

    Как в самой формуле расчёта: Z = Zбаза × Kсост × Kусл × Kрем × kповр.
    Базовый ресурс печатается без хвостовых нулей, коэффициент технического
    состояния — тремя знаками: он считается по состоянию элемента, и «1» на
    его месте скрывало бы, что состояние учитывалось.
    """
    if element is None:
        return EMPTY
    factors = (_trim_num(element.z_base), num(element.k_state, 3),
               num(element.k_cond, 1), num(element.k_repair, 1),
               num(element.k_fail, 1))
    return ' × '.join(factors)


def _min_note(chosen: Dict[str, ElementResult]) -> str:
    """Примечание строки «Слабое звено»: из чего выбран минимум."""
    values = [chosen[key].z_element for key in FORM62_KEYS if key in chosen]
    if not values:
        return EMPTY
    return 'min(' + '; '.join(_z_text(value) for value in values) + ')'


def _weak_value(result, chosen: Dict[str, ElementResult]) -> str:
    """Слабое звено словом — категория элемента с наименьшим ресурсом."""
    if not chosen:
        return EMPTY
    key = getattr(result, 'weak_element_key', None)
    if key not in FORM62_KEYS:
        # Категорию определяем сами: слабое звено может быть не
        # записано (например, результат собран вне расчёта).
        key = _governing(chosen).critical_key
    for category, word, _abbr in FORM62_CATEGORIES:
        if category == key:
            return word
    return EMPTY


def form62_rows(result, params: AlgorithmParams = None,
                today=None) -> List[List[str]]:
    """Строки формы 6.2 по результату расчёта.

    Двадцать три строки — как в форме паспорта: базовые ресурсы, коэффициенты
    технического состояния, общие поправки, итоговые ресурсы, слабое звено,
    остаточный ресурс ГРП и срок следующего диагностирования. Шапку добавляет
    таблица отчёта.

    Если расчёт не выполнен, строки остаются, а значения пусты: форма не
    должна пропадать из документа — причину печатает отчёт отдельной строкой.
    """
    params = params or AlgorithmParams()
    today = parse_date(today) or date.today()
    chosen = _category_elements(result)
    governing = _governing(chosen)
    rows: List[List[str]] = []

    # 1-5. Базовый ресурс: у элемента с деталями он взят минимумом по деталям.
    for key, word, abbr in FORM62_CATEGORIES:
        element = chosen.get(key)
        rows.append([f'Базовый ресурс ({word})', f'Zбаза,{abbr}',
                     EMPTY if element is None else _trim_num(element.z_base),
                     'лет', _base_note(element)])

    # 6-10. Коэффициент технического состояния считается по каждому элементу.
    for key, word, abbr in FORM62_CATEGORIES:
        element = chosen.get(key)
        rows.append([f'Коэффициент тех. состояния ({word})', f'Kсост,{abbr}',
                     EMPTY if element is None else num(element.k_state, 3),
                     EMPTY, 'Из расчетов' if element is not None else EMPTY])

    # 11-13. Поправки, одинаковые для всех элементов ГРП: они задаются на
    # объект целиком, поэтому в форме стоят по одной строке, а не по категориям.
    for label, abbr, attribute in (
            ('Коэффициент условий эксплуатации', 'Kусл', 'k_cond'),
            ('Коэффициент качества ремонта', 'Kрем', 'k_repair'),
            ('Коэффициент повреждений и отказов', 'kповр', 'k_fail')):
        rows.append([label, abbr,
                     EMPTY if governing is None
                     else num(getattr(governing, attribute), 1), EMPTY,
                     'Для всех элементов' if governing is not None else EMPTY])

    # 14-18. Итоговый ресурс элемента и его расчёт.
    for key, word, abbr in FORM62_CATEGORIES:
        element = chosen.get(key)
        rows.append([f'Итоговый ресурс ({word})', f'Z{abbr}',
                     EMPTY if element is None else _z_text(element.z_element),
                     'лет', _product(element)])

    # 19. Слабое звено — минимум по представителям категорий.
    rows.append(['Слабое звено', 'Zслабое', _weak_value(result, chosen),
                 EMPTY, _min_note(chosen)])

    # 20. Остаточный ресурс ГРП — ресурс слабого звена.
    rows.append(['Остаточный ресурс ГРП', 'ZГРП',
                 _z_text(result.result) if _usable(result) else EMPTY, 'лет',
                 'Ресурс слабого звена' if chosen else EMPTY])

    # 21-23. Срок следующего диагностирования и его дата.
    next_years = result.next_diagnosis if _usable(result) else None
    months = None if next_years is None else next_years * 12
    rows.append([
        'Срок следующего диагностирования', 'Tслед_диагн',
        EMPTY if next_years is None else num(next_years), 'лет',
        EMPTY if next_years is None else
        f'min({_z_text(result.result)} × {_trim_num(params.reserve, 2)}; '
        f'{_trim_num(params.max_diag_interval, 1)})'])
    rows.append([
        'Срок следующего диагностирования', 'Tслед_диагн',
        EMPTY if months is None else num(months, 2), 'мес.',
        EMPTY if months is None else f'{num(next_years)} × 12'])
    rows.append([
        'Рекомендуемая дата следующего диагностирования', EMPTY,
        month_year_text(expiry_date(next_years, today)), EMPTY,
        EMPTY if months is None else
        f'{today.strftime("%d.%m.%Y")} + {num(months, 2)} мес.'])
    return rows


# ---------------------------------------------------------------------------
# Заполнение шаблона «Грп пример отчета.docx»
# ---------------------------------------------------------------------------

def _template_path() -> str:
    """Путь к шаблону отчёта и в исходниках, и в сборке PyInstaller."""
    candidates = (resource_path(REPORT_TEMPLATE),
                  os.path.join(PROJECT_ROOT, REPORT_TEMPLATE))
    for path in candidates:
        if os.path.isfile(path):
            return path
    raise FileNotFoundError(f'Не найден шаблон отчёта: {candidates[-1]}')


def _safe_rows(db, method: str, grp_id: int) -> list:
    """Выборка, которой может не быть в упрощённом db теста."""
    getter = getattr(db, method, None)
    if getter is None:
        return []
    try:
        return getter(grp_id) or []
    except Exception:  # noqa: BLE001 — отчёт не должен падать из-за журнала
        return []


def _paragraphs(doc) -> Iterator:
    """Все абзацы документа, включая ячейки таблиц и вложенные таблицы."""
    def from_cell(cell):
        for par in cell.paragraphs:
            yield par
        for table in cell.tables:
            for row in table.rows:
                for nested in row.cells:
                    yield from from_cell(nested)

    for par in doc.paragraphs:
        yield par
    for table in doc.tables:
        for row in table.rows:
            for cell in row.cells:
                yield from from_cell(cell)


def _replace_in_paragraph(paragraph, old, new) -> bool:
    """Заменить подстроку в абзаце, даже если она разрезана на фрагменты.

    Текст примера разбит на фрагменты ради подчёркиваний и кавычек, поэтому
    простой проход по runs пропускает часть подстановок. Здесь подстрока
    ищется во всём тексте абзаца, а новый текст попадает в первый затронутый
    фрагмент: остальные фрагменты сохраняют свой шрифт и начертание.
    """
    if not old:
        return False
    runs = paragraph.runs
    if not runs:
        return False
    changed = False
    start = 0
    while True:
        text = ''.join(run.text for run in runs)
        pos = text.find(old, start)
        if pos < 0:
            break
        end = pos + len(old)
        cursor = 0
        spans = []
        for run in runs:
            spans.append((cursor, cursor + len(run.text), run))
            cursor += len(run.text)
        first = last = None
        for index, (left, right, _run) in enumerate(spans):
            if right <= pos:
                continue
            if left >= end:
                break
            if first is None:
                first = index
            last = index
        if first is None:
            break
        left, _right, run = spans[first]
        prefix = run.text[:pos - left]
        _left, right, tail_run = spans[last]
        suffix = tail_run.text[end - _left:]
        if first == last:
            run.text = prefix + new + suffix
        else:
            run.text = prefix + new
            for index in range(first + 1, last):
                runs[index].text = ''
            tail_run.text = suffix
        changed = True
        start = pos + len(new)
    return changed


def _set_cell(cell, value):
    """Заменить текст ячейки, сохранив шрифт и выравнивание образца."""
    text = EMPTY if value is None or str(value) == '' else str(value)
    paragraph = cell.paragraphs[0]
    if paragraph.runs:
        paragraph.runs[0].text = text
        for run in paragraph.runs[1:]:
            run.text = ''
    else:
        paragraph.add_run(text)
    for extra in cell.paragraphs[1:]:
        extra._element.getparent().remove(extra._element)


def _fill_table(table, rows):
    """Заполнить таблицу примера данными, сохраняя оформление её строк.

    Строки шаблона копируются целиком (вместо add_row): иначе новые строки
    теряют кегль 14 и выравнивание по ширине, и документ перестаёт выглядеть
    как пример. Последняя строка примера служит образцом — в ней нет
    многострочных ячеек, как в шапке и в первой строке приборов.
    """
    if len(table.rows) < 2:
        return
    columns = len(table.columns)
    sample = deepcopy(table.rows[-1]._tr)
    for row in list(table.rows[1:]):
        row._element.getparent().remove(row._element)
    if not rows:
        rows = [[EMPTY] * columns]
    for values in rows:
        table._tbl.append(deepcopy(sample))
        for index, cell in enumerate(table.rows[-1].cells):
            _set_cell(cell, values[index] if index < len(values) else EMPTY)


def _paragraph(doc, prefix):
    """Первый абзац, начинающийся с заданного текста."""
    for par in doc.paragraphs:
        if par.text.strip().startswith(prefix):
            return par
    return None


def _set_paragraph(doc, prefix, text):
    """Заменить абзац целиком, сохранив форматирование его первого фрагмента."""
    par = _paragraph(doc, prefix)
    if par is None:
        return
    if par.runs:
        par.runs[0].text = text
        for run in par.runs[1:]:
            run.text = ''
    else:
        par.add_run(text)


def _replace_fragment(doc, prefix, old, new):
    """Заменить часть текста в абзаце с заданным началом."""
    par = _paragraph(doc, prefix)
    if par is not None:
        _replace_in_paragraph(par, old, new)


def _set_after_paragraph(doc, prefix, text):
    """Заменить абзац сразу после заданного (в примере там многоточие)."""
    paragraphs = doc.paragraphs
    for index, par in enumerate(paragraphs):
        if par.text.strip().startswith(prefix):
            if index + 1 >= len(paragraphs):
                return
            target = paragraphs[index + 1]
            if target.runs:
                target.runs[0].text = text
                for run in target.runs[1:]:
                    run.text = ''
            else:
                target.add_run(text)
            return


def _replace_text(doc, old, new):
    """Заменить текст во всех фрагментах шаблона, не трогая разметку."""
    if not old or old == new:
        return
    for par in _paragraphs(doc):
        _replace_in_paragraph(par, old, new)


def _years_word(years: int) -> str:
    """год/года/лет по числу лет."""
    if years % 10 == 1 and years % 100 != 11:
        return 'год'
    if 2 <= years % 10 <= 4 and not (12 <= years % 100 <= 14):
        return 'года'
    return 'лет'


def _lines_word(count: int) -> str:
    """линия/линии/линий по числу линий редуцирования."""
    if count % 10 == 1 and count % 100 != 11:
        return 'линия'
    if 2 <= count % 10 <= 4 and not (12 <= count % 100 <= 14):
        return 'линии'
    return 'линий'


def _whole_years(start, end) -> Optional[float]:
    """Целое число лет между датой из паспорта и датой отчёта."""
    first = parse_date(start)
    if first is None:
        return None
    return max(0, (end - first).days // 365)


def _years_text(years: Optional[float]) -> str:
    if years is None:
        return EMPTY
    value = int(years)
    return f'{value} {_years_word(value)}'


def _life_text(raw) -> str:
    """Срок службы из паспорта: «20», «20 лет» → «20 лет»."""
    text = str(raw or '').strip()
    if not text:
        return EMPTY
    years = parse_years(text)
    if not years:
        return EMPTY
    return _years_text(years) if years is not None else text


def _check_value(checks, parameter: str) -> str:
    """Фактическое значение проверки по названию параметра."""
    for row in checks:
        name = str(diagnostic_log.value(row, 'parameter') or '')
        if parameter.lower() in name.lower():
            value = (diagnostic_log.value(row, 'fact_min')
                     or diagnostic_log.value(row, 'mode'))
            if value:
                return str(value)
    return EMPTY


def _mpa(value: str) -> str:
    """Значение давления в МПа: кПа из журнала приводится к МПа."""
    if not value or value == EMPTY:
        return EMPTY
    try:
        number = float(str(value).replace(',', '.'))
    except ValueError:
        return value
    if number > 10:
        number /= 1000
    return f'{number:.2f}'.rstrip('0').rstrip('.').replace('.', ',')


def _latest_check_date(checks, fallback: date) -> date:
    """Дата отчёта — самая поздняя дата диагностики, иначе день сборки.

    Записи приходят в порядке таблицы, а не по дате: первая попавшаяся
    проверка может быть старее остальных, и отчёт получился бы про прошлое.
    """
    dates = [found for found in
             (parse_date(diagnostic_log.value(row, 'check_date'))
              for row in checks) if found is not None]
    return max(dates) if dates else fallback


def _diagnosis_category(checks) -> str:
    """Категория состояния по результатам внесённых проверок."""
    bad = sum(1 for row in checks
              if diagnostic_log.value(row, 'result') == diagnostic_log.RESULT_DEVIATION)
    return 'исправное состояние' if not bad else 'состояние с отклонениями параметров'


def _measurement_rows(checks) -> List[List[str]]:
    """Средства измерений по журналу диагностики.

    Отдельного справочника приборов в базе нет, поэтому в таблицу примера
    попадают проверяемый параметр и оборудование, на котором он измерялся;
    примечание проверки используется как заводской номер, если он там есть.
    """
    rows = []
    for row in checks:
        parameter = diagnostic_log.value(row, 'parameter') or EMPTY
        equipment = diagnostic_log.value(row, 'equipment') or EMPTY
        note = diagnostic_log.value(row, 'note') or EMPTY
        name = '\n'.join(part for part in (parameter, equipment) if part != EMPTY)
        rows.append([name or EMPTY, note, EMPTY])
        if len(rows) == 5:
            break
    return rows


# ---------------------------------------------------------------------------
# Отчёт
# ---------------------------------------------------------------------------

def generate_grp_docx(db, grp_id: int, grp_name: str, filename: str = None,
                      params: AlgorithmParams = None) -> str:
    """Сформировать Word-отчёт по конкретному ГРП.

    params — весовые коэффициенты. Если не переданы, берутся
    рекомендуемые значения (AlgorithmParams по умолчанию).
    Вызывающий код должен передавать те же параметры, что и в окно расчёта,
    иначе отчёт разойдётся с тем, что пользователь видел на экране.

    Возвращает путь к сохранённому файлу .docx.
    """
    generated_at = datetime.now()
    # Запасной кортеж короткий: сведения паспорта из него пусты, и таблица
    # «Сведения о ГРП» напечатает прочерки вместо падения.
    grp = db.get_grp_by_id(grp_id) or (grp_id, grp_name, 0, 0, 0)
    if params is None:
        params = AlgorithmParams()

    equipment_rows = db.get_equipment_by_grp(grp_id) or []
    checks = _safe_rows(db, 'get_diagnostic_checks', grp_id)
    failures = _safe_rows(db, 'get_failures_by_grp', grp_id)
    replacements = _safe_rows(db, 'get_replacements_by_grp', grp_id)
    journal = _load_journal(db, grp_id)
    results = calculate_all_algorithms(
        _calc_inputs(db, grp_id, equipment_rows, journal), params=params)
    result = results.get(PRIMARY_ALGORITHM)

    report_date = _latest_check_date(checks, generated_at.date())
    date_text = report_date.strftime('%d.%m.%Y')
    next_date = None
    if _usable(result) and result.next_diagnosis is not None:
        next_date = expiry_date(result.next_diagnosis, report_date)
    next_text = next_date.strftime('%d.%m.%Y') if next_date else EMPTY
    residual = 'не рассчитан (нет данных)'
    if _usable(result) and result.result is not None:
        residual = '0 лет' if result.result == 0 else years_to_text(result.result)

    object_name = grp_passport.text(grp, 'type') or grp_name or f'ГРП №{grp_id}'
    address = grp_passport.text(grp, 'address')
    object_full = f'{object_name}, {address}' if address else object_name
    reg = grp_passport.text(grp, 'reg_number') or EMPTY
    accept_date = grp_passport.text(grp, 'accept_date') or EMPTY
    commission_date = grp_passport.text(grp, 'commission_date') or EMPTY
    lines = int(grp_passport.value(grp, 'lines_count') or 0)
    lines_text = f'{lines} {_lines_word(lines)}' if lines else EMPTY
    actual_years = _whole_years(commission_date or accept_date, report_date)
    design = grp_passport.value(grp, 'design_life')
    if not design and equipment_rows:
        design = equipment_card.value(equipment_rows[0], 'assigned_life')
    category = _diagnosis_category(checks)

    doc = Document(_template_path())

    # Подстановка данных вместо реквизитов объекта из примера.
    _replace_text(doc, 'ШРП №6, г. Слоним, ул. 1-й Переезд', object_full)
    _replace_text(doc, '29-53-0930-ШРП', reg)
    _replace_text(doc, 'рег.№', 'Регистрационный номер ПОО:')
    _replace_text(doc, 'ШРП №6', object_name)
    _replace_text(doc, 'г. Слоним, ул. 1-й Переезд', address or EMPTY)
    _replace_text(doc, '25.09.2027', next_text)
    _replace_text(doc, '25.09.2026', date_text)
    _replace_text(doc, '14.04.2007', commission_date or accept_date or EMPTY)
    _replace_text(doc, 'Слонимгаз', REPORT_META['organization'])

    title = _paragraph(doc, 'ТЕХНИЧЕСКИЙ ОТЧЕТ')
    if title is not None and title.runs:
        title.runs[0].text = (f'ТЕХНИЧЕСКИЙ ОТЧЕТ № {report_date.year} '
                              f'от {date_text}')
    _set_paragraph(doc, 'Гродно', f'{REPORT_META["city"]} {report_date.year}')

    # Таблица 1 примера — исходные данные объекта.
    _fill_table(doc.tables[0], [
        ['1.', 'Тип объекта', object_name],
        ['2.', 'Строительно-монтажная организация',
         grp_passport.text(grp, 'manufacturer') or REPORT_META['organization']],
        ['3.', 'Дата приемки комиссией', accept_date],
        ['4.', 'Дата ввода в эксплуатацию', commission_date],
        ['5.', 'Входное давление, МПа',
         _mpa(_check_value(checks, 'Давление на входе'))],
        ['6.', 'Выходное давление, МПа',
         _mpa(_check_value(checks, 'Давление на выходе'))],
        ['7.', 'Сведения о ремонте с применением сварки',
         'имеются' if replacements else EMPTY],
    ])

    # Таблица 2 примера — состав оборудования с размерами из примечания.
    _fill_table(doc.tables[1], [
        [str(index), equipment_card.value(row, 'name') or EMPTY,
         equipment_card.value(row, 'note') or EMPTY]
        for index, row in enumerate(equipment_rows, start=1)
    ] or [[EMPTY, 'Оборудование не заполнено', EMPTY]])

    # Таблица 3 примера — средства измерений из журнала диагностики.
    _fill_table(doc.tables[2], _measurement_rows(checks)
                or [['Сведения не заполнены', EMPTY, EMPTY]])

    # Таблица 1 акта — сроки эксплуатации объекта.
    _fill_table(doc.tables[3], [
        ['Тип объекта', object_name],
        ['Количество линий редуцирования', lines_text],
        ['Фактический срок эксплуатации', _years_text(actual_years)],
        ['Продолжительность эксплуатации, указанная в проектной документации',
         _life_text(design)],
    ])

    # Таблица 2 акта — назначенный и фактический срок каждой единицы.
    _fill_table(doc.tables[4], [
        [str(index),
         f'{equipment_card.value(row, "name") or EMPTY} '
         f'({equipment_card.value(row, "scheme_number")})'
         if equipment_card.value(row, 'scheme_number')
         else equipment_card.value(row, 'name') or EMPTY,
         _life_text(equipment_card.norm_life(
             equipment_card.value(row, 'assigned_life'))),
         _years_text(_whole_years(equipment_card.value(row, 'install_date'),
                                  report_date))]
        for index, row in enumerate(equipment_rows, start=1)
    ] or [[EMPTY, 'Оборудование не заполнено', EMPTY, EMPTY]])

    # Текстовые выводы шаблона: меняются только данные, а не разметка и
    # начертание готового документа.
    _replace_fragment(doc, '4. По результатам технического диагностирования',
                      'категория исправное состояние', f'категория {category}')
    _replace_fragment(doc, 'Пригодно к дальнейшей эксплуатации',
                      'сроком (см. вывод акта технического диагностирования) до',
                      'сроком до')
    _replace_fragment(doc, 'Основание:',
                      'диагностирования ШРП с',
                      f'диагностирования {object_name} с')
    _replace_fragment(doc, f'- {object_name}',
                      f'{object_name} введено в эксплуатацию',
                      f'объект {object_name} введён в эксплуатацию')
    _replace_fragment(doc, '- сведения о неисправностях',
                      'сведения о неисправностях и проведенных ремонтах '
                      'отсутствуют',
                      'сведения о неисправностях и проведенных ремонтах: '
                      f'{len(failures)} записей, {len(replacements)} замен.')
    _replace_fragment(doc, '1. Расчет остаточного ресурса оборудования',
                      'оборудования ШРП', f'оборудования {object_name}')
    conclusion = f'Остаточный ресурс ГРП — {residual}'
    if next_text != EMPTY:
        conclusion += ('; рекомендуемая дата следующего диагностирования — '
                       f'{next_text}')
    _set_after_paragraph(doc, '2. Остаточный срок оборудования',
                         conclusion + '.')

    if not filename:
        filename = f'Отчёт_ГРП_{grp_id}_{generated_at:%Y%m%d}.docx'
    doc.save(filename)
    return filename
