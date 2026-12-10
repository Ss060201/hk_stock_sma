import unittest

from ticker_utils import hk_ticker_storage_aliases, remove_hk_symbol_from_mapping


class TickerStorageAliasesTests(unittest.TestCase):
    def test_aliases_cover_firestore_and_sqlite_spellings(self):
        aliases = set(hk_ticker_storage_aliases("0917.HK"))
        self.assertTrue({"0917", "0917.HK", "917", "917.HK"}.issubset(aliases))

    def test_legacy_five_character_padding_is_retained_for_deletion(self):
        aliases = set(hk_ticker_storage_aliases("00290"))
        self.assertIn("00290", aliases)
        self.assertIn("0290", aliases)
        self.assertIn("0290.HK", aliases)

    def test_removing_one_symbol_preserves_all_other_cached_favorites(self):
        watchlist = {
            "2586.HK": {"name": "A"},
            "2631.HK": {"name": "B"},
            "0917.HK": {"name": "C"},
            "9903.HK": {"name": "D"},
        }

        result = remove_hk_symbol_from_mapping(watchlist, "0917")

        self.assertEqual(list(result), ["2586.HK", "2631.HK", "9903.HK"])
        self.assertEqual(len(watchlist), 4)

    def test_removing_padded_alias_does_not_match_unrelated_codes(self):
        watchlist = {"0917": {}, "917.HK": {}, "1917.HK": {}, "9170.HK": {}}

        result = remove_hk_symbol_from_mapping(watchlist, "0917.HK")

        self.assertEqual(set(result), {"1917.HK", "9170.HK"})


if __name__ == "__main__":
    unittest.main()
