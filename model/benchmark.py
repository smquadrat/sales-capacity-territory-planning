"""The optimizer against simpler ways to place reps.

Each rule picks rep moves; every plan is then scored by the same model
(SLA caps, routing and work allocation re-solved), so the only difference is
how the moves were chosen. Lifts are percent change in projected quarterly
Closed-Won ARR over the current state.

- ``coverage_rule``: move one rep at a time from the territory with the most
  pipeline coverage to the one with the least. A common RevOps rule.
- ``arr_per_rep_greedy``: rank territories once by ARR per rep and move one
  rep at a time from the bottom to the top (the heuristic in ADR 0001).
- ``local_search``: after every move, try every one-rep move and keep the best.

Both rules stop when the model says the next move no longer adds ARR, which
is generous to them: a rule used without the model has no stopping signal.

Usage:
    python -m model.benchmark [--seed 7]
"""

from __future__ import annotations

import argparse
from dataclasses import replace

import numpy as np
import pandas as pd

from model.capacity_optimizer import OptimizerInputs, OptimizerSettings, optimize, solve_scenario


def _floors(inputs: OptimizerInputs, s: OptimizerSettings) -> np.ndarray:
    n = inputs.pods["headcount"].to_numpy()
    return np.maximum(s.min_pod_headcount, np.ceil(s.floor_pct * n)).astype(int)


def _plan_arr(inputs: OptimizerInputs, s: OptimizerSettings, ins: np.ndarray, outs: np.ndarray) -> float:
    sc = solve_scenario(
        inputs,
        s,
        name="rule",
        reallocate=True,
        route_pql=True,
        enforce_sla=True,
        fixed_moves=(ins.astype(float), outs.astype(float)),
    )
    return sc.arr


def _feasible(n: np.ndarray, floor: np.ndarray, ins: np.ndarray, outs: np.ndarray) -> bool:
    return bool(np.all(n + ins - outs >= floor) and not np.any((ins > 0) & (outs > 0)))


def _budget_delta(inputs: OptimizerInputs, s: OptimizerSettings) -> int:
    if s.total_ae_headcount is None:
        return 0
    return int(s.total_ae_headcount) - inputs.current_headcount


def _ranked_rule(inputs: OptimizerInputs, s: OptimizerSettings, value: np.ndarray) -> float:
    """Hire into (or cut from) the ends of a fixed ranking, then move reps
    from the lowest-ranked territory to the highest while ARR improves."""
    n = inputs.pods["headcount"].to_numpy()
    floor = _floors(inputs, s)
    P = len(n)
    low_first = list(np.argsort(value, kind="stable"))
    high_first = low_first[::-1]
    ins, outs = np.zeros(P), np.zeros(P)
    delta = _budget_delta(inputs, s)
    for _ in range(abs(delta)):
        if delta > 0:
            ins[high_first[0]] += 1
        else:
            p = next(p for p in low_first if _feasible(n, floor, ins, outs + np.eye(P)[p]))
            outs[p] += 1
    best = _plan_arr(inputs, s, ins, outs)
    while True:
        src = [p for p in low_first if ins[p] == 0 and _feasible(n, floor, ins, outs + np.eye(P)[p])]
        dst = [p for p in high_first if outs[p] == 0]
        if not src or not dst or src[0] == dst[0]:
            return best
        i2, o2 = ins.copy(), outs.copy()
        i2[dst[0]] += 1
        o2[src[0]] += 1
        arr = _plan_arr(inputs, s, i2, o2)
        if arr <= best + 1:
            return best
        ins, outs, best = i2, o2, arr


def coverage_rule(inputs: OptimizerInputs, s: OptimizerSettings) -> float:
    """Projected ARR when reps move from high- to low-coverage territories."""
    # A pod with no quota left has undefined coverage. The rule treats it as the most covered.
    coverage = inputs.pods["pipeline_coverage"].to_numpy(dtype=float)
    return _ranked_rule(inputs, s, -np.nan_to_num(coverage, nan=np.inf))


def arr_per_rep_greedy(inputs: OptimizerInputs, s: OptimizerSettings) -> float:
    """Projected ARR when reps move from low to high ARR-per-rep territories."""
    base = optimize(inputs, s).baseline.pods
    return _ranked_rule(inputs, s, (base["projected_arr"] / base["headcount"]).to_numpy())


def local_search(inputs: OptimizerInputs, s: OptimizerSettings) -> float:
    """Projected ARR from best-single-move search, re-ranked after every move."""
    n = inputs.pods["headcount"].to_numpy()
    floor = _floors(inputs, s)
    P = len(n)
    ins, outs = np.zeros(P), np.zeros(P)
    delta = _budget_delta(inputs, s)
    for _ in range(abs(delta)):
        options = []
        for p in range(P):
            i2, o2 = ins.copy(), outs.copy()
            (i2 if delta > 0 else o2)[p] += 1
            if _feasible(n, floor, i2, o2):
                options.append((_plan_arr(inputs, s, i2, o2), i2, o2))
        _, ins, outs = max(options, key=lambda t: t[0])
    best = _plan_arr(inputs, s, ins, outs)
    while True:
        step = None
        for a in range(P):
            for b in range(P):
                if a == b:
                    continue
                i2, o2 = ins.copy(), outs.copy()
                i2[b] += 1
                o2[a] += 1
                if not _feasible(n, floor, i2, o2):
                    continue
                arr = _plan_arr(inputs, s, i2, o2)
                if arr > best + 1 and (step is None or arr > step[0]):
                    step = (arr, i2, o2)
        if step is None:
            return best
        best, ins, outs = step


def compare(inputs: OptimizerInputs, s: OptimizerSettings, with_local_search: bool = False) -> dict[str, float]:
    """Percent ARR lift over the current state for the optimizer and each rule."""
    result = optimize(inputs, s)
    base = result.baseline.arr

    def lift(arr: float) -> float:
        return (arr / base - 1) * 100

    out = dict(
        optimizer=lift(result.optimized.arr),
        arr_per_rep_greedy=lift(arr_per_rep_greedy(inputs, s)),
        coverage_rule=lift(coverage_rule(inputs, s)),
    )
    if with_local_search:
        out["local_search"] = lift(local_search(inputs, s))
    return out


def benchmark_cases(
    inputs: OptimizerInputs, settings: OptimizerSettings | None = None
) -> list[tuple[str, OptimizerSettings]]:
    s = settings or OptimizerSettings()
    return [
        ("Default (moved reps at 60% this quarter)", s),
        ("Moved reps fully ramped", replace(s, transfer_ramp=1.0)),
        ("Moved reps at 40%", replace(s, transfer_ramp=0.4)),
        ("4 extra hires", replace(s, total_ae_headcount=inputs.current_headcount + 4)),
        ("Coverage floor at 40%", replace(s, floor_pct=0.4)),
        ("SLA cap of 18 opps per rep", replace(s, max_opps_per_rep=18)),
    ]


def benchmark(inputs: OptimizerInputs, with_local_search: bool = False) -> pd.DataFrame:
    rows = [dict(case=name, **compare(inputs, s, with_local_search)) for name, s in benchmark_cases(inputs)]
    return pd.DataFrame(rows)


def main() -> None:
    from pathlib import Path

    import duckdb

    from model.capacity_optimizer import load_inputs

    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--seed", type=int, default=None, help="build a fresh warehouse with this seed first")
    parser.add_argument("--local-search", action="store_true", help="also run the slower local search")
    args = parser.parse_args()
    db = Path(__file__).resolve().parents[1] / "data" / "gtm.duckdb"
    if args.seed is not None:
        import importlib.util

        path = db.parent / "generate_synthetic_gtm.py"
        spec = importlib.util.spec_from_file_location("generate_synthetic_gtm", path)
        gen = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(gen)
        db = gen.generate(db.with_name(f"gtm_seed{args.seed}.duckdb"), seed=args.seed)
    con = duckdb.connect(str(db), read_only=True)
    table = benchmark(load_inputs(con), args.local_search)
    con.close()
    print(table.round(1).to_string(index=False))


if __name__ == "__main__":
    main()
