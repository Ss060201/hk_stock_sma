"""Regression tests for legacy padded and genuine five-digit HK tickers."""

from __future__ import annotations

import unittest

from data_ingest_stack import _build_ticker_aliases
from ticker_utils import normalize_hk_code, to_yahoo_hk_ticker


class TickerUtilsTests(unittest.TestCase):
    def test_legacy_five_character_padding_becomes_yahoo_four_digit(self) -> None:
        self.assertEqual(normalize_hk_code("00020.HK"), "0020")
        self.assertEqual(normalize_hk_code("00148"), "0148")
        self.assertEqual(to_yahoo_hk_ticker("00625.HK"), "0625.HK")

    def test_genuine_five_digit_code_is_preserved(self) -> None:
        self.assertEqual(normalize_hk_code("10000.HK"), "10000")
        self.assertEqual(to_yahoo_hk_ticker("10000"), "10000.HK")

    def test_yahoo_canonical_alias_precedes_legacy_spelling(self) -> None:
        aliases = _build_ticker_aliases("00148.HK")
        self.assertEqual(aliases[0], "0148.HK")
        self.assertIn("00148.HK", aliases)


if __name__ == "__main__":
    unittest.main()
