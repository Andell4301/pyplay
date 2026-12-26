# SPDX-License-Identifier: GPL-3.0-or-later
from __future__ import annotations

import unittest

from pyplay.constants import Restriction


class RestrictionTests(unittest.TestCase):
    def test_details_preserve_known_codes_and_fall_back_for_unknowns(self) -> None:
        for code in (1, 2, *range(6, 19), *range(20, 37)):
            with self.subTest(code=code):
                self.assertEqual(Restriction(code).value, code)
        for code in (-1, 0, 3, 4, 5, 19, 37, 999):
            with self.subTest(code=code):
                self.assertIs(Restriction(code), Restriction.GENERIC)

    def test_legacy_names_keep_their_values(self) -> None:
        self.assertIs(Restriction.DEVICE_RESTRICTED, Restriction.UNAVAILABLE_UNLESS_PURCHASED)
        self.assertIs(Restriction.UNKNOWN, Restriction.UNAVAILABLE_DEVICE_HARDWARE)
        self.assertIs(Restriction.APP_OUTDATED, Restriction.UNAVAILABLE_DEVICE_SDK_LEVEL)
        self.assertIs(Restriction(6), Restriction.UNAVAILABLE_UNKNOWN_REASON)

    def test_get_items_uses_its_own_codes(self) -> None:
        expected = (1, 1, 7, 6, 2, 8, 9, 10, 11, 12, -1, 22, 25, -1, 30, 31, 32, 34)
        for code, details_code in enumerate(expected):
            with self.subTest(code=code):
                self.assertIs(Restriction.from_item_code(code), Restriction(details_code))
        self.assertIs(Restriction.from_item_code(999), Restriction.GENERIC)
