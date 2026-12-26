"""Generate a deterministic synthetic B2B SaaS / AI go-to-market warehouse.

Output: data/gtm.duckdb with four tables (accounts, product_events,
opportunities, reps). All records are synthetic. Seed 42 makes every run
byte-for-byte reproducible at the row level.

Three problems are planted on purpose so the SQL layer has something to
find:

  A. Activation bottleneck. From the second dataset quarter (2025-Q2) onward,
     PLG_Self_Serve and Mid_Market accounts convert from 02_workspace_created
     to 03_sso_or_api_key_configured at ~41% instead of ~64%. Enterprise and
     AI_Native hold at ~64%.

  B. Unrouted AI PQLs. AI_Native accounts with weekly_active_devs >= 3 and
     week-over-week API growth >= 50% close ~2.4x faster and at ~2.8x the
     ACV of non-PQL accounts, yet ~60% of them have no owning AE.

  C. Capacity imbalance. AI_Native / West and Enterprise / West run at
     ~1.7x-2.0x pipeline coverage with high win rates; Mid_Market / East runs
     at ~5.4x-6.0x coverage, with opp load near 2x rated capacity, aged
     pipeline and low win rates.

Usage:
    python data/generate_synthetic_gtm.py [--db PATH]
"""

from __future__ import annotations

import argparse
import datetime as dt
import os
import threading
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd

SEED = 42
N_ACCOUNTS = 50_000
START_DATE = dt.date(2025, 1, 1)
AS_OF_DATE = dt.date(2026, 5, 15)  # mid-quarter snapshot inside 2026-Q2
CURRENT_QUARTER_START = dt.date(2026, 4, 1)
DEFAULT_DB = Path(__file__).resolve().parent / "gtm.duckdb"

SEGMENTS = ["PLG_Self_Serve", "AI_Native", "Mid_Market", "Enterprise"]
SEGMENT_MIX = [0.45, 0.20, 0.25, 0.10]
REGIONS = ["West", "East", "EMEA"]
REGION_MIX = {
    "PLG_Self_Serve": [0.35, 0.35, 0.30],
    "AI_Native": [0.55, 0.28, 0.17],
    "Mid_Market": [0.30, 0.45, 0.25],
    "Enterprise": [0.40, 0.35, 0.25],
}
EMPLOYEE_BANDS = {
    "PLG_Self_Serve": ["1-10", "11-50"],
    "AI_Native": ["11-50", "51-200"],
    "Mid_Market": ["51-200", "201-1000"],
    "Enterprise": ["1001-5000", "5000+"],
}
STEPS = [
    "01_signup",
    "02_workspace_created",
    "03_sso_or_api_key_configured",
    "04_production_traffic_active",
    "05_paid_conversion",
]

# Step-to-step conversion probabilities.
P_STEP2 = 0.78
P_STEP3_BASE = 0.64
P_STEP3_DEGRADED = 0.41  # Pathology A
P_STEP4 = {"pql": 0.85, "default": 0.62}
P_STEP5 = {
    "PLG_Self_Serve": 0.24,
    "AI_Native": 0.34,
    "Mid_Market": 0.32,
    "Enterprise": 0.36,
    "pql_assigned": 0.74,
    "pql_unassigned": 0.38,
}
# Rates carry cohort-level noise and a year-end seasonal dip hits every
# segment. Raw API volume is a decoy (see build_telemetry).
STEP_RATE_NOISE_SD = 0.01  # per segment x cohort-quarter jitter on step rates
SEASONAL_QUARTER = 3  # dataset quarter index of 2025-Q4
SEASONAL_SIGNUP_LIFT = 1.25  # year-end evaluation traffic: more signups...
SEASONAL_STEP3_DIP = 0.05  # ...of lower intent, across all segments
AI_PQL_RATE = 0.40  # share of activated AI_Native accounts with PQL telemetry
PQL_ASSIGNED_RATE = 0.40  # Pathology B: ~60% of PQLs have no owner
AI_NON_PQL_ASSIGNED_RATE = 0.50

# Median ACV (USD) and median sales-cycle days for won deals.
ACV_MEDIAN = {
    "PLG_Self_Serve": 14_000,
    "AI_Native": 30_000,
    "Mid_Market": 36_000,
    "Enterprise": 120_000,
}
CYCLE_MEDIAN = {
    "PLG_Self_Serve": 48,
    "AI_Native": 48,
    "Mid_Market": 62,
    "Enterprise": 105,
}
PQL_ACV_LIFT = 2.8  # blended target across AE-owned and nurture PQLs
PQL_ACV_LIFT_OWNED = 3.1  # AE-led deals land larger contracts
PQL_ACV_LIFT_NURTURE = 2.4  # self-serve plans
PQL_VELOCITY_LIFT = 2.4

# Rep pods: (segment, region) -> headcount, rated capacity, target pipeline
# coverage, target open-opp utilization, target historical win rate.
POD_PLAN = {
    ("AI_Native", "West"): dict(n=5, cap=20, coverage=1.80, util=0.92, win=0.42),
    ("AI_Native", "East"): dict(n=4, cap=20, coverage=3.30, util=0.72, win=0.30),
    ("AI_Native", "EMEA"): dict(n=3, cap=20, coverage=3.00, util=0.68, win=0.28),
    ("Mid_Market", "West"): dict(n=6, cap=25, coverage=3.60, util=0.80, win=0.26),
    ("Mid_Market", "East"): dict(n=12, cap=25, coverage=5.70, util=1.92, win=0.14),
    ("Mid_Market", "EMEA"): dict(n=5, cap=25, coverage=3.40, util=0.78, win=0.24),
    ("Enterprise", "West"): dict(n=5, cap=12, coverage=1.85, util=0.95, win=0.40),
    ("Enterprise", "East"): dict(n=5, cap=12, coverage=3.20, util=0.75, win=0.27),
    ("Enterprise", "EMEA"): dict(n=4, cap=12, coverage=2.90, util=0.70, win=0.25),
}
SEGMENT_CODE = {"AI_Native": "AI", "Mid_Market": "MM", "Enterprise": "ENT"}
FIRST_NAMES = [
    "Avery",
    "Jordan",
    "Riley",
    "Morgan",
    "Casey",
    "Quinn",
    "Rowan",
    "Parker",
    "Hayden",
    "Emerson",
    "Reese",
    "Sawyer",
    "Finley",
    "Dakota",
    "Skyler",
    "Kendall",
    "Logan",
    "Peyton",
    "Blake",
    "Cameron",
]
LAST_NAMES = [
    "Alder",
    "Brook",
    "Calder",
    "Dalton",
    "Ellison",
    "Fairbank",
    "Garrison",
    "Hollis",
    "Ingram",
    "Jarvis",
    "Kessler",
    "Lowry",
    "Mercer",
    "Norwood",
    "Oakley",
    "Pryor",
    "Quill",
    "Radley",
    "Sutton",
    "Thorne",
]
DOMAIN_WORDS_A = [
    "north",
    "blue",
    "iron",
    "quiet",
    "bright",
    "summit",
    "harbor",
    "cedar",
    "lumen",
    "vector",
    "atlas",
    "delta",
    "orbit",
    "prism",
    "signal",
    "tidal",
]
DOMAIN_WORDS_B = [
    "labs",
    "works",
    "data",
    "stack",
    "cloud",
    "systems",
    "ai",
    "logic",
    "metrics",
    "ops",
    "grid",
    "forge",
    "flow",
    "scale",
    "core",
    "base",
]


def quarter_index(d: np.ndarray) -> np.ndarray:
    """0-based dataset quarter for an array of numpy datetime64[D]."""
    years = d.astype("datetime64[Y]").astype(int) + 1970
    months = d.astype("datetime64[M]").astype(int) % 12
    return (years - START_DATE.year) * 4 + months // 3


def lognormal(rng: np.random.Generator, median: np.ndarray | float, sigma: float, size: int) -> np.ndarray:
    return np.asarray(median) * np.exp(rng.normal(0.0, sigma, size))


def build_reps(rng: np.random.Generator) -> pd.DataFrame:
    rows = []
    name_pool = [(first, last) for first in FIRST_NAMES for last in LAST_NAMES]
    order = rng.permutation(len(name_pool))
    k = 0
    for (segment, region), plan in POD_PLAN.items():
        for i in range(plan["n"]):
            first, last = name_pool[order[k]]
            k += 1
            # Roughly one ramping rep per pod of five or more.
            ramping = plan["n"] >= 5 and i == plan["n"] - 1
            tenure = int(rng.integers(2, 6)) if ramping else int(rng.integers(8, 48))
            rows.append(
                dict(
                    rep_id=f"R-{SEGMENT_CODE[segment]}-{region.upper()}-{i + 1:02d}",
                    rep_name=f"{first} {last}",
                    segment_focus=segment,
                    region=region,
                    ramp_status="Ramping" if ramping else "Ramped",
                    tenure_months=tenure,
                    max_active_opps_capacity=plan["cap"],
                )
            )
    return pd.DataFrame(rows)


def build_accounts(rng: np.random.Generator) -> pd.DataFrame:
    n = N_ACCOUNTS
    seg = rng.choice(SEGMENTS, size=n, p=SEGMENT_MIX)
    region = np.empty(n, dtype=object)
    band = np.empty(n, dtype=object)
    for s in SEGMENTS:
        m = seg == s
        region[m] = rng.choice(REGIONS, size=m.sum(), p=REGION_MIX[s])
        band[m] = rng.choice(EMPLOYEE_BANDS[s], size=m.sum())

    span = (AS_OF_DATE - START_DATE).days
    days = np.datetime64(START_DATE) + np.arange(span + 1).astype("timedelta64[D]")
    weight = np.where(quarter_index(days) == SEASONAL_QUARTER, SEASONAL_SIGNUP_LIFT, 1.0)
    signup = rng.choice(days, size=n, p=weight / weight.sum())
    signup[-1] = np.datetime64(AS_OF_DATE)  # anchor the snapshot date

    is_ai = seg == "AI_Native"
    # A minority of sales-led accounts are AI-native companies as well.
    sales_led = np.isin(seg, ["Mid_Market", "Enterprise"])
    is_ai = is_ai | (sales_led & (rng.random(n) < 0.08))

    ids = np.array([f"A{i:05d}" for i in range(1, n + 1)])
    domain = np.array(
        [
            f"{DOMAIN_WORDS_A[a]}{DOMAIN_WORDS_B[b]}-{i:05d}.example"
            for i, a, b in zip(
                range(1, n + 1),
                rng.integers(0, len(DOMAIN_WORDS_A), n),
                rng.integers(0, len(DOMAIN_WORDS_B), n),
                strict=False,
            )
        ]
    )
    return pd.DataFrame(
        dict(
            account_id=ids,
            company_domain=domain,
            segment=seg,
            region=region,
            signup_date=signup,
            employee_band=band,
            is_ai_native=is_ai,
        )
    )


def simulate_funnel(rng: np.random.Generator, acc: pd.DataFrame) -> pd.DataFrame:
    """Simulate step progression, PQL telemetry and ownership per account."""
    n = len(acc)
    seg = acc["segment"].to_numpy()
    signup = acc["signup_date"].to_numpy().astype("datetime64[D]")
    q = quarter_index(signup)

    reached2 = rng.random(n) < P_STEP2
    p3 = np.full(n, P_STEP3_BASE)
    degraded = np.isin(seg, ["PLG_Self_Serve", "Mid_Market"]) & (q >= 1)
    p3[degraded] = P_STEP3_DEGRADED
    p3[q == SEASONAL_QUARTER] -= SEASONAL_STEP3_DIP
    # Cohort-level noise so measured rates scatter around their targets.
    jitter = {(s, k): rng.normal(0.0, STEP_RATE_NOISE_SD) for s in SEGMENTS for k in range(6)}
    p3 += np.array([jitter[(s, min(int(k), 5))] for s, k in zip(seg, q, strict=False)])
    reached3 = reached2 & (rng.random(n) < p3)

    is_pql = (seg == "AI_Native") & reached3 & (rng.random(n) < AI_PQL_RATE)
    p4 = np.where(is_pql, P_STEP4["pql"], P_STEP4["default"])
    reached4 = reached3 & (rng.random(n) < p4)

    # Ownership: sales-led segments are fully owned; AI_Native is partially
    # owned; PLG_Self_Serve sits in the self-serve nurture queue.
    owned = np.isin(seg, ["Mid_Market", "Enterprise"])
    ai_owned_draw = rng.random(n)
    owned |= (seg == "AI_Native") & is_pql & (ai_owned_draw < PQL_ASSIGNED_RATE)
    owned |= (seg == "AI_Native") & ~is_pql & (ai_owned_draw < AI_NON_PQL_ASSIGNED_RATE)

    p5 = np.array([P_STEP5[s] for s in seg])
    p5[is_pql & owned] = P_STEP5["pql_assigned"]
    p5[is_pql & ~owned] = P_STEP5["pql_unassigned"]
    reached5 = reached4 & (rng.random(n) < p5)

    # Step timing (days after the previous step).
    d2 = rng.integers(0, 4, n)
    d3 = rng.integers(1, 15, n)
    d4 = rng.integers(3, 31, n)
    cycle_median = np.array([CYCLE_MEDIAN[s] for s in seg], dtype=float)
    cycle_median[is_pql] = CYCLE_MEDIAN["AI_Native"] / PQL_VELOCITY_LIFT
    cycle = np.maximum(5, np.round(lognormal(rng, cycle_median, 0.35, n))).astype(int)

    t1 = signup
    t2 = t1 + d2.astype("timedelta64[D]")
    t3 = t2 + d3.astype("timedelta64[D]")
    t4 = t3 + d4.astype("timedelta64[D]")
    t5 = t4 + cycle.astype("timedelta64[D]")
    as_of = np.datetime64(AS_OF_DATE)
    reached2 &= t2 <= as_of
    reached3 &= reached2 & (t3 <= as_of)
    reached4 &= reached3 & (t4 <= as_of)
    reached5 &= reached4 & (t5 <= as_of)
    is_pql &= reached3

    out = acc.copy()
    out["max_step"] = 1 + reached2.astype(int) + reached3 + reached4 + reached5
    out["is_pql"] = is_pql
    out["owned"] = owned
    out["t1"], out["t2"], out["t3"], out["t4"], out["t5"] = t1, t2, t3, t4, t5
    out["cycle_days"] = cycle
    return out


def build_telemetry(rng: np.random.Generator, f: pd.DataFrame) -> pd.DataFrame:
    """Latest-snapshot usage telemetry. Only PQL accounts clear both PQL gates."""
    n = len(f)
    pql = f["is_pql"].to_numpy()
    activated = f["max_step"].to_numpy() >= 3
    seg = f["segment"].to_numpy()

    devs = rng.integers(1, 3, n)  # pre-activation: one or two evaluators
    prev = np.zeros(n)
    growth = np.zeros(n)

    # Activated non-PQL: fail at least one PQL gate.
    act_np = activated & ~pql
    devs_np = rng.integers(1, 15, n)
    growth_np = rng.uniform(-0.30, 1.60, n)
    fail_devs = rng.random(n) < 0.5
    devs_np = np.where(fail_devs, rng.integers(1, 3, n), devs_np)
    growth_np = np.where(~fail_devs, rng.uniform(-0.30, 0.49, n), growth_np)
    # Non-AI self-serve accounts can show strong usage without being AI PQLs.
    non_ai_strong = act_np & (seg == "PLG_Self_Serve") & (rng.random(n) < 0.15)
    devs_np = np.where(non_ai_strong, rng.integers(3, 12, n), devs_np)
    growth_np = np.where(non_ai_strong, rng.uniform(0.5, 1.5, n), growth_np)

    devs = np.where(act_np, devs_np, devs)
    growth = np.where(act_np, growth_np, growth)
    # Decoy: AI_Native accounts run more API traffic than PLG accounts for
    # reasons unrelated to intent. Pooled, high volume looks predictive of
    # conversion; within a segment it carries no signal.
    vol_median = np.where(seg == "AI_Native", 15_000, 2_500)
    prev = np.where(act_np, np.round(lognormal(rng, vol_median, 0.7, n)), prev)

    devs = np.where(pql, rng.integers(3, 26, n), devs)
    growth = np.where(pql, rng.uniform(0.50, 2.50, n), growth)
    prev = np.where(pql, np.round(lognormal(rng, 12_000, 0.8, n)), prev)

    calls = np.round(prev * (1.0 + growth))
    calls = np.where(activated, np.maximum(calls, 0), 0)
    prev = np.where(activated, prev, 0)
    # Guard the >=50% gate against rounding for PQLs and keep non-PQLs below it.
    calls = np.where(pql, np.maximum(calls, np.ceil(prev * 1.5)), calls)
    fails_growth = act_np & (devs >= 3) & (f["is_ai_native"].to_numpy())
    calls = np.where(fails_growth, np.minimum(calls, np.floor(prev * 1.49)), calls)

    out = f.copy()
    out["devs_latest"] = devs.astype(int)
    out["api_latest"] = calls.astype(int)
    out["api_prev_latest"] = prev.astype(int)
    return out


def build_events(f: pd.DataFrame) -> pd.DataFrame:
    frames = []
    max_step = f["max_step"].to_numpy()
    for k, step in enumerate(STEPS, start=1):
        m = max_step >= k
        sub = f.loc[m]
        is_last = sub["max_step"].to_numpy() == k
        # Earlier events carry a smaller usage snapshot; the last event carries
        # the latest telemetry used for PQL scoring.
        scale = 0.6 ** (sub["max_step"].to_numpy() - k)
        api = np.where(k >= 3, np.round(sub["api_latest"].to_numpy() * scale), 0)
        api_prev = np.where(k >= 3, np.round(sub["api_prev_latest"].to_numpy() * scale), 0)
        devs = np.where(
            is_last,
            sub["devs_latest"].to_numpy(),
            np.maximum(1, np.round(sub["devs_latest"].to_numpy() * scale)),
        )
        frames.append(
            pd.DataFrame(
                dict(
                    account_id=sub["account_id"].to_numpy(),
                    event_ts=pd.to_datetime(sub[f"t{k}"].to_numpy()) + pd.to_timedelta((k * 3 + 9) % 24, unit="h"),
                    step_name=step,
                    weekly_active_devs=devs.astype(int),
                    api_calls_7d=api.astype(int),
                    api_calls_prev_7d=api_prev.astype(int),
                )
            )
        )
    ev = pd.concat(frames, ignore_index=True)
    ev = ev.sort_values(["event_ts", "account_id", "step_name"], kind="mergesort").reset_index(drop=True)
    ev.insert(0, "event_id", [f"E{i:07d}" for i in range(1, len(ev) + 1)])
    return ev


def assign_owners(rng: np.random.Generator, f: pd.DataFrame, reps: pd.DataFrame) -> pd.Series:
    owner = pd.Series([None] * len(f), index=f.index, dtype=object)
    for (segment, region), pod in reps.groupby(["segment_focus", "region"]):
        m = f["owned"] & (f["segment"] == segment) & (f["region"] == region)
        ids = pod["rep_id"].to_numpy()
        owner[m] = ids[rng.integers(0, len(ids), m.sum())]
    return owner


def solve_pod_quota(target_remaining: float, qtd_won: np.ndarray, quota_factor: np.ndarray) -> int:
    """Full-rep quarterly quota (rounded to $5k) whose pod remaining quota,
    sum(max(factor * quota - qtd_won, 0)), matches the coverage target."""

    def remaining(q: float) -> float:
        return float(np.maximum(quota_factor * round(q / 5_000) * 5_000 - qtd_won, 0).sum())

    lo, hi = 0.0, 50_000_000.0
    for _ in range(80):
        mid = (lo + hi) / 2
        if remaining(mid) < target_remaining:
            lo = mid
        else:
            hi = mid
    return int(round(hi / 5_000) * 5_000)


def build_opportunities(
    rng: np.random.Generator, f: pd.DataFrame, reps: pd.DataFrame
) -> tuple[pd.DataFrame, pd.DataFrame]:
    as_of = np.datetime64(AS_OF_DATE)
    q_start = np.datetime64(CURRENT_QUARTER_START)

    # 1. Closed_Won: every paid conversion is a won opportunity.
    won = f.loc[f["max_step"] == 5].copy()
    seg = won["segment"].to_numpy()
    acv = lognormal(rng, np.array([ACV_MEDIAN[s] for s in seg], dtype=float), 0.50, len(won))
    # PQL ACV is anchored to the realized median of non-PQL product-led wins.
    plg_universe = np.isin(seg, ["PLG_Self_Serve", "AI_Native"])
    non_pql_median = np.median(acv[plg_universe & ~won["is_pql"].to_numpy()])
    pql = won["is_pql"].to_numpy()
    lift = np.where(won["owned"].to_numpy(), PQL_ACV_LIFT_OWNED, PQL_ACV_LIFT_NURTURE)
    acv[pql] = lognormal(rng, lift[pql] * non_pql_median, 0.40, pql.sum())
    won_opps = pd.DataFrame(
        dict(
            account_id=won["account_id"].to_numpy(),
            rep_id=won["owner_rep_id"].to_numpy(),
            created_date=won["t4"].to_numpy(),
            close_date=won["t5"].to_numpy(),
            stage="Closed_Won",
            acv_usd=np.round(acv, -2),
            sales_cycle_days=won["cycle_days"].to_numpy(),
            segment_at_creation=seg,
        )
    )

    lost_frames, open_frames, quota_rows = [], [], []
    won_accounts = set(won["account_id"])
    rep_won = won_opps.dropna(subset=["rep_id"])
    for (segment, region), plan in POD_PLAN.items():
        # Pod targets carry noise so realized metrics scatter around plan.
        plan = {
            **plan,
            "win": plan["win"] * rng.uniform(0.95, 1.05),
            "coverage": plan["coverage"] * rng.uniform(0.96, 1.04),
        }
        pod_reps = reps.loc[(reps["segment_focus"] == segment) & (reps["region"] == region), "rep_id"].to_numpy()
        book = f.loc[(f["owner_rep_id"].isin(pod_reps)) & (~f["account_id"].isin(won_accounts)) & (f["max_step"] >= 2)]
        pod_won = rep_won.loc[rep_won["rep_id"].isin(pod_reps)]

        # 2. Closed_Lost: sized so the pod's historical win rate hits target.
        n_lost = int(round(len(pod_won) * (1 - plan["win"]) / plan["win"]))
        lost_pick = book.sample(n=min(n_lost, len(book)), random_state=int(rng.integers(1e9)))
        close = pod_won["close_date"].to_numpy()[rng.integers(0, len(pod_won), len(lost_pick))]
        close = close.astype("datetime64[D]") + rng.integers(-20, 21, len(lost_pick)).astype("timedelta64[D]")
        close = np.minimum(close, as_of)
        aging = 1.8 if (segment, region) == ("Mid_Market", "East") else 1.0
        cyc = np.maximum(10, np.round(lognormal(rng, CYCLE_MEDIAN[segment] * aging, 0.40, len(lost_pick)))).astype(int)
        lost_frames.append(
            pd.DataFrame(
                dict(
                    account_id=lost_pick["account_id"].to_numpy(),
                    rep_id=lost_pick["owner_rep_id"].to_numpy(),
                    created_date=close - cyc.astype("timedelta64[D]"),
                    close_date=close,
                    stage="Closed_Lost",
                    acv_usd=np.round(lognormal(rng, ACV_MEDIAN[segment], 0.50, len(lost_pick)), -2),
                    sales_cycle_days=cyc,
                    segment_at_creation=segment,
                )
            )
        )

        # 3. Open pipeline: opp count set by target utilization, quota set so
        #    pod coverage (open pipeline / remaining quota) hits target.
        remaining_book = book.loc[~book["account_id"].isin(lost_pick["account_id"])]
        pod_pipeline = 0.0
        rep_qtd: list[float] = []
        used = set()
        for rep_id in pod_reps:
            n_open = max(1, int(round(plan["cap"] * plan["util"] * rng.uniform(0.9, 1.1))))
            cand = remaining_book.loc[
                (remaining_book["owner_rep_id"] == rep_id) & (~remaining_book["account_id"].isin(used))
            ]
            pick = cand.sample(n=min(n_open, len(cand)), random_state=int(rng.integers(1e9)))
            used.update(pick["account_id"])
            k = len(pick)
            acv_med = np.full(k, float(ACV_MEDIAN[segment]))
            acv_med[pick["is_pql"].to_numpy()] = PQL_ACV_LIFT_OWNED * non_pql_median
            o_acv = np.round(lognormal(rng, acv_med, 0.45, k), -2)
            age = rng.integers(45, 220, k) if (segment, region) == ("Mid_Market", "East") else rng.integers(5, 80, k)
            created = np.maximum(
                as_of - age.astype("timedelta64[D]"), pick["signup_date"].to_numpy().astype("datetime64[D]")
            )
            stage_p = [0.30, 0.45, 0.25] if segment == "Enterprise" else [0.40, 0.45, 0.15]
            open_frames.append(
                pd.DataFrame(
                    dict(
                        account_id=pick["account_id"].to_numpy(),
                        rep_id=rep_id,
                        created_date=created,
                        close_date=as_of + rng.integers(14, 120, k).astype("timedelta64[D]"),
                        stage=rng.choice(["Prospecting", "Discovery", "Security_Review"], size=k, p=stage_p),
                        acv_usd=o_acv,
                        sales_cycle_days=pd.array([pd.NA] * k, dtype="Int64"),
                        segment_at_creation=segment,
                    )
                )
            )
            pod_pipeline += o_acv.sum()
            rep_qtd.append(
                pod_won.loc[
                    (pod_won["rep_id"] == rep_id)
                    & (pod_won["close_date"].to_numpy().astype("datetime64[D]") >= q_start),
                    "acv_usd",
                ].sum()
            )
        quota = solve_pod_quota(
            target_remaining=pod_pipeline / plan["coverage"],
            qtd_won=np.array(rep_qtd),
            quota_factor=np.where(reps.set_index("rep_id").loc[pod_reps, "ramp_status"] == "Ramping", 0.5, 1.0),
        )
        quota_rows.append(dict(segment=segment, region=region, quota=quota))

    opps = pd.concat([won_opps, *lost_frames, *open_frames], ignore_index=True)
    opps["created_date"] = pd.to_datetime(opps["created_date"]).dt.date
    opps["close_date"] = pd.to_datetime(opps["close_date"]).dt.date
    opps["sales_cycle_days"] = opps["sales_cycle_days"].astype("Int64")
    opps = opps.sort_values(["created_date", "account_id", "stage"], kind="mergesort").reset_index(drop=True)
    opps.insert(0, "opp_id", [f"O{i:06d}" for i in range(1, len(opps) + 1)])
    return opps, pd.DataFrame(quota_rows)


def generate(db_path: Path = DEFAULT_DB, seed: int = SEED) -> Path:
    rng = np.random.default_rng(seed)
    reps = build_reps(rng)
    acc = build_accounts(rng)
    f = simulate_funnel(rng, acc)
    f = build_telemetry(rng, f)
    f["owner_rep_id"] = assign_owners(rng, f, reps)
    events = build_events(f)
    opps, quotas = build_opportunities(rng, f, reps)

    reps = reps.merge(quotas, left_on=["segment_focus", "region"], right_on=["segment", "region"])
    # Ramping reps carry half quota.
    reps["quarterly_quota_usd"] = np.where(reps["ramp_status"] == "Ramping", reps["quota"] * 0.5, reps["quota"]).astype(
        int
    )
    reps = reps[
        [
            "rep_id",
            "rep_name",
            "segment_focus",
            "region",
            "quarterly_quota_usd",
            "ramp_status",
            "tenure_months",
            "max_active_opps_capacity",
        ]
    ]

    accounts = f[
        [
            "account_id",
            "company_domain",
            "segment",
            "region",
            "signup_date",
            "employee_band",
            "is_ai_native",
            "owner_rep_id",
        ]
    ].copy()
    accounts["signup_date"] = pd.to_datetime(accounts["signup_date"]).dt.date

    db_path = Path(db_path)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    # Build into a file of this process and thread, then move it into place in one step,
    # so two first-time visitors building at once never write to the same database.
    tmp_path = db_path.with_name(f"{db_path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    if tmp_path.exists():
        tmp_path.unlink()
    con = duckdb.connect(str(tmp_path))
    try:
        for name, df in [("reps", reps), ("accounts", accounts), ("product_events", events), ("opportunities", opps)]:
            con.register("df_view", df)
            con.execute(f"CREATE TABLE {name} AS SELECT * FROM df_view")
            con.unregister("df_view")
        con.execute("ALTER TABLE opportunities ALTER acv_usd TYPE DECIMAL(12, 2)")
        con.execute("ALTER TABLE reps ALTER quarterly_quota_usd TYPE DECIMAL(12, 2)")
        con.execute("ALTER TABLE accounts ALTER signup_date TYPE DATE")
        con.execute("CHECKPOINT")
    finally:
        con.close()
    os.replace(tmp_path, db_path)
    return db_path


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--db", type=Path, default=DEFAULT_DB, help="output DuckDB path")
    args = parser.parse_args()
    path = generate(args.db)
    con = duckdb.connect(str(path), read_only=True)
    for t in ["accounts", "product_events", "opportunities", "reps"]:
        n = con.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
        print(f"{t:<16} {n:>9,} rows")
    con.close()
    print(f"Wrote {path}")


if __name__ == "__main__":
    main()
