# ADR 0001: Mixed-integer program over a greedy heuristic for AE reallocation

- Status: Accepted
- Date: 2026-12-06

## Context

Given a fixed AE headcount budget, which pods
should gain or lose reps and how many Tier 1 PQLs should be routed to AEs
to maximize projected Closed-Won ARR this quarter?

Constraints that interact:

- headcount is integer and must sum to the budget
- each pod keeps a coverage floor (at least 60% of current headcount)
- moved reps ramp at 60% in their first quarter
- every rep has an opp SLA cap. Load beyond it closes at a degraded rate
- routed PQLs compete with open pipeline and whitespace for the same slots
- PQL supply is regional and capped by the routing capture rate
- bookings cannot exceed 150% of pod quota

**Greedy heuristic.** Rank pods by ARR per rep, then move one rep at a time
from the lowest-value pod to the highest until no move helps. Simple to explain
and needs no solver.

**Mixed-integer program.** Formulate the decision as a MILP and solve with
`scipy.optimize.milp` (HiGHS).

## Decision

Use the MILP.

## Reasons

1. **Interacting constraints break greedy ranking.** ARR per rep changes as
   reps move: a pod's marginal value falls once its whitespace and PQL supply
   are used up. Routing decisions also shift which pod has spare slots. A greedy
   pass that ranks pods once can stop at a worse plan. Re-ranking after every
   move turns it into a local search with no optimality guarantee.
2. **Exact bridge.** The ARR bridge (current state, SLA enforced, reallocated,
   routed) is a chain of nested solves. Each step is an optimum over a larger
   feasible set, so each delta is exact and the bridge always reconciles.
3. **Shadow prices.** Re-solving with one extra AE forced into each pod gives
   the marginal value of headcount by pod, which is what a hiring request
   needs.
4. **Solve time.** The model has 54 variables and about 50 constraints. HiGHS
   solves it in milliseconds, so the dashboard can re-solve on every slider
   move and run the sensitivity and phasing panels.
5. **Easy to extend.** Each business rule is one commented row of the
   constraint matrix. A new rule, such as a cap on total moves, is one more
   row.

## Consequences

- `scipy>=1.11` is a hard dependency (for `milp`).
- The model is linear. Diminishing returns are represented piecewise: work
  within SLA at the full win rate, overflow at a degraded rate, nothing beyond
  the saturation band. A smooth concave response would need a nonlinear solver
  or more pieces.
- Ties are broken with a $1 per-move penalty so the solver prefers fewer moves
  when ARR is equal.
- The current state is scored with fixed rules (open book first, then
  overflow, then whitespace with spare capacity). That keeps the bridge from
  crediting the optimizer for reshuffling work inside a pod, which operations
  wouldn't do in practice.

## Benchmark

`model/benchmark.py` tests this decision. It scores plans from a coverage rule, the greedy heuristic above and a
local search with the same model as the MILP. Percent lift in projected quarterly ARR, seed 42:

| Case | MILP | Greedy (ranked once) | Coverage rule | Local search |
|---|---:|---:|---:|---:|
| Default (moved reps at 60% this quarter) | 7.2% | 6.9% | 4.7% | 7.2% |
| Moved reps fully ramped | 14.2% | 7.6% | 9.6% | 14.2% |
| Moved reps at 40% | 4.8% | 4.8% | 3.1% | 4.8% |
| 4 extra hires | 12.2% | 9.6% | 9.6% | 12.2% |
| Coverage floor at 40% | 9.0% | 6.9% | 6.3% | 9.0% |
| SLA cap of 18 opps per rep | 7.9% | 6.4% | 4.4% | 7.9% |

At default settings the greedy gets close, because it ranks on per-territory economics from the SQL. It falls 2
to 7 points short when the limits change, which supports reason 1. Re-ranking after every move (local search)
reaches the MILP's answer on this nine-territory problem. It needs several hundred model runs instead of one and
gives neither a proof of optimality nor shadow prices, so reasons 2 and 3 still hold.
