"""Release gate: every input at its lowest and highest allowed value, one at a time, in every example.

A visitor can type any value the app allows. None may crash the app, show an internal field name or leave the page
without a result or a plain message in its place. Unit tests of the model cannot see this, so the app runs headless.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

pytest.importorskip("streamlit")
from streamlit.testing.v1 import AppTest  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
APP = str(ROOT / "dashboard.py")

from ui.sales_fields import BY_KEY, FIELDS  # noqa: E402

PRESETS: list[str | None] = [None]  # one dated case, no examples to switch


def preset_key(label: str | None) -> str | None:
    return None


# Words joined by underscores are code names (floor_gm_pct, new_units). No visible text may contain one.
CODE_NAME = re.compile(r"\b[a-z]+_[a-z0-9_]+\b")


def _visible(at: AppTest) -> str:
    parts = [re.sub(r"<style>.*?</style>", "", h.proto.body, flags=re.S) for h in at.html]
    parts += [m.proto.body for m in at.markdown] + [c.proto.body for c in at.caption]
    parts += [str(e.value) for e in at.error] + [str(w.value) for w in at.warning]
    return re.sub(r"<[^>]+>", " ", " ".join(parts))


def _cases() -> list[tuple[str | None, str, object]]:
    out = []
    for preset in PRESETS:
        for f in FIELDS:
            if f.where == "derived" or (preset_key(preset) and not f.applies(preset_key(preset))):
                continue
            if f.kind in ("int", "float") and f.lo is not None and f.hi is not None:
                vals = [int(f.lo), int(f.hi)] if f.kind == "int" else [float(f.lo), float(f.hi)]
            elif f.kind == "select":
                vals = [f.options[0], f.options[-1]]
            elif f.kind == "bool":
                vals = [True, False]
            else:
                continue
            out += [(preset, f.key, v) for v in vals]
    return out


@pytest.mark.parametrize("preset, key, value", _cases())
def test_every_input_at_its_limits(preset: str | None, key: str, value: object) -> None:
    at = AppTest.from_file(APP, default_timeout=180)
    if preset:
        at.session_state["p"] = preset
    at.run()
    f = BY_KEY[key]
    if f.where == "bench":
        at.session_state[key] = value
    else:
        at.session_state[f"v_{key}"] = value
        at.session_state[f"tab_{key}"] = value
    at.run()
    assert not at.exception, [e.message for e in at.exception]
    assert not at.error, [e.value for e in at.error]
    text = _visible(at)
    assert "Result for these inputs" in text
    assert not CODE_NAME.findall(text), CODE_NAME.findall(text)[:5]
