import unittest

import tests.unit.qolsysgw.mqtt.testenv  # noqa: F401

from mqtt.utils import normalize_name_to_id


class TestUnitNormalizeNameToId(unittest.TestCase):

    def test_unit_returns_same_value_if_already_normalized(self):
        self.assertEqual('normalized_value',
                         normalize_name_to_id('normalized_value'))

    def test_unit_returns_lowercase(self):
        self.assertEqual('normalized_value',
                         normalize_name_to_id('NoRmAlIzEd VaLuE'))

    def test_unit_returns_value_with_special_chars_replaced(self):
        self.assertEqual('n0r_v_aliz3d',
                         normalize_name_to_id('n0r|v!aliz3d'))

    def test_unit_returns_value_with_special_chars_unicode_1_replaced(self):
        self.assertEqual('kozuscek',
                         normalize_name_to_id('køžuščêk'))

    def test_unit_returns_value_with_special_chars_unicode_2_replaced(self):
        self.assertEqual('__',
                         normalize_name_to_id('北亰'))

    def test_unit_returns_value_with_unnamed_chars_replaced(self):
        # Characters without a unicode name (control characters, private
        # use) used to raise ValueError and abort the whole discovery
        self.assertEqual('front_door_',
                         normalize_name_to_id('Front\tDoor\n'))
        self.assertEqual('a_b_c',
                         normalize_name_to_id('a\x00bc'))


if __name__ == '__main__':
    unittest.main()
