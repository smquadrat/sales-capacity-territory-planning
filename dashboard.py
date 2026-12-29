"""Sales capacity and territory planning: where should next quarter's reps and leads go?

Run locally:
    streamlit run dashboard.py

One question on one screen, then Assumptions, Evidence and Method. The app builds
data/gtm.duckdb on first start if it is missing, runs the SQL files in sql/ against it and
re-solves the capacity optimizer when an input changes. Audits, SQL text, hiring scenarios and
the full test design live in the README and the repository.
"""

from __future__ import annotations

import importlib.util
import math
import threading
from pathlib import Path
from typing import Any

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from model import DB_PATH, REPO_ROOT, connect, run_sql_file
from model.benchmark import benchmark
from model.capacity_optimizer import OptimizerInputs, load_inputs, optimize
from model.evidence import COMPANY_EVIDENCE as CE
from model.evidence import NULL_EVIDENCE as NE
from model.evidence import RANGE_EVIDENCE as RE
from model.narrative import (
    MILLIONS,
    QUARTER,
    bridge_unit,
    flip_line,
    money,
    money_range,
    pct,
    plan_numbers,
    reconciled,
    result_line,
    routing_flip,
)
from model.scenarios import MODEL_LIMITATIONS, phased_plan, routing_fill, sensitivity
from ui import theme as T
from ui.sales_fields import FIELDS, defaults, settings_and_inputs
from ui.state import clear_all, current, load_values, render


def join_and(items: list[str]) -> str:
    """A, B and C, with no comma before and."""
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + " and " + items[-1]


APP_NAME = "Sales capacity and territory planning"
SITE = "https://sebastianquadrat.com"
REPO = "https://github.com/smquadrat/sales-capacity-territory-planning"
LINKS = [
    ("Model page", f"{SITE}/work/#territory"),
    ("Essay", f"{SITE}/writing/ai-shows-where-sales-time-changes-the-outcome/"),
    ("Code on GitHub", REPO),
    ("Deal review", "https://inference-cost-pricing.streamlit.app/?ref=sales-app"),
    ("Unit pricing", "https://unit-pricing-model.streamlit.app/?ref=sales-app"),
]
GENERATOR_PATH = REPO_ROOT / "data" / "generate_synthetic_gtm.py"
TREATED = ["PLG_Self_Serve", "Mid_Market"]
SNAPSHOT = "2026-05-15"
SEG_LABEL = {"PLG_Self_Serve": "PLG", "Mid_Market": "Mid-Market", "Enterprise": "Enterprise", "AI_Native": "AI-native"}
SENS_LABEL = {
    "Pod win rates": "Pod win rates",
    "Won ACV": "Deal size",
    "AE-owned Tier 1 conversion": "Rep-owned conversion",
    "Transfer ramp (qtr 1 productivity)": "Moved-rep productivity",
    "Overflow win-rate decay": "Win rate past the cap",
    "Whitespace qualification rate": "Whitespace that qualifies",
}

st.set_page_config(page_title=APP_NAME, layout="wide")
st.html(T.CSS)


def _minus(x: float) -> str:
    """One decimal with a true minus sign."""
    return f"{x:.1f}".replace("-", "−")


def pod_label(pod: str) -> str:
    seg, region = pod.split(" / ")
    return f"{SEG_LABEL.get(seg, seg)} {region}"


def show_table(df: pd.DataFrame) -> None:
    """A table on wide screens and one card per row on phones, so nothing clips at 390 px."""
    flat = df.reset_index()
    rows = [{str(k): str(v) for k, v in r.items()} for r in flat.to_dict("records")]
    st.html(T.table_and_cards(rows, [str(c) for c in flat.columns[1:]]))


# --------------------------------------------------------------------------
# Data and model, cached on their inputs
# --------------------------------------------------------------------------


@st.cache_resource
def _warehouse_lock() -> threading.Lock:
    # One lock for every session in this process, so the warehouse is built once.
    return threading.Lock()


def ensure_warehouse() -> Path:
    if not Path(DB_PATH).exists():
        with _warehouse_lock():
            if not Path(DB_PATH).exists():
                spec = importlib.util.spec_from_file_location("generate_synthetic_gtm", GENERATOR_PATH)
                generator = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(generator)
                with st.spinner("Building the synthetic company (first visit, a few seconds)"):
                    generator.generate(DB_PATH)
    return Path(DB_PATH)


@st.cache_data(show_spinner=False)
def query_file(filename: str) -> dict[str, pd.DataFrame]:
    con = connect(ensure_warehouse())
    try:
        return run_sql_file(con, filename)
    finally:
        con.close()


@st.cache_resource(show_spinner=False)
def measured_inputs() -> OptimizerInputs:
    con = connect(ensure_warehouse())
    try:
        return load_inputs(con)
    finally:
        con.close()


def _model(key: tuple, hires: int = 0) -> tuple:
    return settings_and_inputs(dict(key), measured_inputs(), extra_hires=hires)


@st.cache_data(show_spinner=False, max_entries=256)
def cached_plan(key: tuple, hires: int = 0):  # noqa: ANN201
    s, i = _model(key, hires)
    r = optimize(i, s)
    return r, phased_plan(i, s, r)


@st.cache_data(show_spinner=False, max_entries=256)
def cached_flip(key: tuple):  # noqa: ANN201
    s, i = _model(key)
    return routing_flip(i, s)


@st.cache_data(show_spinner=False, max_entries=64)
def cached_sensitivity(key: tuple) -> pd.DataFrame:
    s, i = _model(key)
    return sensitivity(i, s)


@st.cache_data(show_spinner=False)
def cached_benchmark() -> pd.DataFrame:
    return benchmark(measured_inputs())


# --------------------------------------------------------------------------
# Callbacks: every programmatic change runs here, before widgets are drawn
# --------------------------------------------------------------------------


def on_reset() -> None:
    """Back to the first load, with the defaults written into every input so none keeps an edit."""
    clear_all()
    load_values(FIELDS, dflt)


def assumptions_tab(top_html: str, end_html: str = "") -> None:
    """Every value the case sets, editable, under the result or the message that replaces it. `end_html` repeats a
    message just above Reset, where a change near the bottom of the tab is made."""
    with tabs[1]:
        if not tabs[1].open:
            return
        st.html(top_html)
        st.html(
            T.note(
                f"These values are set for this case. Change any of them and the result above updates. Headcount stays "
                f"at {inputs0.current_headcount}."
            )
        )
        fs = [f for f in FIELDS if f.where == "tab"]
        for j in range(0, len(fs), 3):
            for col, f in zip(st.columns(3), fs[j : j + 3], strict=False):
                render(f, dflt, col)
        if end_html:
            st.html(end_html)
        st.button("Reset these assumptions", on_click=on_reset_assumptions, key="reset_assumptions")


def on_reset_assumptions() -> None:
    load_values([f for f in FIELDS if f.where == "tab"], dflt)


NEXT_STEP = (
    "With real data, I would first run a month-long routing holdout to measure how much a rep adds to a Tier 1 lead, "
    "since the routing step rests on that number."
)


def pod_why(pod: str, caps: pd.DataFrame, giving: bool) -> str:
    """One clause per pod from the capacity SQL: why reps leave it or join it."""
    r = caps.loc[pod]
    deal = f"{pct(r['win_rate_ttm'], 0)} win rate on a {money(r['median_won_acv_usd'])} median deal"
    # Plain words for the SQL measures: load is open deals over what the reps can work, coverage is open pipeline
    # over the quota still to close.
    load = f"reps hold {r['opp_load_pct']:.1f} times the deals they can work, {deal}"
    if giving and r["pod_status"] == "OVER_ALLOCATED":
        return load
    if pd.isna(r["pipeline_coverage"]):
        return load
    # Where load is not the reason, the pod's win rate and deal size are, so they come first.
    return f"{deal}, open pipeline {r['pipeline_coverage']:.1f} times the quota left to close"


# --------------------------------------------------------------------------
# Page
# --------------------------------------------------------------------------

ensure_warehouse()
inputs0 = measured_inputs()
dflt = defaults(inputs0)
st.html(T.header(APP_NAME, [LINKS[0], LINKS[2]]))
tabs = st.tabs(["Plan", "Assumptions", "Evidence", "Method"], key="tab", on_change="rerun")

with tabs[0]:
    st.html(
        T.title(
            APP_NAME,
            f"For a sales leader: where should next quarter’s reps and leads go? A company with "
            f"{inputs0.current_headcount} reps, data as of May 15, 2026, planning {QUARTER}.",
        )
    )
    result_area = st.container()
    left, right = st.columns([1, 2], gap="medium")

    with left, st.container(border=True):
        values: dict[str, Any] = {}
        for group, tag in (
            ("Plan limits", "policy"),
            ("Tier 1 conversion", "measured, adjustable"),
            ("Ramp", "assumption"),
        ):
            st.html(T.group_label(group, tag))
            fs = [f for f in FIELDS if f.where == "bench" and f.group == group]
            for f in fs:
                values[f.key] = render(f, dflt)
            if group == "Tier 1 conversion":
                gap_slot = st.empty()
        fixed_slot = st.empty()
        st.button("Reset", on_click=on_reset, width="stretch")

    for f in FIELDS:
        if f.key not in values:
            values[f.key] = current(f, dflt)
    key = tuple(sorted(values.items()))
    try:
        res, phased = cached_plan(key)
    except RuntimeError:
        message = "No plan fits these inputs together. Undo the last change or press Reset."
        box = T.problem_block(message, "The plan, numbers and charts come back as soon as a plan fits these inputs.")
        with result_area:
            st.html(box)
        assumptions_tab(box, end_html=box)
        # Evidence and Method read the plan too, so they say the same instead of staying blank.
        for later in (tabs[2], tabs[3]):
            with later:
                if later.open:
                    st.html(T.problem_block(message, "This tab shows once a plan fits these inputs."))
        st.html(T.footer("", LINKS))
        st.stop()
    settings, inputs = _model(key)
    n = plan_numbers(res, phased)
    line = result_line(n)
    flip = cached_flip(key)
    flip_text = flip_line(flip, settings.pql_capture, inputs.tier1_ae_conversion)

    gap = values["ae"] - values["ss"]
    gap_slot.html(
        T.derived(
            f"Gap: {gap:+.1f} points. Deal size ${inputs.tier1_ae_median_acv / 1e3:.1f}K with a rep, "
            f"${inputs.tier1_self_serve_median_acv / 1e3:.1f}K without. Measured, but reps chose which leads to own, "
            "so part of the gap may be selection."
        )
    )

    fq = query_file("01_activation_funnel.sql")
    pq = query_file("02_pql_scoring.sql")
    cq = query_file("03_rep_capacity_model.sql")
    pods_cap = cq["pod_capacity"].set_index("pod")
    fill = routing_fill(pq["unassigned_tier1_queue"], pq["threshold_curve"], res.pql_routed)
    share_up = float(phased["share_positive"].iloc[0]) if phased is not None and len(phased) else None

    fixed_slot.html(
        T.note(
            f"Set for this example: headcount {inputs0.current_headcount}, pods keep at least {values['floor']:.0f}% "
            f"of today’s reps, bookings capped at {values['attain']:.0f}% of quota. Change these and more on the "
            "Assumptions tab."
        )
    )
    changed = [f for f in FIELDS if f.where == "tab" and abs(values[f.key] - dflt[f.key]) > 1e-9]
    n_changed = f" · {len(changed)} assumption{'s' if len(changed) > 1 else ''} changed" if changed else ""
    # The terms are defined above the result, so the label line only says when the case has been changed.
    settings_line = n_changed.lstrip(" ·")
    how_desk, how_phone = T.how_block(
        "Terms used here",
        [
            "A <b>pod</b> is a team of reps covering one segment and region. A <b>Tier 1 lead</b> is a signup that shows "
            "all three signs of buying intent the model scores: three or more active developers, fast-growing API use "
            "and an AI-native fit. It is <b>routable</b> when it has no rep, has not paid and signed up in the last 180 "
            f"days. The <b>deal cap</b> is the most open deals one rep can work, {values['sla']} here.",
        ],
    )
    with result_area:
        # One element, so the page adds no gap between the parts (the phone copy of the terms is hidden on desktop).
        st.html(
            how_desk
            + T.result_block(line.chip, line.tone, line.sentence, flip_text, settings_line, "", settings_line)
            + how_phone
        )

    with right:
        routed_basis = (
            f"of {n.routable} routable, top scores down to {fill['lowest_score']}"
            if fill["routed"]
            else f"of {n.routable} routable Tier 1 leads"
        )
        donors = res.pod_plan.loc[res.pod_plan["shift"] < 0, "segment_focus"].map(SEG_LABEL).unique().tolist()
        moved_from = f"of {n.headcount}, out of {join_and(donors)}" if n.reps_moved and donors else f"of {n.headcount}"
        share_shown = (
            "more than 99%"
            if share_up is not None and share_up >= 0.995
            else pct(share_up, 0)
            if share_up is not None
            else ""
        )
        gain_basis = f"above today in {share_shown} of 2,000 simulated quarters" if share_up is not None else ""
        st.html(
            T.kpi_grid(
                [
                    (f"{QUARTER} new ARR", money(n.plan), f"from {money(n.current)} today", False),
                    ("Gain", money(n.gain, signed=True), gain_basis, n.gain < -0.5),
                    ("Reps moved", f"{n.reps_moved}", moved_from, False),
                    ("Leads routed", f"{n.routed}", routed_basis, False),
                ]
            )
        )
        # In the Gain box's unit ($M from $1M up, $K below), rounded so the steps add up to the change shown.
        unit = bridge_unit([n.cap_step, n.move_step, n.route_step])
        shown, total_m = reconciled([n.cap_step, n.move_step, n.route_step], unit)
        labels = ["Deal cap", "Rep moves", "Routing", "Net change"]
        vals = [*shown, total_m]
        back = "more than make it back" if total_m > 0 else ("make it back" if total_m == 0 else "do not make it back")
        st.html(
            T.chart_title(
                f"Change in projected new ARR for {QUARTER}, against today’s {money(n.current)}",
                "Today reps work deals past what they can carry, at half the win rate. The plan caps each rep at "
                f"{values['sla']} open deals, so it drops that work first. Moving reps and routing leads {back}.",
            )
        )
        # A waterfall: each lever starts where the previous one ended, so the bars walk from today to the plan.
        fig = go.Figure(
            go.Waterfall(
                x=labels,
                y=vals,
                measure=["relative", "relative", "relative", "total"],
                increasing=dict(marker=dict(color=T.GREY)),
                decreasing=dict(marker=dict(color=T.LIGHT)),
                totals=dict(marker=dict(color=T.INK)),
                connector=dict(line=dict(color=T.RULE, width=1)),
                text=[("up to<br>" if i == 2 and v > 0 else "") + unit.fmt(v, signed=True) for i, v in enumerate(vals)],
                textposition="outside",
                textfont=dict(color=T.INK),
                cliponaxis=False,
                constraintext="none",
                hovertemplate="%{x}: %{y:$,." + str(unit.places) + "f}" + unit.suffix + "<extra></extra>",
            )
        )
        levels = [0.0]
        for v in vals[:3]:
            levels.append(levels[-1] + v)
        levels.append(total_m)
        span = (max(levels) - min(min(levels), 0.0)) or 1
        T.base_layout(fig, height=220, showlegend=False)
        fig.update_layout(margin=dict(l=10, r=10, t=10, b=6))
        fig.update_xaxes(tickangle=0)
        # Room above the tallest bar and below the lowest for their labels, so nothing clips on a phone.
        lo_y, hi_y = min(min(levels), 0.0) - 0.25 * span, max(levels) + 0.3 * span
        # A round tick step that gives at most five ticks, however wide the swing.
        raw = (hi_y - lo_y) / 5
        mag = 10 ** math.floor(math.log10(raw))
        step = next(m * mag for m in (1, 2, 2.5, 5, 10) if m * mag >= raw)
        ticks = [round(k * step, 6) for k in range(math.floor(lo_y / step), math.ceil(hi_y / step) + 1)]
        ticks = [t_ for t_ in ticks if lo_y <= t_ <= hi_y]
        tick_places = 1 if unit is MILLIONS and step < 1 else 0
        fig.update_yaxes(
            range=[lo_y, hi_y],
            tickvals=ticks,
            ticktext=[
                "$0" if t_ == 0 else ("−" if t_ < 0 else "") + f"${abs(t_):,.{tick_places}f}{unit.suffix}"
                for t_ in ticks
            ],
            title=T.axis_title("Change in new ARR"),
        )
        fig.add_hline(y=0, line=dict(color=T.RULE, width=1))
        st.plotly_chart(fig, config=T.PLOT_CONFIG, width="stretch")

    # ---------------------------------------------------------------- moves, beside the inputs
    with right:
        st.html('<div class="wb-hr"></div>')
        st.html(T.chart_title("Which reps move where", "Each move goes where a rep’s quarter is worth more."))
        mv = res.moves
        if mv.empty:
            st.markdown("No move adds ARR under these inputs, so every rep stays in place.")
        else:
            rows = []
            for r in mv.itertuples():
                frm = "New hire" if r.from_pod == "New hire" else pod_label(r.from_pod)
                to = "Headcount reduction" if r.to_pod == "Headcount reduction" else pod_label(r.to_pod)
                why_from = pod_why(r.from_pod, pods_cap, True) if r.from_pod in pods_cap.index else ""
                why_to = pod_why(r.to_pod, pods_cap, False) if r.to_pod in pods_cap.index else ""
                rows.append(
                    {
                        "From": frm,
                        "To": to,
                        "Reps": str(int(r.reps)),
                        "Why": f"{frm}: {why_from}. {to}: {why_to}." if why_from and why_to else "",
                    }
                )
            st.html(T.table_and_cards(rows, ["To", "Reps", "Why"]))
        st.html(
            T.note(
                "A rep’s quarter is worth about the deals a rep can carry times the win rate times the deal size, so each "
                "move goes where that product is higher and there are open deals or untouched accounts to work. "
                f"On {NE['companies']:.0f} companies with nothing planted, the plan still moves {NE['reps_moved_lo']:.0f} to "
                f"{NE['reps_moved_hi']:.0f} reps toward untouched Enterprise accounts, a {NE['move_gain_lo']:.1f}% to "
                f"{NE['move_gain_hi']:.1f}% gain. Part of any gain from moves therefore comes from the assumed share of untouched "
                "accounts that qualify."
            )
        )
    st.html('<div class="wb-hr"></div>')
    st.markdown("#### Rolling out the moves")
    st.markdown(
        "The solver places reps. The handover decides whether the gain arrives, so I would pair it with three rules. "
        "Moved reps keep their late-stage deals to close and hand the rest to a named colleague on a joint call. Quota "
        "is reset pro rata for the new territory from the move date, with the losing pod’s quota cut to match. Accounts "
        "with a renewal or expansion due this quarter stay with their owner until it closes."
    )
    st.html(T.note(NEXT_STEP))

# --------------------------------------------------------------------------
# Assumptions: the planning limits set for this case, editable, with the result on top
# --------------------------------------------------------------------------

assumptions_tab(
    T.result_block(line.chip, line.tone, line.sentence, "", settings_line, "", f"{QUARTER} · {n.headcount} reps")
)

# --------------------------------------------------------------------------
# Evidence: how the planted problems were found, rendered only when open
# --------------------------------------------------------------------------

with tabs[2]:
    if tabs[2].open:
        qoq, did = fq["step3_qoq"], fq["step3_did"]
        aff = qoq[qoq["segment"].isin(TREATED)]
        first_q = qoq["cohort_quarter"].min()
        pre = aff[aff["cohort_quarter"] == first_q]
        post = aff[aff["cohort_quarter"] > first_q]
        pre_rate = pre["sso_or_api_key"].sum() / pre["workspace_created"].sum()
        post_rate = post["sso_or_api_key"].sum() / post["workspace_created"].sum()
        did_post = did[did["segment"].isin(TREATED) & (did["cohort_quarter"] >= "2025-Q2")]["did_effect_pp"]
        shared = sorted(set(did.loc[did["all_segment_dip"], "cohort_quarter"]))
        t1row = pq["tier_lift"].set_index("pql_tier").loc["Tier 1"]
        decoy = pq["decoy_signal_check"].set_index("scope")
        west = [f"{pods_cap.loc[p, 'pipeline_coverage']:.2f}x" for p in ("AI_Native / West", "Enterprise / West")]
        mme = pods_cap.loc["Mid_Market / East"]
        within = [f"{decoy.loc[s_, 'lift']:.2f}x" for s_ in ("AI_Native", "PLG_Self_Serve")]

        st.markdown("#### Testing the analysis on planted problems")
        st.markdown(
            "The synthetic company has three planted problems and two decoys. The test is whether the SQL finds the "
            "problems and leaves the decoys alone, here and on companies rebuilt from other seeds."
        )
        show_table(
            pd.DataFrame(
                [
                    (
                        "Setup completion drop",
                        "Falls from about 64% to about 41% for PLG and Mid-Market from 2025-Q2",
                        f"{pct(pre_rate)} to {pct(post_rate)}, {-did_post.max():.1f} to {-did_post.min():.1f} points "
                        "net of the control",
                        f"Found in {CE['activation']:.0f}",
                    ),
                    (
                        "High-value leads with no rep",
                        "Close about 2.4x faster at about 2.8x the deal size. About 60% have no rep",
                        f"{t1row['velocity_lift_vs_non_pql']:.1f}x faster, {t1row['acv_lift_vs_non_pql']:.2f}x the deal "
                        f"size, {pct(t1row['unassigned_share'], 0)} with no rep",
                        f"Found in {CE['leads']:.0f}",
                    ),
                    (
                        "Mis-sized territories",
                        "Two West pods at 1.7x to 2.0x coverage. Mid-Market East at 5.4x to 6.0x",
                        f"West pods at {west[0]} and {west[1]}. Mid-Market East at {mme['pipeline_coverage']:.2f}x, "
                        f"reps hold {mme['opp_load_pct']:.1f} times the deals they can work, {pct(mme['win_rate_ttm'], 0)} win rate",
                        f"Found in {CE['territory']:.0f}",
                    ),
                    (
                        "Year-end dip (decoy)",
                        "Lower-intent signups in every segment in 2025-Q4",
                        f"Labeled a dip the whole funnel shared in {', '.join(shared) or 'no quarter'} and netted out",
                        f"Labeled in {CE['dip']:.0f}, never called a break",
                    ),
                    (
                        "API volume (decoy)",
                        "Predicts conversion only when segments are pooled",
                        f"{decoy.loc['Pooled', 'lift']:.2f}x pooled, {within[0]} within AI-native and {within[1]} within "
                        "PLG. Left out of the score",
                        f"Rejected in {CE['api_rejected']:.0f}",
                    ),
                ],
                columns=["Planted", "In the data", "What the analysis reports", f"Of {CE['companies']:.0f} companies"],
            ).set_index("Planted")
        )
        st.markdown(
            f"On {NE['companies']:.0f} more companies with the three problems switched off, the analysis reported no "
            f"setup break, no lead leak and no mis-sized pod. It rejected the API signal in all {NE['companies']:.0f}. "
            "The same person wrote the generator and the SQL, so this shows the pipeline works and holds up under "
            "noise. It does not show it would find a problem nobody planted."
        )

        st.markdown("#### The setup break in 2025-Q2")
        st.html(
            T.chart_title(
                "Change in setup completion since 2025-Q1, net of the control (points)",
                "In 2025-Q2, PLG and Mid-Market moved to a new setup flow (the planted change). "
                "The share of new workspaces that configure SSO or an API key fell that quarter and has not recovered. "
                "Enterprise and AI-native kept the old flow and serve as the control, so their lines sit near zero. "
                "The gray band marks the year-end dip every segment shared.",
            )
        )
        fig = go.Figure()
        for seg, color, dash in (
            ("PLG_Self_Serve", T.INK, "solid"),
            ("Mid_Market", T.MUTED, "solid"),
            ("AI_Native", T.LIGHT, "dot"),
            ("Enterprise", T.GREY, "dot"),
        ):
            dd = did[did["segment"] == seg]
            fig.add_trace(
                go.Scatter(
                    x=dd["cohort_quarter"],
                    y=dd["did_effect_pp"],
                    name=SEG_LABEL[seg],
                    mode="lines+markers",
                    line=dict(color=color, width=2, dash=dash),
                    hovertemplate=f"{SEG_LABEL[seg]}, %{{x}}: %{{y:+.1f}} points<extra></extra>",
                )
            )
        for q in shared:
            fig.add_vrect(x0=q, x1=q, line=dict(color=T.RULE, width=22), layer="below")
        fig.add_hline(y=0, line=dict(color=T.RULE, width=1))
        T.base_layout(fig, height=300, legend=dict(orientation="h", y=1.02, yanchor="bottom", x=0))
        quarters = sorted(did["cohort_quarter"].unique())
        # Two-line quarter labels stay horizontal on a phone, where "2025-Q1" would be turned on its side.
        fig.update_xaxes(
            tickvals=quarters,
            ticktext=[f"{q[-2:]}<br>{q[:4]}" for q in quarters],
            tickangle=0,
            title=T.axis_title("Quarter"),
        )
        fig.update_yaxes(ticksuffix=" pts", title=T.axis_title("Change in setup completion"))
        st.plotly_chart(fig, config=T.PLOT_CONFIG, width="stretch")
        sig = fq["step3_significance"]
        z = sig[sig["cohort_quarter"] == "2025-Q2"].set_index("segment")["z_score"]
        st.markdown(
            f"Only PLG and Mid-Market drop in 2025-Q2 (z = {_minus(z['PLG_Self_Serve'])} and "
            f"{_minus(z['Mid_Market'])}). Net of the control, the drop holds at {-did_post.max():.1f} to {-did_post.min():.1f} points in every quarter "
            "since. The comparison rests on one quarter before the change, so the next step is a test: restore the old "
            "setup flow for half of new PLG and Mid-Market workspaces, with setup completion within 14 days as the "
            "primary metric, read once after every workspace has had its full 14 days."
        )

        st.markdown("#### Which leads go to a rep")
        curve = pq["threshold_curve"].sort_values("score_cutoff", ascending=False)
        near = curve[curve["score_cutoff"] >= 75]
        split = pq["tier1_routing_split"].set_index("ownership")
        cap_n = settings.pql_capture * fill["routable"]
        st.markdown(
            "A lead is **routable** when it meets all three Tier 1 gates (three or more weekly active developers, API "
            "calls up at least 50% week over week and an AI-native fit), has no rep, has not paid and signed up in the "
            "last 180 days."
        )
        if fill["routed"]:
            st.markdown(
                f"**{fill['routable']} routable → up to {values['capture']:.0f}% may be routed ({cap_n:,.0f}) → the plan "
                f"routes {fill['routed']}, the top of the queue down to a score of {fill['lowest_score']}.** Leads at or "
                f"above that score converted at {pct(fill['precision'])}, against {pct(fill['top_precision'])} at the "
                "top score."
            )
        else:
            st.markdown(f"**{fill['routable']} routable → the plan routes none under these inputs.**")
        st.html(
            T.chart_title(
                "Leads with no rep at or above each score",
                "Each bar counts every lead at or above that score. "
                + (
                    f"The dark part is the {fill['routed']} the plan routes, the top of the queue down to a score of "
                    f"{fill['lowest_score']}. "
                    if fill["routed"]
                    else ""
                )
                + "Signed up in the last 180 days and not paid. Tier 1 starts at 85.",
            )
        )
        totals = near["unassigned_open_180d"].astype(float)
        routed_part = totals.clip(upper=float(fill["routed"] or 0))
        xs = near["score_cutoff"].astype(int).astype(str)
        fig = go.Figure()
        fig.add_bar(
            x=xs.tolist(),
            y=routed_part.tolist(),
            marker_color=T.MUTED,
            name="Routed",
            hovertemplate="Score %{x} and above: %{y:,.0f} routed<extra></extra>",
        )
        fig.add_bar(
            x=xs.tolist(),
            y=(totals - routed_part).tolist(),
            marker_color=T.LIGHT,
            name="Left to self-serve",
            text=[f"{v:,.0f}" for v in totals],
            textposition="outside",
            cliponaxis=False,
            constraintext="none",
            hovertemplate="Score %{x} and above: %{y:,.0f} left to self-serve<extra></extra>",
        )
        T.base_layout(fig, height=260, barmode="stack", showlegend=False)
        fig.update_xaxes(title=T.axis_title("Lead score (at or above)"), type="category")
        fig.update_yaxes(title=T.axis_title("Leads"))
        st.plotly_chart(fig, config=T.PLOT_CONFIG, width="stretch")
        owned = split.loc["AE-owned"]
        nurture = split.loc["Unassigned (self-serve nurture)"]
        st.markdown(
            f"A rep-owned Tier 1 lead converts at {pct(owned['conversion_rate'])}, one left to self-serve at "
            f"{pct(nurture['conversion_rate'])}. Reps chose which leads to own, so the routing gain is an upper bound "
            "until a holdout measures how well reps convert leads they did not choose."
        )

# --------------------------------------------------------------------------
# Method: rendered only when open
# --------------------------------------------------------------------------

with tabs[3]:
    if tabs[3].open:
        st.markdown("#### How the numbers are built")
        st.markdown(
            "- **Data.** A synthetic B2B SaaS company: 50,000 accounts, 49 reps in nine pods, six quarters to a "
            "2026-05-15 snapshot, built from seed 42 with three planted problems and two decoys.\n"
            "- **SQL.** Three marts in DuckDB measure the funnel, lead quality and pod capacity.\n"
            "- **Optimizer.** A mixed-integer program (SciPy’s HiGHS) chooses whole reps moved into and out of each pod "
            "and how many Tier 1 leads to route. It maximizes projected new ARR under the deal cap, pod floors, routing "
            "supply, a bookings ceiling and the ramp of moved reps, with headcount fixed.\n"
            "- **Today.** Each rep stays in their pod and leads keep their current routing. Deals up to the pod’s rated "
            "capacity count at the full win rate and deals past it at half.\n"
            "- **Bridge.** Three nested solves add one lever at a time: the deal cap, rep moves, then routing.\n"
            "- **Range.** 2,000 joint draws of pod win rate, deal size and rep-owned conversion, with the same draws for "
            "today and the plan."
        )
        st.markdown("#### Choices built in")
        st.markdown(
            "- The deal cap is enforced before gains are counted, so overload is not treated as free capacity.\n"
            "- Routing value is net of the rep time it uses. Gross lead value is never added to the plan.\n"
            "- Routing credits only the gap between rep-owned and self-serve conversion, so deals that would close "
            "anyway are not counted twice."
        )
        sens = cached_sensitivity(key)
        top = sens.sort_values("swing", ascending=False).iloc[0]
        bm = cached_benchmark().iloc[0]
        st.markdown("#### What the checks show and what they do not")
        st.markdown(
            f"At defaults the optimizer lifts projected new ARR {bm['optimizer']:.1f}%, against "
            f"{bm['arr_per_rep_greedy']:.1f}% for ranking pods by ARR per rep and {bm['coverage_rule']:.1f}% for a "
            f"coverage rule, all scored by the same model. On the {CE['companies']:.0f} regenerated companies neither "
            f"rule beats it. The assumption that moves the gain most is "
            f"{SENS_LABEL.get(top['assumption'], top['assumption']).lower()}: from {money(top['incremental_low'], signed=True)} "
            f"to {money(top['incremental_high'], signed=True)} across its low and high cases. Across {RE['seeds']:.0f} "
            f"simulation seeds, P10 runs {money_range(RE['p10_lo'], RE['p10_hi'])} and P90 "
            f"{money_range(RE['p90_lo'], RE['p90_hi'])}. None of this validates the model against a real sales team. "
            f"The full audit, the SQL, hiring scenarios and the test design are in the [repository]({REPO})."
        )
        st.markdown("#### Where the model stops")
        st.markdown("\n".join(f"- {x}" for x in MODEL_LIMITATIONS) + f"\n- {NEXT_STEP}")

st.html(
    T.footer(
        "",
        LINKS,
    )
)
