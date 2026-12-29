"""Release gate in a real browser: what unit tests and the headless app test cannot see.

Reset buttons, examples switched after edits, pages that fit a phone, named chart axes and waterfalls whose
labels add up. Runs only when RUN_BROWSER_TESTS=1, with Playwright and Chromium installed:

    pip install playwright && python -m playwright install chromium
    RUN_BROWSER_TESTS=1 pytest tests/browser
"""

from __future__ import annotations

import os
import re
import socket
import subprocess
import sys
import time
import urllib.request
from collections.abc import Iterator
from pathlib import Path

import pytest

if os.environ.get("RUN_BROWSER_TESTS") != "1":
    pytest.skip("browser tests run with RUN_BROWSER_TESTS=1", allow_module_level=True)
sync_api = pytest.importorskip("playwright.sync_api")

ROOT = Path(__file__).resolve().parents[2]
APP = "dashboard.py"
PRESETS: list[str | None] = [None]
TABS = ["Plan", "Assumptions", "Evidence", "Method"]
FIRST_TAB = "Plan"
BENCH, BENCH_STEP = "Most open deals per rep", -2  # the default is the top of the range
ASSUMPTION, ASSUMPTION_STEP = "Smallest pod, reps", 1


@pytest.fixture(scope="module")
def url() -> Iterator[str]:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    proc = subprocess.Popen(
        [sys.executable, "-m", "streamlit", "run", APP, "--server.port", str(port), "--server.headless", "true"],
        cwd=ROOT,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    base = f"http://127.0.0.1:{port}"
    for _ in range(120):
        try:
            urllib.request.urlopen(base, timeout=1)
            break
        except OSError:
            time.sleep(0.5)
    yield base
    proc.terminate()
    proc.wait(timeout=20)


@pytest.fixture(scope="module")
def browser() -> Iterator[object]:
    with sync_api.sync_playwright() as p:
        b = p.chromium.launch()
        yield b
        b.close()


def settle(page: object, ms: int = 2500) -> None:
    """Wait for the app to finish its run, then a moment for charts to draw."""
    page.wait_for_selector('[data-testid="stMainBlockContainer"]', timeout=120_000)
    for _ in range(240):
        if not page.locator('[data-testid="stStatusWidget"]').count():
            break
        page.wait_for_timeout(250)
    page.wait_for_timeout(ms)


def open_app(browser: object, url: str, width: int = 1280) -> object:
    page = browser.new_page(viewport={"width": width, "height": 900 if width > 600 else 844})
    page.goto(url, wait_until="networkidle")
    settle(page, 4000)
    return page


def value(page: object, label: str) -> str:
    return page.locator(f'input[aria-label="{label}"]').first.input_value()


def type_value(page: object, label: str, v: float) -> None:
    box = page.locator(f'input[aria-label="{label}"]').first
    box.fill(f"{v:g}")
    box.press("Enter")
    settle(page)


def tab(page: object, name: str) -> None:
    page.get_by_role("tab", name=name).click()
    settle(page)


def test_reset_buttons_restore_every_input(browser: object, url: str) -> None:
    page = open_app(browser, url)
    start = value(page, BENCH)
    type_value(page, BENCH, float(start) + BENCH_STEP)
    assert value(page, BENCH) != start
    page.get_by_role("button", name="Reset", exact=True).click()
    settle(page)
    assert value(page, BENCH) == start
    tab(page, "Assumptions")
    a0 = value(page, ASSUMPTION)
    type_value(page, ASSUMPTION, float(a0) + ASSUMPTION_STEP)
    page.get_by_role("button", name="Reset these assumptions").click()
    settle(page)
    assert value(page, ASSUMPTION) == a0
    type_value(page, ASSUMPTION, float(a0) + ASSUMPTION_STEP)
    tab(page, FIRST_TAB)
    page.get_by_role("button", name="Reset", exact=True).click()
    settle(page)
    tab(page, "Assumptions")
    assert value(page, ASSUMPTION) == a0
    assert not page.locator('[data-testid="stException"]').count()
    page.close()


@pytest.mark.skipif(len(PRESETS) < 2, reason="one example only")
def test_switching_examples_after_edits_shows_the_new_example(browser: object, url: str) -> None:
    fresh = open_app(browser, url)
    fresh.get_by_role("radio", name=PRESETS[1], exact=True).click()
    settle(fresh)
    tab(fresh, "Assumptions")
    expected = value(fresh, ASSUMPTION)
    fresh.close()
    page = open_app(browser, url)
    tab(page, "Assumptions")
    type_value(page, ASSUMPTION, float(value(page, ASSUMPTION)) + ASSUMPTION_STEP)
    tab(page, FIRST_TAB)
    page.get_by_role("radio", name=PRESETS[1], exact=True).click()
    settle(page)
    tab(page, "Assumptions")
    assert value(page, ASSUMPTION) == expected
    # An edit survives a trip to another tab and back.
    type_value(page, ASSUMPTION, float(expected) + ASSUMPTION_STEP)
    edited = value(page, ASSUMPTION)
    tab(page, FIRST_TAB)
    tab(page, "Assumptions")
    assert value(page, ASSUMPTION) == edited
    page.close()


CHARTS_JS = """() => [...document.querySelectorAll('.js-plotly-plot')].filter(p => p.offsetParent !== null).map(p => {
  const L = p.layout || {}; const t = x => (x && (x.text !== undefined ? x.text : x)) || '';
  return {data: (p.data || []).map(d => ({type: d.type, orientation: d.orientation || 'v', measure: d.measure || null,
          text: d.text || null, name: d.name || ''})),
          x: t((L.xaxis || {}).title), y: t((L.yaxis || {}).title)};
})"""


def money_label(text: str) -> float:
    """$1.14M, −$751K, $27,432, up to +$0.90M -> dollars."""
    t = re.sub(r"<br>|up to|,|\s", "", str(text)).replace("−", "-").replace("+", "")
    m = re.fullmatch(r"(-?)\$([0-9.]+)([KM]?)", t.split("(")[0])
    if not m:
        raise ValueError(text)
    mult = {"": 1, "K": 1e3, "M": 1e6}[m.group(3)]
    return (-1 if m.group(1) else 1) * float(m.group(2)) * mult


@pytest.mark.parametrize("width", [1280, 390])
def test_every_screen_fits_and_every_chart_is_named(browser: object, url: str, width: int) -> None:
    page = open_app(browser, url, width)
    for preset in PRESETS:
        if preset:
            tab(page, FIRST_TAB)
            page.get_by_role("radio", name=preset, exact=True).click()
            settle(page)
        for name in TABS:
            tab(page, name)
            where = f"{preset or 'case'} / {name} / {width}px"
            assert not page.locator('[data-testid="stException"]').count(), where
            assert page.evaluate("document.documentElement.scrollWidth") <= width, f"sideways scroll: {where}"
            for chart in page.evaluate(CHARTS_JS):
                kinds = {d["type"] for d in chart["data"]}
                horizontal = all(d["orientation"] == "h" for d in chart["data"] if d["type"] in ("waterfall", "bar"))
                if "waterfall" in kinds or "bar" in kinds and horizontal:
                    # Rows or columns of labeled steps: the value axis carries the title.
                    assert chart["x"] if horizontal else chart["y"], f"value axis untitled: {where}"
                else:
                    assert chart["x"] and chart["y"], f"axis untitled: {where}"
                for d in chart["data"]:
                    if d["type"] != "waterfall" or not d["text"]:
                        continue
                    # The labels a reader sees must add up: every total equals the steps before it.
                    run = 0.0
                    for label, kind in zip(d["text"], d["measure"], strict=True):
                        v = money_label(label)
                        if kind == "absolute":
                            run = v
                        elif kind == "relative":
                            run += v
                        else:
                            assert abs(run - v) <= 1e-6 * max(1.0, abs(v)), (
                                f"labels do not add up ({run} vs {v}): {where}"
                            )
                            run = v
    page.close()
