"""Field registry and session state for a model workbench.

One registry per app lists every input once: its key, label, bounds, group and where it
renders. The registry drives the workbench panel, the All assumptions dialog, presets,
URL parameters and tests.

Ownership rules (tested in Streamlit 1.68):
- Workbench fields and the preset are bound to the URL with ``bind="query-params"``.
  Streamlit owns those parameters: it writes them on change, drops one that equals its
  default and keeps unrelated ones such as ``ref``.
- Programmatic changes (preset switch, Reset, Load these terms, Try this) run in
  ``on_change`` / ``on_click`` callbacks, before widgets are drawn.
- Dialog fields live under ``v_<key>`` in session state, so they survive the dialog
  closing. The dialog's widgets copy into those keys on change.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import Any, Literal
from urllib.parse import urlencode

import streamlit as st

Where = Literal["bench", "dialog", "tab"]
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
    return f.key if f.where in ("bench", "tab") else f"v_{f.key}"


def load_values(fields: Iterable[Field], values: dict[str, Any]) -> None:
    """Write values into session state. Call only from a callback."""
    for f in fields:
        if f.key in values:
            st.session_state[state_key(f)] = values[f.key]


def current(f: Field, defaults: dict[str, Any]) -> Any:
    return st.session_state.get(state_key(f), defaults[f.key])


def render(f: Field, defaults: dict[str, Any], container: Any = None) -> Any:
    """Draw one input. Workbench fields bind to the URL; dialog fields copy into v_<key>."""
    host = container if container is not None else st
    default = defaults[f.key]
    if f.where == "dialog":
        wkey = f"dlg_{f.key}"
        value = st.session_state.get(f"v_{f.key}", default)

        def _copy(k: str = f.key, w: str = wkey) -> None:
            st.session_state[f"v_{k}"] = st.session_state[w]

        return _widget(host, f, value, wkey, on_change=_copy, bind=False)
    return _widget(host, f, default, f.key, on_change=None, bind=f.where == "bench")


def _widget(host: Any, f: Field, value: Any, key: str, on_change: Callable[[], None] | None, bind: bool) -> Any:
    kw: dict[str, Any] = {"key": key, "help": f.help}
    if on_change is not None:
        kw["on_change"] = on_change
    if bind:
        kw["bind"] = "query-params"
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


def share_url() -> str:
    """Current page address plus its query string. ``st.context.url`` drops the query string."""
    base = st.context.url or ""
    if base and base.count("/") < 3:
        base += "/"
    params = {k: v for k, v in st.query_params.to_dict().items()}
    qs = urlencode(params, doseq=True)
    return f"{base}?{qs}" if qs else base
