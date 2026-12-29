"""Field registry for the sales capacity workbench.

Percent fields hold whole percents (60.5 means 60.5%). ``settings_and_inputs`` turns the
values into optimizer settings and measured inputs, so the app and the tests build the
model the same way.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any

from model.capacity_optimizer import OptimizerInputs, OptimizerSettings
from ui.state import Field

PCT = "%.1f"
D = OptimizerSettings()

FIELDS: tuple[Field, ...] = (
    Field(
        "sla",
        "Most open deals per rep",
        "int",
        "Plan limits",
        "bench",
        10,
        25,
        1,
        help="The plan drops work past this many open deals per rep. Today’s projected ARR never moves with it. "
        "25 is the most any rep here can carry.",
    ),
    Field(
        "capture",
        "Share of routable leads routed, %",
        "float",
        "Plan limits",
        "bench",
        0,
        100,
        1,
        "%.0f",
        help="Share of routable Tier 1 leads the plan may hand to a rep.",
    ),
    Field(
        "ae",
        "Converts with a rep, %",
        "float",
        "Tier 1 conversion",
        "bench",
        5,
        95,
        1,
        PCT,
        help="Measured share of rep-owned Tier 1 leads that went on to pay.",
    ),
    Field(
        "ss",
        "Converts without a rep, %",
        "float",
        "Tier 1 conversion",
        "bench",
        5,
        95,
        1,
        PCT,
        help="Measured share of self-serve Tier 1 leads that went on to pay.",
    ),
    Field(
        "ramp",
        "Moved-rep productivity, %",
        "float",
        "Ramp",
        "bench",
        20,
        100,
        1,
        "%.0f",
        help="A moved rep’s output in Q3 2026, as a share of a full rep’s.",
    ),
    Field(
        "floor",
        "Pod floor, % of today’s reps",
        "float",
        "Plan limits",
        "tab",
        30,
        90,
        1,
        "%.0f",
        help="Each pod keeps at least this share of its reps, so no territory is stripped bare.",
    ),
    Field(
        "minpod",
        "Smallest pod, reps",
        "int",
        "Plan limits",
        "tab",
        1,
        5,
        1,
        help="No pod drops below this many reps.",
    ),
    Field(
        "ramping",
        "Productivity of reps already ramping, %",
        "float",
        "Ramp",
        "tab",
        20,
        100,
        1,
        "%.0f",
        help="Output of reps hired before the snapshot who are still ramping, as a share of a full rep’s.",
    ),
    Field(
        "wsq",
        "Untouched accounts that qualify, %",
        "float",
        "Pipeline",
        "tab",
        5,
        40,
        1,
        "%.0f",
        help="Share of untouched accounts in a pod that become opportunities when a rep has spare capacity.",
    ),
    Field(
        "degrade",
        "Win rate on work past the cap, % of normal",
        "float",
        "Pipeline",
        "tab",
        10,
        90,
        1,
        "%.0f",
        help="How today’s overloaded reps convert the deals beyond the cap. The data does not show the real curve.",
    ),
    Field(
        "attain",
        "Bookings ceiling, % of quota",
        "float",
        "Pipeline",
        "tab",
        100,
        250,
        1,
        "%.0f",
        help="No pod books more than this share of its quota in one quarter.",
    ),
)

BY_KEY = {f.key: f for f in FIELDS}


def defaults(inputs: OptimizerInputs) -> dict[str, Any]:
    return {
        "sla": D.max_opps_per_rep,
        "capture": D.pql_capture * 100,
        "ae": round(inputs.tier1_ae_conversion * 100, 2),
        "ss": round(inputs.tier1_self_serve_conversion * 100, 2),
        "ramp": D.transfer_ramp * 100,
        "floor": D.floor_pct * 100,
        "minpod": D.min_pod_headcount,
        "ramping": D.ramping_factor * 100,
        "wsq": D.whitespace_qual_rate * 100,
        "degrade": D.overflow_degrade * 100,
        "attain": D.attainment_cap * 100,
    }


def settings_and_inputs(
    values: dict[str, Any], inputs: OptimizerInputs, extra_hires: int = 0
) -> tuple[OptimizerSettings, OptimizerInputs]:
    s = OptimizerSettings(
        total_ae_headcount=inputs.current_headcount + int(extra_hires),
        max_opps_per_rep=int(values["sla"]),
        pql_capture=values["capture"] / 100,
        floor_pct=values["floor"] / 100,
        min_pod_headcount=int(values["minpod"]),
        transfer_ramp=values["ramp"] / 100,
        ramping_factor=values["ramping"] / 100,
        whitespace_qual_rate=values["wsq"] / 100,
        overflow_degrade=values["degrade"] / 100,
        attainment_cap=values["attain"] / 100,
    )
    i = replace(inputs, tier1_ae_conversion=values["ae"] / 100, tier1_self_serve_conversion=values["ss"] / 100)
    return s, i
