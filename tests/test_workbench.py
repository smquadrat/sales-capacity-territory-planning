"""The workbench: generated copy, the flip, Try this, the field registry and the app itself."""

from __future__ import annotations

import importlib.util
import re
import sys
from dataclasses import replace
from pathlib import Path

import duckdb
import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from model.capacity_optimizer import OptimizerSettings, load_inputs, optimize  # noqa: E402
from model.narrative import (  # noqa: E402
    bridge_thousands,
    flip_line,
    money,
    plan_numbers,
    result_line,
    routing_flip,
)
from model.scenarios import phased_plan  # noqa: E402

_spec = importlib.util.spec_from_file_location(
    "generate_synthetic_gtm", REPO_ROOT / "data" / "generate_synthetic_gtm.py"
)
gen = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(gen)


@pytest.fixture(scope="module")
def inputs(tmp_path_factory):
    c = duckdb.connect(str(gen.generate(tmp_path_factory.mktemp("wh") / "gtm.duckdb")), read_only=True)
    try:
        yield load_inputs(c)
    finally:
        c.close()


@pytest.fixture(scope="module")
def base(inputs):
    s = OptimizerSettings()
    r = optimize(inputs, s)
    return s, r, phased_plan(inputs, s, r)


# ---------------------------------------------------------------- copy at the defaults


def test_result_line_at_defaults(base):
    _, r, ph = base
    n = plan_numbers(r, ph)
    line = result_line(n)
    assert line.sentence == (
        "The model moves 7 of 49 reps and routes 196 of 326 routable Tier 1 leads. Projected new ARR for Q3 2026 "
        "rises $1.29M (7.2%). In 8 of 10 simulated quarters the change lands between $0.25M and $2.45M. Routing adds "
        "up to $0.90M, an upper bound until a holdout (a random set of eligible leads left without a rep) "
        "measures what a rep adds."
    )
    assert line.chip == "" and line.tone == "ok"


def test_numbers_in_the_line_come_from_the_model(base):
    _, r, ph = base
    n = plan_numbers(r, ph)
    assert n.reps_moved == int(r.moves["reps"].sum())
    assert n.routed == round(r.pql_routed) and n.routable == round(sum(r.routable_pql_by_region.values()))
    assert n.gain == pytest.approx(r.optimized.arr - r.baseline.arr)
    assert n.p10 == pytest.approx(ph.iloc[0]["incremental_p10"]) and n.p90 == pytest.approx(
        ph.iloc[0]["incremental_p90"]
    )
    assert money(n.gain) == "$1.29M" and money(n.route_step) == "$905K"


def test_bridge_in_thousands_sums_exactly(base):
    _, r, _ = base
    b = bridge_thousands(r)
    assert b == [("Today", 17870), ("Deal cap", -751), ("Move reps", 1138), ("Route leads", 905), ("Plan", 19162)]
    assert b[0][1] + sum(v for _, v in b[1:4]) == b[4][1]


def test_bridge_unit_follows_the_gain_box():
    from model.narrative import THOUSANDS, bridge_unit, reconciled

    # Default plan: the net change is over $1M, so the bridge reads in $M and the steps add up.
    steps = [-751_000.0, 1_138_000.0, 905_000.0]
    unit = bridge_unit(steps)
    shown, total = reconciled(steps, unit)
    assert unit.suffix == "M" and [unit.fmt(x, True) for x in shown] == ["−$0.75M", "+$1.14M", "+$0.90M"]
    assert round(sum(shown), 2) == total == 1.29
    # Routing switched off: the gain box shows $387K, so the bridge does too, in whole $K that add up.
    steps = [-751_400.0, 1_138_300.0, 0.0]
    unit = bridge_unit(steps)
    shown, total = reconciled(steps, unit)
    assert unit is THOUSANDS and unit.fmt(total, True) == "+$387K"
    assert sum(shown) == total


# ---------------------------------------------------------------- the flip


def test_flip_is_the_true_point(inputs, base):
    s, _, _ = base
    f = routing_flip(inputs, s)
    assert f.routing_on and f.solves <= 12
    assert 0.38 < f.conversion < 0.41

    def route_step(conv: float) -> float:
        return float(optimize(replace(inputs, tier1_ae_conversion=conv), s).waterfall["arr_usd"].iloc[3])

    assert route_step(f.conversion - 0.002) < 100
    assert route_step(f.conversion + 0.002) > 100
    assert flip_line(f, s.pql_capture, inputs.tier1_ae_conversion) == (
        "What would change the result: if rep-owned conversion falls to about 39%, routing adds nothing and the plan "
        "still gains $387K from the deal cap and the moves."
    )


def test_below_the_flip_routing_adds_nothing(inputs, base):
    s, _, _ = base
    f = routing_flip(inputs, s)
    r = optimize(replace(inputs, tier1_ae_conversion=0.39), s)
    assert r.waterfall["arr_usd"].iloc[3] < 100 and r.pql_routed < 1e-6
    assert r.incremental_arr == pytest.approx(f.rest, rel=1e-6)
    f2 = routing_flip(replace(inputs, tier1_ae_conversion=0.39), s)
    assert not f2.routing_on
    assert flip_line(f2, s.pql_capture, 0.39) == (
        "What would change the result: routing adds nothing at 39.0% rep-owned conversion. "
        "It starts to add value above 39.3%."
    )


# ---------------------------------------------------------------- edge copy


def test_no_routing_when_capture_is_zero(inputs):
    s = OptimizerSettings(pql_capture=0.0)
    r = optimize(inputs, s)
    line = result_line(plan_numbers(r))
    assert "routes no leads" in line.sentence and "routing step" not in line.sentence
    assert flip_line(routing_flip(inputs, s), 0.0, inputs.tier1_ae_conversion).startswith(
        "What would change the result: routing is off"
    )


def test_no_moves_when_moved_reps_are_unproductive(inputs):
    r = optimize(inputs, OptimizerSettings(transfer_ramp=0.2))
    line = result_line(plan_numbers(r))
    assert line.sentence.startswith("The model keeps every one of 49 reps in place")


def test_simulated_range_follows_the_ramp_setting(inputs):
    """The gain on screen has to sit inside the range printed beside it, whatever ramp the reader sets."""
    for ramp in (0.3, 0.6, 0.9, 1.0):
        s = OptimizerSettings(transfer_ramp=ramp)
        r = optimize(inputs, s)
        first = phased_plan(inputs, s, r).iloc[0]
        assert first["transfer_ramp"] == ramp
        assert first["incremental_p10"] <= first["incremental_arr"] <= first["incremental_p90"]
        assert first["incremental_arr"] == pytest.approx(r.incremental_arr, rel=1e-6)


def test_plan_below_today_is_named(inputs):
    # A loose ramp with no routing and a harsh cap: enforcing the cap costs more than the moves add.
    s = OptimizerSettings(transfer_ramp=0.2, pql_capture=0.0, max_opps_per_rep=12, overflow_degrade=0.9)
    n = plan_numbers(optimize(inputs, s))
    assert n.gain < 0
    line = result_line(n)
    assert line.chip == "Plan below today" and line.tone == "edge"
    assert "falls" in line.sentence and "costs more this quarter" in line.sentence


def test_generated_copy_follows_voice_rules(inputs, base):
    s, r, ph = base
    f = routing_flip(inputs, s)
    texts = [result_line(plan_numbers(r, ph)).sentence, flip_line(f, s.pql_capture, inputs.tier1_ae_conversion)]
    for t in texts:
        assert "—" not in t and ";" not in t and "?" not in t
        assert not re.search(r", (and|or) ", t), t


# ---------------------------------------------------------------- registry and app


def test_registry_rebuilds_the_default_model(inputs):
    pytest.importorskip("streamlit")
    from ui.sales_fields import defaults, settings_and_inputs

    s, i = settings_and_inputs(defaults(inputs), inputs)
    assert s == OptimizerSettings(total_ae_headcount=inputs.current_headcount)
    assert optimize(i, s).incremental_arr == pytest.approx(optimize(inputs, OptimizerSettings()).incremental_arr)


def test_every_in_range_input_has_a_plan(inputs):
    pytest.importorskip("streamlit")
    import numpy as np

    from ui.sales_fields import FIELDS, defaults, settings_and_inputs

    rng = np.random.default_rng(5)
    for _ in range(60):
        v = dict(defaults(inputs))
        for f in FIELDS:
            v[f.key] = (
                int(rng.integers(int(f.lo), int(f.hi) + 1)) if f.kind == "int" else float(rng.uniform(f.lo, f.hi))
            )
        s, i = settings_and_inputs(v, inputs)
        optimize(i, s)  # raises if no plan exists


def _res(at) -> str:
    return " ".join(h.proto.body for h in at.html if "wb-res" in h.proto.body)


def test_baseline_does_not_move_with_the_deal_cap(inputs):
    base = optimize(inputs, OptimizerSettings()).baseline.arr
    for cap in (10, 18, 40):
        r = optimize(inputs, OptimizerSettings(max_opps_per_rep=cap))
        assert r.baseline.arr == pytest.approx(base)
        assert r.waterfall["arr_usd"].iloc[0] + r.waterfall["arr_usd"].iloc[1:4].sum() == pytest.approx(r.optimized.arr)


def test_routing_fills_the_plan_from_the_top_of_the_queue(base, tmp_path_factory):
    from model import run_sql_file
    from model.scenarios import routing_fill

    _, r, _ = base
    c = duckdb.connect(str(gen.generate(tmp_path_factory.mktemp("q") / "gtm.duckdb")), read_only=True)
    try:
        p = run_sql_file(c, "02_pql_scoring.sql")
    finally:
        c.close()
    f = routing_fill(p["unassigned_tier1_queue"], p["threshold_curve"], r.pql_routed)
    assert f == {"routable": 326, "routed": 196, "lowest_score": 95, "precision": 0.4201, "top_precision": 0.4249}
    none = routing_fill(p["unassigned_tier1_queue"], p["threshold_curve"], 0.0)
    assert none["routed"] == 0 and none["lowest_score"] is None


def _all_text(at) -> str:
    return " ".join(
        [h.proto.body for h in at.html] + [m.proto.body for m in at.markdown] + [c.proto.body for c in at.caption]
    )


def test_app_runs_every_tab_and_reset():
    pytest.importorskip("streamlit")
    from streamlit.testing.v1 import AppTest

    app = str(REPO_ROOT / "dashboard.py")
    at = AppTest.from_file(app, default_timeout=240).run()
    assert not at.exception
    before = _res(at)
    text = _all_text(at)
    # The plan sentence carries the range and the routing upper bound. The gain carries the share of draws.
    assert "moves 7 of 49 reps" in before and "rises $1.29M (7.2%)" in before
    assert "In 8 of 10 simulated quarters the change lands between $0.25M and $2.45M" in before
    assert "Routing adds up to $0.90M, an upper bound" in before
    assert "above today in 95% of 2,000 simulated quarters" in text and "top scores down to 95" in text
    # The terms are defined above the result.
    assert "Terms used here" in text and "is <b>routable</b> when it has no rep" in text
    # Each move says why, in plain words, with the numbers the talk track uses.
    assert "Mid-Market East: reps hold 1.9 times the deals they can work, 13% win rate on a $36K median deal" in text
    assert (
        "Enterprise East: 28% win rate on a $121K median deal, open pipeline 3.2 times the quota left to close" in text
    )
    assert "Q3 2026 new ARR" in text
    assert "AI-native West: 42% win rate" in text and "open pipeline 1.8 times the quota left to close" in text
    assert "rated load" not in text and "pipeline coverage" not in text
    assert "moves 1 to 3 reps toward untouched Enterprise accounts, a 2.2% to 5.5% gain" in text
    assert "Rolling out the moves" in text
    # Synthetic is said once, in the header. The bridge is a waterfall that walks from today to the plan.
    assert text.lower().count("synthetic") == 1
    assert "Set for this example: headcount 49" in text and "on the Assumptions tab" in text
    import json as _json

    bridge = _json.loads(at.get("plotly_chart")[0].proto.spec)["data"][0]
    assert bridge["type"] == "waterfall" and bridge["measure"] == ["relative", "relative", "relative", "total"]
    # In $M, rounded so the steps shown add up to the change shown.
    assert bridge["y"] == [-0.75, 1.14, 0.9, 1.29]
    assert bridge["text"] == ["−$0.75M", "+$1.14M", "up to<br>+$0.90M", "+$1.29M"]
    # A tighter deal cap changes the plan and the settings line, never today's number.
    at.number_input(key="sla").set_value(10).run()
    assert "the most open deals one rep can work, 10 here" in _all_text(at) and "from $17.87M today" in _all_text(at)
    # Reset returns to the first-load state.
    next(b for b in at.button if b.label == "Reset").click().run()
    assert _res(at) == before
    # The other tabs render when opened.
    at.session_state["tab"] = "Evidence"
    at.run()
    shown = _all_text(at)
    assert "Testing the analysis on planted problems" in shown
    assert not at.exception and "326 routable" in shown and "rejected the API signal in all 20" in shown
    assert "The dark part is the 196 the plan routes" in shown and "within AI-native" in shown
    routing = _json.loads(at.get("plotly_chart")[-1].proto.spec)["data"]
    assert [t["name"] for t in routing] == ["Routed", "Left to self-serve"]
    assert max(routing[0]["y"]) == 196
    at.session_state["tab"] = "Method"
    at.run()
    shown = _all_text(at)
    assert not at.exception and "Choices built in" in shown and "Where the model stops" in shown
    assert "OVER_ALLOCATED" not in shown and "Stainless" not in shown


def test_assumptions_tab_changes_the_plan_and_resets():
    pytest.importorskip("streamlit")
    from streamlit.testing.v1 import AppTest

    at = AppTest.from_file(str(REPO_ROOT / "dashboard.py"), default_timeout=240).run()
    before = _res(at)
    at.session_state["tab"] = "Assumptions"
    at.run()
    assert not at.exception and "Headcount stays at 49" in _all_text(at)
    at.number_input(key="tab_floor").set_value(90.0).run()
    assert not at.exception and "1 assumption changed" in _res(at) and _res(at) != before
    next(b for b in at.button if b.label == "Reset these assumptions").click().run()
    assert "assumption changed" not in _res(at)
