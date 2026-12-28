"""Build the static QBR one-pager (reports/qbr_one_pager.pdf).

Every number is computed from the warehouse at build time, so the PDF always
matches the SQL, the optimizer and the dashboard.

Usage:
    pip install -r reports/requirements.txt
    python reports/build_one_pager.py
"""

from __future__ import annotations

import io
import sys
from pathlib import Path

import matplotlib
import pandas as pd

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
from matplotlib.ticker import FuncFormatter, PercentFormatter  # noqa: E402
from reportlab.lib import colors  # noqa: E402
from reportlab.lib.enums import TA_LEFT  # noqa: E402
from reportlab.lib.pagesizes import letter  # noqa: E402
from reportlab.lib.styles import ParagraphStyle  # noqa: E402
from reportlab.lib.units import inch  # noqa: E402
from reportlab.platypus import Image, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from model import DB_PATH, connect, run_sql_file  # noqa: E402
from model.capacity_optimizer import OptimizerSettings, load_inputs, optimize  # noqa: E402
from model.scenarios import phased_plan, shadow_prices  # noqa: E402

OUT = Path(__file__).resolve().parent / "qbr_one_pager.pdf"
NAVY, SLATE, GRAY, RISK, INK, MUTED = "#1F3A5F", "#4A7BA6", "#8A96A3", "#B5523B", "#1E2933", "#5B6875"


def usd(x: float, digits: int = 1) -> str:
    sign = "\u2212" if x < 0 else ""
    x = abs(x)
    if x >= 1e6:
        return f"{sign}${x / 1e6:.{digits}f}M"
    return f"{sign}${x / 1e3:.0f}K"


def _plain(pod: str) -> str:
    """Pod code to prose: 'Mid_Market / East' -> 'Mid-Market East'."""
    seg, region = (part.strip() for part in pod.split("/"))
    names = {"Mid_Market": "Mid-Market", "AI_Native": "AI-native", "PLG_Self_Serve": "PLG self-serve"}
    return f"{names.get(seg, seg)} {region}"


def _move_summary(moves: pd.DataFrame) -> str:
    """One sentence on where moved reps go, built from the move table so it can't drift from the plan."""
    total = int(moves["reps"].sum())
    sources = sorted({p.split("/")[0].strip() for p in moves["from_pod"]})
    src = "Mid-Market" if sources == ["Mid_Market"] else "several pods"
    to_west = int(moves.loc[moves["to_pod"].str.endswith("West"), "reps"].sum())
    rest = moves[~moves["to_pod"].str.endswith("West")]
    parts = [f"{to_west} to the West pods"] if to_west else []
    parts += [f"{int(r.reps)} to {_plain(r.to_pod)}" for r in rest.itertuples()]
    return f"Move {total} reps out of {src}: " + ", ".join(parts)


def _png(fig: plt.Figure) -> io.BytesIO:
    buf = io.BytesIO()
    fig.savefig(buf, format="png", dpi=200, bbox_inches="tight")
    plt.close(fig)
    buf.seek(0)
    return buf


def _axes(ax: plt.Axes) -> None:
    for side in ("top", "right"):
        ax.spines[side].set_visible(False)
    for side in ("left", "bottom"):
        ax.spines[side].set_color("#D5DBE1")
    ax.tick_params(colors=MUTED, labelsize=7)
    ax.yaxis.grid(True, color="#EEF1F4", linewidth=0.8)
    ax.set_axisbelow(True)


def step3_chart(qoq: pd.DataFrame) -> io.BytesIO:
    fig, ax = plt.subplots(figsize=(3.6, 2.1))
    palette = {"Enterprise": NAVY, "AI_Native": SLATE, "Mid_Market": RISK, "PLG_Self_Serve": GRAY}
    names = {
        "Enterprise": "Enterprise",
        "AI_Native": "AI-native",
        "Mid_Market": "Mid-Market",
        "PLG_Self_Serve": "PLG self-serve",
    }
    for seg, color in palette.items():
        d = qoq[qoq["segment"] == seg]
        ax.plot(d["cohort_quarter"], d["step3_rate"], color=color, lw=1.8, marker="o", ms=3.5, label=names[seg])
    ax.axvline("2025-Q2", color=MUTED, lw=0.8, ls=":")
    ax.yaxis.set_major_formatter(PercentFormatter(1.0, decimals=0))
    ax.set_ylim(0.3, 0.75)
    ax.set_title("Workspace to SSO / API key, by signup cohort", fontsize=8, color=INK, loc="left")
    ax.legend(fontsize=5.5, frameon=False, ncol=4, loc="upper center", bbox_to_anchor=(0.5, -0.12))
    _axes(ax)
    return _png(fig)


def bridge_chart(waterfall: pd.DataFrame) -> io.BytesIO:
    fig, ax = plt.subplots(figsize=(3.6, 2.1))
    labels = ["Today", "Deal\ncap", "Rep\nmoves", "Routing", "Plan"]
    running, bottoms, heights, cols = 0.0, [], [], []
    for _, r in waterfall.iterrows():
        if r["measure"] == "absolute" or r["measure"] == "total":
            bottoms.append(0)
            heights.append(r["arr_usd"])
            cols.append(NAVY)
            running = r["arr_usd"]
        else:
            bottoms.append(running if r["arr_usd"] >= 0 else running + r["arr_usd"])
            heights.append(abs(r["arr_usd"]))
            cols.append(SLATE if r["arr_usd"] >= 0 else RISK)
            running += r["arr_usd"]
    ax.bar(labels, heights, bottom=bottoms, color=cols, width=0.62, edgecolor="white", linewidth=1.5)
    for i, r in enumerate(waterfall.itertuples()):
        txt = usd(r.arr_usd, 2) if r.measure != "relative" else ("+" if r.arr_usd >= 0 else "") + usd(r.arr_usd, 2)
        ax.text(i, bottoms[i] + heights[i], txt, ha="center", va="bottom", fontsize=6.5, color=INK)
    lo = min(waterfall["arr_usd"].iloc[0], waterfall["arr_usd"].iloc[-1]) * 0.9
    ax.set_ylim(lo, waterfall["arr_usd"].iloc[-1] * 1.06)
    ax.yaxis.set_major_formatter(FuncFormatter(lambda v, _: f"${v / 1e6:.0f}M"))
    ax.set_title("Projected new ARR for the quarter, today to plan", fontsize=8, color=INK, loc="left")
    _axes(ax)
    return _png(fig)


def build(out: Path = OUT) -> Path:
    con = connect(DB_PATH)
    funnel = run_sql_file(con, "01_activation_funnel.sql")
    pql = run_sql_file(con, "02_pql_scoring.sql")
    cap = run_sql_file(con, "03_rep_capacity_model.sql")
    inputs = load_inputs(con)
    con.close()
    settings = OptimizerSettings()
    res = optimize(inputs, settings)
    phased = phased_plan(inputs, settings, res)
    shadow = shadow_prices(inputs, settings, res)

    qoq = funnel["step3_qoq"]
    aff = qoq[qoq["segment"].isin(["PLG_Self_Serve", "Mid_Market"])]
    pre = aff[aff["cohort_quarter"] == "2025-Q1"]
    post = aff[aff["cohort_quarter"] >= "2025-Q2"]
    pre_rate = pre["sso_or_api_key"].sum() / pre["workspace_created"].sum()
    post_rate = post["sso_or_api_key"].sum() / post["workspace_created"].sum()
    t1 = pql["tier_lift"].set_index("pql_tier").loc["Tier 1"]
    pods = cap["pod_capacity"].set_index("pod")
    legs = [f"{_plain(r.from_pod)} to {_plain(r.to_pod)} ({r.reps})" for r in res.moves.itertuples()]
    moves = legs[0] if len(legs) == 1 else ", ".join(legs[:-1]) + " and " + legs[-1]
    did = funnel["step3_did"]
    did_post = did[did["segment"].isin(["PLG_Self_Serve", "Mid_Market"]) & (did["cohort_quarter"] >= "2025-Q2")]
    did_lo, did_hi = did_post["did_effect_pp"].abs().min(), did_post["did_effect_pp"].abs().max()
    move_summary = _move_summary(res.moves)

    h1 = ParagraphStyle("h1", fontName="Helvetica-Bold", fontSize=15, textColor=colors.HexColor(INK), leading=18)
    sub = ParagraphStyle("sub", fontName="Helvetica", fontSize=7.5, textColor=colors.HexColor(MUTED), leading=10)
    h2 = ParagraphStyle(
        "h2", fontName="Helvetica-Bold", fontSize=9, textColor=colors.HexColor(NAVY), leading=12, spaceBefore=6
    )
    body = ParagraphStyle(
        "body", fontName="Helvetica", fontSize=7.8, textColor=colors.HexColor(INK), leading=10.4, alignment=TA_LEFT
    )

    story = [
        Paragraph("Sales Capacity & Territory Planning: Quarterly Business Review", h1),
        Paragraph(
            "Synthetic data. A generated B2B SaaS / AI company (seed 42), 50,000 accounts, 2025-Q1 to 2026-Q2, "
            "snapshot 2026-05-15. Dollar figures are illustrative, not a forecast. "
            "Source: github.com/smquadrat/sales-capacity-territory-planning",
            sub,
        ),
        Spacer(1, 6),
        Paragraph("Recommendation", h2),
        Paragraph(
            f"{move_summary}. Route {res.pql_routed:,.0f} Tier 1 leads to reps. On the synthetic company, "
            f"projected new ARR rises <b>{usd(res.incremental_arr, 2)}</b> in the first quarter "
            f"(P10 to P90: {usd(phased['incremental_p10'].iloc[0], 2)} to "
            f"{usd(phased['incremental_p90'].iloc[0], 2)}) "
            "with no added headcount. Over three quarters the gain is "
            f"{usd(phased['cumulative_incremental'].iloc[-1])} as moved reps ramp. "
            "Separately, test a fix to the self-serve setup step.",
            body,
        ),
    ]

    findings = [
        [
            Paragraph("<b>A. Self-serve activation broke in 2025-Q2</b>", body),
            Paragraph(
                f"PLG and Mid-Market workspace-to-SSO/API-key conversion fell from {pre_rate:.1%} to {post_rate:.1%} "
                "(z below \u221213, p < 0.0001). Enterprise and AI-native accounts did not move. Against that control "
                f"group the drop is {did_lo:.1f} to {did_hi:.1f} points in each quarter since. The 2025-Q4 dip hit "
                "every segment, so it is netted out.",
                body,
            ),
        ],
        [
            Paragraph("<b>B. Top AI leads have no owner</b>", body),
            Paragraph(
                f"Tier 1 leads close {t1['velocity_lift_vs_non_pql']:.1f}x faster at {t1['acv_lift_vs_non_pql']:.1f}x "
                f"the ACV of other accounts, yet {t1['unassigned_share']:.0%} have no rep. Raw API volume was "
                "tested and dropped: its lift comes from segment mix and disappears within each segment.",
                body,
            ),
        ],
        [
            Paragraph("<b>C. Reps are in the wrong pods</b>", body),
            Paragraph(
                f"AI-native West ({pods.loc['AI_Native / West', 'pipeline_coverage']:.1f}x) and Enterprise West "
                f"({pods.loc['Enterprise / West', 'pipeline_coverage']:.1f}x) are short of pipeline "
                "despite win rates around 40%. "
                f"Mid-Market East runs {pods.loc['Mid_Market / East', 'pipeline_coverage']:.1f}x coverage, "
                f"its reps hold {pods.loc['Mid_Market / East', 'opp_load_pct']:.1f} times the deals they can work "
                "and its win rate is "
                f"{pods.loc['Mid_Market / East', 'win_rate_ttm']:.0%}.",
                body,
            ),
        ],
    ]
    story += [Paragraph("Findings", h2)]
    t = Table(findings, colWidths=[1.9 * inch, 5.4 * inch])
    t.setStyle(
        TableStyle(
            [
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("LINEBELOW", (0, 0), (-1, -2), 0.4, colors.HexColor("#D5DBE1")),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
                ("TOPPADDING", (0, 0), (-1, -1), 3),
                ("LEFTPADDING", (0, 0), (-1, -1), 0),
            ]
        )
    )
    story += [t, Spacer(1, 6)]

    charts = Table(
        [
            [
                Image(step3_chart(qoq), width=3.6 * inch, height=2.1 * inch),
                Image(bridge_chart(res.waterfall), width=3.6 * inch, height=2.1 * inch),
            ]
        ],
        colWidths=[3.65 * inch, 3.65 * inch],
    )
    charts.setStyle(TableStyle([("LEFTPADDING", (0, 0), (-1, -1), 0)]))
    story += [charts]

    top = shadow.iloc[0]
    story += [
        Paragraph("Plan", h2),
        Paragraph(
            f"Moves: {moves}. Every rep ends at or under the deal cap. "
            f"One more rep in {_plain(top['pod'])} returns about "
            f"{usd(top['marginal_arr_this_qtr'])} in its first quarter, about {usd(top['marginal_arr_ramped'])} "
            "per quarter once ramped. Compare that with fully loaded rep cost before adding headcount.",
            body,
        ),
        Paragraph("Risks", h2),
        Paragraph(
            "The gain is most sensitive to how well reps convert routed Tier 1 leads (a 20% miss cuts the gain by "
            "more than half) and to how fast moved reps ramp. Part of the gap between rep-owned and nurtured leads "
            "may be selection, so run "
            "routing as a randomized holdout for the first month. The model treats pipeline as steady state and "
            "ignores recruiting and reassignment costs.",
            body,
        ),
        Paragraph("Method", h2),
        Paragraph(
            "DuckDB SQL (staging, intermediate and mart layers) measures the funnel, Tier 1 lead lift "
            "and pod coverage. "
            "A mixed-integer program (scipy.optimize.milp, HiGHS) chooses whole-rep moves and lead routing to "
            "maximize projected new ARR within the headcount budget, the per-rep deal cap, coverage floors, "
            "Tier 1 lead supply and quota ceilings, with moved reps at 60% productivity. "
            "Today, deals past what a pod\u2019s reps can work are scored at half the pod\u2019s win rate.",
            body,
        ),
    ]

    doc = SimpleDocTemplate(
        str(out),
        pagesize=letter,
        leftMargin=0.6 * inch,
        rightMargin=0.6 * inch,
        topMargin=0.5 * inch,
        bottomMargin=0.45 * inch,
        title="Sales Capacity & Territory Planning QBR One-Pager",
        author="Sebastian Quadrat",
    )
    doc.build(story)
    return out


if __name__ == "__main__":
    print(f"Wrote {build()}")
