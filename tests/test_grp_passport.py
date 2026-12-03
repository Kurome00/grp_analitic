"""Паспорт ГРП: описание полей, чтение из строки таблицы `grp`, строки отчёта.

Тесты фиксируют:

* описание полей (FIELDS) покрывает все показываемые колонки паспорта и не
  содержит повторов — иначе поле молча пропадало бы из формы или из отчёта;
* подписи и порядок полей совпадают с разделом 1 паспорта ГРП: наименование,
  адрес, регистрационный номер, даты, линии редуцирования, давление на входе
  и выходе, изготовитель; сроки actual_life/design_life остались только
  в строке БД;
* чтение идёт по индексу, посчитанному от ROW_COLUMNS, поэтому короткая строка
  (защитный запасной кортеж в вызывающем коде) не роняет ни форму, ни отчёт;
* незаполненное поле в отчёте показывается прочерком.

Тесты не требуют базы: строка таблицы собирается вручную.

Запуск: py -m unittest discover -s tests -v
"""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core import grp_passport  # noqa: E402

# Значения из образца паспорта ГРП №26 (г. Гродно) — в порядке FIELDS.
SAMPLE = {
    'type': 'ГРП №26',
    'address': 'г. Гродно, ул. Лизы Чайкиной, 24',
    'reg_number': '29-53-0544 ГРП',
    'accept_date': '01.1981',
    'commission_date': '10.2007',
    'actual_life': 44.5,
    'lines_count': 1,
    'regulator_type': 'Регулятор давления РДБК-1М-50/35',
    'body_material': 'Алюминий',
    'pipe_material': 'Сталь',
    'inlet_pressure': '0,6',
    'outlet_pressure': '0,3',
    'manufacturer': 'РУП "Белгазтехника"',
    'design_life': 20.0,
    'pipeline_type': 'Распределительный',
    'interlocked_with': 'ГРП-13,20,27; ШРП- 5,114,120,123',
}

# Подписи раздела 1 паспорта — в том же порядке, что и поля.
SAMPLE_LABELS = (
    'Тип объекта',
    'Адрес',
    'Регистрационный номер ПОО',
    'Дата приёмки в эксплуатацию (ДД.ММ.ГГГГ)',
    'Дата ввода в эксплуатацию / последней полной замены (ДД.ММ.ГГГГ)',
    'Количество линий редуцирования',
    'Входное давление, МПа',
    'Выходное давление, МПа',
    'Завод-изготовитель',
)

HIDDEN_COLUMNS = {
    'regulator_type', 'pipeline_type', 'interlocked_with',
    'body_material', 'pipe_material', 'actual_life', 'design_life',
}


def _row(values):
    """Строка таблицы grp, как её отдаёт get_grp_by_id (порядок ROW_COLUMNS)."""
    return tuple(values.get(column, '') for column in grp_passport.ROW_COLUMNS)


class FieldsTests(unittest.TestCase):
    """Описание полей: полнота, порядок, подписи."""

    def test_fields_cover_visible_columns(self):
        keys = [key for key, _label, _kind in grp_passport.FIELDS]
        self.assertEqual(sorted(keys),
                         sorted(set(grp_passport.COLUMNS) - HIDDEN_COLUMNS))

    def test_fields_have_no_duplicates(self):
        keys = [key for key, _label, _kind in grp_passport.FIELDS]
        self.assertEqual(len(keys), len(set(keys)))

    def test_labels_match_the_passport(self):
        self.assertEqual(tuple(label for _k, label, _kind in grp_passport.FIELDS),
                         SAMPLE_LABELS)

    def test_first_field_is_the_object_name(self):
        """Тип объекта — первое поле `type`: оно уже было в базе."""
        self.assertEqual(grp_passport.FIELDS[0][0], 'type')

    def test_form_fields_are_visible_passport_fields(self):
        keys = [key for key, _label, _kind in grp_passport.FORM_FIELDS]
        expected = [c for c in grp_passport.PASSPORT_COLUMNS if c not in HIDDEN_COLUMNS]
        self.assertEqual(keys, expected)

    def test_life_columns_are_not_shown(self):
        keys = {key for key, _label, _kind in grp_passport.FIELDS}
        self.assertNotIn('actual_life', keys)
        self.assertNotIn('design_life', keys)

    def test_pressures_are_text_fields(self):
        kinds = {key: kind for key, _label, kind in grp_passport.FIELDS}
        self.assertEqual(kinds['inlet_pressure'], 'text')
        self.assertEqual(kinds['outlet_pressure'], 'text')

    def test_base_columns_keep_their_order(self):
        """grp[0..4] зашиты в интерфейсе и отчёте — паспорт идёт только в конец."""
        self.assertEqual(tuple(grp_passport.COLUMNS[:4]),
                         tuple(grp_passport.BASE_COLUMNS))
        self.assertEqual(grp_passport.ROW_COLUMNS[0], 'id')


class ReadingTests(unittest.TestCase):
    """Чтение значений из строки таблицы."""

    def test_value_reads_every_field(self):
        row = _row(SAMPLE)
        for key, _label, _kind in grp_passport.FIELDS:
            with self.subTest(key):
                self.assertEqual(grp_passport.value(row, key), SAMPLE[key])

    def test_fallback_row_has_no_passport_data(self):
        """Запасной кортеж отчёта: (grp_id, grp_name, 0, 0, 0).

        Базовые поля в нём есть — из них собирается заголовок, — а сведения
        паспорта пусты: отчёт про ГРП без карточки не должен падать.
        """
        fallback = (26, 'ГРП №26', 0, 0, 0)
        self.assertEqual(grp_passport.text(fallback, 'type'), 'ГРП №26')
        for key in grp_passport.PASSPORT_COLUMNS:
            with self.subTest(key):
                self.assertEqual(grp_passport.value(fallback, key), '')

    def test_truncated_row_does_not_raise(self):
        """Строка короче любого поля — чтение отдаёт пустое значение."""
        for key, _label, _kind in grp_passport.FIELDS:
            with self.subTest(key):
                self.assertEqual(grp_passport.value((26,), key), '')
        self.assertEqual(grp_passport.value((), 'type'), '')
        self.assertEqual(grp_passport.value(None, 'type'), '')

    def test_empty_and_none_are_the_same(self):
        row = _row({'type': 'ГРП №1', 'address': None})
        self.assertEqual(grp_passport.text(row, 'address'), '')

    def test_text_strips_spaces(self):
        row = _row({'address': '  г. Гродно  '})
        self.assertEqual(grp_passport.text(row, 'address'), 'г. Гродно')

    def test_unknown_key(self):
        row = _row(SAMPLE)
        self.assertEqual(grp_passport.value(row, 'нет такого поля'), '')

    def test_values_gives_strings_for_the_form(self):
        values = grp_passport.values(_row(SAMPLE))
        self.assertEqual(values['address'], SAMPLE['address'])
        self.assertEqual(values['lines_count'], '1')
        self.assertEqual(values['inlet_pressure'], '0,6')

    def test_values_hide_legacy_life_columns(self):
        values = grp_passport.values(_row(SAMPLE))
        self.assertNotIn('design_life', values)
        self.assertNotIn('actual_life', values)


class ReportRowsTests(unittest.TestCase):
    """Строки таблицы «Сведения о ГРП» для Word-отчёта."""

    def test_rows_keep_the_passport_order(self):
        rows = grp_passport.report_rows(_row(SAMPLE))
        self.assertEqual(tuple(label for label, _value in rows), SAMPLE_LABELS)

    def test_rows_carry_the_entered_values(self):
        rows = dict(grp_passport.report_rows(_row(SAMPLE)))
        self.assertEqual(rows['Адрес'], SAMPLE['address'])
        self.assertEqual(rows['Входное давление, МПа'], '0,6')
        self.assertEqual(rows['Выходное давление, МПа'], '0,3')
        self.assertEqual(rows['Дата приёмки в эксплуатацию (ДД.ММ.ГГГГ)'], '01.1981')
        self.assertNotIn('Закольцован с', rows)
        self.assertNotIn('Газопровод', rows)
        self.assertNotIn('Тип регулятора', rows)

    def test_rows_hide_legacy_life_columns(self):
        rows = dict(grp_passport.report_rows(_row(SAMPLE)))
        self.assertNotIn('Проектный срок службы', rows)
        self.assertNotIn('Фактический срок службы', rows)

    def test_empty_field_becomes_a_dash(self):
        rows = dict(grp_passport.report_rows(_row({'type': 'ГРП №1'})))
        self.assertEqual(rows['Адрес'], '—')
        self.assertEqual(rows['Выходное давление, МПа'], '—')

    def test_all_fields_are_printed(self):
        """Ни одно введённое сведение не теряется по дороге в отчёт."""
        rows = grp_passport.report_rows(_row(SAMPLE))
        self.assertEqual(len(rows), len(grp_passport.FIELDS))
        self.assertEqual([label for label, _v in rows], list(SAMPLE_LABELS))


if __name__ == '__main__':
    unittest.main()
