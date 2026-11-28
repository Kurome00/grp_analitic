import re

from core.lifetimes import date_key
from core.timefmt import parse_years

_EMPTY = frozenset(('', '-', '—', '–', 'н/д', 'н.д.', 'нет'))
_NUMBER = re.compile(r'^\s*[-+]?\d')


def is_empty(value) -> bool:
    if value is None:
        return True
    if isinstance(value, bool):
        return False
    text = str(value).strip()
    return not text or text.casefold() in _EMPTY or text == '—'


def date_value(value):
    return date_key(value)


def number_value(value):
    if is_empty(value):
        return None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)
    text = str(value).strip().replace('\xa0', ' ')
    if not _NUMBER.match(text):
        return None
    return parse_years(text)


def column_kind(values) -> str:
    samples = [value for value in values if not is_empty(value)]
    if not samples:
        return 'text'
    if all(date_value(value) is not None for value in samples):
        return 'date'
    if all(number_value(value) is not None for value in samples):
        return 'number'
    return 'text'


def sort_key(value, kind: str):
    if is_empty(value):
        return None
    if kind == 'date':
        return date_value(value)
    if kind == 'number':
        return number_value(value)
    return str(value).casefold()


def sorted_indices(values, reverse: bool = False):
    kind = column_kind(values)
    present = []
    missing = []
    for index, value in enumerate(values):
        key = sort_key(value, kind)
        if key is None:
            missing.append(index)
        else:
            present.append((key, index))
    present.sort(key=lambda item: (item[0], item[1]), reverse=reverse)
    return [index for _key, index in present] + missing
