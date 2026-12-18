"""Sales Capacity & Territory Planning: QBR dashboard on the synthetic company.

Run locally:
    streamlit run dashboard.py

The app builds data/gtm.duckdb on first start if it is missing and runs the
SQL files in sql/ directly against DuckDB. It re-solves the capacity optimizer
when the sliders in the third tab move.
"""

from __future__ import annotations

import importlib.util
import threading
from pathlib import Path

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from model import DB_PATH, REPO_ROOT, SQL_DIR, connect, run_sql_file
from model.capacity_optimizer import OptimizerSettings, load_inputs, optimize
from model.scenarios import (
    MODEL_LIMITATIONS,
    choose_routing_cutoff,
    phased_plan,
    pql_routing_capacity,
    sensitivity,
    shadow_prices,
)
from model.stats import design_experiment, two_sided_p, weeks_to_detect

# ---------------------------------------------------------------------------
# Palette and chart defaults: navy / slate / muted gray, one accent for risk.
# ---------------------------------------------------------------------------
NAVY = "#1F3A5F"
SLATE = "#4A7BA6"
GRAY = "#8A96A3"
LIGHT_GRAY = "#D5DBE1"
RISK = "#B5523B"
INK = "#1E2933"
MUTED_INK = "#5B6875"
SEGMENT_COLORS = {
    "Enterprise": NAVY,
    "AI_Native": SLATE,
    "Mid_Market": RISK,
    "PLG_Self_Serve": GRAY,
}
STATUS_COLORS = {"STARVED": SLATE, "BALANCED": GRAY, "OVER_ALLOCATED": RISK}

GENERATOR_PATH = REPO_ROOT / "data" / "generate_synthetic_gtm.py"

st.set_page_config(page_title="Sales Capacity & Territory Planning", layout="wide")


def style(fig: go.Figure, height: int = 360, title: str | None = None) -> go.Figure:
    fig.update_layout(
        template="plotly_white",
        height=height,
        title=dict(text=title, x=0, font=dict(size=15, color=INK)) if title else None,
        font=dict(family="Inter, Helvetica, Arial, sans-serif", size=12, color=INK),
        margin=dict(l=10, r=10, t=80 if title else 30, b=10),
        paper_bgcolor="white",
        plot_bgcolor="white",
        legend=dict(orientation="h", yanchor="bottom", y=1.02, xanchor="left", x=0, title=None),
        hoverlabel=dict(bgcolor="white", font_color=INK, bordercolor=LIGHT_GRAY),
    )
    fig.update_xaxes(showgrid=False, linecolor=LIGHT_GRAY, tickfont=dict(color=MUTED_INK))
    fig.update_yaxes(gridcolor="#EEF1F4", zeroline=False, linecolor=LIGHT_GRAY, tickfont=dict(color=MUTED_INK))
    return fig


def usd(x: float, digits: int = 1) -> str:
    sign = "-" if x < 0 else ""
    x = abs(x)
    if x >= 1e6:
        return f"{sign}${x / 1e6:.{digits}f}M"
    if x >= 1e3:
        return f"{sign}${x / 1e3:.0f}K"
    return f"{sign}${x:,.0f}"


def pct(x: float, digits: int = 1) -> str:
    return f"{x * 100:.{digits}f}%"


def fmt_table(df: pd.DataFrame, usd_cols=(), pct_cols=()) -> pd.DataFrame:
    """Display copy with full-precision $ and % strings."""
    out = df.copy()
    for c in usd_cols:
        out[c] = out[c].map(lambda v: "" if pd.isna(v) else f"{'-' if v < 0 else ''}${abs(v):,.0f}")
    for c in pct_cols:
        out[c] = out[c].map(lambda v: "" if pd.isna(v) else f"{v * 100:.1f}%")
    return out


# ---------------------------------------------------------------------------
# Data access
# ---------------------------------------------------------------------------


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
                with st.spinner("Building synthetic warehouse (first run, about 5 seconds)..."):
                    generator.generate(DB_PATH)
    return Path(DB_PATH)


@st.cache_data(show_spinner=False)
def query_file(filename: str) -> dict[str, pd.DataFrame]:
    con = connect(ensure_warehouse())
    try:
        return run_sql_file(con, filename)
    finally:
        con.close()


@st.cache_data(show_spinner=False)
def sql_text(filename: str) -> str:
    return (SQL_DIR / filename).read_text()


@st.cache_resource(show_spinner=False)
def optimizer_inputs():
    con = connect(ensure_warehouse())
    try:
        return load_inputs(con)
    finally:
        con.close()


@st.cache_data(show_spinner=False)
def run_optimizer(headcount: int, sla: int, capture: float):
    result = optimize(
        optimizer_inputs(),
        OptimizerSettings(total_ae_headcount=headcount, max_opps_per_rep=sla, pql_capture=capture),
    )
    return result


@st.cache_data(show_spinner=False)
def run_decision_support(headcount: int, sla: int, capture: float):
    settings = OptimizerSettings(total_ae_headcount=headcount, max_opps_per_rep=sla, pql_capture=capture)
    inputs = optimizer_inputs()
    result = run_optimizer(headcount, sla, capture)
    return (
        shadow_prices(inputs, settings, result),
        sensitivity(inputs, settings),
        phased_plan(inputs, settings, result),
        pql_routing_capacity(result),
    )


def inspect_sql(filename: str) -> None:
    with st.expander("Show the SQL"):
        st.caption(f"sql/{filename}, executed directly against data/gtm.duckdb")
        st.code(sql_text(filename), language="sql")


# ---------------------------------------------------------------------------
# Header
# ---------------------------------------------------------------------------
ensure_warehouse()
st.title("Sales Capacity & Territory Planning")
st.caption(
    "Quarterly business review on a synthetic B2B SaaS / AI warehouse: 50,000 accounts, "
    "six quarters (2025-Q1 to 2026-Q2, snapshot 2026-05-15). All data is generated."
)
st.caption(
    "By Sebastian Quadrat · "
    "[Source on GitHub](https://github.com/smquadrat/sales-capacity-territory-planning) · "
    "[The essay this model supports](https://sebastianquadrat.com/writing/ai-shows-where-sales-time-changes-the-outcome/)"
)

tab1, tab2, tab3 = st.tabs(
    [
        "Funnel and activation",
        "PQL leads and routing",
        "Territory capacity and optimizer",
    ]
)

# ---------------------------------------------------------------------------
# Tab 1: Funnel and activation
# ---------------------------------------------------------------------------
with tab1:
    f = query_file("01_activation_funnel.sql")
    matrix, totals, qoq = f["funnel_matrix"], f["funnel_stage_totals"], f["step3_qoq"]

    affected = ["PLG_Self_Serve", "Mid_Market"]
    cliffs = qoq[qoq["is_step3_cliff"]]
    cliff_q = cliffs["cohort_quarter"].mode().iat[0] if not cliffs.empty else None
    first_q = qoq["cohort_quarter"].min()
    aff = qoq[qoq["segment"].isin(affected)]
    pre = aff[aff["cohort_quarter"] == first_q]
    post = aff[aff["cohort_quarter"] > first_q]
    pre_rate = pre["sso_or_api_key"].sum() / pre["workspace_created"].sum()
    post_rate = post["sso_or_api_key"].sum() / post["workspace_created"].sum()
    lost_accounts = (pre_rate - post_rate) * post["workspace_created"].sum()
    ent = qoq[qoq["segment"] == "Enterprise"]
    ent_rate = ent["sso_or_api_key"].sum() / ent["workspace_created"].sum()
    all_seg = totals[totals["segment"] == "All Segments"].set_index("step_name")["accounts"]

    k = st.columns(4)
    k[0].metric("Signups (cohorts 30+ days old)", f"{int(all_seg.iloc[0]):,}")
    k[1].metric("Signup to paid", pct(all_seg.iloc[-1] / all_seg.iloc[0]))
    k[2].metric(
        "Step 2 to 3, PLG + Mid-Market",
        pct(post_rate),
        f"{(post_rate - pre_rate) * 100:+.1f} pts vs {first_q}",
        delta_color="normal",
    )
    k[3].metric("Accounts lost at Step 3 since cliff", f"{lost_accounts:,.0f}")

    c1, c2 = st.columns([1, 1.3])
    with c1:
        seg_choice = st.selectbox(
            "Segment",
            ["All Segments", "PLG_Self_Serve", "AI_Native", "Mid_Market", "Enterprise"],
            key="funnel_segment",
        )
        t = totals[totals["segment"] == seg_choice]
        fig = go.Figure(
            go.Funnel(
                y=t["step_name"],
                x=t["accounts"],
                textinfo="value+percent initial",
                texttemplate="%{value:,.0f}  (%{percentInitial:.1%})",
                marker=dict(color=[NAVY, NAVY, RISK, SLATE, SLATE]),
                connector=dict(fillcolor="#EEF1F4", line=dict(color=LIGHT_GRAY, width=1)),
                hovertemplate="%{y}<br>%{x:,.0f} accounts<br>%{percentPrevious:.1%} of prior step<extra></extra>",
            )
        )
        st.plotly_chart(style(fig, 380, f"Activation funnel: {seg_choice}"), width="stretch")

    with c2:
        fig = go.Figure()
        for seg in ["Enterprise", "AI_Native", "Mid_Market", "PLG_Self_Serve"]:
            d = qoq[qoq["segment"] == seg]
            fig.add_trace(
                go.Scatter(
                    x=d["cohort_quarter"],
                    y=d["step3_rate"],
                    name=seg,
                    mode="lines+markers",
                    line=dict(color=SEGMENT_COLORS[seg], width=2),
                    marker=dict(size=8),
                    customdata=d["qoq_delta_pp"],
                    hovertemplate=f"{seg}<br>%{{x}}: %{{y:.1%}}<br>QoQ %{{customdata:+.1f}} pts<extra></extra>",
                )
            )
        if cliff_q:
            fig.add_vline(x=cliff_q, line=dict(color=MUTED_INK, width=1, dash="dot"))
            fig.add_annotation(
                x=cliff_q,
                y=0.70,
                text=f"Step 3 cliff, {cliff_q}",
                showarrow=False,
                xanchor="left",
                xshift=6,
                font=dict(color=MUTED_INK, size=11),
            )
        fig.update_yaxes(tickformat=".0%", range=[0.3, 0.75])
        st.plotly_chart(
            style(fig, 420, "Step 2 to Step 3 conversion by signup cohort (workspace to SSO / API key)"),
            width="stretch",
        )

    st.subheader("Diagnosis")
    st.markdown(
        f"""
- **Where:** the leak sits between `02_workspace_created` and `03_sso_or_api_key_configured`.
  Signup to workspace and SSO / API key to production traffic hold within a few points across cohorts.
- **When:** the drop starts with the **{cliff_q}** cohort. PLG_Self_Serve and Mid_Market fall from
  **{pct(pre_rate)}** to **{pct(post_rate)}**, a {abs(post_rate - pre_rate) * 100:.0f}-point decline that has not recovered.
- **Who is unaffected:** Enterprise holds at **{pct(ent_rate)}** and AI_Native is flat, so the cause is
  specific to the self-serve setup path, not demand.
- **Cost:** about **{lost_accounts:,.0f}** accounts that would have configured SSO or an API key at the
  prior rate did not. Next step: audit the post-workspace setup flow shipped in {cliff_q}
  (SSO and API-key configuration UX, docs and onboarding email cadence).
"""
    )
    st.subheader("Is the drop real? Significance, control group and seasonality")
    sig, did = f["step3_significance"], f["step3_did"]
    c1, c2 = st.columns([1, 1.3])
    with c1:
        tests = sig[sig["cohort_quarter"] == cliff_q].copy() if cliff_q else sig.head(0)
        tests["p_value"] = tests["z_score"].map(two_sided_p)
        tests["result"] = [
            ("Significant drop" if z < 0 else "Significant rise") if pv < 0.05 else "Not significant"
            for z, pv in zip(tests["z_score"], tests["p_value"], strict=False)
        ]
        tests["p_value"] = tests["p_value"].map(lambda p: "< 0.0001" if p < 1e-4 else f"{p:.3f}")
        st.markdown(f"**Two-proportion z-test, {cliff_q} vs prior cohort**")
        st.dataframe(
            fmt_table(tests, pct_cols=["prior_step3_rate", "step3_rate"])[
                ["segment", "prior_step3_rate", "step3_rate", "workspace_created", "z_score", "p_value", "result"]
            ],
            hide_index=True,
            width="stretch",
            column_config={
                "segment": "Segment",
                "prior_step3_rate": "Prior rate",
                "step3_rate": "Rate",
                "workspace_created": "n",
                "z_score": "z",
                "p_value": "p",
                "result": "Result",
            },
        )
        dip_q = sorted(set(did.loc[did["all_segment_dip"], "cohort_quarter"]))
        st.markdown(
            f"""
Only PLG and Mid-Market show a significant drop. Control segments move a few points either way from
quarter to quarter, which is ordinary cohort noise at these sample sizes.

**Control group.** Enterprise and AI_Native did not get the setup-path change, so they serve as the
control. The difference-in-differences effect for PLG and Mid-Market holds at roughly
**{did[did["segment"].isin(affected) & (did["cohort_quarter"] >= (cliff_q or ""))]["did_effect_pp"].mean():.0f} points**
in every quarter since {cliff_q}.

**Seasonality.** {", ".join(dip_q) if dip_q else "No quarter"} shows a dip in every segment at once (year-end
evaluation traffic). Because it hits the control too, the diff-in-diff nets it out and the cliff
detector does not flag it.
"""
        )
    with c2:
        fig = go.Figure()
        for seg in ["Mid_Market", "PLG_Self_Serve", "AI_Native"]:
            d = did[did["segment"] == seg]
            fig.add_trace(
                go.Scatter(
                    x=d["cohort_quarter"],
                    y=d["did_effect_pp"],
                    name=seg,
                    mode="lines+markers",
                    line=dict(color=SEGMENT_COLORS[seg], width=2),
                    marker=dict(size=8),
                    hovertemplate=f"{seg}<br>%{{x}}: %{{y:+.1f}} pts vs control<extra></extra>",
                )
            )
        for q in dip_q:
            fig.add_vrect(x0=q, x1=q, line=dict(color=LIGHT_GRAY, width=12), opacity=0.5)
            fig.add_annotation(x=q, y=4, text="all-segment dip", showarrow=False, font=dict(color=MUTED_INK, size=11))
        fig.add_hline(y=0, line=dict(color=MUTED_INK, width=1))
        fig.update_yaxes(ticksuffix=" pts", range=[-32, 8])
        st.plotly_chart(
            style(fig, 360, "Step 3 change vs 2025-Q1, net of control (diff-in-diff, pts)"), width="stretch"
        )

    st.subheader("Hypothesis and test plan")
    post_cohorts = matrix[matrix["segment"].isin(affected) & (matrix["cohort_quarter"] > (cliff_q or ""))]
    full_q = post_cohorts[post_cohorts["cohort_quarter_start"] < post_cohorts["cohort_quarter_start"].max()]
    weekly = full_q.groupby("cohort_quarter")["workspace_created"].sum().median() / 13
    c1, c2 = st.columns([1.3, 1])
    with c1:
        st.markdown(
            f"""
**Hypothesis.** A change to the self-serve SSO / API-key setup step in {cliff_q} added friction for accounts
without a sales-assisted onboarding path. Enterprise (assisted) and AI_Native (API-first, setup in docs) were
unaffected, which fits a UI or flow change rather than a demand shift.

**Test.** Restore the prior setup flow for a random 50% of new PLG and Mid-Market workspaces.
Primary metric: Step 2 to Step 3 conversion within 14 days of workspace creation. Guardrail: Step 4
(production traffic) rate. Decision rule: ship the winning arm if the two-sided test clears alpha = 0.05.
"""
        )
    with c2:
        weeks = st.slider("Test length (weeks)", 2, 8, 4, 1, key="exp_weeks")
        design = design_experiment(post_rate, weekly, weeks=weeks)
        need = weeks_to_detect(post_rate, 0.05, weekly)
        e = st.columns(3)
        e[0].metric("Workspaces / week", f"{weekly:,.0f}")
        e[1].metric("MDE (abs)", f"{design.mde_abs * 100:.1f} pts")
        e[2].metric("Weeks for 5-pt lift", f"{need}")
        st.caption(
            f"Baseline {pct(post_rate)}, 50/50 split, alpha 0.05, power 0.80, {design.n_per_arm:,.0f} workspaces per arm. "
            f"Restoring the prior rate would be a {(pre_rate - post_rate) * 100:.0f}-point lift, far above the MDE."
        )

    with st.expander("Cohort conversion matrix"):
        show = matrix.drop(columns=["cohort_quarter_start"])
        show = fmt_table(show, pct_cols=[c for c in show.columns if c.startswith("conv_")])
        st.dataframe(
            show,
            hide_index=True,
            width="stretch",
        )
    inspect_sql("01_activation_funnel.sql")

# ---------------------------------------------------------------------------
# Tab 2: PQL velocity and leakage
# ---------------------------------------------------------------------------
with tab2:
    p = query_file("02_pql_scoring.sql")
    lift, split, queue, by_region = (
        p["tier_lift"],
        p["tier1_routing_split"],
        p["unassigned_tier1_queue"],
        p["unassigned_tier1_by_region"],
    )
    t1 = lift.set_index("pql_tier").loc["Tier 1"]
    split_i = split.set_index("ownership")
    owned = split_i.loc["AE-owned"]
    nurture = split_i.loc["Unassigned (self-serve nurture)"]
    gap_per_account = (
        owned["conversion_rate"] * owned["median_acv_usd"] - nurture["conversion_rate"] * nurture["median_acv_usd"]
    )

    k = st.columns(4)
    k[0].metric("Tier 1 AI PQLs", f"{int(t1['accounts']):,}")
    k[1].metric("Tier 1 with no AE owner", pct(t1["unassigned_share"], 0))
    k[2].metric("Tier 1 ACV vs non-PQL", f"{t1['acv_lift_vs_non_pql']:.1f}x")
    k[3].metric("Tier 1 speed to close vs non-PQL", f"{t1['velocity_lift_vs_non_pql']:.1f}x")

    tier_colors = [NAVY, GRAY, LIGHT_GRAY]
    cols = st.columns(3)
    specs = [
        ("conversion_rate", "Conversion to paid", ".0%", "%{y:.1%}"),
        ("median_acv_usd", "Median won ACV", "$,.0f", "$%{y:,.0f}"),
        ("median_days_to_close", "Median days to close", ",.0f", "%{y:.0f} days"),
    ]
    for col, (field, label, fmt, hover) in zip(cols, specs, strict=False):
        fig = go.Figure(
            go.Bar(
                x=lift["pql_tier"],
                y=lift[field],
                marker=dict(color=tier_colors, line=dict(color="white", width=2)),
                text=lift[field],
                texttemplate=hover.replace("%{y", "%{text"),
                textposition="outside",
                cliponaxis=False,
                hovertemplate=f"%{{x}}<br>{label}: {hover}<extra></extra>",
            )
        )
        fig.update_yaxes(tickformat=fmt, rangemode="tozero")
        col.plotly_chart(style(fig, 320, label + " by PQL tier"), width="stretch")

    st.markdown(
        f"""
Tier 1 accounts (AI-native, 3+ weekly active devs, 50%+ week-over-week API growth) close in
**{t1["median_days_to_close"]:.0f} days** at a **{usd(t1["median_acv_usd"])}** median ACV, against
{lift.loc[lift["pql_tier"] != "Tier 1", "median_days_to_close"].median():.0f} days for non-PQL accounts.
Yet **{pct(t1["unassigned_share"], 0)}** of them have no AE. AE-owned Tier 1 accounts convert at
**{pct(owned["conversion_rate"])}** with a **{usd(owned["median_acv_usd"])}** median ACV; the same tier left in
self-serve nurture converts at **{pct(nurture["conversion_rate"])}** at **{usd(nurture["median_acv_usd"])}**.
Expected ARR per routed account rises by about **{usd(gap_per_account)}**.
"""
    )

    st.subheader("Routing policy: where to set the cutoff")
    curve = p["threshold_curve"]
    _, _, _, route_cap = run_decision_support(
        st.session_state.get("opt_hc", optimizer_inputs().current_headcount),
        st.session_state.get("opt_sla", 25),
        st.session_state.get("opt_capture", 60) / 100,
    )
    choice = choose_routing_cutoff(curve, route_cap)
    c1, c2 = st.columns([1.3, 1])
    with c1:
        fig = go.Figure()
        fig.add_trace(
            go.Scatter(
                x=curve["score_cutoff"],
                y=curve["precision"],
                name="Precision (share routed that convert)",
                mode="lines+markers",
                line=dict(color=NAVY, width=2),
                marker=dict(size=8),
                hovertemplate="Cutoff %{x}<br>Precision %{y:.1%}<extra></extra>",
            )
        )
        fig.add_trace(
            go.Scatter(
                x=curve["score_cutoff"],
                y=curve["recall"],
                name="Recall (share of all converters captured)",
                mode="lines+markers",
                line=dict(color=GRAY, width=2),
                marker=dict(size=8),
                hovertemplate="Cutoff %{x}<br>Recall %{y:.1%}<extra></extra>",
            )
        )
        fig.add_vline(x=float(choice["score_cutoff"]), line=dict(color=RISK, width=1, dash="dot"))
        fig.add_annotation(
            x=float(choice["score_cutoff"]),
            y=1.0,
            text=f"Capacity-fit cutoff: {int(choice['score_cutoff'])}",
            showarrow=False,
            xanchor="right",
            xshift=-6,
            font=dict(color=RISK, size=11),
        )
        fig.update_xaxes(range=[103, -3], title="PQL score cutoff (route at or above)")
        fig.update_yaxes(tickformat=".0%", range=[0, 1.05])
        st.plotly_chart(style(fig, 360, "Precision and recall by score cutoff"), width="stretch")
    with c2:
        st.markdown(
            f"""
**Policy.** Route an account to an AI_Native AE when its score clears the cutoff and it has no owner.
The cutoff is the lowest score whose routable queue fits the AE slots left after open pipeline and
whitespace under the optimized plan (**{route_cap:,.0f} slots** this quarter), with precision held
above 30%.

**Recommended cutoff: {int(choice["score_cutoff"])}.** Routes **{int(choice["unassigned_open_180d"]):,}** accounts,
precision **{pct(choice["precision"])}**, recall **{pct(choice["recall"])}**. Lowering the cutoff to 85 (all of
Tier 1) needs **{max(int(curve.set_index("score_cutoff").loc[85, "unassigned_open_180d"] - route_cap), 0):,}** more slots;
the shadow prices on the capacity tab show what an added AI_Native AE returns.
"""
        )

    st.subheader("Rejected signal: raw API volume")
    decoy = p["decoy_signal_check"]
    c1, c2 = st.columns([1, 1.3])
    with c1:
        fig = go.Figure(
            go.Bar(
                x=decoy["scope"],
                y=decoy["lift"],
                marker=dict(
                    color=[NAVY if s == "Pooled" else GRAY for s in decoy["scope"]], line=dict(color="white", width=2)
                ),
                text=[f"{v:.2f}x" for v in decoy["lift"]],
                textposition="outside",
                cliponaxis=False,
                hovertemplate="%{x}<br>Lift %{y:.2f}x<extra></extra>",
            )
        )
        fig.add_hline(y=1.0, line=dict(color=MUTED_INK, width=1, dash="dot"))
        fig.update_yaxes(ticksuffix="x", range=[0, max(decoy["lift"].max() * 1.25, 1.5)])
        st.plotly_chart(style(fig, 300, "Conversion lift, top-quartile API volume vs rest (non-PQL)"), width="stretch")
    with c2:
        pooled = decoy.set_index("scope").loc["Pooled", "lift"]
        st.markdown(
            f"""
High raw API volume looks like a buying signal: pooled across non-PQL accounts, the top quartile converts
**{pooled:.2f}x** as often as the rest. Within each segment the lift disappears (about 1.0x). AI_Native
accounts run more API traffic and convert slightly better for reasons unrelated to volume, so the pooled
number is a segment-mix effect. Raw volume stays out of the score; week-over-week growth, which holds
within segment, stays in.
"""
        )

    c1, c2 = st.columns([1.6, 1])
    with c1:
        st.markdown(f"**Top 25 unassigned Tier 1 AI accounts** ({len(queue):,} in queue)")
        st.dataframe(
            fmt_table(queue.head(25), pct_cols=["wow_api_growth"])[
                [
                    "queue_rank",
                    "account_id",
                    "company_domain",
                    "region",
                    "days_since_signup",
                    "weekly_active_devs",
                    "api_calls_7d",
                    "wow_api_growth",
                    "pql_score",
                ]
            ],
            hide_index=True,
            width="stretch",
            height=420,
            column_config={
                "queue_rank": st.column_config.NumberColumn("Rank"),
                "account_id": "Account",
                "company_domain": "Domain",
                "region": "Region",
                "days_since_signup": st.column_config.NumberColumn("Days since signup"),
                "weekly_active_devs": st.column_config.NumberColumn("Weekly devs"),
                "api_calls_7d": st.column_config.NumberColumn("API calls 7d", format="localized"),
                "wow_api_growth": "WoW API growth",
                "pql_score": st.column_config.NumberColumn("PQL score", format="%d"),
            },
        )
    with c2:
        st.markdown("**Tier 1 outcomes by ownership**")
        st.dataframe(
            fmt_table(split, usd_cols=["median_acv_usd"], pct_cols=["share_of_tier1", "conversion_rate"]),
            hide_index=True,
            width="stretch",
            column_config={
                "ownership": "Ownership",
                "accounts": st.column_config.NumberColumn("Accounts", format="localized"),
                "share_of_tier1": "Share",
                "conversion_rate": "Conversion",
                "median_acv_usd": "Median ACV",
                "median_days_to_close": st.column_config.NumberColumn("Median days"),
            },
        )
        st.markdown("**Unassigned Tier 1 queue by region**")
        st.dataframe(
            by_region,
            hide_index=True,
            width="stretch",
            column_config={
                "region": "Region",
                "queue_accounts": st.column_config.NumberColumn("In queue"),
                "routable_last_180d": st.column_config.NumberColumn("Routable (180d)"),
                "avg_pql_score": st.column_config.NumberColumn("Avg score", format="%.1f"),
            },
        )
    inspect_sql("02_pql_scoring.sql")

# ---------------------------------------------------------------------------
# Tab 3: Capacity and optimizer
# ---------------------------------------------------------------------------
with tab3:
    cap = query_file("03_rep_capacity_model.sql")
    pods, reps = cap["pod_capacity"], cap["rep_capacity"]

    starved = pods[pods["pod_status"] == "STARVED"]
    over = pods[pods["pod_status"] == "OVER_ALLOCATED"]
    k = st.columns(4)
    k[0].metric("AE headcount", f"{int(pods['headcount'].sum())}")
    k[1].metric("Starved pods (<2.5x)", f"{len(starved)}")
    k[1].caption(", ".join(starved["pod"]))
    k[2].metric("Over-allocated pods (>4.5x)", f"{len(over)}")
    k[2].caption(", ".join(over["pod"]))
    k[3].metric("Open pipeline", usd(pods["open_pipeline_usd"].sum()))

    c1, c2 = st.columns([1.2, 1])
    with c1:
        d = pods.sort_values("pipeline_coverage")
        fig = go.Figure(
            go.Bar(
                y=d["pod"],
                x=d["pipeline_coverage"],
                orientation="h",
                marker=dict(color=[STATUS_COLORS[s] for s in d["pod_status"]], line=dict(color="white", width=2)),
                text=[f"{v:.1f}x  {s}" for v, s in zip(d["pipeline_coverage"], d["pod_status"], strict=False)],
                textposition="outside",
                cliponaxis=False,
                customdata=d[["win_rate_ttm", "opp_load_pct", "avg_open_age_days"]],
                hovertemplate=(
                    "%{y}<br>Coverage %{x:.2f}x<br>Win rate %{customdata[0]:.1%}"
                    "<br>Opp load %{customdata[1]:.0%} of capacity<br>Avg open age %{customdata[2]:.0f} days<extra></extra>"
                ),
            )
        )
        for xv, lbl in [(2.5, "2.5x"), (4.5, "4.5x")]:
            fig.add_vline(x=xv, line=dict(color=MUTED_INK, width=1, dash="dot"))
            fig.add_annotation(
                x=xv,
                y=0,
                yref="paper",
                yanchor="top",
                yshift=-22,
                text=lbl,
                showarrow=False,
                font=dict(color=MUTED_INK, size=11),
            )
        fig.update_xaxes(ticksuffix="x", range=[0, pods["pipeline_coverage"].max() * 1.35])
        st.plotly_chart(style(fig, 400, "Pipeline coverage by pod (open pipeline / remaining quota)"), width="stretch")
    with c2:
        fig = go.Figure()
        for status, color in STATUS_COLORS.items():
            d = pods[pods["pod_status"] == status]
            if d.empty:
                continue
            fig.add_trace(
                go.Scatter(
                    x=d["pipeline_coverage"],
                    y=d["win_rate_ttm"],
                    mode="markers+text",
                    name=status,
                    text=d["pod"],
                    textposition="middle left" if status == "OVER_ALLOCATED" else "middle right",
                    texttemplate="%{text}" if status != "BALANCED" else " ",
                    textfont=dict(size=10, color=MUTED_INK),
                    marker=dict(size=d["headcount"] * 2.2 + 8, color=color, line=dict(color="white", width=2)),
                    customdata=d[["headcount", "opp_load_pct"]],
                    hovertemplate=(
                        "%{text}<br>Coverage %{x:.2f}x<br>Win rate %{y:.1%}<br>%{customdata[0]} AEs, "
                        "load %{customdata[1]:.0%}<extra></extra>"
                    ),
                )
            )
        fig.update_xaxes(ticksuffix="x", title="Pipeline coverage", range=[1.2, pods["pipeline_coverage"].max() + 0.8])
        fig.update_yaxes(tickformat=".0%", title="Win rate, trailing 365 days")
        st.plotly_chart(style(fig, 400, "Coverage vs win rate (marker size = AE headcount)"), width="stretch")

    st.subheader("Reallocation optimizer")
    st.caption(
        "Mixed-integer program (scipy.optimize.milp). Maximizes projected Closed-Won ARR this quarter subject to the "
        "headcount budget, per-rep SLA cap, transfer ramp, 60% territory coverage floors, quota ceilings and the "
        "routable Tier 1 PQL supply. The current state is scored with overflow work beyond SLA at half win rate."
    )
    current_hc = int(pods["headcount"].sum())
    s1, s2, s3 = st.columns(3)
    hc = s1.slider("Total AE headcount budget", current_hc - 8, current_hc + 10, current_hc, 1, key="opt_hc")
    sla = s2.slider("Max open opps per rep (SLA)", 10, 40, 25, 1, key="opt_sla")
    capture = s3.slider("Share of Tier 1 PQLs routed (%)", 0, 100, 60, 5, key="opt_capture") / 100

    res = run_optimizer(hc, sla, capture)
    k = st.columns(4)
    k[0].metric("Current state ARR (qtr)", usd(res.baseline.arr, 2))
    k[1].metric(
        "Optimized ARR (qtr)",
        usd(res.optimized.arr, 2),
        f"{usd(res.incremental_arr, 2)} ({res.incremental_arr / res.baseline.arr:+.1%})",
    )
    k[2].metric(
        "Reps moved",
        f"{int(res.moves.loc[res.moves['from_pod'] != 'New hire', 'reps'].sum()) if not res.moves.empty else 0}",
    )
    k[3].metric("Tier 1 PQLs routed", f"{res.pql_routed:,.0f}")
    k[3].caption(f"{pct(res.pql_routing_pct, 0)} of the routable Tier 1 queue")

    c1, c2 = st.columns([1.1, 1])
    with c1:
        w = res.waterfall
        fig = go.Figure(
            go.Waterfall(
                x=w["step"],
                y=w["arr_usd"],
                measure=w["measure"],
                text=[
                    usd(v, 2) if m != "relative" else ("+" if v >= 0 else "") + usd(v, 2)
                    for v, m in zip(w["arr_usd"], w["measure"], strict=False)
                ],
                textposition="outside",
                cliponaxis=False,
                increasing=dict(marker=dict(color=SLATE)),
                decreasing=dict(marker=dict(color=RISK)),
                totals=dict(marker=dict(color=NAVY)),
                connector=dict(line=dict(color=LIGHT_GRAY, width=1)),
                hovertemplate="%{x}<br>$%{y:,.0f}<extra></extra>",
            )
        )
        lo = min(res.baseline.arr, res.optimized.arr) * 0.9
        hi = max(res.baseline.arr, res.optimized.arr) * 1.06
        fig.update_yaxes(tickformat="$.3s", range=[lo, hi])
        st.plotly_chart(style(fig, 400, "Baseline vs. optimized projected ARR"), width="stretch")
    with c2:
        st.markdown("**Headcount moves**")
        if res.moves.empty:
            st.write("No moves improve ARR under these settings.")
        else:
            st.dataframe(
                res.moves,
                hide_index=True,
                width="stretch",
                column_config={"from_pod": "From", "to_pod": "To", "reps": st.column_config.NumberColumn("Reps")},
            )
        net = res.pod_plan.sort_values("shift")
        fig = go.Figure(
            go.Bar(
                y=net["pod"],
                x=net["shift"],
                orientation="h",
                marker=dict(
                    color=[RISK if v < 0 else SLATE if v > 0 else LIGHT_GRAY for v in net["shift"]],
                    line=dict(color="white", width=2),
                ),
                text=[f"{v:+d}" if v else "0" for v in net["shift"]],
                textposition="outside",
                cliponaxis=False,
                hovertemplate="%{y}<br>Net change %{x:+d} reps<extra></extra>",
            )
        )
        fig.update_xaxes(dtick=1, zeroline=True, zerolinecolor=MUTED_INK)
        st.plotly_chart(style(fig, 300, "Net AE shift by pod"), width="stretch")

    st.markdown("**Pod plan: current vs optimized**")
    plan = res.pod_plan[
        [
            "pod",
            "pod_status",
            "pipeline_coverage",
            "current_headcount",
            "optimal_headcount",
            "shift",
            "current_opps_per_rep",
            "optimal_opps_per_rep",
            "current_utilization_pct",
            "optimal_utilization_pct",
            "pql_opps_routed",
            "current_arr",
            "optimal_arr",
            "arr_change",
        ]
    ]
    st.dataframe(
        fmt_table(
            plan,
            usd_cols=["current_arr", "optimal_arr", "arr_change"],
            pct_cols=["current_utilization_pct", "optimal_utilization_pct"],
        ),
        hide_index=True,
        width="stretch",
        column_config={
            "pod": "Pod",
            "pod_status": "Status",
            "pipeline_coverage": st.column_config.NumberColumn("Coverage", format="%.2fx"),
            "current_headcount": "AEs now",
            "optimal_headcount": "AEs optimal",
            "shift": st.column_config.NumberColumn("Shift", format="%+d"),
            "current_opps_per_rep": st.column_config.NumberColumn("Opps/rep now", format="%.1f"),
            "optimal_opps_per_rep": st.column_config.NumberColumn("Opps/rep optimal", format="%.1f"),
            "current_utilization_pct": "Utilization now",
            "optimal_utilization_pct": "Utilization optimal",
            "pql_opps_routed": st.column_config.NumberColumn("PQLs routed", format="%.0f"),
            "current_arr": "ARR now",
            "optimal_arr": "ARR optimal",
            "arr_change": "ARR change",
        },
    )
    st.subheader("Ranges and timing")
    shadow, sens, phased, _ = run_decision_support(hc, sla, capture)
    c1, c2 = st.columns(2)
    with c1:
        d = shadow.sort_values("marginal_arr_this_qtr")
        fig = go.Figure(
            go.Bar(
                y=d["pod"],
                x=d["marginal_arr_this_qtr"],
                orientation="h",
                marker=dict(
                    color=[
                        SLATE if v >= d["marginal_arr_this_qtr"].max() - 1 else GRAY for v in d["marginal_arr_this_qtr"]
                    ],
                    line=dict(color="white", width=2),
                ),
                text=[usd(v) for v in d["marginal_arr_this_qtr"]],
                textposition="outside",
                cliponaxis=False,
                customdata=d["marginal_arr_ramped"],
                hovertemplate="%{y}<br>This quarter: $%{x:,.0f}<br>Once ramped (approx.): $%{customdata:,.0f}<extra></extra>",
            )
        )
        fig.update_xaxes(tickformat="$.2s", range=[0, d["marginal_arr_this_qtr"].max() * 1.3])
        st.plotly_chart(style(fig, 380, "Shadow price: ARR from one more AE, by pod (this quarter)"), width="stretch")
        best = shadow.iloc[0]
        st.caption(
            f"One more AE in {best['pod']} is worth about {usd(best['marginal_arr_this_qtr'])} this quarter at a "
            f"{OptimizerSettings().transfer_ramp:.0%} ramp, about {usd(best['marginal_arr_ramped'])} per quarter once ramped. "
            "Compare against fully loaded AE cost when deciding on new hires."
        )
    with c2:
        fig = go.Figure()
        base = sens["base"].iloc[0]
        fig.add_trace(
            go.Bar(
                y=sens["assumption"],
                x=sens["incremental_low"] - base,
                base=base,
                orientation="h",
                name="Low case",
                marker=dict(color=GRAY, line=dict(color="white", width=2)),
                customdata=sens[["low_case", "incremental_low"]],
                hovertemplate="%{y}<br>%{customdata[0]}: $%{customdata[1]:,.0f}<extra></extra>",
            )
        )
        fig.add_trace(
            go.Bar(
                y=sens["assumption"],
                x=sens["incremental_high"] - base,
                base=base,
                orientation="h",
                name="High case",
                marker=dict(color=NAVY, line=dict(color="white", width=2)),
                customdata=sens[["high_case", "incremental_high"]],
                hovertemplate="%{y}<br>%{customdata[0]}: $%{customdata[1]:,.0f}<extra></extra>",
            )
        )
        fig.add_vline(x=base, line=dict(color=MUTED_INK, width=1))
        fig.update_layout(barmode="overlay")
        fig.update_xaxes(tickformat="$.2s", title="Incremental ARR vs current state")
        st.plotly_chart(style(fig, 380, f"Sensitivity of the {usd(base)} gain"), width="stretch")
        st.caption(
            "Every case stays positive. The gain is most sensitive to how well AEs convert routed Tier 1 accounts."
        )

    fig = go.Figure()
    fig.add_trace(
        go.Bar(
            x=phased["quarter"],
            y=phased["incremental_arr"],
            marker=dict(color=SLATE, line=dict(color="white", width=2)),
            error_y=dict(
                type="data",
                symmetric=False,
                color=MUTED_INK,
                thickness=1.5,
                width=8,
                array=phased["incremental_p90"] - phased["incremental_arr"],
                arrayminus=phased["incremental_arr"] - phased["incremental_p10"],
            ),
            text=[
                f"{usd(v)}<br>({usd(lo)} to {usd(hi)})"
                for v, lo, hi in zip(
                    phased["incremental_arr"], phased["incremental_p10"], phased["incremental_p90"], strict=False
                )
            ],
            textposition="inside",
            insidetextanchor="end",
            textfont=dict(color="white"),
            customdata=phased[["transfer_ramp", "cumulative_incremental"]],
            hovertemplate="%{x}<br>Moved-rep ramp %{customdata[0]:.0%}<br>Incremental $%{y:,.0f}"
            "<br>Cumulative $%{customdata[1]:,.0f}<extra></extra>",
        )
    )
    fig.update_yaxes(tickformat="$.2s", rangemode="tozero")
    c1, c2 = st.columns([1.3, 1])
    c1.plotly_chart(
        style(fig, 340, "Incremental ARR by quarter as moved reps ramp (bar: P50 plan, whisker: P10 to P90)"),
        width="stretch",
    )
    with c2:
        st.markdown(
            f"""
**Phasing.** Moved reps run at 60%, 85%, then 100% productivity; reps already ramping follow 50%, 80%, 100%.
Three-quarter cumulative gain: **{usd(phased["cumulative_incremental"].iloc[-1])}**.

**Range.** P10 to P90 from 2,000 joint draws of pod win rate (sd 10%), pod ACV (sd 8%) and AE-owned
Tier 1 conversion (sd 12%), with common random numbers across current state and plan.
"""
        )
    with st.expander("What this model ignores"):
        st.markdown("\n".join(f"- {line}" for line in MODEL_LIMITATIONS))

    with st.expander("Rep-level capacity detail"):
        st.dataframe(
            fmt_table(
                reps,
                usd_cols=["quarterly_quota_usd", "won_acv_qtd", "remaining_quota_usd", "open_pipeline_usd"],
                pct_cols=["win_rate_ttm", "opp_load_pct", "coverage_percentile"],
            ),
            hide_index=True,
            width="stretch",
            column_config={
                "quarterly_quota_usd": "Quota",
                "won_acv_qtd": "Won QTD",
                "remaining_quota_usd": "Remaining quota",
                "open_pipeline_usd": "Open pipeline",
                "pipeline_coverage": st.column_config.NumberColumn("Coverage", format="%.2fx"),
                "win_rate_ttm": "Win rate",
                "opp_load_pct": "Opp load",
                "coverage_percentile": "Coverage pctile",
            },
        )
    with st.expander("Optimizer formulation"):
        import model.capacity_optimizer as co

        st.code(co.__doc__.strip(), language="text")
    inspect_sql("03_rep_capacity_model.sql")
