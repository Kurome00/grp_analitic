import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from ui.table_sort import column_kind, sorted_indices  # noqa: E402


class SortTests(unittest.TestCase):
    def test_text_is_case_insensitive(self):
        values = ['яблоко', 'Банан', 'вишня']
        self.assertEqual(sorted_indices(values), [1, 2, 0])

    def test_numbers_with_units_and_comma(self):
        values = ['20 лет', '5 лет', '7,5', 3]
        self.assertEqual(sorted_indices(values), [3, 1, 2, 0])

    def test_dates_in_different_formats(self):
        values = ['15.03.2024', '2023-12-01', '05.2023', '01.1981']
        self.assertEqual(sorted_indices(values), [3, 2, 1, 0])

    def test_empty_values_are_last_in_both_directions(self):
        values = ['—', 'Б', '', 'А']
        self.assertEqual(sorted_indices(values), [3, 1, 0, 2])
        self.assertEqual(sorted_indices(values, reverse=True), [1, 3, 0, 2])

    def test_reverse_applies_to_the_column_only(self):
        values = ['3', '1', '2']
        self.assertEqual(sorted_indices(values, reverse=True), [0, 2, 1])

    def test_kind_detection(self):
        self.assertEqual(column_kind(['15.03.2024', '05.2023']), 'date')
        self.assertEqual(column_kind(['5 лет', '20']), 'number')
        self.assertEqual(column_kind(['Иванов', 'Петров']), 'text')


if __name__ == '__main__':
    unittest.main()
