import unittest

from ticker_utils import hk_ticker_storage_aliases


class TickerStorageAliasesTests(unittest.TestCase):
    def test_aliases_cover_firestore_and_sqlite_spellings(self):
        aliases = set(hk_ticker_storage_aliases("0917.HK"))
        self.assertTrue({"0917", "0917.HK", "917", "917.HK"}.issubset(aliases))

    def test_legacy_five_character_padding_is_retained_for_deletion(self):
        aliases = set(hk_ticker_storage_aliases("00290"))
        self.assertIn("00290", aliases)
        self.assertIn("0290", aliases)
        self.assertIn("0290.HK", aliases)


if __name__ == "__main__":
    unittest.main()
