"""Tests for the synthetic warehouse, the diagnostic SQL and the optimizer.

The suite builds its own warehouse in a temp directory so it never depends on
or mutates data/gtm.duckdb.
"""

from __future__ import annotations

import hashlib
import importlib.util
import sys
from dataclasses import replace
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd
import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from model import build_models, run_sql_file, split_named_blocks  # noqa: E402
from model.benchmark import compare  # noqa: E402
from model.capacity_optimizer import OptimizerSettings, load_inputs, optimize  # noqa: E402
from model.scenarios import (  # noqa: E402
    choose_routing_cutoff,
    phased_plan,
    pql_routing_capacity,
    sensitivity,
    shadow_prices,
)
from model.stats import design_experiment, two_sided_p, weeks_to_detect  # noqa: E402

_spec = importlib.util.spec_from_file_location(
    "generate_synthetic_gtm", REPO_ROOT / "data" / "generate_synthetic_gtm.py"
)
gen = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(gen)


def _table_digest(con: duckdb.DuckDBPyConnection, table: str) -> str:
    df = con.execute(f"SELECT * FROM {table} ORDER BY 1").df()
    return hashlib.sha256(pd.util.hash_pandas_object(df.astype(str), index=False).values.tobytes()).hexdigest()


@pytest.fixture(scope="session")
def db_path(tmp_path_factory) -> Path:
    return gen.generate(tmp_path_factory.mktemp("wh") / "gtm.duckdb")


@pytest.fixture(scope="session")
def con(db_path):
    c = duckdb.connect(str(db_path), read_only=True)
    yield c
    c.close()


@pytest.fixture(scope="session")
def funnel(con):
    return run_sql_file(con, "01_activation_funnel.sql")


@pytest.fixture(scope="session")
def pql(con):
    return run_sql_file(con, "02_pql_scoring.sql")


@pytest.fixture(scope="session")
def capacity(con):
    return run_sql_file(con, "03_rep_capacity_model.sql")


@pytest.fixture(scope="session")
def inputs(con):
    return load_inputs(con)


@pytest.fixture(scope="session")
def default_result(inputs):
    return optimize(inputs, OptimizerSettings())


# ---------------------------------------------------------------------------
# Generation
# ---------------------------------------------------------------------------


class TestGeneration:
    def test_row_counts_and_schema(self, con):
        assert con.execute("SELECT COUNT(*) FROM accounts").fetchone()[0] == 50_000
        assert con.execute("SELECT COUNT(DISTINCT account_id) FROM accounts").fetchone()[0] == 50_000
        expected = {
            "accounts": {
                "account_id",
                "company_domain",
                "segment",
                "region",
                "signup_date",
                "employee_band",
                "is_ai_native",
                "owner_rep_id",
            },
            "product_events": {
                "event_id",
                "account_id",
                "event_ts",
                "step_name",
                "weekly_active_devs",
                "api_calls_7d",
                "api_calls_prev_7d",
            },
            "opportunities": {
                "opp_id",
                "account_id",
                "rep_id",
                "created_date",
                "close_date",
                "stage",
                "acv_usd",
                "sales_cycle_days",
                "segment_at_creation",
            },
            "reps": {
                "rep_id",
                "rep_name",
                "segment_focus",
                "region",
                "quarterly_quota_usd",
                "ramp_status",
                "tenure_months",
                "max_active_opps_capacity",
            },
        }
        for table, cols in expected.items():
            actual = {r[0] for r in con.execute(f"DESCRIBE {table}").fetchall()}
            assert actual == cols, table

    def test_domains_and_enums(self, con):
        assert con.execute("SELECT COUNT(*) FROM accounts WHERE company_domain NOT LIKE '%.example'").fetchone()[0] == 0
        segs = {r[0] for r in con.execute("SELECT DISTINCT segment FROM accounts").fetchall()}
        assert segs == {"PLG_Self_Serve", "AI_Native", "Mid_Market", "Enterprise"}
        stages = {r[0] for r in con.execute("SELECT DISTINCT stage FROM opportunities").fetchall()}
        assert stages == {"Prospecting", "Discovery", "Security_Review", "Closed_Won", "Closed_Lost"}

    def test_six_quarters(self, con):
        q = con.execute("SELECT COUNT(DISTINCT DATE_TRUNC('quarter', signup_date)) FROM accounts").fetchone()[0]
        assert q == 6

    def test_referential_integrity(self, con):
        orphan_events = con.execute(
            "SELECT COUNT(*) FROM product_events e LEFT JOIN accounts a USING (account_id) WHERE a.account_id IS NULL"
        ).fetchone()[0]
        orphan_owner = con.execute(
            "SELECT COUNT(*) FROM accounts a LEFT JOIN reps r ON r.rep_id = a.owner_rep_id "
            "WHERE a.owner_rep_id IS NOT NULL AND r.rep_id IS NULL"
        ).fetchone()[0]
        assert orphan_events == 0 and orphan_owner == 0

    def test_deterministic(self, db_path, tmp_path):
        second = gen.generate(tmp_path / "again.duckdb")
        a = duckdb.connect(str(db_path), read_only=True)
        b = duckdb.connect(str(second), read_only=True)
        try:
            for t in ["accounts", "product_events", "opportunities", "reps"]:
                assert _table_digest(a, t) == _table_digest(b, t), t
        finally:
            a.close()
            b.close()


# ---------------------------------------------------------------------------
# SQL execution and seeded pathologies
# ---------------------------------------------------------------------------


class TestSQL:
    @pytest.mark.parametrize(
        "filename", ["01_activation_funnel.sql", "02_pql_scoring.sql", "03_rep_capacity_model.sql"]
    )
    def test_sql_files_execute(self, con, filename):
        results = run_sql_file(con, filename)
        assert results, filename
        for name, df in results.items():
            assert len(df) > 0, f"{filename}:{name} returned no rows"

    def test_model_layers_build(self, con):
        build_models(con)
        for view in [
            "stg_snapshot",
            "stg_accounts",
            "stg_product_events",
            "stg_opportunities",
            "stg_reps",
            "int_account_funnel",
        ]:
            assert con.execute(f"SELECT COUNT(*) FROM {view}").fetchone()[0] > 0, view
        n = con.execute("SELECT COUNT(*) FROM int_account_funnel").fetchone()[0]
        assert n == 50_000

    def test_named_blocks_parse(self):
        text = (REPO_ROOT / "sql" / "02_pql_scoring.sql").read_text()
        names = [n for n, _ in split_named_blocks(text)]
        assert names[0] == "pql_scores" and "unassigned_tier1_queue" in names

    def test_pathology_a_step3_cliff(self, funnel):
        qoq = funnel["step3_qoq"]
        for seg in ["PLG_Self_Serve", "Mid_Market"]:
            d = qoq[qoq["segment"] == seg].set_index("cohort_quarter")
            cliff = d[d["is_step3_cliff"]]
            assert list(cliff.index) == ["2025-Q2"], seg
            assert 0.59 <= d.loc["2025-Q1", "step3_rate"] <= 0.69
            post = d.loc[d.index >= "2025-Q2", "step3_rate"]
            assert post.between(0.32, 0.47).all(), seg
            assert 0.36 <= post.mean() <= 0.45, seg
        for seg in ["Enterprise", "AI_Native"]:
            d = qoq[qoq["segment"] == seg]
            assert not d["is_step3_cliff"].any(), seg
            assert d["step3_rate"].between(0.52, 0.72).all(), seg

    def test_cliff_is_significant_and_segment_specific(self, funnel):
        sig = funnel["step3_significance"].set_index(["segment", "cohort_quarter"])
        for seg in ["PLG_Self_Serve", "Mid_Market"]:
            z = sig.loc[(seg, "2025-Q2"), "z_score"]
            assert two_sided_p(z) < 1e-6
        did = funnel["step3_did"].set_index(["segment", "cohort_quarter"])
        for seg in ["PLG_Self_Serve", "Mid_Market"]:
            effects = did.xs(seg, level="segment").loc[lambda d: d.index >= "2025-Q2", "did_effect_pp"]
            assert (effects <= -12).all(), seg
        assert did.xs("Enterprise", level="segment")["did_effect_pp"].abs().max() <= 8

    def test_seasonal_dip_flagged_not_called_a_cliff(self, funnel):
        did = funnel["step3_did"]
        dip_quarters = set(did.loc[did["all_segment_dip"], "cohort_quarter"])
        assert dip_quarters == {"2025-Q4"}
        qoq = funnel["step3_qoq"]
        assert not qoq.loc[qoq["cohort_quarter"] == "2025-Q4", "is_step3_cliff"].any()

    def test_decoy_signal_rejected(self, pql):
        d = pql["decoy_signal_check"].set_index("scope")
        assert d.loc["Pooled", "lift"] >= 1.2
        for seg in ["AI_Native", "PLG_Self_Serve"]:
            assert 0.85 <= d.loc[seg, "lift"] <= 1.15, seg

    def test_threshold_curve_monotone(self, pql):
        curve = pql["threshold_curve"].sort_values("score_cutoff", ascending=False)
        assert curve["recall"].is_monotonic_increasing
        assert curve["routed_accounts"].is_monotonic_increasing
        assert curve["recall"].iloc[-1] == pytest.approx(1.0)
        top = curve.iloc[0]
        assert top["precision"] > 2 * curve.iloc[-1]["precision"]

    def test_pathology_b_pql_lift_and_leak(self, pql):
        lift = pql["tier_lift"].set_index("pql_tier")
        t1 = lift.loc["Tier 1"]
        assert 2.1 <= t1["velocity_lift_vs_non_pql"] <= 2.7
        assert 2.5 <= t1["acv_lift_vs_non_pql"] <= 3.1
        assert 0.55 <= t1["unassigned_share"] <= 0.65
        assert t1["conversion_rate"] > lift.loc["Tier 2", "conversion_rate"]

        scores = pql["unassigned_tier1_queue"]
        assert len(scores) > 25
        assert (scores["pql_score"] >= 85).all()
        assert (scores["weekly_active_devs"] >= 3).all()
        assert (scores["wow_api_growth"] >= 0.50).all()
        assert (scores["segment"] == "AI_Native").all()

    def test_tier1_equals_pql_definition(self, con, pql):
        mismatch = con.execute(
            "SELECT COUNT(*) FROM pql_scores WHERE (pql_tier = 'Tier 1') <> meets_pql_gates"
        ).fetchone()[0]
        bounds = con.execute("SELECT MIN(pql_score), MAX(pql_score) FROM pql_scores").fetchone()
        assert mismatch == 0
        assert bounds[0] >= 0 and bounds[1] <= 100

    def test_pathology_c_capacity_imbalance(self, capacity):
        pods = capacity["pod_capacity"].set_index("pod")
        for pod in ["AI_Native / West", "Enterprise / West"]:
            assert 1.6 <= pods.loc[pod, "pipeline_coverage"] <= 2.1, pod
            assert pods.loc[pod, "pod_status"] == "STARVED"
            assert pods.loc[pod, "win_rate_ttm"] >= 0.35
        mm_east = pods.loc["Mid_Market / East"]
        assert 5.3 <= mm_east["pipeline_coverage"] <= 6.1
        assert mm_east["pod_status"] == "OVER_ALLOCATED"
        assert mm_east["opp_load_pct"] > 1.5
        assert mm_east["win_rate_ttm"] < 0.18
        assert pods.loc[["AI_Native / West", "Enterprise / West"], "win_rate_ttm"].min() > 2 * mm_east["win_rate_ttm"]
        assert mm_east["avg_open_age_days"] > 2 * pods.drop(index="Mid_Market / East")["avg_open_age_days"].max()
        others = pods.drop(index=["AI_Native / West", "Enterprise / West", "Mid_Market / East"])
        assert (others["pod_status"] == "BALANCED").all()


# ---------------------------------------------------------------------------
# Optimizer
# ---------------------------------------------------------------------------


class TestOptimizer:
    def test_headcount_conserved(self, inputs, default_result):
        assert default_result.optimized.pods["headcount"].sum() == inputs.current_headcount
        assert default_result.pod_plan["shift"].sum() == 0
        moved = default_result.moves["reps"].sum()
        assert moved == default_result.pod_plan.loc[default_result.pod_plan["shift"] > 0, "shift"].sum()

    def test_improves_arr(self, default_result):
        assert default_result.optimized.arr > default_result.baseline.arr
        bridge = default_result.waterfall
        steps = bridge.loc[bridge["measure"] == "relative", "arr_usd"].sum()
        assert np.isclose(bridge.iloc[0]["arr_usd"] + steps, bridge.iloc[-1]["arr_usd"])

    def test_sla_caps_respected(self, default_result):
        pods = default_result.optimized.pods
        assert (pods["utilization_pct"] <= 1.0 + 1e-6).all()
        assert (pods["overflow_opps"] == 0).all()

    def test_baseline_shows_overload(self, default_result):
        base = default_result.baseline.pods.set_index("pod")
        assert base.loc["Mid_Market / East", "utilization_pct"] > 1.5

    def test_reallocation_direction(self, default_result):
        shift = default_result.pod_plan.set_index("pod")["shift"]
        assert shift["Mid_Market / East"] < 0
        assert shift["Enterprise / West"] > 0
        assert shift["Enterprise / West"] + shift["AI_Native / West"] >= 3

    def test_floors_and_pql_routing(self, inputs, default_result):
        s = default_result.settings
        plan = default_result.pod_plan
        floors = np.minimum(
            np.maximum(np.ceil(s.floor_pct * plan["current_headcount"]), s.min_pod_headcount), plan["current_headcount"]
        )
        assert (plan["optimal_headcount"] >= floors).all()
        routed = default_result.optimized.routed_by_region
        for region, supply in inputs.routable_pql_by_region.items():
            assert routed[region] <= s.pql_capture * supply + 1e-6
        non_ai = default_result.optimized.pods.query("segment_focus != 'AI_Native'")
        assert (non_ai["pql_opps_routed"] == 0).all()
        assert 0 < default_result.pql_routing_pct <= s.pql_capture + 1e-9

    @pytest.mark.parametrize("budget_delta", [-5, 0, 6])
    @pytest.mark.parametrize("sla", [12, 25, 35])
    def test_budget_and_sla_grid(self, inputs, budget_delta, sla):
        budget = inputs.current_headcount + budget_delta
        res = optimize(inputs, OptimizerSettings(total_ae_headcount=budget, max_opps_per_rep=sla, pql_capture=0.5))
        assert res.optimized.pods["headcount"].sum() == budget
        assert (res.optimized.pods["utilization_pct"] <= 1.0 + 1e-6).all()
        assert (res.optimized.pods["sla_cap_per_rep"] <= sla).all()
        # Moves and routing never subtract from the capped plan. Against today's baseline, which is scored at
        # rated capacity, a cap well below rated capacity can cost more than they add.
        w = res.waterfall["arr_usd"]
        assert w.iloc[2] >= -50 and w.iloc[3] >= -50
        if budget_delta >= 0 and sla >= 25:
            assert res.optimized.arr > res.baseline.arr

    def test_zero_capture_routes_nothing(self, inputs):
        res = optimize(inputs, OptimizerSettings(pql_capture=0.0))
        assert res.pql_routed == 0
        assert res.waterfall.loc[res.waterfall["step"] == "Route Tier 1 PQLs", "arr_usd"].iat[0] == pytest.approx(0)


# ---------------------------------------------------------------------------
# Decision support: shadow prices, sensitivity, phasing, routing, experiments
# ---------------------------------------------------------------------------


class TestDecisionSupport:
    def test_shadow_prices_nonnegative_and_west_on_top(self, inputs, default_result):
        sp = shadow_prices(inputs, default_result.settings, default_result)
        assert len(sp) == len(inputs.pods)
        assert (sp["marginal_arr_this_qtr"] >= -1).all()
        top = sp.iloc[0]["marginal_arr_this_qtr"]
        west = sp.set_index("pod").loc[["AI_Native / West", "Enterprise / West"], "marginal_arr_this_qtr"]
        assert west.max() == pytest.approx(top)

    def test_sensitivity_brackets_base(self, inputs):
        sens = sensitivity(inputs, OptimizerSettings())
        assert len(sens) == 6
        lo = sens[["incremental_low", "incremental_high"]].min(axis=1)
        hi = sens[["incremental_low", "incremental_high"]].max(axis=1)
        assert ((lo <= sens["base"] + 1) & (hi >= sens["base"] - 1)).all()
        assert (sens["incremental_low"] > 0).all() and (sens["incremental_high"] > 0).all()

    def test_phased_plan_ramps_up(self, inputs, default_result):
        plan = phased_plan(inputs, default_result.settings, default_result, n_draws=500)
        assert list(plan["quarter"]) == ["Q+1", "Q+2", "Q+3"]
        assert plan["incremental_arr"].iloc[0] == pytest.approx(default_result.incremental_arr, rel=1e-6)
        assert plan["incremental_arr"].is_monotonic_increasing
        assert (plan["incremental_p10"] < plan["incremental_arr"]).all()
        assert (plan["incremental_p90"] > plan["incremental_arr"]).all()
        assert (plan["share_positive"] > 0.8).all()

    def test_routing_cutoff_fits_capacity(self, pql, default_result):
        cap = pql_routing_capacity(default_result)
        assert cap > 0
        choice = choose_routing_cutoff(pql["threshold_curve"], cap)
        assert choice["unassigned_open_180d"] <= cap
        assert choice["precision"] >= 0.30

    def test_experiment_design(self):
        d = design_experiment(0.40, weekly_volume=600, weeks=4)
        assert 0.04 < d.mde_abs < 0.07
        assert weeks_to_detect(0.40, d.mde_abs, 600) <= 4
        assert two_sided_p(0.0) == pytest.approx(1.0)


class TestBenchmark:
    def test_optimizer_beats_simple_rules(self, inputs):
        base = OptimizerSettings()
        default = compare(inputs, base)
        ramped = compare(inputs, replace(base, transfer_ramp=1.0))
        for lifts in (default, ramped):
            assert lifts["optimizer"] >= lifts["coverage_rule"] - 1e-9
            assert lifts["optimizer"] >= lifts["arr_per_rep_greedy"] - 1e-9
        assert default["optimizer"] - default["coverage_rule"] > 1.5
        assert ramped["optimizer"] - ramped["coverage_rule"] > 3
        assert ramped["optimizer"] - ramped["arr_per_rep_greedy"] > 4
