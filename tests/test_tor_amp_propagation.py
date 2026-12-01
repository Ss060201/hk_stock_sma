"""Desktop, mobile and Avg surfaces must use the shared TOR/Amp helpers."""

from __future__ import annotations

import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


class TorAmpPropagationTests(unittest.TestCase):
    def test_desktop_and_mobile_import_shared_calculators(self) -> None:
        for name in ("app.py", "app_mobile.py"):
            source = (ROOT / name).read_text(encoding="utf-8")
            self.assertIn("apply_turnover_rate", source)
            self.assertIn("compute_safe_amplitude", source)
            self.assertIn("build_tor_amp_diagnostics", source)

    def test_resolved_total_shares_are_not_discarded_when_note_is_empty(self) -> None:
        for name in ("app.py", "app_mobile.py"):
            source = (ROOT / name).read_text(encoding="utf-8")
            self.assertNotIn(
                "approx_base is not None and approx_note",
                source,
                f"{name} must accept a valid share base even without a warning note",
            )
            self.assertIn("if approx_base is not None:", source)

    def test_avg_overview_consumes_shared_output_columns(self) -> None:
        source = (ROOT / "avg_overview.py").read_text(encoding="utf-8")
        self.assertIn('"Turnover_Rate"', source)
        self.assertIn('"AMP"', source)


if __name__ == "__main__":
    unittest.main()
