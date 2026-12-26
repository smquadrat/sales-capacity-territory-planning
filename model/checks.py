"""Checks that do not rest on the one synthetic company the app shows.

- ``company_study``: rebuild the company from other seeds, rerun the same SQL and
  optimizer, and count how often the analysis finds the three planted problems,
  rejects the two decoys and beats the simple rules.
- ``property_checks``: random plan settings on the seed-42 company. Identities that
  must hold exactly and properties that must hold for any settings.
- ``null_study``: the same generator with the three problems switched off. The analysis
  should report none of them.
- ``range_stability``: the P10 to P90 range across Monte Carlo seeds.

These are checks that the pipeline is wired correctly and behaves sensibly. They are
not validation against a real sales team.

Usage:
    python -m model.checks            # 40 companies, 20 null companies, property checks, range (about three minutes)
    python -m model.checks --seeds 5 --null-seeds 2
    python -m model.checks --write    # also rewrite docs/evidence/*.csv
"""

from __future__ import annotations

import argparse
import importlib.util
import tempfile
from dataclasses import dataclass, replace
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd

from model import REPO_ROOT, run_sql_file
from model.benchmark import compare
from model.capacity_optimizer import OptimizerInputs, OptimizerSettings, load_inputs, optimize
from model.scenarios import phased_plan
from model.stats import two_sided_p

TREATED = ("PLG_Self_Serve", "Mid_Market")
CONTROL = ("Enterprise", "AI_Native")
STARVED = ("AI_Native / West", "Enterprise / West")
CROWDED = "Mid_Market / East"


def _generator():  # noqa: ANN202 - a module loaded from a path
    path = REPO_ROOT / "data" / "generate_synthetic_gtm.py"
    spec = importlib.util.spec_from_file_location("generate_synthetic_gtm", path)
    gen = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(gen)
    return gen


# ---------------------------------------------------------------------------
# What the analysis concludes, judged the same way for every company
# ---------------------------------------------------------------------------


def findings(con: duckdb.DuckDBPyConnection) -> dict[str, object]:
    """The analysis's conclusions and the measured sizes behind them, for one warehouse."""
    funnel = run_sql_file(con, "01_activation_funnel.sql")
    pql = run_sql_file(con, "02_pql_scoring.sql")
    cap = run_sql_file(con, "03_rep_capacity_model.sql")

    qoq = funnel["step3_qoq"]
    did = funnel["step3_did"]
    shared = set(did.loc[did["all_segment_dip"], "cohort_quarter"])
    cliffs = {seg: set(qoq.loc[(qoq["segment"] == seg) & qoq["is_step3_cliff"], "cohort_quarter"]) for seg in TREATED}
    # A quarter-over-quarter alert in a control segment is acceptable only in a quarter the
    # analysis has already explained as a dip the whole funnel shared.
    control_alerts = set(qoq.loc[qoq["segment"].isin(CONTROL) & qoq["is_step3_cliff"], "cohort_quarter"])
    sig = funnel["step3_significance"].set_index(["segment", "cohort_quarter"])
    z_ok = all(two_sided_p(sig.loc[(seg, "2025-Q2"), "z_score"]) < 1e-6 for seg in TREATED)
    post = did[did["segment"].isin(TREATED) & (did["cohort_quarter"] >= "2025-Q2")]["did_effect_pp"]
    activation = (
        all(c == {"2025-Q2"} for c in cliffs.values()) and control_alerts <= shared and z_ok and (post <= -12).all()
    )
    dip = shared == {"2025-Q4"}

    # The decoy is rejected when no segment shows a positive lift at p < 0.01 (z >= 2.58).
    decoy = pql["decoy_signal_check"].set_index("scope")
    segs = decoy.drop(index="Pooled")
    within = [float(x) for x in segs["lift"]]
    pooled_signal = float(decoy.loc["Pooled", "z_score"]) >= 2.58
    api_rejected = not bool(((segs["lift"] > 1) & (segs["z_score"] >= 2.58)).any())

    t1 = pql["tier_lift"].set_index("pql_tier").loc["Tier 1"]
    leads = t1["velocity_lift_vs_non_pql"] >= 1.8 and t1["acv_lift_vs_non_pql"] >= 2.0 and t1["unassigned_share"] >= 0.5

    pods = cap["pod_capacity"].set_index("pod")
    others = pods.drop(index=[*STARVED, CROWDED])
    territory = (
        all(pods.loc[p, "pod_status"] == "STARVED" for p in STARVED)
        and pods.loc[CROWDED, "pod_status"] == "OVER_ALLOCATED"
        and (others["pod_status"] == "BALANCED").all()
    )  # QUOTA_MET counts against this check: the planted companies should have no such pod
    return dict(
        activation=bool(activation),
        dip=bool(dip),
        api_rejected=bool(api_rejected),
        pooled_signal=bool(pooled_signal),
        within_z_max=float(segs["z_score"].max()),
        leads=bool(leads),
        territory=bool(territory),
        did_worst=float(post.min()),
        did_best=float(post.max()),
        pooled_lift=float(decoy.loc["Pooled", "lift"]),
        within_lift_lo=min(within),
        within_lift_hi=max(within),
        velocity_lift=float(t1["velocity_lift_vs_non_pql"]),
        acv_lift=float(t1["acv_lift_vs_non_pql"]),
        unassigned_share=float(t1["unassigned_share"]),
        crowded_coverage=float(pods.loc[CROWDED, "pipeline_coverage"]),
    )


def plan_checks(inputs: OptimizerInputs) -> dict[str, object]:
    """Whether the plan moves reps the way the diagnosis points, and the optimizer against simple rules."""
    result = optimize(inputs, OptimizerSettings())
    plan = result.pod_plan.set_index("pod")
    out_of_mm = int(-plan.loc[plan["segment_focus"] == "Mid_Market", "shift"].clip(upper=0).sum())
    into_starved = int(plan.loc[list(STARVED), "shift"].clip(lower=0).sum())
    default = compare(inputs, OptimizerSettings())
    ramped = compare(inputs, OptimizerSettings(transfer_ramp=1.0))
    beats = all(
        lifts["optimizer"] >= lifts[rule] - 1e-9
        for lifts in (default, ramped)
        for rule in ("coverage_rule", "arr_per_rep_greedy")
    )
    return dict(
        direction=out_of_mm > 0 and into_starved > 0,
        beats_rules=bool(beats),
        lift_default=default["optimizer"],
        lift_ramped=ramped["optimizer"],
        gap_coverage_ramped=ramped["optimizer"] - ramped["coverage_rule"],
        gap_greedy_ramped=ramped["optimizer"] - ramped["arr_per_rep_greedy"],
        gap_coverage_default=default["optimizer"] - default["coverage_rule"],
        gap_greedy_default=default["optimizer"] - default["arr_per_rep_greedy"],
    )


def company_study(seeds: list[int] | range = range(1, 21)) -> pd.DataFrame:
    """One row per company seed: the analysis's conclusions and the plan checks."""
    gen = _generator()
    rows = []
    with tempfile.TemporaryDirectory() as tmp:
        for seed in seeds:
            db = gen.generate(Path(tmp) / f"gtm_{seed}.duckdb", seed=seed)
            con = duckdb.connect(str(db), read_only=True)
            try:
                row = dict(seed=seed, **findings(con))
                row.update(plan_checks(load_inputs(con)))
            finally:
                con.close()
            rows.append(row)
            db.unlink()
    return pd.DataFrame(rows)


# ---------------------------------------------------------------------------
# Null companies: the same generator with the three problems switched off
# ---------------------------------------------------------------------------

# Healthy pods keep today's headcount and rated capacity, with the coverage, load and
# win rate of the pods the generator does not distort. The two decoys stay in.
HEALTHY_WIN = {"AI_Native": 0.29, "Mid_Market": 0.25, "Enterprise": 0.26}


def _null_patch(gen) -> dict:  # noqa: ANN001 - a module loaded from a path
    pods = {k: dict(v, coverage=3.2, util=0.75, win=HEALTHY_WIN[k[0]]) for k, v in gen.POD_PLAN.items()}
    return {
        "P_STEP3_DEGRADED": gen.P_STEP3_BASE,  # no setup-flow change
        "PQL_ASSIGNED_RATE": 0.9,  # most high-value leads already have a rep
        "POD_PLAN": pods,
    }


def null_findings(con: duckdb.DuckDBPyConnection) -> dict[str, object]:
    """What the analysis reports on a company with no planted problems. Each flag should be False."""
    funnel = run_sql_file(con, "01_activation_funnel.sql")
    pql = run_sql_file(con, "02_pql_scoring.sql")
    cap = run_sql_file(con, "03_rep_capacity_model.sql")
    qoq, did = funnel["step3_qoq"], funnel["step3_did"]
    shared = set(did.loc[did["all_segment_dip"], "cohort_quarter"])
    treated_alerts = set(qoq.loc[qoq["segment"].isin(TREATED) & qoq["is_step3_cliff"], "cohort_quarter"])
    post = did[did["segment"].isin(TREATED) & (did["cohort_quarter"] >= "2025-Q2")]["did_effect_pp"]
    sig = funnel["step3_significance"].set_index(["segment", "cohort_quarter"])
    t1 = pql["tier_lift"].set_index("pql_tier").loc["Tier 1"]
    pods = cap["pod_capacity"]
    return dict(
        # A break would be reported as a treated-segment alert outside a shared dip, backed by a large gap.
        false_break=bool((treated_alerts - shared) or (post <= -12).any()),
        false_significant=any(two_sided_p(sig.loc[(seg, "2025-Q2"), "z_score"]) < 1e-6 for seg in TREATED),
        false_leak=bool(t1["unassigned_share"] >= 0.5),
        pods_flagged=int(pods["pod_status"].isin(["STARVED", "OVER_ALLOCATED"]).sum()),
        pods_quota_met=int((pods["pod_status"] == "QUOTA_MET").sum()),
        did_lo=float(post.min()),
        did_hi=float(post.max()),
        dip=shared == {"2025-Q4"},
        api_rejected=findings_api(pql),
    )


def findings_api(pql: dict[str, pd.DataFrame]) -> bool:
    segs = pql["decoy_signal_check"].set_index("scope").drop(index="Pooled")
    return not bool(((segs["lift"] > 1) & (segs["z_score"] >= 2.58)).any())


def null_study(seeds: list[int] | range = range(1, 21)) -> pd.DataFrame:
    """One row per null company: false findings and how much the plan moves."""
    gen = _generator()
    for k, v in _null_patch(gen).items():
        setattr(gen, k, v)
    rows = []
    with tempfile.TemporaryDirectory() as tmp:
        for seed in seeds:
            db = gen.generate(Path(tmp) / f"null_{seed}.duckdb", seed=seed)
            con = duckdb.connect(str(db), read_only=True)
            try:
                row = dict(seed=seed, **null_findings(con))
                r = optimize(load_inputs(con), OptimizerSettings())
                row["reps_moved"] = int(r.moves["reps"].sum()) if not r.moves.empty else 0
                row["move_gain_pct"] = float(r.waterfall["arr_usd"].iloc[2] / r.baseline.arr * 100)
            finally:
                con.close()
            rows.append(row)
            db.unlink()
    return pd.DataFrame(rows)


# ---------------------------------------------------------------------------
# Random plan settings on the seed-42 company
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class PropertySummary:
    cases: int
    bridge_max_error: float  # dollars: the bridge steps against the total
    reconcile_max_error: float  # dollars: pod ARR plus self-serve ARR against the total
    headcount_violations: int
    sla_violations: int
    floor_violations: int
    routing_supply_violations: int
    negative_steps: int  # moves or routing taking ARR away, which a relaxation cannot do
    rule_wins: int  # cases where a simple rule beat the optimizer
    no_gap_routing: int  # cases with no conversion gap that still routed leads


def random_settings(rng: np.random.Generator, inputs: OptimizerInputs) -> tuple[OptimizerInputs, OptimizerSettings]:
    s = OptimizerSettings(
        total_ae_headcount=inputs.current_headcount + int(rng.integers(0, 6)),
        max_opps_per_rep=int(rng.integers(12, 36)),
        pql_capture=float(rng.uniform(0.0, 1.0)),
        floor_pct=float(rng.uniform(0.3, 0.9)),
        transfer_ramp=float(rng.uniform(0.2, 1.0)),
        ramping_factor=float(rng.uniform(0.2, 1.0)),
        whitespace_qual_rate=float(rng.uniform(0.05, 0.4)),
        overflow_degrade=float(rng.uniform(0.1, 0.9)),
    )
    ss = float(rng.uniform(0.1, 0.5))
    ae = float(rng.uniform(0.05, 0.9))
    return replace(inputs, tier1_ae_conversion=ae, tier1_self_serve_conversion=ss), s


def property_checks(inputs: OptimizerInputs, n: int = 100, seed: int = 11, with_rules: bool = True) -> PropertySummary:
    rng = np.random.default_rng(seed)
    bridge = reconcile = 0.0
    counts = dict.fromkeys(("head", "sla", "floor", "supply", "neg", "rules", "nogap"), 0)
    for _ in range(n):
        inp, s = random_settings(rng, inputs)
        r = optimize(inp, s)
        w = r.waterfall.set_index("step")["arr_usd"]
        steps = w.iloc[1:4].sum()
        bridge = max(bridge, abs(w.iloc[0] + steps - w.iloc[4]))
        for sc in (r.baseline, r.optimized):
            # Pod ARR from the solver's own values, before the pod table rounds it to dollars.
            c = sc.components
            pods_arr = (c["value"] * (c["wo"] + c["ws"]) + sc.overflow_degrade * c["value"] * c["ov"]).sum()
            pods_arr += sc.ae_value * c["rt"].sum()
            self_serve = sc.ss_value * (sc.routable_total - sum(sc.routed_by_region.values()))
            reconcile = max(reconcile, abs(pods_arr + self_serve - sc.arr))
        pods = r.optimized.pods
        counts["head"] += int(pods["headcount"].sum() != s.total_ae_headcount)
        in_sla = pods["open_opps_worked"] + pods["whitespace_opps_sourced"] + pods["pql_opps_routed"]
        counts["sla"] += int(((in_sla - pods["sla_cap_per_rep"] * pods["effective_fte"]) > 0.6).any())
        counts["sla"] += int((pods["overflow_opps"] > 0).any())
        n_now = inp.pods["headcount"].to_numpy()
        floor = np.minimum(np.maximum(np.ceil(s.floor_pct * n_now), s.min_pod_headcount), n_now)
        counts["floor"] += int((pods["headcount"].to_numpy() < floor).any())
        for g, supply in r.routable_pql_by_region.items():
            counts["supply"] += int(r.optimized.routed_by_region.get(g, 0.0) > s.pql_capture * supply + 1e-6)
        counts["neg"] += int(w.iloc[2] < -50 or w.iloc[3] < -50)  # $1 tie-break penalties per move
        if (
            inp.tier1_ae_conversion * inp.tier1_ae_median_acv
            <= inp.tier1_self_serve_conversion * inp.tier1_self_serve_median_acv
        ):
            counts["nogap"] += int(r.pql_routed > 1e-6 and w.iloc[3] > 1)
        if with_rules:
            lifts = compare(inp, s)
            counts["rules"] += int(max(lifts["coverage_rule"], lifts["arr_per_rep_greedy"]) > lifts["optimizer"] + 1e-9)
    return PropertySummary(
        cases=n,
        bridge_max_error=float(bridge),
        reconcile_max_error=float(reconcile),
        headcount_violations=counts["head"],
        sla_violations=counts["sla"],
        floor_violations=counts["floor"],
        routing_supply_violations=counts["supply"],
        negative_steps=counts["neg"],
        rule_wins=counts["rules"],
        no_gap_routing=counts["nogap"],
    )


# ---------------------------------------------------------------------------
# The range across Monte Carlo seeds
# ---------------------------------------------------------------------------


def range_stability(
    inputs: OptimizerInputs, settings: OptimizerSettings | None = None, seeds: range = range(1, 21)
) -> dict:
    s = settings or OptimizerSettings()
    result = optimize(inputs, s)
    q1 = [phased_plan(inputs, s, result, seed=k).iloc[0] for k in seeds]
    p10 = [float(r["incremental_p10"]) for r in q1]
    p90 = [float(r["incremental_p90"]) for r in q1]
    share = [float(r["share_positive"]) for r in q1]
    return dict(
        seeds=len(q1),
        p10_lo=min(p10),
        p10_hi=max(p10),
        p90_lo=min(p90),
        p90_hi=max(p90),
        share_lo=min(share),
        share_hi=max(share),
    )


def main() -> None:
    from model import DB_PATH
    from model.capacity_optimizer import load_inputs_from_path
    from model.evidence import NULL_CSV, STUDY_CSV

    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--seeds", type=int, default=40, help="company seeds (1 to 20 design, 21 to 40 held out)")
    parser.add_argument("--null-seeds", type=int, default=20, help="null companies with nothing planted")
    parser.add_argument("--cases", type=int, default=100, help="random settings for the property checks")
    parser.add_argument("--write", action="store_true", help="rewrite the CSV files in docs/evidence")
    args = parser.parse_args()
    pd.set_option("display.width", 200)
    study = company_study(range(1, args.seeds + 1))
    study.insert(1, "set", np.where(study["seed"] <= 20, "design", "holdout"))
    print(study.groupby("set")[["activation", "dip", "api_rejected", "leads", "territory", "beats_rules"]].sum())
    nulls = null_study(range(1, args.null_seeds + 1))
    print(nulls[["false_break", "false_significant", "false_leak", "pods_flagged", "reps_moved"]].sum())
    if args.write:
        study.round(4).to_csv(STUDY_CSV, index=False)
        nulls.round(4).to_csv(NULL_CSV, index=False)
    inputs = load_inputs_from_path(DB_PATH)
    print(property_checks(inputs, n=args.cases))
    print(range_stability(inputs))


if __name__ == "__main__":
    main()
