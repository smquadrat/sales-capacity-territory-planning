"""Sales capacity and territory planning: a workbench for testing the capacity plan.

Run locally:
    streamlit run dashboard.py

The app builds data/gtm.duckdb on first start if it is missing, runs the SQL files in
sql/ against it and re-solves the capacity optimizer when an input changes.
"""

from __future__ import annotations

import importlib.util
import threading
from pathlib import Path
from typing import Any

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from model import DB_PATH, REPO_ROOT, SQL_DIR, connect, run_sql_file
from model.benchmark import benchmark
from model.capacity_optimizer import OptimizerInputs, load_inputs, optimize
from model.evidence import COMPANY_EVIDENCE as CE
from model.evidence import NULL_EVIDENCE as NE
from model.evidence import PROPERTY_EVIDENCE as PE
from model.evidence import RANGE_EVIDENCE as RE
from model.narrative import (
    QUARTER,
    bridge_thousands,
    flip_line,
    money,
    money_range,
    pct,
    plan_numbers,
    result_line,
    routing_flip,
    try_this,
)
from model.scenarios import (
    MODEL_LIMITATIONS,
    choose_routing_cutoff,
    phased_plan,
    pql_routing_capacity,
    sensitivity,
    shadow_prices,
)
from model.stats import design_experiment, two_sided_p, weeks_to_detect
from ui import theme as T
from ui.sales_fields import BY_KEY, FIELDS, defaults, settings_and_inputs
from ui.state import current, load_values, render, share_url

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
SEG_LABEL = {"PLG_Self_Serve": "PLG", "Mid_Market": "Mid-Market", "Enterprise": "Enterprise", "AI_Native": "AI-native"}
SENS_LABEL = {
    "Pod win rates": "Pod win rates",
    "Won ACV": "Deal size",
    "AE-owned Tier 1 conversion": "Rep-owned conversion",
    "Transfer ramp (qtr 1 productivity)": "Moved-rep productivity",
    "Overflow win-rate decay": "Win rate past the cap",
    "Whitespace qualification rate": "Whitespace that qualifies",
}
CASE_LABEL = {
    "Default (moved reps at 60% this quarter)": "As set (moved reps at 60% in Q3 2026)",
    "Moved reps fully ramped": "Solved with moved reps at full productivity",
    "4 extra hires": "Four extra hires",
    "Coverage floor at 40%": "Pod floor at 40%",
    "SLA cap of 18 opps per rep": "Deal cap of 18 per rep",
}
STATUS_LABEL = {
    "STARVED": "Short of pipeline",
    "BALANCED": "Balanced",
    "OVER_ALLOCATED": "Overloaded, low yield",
    "QUOTA_MET": "Quota already met",
}

st.set_page_config(page_title=APP_NAME, layout="wide")
st.html(T.CSS)


def pod_label(pod: str) -> str:
    seg, region = pod.split(" / ")
    return f"{SEG_LABEL.get(seg, seg)} {region}"


def shown(key: str, v: float) -> str:
    """A value as its input box shows it, so the dialog and notes never show hidden digits."""
    f = BY_KEY[key]
    return f"{int(v)}" if f.kind == "int" else (f.fmt or "%.2f") % v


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
def cached_support(key: tuple):  # noqa: ANN201
    s, i = _model(key)
    r = optimize(i, s)
    return shadow_prices(i, s, r), sensitivity(i, s), pql_routing_capacity(r)


@st.cache_data(show_spinner=False, max_entries=16)
def cached_hiring(key: tuple) -> pd.DataFrame:
    rows = []
    for k in range(0, 7):
        s, i = _model(key, k)
        r = optimize(i, s)
        rows.append(dict(hires=k, gain=r.incremental_arr, plan=r.optimized.arr))
    return pd.DataFrame(rows)


@st.cache_data(show_spinner=False)
def cached_benchmark() -> pd.DataFrame:
    return benchmark(measured_inputs())


# --------------------------------------------------------------------------
# Callbacks: every programmatic change runs here, before widgets are drawn
# --------------------------------------------------------------------------


def on_reset() -> None:
    st.session_state.pop("undo", None)
    load_values(FIELDS, defaults(measured_inputs()))


def on_try(key: str, value: float, old: float) -> None:
    st.session_state["undo"] = (key, old)
    load_values([BY_KEY[key]], {key: value})


def on_undo() -> None:
    key, old = st.session_state.pop("undo")
    load_values([BY_KEY[key]], {key: old})


# --------------------------------------------------------------------------
# Page
# --------------------------------------------------------------------------

ensure_warehouse()
inputs0 = measured_inputs()
dflt = defaults(inputs0)
st.html(T.header(APP_NAME, LINKS))
tabs = st.tabs(["Plan", "Lead routing", "Pods and moves", "Setup diagnosis", "Model checks", "Method and SQL"])

with tabs[0]:
    st.html(
        T.title(
            APP_NAME,
            f"For a sales leader deciding where a fixed team of {inputs0.current_headcount} reps should work in "
            f"{QUARTER} and which leads to route to them.",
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
            for j in range(0, len(fs), 2):
                cols = st.columns(2)
                for col, f in zip(cols, fs[j : j + 2], strict=False):
                    values[f.key] = render(f, dflt, col)
            if group == "Tier 1 conversion":
                gap_slot = st.empty()
        bt1, bt2 = st.columns(2)
        open_dialog = bt1.button("All assumptions", width="stretch")
        bt2.button("Reset", on_click=on_reset, width="stretch")

    for f in FIELDS:
        if f.key not in values:
            values[f.key] = current(f, dflt)
    key = tuple(sorted(values.items()))
    try:
        res, phased = cached_plan(key)
    except RuntimeError as exc:
        st.error(f"The optimizer found no plan for these inputs ({exc}). Reset puts the defaults back.")
        st.stop()
    settings, inputs = _model(key)
    n = plan_numbers(res, phased)
    line = result_line(n)
    flip = cached_flip(key)
    flip_text = flip_line(flip, settings.pql_capture, inputs.tier1_ae_conversion)
    stress = try_this(flip, settings.transfer_ramp)

    gap = values["ae"] - values["ss"]
    gap_slot.html(
        T.derived(
            f"Gap: {gap:+.1f} points. Deal size ${inputs.tier1_ae_median_acv / 1e3:.1f}K with a rep, "
            f"${inputs.tier1_self_serve_median_acv / 1e3:.1f}K without."
        )
    )

    with right:
        bridge = bridge_thousands(res)
        st.html(
            T.chart_title(
                f"Projected new ARR, {QUARTER}, from today’s allocation to the plan",
                "In thousands. Each step re-solves the plan with one more lever, so the steps sum to the change.",
            )
        )
        measures = ["absolute", "relative", "relative", "relative", "total"]
        labels = [b[0] for b in bridge]
        vals = [b[1] for b in bridge]
        text = [f"${vals[0]:,}K"] + [f"{'+' if v >= 0 else '−'}${abs(v):,}K" for v in vals[1:4]] + [f"${vals[4]:,}K"]
        fig = go.Figure(
            go.Waterfall(
                x=labels,
                y=vals,
                measure=measures,
                text=text,
                textposition="outside",
                textfont=dict(color=T.INK),
                connector=dict(line=dict(color=T.RULE, width=1)),
                increasing=dict(marker=dict(color=T.GREY)),
                decreasing=dict(marker=dict(color=T.LIGHT)),
                totals=dict(marker=dict(color=T.MUTED)),
                hovertemplate="%{x}: %{y:$,.0f}K<extra></extra>",
                cliponaxis=False,
            )
        )
        lo = min(vals[0], vals[4], vals[0] + vals[1]) * 0.94
        hi = max(vals[0], vals[4], vals[0] + vals[1] + max(vals[2], 0)) * 1.025
        T.base_layout(fig, height=250, showlegend=False)
        fig.update_layout(margin=dict(l=10, r=10, t=24, b=10))
        fig.update_yaxes(range=[lo, hi], tickprefix="$", ticksuffix="K", tickformat=",", showgrid=True)
        # The axis starts well above zero, so mark the break.
        fig.add_annotation(
            xref="paper",
            yref="paper",
            x=0,
            y=0,
            text="≈",
            showarrow=False,
            xshift=-18,
            font=dict(color=T.MUTED, size=16),
        )
        st.plotly_chart(fig, config=T.PLOT_CONFIG, width="stretch")
        with st.expander("Show as table"):
            show_table(pd.DataFrame({"Step": labels, "Thousands": text}).set_index("Step"))

    settings_line = (
        f"Deal cap {values['sla']} per rep · {values['capture']:.0f}% of routable leads · "
        f"moved reps at {values['ramp']:.0f}% · headcount fixed at {n.headcount}"
    )
    with result_area:
        st.html(
            T.result_block(
                line.chip, line.tone, line.sentence, flip_text, settings_line, "", f"{QUARTER} · {n.headcount} reps"
            )
        )
        undo = st.session_state.get("undo")
        trying = undo is not None and values.get(undo[0]) != undo[1]
        if trying:
            u1, u2 = st.columns([4, 1], vertical_alignment="center")
            k, old = undo
            before, _ = cached_plan(tuple(sorted({**values, k: old}.items())))
            nb = plan_numbers(before)
            direction = "rises" if n.gain >= 0 else "falls"
            moves_note = (
                f" Reps moved: {nb.reps_moved} before, {n.reps_moved} now." if nb.reps_moved != n.reps_moved else ""
            )
            u1.html(
                T.note(
                    f"{BY_KEY[k].label} changed from {shown(k, old)} to {shown(k, values[k])} for this test. "
                    f"Projected new ARR now {direction} {money(abs(n.gain))} over today, against "
                    f"{money(nb.gain, signed=True)} before.{moves_note} Undo or Reset puts it back."
                )
            )
            u2.button("Undo", on_click=on_undo, type="tertiary")
        else:
            t1, t2 = st.columns([1, 2.4], vertical_alignment="center")
            t1.button(
                stress.label,
                on_click=on_try,
                args=(stress.field, stress.value, values[stress.field]),
                help=stress.explains,
                type="tertiary",
            )
        evidence = T.note_with_detail(
            f"Checked on {CE['companies']:.0f} regenerated companies and {PE['cases']:.0f} random plan settings.",
            "The Model checks tab has the audit.",
        )
        (st if trying else t2).html(evidence)
        rng = f"P10 to P90 {money_range(n.p10, n.p90)}" if n.p10 is not None else ""
        donors = res.pod_plan.loc[res.pod_plan["shift"] < 0, "segment_focus"].map(SEG_LABEL).unique().tolist()
        moved_from = (
            f"of {n.headcount}, out of {' and '.join(donors)}"
            if n.reps_moved and donors
            else f"of {n.headcount}, headcount fixed"
        )
        st.html(
            T.kpi_grid(
                [
                    (f"Projected new ARR, {QUARTER}", money(n.plan), f"from {money(n.current)} today", False),
                    ("Gain", money(n.gain, signed=True), rng, n.gain < -0.5),
                    ("Reps moved", f"{n.reps_moved}", moved_from, False),
                    ("Leads routed", f"{n.routed}", f"of {n.routable} routable Tier 1 leads", False),
                ]
            )
        )

    # Planted problems and decoys: what the generator put in and what the analysis reports.
    fq = query_file("01_activation_funnel.sql")
    pq = query_file("02_pql_scoring.sql")
    cq = query_file("03_rep_capacity_model.sql")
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
    pods_cap = cq["pod_capacity"].set_index("pod")
    west = [f"{pods_cap.loc[p, 'pipeline_coverage']:.2f}x" for p in ("AI_Native / West", "Enterprise / West")]
    mme = pods_cap.loc["Mid_Market / East"]
    within = [f"{decoy.loc[s_, 'lift']:.2f}x" for s_ in ("AI_Native", "PLG_Self_Serve")]
    planted = pd.DataFrame(
        [
            (
                "Setup completion drop",
                "Falls from about 64% to about 41% for PLG and Mid-Market from 2025-Q2",
                f"PLG and Mid-Market workspaces from the 2025-Q2 cohort on: {pct(pre_rate)} to {pct(post_rate)}. "
                f"{-did_post.max():.1f} to {-did_post.min():.1f} points net of the control",
                f"Found in {CE['activation']:.0f}",
            ),
            (
                "High-value leads with no rep",
                "Close about 2.4x faster at about 2.8x the deal size. About 60% have no rep",
                f"{t1row['velocity_lift_vs_non_pql']:.1f}x faster, {t1row['acv_lift_vs_non_pql']:.2f}x the deal size, "
                f"{pct(t1row['unassigned_share'], 0)} with no rep",
                f"Found in {CE['leads']:.0f}",
            ),
            (
                "Mis-sized territories",
                "Two West pods at 1.7x to 2.0x coverage. Mid-Market East at 5.4x to 6.0x",
                f"West pods at {west[0]} and {west[1]}. Mid-Market East at {mme['pipeline_coverage']:.2f}x, "
                f"{pct(mme['opp_load_pct'], 0)} of rated load, {pct(mme['win_rate_ttm'], 0)} win rate",
                f"Found in {CE['territory']:.0f}",
            ),
            (
                "Year-end dip (decoy)",
                "Lower-intent signups in every segment in 2025-Q4",
                f"Labelled a dip the whole funnel shared in {', '.join(shared) or 'no quarter'} and netted out",
                f"Labelled in {CE['dip']:.0f}. Netted out in all {CE['companies']:.0f}",
            ),
            (
                "API volume (decoy)",
                "Predicts conversion only when segments are pooled",
                f"{decoy.loc['Pooled', 'lift']:.2f}x pooled (z = {decoy.loc['Pooled', 'z_score']:.1f}), "
                f"{within[0]} and {within[1]} within segment. Left out of the score",
                f"Rejected in {CE['api_rejected']:.0f}",
            ),
        ],
        columns=["Planted problem or decoy", "Planted in the data", "What the analysis reports", "Of 40 companies"],
    ).set_index("Planted problem or decoy")
    s1, s2, s3 = st.columns(3, gap="medium")
    s1.html(
        T.strip_flow(
            [
                "SQL measures conversion, lead quality and load in each of nine pods",
                "A mixed-integer program places whole reps and routes leads under the deal cap",
                "The current plan is scored by the same value model, so the gain is like for like",
                "Moved reps ramp over three quarters. 2,000 draws give the range",
            ]
        )
    )
    s2.html(
        T.strip_list(
            "How it is checked",
            [
                f"The generator plants three problems and two decoys. On {CE['companies']:.0f} regenerated companies "
                f"({CE['holdout']:.0f} held out) the analysis finds all three every time and takes neither decoy for a "
                f"real effect. On {NE['companies']:.0f} companies with nothing planted it reports no problem.",
                f"The range is stable: across {RE['seeds']:.0f} simulation seeds, P10 runs "
                f"{money_range(RE['p10_lo'], RE['p10_hi'])} and P90 {money_range(RE['p90_lo'], RE['p90_hi'])}.",
                f"In {QUARTER}, with moved reps at 60%, the optimizer is never behind ranking pods by ARR per rep or a "
                f"coverage rule on any of the {CE['companies']:.0f} companies: 0 to {CE['gap_default_hi']:.1f} points ahead. "
                f"Solved with moved reps at full productivity, it leads both by at least "
                f"{min(CE['gap_coverage_ramped_lo'], CE['gap_greedy_ramped_lo']):.1f} points.",
                f"On {PE['cases']:.0f} random plan settings the bridge sums exactly and no cap, floor or limit is broken.",
            ],
        )
    )
    s3.html(
        T.strip_list(
            "Choices built in",
            [
                "The deal cap is enforced before gains are counted, so overload is not treated as free capacity.",
                "Routing value is net of the rep time it uses. Gross lead value is never added to the plan.",
                "Routing credits only the gap between rep-owned and self-serve conversion, so deals that would "
                "close anyway are not counted twice.",
            ],
        )
    )
    st.html(
        T.production_line(
            "a randomized routing holdout to measure ownership uplift, survival models on win rates by pod and the "
            "cost of breaking account continuity when reps move."
        )
    )
    st.markdown("#### What the generator planted and what the analysis found")
    show_table(planted)
    st.caption(
        f"The last column reruns the same SQL on {CE['companies']:.0f} companies regenerated from other seeds. "
        "The Model checks tab explains the two rules revised along the way."
    )

if open_dialog:

    @st.dialog("All assumptions", width="large", on_dismiss="rerun")
    def assumptions_dialog() -> None:
        bench_now = [f for f in FIELDS if f.where == "bench"]
        st.markdown("**Set on the workbench**")
        st.dataframe(
            pd.DataFrame(
                {"Input": [f.label for f in bench_now], "Value": [shown(f.key, values[f.key]) for f in bench_now]}
            ),
            hide_index=True,
            width="stretch",
        )
        groups: list[str] = []
        for f in FIELDS:
            if f.where == "dialog" and f.group not in groups:
                groups.append(f.group)
        for group in groups:
            st.markdown(f"**{group}**")
            fs = [f for f in FIELDS if f.where == "dialog" and f.group == group]
            for j in range(0, len(fs), 3):
                cols = st.columns(3)
                for col, f in zip(cols, fs[j : j + 3], strict=False):
                    render(f, dflt, col)
        st.caption(
            f"Headcount stays at {inputs0.current_headcount} on the workbench. Hiring scenarios are on the Pods and moves tab."
        )
        st.markdown("**Link to these inputs**")
        st.code(share_url(), language=None)
        st.caption("The link carries the workbench inputs. Inputs set here are not in it.")
        if st.button("Done", type="primary"):
            st.rerun()

    assumptions_dialog()

# --------------------------------------------------------------------------
# Lead routing
# --------------------------------------------------------------------------

with tabs[1]:
    curve = pq["threshold_curve"].sort_values("score_cutoff", ascending=False)
    # Tier 1 starts at a score of 85. Two cutoffs below it show what loosening the gate would add.
    near = curve[curve["score_cutoff"] >= 75]
    split = pq["tier1_routing_split"].set_index("ownership")
    queue = pq["unassigned_tier1_queue"]
    shadow, sens, _ = cached_support(key)
    # The slots are the leads the plan routes, so the routing tab always matches the Plan tab.
    slots = float(res.pql_routed)
    choice = choose_routing_cutoff(curve, slots)
    cut = int(choice["score_cutoff"])
    sent = int(choice["unassigned_open_180d"])
    st.markdown("#### Which leads go to a rep")
    st.markdown(
        "A lead is **routable** when it meets all three Tier 1 gates (three or more weekly active developers, API "
        "calls up at least 50% week over week and an AI-native fit), has no rep, has not paid and signed up in the "
        "last 180 days. Conversion is measured on every scored lead since 2025-Q1: a lead converts when it reaches "
        "a paid plan by the 2026-05-15 snapshot."
    )
    c1, c2 = st.columns([1.4, 1], gap="medium")
    with c1:
        st.html(
            T.chart_title(
                "Leads with no rep by score cutoff",
                f"Signed up in the last 180 days and not paid. Tier 1 starts at 85. The line marks the {slots:,.0f} "
                "leads the plan routes.",
            )
        )
        fig = go.Figure(
            go.Bar(
                x=near["score_cutoff"].astype(str),
                y=near["unassigned_open_180d"],
                marker_color=[T.MUTED if c == cut else T.LIGHT for c in near["score_cutoff"]],
                hovertemplate="Cutoff %{x}: %{y:,.0f} leads<extra></extra>",
            )
        )
        if slots >= 0.5:
            fig.add_hline(y=slots, line=dict(color=T.INK, width=1, dash="dash"))
            fig.add_annotation(
                x=1, xref="paper", y=slots, text=f"{slots:,.0f} routed", showarrow=False, yshift=10, xanchor="right"
            )
        T.base_layout(fig, height=280, showlegend=False)
        fig.update_xaxes(title="Score cutoff (route at or above)", type="category")
        fig.update_yaxes(title="Leads")
        st.plotly_chart(fig, config=T.PLOT_CONFIG, width="stretch")
        with st.expander("Show as table"):
            show_table(
                pd.DataFrame(
                    {
                        "Cutoff": near["score_cutoff"].astype(int).astype(str),
                        "Leads": near["unassigned_open_180d"].map(lambda v: f"{v:,.0f}"),
                        "Precision": near["precision"].map(lambda v: pct(v)),
                        "Recall": near["recall"].map(lambda v: pct(v)),
                    }
                ).set_index("Cutoff")
            )
    with c2:
        owned = split.loc["AE-owned"]
        nurture = split.loc["Unassigned (self-serve nurture)"]
        top = curve.iloc[0]
        if slots < 0.5:
            st.markdown(
                "**The plan routes no leads under these inputs**, so no cutoff applies. Routing starts once a rep "
                "converts a Tier 1 lead well enough to beat the work the rep would otherwise do."
            )
        else:
            st.markdown(
                f"**The cutoff is {cut}.** It is the lowest score whose routable queue fits the {slots:,.0f} leads the "
                f"plan routes, with precision above 30%. It sends **{sent}** leads at {pct(choice['precision'])} precision."
            )
        st.markdown(
            f"Leads with the top score convert at {pct(top['precision'])}, against "
            f"{pct(curve.iloc[-1]['precision'])} for all scored leads. A rep-owned Tier 1 lead converts at "
            f"{pct(owned['conversion_rate'])}, one left in nurture at {pct(nurture['conversion_rate'])}."
        )
        if slots >= 0.5 and sent < slots - 0.5:
            st.caption(
                f"The plan routes {slots:,.0f} leads, but cutoff {cut} sends {sent}. The other "
                f"{slots - sent:,.0f} would have to score below {cut}, so the routing gain is an upper bound "
                "at this cutoff."
            )
    recent = queue[queue["days_since_signup"] <= 180].head(5)
    st.markdown(f"#### The first five routable leads ({len(queue[queue['days_since_signup'] <= 180]):,} in the window)")
    show_table(
        pd.DataFrame(
            {
                "Account": recent["account_id"],
                "Region": recent["region"],
                "Days since signup": recent["days_since_signup"].astype(str),
                "Weekly developers": recent["weekly_active_devs"].astype(str),
                "API growth, week over week": recent["wow_api_growth"].map(lambda v: pct(v, 0)),
                "Score": recent["pql_score"].astype(str),
            }
        ).set_index("Account")
    )
    st.download_button(
        "Download the routable queue (CSV)",
        queue[queue["days_since_signup"] <= 180].to_csv(index=False),
        "routable_tier1_queue.csv",
        "text/csv",
    )

# --------------------------------------------------------------------------
# Pods and moves
# --------------------------------------------------------------------------

with tabs[2]:
    plan = res.pod_plan.copy()
    st.markdown("#### Where the plan puts each rep")
    west_win = pods_cap.loc[["AI_Native / West", "Enterprise / West"], "win_rate_ttm"]
    leaving_mme = int(-plan.set_index("pod").loc["Mid_Market / East", "shift"]) if not res.moves.empty else 0
    if leaving_mme > 0:
        st.markdown(
            f"Reps leave Mid-Market East because it carries {pct(mme['opp_load_pct'], 0)} of its rated load at a "
            f"{pct(mme['win_rate_ttm'], 0)} win rate, while the West pods sit under 2x coverage and win "
            f"{pct(west_win.min(), 0)} to {pct(west_win.max(), 0)} of their deals."
        )
    elif res.moves.empty:
        st.markdown("No move adds ARR under these inputs, so every rep stays in place.")
    rows = []
    for r in plan.itertuples():
        rows.append(
            {
                "Pod": pod_label(r.pod),
                "Status today": STATUS_LABEL.get(r.pod_status, r.pod_status),
                "Coverage": "n/a" if pd.isna(r.pipeline_coverage) else f"{r.pipeline_coverage:.2f}x",
                "Reps": f"{r.current_headcount} → {r.optimal_headcount}",
                "Deals per rep": f"{r.current_opps_per_rep:.1f} → {r.optimal_opps_per_rep:.1f}",
                "ARR": f"{money(r.current_arr)} → {money(r.optimal_arr)}",
            }
        )
    ss_now = res.baseline.ss_value * (res.baseline.routable_total - sum(res.baseline.routed_by_region.values()))
    ss_plan = res.optimized.ss_value * (res.optimized.routable_total - sum(res.optimized.routed_by_region.values()))
    rows.append(
        {
            "Pod": "Tier 1 leads left in self-serve",
            "Status today": "",
            "Coverage": "",
            "Reps": "",
            "Deals per rep": "",
            "ARR": f"{money(ss_now)} → {money(ss_plan)}",
        }
    )
    rows.append(
        {
            "Pod": "Total",
            "Status today": "",
            "Coverage": "",
            "Reps": f"{int(plan['current_headcount'].sum())} → {int(plan['optimal_headcount'].sum())}",
            "Deals per rep": "",
            "ARR": f"{money(res.baseline.arr)} → {money(res.optimized.arr)}",
        }
    )
    st.html(T.table_and_cards(rows, ["Status today", "Coverage", "Reps", "Deals per rep", "ARR"]))
    st.caption(
        "Pod ARR plus the self-serve row equals the total. Routed leads move from the self-serve row into the "
        "AI-native pods at the rep-owned value."
    )
    c1, c2 = st.columns(2, gap="medium")
    with c1:
        st.markdown("#### Moves")
        mv = res.moves
        if mv.empty:
            st.write("No move adds ARR under these inputs.")
        else:
            show_table(
                pd.DataFrame(
                    {
                        "From": mv["from_pod"].map(lambda p: p if p == "New hire" else pod_label(p)),
                        "To": mv["to_pod"].map(lambda p: p if p == "Headcount reduction" else pod_label(p)),
                        "Reps": mv["reps"].astype(str),
                    }
                ).set_index("From")
            )
        st.markdown("#### If you could hire")
        hiring = cached_hiring(key)
        best = shadow.iloc[0]
        st.markdown(
            f"One more rep in {pod_label(best['pod'])} adds about {money(best['marginal_arr_this_qtr'])} in {QUARTER} "
            f"and about {money(best['marginal_arr_ramped'])} a quarter once ramped. Compare that with the fully loaded "
            "cost of a rep."
        )
        show_table(
            pd.DataFrame(
                {
                    "Extra reps": hiring["hires"].astype(str),
                    f"Gain in {QUARTER}": hiring["gain"].map(lambda v: money(v, signed=True)),
                    "Plan ARR": hiring["plan"].map(money),
                }
            ).set_index("Extra reps")
        )
    with c2:
        st.markdown("#### What moves the gain")
        st.html(T.note(f"Gain in {QUARTER} with each assumption at its low and high case, the rest held."))
        base = float(sens["base"].iloc[0])
        d = sens.sort_values("swing").assign(assumption=lambda x: x["assumption"].map(lambda a: SENS_LABEL.get(a, a)))
        fig = go.Figure()
        fig.add_trace(
            go.Bar(
                y=d["assumption"],
                x=d["incremental_low"] - base,
                base=base,
                orientation="h",
                name="Low case",
                marker_color=T.LIGHT,
                customdata=d[["low_case", "incremental_low"]],
                hovertemplate="%{y}, %{customdata[0]}: %{customdata[1]:$,.0f}<extra></extra>",
            )
        )
        fig.add_trace(
            go.Bar(
                y=d["assumption"],
                x=d["incremental_high"] - base,
                base=base,
                orientation="h",
                name="High case",
                marker_color=T.MUTED,
                customdata=d[["high_case", "incremental_high"]],
                hovertemplate="%{y}, %{customdata[0]}: %{customdata[1]:$,.0f}<extra></extra>",
            )
        )
        fig.add_vline(x=base, line=dict(color=T.INK, width=1))
        T.base_layout(fig, height=300, barmode="overlay", legend=dict(orientation="h", y=1.08, x=0))
        fig.update_layout(margin=dict(l=10, r=10, t=30, b=10))
        fig.update_xaxes(tickprefix="$", tickformat=".2s")
        st.plotly_chart(fig, config=T.PLOT_CONFIG, width="stretch")
        with st.expander("Show as table"):
            show_table(
                pd.DataFrame(
                    {
                        "Assumption": d["assumption"],
                        "Low case": d["low_case"] + ": " + d["incremental_low"].map(lambda v: money(v, signed=True)),
                        "High case": d["high_case"] + ": " + d["incremental_high"].map(lambda v: money(v, signed=True)),
                    }
                ).set_index("Assumption")
            )
        st.markdown("#### Three quarters as moved reps ramp")
        st.html(
            T.note(
                f"These quarters keep the {n.reps_moved} {QUARTER} moves fixed. The Model checks tab also solves the plan "
                "afresh with moved reps at full productivity, which moves more reps and gains more."
            )
        )
        show_table(
            pd.DataFrame(
                {
                    "Quarter": phased["quarter"],
                    "Moved-rep productivity": phased["transfer_ramp"].map(lambda v: pct(v, 0)),
                    "Gain": phased["incremental_arr"].map(lambda v: money(v, signed=True)),
                    "P10 to P90": [
                        money_range(a, b)
                        for a, b in zip(phased["incremental_p10"], phased["incremental_p90"], strict=False)
                    ],
                    "Draws above today": phased["share_positive"].map(lambda v: pct(v, 0)),
                }
            ).set_index("Quarter")
        )
    st.markdown("#### Rolling out the moves")
    st.markdown(
        "The solver places reps. It does not plan the handover, which decides whether the gain arrives. I would pair "
        "it with three rules. Moved reps keep their late-stage deals to close and hand the rest to a named colleague "
        "on a joint call. Quota is reset pro rata for the new territory from the move date, with the losing pod’s "
        "quota cut to match. Accounts with a renewal or expansion due this quarter stay with their owner until it "
        "closes."
    )
    st.markdown("#### What the optimizer assumes")
    st.html(T.strip_list("Limits of this model", list(MODEL_LIMITATIONS)))

# --------------------------------------------------------------------------
# Setup diagnosis
# --------------------------------------------------------------------------

with tabs[3]:
    st.markdown("#### Setup completion: a break in two segments, not a dip")
    c1, c2 = st.columns([1.4, 1], gap="medium")
    with c1:
        st.html(
            T.chart_title(
                "Change in setup completion since 2025-Q1, net of the control (points)",
                "Control: Enterprise and AI-native, which kept the old setup flow. The grey band marks a dip the "
                "whole funnel shared.",
            )
        )
        fig = go.Figure()
        for seg, color, dash in (
            ("PLG_Self_Serve", T.INK, "solid"),
            ("Mid_Market", T.MUTED, "solid"),
            ("AI_Native", T.LIGHT, "dot"),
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
        T.base_layout(fig, height=300, legend=dict(orientation="h", y=-0.2, x=0))
        fig.update_yaxes(ticksuffix=" pts")
        st.plotly_chart(fig, config=T.PLOT_CONFIG, width="stretch")
        with st.expander("Show as table"):
            tbl = did[did["segment"].isin(["PLG_Self_Serve", "Mid_Market", "AI_Native"])].pivot(
                index="cohort_quarter", columns="segment", values="did_effect_pp"
            )
            show_table(tbl.rename(columns=SEG_LABEL).map(lambda v: f"{v:+.1f}").rename_axis("Quarter"))
        st.caption(
            "One limit: the comparison rests on a single quarter before the change (2025-Q1). A second pre-period "
            "would test that the segments moved together before the break."
        )
    with c2:
        sig = fq["step3_significance"]
        tests = sig[sig["cohort_quarter"] == "2025-Q2"].copy()
        show_table(
            pd.DataFrame(
                {
                    "Segment": tests["segment"].map(SEG_LABEL),
                    "2025-Q1": tests["prior_step3_rate"].map(lambda v: pct(v)),
                    "2025-Q2": tests["step3_rate"].map(lambda v: pct(v)),
                    "z": tests["z_score"].map(lambda v: f"{v:.1f}"),
                    "p": tests["z_score"].map(
                        lambda z: "< 0.0001" if two_sided_p(z) < 1e-4 else f"{two_sided_p(z):.3f}"
                    ),
                }
            ).set_index("Segment")
        )
        st.markdown(
            f"Only PLG and Mid-Market drop. Net of the control, the drop holds at {-did_post.max():.1f} to "
            f"{-did_post.min():.1f} points in every quarter since. "
            f"{', '.join(shared) or 'No quarter'} fell in every segment at once, so the control nets it out."
        )
    st.markdown("#### Test plan")
    matrix = fq["funnel_matrix"]
    post_cohorts = matrix[matrix["segment"].isin(TREATED) & (matrix["cohort_quarter"] > "2025-Q2")]
    full_q = post_cohorts[post_cohorts["cohort_quarter_start"] < post_cohorts["cohort_quarter_start"].max()]
    weekly = full_q.groupby("cohort_quarter")["workspace_created"].sum().median() / 13
    c1, c2 = st.columns([1.4, 1], gap="medium")
    with c1:
        st.html(
            T.strip_list(
                "Restore the old setup flow for half of new PLG and Mid-Market workspaces",
                [
                    "Primary metric: setup completion (SSO or an API key) within 14 days of creating a workspace.",
                    "Guardrail: the share that reaches production traffic, checked weekly. Stop early only if it falls "
                    "more than 2 points and the fall is significant at p < 0.01, a stricter bar because it is checked "
                    "every week. The test owner makes the call. A stopped test restarts only under a new plan.",
                    "Decision rule: ship the old flow if it wins at alpha 0.05, two-sided, at the planned length.",
                    "No peeking: read the result once, at the planned length, so an early lead cannot end the test.",
                ],
            )
        )
    with c2:
        weeks = st.slider("Test length, weeks", 2, 8, 4, 1, key="exp_weeks")
        design = design_experiment(post_rate, weekly, weeks=weeks)
        st.html(
            T.kpi_grid(
                [
                    ("Workspaces a week", f"{weekly:,.0f}", "PLG and Mid-Market", False),
                    (
                        "Smallest lift detected",
                        f"{design.mde_abs * 100:.1f} pts",
                        f"in {weeks} weeks, power 0.80",
                        False,
                    ),
                    ("Weeks for a 5-point lift", f"{weeks_to_detect(post_rate, 0.05, weekly)}", "same design", False),
                    (
                        "Lift if the old rate returns",
                        f"{(pre_rate - post_rate) * 100:.0f} pts",
                        f"from {pct(post_rate)}",
                        False,
                    ),
                ]
            )
        )

# --------------------------------------------------------------------------
# Model checks
# --------------------------------------------------------------------------

with tabs[4]:
    st.markdown("#### What the checks show and what they do not")
    st.markdown(
        "These are checks that the pipeline is wired correctly and behaves sensibly on synthetic data. The same "
        "person wrote the generator and the SQL, and the generator plants each effect at a known size, so "
        "recovering it shows the SQL works and holds up under noise. The regenerated companies share the "
        "generator’s structure, so they test sampling noise, not a differently built company. None of this "
        "validates the model against a real sales team."
    )
    checks = pd.DataFrame(
        [
            (
                "The analysis finds the planted problems",
                "Recovery",
                f"{CE['companies']:.0f} companies rebuilt from other seeds",
                f"Setup drop, unowned leads and mis-sized territories found in all {CE['companies']:.0f}",
            ),
            (
                "It rejects the decoys",
                "Recovery",
                "The same companies",
                f"API volume rejected in {CE['api_rejected']:.0f}. Year-end dip labelled in {CE['dip']:.0f} and never "
                "called a break",
            ),
            (
                "It reports nothing when nothing is planted",
                "Null",
                f"{NE['companies']:.0f} companies with the three problems switched off",
                f"No setup break, no lead leak and no pod flagged in any of the {NE['companies']:.0f}",
            ),
            (
                "The optimizer beats simple rules",
                "Comparison",
                "The 40 companies, at a 60% ramp and solved at full productivity",
                f"Never behind. At 60% it leads by 0 to {CE['gap_default_hi']:.1f} points. At full productivity it "
                f"leads the coverage rule by {CE['gap_coverage_ramped_lo']:.1f} to {CE['gap_coverage_ramped_hi']:.1f} "
                f"points and the ARR-per-rep ranking by {CE['gap_greedy_ramped_lo']:.1f} to "
                f"{CE['gap_greedy_ramped_hi']:.1f}",
            ),
            (
                "The bridge and pod table add up",
                "Identity",
                f"{PE['cases']:.0f} random plan settings",
                "Steps sum to the total exactly. Pod ARR plus self-serve equals the total",
            ),
            (
                "No limit is broken",
                "Property",
                "The same settings",
                "Headcount, deal cap, pod floors and routing supply hold in every case",
            ),
            (
                "Routing needs a conversion gap",
                "Property",
                "The same settings",
                "No leads are routed when a rep converts no better than self-serve",
            ),
            (
                "The range is stable",
                "Stability",
                f"{RE['seeds']:.0f} simulation seeds",
                f"P10 {money_range(RE['p10_lo'], RE['p10_hi'])}, P90 {money_range(RE['p90_lo'], RE['p90_hi'])}",
            ),
        ],
        columns=["Claim", "Kind", "Tested on", "Result"],
    ).set_index("Claim")
    show_table(checks)
    st.caption(
        f"Companies 1 to 20 were used to revise two rules. Companies 21 to {CE['companies']:.0f} were run once "
        f"after the rules were fixed. On the held-out 20, the year-end dip was labelled in {CE['dip_holdout']:.0f}. "
        f"The earlier rules labelled the dip in {CE['v3_dip']:.0f} of the first 20 and rejected the API signal in "
        f"{CE['v3_api']:.0f}. No company failed the setup check because the dip label missed. The rules are now "
        "frozen: any further change will be reported on fresh seeds. Run python -m model.checks to reproduce."
    )
    st.markdown(
        f"**Moves without a planted imbalance.** On the null companies the plan still moves "
        f"{NE['reps_moved_lo']:.0f} to {NE['reps_moved_hi']:.0f} reps, for a gain of {NE['move_gain_lo']:.1f}% to "
        f"{NE['move_gain_hi']:.1f}% from moves. They go to Enterprise pods, where large pools of untouched accounts and "
        "bigger deals make a rep worth more. That gain rests on the assumption that a fifth of untouched accounts "
        "qualify (whitespace in All assumptions), so read part of any moves gain as whitespace, not diagnosis."
    )
    st.markdown("#### Two rules the company study changed")
    st.markdown(
        "**The year-end dip.** The old rule called a quarter a shared dip only if every segment fell. Cohort noise "
        "in one segment could defeat it. A chance dip in the control could also label the real break seasonal. The "
        "rule now asks for a control fall significant at p < 0.01, a fall in every other segment and no segment "
        "falling 10 points or more beyond the control, the size at which the cliff alert fires. It still misses "
        "when the control’s year-end fall is too small to tell from noise. In one company it also labelled a "
        "second quarter."
    )
    st.markdown(
        "**The API decoy.** The old judgement used a fixed band around a lift of 1.0. The SQL now reports a z-score "
        "for each segment. The signal earns a place in the score only if some segment shows a positive lift at "
        "p < 0.01. The bar was set before any segment z-score had been computed. Only a positive lift counts, so "
        "each segment is a one-sided test. With two segments per company, p < 0.05 would wrongly admit the signal "
        "in about one company in twenty and p < 0.01 in about one in a hundred. The largest within-segment z across the 40 companies was 2.2."
    )
    st.markdown("#### The optimizer against simple rules on this company")
    bm = cached_benchmark()
    show_table(
        pd.DataFrame(
            {
                "Case": bm["case"].map(lambda c: CASE_LABEL.get(c, c)),
                "Optimizer": bm["optimizer"].map(lambda v: f"{v:.1f}%"),
                "Rank pods by ARR per rep": bm["arr_per_rep_greedy"].map(lambda v: f"{v:.1f}%"),
                "Coverage rule": bm["coverage_rule"].map(lambda v: f"{v:.1f}%"),
            }
        ).set_index("Case")
    )
    st.caption(
        "Lift in projected new ARR over today. Every plan is scored by the same model, so only the choice of moves "
        "differs. Both rules stop when the model says the next move adds nothing, which is generous to them."
    )
    st.markdown("#### The rejected signal: raw API volume")
    show_table(
        pd.DataFrame(
            {
                "Scope": [SEG_LABEL.get(s_, s_) for s_ in decoy.index],
                "Lift": [f"{v:.2f}x" for v in decoy["lift"]],
                "z": [f"{v:.2f}" for v in decoy["z_score"]],
                "Accounts with high volume": [f"{v:,.0f}" for v in decoy["n_high"]],
            }
        ).set_index("Scope")
    )
    st.caption(
        "Pooled, heavy API users convert more often. Within each segment the lift disappears: AI-native accounts use "
        "more API and convert slightly better, which makes the pooled lift."
    )

# --------------------------------------------------------------------------
# Method and SQL
# --------------------------------------------------------------------------

with tabs[5]:
    st.markdown("#### How the numbers are built")
    st.markdown(
        """
- **Data.** A synthetic B2B SaaS company: 50,000 accounts, 49 reps in nine pods, six quarters to a
  2026-05-15 snapshot, built from seed 42 with three planted problems and two decoys.
- **SQL.** Staging views type each table, one intermediate view joins them at account grain and three marts
  measure the funnel, lead quality and pod capacity.
- **Optimizer.** A mixed-integer program (SciPy’s HiGHS) chooses whole reps moved into and out of each pod and
  how many Tier 1 leads to route. It maximizes projected new ARR under the deal cap, pod floors, routing supply,
  a bookings ceiling and the ramp of moved reps.
- **Bridge.** Three nested solves add one lever at a time: the deal cap, rep moves, then routing.
- **Range.** 2,000 joint draws of pod win rate, deal size and rep-owned conversion, with the same draws for
  today and the plan.
"""
    )
    st.markdown("#### With production data I would add")
    st.markdown(
        """
- A randomized routing holdout for a month, to measure how much a rep adds to a Tier 1 lead.
- Survival models of win rate by pod and deal age, in place of one trailing-365 rate.
- The cost of moves: recruiting, territory carve-up, account continuity and attrition risk.
- A second pre-period for the setup diagnosis.
"""
    )
    with st.expander("Optimizer formulation"):
        import model.capacity_optimizer as co

        st.code((co.__doc__ or "").strip(), language="text")
    for fname in ("01_activation_funnel.sql", "02_pql_scoring.sql", "03_rep_capacity_model.sql"):
        with st.expander(f"Show the SQL: {fname}"):
            st.code((SQL_DIR / fname).read_text(), language="sql")

st.html(
    T.footer(
        "A synthetic B2B SaaS company with 50,000 accounts and 49 reps, generated from seed 42. Every number here is "
        "synthetic. Plan limits beyond the five on the workbench are in All assumptions.",
        LINKS[:3],
    )
)
