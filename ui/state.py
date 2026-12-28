"""Field registry and session state for a model workbench.

One registry per app lists every input once: its key, label, bounds, group and where it
renders. The registry drives the first-screen panel, the Assumptions tab, presets and
tests. Every input prints its one-line explanation under the control.

Ownership rules (tested in Streamlit 1.68):
- Inputs live in session state only. Nothing is written to the page address, so a copied
  link always opens the default case and never a partial one.
- Programmatic changes (preset switch, Reset, Load these terms) run in
  ``on_change`` / ``on_click`` callbacks, before widgets are drawn.
- Assumptions-tab fields live under ``v_<key>`` in session state, so they survive their tab
  not being drawn (tabs render only when open). Their widgets copy into those keys on
  change. A "derived" field is never drawn: the app computes it from other inputs.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import Any, Literal

import streamlit as st

Where = Literal["bench", "tab", "derived"]
Kind = Literal["int", "float", "select", "bool"]


@dataclass(frozen=True)
class Field:
    key: str
    label: str
    kind: Kind
    group: str
    where: Where
    lo: float | None = None
    hi: float | None = None
    step: float | None = None
    fmt: str | None = None
    help: str | None = None
    options: tuple[Any, ...] = ()
    option_label: Callable[[Any], str] | None = None
    presets: tuple[str, ...] = field(default_factory=tuple)  # empty = every preset

    def applies(self, preset: str) -> bool:
        return not self.presets or preset in self.presets


def state_key(f: Field) -> str:
    return f.key if f.where == "bench" else f"v_{f.key}"


def widget_key(f: Field) -> str:
    return {"bench": f.key, "tab": f"tab_{f.key}", "derived": f"derived_{f.key}"}[f.where]


def load_values(fields: Iterable[Field], values: dict[str, Any]) -> None:
    """Write values into session state. Call only from a callback."""
    for f in fields:
        if f.key in values:
            st.session_state[state_key(f)] = values[f.key]
            if f.where != "bench":
                # Write the widget's own key too. Deleting it is not enough: a widget on screen sends its
                # old value back with the rerun and keeps showing it.
                st.session_state[widget_key(f)] = values[f.key]


def current(f: Field, defaults: dict[str, Any]) -> Any:
    return st.session_state.get(state_key(f), defaults[f.key])


def render(f: Field, defaults: dict[str, Any], container: Any = None) -> Any:
    """Draw one input with its explanation under it. Tab fields copy into v_<key> so they survive not being drawn."""
    host = container if container is not None else st
    default = defaults[f.key]
    if f.where != "bench":
        wkey = widget_key(f)
        value = st.session_state.get(f"v_{f.key}", default)

        def _copy(k: str = f.key, w: str = wkey) -> None:
            st.session_state[f"v_{k}"] = st.session_state[w]

        out = _widget(host, f, value, wkey, on_change=_copy, show_help=False)
    else:
        out = _widget(host, f, default, f.key, on_change=None, show_help=False)
    if f.help:
        # Shown under the control, so it reads on a phone too (a tooltip needs a tap).
        host.caption(f.help)
    return out


def _widget(
    host: Any, f: Field, value: Any, key: str, on_change: Callable[[], None] | None, show_help: bool = True
) -> Any:
    kw: dict[str, Any] = {"key": key, "help": f.help if show_help else None}
    if on_change is not None:
        kw["on_change"] = on_change
    if f.kind == "select":
        idx = list(f.options).index(value) if value in f.options else 0
        return host.selectbox(f.label, list(f.options), index=idx, format_func=f.option_label or str, **kw)
    if f.kind == "bool":
        return host.checkbox(f.label, value=bool(value), **kw)
    if f.kind == "int":
        return host.number_input(
            f.label,
            min_value=int(f.lo) if f.lo is not None else None,
            max_value=int(f.hi) if f.hi is not None else None,
            value=int(value),
            step=int(f.step or 1),
            format=f.fmt or "%d",
            **kw,
        )
    return host.number_input(
        f.label,
        min_value=float(f.lo) if f.lo is not None else None,
        max_value=float(f.hi) if f.hi is not None else None,
        value=float(value),
        step=float(f.step or 1.0),
        format=f.fmt or "%.2f",
        **kw,
    )


def clear_all() -> None:
    """Return to the first-load state: every input, preset, test and edit. Call only from a callback."""
    for k in list(st.session_state.keys()):
        del st.session_state[k]
