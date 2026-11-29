"""Журнал изменений данных: дата, пользователь и описание действия."""

import inspect
import os
import threading
from datetime import datetime
from functools import wraps

_LOCK = threading.Lock()

_LABELS = {
    'username': 'пользователь',
    'grp_id': 'ГРП',
    'grp_type': 'тип ГРП',
    'lines_count': 'число линий',
    'actual_life': 'фактический срок',
    'design_life': 'проектный срок',
    'passport': 'паспорт',
    'equip_id': 'оборудование',
    'equipment_id': 'оборудование',
    'equipment_type': 'тип оборудования',
    'new_equipment_id': 'новое оборудование',
    'name': 'наименование',
    'install_date': 'дата установки',
    'removal_date': 'дата снятия',
    'details': 'паспортные сведения',
    'part_id': 'запчасть',
    'part_number': 'номер по схеме',
    'part_dates': 'даты деталей',
    'norm_years': 'норма, лет',
    'is_replaceable': 'заменяемая',
    'ep_id': 'запись состава',
    'replace_date': 'дата замены',
    'repl_id': 'запись журнала',
    'model': 'модель',
    'manufacturer': 'изготовитель',
    'work_type': 'вид работ',
    'reason': 'причина',
    'supervisor': 'ответственный',
    'effect': 'влияние на сроки',
    'clear_links': 'сброс связей',
    'add_journal': 'запись в журнал',
    'extras': 'дополнительные графы',
    'fields': 'графы',
    'failure_id': 'отказ',
    'check_id': 'проверка',
    'grp_name': 'ГРП',
    'equipment_name': 'оборудование',
    'detected_date': 'дата выявления',
    'event_type': 'тип события',
    'criticality': 'критичность',
    'resolved': 'устранён',
    'document': 'документ',
    'note': 'примечание',
    'check_date': 'дата проверки',
    'parameter': 'параметр',
    'mode': 'режим',
    'min': 'минимум',
    'max': 'максимум',
    'fact_min': 'факт минимум',
    'fact_max': 'факт максимум',
    'result': 'результат',
}

_HIDDEN = frozenset({'password', 'password_hash', 'photo', 'data'})


def log_path() -> str:
    override = os.environ.get('GRP_AUDIT_LOG')
    if override:
        return override
    base = os.path.join(
        os.environ.get('LOCALAPPDATA') or os.path.expanduser('~'),
        'GRP_Analyzer', 'logs')
    return os.path.join(base, 'changes.log')


def _label(name: str) -> str:
    lower = str(name).lower()
    if any(part in lower for part in ('password', 'hash', 'photo')) or lower == 'data':
        return None
    return _LABELS.get(lower, str(name))


def _text(value, limit: int = 120) -> str:
    if isinstance(value, (bytes, bytearray, memoryview)):
        return f'<{type(value).__name__}: {len(value)} байт>'
    if isinstance(value, bool):
        return 'да' if value else 'нет'
    if isinstance(value, dict):
        parts = []
        for key, item in value.items():
            label = _label(key)
            if label is None:
                continue
            parts.append(f'{label}={_text(item, 60)}')
        text = ', '.join(parts)
    elif isinstance(value, (list, tuple, set)):
        text = ', '.join(_text(item, 60) for item in value)
    else:
        text = str(value)
    text = ' '.join(text.split())
    if len(text) > limit:
        return text[:limit - 1] + '…'
    return text


def write(user: str, action: str, details=()):
    """Добавить одну запись в changes.log."""
    parts = [part for part in (_text(detail, 300) for detail in details) if part]
    action_text = ' '.join(str(action).split())
    line = f'[{datetime.now():%Y-%m-%d %H:%M:%S}] {_text(user, 80)}: {action_text}'
    if parts:
        line += ' — ' + '; '.join(parts)
    try:
        path = log_path()
        with _LOCK:
            os.makedirs(os.path.dirname(path) or '.', exist_ok=True)
            with open(path, 'a', encoding='utf-8') as file:
                file.write(line + '\n')
    except OSError:
        pass


def audit_change(action: str):
    """Логировать успешное изменение данных от имени self.current_user."""
    def decorator(func):
        signature = inspect.signature(func)

        @wraps(func)
        def wrapper(self, *args, **kwargs):
            result = func(self, *args, **kwargs)
            user = getattr(self, 'current_user', '')
            if not user or result is False or result == '':
                return result
            bound = signature.bind(self, *args, **kwargs)
            bound.apply_defaults()
            details = []
            for name, value in bound.arguments.items():
                if name == 'self' or name.lower() in _HIDDEN:
                    continue
                label = _label(name)
                if label is None:
                    continue
                details.append(f'{label}={_text(value)}')
            write(user, action, details)
            return result

        return wrapper

    return decorator
