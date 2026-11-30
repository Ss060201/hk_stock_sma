"""Reproduce the TOR/Amp correction evidence without network access."""

from __future__ import annotations

from pathlib import Path
import sys

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from turnover_utils import calculate_turnover_rate, compute_safe_amplitude


REFERENCE = ROOT / "validation" / "benchmarks" / "tor_time_aligned_reference.csv"


def build_validation_frame() -> pd.DataFrame:
    sample = pd.DataFrame(
        {
            "Open": [25.12, 21.04], "High": [25.46, 23.7],
            "Low": [20.0, 20.3], "Close": [20.8, 23.0],
        },
        index=pd.to_datetime(["2026-11-27", "2026-11-30"]),
    )
    rows = [{
        "ticker": "02723", "trade_date": "2026-11-30",
        "volume_shares": 6_386_000, "total_issued_shares": 906_791_750,
        "calculated_tor_pct": calculate_turnover_rate(6_386_000, 906_791_750),
        "external_tor_pct": 0.70,
        "calculated_amp_pct": float(compute_safe_amplitude(sample).iloc[-1]),
        "external_amp_pct": 16.34,
        "evidence_status": "direct_user_aastocks_screenshot",
    }]
    reference = pd.read_csv(REFERENCE, dtype={"ticker": str}).head(10)
    for row in reference.itertuples(index=False):
        rows.append({
            "ticker": str(row.ticker).zfill(5),
            "trade_date": row.benchmark_date,
            "volume_shares": row.aastocks_volume,
            "total_issued_shares": row.aastocks_share_base,
            "calculated_tor_pct": calculate_turnover_rate(
                row.aastocks_volume, row.aastocks_share_base
            ),
            "external_tor_pct": row.aastocks_tor,
            "calculated_amp_pct": None,
            "external_amp_pct": None,
            "evidence_status": "same_session_aastocks_volume_and_shareissued_only",
        })
    return pd.DataFrame(rows)


if __name__ == "__main__":
    print(build_validation_frame().to_string(index=False))
