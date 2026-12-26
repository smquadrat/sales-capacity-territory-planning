"""The evidence the app quotes, tied back to the code that produces it."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import duckdb
import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from model.capacity_optimizer import load_inputs  # noqa: E402
from model.checks import company_study, findings, null_study, property_checks, range_stability  # noqa: E402
from model.evidence import (  # noqa: E402
    CHECKS,
    COMPANY_EVIDENCE,
    NULL_EVIDENCE,
    RANGE_EVIDENCE,
    study,
    summarize,
    summarize_null,
)
from model.evidence import null_study as null_file  # noqa: E402

_spec = importlib.util.spec_from_file_location(
    "generate_synthetic_gtm", REPO_ROOT / "data" / "generate_synthetic_gtm.py"
)
gen = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(gen)


@pytest.fixture(scope="module")
def con(tmp_path_factory):
    c = duckdb.connect(str(gen.generate(tmp_path_factory.mktemp("wh") / "gtm.duckdb")), read_only=True)
    yield c
    c.close()


@pytest.fixture(scope="module")
def inputs(con):
    return load_inputs(con)


def test_seed_42_findings_all_hold(con):
    f = findings(con)
    for k in ("activation", "dip", "api_rejected", "pooled_signal", "leads", "territory"):
        assert f[k], k


def test_study_file_matches_the_constants():
    d = study()
    assert sorted(d["seed"]) == list(range(1, 41))
    assert set(d.loc[d["seed"] <= 20, "set"]) == {"design"} and set(d.loc[d["seed"] > 20, "set"]) == {"holdout"}
    s = summarize(d)
    for k, v in s.items():
        assert COMPANY_EVIDENCE[k] == pytest.approx(v), k


def test_three_companies_reproduce_their_rows():
    rows = study().set_index("seed")
    rerun = company_study([1, 6, 21]).set_index("seed")
    for seed in rerun.index:
        for c in CHECKS:
            assert bool(rerun.loc[seed, c]) == bool(rows.loc[seed, c]), (seed, c)
        for c in ("lift_default", "lift_ramped", "pooled_lift", "within_z_max"):
            assert rerun.loc[seed, c] == pytest.approx(rows.loc[seed, c], abs=0.01), (seed, c)


def test_range_is_stable_across_simulation_seeds(inputs):
    r = range_stability(inputs)
    assert r["seeds"] == RANGE_EVIDENCE["seeds"]
    for k in ("p10_lo", "p10_hi", "p90_lo", "p90_hi"):
        assert r[k] == pytest.approx(RANGE_EVIDENCE[k], abs=1), k
    assert r["share_lo"] > 0.9


def test_properties_hold_on_random_settings(inputs):
    p = property_checks(inputs, n=25, seed=11)
    assert p.bridge_max_error < 1e-6 and p.reconcile_max_error < 1e-4
    assert p.headcount_violations == p.sla_violations == p.floor_violations == 0
    assert p.routing_supply_violations == p.negative_steps == p.rule_wins == p.no_gap_routing == 0


def test_properties_hold_on_another_seed(inputs):
    p = property_checks(inputs, n=10, seed=3, with_rules=False)
    assert p.headcount_violations + p.sla_violations + p.floor_violations + p.negative_steps == 0


def test_null_file_matches_the_constants():
    d = null_file()
    assert sorted(d["seed"]) == list(range(1, 21))
    s = summarize_null(d)
    for k, v in s.items():
        assert NULL_EVIDENCE[k] == pytest.approx(v), k


def test_a_null_company_reproduces_its_row():
    rows = null_file().set_index("seed")
    rerun = null_study([8]).set_index("seed")  # company 8 has a pod that already met its quota
    for c in ("false_break", "false_significant", "false_leak", "pods_flagged", "pods_quota_met", "reps_moved"):
        assert rerun.loc[8, c] == rows.loc[8, c], c
    assert rerun.loc[8, "move_gain_pct"] == pytest.approx(rows.loc[8, "move_gain_pct"], abs=0.01)
    assert rows.loc[8, "pods_quota_met"] >= 1
