import re
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


class HiddenLegacyStockTablesTests(unittest.TestCase):
    def test_three_legacy_tables_are_hidden(self) -> None:
        source = (ROOT / "app.py").read_text(encoding="utf-8")
        for flag in ("show_sma_matrix", "show_price_interface", "show_turnover"):
            self.assertRegex(source, rf"{flag}\s*=\s*False")

    def test_hidden_tables_are_removed_from_stock_navigation(self) -> None:
        source = (ROOT / "app.py").read_text(encoding="utf-8")
        match = re.search(
            r"def render_stock_section_navigation\(\).*?sections\s*=\s*\[(.*?)\]\s*render_section_anchor_nav",
            source,
            flags=re.S,
        )
        self.assertIsNotNone(match)
        section_source = match.group(1)
        for anchor in ("stock-sma-matrix", "stock-price-interface", "stock-turnover"):
            self.assertNotIn(anchor, section_source)


if __name__ == "__main__":
    unittest.main()
