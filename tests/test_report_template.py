# -*- coding: utf-8 -*-
"""Проверка заполнения шаблона «Грп пример отчета.docx» данными ГРП."""
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from docx import Document  # noqa: E402

from core import grp_passport  # noqa: E402
from integration.word_report_pg import generate_grp_docx  # noqa: E402


class FakeDB:
    """Минимальная база: паспорт, оборудование, диагностика и журнал."""

    def get_grp_by_id(self, grp_id):
        values = {
            'id': grp_id,
            'type': 'Тестовый ГРП',
            'lines_count': 2,
            'actual_life': 10,
            'design_life': 20,
            'address': 'г. Тест, ул. Тестовая, 1',
            'reg_number': '29-53-TEST',
            'accept_date': '20.12.2015',
            'commission_date': '01.01.2016',
            'manufacturer': 'Тестзавод',
        }
        return tuple(values.get(key, '') for key in grp_passport.ROW_COLUMNS)

    def get_equipment_by_grp(self, grp_id):
        return [(1, 'Фильтр ФГ-50', '2016-01-01', None,
                 'Фильтры', 'Тестзавод', 'I', '20 лет', '89×3,5')]

    def get_equipment_parts_full(self, equip_id):
        return []

    def get_replacements_by_grp(self, grp_id):
        return [(1, '2026-05-12', 'С-150', 'Фильтр ФГ-50', 'Тестзавод',
                 'Плановый ремонт', 'Замена', '', '', 'part', 1, 1,
                 '', '', '', '', '', '')]

    def get_failures_by_grp(self, grp_id):
        return []

    def get_diagnostic_checks(self, grp_id):
        return [(1, '2026-11-28', 'Фильтр ФГ-50', 'Давление на входе',
                 'режим', '300', '300', '300', '300', 'норма', '')]


class ReportTemplateTests(unittest.TestCase):
    def test_report_is_filled_from_template(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = generate_grp_docx(
                FakeDB(), 1, 'Тестовый ГРП', os.path.join(tmp, 'report.docx'))

            doc = Document(path)
            text = '\n'.join(par.text for par in doc.paragraphs)
            self.assertIn('Тестовый ГРП', text)
            self.assertIn('г. Тест, ул. Тестовая, 1', text)
            self.assertIn('29-53-TEST', text)
            self.assertIn('Регистрационный номер ПОО: 29-53-TEST', text)
            self.assertNotIn('рег.№', text)
            self.assertIn('28.11.2026', text)
            self.assertNotIn('ШРП №6', text)
            self.assertNotIn('Слонимгаз', text)
            self.assertIn('- объект Тестовый ГРП введён в эксплуатацию', text)
            self.assertIn('0 записей, 1 замен', text)

            source = doc.tables[0]
            self.assertEqual(source.rows[1].cells[2].text, 'Тестовый ГРП')
            self.assertEqual(source.rows[5].cells[2].text, '0,3')
            equipment = doc.tables[1]
            self.assertEqual(equipment.rows[1].cells[1].text, 'Фильтр ФГ-50')
            self.assertEqual(equipment.rows[1].cells[2].text, '89×3,5')

            measuring = doc.tables[2]
            self.assertIn('Давление на входе',
                          measuring.rows[1].cells[0].text)
            self.assertIn('Фильтр ФГ-50', measuring.rows[1].cells[0].text)

            act = doc.tables[3]
            self.assertEqual(act.rows[2].cells[1].text, '2 линии')
            self.assertEqual(act.rows[3].cells[1].text, '10 лет')
            self.assertEqual(act.rows[4].cells[1].text, '20 лет')

            units = doc.tables[4]
            self.assertEqual(units.rows[1].cells[2].text, '20 лет')
            self.assertEqual(units.rows[1].cells[3].text, '10 лет')

            # Новые строки должны выглядеть как строки шаблона: кегль 14 и
            # выравнивание по ширине, а не «по умолчанию» из пустой ячейки.
            for table in doc.tables:
                if len(table.rows) < 2:
                    continue
                cell = table.rows[1].cells[-1]
                paragraph = cell.paragraphs[0]
                self.assertEqual(paragraph.runs[0].font.size.pt, 14)
                self.assertEqual(str(paragraph.alignment), 'JUSTIFY (3)')

    def test_report_date_is_latest_check(self):
        class UnsortedDB(FakeDB):
            def get_diagnostic_checks(self, grp_id):
                return [
                    (1, '2026-01-02', '', 'Давление на входе',
                     '', '', '300', '', 'норма', ''),
                    (2, '2026-11-28', '', 'Давление на входе',
                     '', '', '300', '', 'норма', ''),
                ]

        with tempfile.TemporaryDirectory() as tmp:
            path = generate_grp_docx(
                UnsortedDB(), 1, 'Тестовый ГРП', os.path.join(tmp, 'report.docx'))
            text = '\n'.join(par.text for par in Document(path).paragraphs)
            self.assertIn('28.11.2026', text)


if __name__ == '__main__':
    unittest.main()
