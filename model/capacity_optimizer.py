"""Prescriptive AE capacity model: reallocate headcount and route Tier 1 PQLs.

The diagnostic SQL layer measures each territory pod's win rate, won ACV,
open pipeline, whitespace and the queue of unassigned Tier 1 AI PQLs. This
module turns those measurements into a mixed-integer program solved with
``scipy.optimize.milp`` and answers one question: given a fixed AE headcount
budget, where should reps sit and how many Tier 1 PQLs should be routed to
maximize projected Closed-Won ARR this quarter?

Formulation (one quarter, pods p, regions g)
--------------------------------------------
Decision variables
    in_p, out_p  >= 0, integer     reps moved into / out of pod p
    wo_p         >= 0              open opps worked within the SLA cap
    ws_p         >= 0              whitespace opps sourced within the SLA cap
    ov_p         >= 0              open opps worked beyond the SLA cap
    rt_p         >= 0              Tier 1 PQLs routed to AI_Native pod p

Effective capacity
    FTE_p = ramped_p + r_cur * ramping_p - out_p + r_new * in_p
    Reps moved or hired carry a transfer ramp factor r_new (default 0.6).

Constraints
    SLA cap            wo_p + ws_p + rt_p          <= cap_p * FTE_p
    Saturation band    ov_p                        <= band * cap_p * FTE_p
    Open demand        wo_p + ov_p                 <= open_opps_p
    Whitespace         ws_p                        <= whitespace_p * qual_rate * 0.5
    PQL supply         sum_{p in AI, g} rt_p       <= capture * routable_g
    Headcount          sum_p (in_p - out_p)        =  budget - current_total
    Coverage floor     n_p + in_p - out_p          >= ceil(floor_pct * n_p)
    Movable reps       out_p                       <= ramped_p
    Quota ceiling      bookings_p                  <= attainment_cap * quota_p(x)

Objective (projected Closed-Won ARR)
    sum_p v_p * (wo_p + ws_p) + degrade * v_p * ov_p
  + sum_g [ss * routable_g + (ae - ss) * rt_g]
    where v_p = win_rate_p * median_won_acv_p, and ae / ss are expected ARR
    per Tier 1 account when AE-owned / left in self-serve nurture
    (conversion rate x median won ACV, from 02_pql_scoring.sql).

Diminishing returns: opps carried beyond the SLA cap close at
``degrade * win_rate`` (default 0.5) and anything beyond the saturation band
ages out with zero value. The current state is scored descriptively (open
book first, overflow at the degraded rate, whitespace only with spare SLA
capacity, no PQL routing), because that is how pods operate today. The
optimized plan is solved with the SLA as a hard cap (ov_p = 0).
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd
from scipy.optimize import Bounds, LinearConstraint, milp

from model import run_sql_file

VAR_BLOCKS = ("in", "out", "wo", "ws", "ov", "rt")


@dataclass
class OptimizerInputs:
    """Pod economics and PQL routing economics, as measured by the SQL layer."""

    pods: pd.DataFrame
    routable_pql_by_region: dict[str, float]
    tier1_ae_conversion: float
    tier1_self_serve_conversion: float
    tier1_ae_median_acv: float
    tier1_self_serve_median_acv: float

    @property
    def current_headcount(self) -> int:
        return int(self.pods["headcount"].sum())


@dataclass
class OptimizerSettings:
    total_ae_headcount: int | None = None  # None keeps the current total
    max_opps_per_rep: int = 25  # SLA ceiling per rep
    pql_capture: float = 0.60  # share of routable Tier 1 PQLs ops can route
    floor_pct: float = 0.60  # minimum share of current pod headcount kept
    min_pod_headcount: int = 2
    transfer_ramp: float = 0.60  # productivity of moved / new reps this quarter
    ramping_factor: float = 0.50  # productivity of reps already ramping
    whitespace_qual_rate: float = 0.20  # whitespace accounts that qualify into opps
    overflow_band: float = 1.0  # load beyond SLA, as a multiple of SLA capacity
    overflow_degrade: float = 0.50  # win-rate multiplier on overflow load
    attainment_cap: float = 1.50  # bookings ceiling as a multiple of quota


@dataclass
class ScenarioResult:
    name: str
    arr: float
    pods: pd.DataFrame
    routed_by_region: dict[str, float]
    status: str
    components: dict[str, np.ndarray] = field(default_factory=dict)
    ae_value: float = 0.0
    ss_value: float = 0.0
    routable_total: float = 0.0
    overflow_degrade: float = 0.5


@dataclass
class OptimizationResult:
    settings: OptimizerSettings
    baseline: ScenarioResult
    optimized: ScenarioResult
    waterfall: pd.DataFrame
    pod_plan: pd.DataFrame
    moves: pd.DataFrame
    rep_utilization: pd.DataFrame = field(default_factory=pd.DataFrame)
    routable_pql_by_region: dict[str, float] = field(default_factory=dict)

    @property
    def incremental_arr(self) -> float:
        return self.optimized.arr - self.baseline.arr

    @property
    def pql_routed(self) -> float:
        return float(sum(self.optimized.routed_by_region.values()))

    @property
    def pql_routing_pct(self) -> float:
        """Routed Tier 1 PQLs as a share of the routable queue."""
        total = sum(self.routable_pql_by_region.values())
        return self.pql_routed / total if total else 0.0


# ---------------------------------------------------------------------------
# Inputs
# ---------------------------------------------------------------------------


def load_inputs(con: duckdb.DuckDBPyConnection) -> OptimizerInputs:
    """Run the PQL and capacity SQL and assemble optimizer inputs."""
    pql = run_sql_file(con, "02_pql_scoring.sql")
    cap = run_sql_file(con, "03_rep_capacity_model.sql")

    split = pql["tier1_routing_split"].set_index("ownership")
    owned = split.loc["AE-owned"]
    nurture = split.loc["Unassigned (self-serve nurture)"]
    routable = pql["unassigned_tier1_by_region"].set_index("region")["routable_last_180d"]

    pods = cap["pod_capacity"].copy()
    pods = pods.sort_values(["segment_focus", "region"]).reset_index(drop=True)
    return OptimizerInputs(
        pods=pods,
        routable_pql_by_region={k: float(v) for k, v in routable.items()},
        tier1_ae_conversion=float(owned["conversion_rate"]),
        tier1_self_serve_conversion=float(nurture["conversion_rate"]),
        tier1_ae_median_acv=float(owned["median_acv_usd"]),
        tier1_self_serve_median_acv=float(nurture["median_acv_usd"]),
    )


def load_inputs_from_path(db_path: str | Path) -> OptimizerInputs:
    con = duckdb.connect(str(db_path), read_only=True)
    try:
        return load_inputs(con)
    finally:
        con.close()


# ---------------------------------------------------------------------------
# Model
# ---------------------------------------------------------------------------


def _pod_arrays(inputs: OptimizerInputs, s: OptimizerSettings) -> dict[str, np.ndarray]:
    p = inputs.pods
    n = p["headcount"].to_numpy(float)
    ramped = p["ramped_headcount"].to_numpy(float)
    ramping = p["ramping_headcount"].to_numpy(float)
    cap = np.minimum(p["rated_capacity_per_rep"].to_numpy(float), float(s.max_opps_per_rep))
    value = p["win_rate_ttm"].to_numpy(float) * p["median_won_acv_usd"].to_numpy(float)
    floor = np.maximum(np.ceil(s.floor_pct * n), s.min_pod_headcount)
    floor = np.minimum(floor, n)
    return dict(
        n=n,
        ramped=ramped,
        eff=ramped + s.ramping_factor * ramping,
        cap=cap,
        value=value,
        open=p["open_opps"].to_numpy(float),
        whitespace=p["whitespace_accounts"].to_numpy(float) * s.whitespace_qual_rate * 0.5,
        quota_per_rep=(p["quarterly_quota_usd"] / p["headcount"]).to_numpy(float),
        quota=p["quarterly_quota_usd"].to_numpy(float),
        floor=floor,
        is_ai=(p["segment_focus"] == "AI_Native").to_numpy(),
        region=p["region"].to_numpy(),
    )


def solve_scenario(
    inputs: OptimizerInputs,
    settings: OptimizerSettings,
    *,
    name: str,
    reallocate: bool,
    route_pql: bool,
    enforce_sla: bool,
    descriptive: bool = False,
    fixed_moves: tuple[np.ndarray, np.ndarray] | None = None,
    extra_hire_pod: int | None = None,
) -> ScenarioResult:
    """Solve one scenario of the capacity MILP and return its pod-level plan.

    fixed_moves pins (in, out) per pod, used to re-score a chosen plan under
    later-quarter ramp factors. extra_hire_pod adds one AE to the budget and
    forces it into that pod, used for marginal (shadow) values.
    """
    s = settings
    a = _pod_arrays(inputs, s)
    P = len(a["n"])
    nv = len(VAR_BLOCKS) * P
    idx = {b: np.arange(i * P, (i + 1) * P) for i, b in enumerate(VAR_BLOCKS)}
    budget = inputs.current_headcount if s.total_ae_headcount is None else int(s.total_ae_headcount)
    if extra_hire_pod is not None:
        budget += 1
    if fixed_moves is not None:
        budget = inputs.current_headcount + int(np.sum(fixed_moves[0]) - np.sum(fixed_moves[1]))

    ae_value = inputs.tier1_ae_conversion * inputs.tier1_ae_median_acv
    ss_value = inputs.tier1_self_serve_conversion * inputs.tier1_self_serve_median_acv
    route_gain = max(ae_value - ss_value, 0.0)
    move_penalty = 1.0  # one dollar per move: breaks ties toward fewer moves

    # Objective (milp minimizes, so negate ARR).
    c = np.zeros(nv)
    c[idx["wo"]] = -a["value"]
    c[idx["ws"]] = -a["value"]
    c[idx["ov"]] = -s.overflow_degrade * a["value"]
    c[idx["rt"]] = -route_gain
    c[idx["in"]] = move_penalty
    c[idx["out"]] = move_penalty

    rows, lo, hi = [], [], []

    def add(coeffs: dict[int, float], lb: float, ub: float) -> None:
        r = np.zeros(nv)
        for k, v in coeffs.items():
            r[k] += v
        rows.append(r)
        lo.append(lb)
        hi.append(ub)

    for p in range(P):
        i_in, i_out = idx["in"][p], idx["out"][p]
        i_wo, i_ws, i_ov, i_rt = idx["wo"][p], idx["ws"][p], idx["ov"][p], idx["rt"][p]
        cap = a["cap"][p]
        # SLA cap on in-SLA load.
        add({i_wo: 1, i_ws: 1, i_rt: 1, i_out: cap, i_in: -cap * s.transfer_ramp}, -np.inf, cap * a["eff"][p])
        # Saturation band beyond SLA.
        band = s.overflow_band * cap
        add({i_ov: 1, i_out: band, i_in: -band * s.transfer_ramp}, -np.inf, band * a["eff"][p])
        # Open pipeline is finite.
        add({i_wo: 1, i_ov: 1}, -np.inf, a["open"][p])
        # Coverage floor.
        add({i_in: 1, i_out: -1}, a["floor"][p] - a["n"][p], np.inf)
        # Quota ceiling on bookings, including routed PQLs at the AE close rate.
        qc = s.attainment_cap * a["quota_per_rep"][p]
        add(
            {
                i_wo: a["value"][p],
                i_ws: a["value"][p],
                i_ov: s.overflow_degrade * a["value"][p],
                i_rt: ae_value,
                i_in: -qc,
                i_out: qc,
            },
            -np.inf,
            s.attainment_cap * a["quota"][p],
        )

    # PQL supply per region, routed only to AI_Native pods in that region.
    routable = inputs.routable_pql_by_region
    for g, supply in routable.items():
        members = [idx["rt"][p] for p in range(P) if a["is_ai"][p] and a["region"][p] == g]
        if members:
            add({k: 1 for k in members}, -np.inf, s.pql_capture * supply)

    # Headcount conservation: reallocation scenarios land exactly on the
    # budget; current-state scenarios keep today's roster.
    net_change = budget - inputs.current_headcount if reallocate else 0
    add({**{k: 1 for k in idx["in"]}, **{k: -1 for k in idx["out"]}}, net_change, net_change)

    lb = np.zeros(nv)
    ub = np.full(nv, np.inf)
    ub[idx["out"]] = a["ramped"]
    ub[idx["ws"]] = a["whitespace"]
    ub[idx["rt"]] = np.where(a["is_ai"], np.inf, 0.0)
    ub[idx["in"]] = max(budget, 1)
    if not reallocate:
        ub[idx["in"]] = 0
        ub[idx["out"]] = 0
    if not route_pql:
        ub[idx["rt"]] = 0
    if enforce_sla:
        ub[idx["ov"]] = 0
    if extra_hire_pod is not None:
        lb[idx["in"][extra_hire_pod]] = 1
    if fixed_moves is not None:
        for block, vals in (("in", fixed_moves[0]), ("out", fixed_moves[1])):
            lb[idx[block]] = vals
            ub[idx[block]] = vals
    if descriptive:
        # The current state is scored by fixed rules: reps work their open book
        # first, carry the excess beyond SLA at a degraded rate and source
        # whitespace only with spare SLA capacity.
        sla_cap = a["cap"] * a["eff"]
        wo = np.minimum(a["open"], sla_cap)
        ov = np.minimum(a["open"] - wo, s.overflow_band * sla_cap)
        ws = np.minimum(a["whitespace"], np.maximum(sla_cap - wo, 0))
        for block, vals in (("wo", wo), ("ov", ov), ("ws", ws)):
            lb[idx[block]] = vals
            ub[idx[block]] = vals

    integrality = np.zeros(nv)
    integrality[idx["in"]] = 1
    integrality[idx["out"]] = 1

    res = milp(
        c,
        constraints=LinearConstraint(np.vstack(rows), lo, hi),
        bounds=Bounds(lb, ub),
        integrality=integrality,
        options={"disp": False, "time_limit": 30},
    )
    if res.x is None:
        raise RuntimeError(f"{name}: optimizer found no feasible plan ({res.message})")

    x = res.x
    get = {b: x[idx[b]] for b in VAR_BLOCKS}
    moved_in = np.round(get["in"]).astype(int)
    moved_out = np.round(get["out"]).astype(int)
    headcount = (a["n"] + moved_in - moved_out).astype(int)
    fte = a["eff"] - moved_out + s.transfer_ramp * moved_in
    load = get["wo"] + get["ws"] + get["rt"] + get["ov"]
    sla_capacity = a["cap"] * fte
    pod_arr = a["value"] * (get["wo"] + get["ws"]) + s.overflow_degrade * a["value"] * get["ov"] + ae_value * get["rt"]

    routed = {g: 0.0 for g in routable}
    for p in range(P):
        if a["is_ai"][p] and a["region"][p] in routed:
            routed[a["region"][p]] += float(get["rt"][p])
    self_serve_arr = sum(ss_value * (supply - routed[g]) for g, supply in routable.items())

    pods = pd.DataFrame(
        dict(
            pod=inputs.pods["pod"],
            segment_focus=inputs.pods["segment_focus"],
            region=inputs.pods["region"],
            headcount=headcount,
            moved_in=moved_in,
            moved_out=moved_out,
            effective_fte=np.round(fte, 2),
            sla_cap_per_rep=a["cap"],
            open_opps_worked=np.round(get["wo"], 1),
            whitespace_opps_sourced=np.round(get["ws"], 1),
            pql_opps_routed=np.round(get["rt"], 1),
            overflow_opps=np.round(get["ov"], 1),
            total_load=np.round(load, 1),
            opps_per_rep=np.round(load / np.maximum(headcount, 1), 1),
            utilization_pct=np.round(load / np.maximum(sla_capacity, 1e-9), 4),
            projected_arr=np.round(pod_arr, 0),
        )
    )
    return ScenarioResult(
        name=name,
        arr=float(pod_arr.sum() + self_serve_arr),
        pods=pods,
        routed_by_region=routed,
        status=res.message,
        components={
            "value": a["value"],
            "wo": get["wo"],
            "ws": get["ws"],
            "ov": get["ov"],
            "rt": get["rt"],
            "in": moved_in,
            "out": moved_out,
        },
        ae_value=ae_value,
        ss_value=ss_value,
        routable_total=float(sum(routable.values())),
        overflow_degrade=s.overflow_degrade,
    )


def _move_list(pod_plan: pd.DataFrame) -> pd.DataFrame:
    """Pair outflows with inflows greedily, largest first, into a move table."""
    donors = [[r.pod, int(r.shift)] for r in pod_plan.itertuples() if r.shift < 0]
    takers = [[r.pod, int(r.shift)] for r in pod_plan.itertuples() if r.shift > 0]
    donors = [[p, -k] for p, k in sorted(donors, key=lambda d: d[1])]
    takers.sort(key=lambda t: -t[1])
    moves = []
    di = 0
    for pod, need in takers:
        while need > 0:
            if di < len(donors):
                take = min(need, donors[di][1])
                moves.append(dict(from_pod=donors[di][0], to_pod=pod, reps=take))
                donors[di][1] -= take
                need -= take
                if donors[di][1] == 0:
                    di += 1
            else:
                moves.append(dict(from_pod="New hire", to_pod=pod, reps=need))
                need = 0
    for pod, left in donors[di:]:
        if left > 0:
            moves.append(dict(from_pod=pod, to_pod="Headcount reduction", reps=left))
    return pd.DataFrame(moves, columns=["from_pod", "to_pod", "reps"])


def today_settings(inputs: OptimizerInputs, settings: OptimizerSettings) -> OptimizerSettings:
    """Settings for scoring today's allocation. Reps work today at their rated capacity, so a new
    deal-cap policy changes the plan, never the baseline it is measured against."""
    rated = int(np.ceil(inputs.pods["rated_capacity_per_rep"].max()))
    return replace(settings, max_opps_per_rep=max(settings.max_opps_per_rep, rated))


def optimize(inputs: OptimizerInputs, settings: OptimizerSettings | None = None) -> OptimizationResult:
    """Score the current state, then solve the optimal plan and an ARR bridge.

    Bridge steps run as nested solves, so each step's ARR delta is exact:
      current state -> enforce SLA -> reallocate headcount -> route Tier 1 PQLs
    """
    s = settings or OptimizerSettings()
    baseline = solve_scenario(
        inputs,
        today_settings(inputs, s),
        name="Current state",
        reallocate=False,
        route_pql=False,
        enforce_sla=False,
        descriptive=True,
    )
    sla_only = solve_scenario(inputs, s, name="SLA enforced", reallocate=False, route_pql=False, enforce_sla=True)
    realloc = solve_scenario(inputs, s, name="Reallocated", reallocate=True, route_pql=False, enforce_sla=True)
    optimized = solve_scenario(inputs, s, name="Optimized", reallocate=True, route_pql=True, enforce_sla=True)

    waterfall = pd.DataFrame(
        [
            dict(step="Current state ARR", measure="absolute", arr_usd=baseline.arr),
            dict(step="Enforce SLA cap", measure="relative", arr_usd=sla_only.arr - baseline.arr),
            dict(step="Reallocate AE headcount", measure="relative", arr_usd=realloc.arr - sla_only.arr),
            dict(step="Route Tier 1 PQLs", measure="relative", arr_usd=optimized.arr - realloc.arr),
            dict(step="Optimized ARR", measure="total", arr_usd=optimized.arr),
        ]
    )

    b, o = baseline.pods, optimized.pods
    pod_plan = pd.DataFrame(
        dict(
            pod=b["pod"],
            segment_focus=b["segment_focus"],
            region=b["region"],
            current_headcount=b["headcount"],
            optimal_headcount=o["headcount"],
            shift=o["headcount"] - b["headcount"],
            current_opps_per_rep=b["opps_per_rep"],
            optimal_opps_per_rep=o["opps_per_rep"],
            current_utilization_pct=b["utilization_pct"],
            optimal_utilization_pct=o["utilization_pct"],
            pql_opps_routed=o["pql_opps_routed"],
            current_arr=b["projected_arr"],
            optimal_arr=o["projected_arr"],
            arr_change=o["projected_arr"] - b["projected_arr"],
        )
    )
    pod_plan = pod_plan.merge(inputs.pods[["pod", "pipeline_coverage", "pod_status"]], on="pod", how="left")

    reps_util = _rep_utilization(inputs, pod_plan)
    result = OptimizationResult(
        settings=s,
        baseline=baseline,
        optimized=optimized,
        waterfall=waterfall,
        pod_plan=pod_plan,
        moves=_move_list(pod_plan),
        rep_utilization=reps_util,
        routable_pql_by_region=dict(inputs.routable_pql_by_region),
    )
    return result


def _rep_utilization(inputs: OptimizerInputs, pod_plan: pd.DataFrame) -> pd.DataFrame:
    """Per-rep utilization: pod load spread evenly across the pod's reps."""
    rows = []
    for r in pod_plan.itertuples():
        for i in range(int(r.optimal_headcount)):
            rows.append(
                dict(
                    pod=r.pod,
                    seat=f"{r.pod} #{i + 1:02d}",
                    status="Existing" if i < r.current_headcount else "Moved in / hired",
                    current_utilization_pct=r.current_utilization_pct if i < r.current_headcount else None,
                    optimal_utilization_pct=r.optimal_utilization_pct,
                )
            )
    return pd.DataFrame(rows)


def run(db_path: str | Path | None = None, **overrides: float | int | None) -> OptimizationResult:
    """Convenience entry point: load inputs from DuckDB and optimize."""
    from model import DB_PATH

    inputs = load_inputs_from_path(db_path or DB_PATH)
    return optimize(inputs, OptimizerSettings(**overrides))


if __name__ == "__main__":
    pd.set_option("display.width", 200)
    pd.set_option("display.max_columns", 20)
    out = run()
    print(out.waterfall.to_string(index=False))
    print()
    print(
        out.pod_plan[
            [
                "pod",
                "current_headcount",
                "optimal_headcount",
                "shift",
                "current_utilization_pct",
                "optimal_utilization_pct",
                "arr_change",
            ]
        ].to_string(index=False)
    )
    print()
    print(out.moves.to_string(index=False))
    print(f"\nIncremental ARR: ${out.incremental_arr:,.0f}   PQL routing: {out.pql_routing_pct:.1%}")
