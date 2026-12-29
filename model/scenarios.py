"""Decision support around the capacity optimizer.

- ``shadow_prices``: marginal ARR of one more AE in each pod.
- ``sensitivity``: tornado inputs, incremental ARR under low / high assumptions.
- ``phased_plan``: the chosen plan re-scored over three quarters as moved
  reps ramp, with a Monte Carlo P10-P90 range on win rate, ACV and PQL
  conversion.
- ``MODEL_LIMITATIONS``: what the model leaves out.
"""

from __future__ import annotations

from dataclasses import replace

import numpy as np
import pandas as pd

from model.capacity_optimizer import (
    OptimizationResult,
    OptimizerInputs,
    OptimizerSettings,
    ScenarioResult,
    optimize,
    solve_scenario,
    today_settings,
)

# Productivity of moved or newly hired reps by quarter after the move, plus
# reps already ramping at the snapshot.
TRANSFER_RAMP_CURVE: tuple[float, ...] = (0.60, 0.85, 1.00)
RAMPING_CURVE: tuple[float, ...] = (0.50, 0.80, 1.00)

MODEL_LIMITATIONS: tuple[str, ...] = (
    "Pipeline: each quarter is scored on the current open book, untouched accounts and lead queue. New reps don’t "
    "create pipeline beyond opening deals in untouched accounts.",
    "Individual reps: a moved rep is assumed to reach the new pod’s average win rate (trailing 365 days) once ramped. "
    "If the reps who move are below average, the gain is overstated.",
    "Cost of moves: recruiting cost, territory carve-up, account continuity and attrition risk from reassignment are "
    "outside the objective.",
    "Overloaded reps: today, work past a pod’s rated capacity is valued at half the pod win rate. The plan drops work "
    "past the deal cap. The data doesn’t show the real curve, so the sensitivity analysis varies the rate.",
    "Routing selection: the gap between rep-owned and self-serve Tier 1 leads may partly reflect which accounts reps "
    "chose. A routing holdout would settle it.",
    "Later quarters: hiring sequence, pipeline seasonality and quota resets are handled by re-scoring the chosen plan. "
    "Nothing is optimized across quarters.",
)


# ---------------------------------------------------------------------------
# Shadow prices
# ---------------------------------------------------------------------------


def shadow_prices(inputs: OptimizerInputs, settings: OptimizerSettings, result: OptimizationResult) -> pd.DataFrame:
    """ARR gained this quarter by adding one AE (at transfer ramp) to each pod,
    with every other decision re-optimized. Marginal value at the optimum."""
    rows = []
    for p, pod in enumerate(inputs.pods["pod"]):
        plus_one = solve_scenario(
            inputs,
            settings,
            name=f"+1 {pod}",
            reallocate=True,
            route_pql=True,
            enforce_sla=True,
            extra_hire_pod=p,
        )
        rows.append(dict(pod=pod, marginal_arr_this_qtr=plus_one.arr - result.optimized.arr))
    out = pd.DataFrame(rows)
    out["marginal_arr_ramped"] = out["marginal_arr_this_qtr"] / settings.transfer_ramp
    return out.sort_values("marginal_arr_this_qtr", ascending=False).reset_index(drop=True)


# ---------------------------------------------------------------------------
# Sensitivity
# ---------------------------------------------------------------------------


def _scale_inputs(
    inputs: OptimizerInputs, win: float = 1.0, acv: float = 1.0, pql_conv: float = 1.0
) -> OptimizerInputs:
    pods = inputs.pods.copy()
    pods["win_rate_ttm"] = (pods["win_rate_ttm"] * win).clip(upper=0.95)
    pods["median_won_acv_usd"] = pods["median_won_acv_usd"] * acv
    return replace(
        inputs,
        pods=pods,
        tier1_ae_conversion=min(inputs.tier1_ae_conversion * pql_conv, 0.95),
        tier1_ae_median_acv=inputs.tier1_ae_median_acv * acv,
        tier1_self_serve_median_acv=inputs.tier1_self_serve_median_acv * acv,
    )


def sensitivity(inputs: OptimizerInputs, settings: OptimizerSettings) -> pd.DataFrame:
    """Incremental ARR (optimized minus current state) under low and high cases
    for each assumption, holding the rest at their base values."""
    base = optimize(inputs, settings).incremental_arr
    cases = [
        ("Pod win rates", "-20%", "+20%", lambda lo: _scale_inputs(inputs, win=0.8 if lo else 1.2), None),
        ("Won ACV", "-20%", "+20%", lambda lo: _scale_inputs(inputs, acv=0.8 if lo else 1.2), None),
        (
            "AE-owned Tier 1 conversion",
            "-20%",
            "+20%",
            lambda lo: _scale_inputs(inputs, pql_conv=0.8 if lo else 1.2),
            None,
        ),
        (
            "Transfer ramp (qtr 1 productivity)",
            "40%",
            "80%",
            None,
            lambda lo: replace(settings, transfer_ramp=0.4 if lo else 0.8),
        ),
        (
            "Overflow win-rate decay",
            "30% of base",
            "70% of base",
            None,
            lambda lo: replace(settings, overflow_degrade=0.3 if lo else 0.7),
        ),
        (
            "Whitespace qualification rate",
            "10%",
            "30%",
            None,
            lambda lo: replace(settings, whitespace_qual_rate=0.1 if lo else 0.3),
        ),
    ]
    rows = []
    for label, lo_lbl, hi_lbl, inp_fn, set_fn in cases:
        vals = {}
        for lo in (True, False):
            i = inp_fn(lo) if inp_fn else inputs
            s = set_fn(lo) if set_fn else settings
            vals[lo] = optimize(i, s).incremental_arr
        rows.append(
            dict(
                assumption=label,
                low_case=lo_lbl,
                high_case=hi_lbl,
                incremental_low=vals[True],
                incremental_high=vals[False],
                base=base,
            )
        )
    out = pd.DataFrame(rows)
    out["swing"] = (out["incremental_high"] - out["incremental_low"]).abs()
    return out.sort_values("swing", ascending=True).reset_index(drop=True)


# ---------------------------------------------------------------------------
# Time-phased plan
# ---------------------------------------------------------------------------


def _scenario_arr_draws(
    sc: ScenarioResult, win_mult: np.ndarray, acv_mult: np.ndarray, conv_mult: np.ndarray
) -> np.ndarray:
    """ARR for each draw with the scenario's loads held fixed."""
    c = sc.components
    pod_value = c["value"][None, :] * win_mult * acv_mult  # (draws, pods)
    worked = (c["wo"] + c["ws"] + sc.overflow_degrade * c["ov"])[None, :]
    acv_common = acv_mult.mean(axis=1)
    routed = c["rt"].sum()
    pql = (sc.ae_value * conv_mult * routed + sc.ss_value * (sc.routable_total - routed)) * acv_common
    return (pod_value * worked).sum(axis=1) + pql


def phased_plan(
    inputs: OptimizerInputs,
    settings: OptimizerSettings,
    result: OptimizationResult,
    n_draws: int = 2000,
    seed: int = 7,
) -> pd.DataFrame:
    """Re-score current state and the chosen plan for three quarters.

    Moves are fixed at the optimized plan. Moved reps start at settings.transfer_ramp, then follow
    TRANSFER_RAMP_CURVE. Reps already ramping follow RAMPING_CURVE. Routing
    and work allocation are re-solved each quarter. The range comes from
    joint draws of pod win rate (sd 10%), pod ACV (sd 8%) and AE-owned
    Tier 1 conversion (sd 12%), applied to both scenarios with common random
    numbers so the incremental range is not inflated.
    """
    rng = np.random.default_rng(seed)
    P = len(inputs.pods)
    moves = (result.optimized.components["in"], result.optimized.components["out"])
    win = np.exp(rng.normal(0, 0.10, (n_draws, P)))
    acv = np.exp(rng.normal(0, 0.08, (n_draws, P)))
    conv = np.exp(rng.normal(0, 0.12, n_draws))
    rows = []
    # Quarter 1 uses the ramp the plan was solved with, so the range follows the setting. Later quarters never
    # fall below it.
    transfer_curve = (settings.transfer_ramp, *(max(settings.transfer_ramp, t) for t in TRANSFER_RAMP_CURVE[1:]))
    for q, (t_ramp, r_ramp) in enumerate(zip(transfer_curve, RAMPING_CURVE, strict=True), start=1):
        s = replace(settings, transfer_ramp=t_ramp, ramping_factor=r_ramp)
        base = solve_scenario(
            inputs,
            today_settings(inputs, s),
            name=f"Q{q} current",
            reallocate=False,
            route_pql=False,
            enforce_sla=False,
            descriptive=True,
        )
        plan = solve_scenario(
            inputs, s, name=f"Q{q} plan", reallocate=True, route_pql=True, enforce_sla=True, fixed_moves=moves
        )
        b = _scenario_arr_draws(base, win, acv, conv)
        o = _scenario_arr_draws(plan, win, acv, conv)
        inc = o - b
        rows.append(
            dict(
                quarter=f"Q+{q}",
                transfer_ramp=t_ramp,
                current_arr=base.arr,
                plan_arr=plan.arr,
                incremental_arr=plan.arr - base.arr,
                incremental_p10=float(np.percentile(inc, 10)),
                incremental_p90=float(np.percentile(inc, 90)),
                share_positive=float((inc > 0).mean()),
                plan_p10=float(np.percentile(o, 10)),
                plan_p90=float(np.percentile(o, 90)),
            )
        )
    out = pd.DataFrame(rows)
    out["cumulative_incremental"] = out["incremental_arr"].cumsum()
    return out


# ---------------------------------------------------------------------------
# PQL routing policy
# ---------------------------------------------------------------------------


def pql_routing_capacity(result: OptimizationResult) -> float:
    """Opp slots left in AI_Native pods after open pipeline and whitespace,
    under the optimized plan. This is what a routing cutoff must fit inside."""
    pods = result.optimized.pods
    ai = pods[pods["segment_focus"] == "AI_Native"]
    sla_capacity = ai["sla_cap_per_rep"] * ai["effective_fte"]
    return float((sla_capacity - ai["open_opps_worked"] - ai["whitespace_opps_sourced"]).clip(lower=0).sum())


def choose_routing_cutoff(curve: pd.DataFrame, capacity: float, min_precision: float = 0.30) -> pd.Series:
    """Lowest score cutoff whose routable queue (unassigned, not converted,
    signed up in the trailing 180 days) fits AE capacity and whose precision
    clears the floor. Lower cutoffs raise recall; capacity and precision stop it."""
    ok = curve[(curve["unassigned_open_180d"] <= capacity) & (curve["precision"] >= min_precision)]
    if ok.empty:
        return curve.sort_values("score_cutoff", ascending=False).iloc[0]
    return ok.sort_values("score_cutoff").iloc[0]


def routing_fill(queue: pd.DataFrame, curve: pd.DataFrame, routed: float, window_days: int = 180) -> dict:
    """Fill the plan's routing slots from the top of the recent queue.

    The queue is ranked by score, then API growth. The plan routes ``routed`` leads, so the
    top ones in the window go to reps. Returns how many, the lowest score reached and the
    conversion of all scored leads at or above that score.
    """
    recent = queue[queue["days_since_signup"] <= window_days].sort_values("queue_rank")
    n = min(int(round(routed)), len(recent))
    if n == 0:
        return dict(routable=len(recent), routed=0, lowest_score=None, precision=None, top_precision=None)
    lowest = int(recent.iloc[n - 1]["pql_score"])
    at = curve[curve["score_cutoff"] <= lowest].sort_values("score_cutoff", ascending=False).iloc[0]
    top = curve.sort_values("score_cutoff", ascending=False).iloc[0]
    return dict(
        routable=len(recent),
        routed=n,
        lowest_score=lowest,
        precision=float(at["precision"]),
        top_precision=float(top["precision"]),
    )
