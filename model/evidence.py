"""Figures the app and README quote from the slower checks in model/checks.py.

docs/evidence/company_study.csv holds one row per regenerated company. Companies 1 to 20
were used to revise two rules (the shared-dip label and the API decoy test). Companies 21
to 40 were run once, after the rules were fixed. tests/test_checks.py recomputes the summary
from the file, reruns three companies against their rows, reruns the range across Monte Carlo
seeds and runs the property checks, so these constants cannot drift from the code.
"""

from __future__ import annotations

from pathlib import Path

import pandas as pd

from model import REPO_ROOT

STUDY_CSV: Path = REPO_ROOT / "docs" / "evidence" / "company_study.csv"

CHECKS = ("activation", "dip", "api_rejected", "pooled_signal", "leads", "territory", "direction", "beats_rules")

COMPANY_EVIDENCE: dict[str, float] = {
    "companies": 40,
    "holdout": 20,
    "activation": 40,
    "dip": 33,
    "dip_holdout": 15,
    "api_rejected": 40,
    "pooled_signal": 40,
    "leads": 40,
    "territory": 40,
    "direction": 40,
    "beats_rules": 40,
    "gap_coverage_ramped_lo": 2.9,
    "gap_coverage_ramped_hi": 6.7,
    "gap_greedy_ramped_lo": 4.6,
    "gap_greedy_ramped_hi": 8.4,
    "gap_default_hi": 3.9,
    # The rules in v3, on companies 1 to 20, before the revision.
    "v3_dip": 11,
    "v3_api": 13,
}

# Companies 1 to 20 built with the three problems switched off (model/checks.py, null_study).
NULL_CSV: Path = REPO_ROOT / "docs" / "evidence" / "null_study.csv"
NULL_EVIDENCE: dict[str, float] = {
    "companies": 20,
    "false_break": 0,
    "false_significant": 0,
    "false_leak": 0,
    "pods_flagged": 0,
    "dip": 18,
    "api_rejected": 20,
    "reps_moved_lo": 1,
    "reps_moved_hi": 3,
    "move_gain_lo": 2.2,
    "move_gain_hi": 5.5,
}

PROPERTY_EVIDENCE: dict[str, float] = {"cases": 100, "seed": 11}

RANGE_EVIDENCE: dict[str, float] = {
    "seeds": 20,
    "p10_lo": 185_310,
    "p10_hi": 269_292,
    "p90_lo": 2_403_226,
    "p90_hi": 2_553_424,
}


def study() -> pd.DataFrame:
    return pd.read_csv(STUDY_CSV)


def summarize(d: pd.DataFrame) -> dict[str, float]:
    out: dict[str, float] = {"companies": len(d), "holdout": int((d["set"] == "holdout").sum())}
    out.update({c: int(d[c].sum()) for c in CHECKS})
    out["dip_holdout"] = int(d.loc[d["set"] == "holdout", "dip"].sum())
    for c in ("gap_coverage_ramped", "gap_greedy_ramped"):
        out[f"{c}_lo"] = round(float(d[c].min()), 1)
        out[f"{c}_hi"] = round(float(d[c].max()), 1)
    out["gap_default_hi"] = round(float(d[["gap_coverage_default", "gap_greedy_default"]].max().max()), 1)
    return out


def null_study() -> pd.DataFrame:
    return pd.read_csv(NULL_CSV)


def summarize_null(d: pd.DataFrame) -> dict[str, float]:
    out: dict[str, float] = {"companies": len(d)}
    for c in ("false_break", "false_significant", "false_leak", "dip", "api_rejected"):
        out[c] = int(d[c].sum())
    out["pods_flagged"] = int(d["pods_flagged"].sum())
    out["reps_moved_lo"], out["reps_moved_hi"] = int(d["reps_moved"].min()), int(d["reps_moved"].max())
    out["move_gain_lo"] = round(float(d["move_gain_pct"].min()), 1)
    out["move_gain_hi"] = round(float(d["move_gain_pct"].max()), 1)
    return out
