# Deciding where sales capacity goes next quarter

**[Interactive demo](https://sales-capacity-planning.streamlit.app/)** · [QBR one-pager (PDF)](reports/qbr_one_pager.pdf) · [Capacity memo to the CRO and CFO](#sample-memo-synthetic-company) · [Essay: AI can show your sales team where its time changes the outcome](https://sebastianquadrat.com/writing/ai-shows-where-sales-time-changes-the-outcome/)

[![ci](https://github.com/smquadrat/sales-capacity-territory-planning/actions/workflows/ci.yml/badge.svg)](https://github.com/smquadrat/sales-capacity-territory-planning/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-1F3A5F.svg)](LICENSE)
![Python](https://img.shields.io/badge/python-3.11%20%7C%203.12-4A7BA6.svg)
![DuckDB](https://img.shields.io/badge/SQL-DuckDB-8A96A3.svg)
![Optimizer](https://img.shields.io/badge/optimizer-SciPy%20MILP-8A96A3.svg)

I built a sales capacity model in DuckDB SQL and SciPy. Given a fixed AE headcount, it recommends which
territories should gain or lose reps and which product-qualified leads (PQLs) should go to sales.

The SQL measures funnel conversion, lead quality and territory load. A mixed-integer program uses those numbers
to choose rep moves and routing volume. Scenario runs then re-solve the plan under different assumptions.

All data is synthetic: a 50,000-account B2B SaaS company generated from seed 42, with three problems and
two decoys planted in it. The analysis recovers all three and rejects both decoys. The
[recovery check](#recovery-check-planted-vs-found) compares each planted value with what the SQL reported.
The same SQL and optimizer were then rerun on 40 companies rebuilt from other seeds, so no result rests on
one draw of the data ([company study](#company-study-40-regenerated-companies)).

On the same data the model moves 7 reps out of Mid-Market (6 to the West pods, 1 to Enterprise East) and
routes 196 high-scoring leads to reps. Projected new ARR rises 7.2% ($1.29M), with a P10 to P90 range of
$0.25M to $2.45M. Across 20 simulation seeds, P10 runs $0.19M to $0.27M and P90 $2.40M to $2.55M. In 2,000 quarters simulated from the same model, the plan beats the current allocation 95% of the time. Leads with the top score of 100 convert at 42.5%, against 19.0% for all scored leads.
Holding this quarter’s 7 moves fixed, the gain reaches $1.50M by the third quarter. At the default 60% ramp, neither
simple rule beats the optimizer on any of the 40 regenerated companies ([details](#optimizer-vs-simple-rules)). These figures describe the synthetic company only. The main gaps are listed under [What the model ignores](#what-the-model-ignores).

My essay [AI can show your sales team where its time changes the outcome](https://sebastianquadrat.com/writing/ai-shows-where-sales-time-changes-the-outcome/)
argues for deciding where the current team’s time goes before adding people. This model follows the same order. [A short summary of the model](https://sebastianquadrat.com/work/#territory) is on my website.

![System overview](docs/diagrams/system_schematic.png)

## The app

[![The app’s first screen: the terms used, the plan sentence, the explained controls, four numbers and a waterfall from today to the plan](docs/app_first_screen.png)](https://sales-capacity-planning.streamlit.app/)

The top of the [interactive demo](https://sales-capacity-planning.streamlit.app/) at default settings, on
synthetic data. The demo runs the model on one quarter at a time. The comparisons across many companies below run
from the command line. The demo may take a minute to wake if nobody has opened it recently.

**What it aims to show.** Where reps and leads go can matter as much as how many reps a team has. The app plans one
quarter for a synthetic company with known problems and separates the part of the gain that is solid from the part
that rests on an assumption a test still has to check.

**How to read it.** The page opens with the terms it uses: pod, Tier 1 lead, routable lead and deal cap. The plan
sentence gives the reps moved, the leads routed and the projected gain, with the range it lands in for 8 of 10
simulated quarters. Routing is labeled an upper bound because reps chose which leads to own. The five controls on the
left each carry a short explanation. The four numbers are projected new ARR, the gain, reps moved and leads routed.
The waterfall walks from today to the plan in the Gain box’s unit, rounded so the steps add up: the deal cap costs
$0.75M, the moves add $1.14M and routing adds up to $0.90M, for $1.29M. Beside the controls, each move comes with its
reason in plain words.

**Try this.** Lower rep-owned conversion toward 39% and routing stops adding ARR. Change the deal cap and today’s
$17.87M stays put while the plan moves. On **Assumptions**, the six planning assumptions are explained and editable,
with the result on top. **Evidence** sets each planted problem against what the SQL reported and how often the
analysis found them on 40 regenerated companies. **Method** has the objective, the choices built in and where the model stops. [App details](#app-details)
lists every input and tab.

## Data

`data/generate_synthetic_gtm.py` builds the company with seed 42 and a snapshot date of 2026-05-15, so every
run produces the same numbers. It plants three problems: an activation drop, high-value leads with no owner and
territories with the wrong number of reps. It also adds two decoys the analysis should ignore: a year-end dip
across every segment and an API-usage signal that is only predictive when segments are pooled. No real company
or customer data is used.

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
python data/generate_synthetic_gtm.py   # builds data/gtm.duckdb
pytest -v                               # model, SQL and app tests
streamlit run dashboard.py              # the workbench app, builds the warehouse if missing
python -m model.checks                  # company and null studies, property checks, range stability (about three minutes)
```

## Findings

### Self-serve activation

From the 2025-Q2 cohort on, the share of PLG and Mid-Market workspaces that set up SSO or an API key fell 24
points and stayed down. Enterprise and AI-native accounts didn’t get the self-serve setup change and held
steady, so they serve as the control group. Net of the control, the drop is 21 to 26.5 points in every quarter
since. The likely cause is the setup flow change. The proposed test restores the old flow for half of new PLG
and Mid-Market workspaces (see [Funnel test plan](#funnel-test-plan)).

### Year-end dip

Every segment dropped in 2025-Q4. A quarter-over-quarter alert would fire on it. The control group fell by about
the same amount, so the diff-in-diff shows no break. The SQL labels a quarter as a dip the whole funnel shared
when the control’s fall is significant (p < 0.01), every other segment fell too and none fell 10 points or more
beyond the control, the size at which the cliff alert fires.

### Unowned leads

Top-tier AI leads close 2.4x faster than other accounts at 2.8x the deal size. 60% of them have no rep.
Rep-owned leads in that tier convert at about twice the rate of those left in nurture. Part of that gap may be
selection if reps picked the better accounts. Routing should start as a randomized holdout.

### Territory load

Two West territories have under 2x pipeline coverage and win rates around 40%. Mid-Market East has almost 6x
coverage, its reps hold 1.9 times the deals they can work and its win rate is 13%. The optimizer moves reps from Mid-Market
to the under-covered territories and routes the top leads to AI-native reps.

### API volume

Accounts with heavy API traffic convert 1.31x as often when all segments are pooled. Within each segment the
lift is about 1.0x (z = 0.10 and -0.23, against 5.24 pooled). AI-native accounts use more API and convert
slightly better, which accounts for the pooled lift. API volume stays out of the lead score unless some segment
shows a positive lift at p < 0.01.

### Recovery check: planted vs. found

The generator plants each effect at a known size and adds noise. This check asks whether the SQL recovers
those effects and leaves the decoys alone. Close agreement is what a working pipeline should produce. It shows
the analysis is wired correctly, not that the model would forecast a real business. Each row has an automated
test with a tolerance.

| Check | Planted in the data | What the analysis reported |
|---|---|---|
| Activation drop | Step 3 conversion falls from about 64% to about 41% for PLG and Mid-Market from 2025-Q2 | 63.3% to 39.3%, z = -17.3 and -13.7. 21 to 26.5 points net of the control group |
| High-value leads with no owner | Top AI leads close about 2.4x faster at about 2.8x the deal size. About 60% unassigned | 2.4x faster, 2.83x deal size, 60% unassigned |
| Mis-sized territories | Two West territories at 1.7x to 2.0x pipeline coverage. Mid-Market East at 5.4x to 6.0x | 1.81x and 1.88x. Mid-Market East at 5.80x, reps hold 1.9 times the deals they can work, 13% win rate |
| Year-end dip (decoy) | Lower-intent year-end signups in every segment | Flagged as an all-segment dip in 2025-Q4 and netted out |
| API volume (decoy) | Raw API volume that predicts conversion only when segments are pooled | 1.31x lift pooled, 1.01x and 0.97x within segment. Left out of the score |

### Company study: 40 regenerated companies

A recovery check on one company could be luck or a pipeline tuned to that company. `model/checks.py` rebuilds
the company from seeds 1 to 40, reruns the same SQL and optimizer and judges each finding by the decision a reader
would act on. One row per company is in [docs/evidence/company_study.csv](docs/evidence/company_study.csv).

| Check | Companies where it holds |
|---|---:|
| Setup drop found in 2025-Q2, significant and net of the control, with any control-segment alert falling in a quarter labeled as a shared dip | 40 of 40 |
| High-value leads with no rep found | 40 of 40 |
| Mis-sized territories found (two West pods short, Mid-Market East overloaded, the rest balanced) | 40 of 40 |
| API volume shows a pooled signal and is rejected | 40 of 40 |
| Year-end dip labeled as shared | 33 of 40 |
| The plan moves reps out of Mid-Market into the short West pods | 40 of 40 |
| The optimizer is not beaten by either simple rule, at a 60% ramp or solved at full productivity | 40 of 40 |

At this quarter’s 60% ramp the optimizer’s lead runs from 0 to 3.9 points: never behind, sometimes level. Solved
with moved reps at full productivity, it leads the coverage rule by 2.9 to 6.7 points and the ARR-per-rep ranking
by 4.6 to 8.4.

The study changed two rules. I used companies 1 to 20 to revise them and ran companies 21 to 40 once, after the
rules were fixed:

- **The year-end dip.** v3 labeled a quarter seasonal only if every segment fell. Cohort noise in one segment
  could defeat that. A chance dip in the control could also label the real break seasonal. v3 labeled the dip in
  11 of the first 20 companies. The rule above labels it in 18 of those 20 and 15 of the held-out 20. In six of the
  seven misses the control’s year-end fall was 1.7 to 3.6 points, too small to tell from noise at about 2,500
  control workspaces a quarter. In the seventh the rule labeled 2025-Q4 and also 2026-Q2. The diff-in-diff nets
  the dip out either way, so no miss turned the dip into a break.
- **The API decoy.** v3 judged the signal against a fixed band around a lift of 1.0, which it passed in 13 of
  the first 20 companies. The SQL now reports a z-score per segment. The decoy is rejected in all 40.

The SQL’s thresholds are now frozen. If a rule changes again, the change will be reported on fresh seeds.

Why z >= 2.58 for the decoy: that is p < 0.01 on a two-sided test, but only a positive lift counts, so a segment
with no real effect clears it about one time in 200. With two segments per company, the signal is wrongly admitted
in about one company in a hundred. At z >= 1.96 (p < 0.05 two-sided) it would be about one company in twenty. The bar was set before any segment z-score had been computed. The largest within-segment z across the 40
companies was 2.2.

What the study does not test: the 40 companies share the generator’s structure, so they test robustness to
sampling and cohort noise. They do not test a differently built company (diverging pre-trends, say). The same person wrote
the generator and the SQL.

### Null companies: nothing planted

`null_study` builds 20 companies with the three problems switched off: no setup-flow change, most high-value leads
already owned and every pod at healthy coverage, load and win rate. The two decoys stay in. Across the 20, the
analysis reports no setup break, no significant drop, no lead leak and no pod short of pipeline or overloaded. The
largest gap against the control was 11.9 points, in the current half-quarter with the fewest workspaces. It
did not trip the alert. The dip is labeled in 18 and the API signal rejected in all 20.

The plan still moves 1 to 3 reps in every null company, for a gain of 2.2% to 5.5% from moves. The reps go to
Enterprise pods, where large pools of untouched accounts and bigger deals make a rep worth more. That gain rests on
the whitespace assumption (a fifth of untouched accounts qualify when a rep has capacity). So part of any gain from moves,
including the planted company’s, comes from whitespace and deal size and has nothing to do with the diagnosed imbalance.

The null run also exposed a SQL bug. A pod that had already met its quota had no remaining quota, so its coverage was
undefined and the status rule labeled it over-allocated. Such pods now get their own status, QUOTA_MET. The bug never
fired on the planted companies.

### Other checks

Two more checks run on the seed-42 company. On 100 random plan settings the bridge sums to the total exactly,
pod ARR plus self-serve ARR equals the total. No headcount, deal cap, pod floor or routing limit is broken.
Across 20 Monte Carlo seeds, the P10 of the gain runs $185K to $269K and the P90 $2.40M to $2.55M.

## How it works

```mermaid
flowchart TD
    A["Four tables<br/>accounts, product usage,<br/>CRM opportunities, sales roster"] --> B["Staging views<br/>typing, flags, snapshot date"]
    B --> C["One row per account<br/>funnel steps, owner, lead score inputs"]
    C --> D1["Funnel analysis<br/>where accounts stall and since when"]
    C --> D2["Lead scoring<br/>which leads are worth a rep and who owns them"]
    C --> D3["Capacity model<br/>coverage, win rate and load by territory"]
    D1 --> E["Significance test, control group,<br/>seasonality and false-signal checks"]
    D2 --> F["Optimizer<br/>mixed-integer program"]
    D3 --> F
    F --> G["Scenario runs<br/>value of one more rep, sensitivity,<br/>3-quarter ramp, 2,000 simulations"]
    E --> Q3["Funnel fix and A/B test"]
    G --> Q1["Rep placement"]
    G --> Q2["Lead routing rule"]
    G --> Q4["Hiring case"]
```

The app, optimizer, PDF and tests all read from the same SQL files. Architecture diagram:
[docs/diagrams/architecture.png](docs/diagrams/architecture.png).

The current state is scored with the same value model as the plan, so the reported gain is like for like. Today’s
reps are scored at their rated capacity, so a new deal-cap policy changes the plan, never the baseline.
Today, deals past a pod’s rated capacity count at half the win rate. The plan treats the deal cap as a hard limit,
so it can’t add ARR by overloading reps.

### Optimization model

`model/capacity_optimizer.py` is a mixed-integer program solved with `scipy.optimize.milp` (HiGHS).
[ADR 0001](docs/adr/0001-milp-vs-heuristic.md) explains why I chose a MILP over a greedy heuristic.

- **Decisions:** whole reps moved into and out of each pod. Open opps worked, whitespace opps sourced and Tier 1
  PQLs routed are continuous.
- **Objective:** projected Closed-Won ARR. Each worked opp is worth the pod win rate times median won ACV. A
  routed PQL earns the AE-owned Tier 1 expected value instead of the nurture value.
- **Constraints:** headcount equals the budget. A per-rep SLA cap (the deal cap in the app). Each pod keeps at
  least 60% of its current headcount. Only fully ramped reps can move. Routed PQLs are capped at the capture share
  of each region’s queue. Bookings are capped at 150% of quota. Open pipeline and whitespace are finite.
- **Ramp:** moved reps count at 60% productivity in their first quarter. Reps already ramping count at 50%.
- **Ties:** a $1 penalty per move, so the solver prefers fewer moves when ARR is equal.
- **Scenario runs** (`model/scenarios.py`): the value of one more AE per pod, a sensitivity tornado over six
  assumptions and a three-quarter re-score as moved reps ramp, with a 2,000-draw Monte Carlo range.

### Optimizer vs simple rules

`model/benchmark.py` picks rep moves three other ways and scores every plan with the same model, so the only
difference is how the moves were chosen. Lifts are projected quarterly ARR over the current state.

- **Coverage rule:** move reps from the territory with the most pipeline coverage to the one with the least.
- **ARR-per-rep greedy** (“simple ranking” on the social preview): rank territories once by ARR per rep and
  move reps from the bottom to the top.
- **Local search:** after every move, try every one-rep move and keep the best.

| Case (seed 42) | Optimizer | ARR-per-rep greedy | Coverage rule |
|---|---:|---:|---:|
| Default (moved reps at 60% this quarter) | 7.2% | 6.9% | 4.7% |
| Solved with moved reps at full productivity | 14.2% | 7.6% | 9.6% |
| Moved reps at 40% | 4.8% | 4.8% | 3.1% |
| 4 extra hires | 12.2% | 9.6% | 9.6% |
| Coverage floor at 40% | 9.0% | 6.9% | 6.3% |
| Deal cap of 18 opps per rep | 1.2% | -0.2% | -2.1% |

Both rules stop when the model says the next move adds nothing, which is generous to them. Without the model
they would have no stopping signal. With a deal cap of 18, enforcing the cap costs more than the moves add, because
today’s allocation is scored at each rep’s rated capacity: the optimizer still gains 1.2% where both rules lose.

Most of the value comes from the diagnosis. At default settings, routing the high-value leads and enforcing the
SLA cap with no rep moves adds 2.3 points. Rep moves add the other 5.0. The app’s bridge adds the levers in a
different order (cap, then moves, then routing), so its steps differ while the 7.2% total is the same. The SQL also produces the per-territory
economics that the ARR-per-rep greedy ranks on, which is why it gets close at default settings. It falls short
when limits shift: faster ramp, new hires or a looser floor leave it 2 to 7 points behind. The coverage rule
trails by 1.5 points or more in every case.

Local search matched the optimizer in every case. With nine territories, trying every swap after each move is
enough to find the best plan. It takes several hundred model runs where the optimizer takes one. It also gives no
proof that the plan is the best and no value for the next hire in each territory. Those values come from nine
extra solves (see [ADR 0001](docs/adr/0001-milp-vs-heuristic.md)).

A second company generated with seed 7 shows the same pattern: 12.4% for the optimizer at full ramp against
6.0% and 7.1% for the two rules. Run `python -m model.benchmark --seed 7 --local-search` to reproduce it.

### Funnel test plan

- **Hypothesis:** a change to the self-serve SSO / API-key setup step in 2025-Q2 added friction for accounts
  without assisted onboarding.
- **Evidence:** the drop is significant only in the two affected segments, persists every quarter and holds in
  the diff-in-diff against Enterprise and AI-native accounts.
- **Test:** restore the prior flow for a random 50% of new PLG and Mid-Market workspaces. Primary metric: Step 3
  within 14 days. Guardrail: Step 4 rate. At about 366 eligible workspaces a week and a 39.3% baseline, a 4-week
  test detects a 7.1-point lift (alpha 0.05, power 0.80). A 5-point lift needs 9 weeks. Restoring the prior rate
  would be a 24-point lift.

### Lead routing

The PQL score adds developer breadth (35 points), API momentum (35) and AI-native fit (30). An account is Tier 1
only when all three PQL gates hold. At default settings 326 recent Tier 1 leads have no AE. The plan may route up
to 60% of them (196) and routes 196. They are the top 196 of the queue, ranked by score and then API growth, which
reaches down to a score of 95. All scored leads at or above 95 converted at 42.0%, against 42.5% at the top score of
100, so valuing every routed lead at the Tier 1 rate is a fair stand-in. Of all 12,416 scored leads, 19.0%
converted. Routing all 326 would mean 130 more leads than the 196 slots. Lifting the 60% limit would cover about 70
of them with the same headcount. The other 60 or so, mostly in the West, are the case for adding AI-native
headcount.

## What the model ignores

The same list is in `MODEL_LIMITATIONS` in `model/scenarios.py` and in the app.

- **Pipeline:** each quarter is scored on the current open book, untouched accounts and lead queue. New reps
  don’t create pipeline beyond opening deals in untouched accounts.
- **Individual reps:** a moved rep is assumed to reach the new pod’s average win rate (trailing 365 days) once
  ramped. If the reps who move are below average, the gain is overstated.
- **Cost of moves:** recruiting cost, territory carve-up, account continuity and attrition risk from
  reassignment are outside the objective.
- **Overloaded reps:** today, work past a pod’s rated capacity is valued at half the pod win rate. The plan drops
  work past the deal cap. The data doesn’t show the real curve, so the sensitivity analysis varies the rate.
- **Routing selection:** the gap between rep-owned and self-serve Tier 1 leads may partly reflect which accounts
  reps chose. A routing holdout would settle it.
- **Later quarters:** hiring sequence, pipeline seasonality and quota resets are handled by re-scoring the
  chosen plan. Nothing is optimized across quarters.

## Using other data

Load the four tables into DuckDB under the same names and edit the five views in `sql/staging/` to match the
columns. Segment names are hard-coded in a few places:

- `01_activation_funnel.sql` uses Enterprise and AI_Native as the control group.
- `02_pql_scoring.sql` scores only PLG_Self_Serve and AI_Native accounts.
- The optimizer routes PQLs only to AI_Native pods.
- The app refers to segments by name.

## Sample memo (synthetic company)

One run on the synthetic company. Dollar figures are illustrative. PDF version:
[qbr_one_pager.pdf](reports/qbr_one_pager.pdf).

**To:** CRO, CFO &nbsp; **Re:** Q3 capacity plan &nbsp; **Snapshot:** 2026-05-15

### Recommendation

Move 7 reps out of Mid-Market: 6 to the West pods and 1 to Enterprise East. Route 196 Tier 1 leads to reps.
With no added headcount, projected new ARR rises $1.29M next quarter (P10 to P90: $0.25M to $2.45M) and
about $4.3M over three quarters as moved reps ramp. Separately, A/B test the pre-2025-Q2 version of the
self-serve setup flow.

| Move | Reps |
|------|-----:|
| Mid-Market East to Enterprise West | 4 |
| Mid-Market EMEA to AI-native West | 2 |
| Mid-Market West to Enterprise East | 1 |

### Findings

1. **Activation:** workspace-to-SSO/API-key conversion for PLG and Mid-Market fell from 63.3% to 39.3% in
   2025-Q2 (z = −17.3 and −13.7, p < 0.0001) and hasn’t recovered. Enterprise and AI-native accounts didn’t
   move. Net of that control group the drop is 21 to 26.5 points every quarter. About 5,000 accounts missed
   Step 3 against the prior rate.
2. **Lead routing:** Tier 1 leads close 2.4x faster at 2.8x the ACV of other accounts. 60% have no rep.
   Rep-owned Tier 1 leads convert at 60.5%. Tier 1 leads left in nurture convert at 29.9%.
3. **Territory capacity:** AI-native West (1.8x coverage) and Enterprise West (1.9x) are short of pipeline
   with win rates around 40%. Mid-Market East runs 5.8x coverage and its reps hold 1.9 times the deals they can
   work, with a 13% win rate and a 112-day average open-opp age.

### Impact (synthetic company, illustrative only)

| Step | Projected new ARR |
|------|------------------:|
| Today (deals past what reps can work count at half the win rate) | $17.87M |
| Deal cap | −$0.75M |
| Rep moves (7 reps) | +$1.14M |
| Routing (196 Tier 1 leads, an upper bound) | +$0.90M |
| **Plan, Q+1** | **$19.16M (+$1.29M, P10 to P90 +$0.25M to +$2.45M)** |

| Quarter | Moved-rep productivity | Incremental ARR | P10 to P90 | Simulations above current |
|---------|-----------------------:|----------------:|-----------:|--------------------------:|
| Q+1 | 60% | $1.29M | $0.25M to $2.45M | 95% |
| Q+2 | 85% | $1.49M | $0.45M to $2.63M | 97% |
| Q+3 | 100% | $1.50M | $0.48M to $2.65M | 97% |

One more rep in AI-native West, Enterprise West or Enterprise East adds about $232K in the first quarter and
about $386K a quarter once ramped. Compare with fully loaded rep cost before approving hires.

### Risks

- **Routed lead conversion:** the largest sensitivity. If reps convert routed Tier 1 leads 20% worse than
  today’s rep-owned Tier 1 leads, the Q+1 gain falls to $0.52M. At 20% better it rises to $2.63M. If rep-owned
  conversion fell to about 39%, against 29.9% for self-serve, routing would add nothing and the plan would
  still gain $0.39M from the deal cap and the rep moves. Run routing as a randomized holdout for the first month.
- **Ramp speed:** the Q+1 gain ranges from $0.86M (40% first-quarter productivity) to $1.89M (80%).
- **Model scope:** see [What the model ignores](#what-the-model-ignores).

## Version history

Details in [CHANGELOG.md](CHANGELOG.md).

| Version | Changes |
|---|---|
| v1.0 | Synthetic warehouse with three planted problems, three SQL analyses, the reallocation MILP, Streamlit dashboard, tests and CI |
| v2.0 | Noise, a year-end dip and a decoy signal in the data. Staging and intermediate SQL layers. Significance tests and diff-in-diff. A/B sizing. Capacity-based routing cutoff. Shadow prices, sensitivity and the three-quarter ramp plan. Memo and PDF. ADR 0001 |
| v3.0 | Diagrams, a social preview image and a README organized around the four decisions |
| v4.0 | The app rebuilt as a workbench, a company study on 40 regenerated companies, property checks, a revised shared-dip rule and a z-test for the API decoy |

## Reference

### Warehouse

| Table | Rows | Grain |
|-------|-----:|-------|
| `accounts` | 50,000 | segment, region, signup date, AI-native flag, owning rep |
| `product_events` | ~123,000 | one row per funnel step reached, with a usage snapshot |
| `opportunities` | ~10,000 | won, lost and open opps with ACV, cycle days, rep |
| `reps` | 49 | AEs across nine segment x region pods: quota, ramp, rated opp capacity |

Step rates have cohort-level noise and pod targets have noise, so tests check ranges instead of exact values.
In 2025-Q4, 25% more signups arrive at lower intent, which pulls Step 3 down about 5 points in every segment.
AI-native accounts run several times more API traffic than PLG accounts. Pooled, top-quartile API volume shows a
1.31x conversion lift that drops to 1.01x and 0.97x within segment.

### SQL layer

Staging views type and flag each source table. `int_account_funnel` joins them once at account grain. The three
marts read only from those layers. Each file is a sequence of `-- name:` blocks. `model.run_sql_file` builds the
layers before running a mart, so every file runs on a fresh connection. Every ratio divides by
`NULLIF(denominator, 0)`.

| Mart | Key blocks | Techniques |
|------|-----------|-----------|
| `01_activation_funnel.sql` | `step3_qoq`, `step3_significance`, `step3_did` | 30-day cohort maturity filter, `LAG`, `ROW_NUMBER` decline ranking, pooled two-proportion z, diff-in-diff vs pooled control, `UNPIVOT` |
| `02_pql_scoring.sql` | `tier_lift`, `threshold_curve`, `decoy_signal_check` | additive 0-100 score, `PERCENT_RANK`, cumulative precision / recall windows, stratified lift |
| `03_rep_capacity_model.sql` | `rep_capacity`, `pod_capacity` | QTD remaining quota, trailing-365 win rate, opp load vs rated capacity, whitespace, status bands |

### App details

**Plan** opens on the terms it uses (pod, Tier 1 lead, routable lead and deal cap), then the plan sentence
(reps moved, leads routed, the projected gain with the range it lands in for 8 of 10 simulated quarters and the
routing upper bound), the change that would flip it (the rep-owned conversion at which routing stops adding ARR,
found by bisection in at most 12 solves), four numbers and a waterfall of the three bridge steps and the net change,
rounded so the steps add up. It reads in $M from a $1M change up and in $K below, as the Gain box does. Five inputs sit beside it: the deal cap, the share of leads routed,
rep-owned and self-serve conversion and moved-rep productivity, each with a short explanation. The moves sit beside
them too, each with its reason in plain words. The null-company caveat follows them. Below are the rules for rolling the
moves out. **Assumptions** holds the other six, explained and editable. The result says when any of them has changed.
**Evidence** has the planted problems and decoys against what the SQL reported, the setup break with both control
segments and the routing count from routable leads to the leads routed. **Method** has the objective and
constraints, the choices built in, what the checks show and where the model stops. The pod table, hiring, the
three-quarter ramp, sensitivity, the benchmark, the routable queue and the SQL are in this README and the code.

The case is dated: it plans Q3 2026 from a 2026-05-15 snapshot. Inputs are not saved in the page address, so a
copied link always opens the default case. Reset returns to the first screen. Only the open tab is computed.

### Tests

**Release checks.** `pytest` also runs `tests/test_limits.py`, which sets every input to its lowest and highest
allowed value in every example and fails on a crash, an internal field name on screen or a page left without a result.
`RUN_BROWSER_TESTS=1 pytest tests/browser` drives the app in Chromium: both Reset buttons, an example switched after
edits, no sideways scroll at 390 px, a title on every chart axis and waterfall labels that add up. CI runs both.
`python scripts/check_screens.py` captures every tab at 1280 and 390 px and lists any screen that changed against the
approved images.

`pytest -v` covers:

- deterministic generation, schema and integrity
- layer builds and every mart block
- each planted problem within tolerance
- significance and diff-in-diff results, the seasonal flag and decoy rejection
- threshold-curve monotonicity
- headcount conservation, ARR improvement and SLA compliance across a grid of budgets and SLAs
- shadow prices, sensitivity bounds, phasing, the routing cutoff and experiment sizing
- the optimizer against the coverage rule and the ARR-per-rep greedy
- the evidence constants against docs/evidence/company_study.csv, three regenerated companies against their rows,
  the range across Monte Carlo seeds and property checks on random plan settings
- the generated result line and flip against the model, edge cases, voice rules and a headless run of the app
  with every tab and Reset
- every input at its lowest and highest allowed value (`tests/test_limits.py`)

CI also runs `ruff check` and `ruff format --check`.

Rebuild the PDF: `pip install -r reports/requirements.txt && python reports/build_one_pager.py`

### Repository map

```
sales-capacity-territory-planning/
├── README.md
├── pyproject.toml                  ruff and pytest config
├── requirements.txt
├── .github/workflows/ci.yml        ruff lint and format check, generator and pytest on 3.11 and 3.12
├── data/
│   └── generate_synthetic_gtm.py   seed-42 warehouse with planted problems, noise and a decoy
├── sql/
│   ├── staging/                    stg_* views: typing, flags, snapshot date
│   ├── intermediate/               int_account_funnel: account-grain join shared by the marts
│   ├── 01_activation_funnel.sql    cohort matrix, QoQ cliff, z-test, diff-in-diff, seasonality flag
│   ├── 02_pql_scoring.sql          PQL score, tier lift, routing split, threshold curve, decoy check
│   └── 03_rep_capacity_model.sql   rep and pod coverage, win rate, load, whitespace, pod status
├── model/
│   ├── __init__.py                 named-block SQL runner that builds staging and intermediate layers
│   ├── benchmark.py                optimizer vs coverage rule, ARR-per-rep greedy and local search
│   ├── capacity_optimizer.py       MILP: AE reallocation + PQL routing
│   ├── checks.py                   company study, property checks and range stability
│   ├── evidence.py                 figures the app quotes from the slower checks
│   ├── narrative.py                generated result line and nearest flip
│   ├── scenarios.py                shadow prices, sensitivity, 3-quarter phasing, routing cutoff
│   └── stats.py                    p-values, MDE, experiment sizing
├── dashboard.py                    Streamlit workbench app
├── ui/                             theme, field registry and input state for the app
├── static/                         Inter and Newsreader fonts with their licenses
├── reports/
│   ├── build_one_pager.py          renders the one-page PDF from model output
│   └── qbr_one_pager.pdf
├── docs/
│   ├── adr/0001-milp-vs-heuristic.md
│   ├── evidence/company_study.csv  one row per regenerated company
│   ├── evidence/null_study.csv     one row per company with nothing planted
│   └── diagrams/                   system overview, architecture, social preview (SVG + PNG) and builder
├── CHANGELOG.md
└── tests/
    ├── test_sql_and_optimizer.py   warehouse, SQL marts, optimizer, scenarios and benchmark
    ├── test_checks.py              evidence files against the code, company and null reruns, property checks
    └── test_workbench.py           generated copy, flip, registry and a headless run of the app
```

Author: Sebastian Quadrat. License: MIT.
