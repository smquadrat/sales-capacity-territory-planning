"""Screenshot comparison before a push: every tab of every example at 1280 px and 390 px.

Clipped labels and overlapping text only show in a picture, so each screen is captured and compared with the
approved image of the same name. Any screen that changed is listed with the share of pixels that moved. Look at
each one, then either fix it or copy it into the approved folder as the new approved image.

    python -m streamlit run dashboard.py --server.port 8501 --server.headless true &
    python scripts/check_screens.py --url http://localhost:8501 --out screens/current --approved screens/approved

Needs Playwright with Chromium (pip install playwright && python -m playwright install chromium) and Pillow.
"""

from __future__ import annotations

import argparse
from pathlib import Path

from PIL import Image, ImageChops
from playwright.sync_api import sync_playwright

PRESETS: list[str | None] = [None]
TABS = ["Plan", "Assumptions", "Evidence", "Method"]
WIDTHS = (1280, 390)


def settle(page: object, ms: int = 2500) -> None:
    page.wait_for_selector('[data-testid="stMainBlockContainer"]', timeout=120_000)
    for _ in range(240):
        if not page.locator('[data-testid="stStatusWidget"]').count():
            break
        page.wait_for_timeout(250)
    page.wait_for_timeout(ms)


def capture(url: str, out: Path) -> list[Path]:
    out.mkdir(parents=True, exist_ok=True)
    shots = []
    with sync_playwright() as p:
        browser = p.chromium.launch()
        for width in WIDTHS:
            page = browser.new_page(viewport={"width": width, "height": 900}, device_scale_factor=1)
            page.goto(url, wait_until="networkidle")
            settle(page, 4000)
            for preset in PRESETS:
                if preset:
                    page.get_by_role("tab", name=TABS[0]).click()
                    settle(page)
                    page.get_by_role("radio", name=preset, exact=True).click()
                    settle(page)
                for i, name in enumerate(TABS, start=1):
                    page.set_viewport_size({"width": width, "height": 900})
                    page.get_by_role("tab", name=name).click()
                    settle(page)
                    h = page.evaluate("document.querySelector('[data-testid=stMainBlockContainer]').scrollHeight")
                    page.set_viewport_size({"width": width, "height": int(h) + 60})
                    page.wait_for_timeout(1500)
                    slug = (preset or "case").lower().replace(" ", "-")
                    path = out / f"{slug}_{i}-{name.lower().replace(' ', '-')}_{width}.png"
                    page.screenshot(path=str(path))
                    shots.append(path)
            page.close()
        browser.close()
    return shots


def compare(shots: list[Path], approved: Path) -> int:
    changed = 0
    for shot in shots:
        ref = approved / shot.name
        if not ref.exists():
            print(f"NEW      {shot.name} (no approved image yet)")
            changed += 1
            continue
        a, b = Image.open(ref).convert("RGB"), Image.open(shot).convert("RGB")
        if a.size != b.size:
            print(f"CHANGED  {shot.name} (size {a.size} to {b.size})")
            changed += 1
            continue
        diff = ImageChops.difference(a, b).convert("L").point(lambda v: 255 if v > 24 else 0)
        share = sum(diff.histogram()[255:]) / (a.size[0] * a.size[1])
        if share > 0.001:
            print(f"CHANGED  {shot.name} ({share:.2%} of pixels)")
            changed += 1
    print(f"{len(shots)} screens, {changed} to look at")
    return changed


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--url", default="http://localhost:8501")
    ap.add_argument("--out", type=Path, default=Path("screens/current"))
    ap.add_argument("--approved", type=Path, default=Path("screens/approved"))
    args = ap.parse_args()
    shots = capture(args.url, args.out)
    compare(shots, args.approved)


if __name__ == "__main__":
    main()
