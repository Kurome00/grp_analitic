"""Паспортные сведения единицы оборудования ГРП: поля, подписи, порядок граф.

Одно описание на трёх потребителей сразу — раскладку колонок в базе, графы
таблицы «Оборудование» и поля формы ввода единицы. Иначе подписи и порядок
разъезжаются: графа в таблице есть, а ввести в неё нечего.

Сведения хранятся текстом, как и раздел 1 паспорта ГРП: изготовитель и
примечание — свободные строки, а числа паспорта (назначенный срок службы)
переносятся так, как написаны в документации.
"""
import re
from typing import Dict, Sequence

from core.lifetimes import date_key
from core.timefmt import DurationError, parse_years

EMPTY = '—'
DEFAULT_ASSIGNED_LIFE = '20 лет'

# Типы оборудования (теги) для выбора в форме.
EQUIPMENT_TYPES = (
    'Краны',
    'Регуляторы',
    'Сбросные устройства',
    'Запорные устройства',
    'Фильтры',
    'Задвижки',
    'Клапаны',
    'Заслонки',
    'Приборы учёта',
    'Теплообменники',
    'Другое',
)

# Совместимость со старыми значениями «не нормируется» — трактуем как срок по умолчанию.
_NOT_NORMED_FORMS = frozenset((
    'не нормируется', 'не нормирован', 'не нормировано', 'не нормируются',
    'ненормируется', 'ненормирован', 'ненормировано',
))

# Графы таблицы оборудования: (ключ, подпись, ширина). Первой идёт графа
# «№» — номер строки, он нигде не хранится: это место единицы в списке.
TABLE_COLUMNS = (
    ('name', 'Наименование оборудования', 250),
    ('equip_type', 'Тип', 140),
    ('manufacturer', 'Изготовитель', 130),
    ('scheme_number', 'Номер по схеме', 110),
    ('install_date', 'Дата монтажа (установки)', 120),
    ('assigned_life', 'Назначенный срок службы, лет', 130),
    ('assigned_hours', 'Назначенная наработка, ч', 130),
    ('note', 'Примечание', 200),
)

# Сведения единицы оборудования: новые колонки добавляются в конец,
# поэтому прежние поля сохраняют свои индексы в таблице БД.
DETAIL_COLUMNS = ('equip_type', 'manufacturer', 'scheme_number',
                  'assigned_life', 'note', 'assigned_hours')

# Колонки строки выборки get_equipment_by_grp: id и четыре прежних поля идут
# первыми — по их индексам читают расчёт, отчёт и интерфейс.
ROW_COLUMNS = ('id', 'name', 'install_date', 'removal_date') + DETAIL_COLUMNS

# Поля формы ввода: (ключ, подпись, подсказка). Даты снятия здесь нет: её
# ставит само приложение, когда единицу заменяют целиком (removal_date в базе
# остаётся — по нему расчёт отличает снятое оборудование от действующего).
FORM_FIELDS = (
    ('equip_type', 'Тип', 'выберите тип оборудования'),
    ('name', 'Наименование оборудования*', 'как в каталоге — по нему подтянутся запчасти'),
    ('manufacturer', 'Изготовитель', 'завод-изготовитель по паспорту'),
    ('scheme_number', 'Номер по схеме', 'позиция по технологической схеме'),
    ('install_date', 'Дата монтажа (установки)*', 'от неё считается срок службы запчастей'),
    ('assigned_life', 'Назначенный срок службы, лет*', 'по умолчанию - 20 лет'),
    ('assigned_hours', 'Назначенная наработка*', 'по документации если имеется'),
    ('note', 'Примечание', ''),
)


def _flat(text) -> str:
    """Строка для сравнения написаний: без краевых пробелов, «ё» → «е», нижний регистр."""
    return ' '.join(str(text or '').split()).replace('ё', 'е').replace('Ё', 'Е').lower()


def infer_type(name) -> str:
    """Определить тип оборудования по наименованию (для фильтрации в форме)."""
    n = _flat(name)
    if not n:
        return ''
    checks = (
        ('Регуляторы', ('регулятор', 'рд', 'рдб', 'рдс', 'рдг', 'рдк')),
        ('Сбросные устройства', ('предохран', 'сброс', 'пск', 'пзк', 'кпз')),
        ('Запорные устройства', ('запор', 'отсекат')),
        ('Фильтры', ('фильтр',)),
        ('Краны', ('кран',)),
        ('Задвижки', ('задвижк',)),
        ('Клапаны', ('клапан',)),
        ('Заслонки', ('заслонк',)),
        ('Приборы учёта', ('счетчик', 'счётчик', 'расходомер', 'корректор', 'манометр')),
        ('Теплообменники', ('теплообмен', 'подогрев')),
    )
    for equip_type, keys in checks:
        if any(k in n for k in keys):
            return equip_type
    return ''


def is_not_normed(text) -> bool:
    """Старое значение «не нормируется» (для совместимости)."""
    return _flat(text).rstrip('.') in _NOT_NORMED_FORMS


def norm_life(text) -> str:
    """Нормализовать срок службы: пусто/не нормируется -> по умолчанию 20 лет."""
    value = str(text or '').strip()
    if not value or is_not_normed(value):
        return DEFAULT_ASSIGNED_LIFE
    return value


def parse_life(text) -> str:
    """Проверить графу «Назначенный срок службы, лет» и вернуть её значение.

    Пустое значение принимается как срок по умолчанию (20 лет). Допустимо
    число лет («20», «20 лет», «20 лет 6 мес»).
    """
    value = str(text or '').strip()
    if not value or is_not_normed(value):
        return DEFAULT_ASSIGNED_LIFE
    if parse_years(value) is None:
        raise DurationError(
            'Назначенный срок службы — число лет (например, «20»).')
    return value


def parse_hours(text) -> str:
    """Проверить назначенную наработку и вернуть число часов строкой."""
    value = str(text or '').strip().replace(' ', '')
    value = value.replace('\u00a0', '')
    if not re.fullmatch(r'\d+', value) or int(value) <= 0:
        raise DurationError(
            'Назначенная наработка — целое положительное число часов '
            '(например, «100000»).')
    return str(int(value))


def _name_key(text) -> str:
    """Написание, по которому узнают одну и ту же модель."""
    return re.sub(r'\s*-\s*', '-', _flat(text))


def same_name(first, second) -> bool:
    """Одно и то же наименование оборудования?"""
    left = _name_key(first)
    return bool(left) and left == _name_key(second)


def find_by_name(rows: Sequence, name) -> Sequence:
    """Строка выборки с тем же наименованием — либо None."""
    wanted = _name_key(name)
    if not wanted:
        return None
    for row in rows:
        if _name_key(value(row, 'name')) == wanted:
            return row
    return None


def value(row: Sequence, key: str) -> str:
    """Значение поля из строки выборки; '' — если поля в строке нет."""
    try:
        index = ROW_COLUMNS.index(key)
    except ValueError:
        return ''
    try:
        return row[index] or ''
    except IndexError:
        return ''


def values(row: Sequence) -> Dict[str, str]:
    """Все паспортные сведения строки: {ключ: значение} — пустое остаётся ''."""
    result = {key: str(value(row, key)).strip() for key in DETAIL_COLUMNS}
    result['assigned_life'] = norm_life(result['assigned_life'])
    return result


def details(source: Dict) -> Dict[str, str]:
    """Паспортные сведения из словаря формы: {ключ: строка}, пустое — ''."""
    result = {key: str(source.get(key) or '').strip() for key in DETAIL_COLUMNS}
    result['assigned_life'] = norm_life(result['assigned_life'])
    return result


def form_item(row: Sequence) -> Dict:
    """Единица оборудования для формы правки: id, даты и паспортные сведения."""
    return {'id': row[0], 'name': row[1], 'install_date': row[2] or '',
            'removal_date': row[3] or '', **values(row)}


def table_cells(item: Dict) -> list:
    """Значения граф таблицы по словарю единицы (список оборудования в форме ГРП)."""
    data = {key: str(item.get(key) or '').strip()
            for key, _label, _width in TABLE_COLUMNS}
    data['assigned_life'] = norm_life(data['assigned_life'])
    return [data[key] or EMPTY for key, _label, _width in TABLE_COLUMNS]


def table_view(row: Sequence) -> list:
    """Значения граф таблицы оборудования в порядке TABLE_COLUMNS."""
    return table_cells({key: value(row, key)
                        for key, _label, _width in TABLE_COLUMNS})


def table_index(key: str) -> int:
    """Номер значения графы в строке таблицы."""
    return 1 + [column for column, _label, _width in TABLE_COLUMNS].index(key)


def filter_rows(rows, equip_type: str = '', name: str = '',
                scheme_number: str = '', date_from=None, date_to=None) -> list:
    """Единицы оборудования, подходящие под фильтры списка ГРП.

    Тип сравнивается точно (без учёта регистра): его выбирают из списка, а
    подстрока смешала бы «Клапаны» и «Клапаны сбросные». У единиц без типа в
    паспорте он выводится по наименованию — так старые записи не теряются.
    Наименование и номер по схеме ищутся подстрокой. Даты — (год, месяц,
    день) от core.lifetimes.date_key, обе границы включаются; единица без
    разбираемой даты при заданном диапазоне не показывается.
    """
    wanted_type = _flat(equip_type)
    wanted_name = _flat(name)
    wanted_scheme = _flat(scheme_number)
    matched = []
    for row in rows:
        row_name = value(row, 'name')
        row_type = value(row, 'equip_type') or infer_type(row_name)
        if wanted_type and _flat(row_type) != wanted_type:
            continue
        if wanted_name and wanted_name not in _flat(row_name):
            continue
        if wanted_scheme and wanted_scheme not in _flat(value(row, 'scheme_number')):
            continue
        if date_from is not None or date_to is not None:
            key = date_key(value(row, 'install_date'))
            if key is None:
                continue
            if date_from is not None and key < date_from:
                continue
            if date_to is not None and key > date_to:
                continue
        matched.append(row)
    return matched
