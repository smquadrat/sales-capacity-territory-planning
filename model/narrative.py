"""Generated copy for the workbench: the result line and the nearest flip.

Every number comes from model output. Tests pin the wording and check each number
against the model. Nothing here touches Streamlit.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from decimal import ROUND_HALF_UP, Decimal

import pandas as pd

from model.capacity_optimizer import OptimizationResult, OptimizerInputs, OptimizerSettings, optimize

QUARTER = "Q3 2026"  # the quarter after the 2026-05-15 snapshot


# ---------------------------------------------------------------------------
# Formatting
# ---------------------------------------------------------------------------


def _half_up(x: float, places: int = 0) -> Decimal:
    q = Decimal(1).scaleb(-places)
    return Decimal(repr(float(x))).quantize(q, rounding=ROUND_HALF_UP)


def money(x: float, signed: bool = False) -> str:
    """$1.29M, $751K, $905. Halves round up."""
    sign = "+" if signed and x > 0 else ("−" if x < 0 else "")
    a = abs(x)
    if a >= 1e6:
        body = f"${_half_up(a / 1e6, 2)}M"
    elif a >= 1e3:
        body = f"${_half_up(a / 1e3, 0):,}K"
    else:
        body = f"${_half_up(a, 0)}"
    return sign + body


FLIP = "What would change the result:"


def money_range(lo: float, hi: float) -> str:
    """Both ends in millions when either reaches a million, so a range reads in one unit."""
    if max(abs(lo), abs(hi)) >= 1e6:
        return f"{money_m(lo)} to {money_m(hi)}"
    return f"{money(lo)} to {money(hi)}"


def money_m(x: float) -> str:
    sign = "−" if x < 0 else ""
    return f"{sign}${_half_up(abs(x) / 1e6, 2)}M"


def pct(x: float, places: int = 1) -> str:
    return f"{_half_up(x * 100, places)}%"


def whole(x: float) -> int:
    return int(_half_up(x, 0))


# ---------------------------------------------------------------------------
# Plan numbers
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class PlanNumbers:
    current: float
    plan: float
    gain: float
    gain_pct: float
    cap_step: float
    move_step: float
    route_step: float
    reps_moved: int
    headcount: int
    routed: int
    routable: int
    p10: float | None = None
    p90: float | None = None


def plan_numbers(result: OptimizationResult, phased: pd.DataFrame | None = None) -> PlanNumbers:
    w = result.waterfall["arr_usd"].to_numpy()
    moves = result.moves
    moved = int(moves.loc[moves["from_pod"] != "New hire", "reps"].sum()) if not moves.empty else 0
    q1 = phased.iloc[0] if phased is not None else None
    return PlanNumbers(
        current=float(w[0]),
        plan=float(w[4]),
        gain=result.incremental_arr,
        gain_pct=result.incremental_arr / result.baseline.arr,
        cap_step=float(w[1]),
        move_step=float(w[2]),
        route_step=float(w[3]),
        reps_moved=moved,
        headcount=int(result.optimized.pods["headcount"].sum()),
        routed=whole(result.pql_routed),
        routable=whole(sum(result.routable_pql_by_region.values())),
        p10=float(q1["incremental_p10"]) if q1 is not None else None,
        p90=float(q1["incremental_p90"]) if q1 is not None else None,
    )


@dataclass(frozen=True)
class BridgeUnit:
    """The unit the bridge is shown in. It follows the net change, so the chart agrees with the Gain box: $M to two
    decimals from $1M up, whole $K below."""

    div: float
    places: int
    suffix: str

    def fmt(self, x: float, signed: bool = False) -> str:
        """A figure already in this unit, with a true minus: +$1.14M, −$0.75M, +$387K."""
        sign = "+" if signed and x > 0 else ("−" if x < 0 else "")
        return f"{sign}${abs(x):,.{self.places}f}{self.suffix}"


MILLIONS = BridgeUnit(1e6, 2, "M")
THOUSANDS = BridgeUnit(1e3, 0, "K")


def bridge_unit(steps: list[float]) -> BridgeUnit:
    return MILLIONS if abs(float(_half_up(sum(steps) / 1e6, 2))) >= 1.0 else THOUSANDS


def reconciled(steps: list[float], unit: BridgeUnit = MILLIONS) -> tuple[list[float], float]:
    """Steps and their total in the given unit, rounded so the steps shown add up to the total shown.

    Each step is rounded on its own first. If they then miss the rounded total, the step with the largest rounding
    error takes the difference, one grain at a time (largest-remainder rounding).
    """
    grain = 10.0**-unit.places
    total = float(_half_up(sum(steps) / unit.div, unit.places))
    shown = [float(_half_up(x / unit.div, unit.places)) for x in steps]
    diff = round(total - sum(shown), unit.places)
    # Shown too high in total: take from the step rounded up the most. Too low: add to the one rounded down the most.
    sign = 1.0 if diff > 0 else -1.0
    order = sorted(range(len(steps)), key=lambda i: sign * (steps[i] / unit.div - shown[i]), reverse=True)
    i = 0
    while abs(diff) > grain / 2 and order:
        k = order[i % len(order)]
        shown[k] = round(shown[k] + grain * sign, unit.places)
        diff = round(diff - grain * sign, unit.places)
        i += 1
    return shown, total


def reconciled_millions(steps: list[float]) -> tuple[list[float], float]:
    """Steps and their total in millions to two decimals, rounded so the steps shown add up to the total shown."""
    return reconciled(steps, MILLIONS)


def m2(x: float, signed: bool = False) -> str:
    """A figure already in millions, with two decimals and a true minus: +$1.14M, −$0.75M."""
    return MILLIONS.fmt(x, signed)


def bridge_thousands(result: OptimizationResult) -> list[tuple[str, int]]:
    """The bridge in whole thousands. The end value is the start plus the rounded steps, so it sums exactly."""
    w = result.waterfall["arr_usd"].to_numpy()
    start = whole(w[0] / 1e3)
    steps = [whole(v / 1e3) for v in w[1:4]]
    return [
        ("Today", start),
        ("Deal cap", steps[0]),
        ("Move reps", steps[1]),
        ("Route leads", steps[2]),
        ("Plan", start + sum(steps)),
    ]


# ---------------------------------------------------------------------------
# Result line
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ResultLine:
    chip: str  # empty when no policy applies
    tone: str  # "ok", "edge" or "breach"
    sentence: str
    detail: str  # hidden on phones


def result_line(n: PlanNumbers) -> ResultLine:
    if n.reps_moved:
        moves = f"The model moves {n.reps_moved} of {n.headcount} reps"
    else:
        moves = f"The model keeps every one of {n.headcount} reps in place"
    routing = f"routes {n.routed} of {n.routable} routable Tier 1 leads" if n.routed else "routes no leads"
    first = f"{moves} and {routing}."
    rng = (
        f" In 8 of 10 simulated quarters the change lands between {money_range(n.p10, n.p90).replace(' to ', ' and ')}."
        if n.p10 is not None
        else ""
    )
    # The bridge steps as the chart shows them, in its unit, rounded so they add up to the gain.
    unit = bridge_unit([n.cap_step, n.move_step, n.route_step])
    (cap_m, move_m, route_m), _ = reconciled([n.cap_step, n.move_step, n.route_step], unit)
    if n.gain > 0.5:
        second = f" Projected new ARR for {QUARTER} rises {money(n.gain)} ({pct(n.gain_pct)}).{rng}"
        tone, chip = "ok", ""
    elif n.gain < -0.5:
        second = (
            f" Projected new ARR for {QUARTER} falls {money(-n.gain)} ({pct(-n.gain_pct)}).{rng} "
            "Enforcing the deal cap costs more this quarter than the moves and routing add."
        )
        tone, chip = "edge", "Plan below today"
    else:
        second = f" Projected new ARR for {QUARTER} does not change."
        tone, chip = "edge", ""
    if n.route_step > 0.5:
        third = (
            f" Routing adds up to {unit.fmt(route_m)}, an upper bound until a holdout (a random set of eligible leads "
            "left without a rep) measures what a rep adds."
        )
    else:
        third = ""
    detail = (
        f"Bridge: deal cap {unit.fmt(cap_m, signed=True)}, moves {unit.fmt(move_m, signed=True)}, "
        f"routing {unit.fmt(route_m, signed=True)}."
    )
    return ResultLine(chip, tone, first + second + third, detail)


# ---------------------------------------------------------------------------
# What would change the result: the rep-owned conversion at which routing adds nothing
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Flip:
    conversion: float | None  # rep-owned conversion where the routing step reaches zero
    rest: float  # the plan's gain from the deal cap and the moves alone
    routing_on: bool  # routing adds value at today's inputs
    solves: int


def _route_step(inputs: OptimizerInputs, settings: OptimizerSettings, conv: float) -> tuple[float, float]:
    r = optimize(replace(inputs, tier1_ae_conversion=conv), settings)
    w = r.waterfall["arr_usd"].to_numpy()
    return float(w[3]), float(w[1] + w[2])


def routing_flip(
    inputs: OptimizerInputs, settings: OptimizerSettings, threshold: float = 100.0, max_solves: int = 12
) -> Flip:
    """Bisect rep-owned conversion for the point where routing stops adding ARR.

    The routing step rises with conversion, so a bounded bisection finds the point. It
    searches between self-serve conversion (or zero, if routing still pays there) and 95%, in at most
    ``max_solves`` solves.
    """
    conv_now = inputs.tier1_ae_conversion
    step_now, rest = _route_step(inputs, settings, conv_now)
    solves = 1
    if settings.pql_capture <= 0:
        return Flip(None, rest, False, solves)
    lo, hi = inputs.tier1_self_serve_conversion, 0.95
    routing_on = step_now > threshold
    if routing_on:
        hi = conv_now
        step_lo, _ = _route_step(inputs, settings, lo)
        solves += 1
        if step_lo > threshold:
            lo = 0.0
    else:
        lo = conv_now
        step_hi, _ = _route_step(inputs, settings, hi)
        solves += 1
        if step_hi <= threshold:
            return Flip(None, rest, False, solves)
    while solves < max_solves:
        mid = (lo + hi) / 2
        step, _ = _route_step(inputs, settings, mid)
        solves += 1
        if step > threshold:
            hi = mid
        else:
            lo = mid
    return Flip(hi, rest, routing_on, solves)


def flip_line(flip: Flip, capture: float, conv_now: float) -> str:
    if capture <= 0:
        return f"{FLIP} routing is off because no share of the routable leads may be routed."
    if flip.conversion is None:
        return f"{FLIP} routing adds nothing even at 95% rep-owned conversion under these limits."
    at = f"about {pct(flip.conversion, 0)}"
    if flip.routing_on:
        rest = (
            f"the plan still gains {money(flip.rest)} from the deal cap and the moves"
            if flip.rest > 0.5
            else f"the deal cap and the moves change ARR by {money(flip.rest, signed=True)}"
        )
        return f"{FLIP} if rep-owned conversion falls to {at}, routing adds nothing and {rest}."
    # Close to the threshold a whole percent can read as the same number, so give one decimal.
    return (
        f"{FLIP} routing adds nothing at {pct(conv_now)} rep-owned conversion. "
        f"It starts to add value above {pct(flip.conversion)}."
    )
