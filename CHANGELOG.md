# Changelog

## v4.3.2: Range follows the ramp

- The simulated range and the share of quarters above today now use the moved-rep productivity the reader sets. Before, they always assumed 60% in the first quarter, so at 90% or 100% the gain fell outside its own range. Default results are unchanged.
- At full ramp the Gain box says more than 99% instead of 100%.
- The deal cap stops at 25, the most any rep in the data can carry. Higher values changed nothing.
- The README drops the test count.

## v4.3.1: Review fixes

- The first screen fits at 1280 by 900: the terms run as one paragraph and the bridge note is shorter.
- The bridge reads in $K when the net change is under $1M, matching the Gain box. Its ticks scale to any swing.
- When no plan fits, the Evidence and Method tabs say so instead of staying blank. On the Assumptions tab the message also sits by Reset.
- Receiving pods lead with win rate and deal size in each move’s reason.
- True minus signs on the Evidence z-scores. Method says untouched accounts and self-serve, as the other tabs do.

## v4.3.0: Terms up front and a bridge that adds up

- A short block under the title defines pod, Tier 1 lead, routable lead and the deal cap, before the result. On a phone it folds under the result.
- The bridge shows $M with two decimals, rounded so the steps add up to the net change. Both axes are titled. The result gives the range the change lands in for 8 of 10 simulated quarters.
- The moves table sits beside the inputs, with each reason in plain words.
- Every input steps in whole numbers.
- A limit test drives every input to both ends of its range. A browser smoke test and a screenshot comparison script run before release.

## v4.2.1: Reset works

- Reset and Reset these assumptions now restore every input on screen. Before, they reran the app but the inputs kept their edits.
- If no plan fits the inputs, one plain sentence replaces the result and the Assumptions tab stays usable.

## v4.2.0: Explained controls and an Assumptions tab

- Each of the five Plan controls prints a short explanation under it.
- The All assumptions pop-up is replaced by an Assumptions tab. It holds the six planning assumptions, each explained and editable, with the result on top. The settings line counts changed assumptions.
- The ARR bridge is a waterfall: each step starts where the last one ended.
- "How the problems were found" is renamed Evidence so all four tabs fit on a phone.
- Synthetic is said once, in the header. The 40-company audit line moved off the Plan tab.

## v4.1.0: One question, one screen

- The app answers one question: where should next quarter's reps and leads go? Three tabs: Plan, How the problems
  were found and Method.
- Plan: the plan sentence carries the P10 to P90 range and says the routing step is an upper bound until a holdout
  measures rep-owned conversion. The gain shows the share of 2,000 draws above today. The bridge is now a chart of
  the three steps and the net change from zero, with today's total in the subtitle. Each rep move says why, using
  the pod's load, coverage and win rate. The null-company caveat and three rollout rules sit under the moves.
- Today's allocation is scored at each rep's rated capacity, so a new deal cap changes the plan, never the baseline.
  The deal cap's help text and the model's limits now say so.
- Routing fills the plan's slots from the top of the queue and reports the lowest score reached.
- Removed from the app, kept in the code and README: Try this and Undo, the page address, the pod table, hiring,
  the three-quarter ramp, the sensitivity chart (one line in Method), the benchmark table (one line in Method), the
  routable-queue download, the rejected-signal table, the two revised rules, the test-plan sizing and the SQL text.
- 62 tests.

## v4.0.0

- The app is rebuilt as a workbench: a generated result for the current inputs, the nearest flip (rep-owned
  conversion where routing stops adding ARR, by bisection), a Try this button, five inputs beside the ARR bridge
  and the rest in All assumptions. Inputs are saved in the page address. Tables turn into cards on phones.
- `model/checks.py` reruns the SQL and optimizer on 40 companies rebuilt from other seeds, checks properties on
  random plan settings and measures the range across Monte Carlo seeds. Results are in
  `docs/evidence/company_study.csv` and pinned by tests.
- The shared-dip rule in `01_activation_funnel.sql` now asks for a significant control fall, a fall in every other
  segment and no segment more than 10 points beyond the control. `decoy_signal_check` reports a z-score per segment.
  Results on the seed-42 company are unchanged.
- A null study: 20 companies with the three problems switched off. The analysis reports none of them.
- Pods that have already met quota get a QUOTA_MET status instead of falling through to OVER_ALLOCATED.
  The coverage rule treats them as the most covered.
- `model/narrative.py` builds the app's copy from model output. Tests pin it.
- Streamlit pinned to 1.68.0 and plotly to 7.2.0, the versions the app is tested on. 60 tests.

## v3.0.0

- The phased plan reports the share of 2,000 simulations in which the plan beats the current allocation.
- `model/benchmark.py` compares the optimizer with a coverage rule, an ARR-per-rep greedy and a local search.
  Results are in the README and ADR 0001. The generator takes a seed so the benchmark can run on a second company.
- README organized around the four decisions, with results against the planted data and a list of the
  segment names that are hard-coded.
- System overview and architecture diagrams (SVG, PNG and Mermaid) and a 1200 x 627 social preview image.
- Sample board memo and one-page QBR from the synthetic company. The QBR builds its recommendation sentence
  from the move table.
- Dashboard labels in sentence case.
- This changelog.

## v2.0.0

Data
- Cohort-level noise on step rates and pod targets, so results scatter around the planted values.
- Year-end dip: 2025-Q4 brings more signups at lower intent in every segment.
- Decoy signal: raw API volume shows a 1.31x lift when segments are pooled and about 1.0x within segment.

Analysis
- dbt-style SQL layering: `sql/staging`, `sql/intermediate` and marts.
- Two-proportion z-tests and difference-in-differences against a pooled control group for the activation drop.
  An all-segment dip flag handles seasonality.
- Hypothesis, A/B test design and a minimum detectable effect calculator.
- Lead routing cutoff set from precision, recall and spare AE capacity.

Optimization
- Shadow prices: marginal ARR of one more AE per pod.
- Sensitivity tornado across six assumptions.
- Three-quarter plan with ramp curves and a 2,000-draw Monte Carlo P10 to P90 range.
- `MODEL_LIMITATIONS`: what the model leaves out.

Other
- Board memo in the README and a static PDF one-pager.
- Status badges, `pyproject.toml`, ruff lint and format checks in CI, type hints.
- ADR 0001: mixed-integer program over a greedy heuristic.
- Tests for each finding and each scenario output.

## v1.0.0

- Deterministic synthetic warehouse (seed 42): 50,000 accounts, product events, opportunities and 49 AEs across
  nine territory pods. Three planted problems: an activation drop, unrouted AI leads and a capacity imbalance.
- DuckDB SQL for the activation funnel with quarter-over-quarter cliff detection by cohort. A 0-100 PQL score
  with tier lift and the unassigned queue. A rep and pod capacity model with coverage bands.
- Mixed-integer reallocation optimizer (`scipy.optimize.milp`) with SLA caps, ramp, coverage floors, quota
  ceilings and lower win rates for overloaded reps.
- Streamlit and Plotly dashboard with optimizer sliders and SQL panels.
- pytest suite and GitHub Actions CI.
