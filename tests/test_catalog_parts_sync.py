"""Тесты распространения запчастей каталога на оборудование ГРП."""
import os
import sys
import types
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core import equipment_card  # noqa: E402
from ui.views_pg import (  # noqa: E402
    GRPAppPG,
    _catalog_life_view,
    _catalog_model_details,
    _equipment_table_cells,
    _equipment_table_index,
    _part_id_from_name,
)


class FakeDB:
    def __init__(self):
        self.grps = [(1, 'Рабочий ГРП'), (2, 'Каталог оборудования')]
        self.equipment = {
            2: [(100, 'КРОН-150', None, None)],
            1: [(10, 'Крон - 150', '2020-01-01', None),
                (11, 'КРОН-150', '2019-01-01', '2024-01-01'),
                (12, 'Другое', '2020-01-01', None),
                (13, 'КРОН-150', '2021-01-01', None)],
        }
        self.eq_parts = {
            100: [(1, 5, 'Гайка', 20, None, None, '', False),
                  (2, 7, 'Клапан', 5, None, None, 'N-7', True),
                  (3, 8, 'Старая', 20, None, '2024-01-01', '', False)],
            10: [],
            11: [],
            12: [],
            13: [(5, 5, 'Гайка', 20, None, None, '', False)],
        }
        self.calls = []

    def get_all_grp(self):
        return self.grps

    def get_equipment_by_grp(self, grp_id):
        return self.equipment.get(grp_id, [])

    def get_equipment_parts_full(self, equipment_id):
        return self.eq_parts.get(equipment_id, [])

    def add_equipment_part(self, equipment_id, part_id, install_date,
                           removal_date, part_number):
        self.calls.append((equipment_id, part_id, part_number))
        return len(self.calls)


def make_app(db):
    app = types.SimpleNamespace(db=db)
    for name in ('_is_catalog_grp_name', '_find_catalog_template',
                 '_active_catalog_parts', '_sync_catalog_parts_to_equipment'):
        setattr(app, name, types.MethodType(getattr(GRPAppPG, name), app))
    return app


class TestPartChoice(unittest.TestCase):
    def test_selects_existing_part_by_plain_name(self):
        parts = [(5, 'Гайка', 20, False), (7, 'Клапан', 5, True)]
        self.assertEqual(_part_id_from_name('  гайка  ', parts), 5)
        self.assertEqual(_part_id_from_name('Клапан', parts), 7)

    def test_name_with_life_is_not_a_catalog_value(self):
        parts = [(5, 'Гайка', 20, False), (7, 'Клапан', 5, True)]
        self.assertIsNone(_part_id_from_name('Кран 5 лет', parts))
        self.assertIsNone(_part_id_from_name('7 - Клапан (5 лет)', parts))
        self.assertIsNone(_part_id_from_name('Новая деталь', parts))


class TestCatalogModelDetails(unittest.TestCase):
    def test_new_model_has_no_own_life(self):
        details = _catalog_model_details('Краны')
        self.assertEqual(details['equip_type'], 'Краны')
        self.assertEqual(details['assigned_life'], '')
        self.assertEqual(set(details), set(equipment_card.DETAIL_COLUMNS))


class TestEquipmentTableView(unittest.TestCase):
    def test_hours_hidden_and_life_shows_years(self):
        item = {'name': 'Тест', 'install_date': '2020-01-01',
                'assigned_life': '20', 'assigned_hours': '100000'}
        cells = _equipment_table_cells(item)
        self.assertNotIn('100000', cells)
        self.assertEqual(
            cells[_equipment_table_index('assigned_life') - 1], '20 лет')

    def test_life_with_years_is_not_doubled(self):
        item = {'assigned_life': '20 лет'}
        cells = _equipment_table_cells(item)
        self.assertEqual(
            cells[_equipment_table_index('assigned_life') - 1], '20 лет')


class TestCatalogLifeView(unittest.TestCase):
    ROW = (1, 'Тест', None, None, 'Краны', '', '', '20 лет', '', '')

    def app(self, norm):
        return types.SimpleNamespace(
            _to_equipment_list=lambda rows: [types.SimpleNamespace(
                name=row[1], id=row[0], install_date=row[2]) for row in rows],
            _parts_aware_norm=lambda equip: norm)

    def test_significant_part_overrides_saved_life(self):
        self.assertEqual(_catalog_life_view(self.app(5.0), self.ROW), '5 лет')

    def test_saved_life_kept_without_significant_parts(self):
        self.assertEqual(_catalog_life_view(self.app(None), self.ROW), '20 лет')


class TestCatalogPartsSync(unittest.TestCase):
    def setUp(self):
        self.db = FakeDB()
        self.app = make_app(self.db)

    def test_propagates_all_catalog_parts_to_installed_models(self):
        added = GRPAppPG._propagate_catalog_parts(
            self.app, 100, 'КРОН-150')
        self.assertEqual(added, 3)
        self.assertEqual(self.db.calls, [
            (10, 5, ''), (10, 7, 'N-7'), (13, 7, 'N-7')])

    def test_new_equipment_gets_only_active_catalog_parts(self):
        self.app._catalog_grp_id = lambda: 2
        added = GRPAppPG._auto_link_parts_from_catalog(
            self.app, 99, 'крон - 150')
        self.assertEqual(added, 2)
        self.assertEqual(self.db.calls, [(99, 5, ''), (99, 7, 'N-7')])


if __name__ == '__main__':
    unittest.main()
