"""Write the README diagrams as SVG, then rasterize to PNG.

system_schematic is the lead visual: the whole system from GTM data to decisions.

SVG is the source of truth. PNG copies (2x scale) are for slides and any
viewer without the Inter font. Rasterizing needs Playwright and a Chromium
build; if they are missing, the SVGs are still written.

Usage:
    python docs/diagrams/build_diagrams.py [--chrome /path/to/chrome]
"""

from __future__ import annotations

import argparse
from html import escape
from pathlib import Path

OUT = Path(__file__).resolve().parent
NAVY, SLATE, GRAY, LIGHT, RISK = "#1F3A5F", "#4A7BA6", "#8A96A3", "#D5DBE1", "#B5523B"
INK, MUTED, BG, PANEL, WHITE = "#1E2933", "#5B6875", "#FFFFFF", "#F4F6F8", "#FFFFFF"
FONT = "Inter, 'Helvetica Neue', Helvetica, Arial, sans-serif"


class Svg:
    def __init__(self, w: int, h: int) -> None:
        self.w, self.h = w, h
        self.parts: list[str] = []

    def rect(
        self,
        x: float,
        y: float,
        w: float,
        h: float,
        fill: str = WHITE,
        stroke: str | None = None,
        rx: float = 10,
        sw: float = 1.5,
    ) -> None:
        s = f' stroke="{stroke}" stroke-width="{sw}"' if stroke else ""
        self.parts.append(f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="{rx}" fill="{fill}"{s}/>')

    def text(
        self,
        x: float,
        y: float,
        s: str,
        size: float = 16,
        color: str = INK,
        weight: int = 400,
        anchor: str = "start",
        spacing: float = 0,
    ) -> None:
        ls = f' letter-spacing="{spacing}"' if spacing else ""
        self.parts.append(
            f'<text x="{x}" y="{y}" font-family="{FONT}" font-size="{size}" fill="{color}" '
            f'font-weight="{weight}" text-anchor="{anchor}"{ls}>{escape(s)}</text>'
        )

    def lines(
        self,
        x: float,
        y: float,
        rows: list[str],
        size: float = 15,
        color: str = INK,
        weight: int = 400,
        lh: float = 1.4,
        anchor: str = "start",
    ) -> float:
        for i, r in enumerate(rows):
            self.text(x, y + i * size * lh, r, size, color, weight, anchor)
        return y + len(rows) * size * lh

    def arrow(self, x1: float, y1: float, x2: float, y2: float, color: str = GRAY, sw: float = 2.5) -> None:
        self.parts.append(
            f'<line x1="{x1}" y1="{y1}" x2="{x2 - 10}" y2="{y2}" stroke="{color}" stroke-width="{sw}"/>'
            f'<polygon points="{x2},{y2} {x2 - 12},{y2 - 7} {x2 - 12},{y2 + 7}" fill="{color}"/>'
        )

    def pill(self, x: float, y: float, s: str, fill: str = WHITE, color: str = NAVY, size: float = 13) -> float:
        w = len(s) * size * 0.56 + 24
        self.rect(x, y, w, size + 14, fill=fill, stroke=LIGHT, rx=(size + 14) / 2, sw=1)
        self.text(x + w / 2, y + size + 3, s, size, color, 500, "middle")
        return w

    def render(self) -> str:
        body = "\n".join(self.parts)
        return (
            f'<svg xmlns="http://www.w3.org/2000/svg" width="{self.w}" height="{self.h}" '
            f'viewBox="0 0 {self.w} {self.h}">\n<rect width="100%" height="100%" fill="{BG}"/>\n{body}\n</svg>\n'
        )


def step_header(svg: Svg, x: float, y: float, n: str, title: str, color: str = NAVY) -> None:
    svg.parts.append(f'<circle cx="{x + 16}" cy="{y - 6}" r="16" fill="{color}"/>')
    svg.text(x + 16, y, n, 16, WHITE, 700, "middle")
    svg.text(x + 42, y, title, 19, INK, 700)


BOX_H, MID = 470, 250


def system_schematic() -> str:
    """Lead visual: the whole system end to end, from GTM data to decisions."""
    s = Svg(1600, 860)
    s.text(60, 70, "Sales Capacity & Territory Planning", 34, INK, 700)
    s.text(
        60,
        106,
        "Sales capacity planning on a synthetic 50,000-account B2B SaaS company",
        19,
        MUTED,
    )

    top = 150
    # Inputs
    x, w = 60, 250
    s.text(x, top, "INPUTS", 14, MUTED, 700, spacing=1.2)
    s.rect(x, top + 20, w, BOX_H, PANEL, rx=14)
    s.lines(x + 22, top + 56, ["Four tables most", "GTM teams have"], 17, INK, 700, 1.3)
    iy = top + 118
    for name, desc in [
        ("Accounts", ["segment, region, owner"]),
        ("Product usage", ["activation steps,", "developer and API activity"]),
        ("CRM opportunities", ["stage, ACV, cycle time"]),
        ("Sales roster", ["quotas, ramp, capacity"]),
    ]:
        h = 52 + 20 * len(desc)
        s.rect(x + 18, iy, w - 36, h, WHITE, LIGHT, 10, 1)
        s.text(x + 34, iy + 30, name, 15.5, NAVY, 700)
        s.lines(x + 34, iy + 54, desc, 13.5, MUTED, 400, 1.45)
        iy += h + 12

    # Engine: three stages
    stages = [
        (
            "1",
            "Diagnose",
            "DuckDB SQL",
            "Find the problems",
            [
                ["Funnel conversion by", "cohort and step"],
                ["Lead scoring: which usage", "signals predict revenue"],
                ["Territory coverage, win", "rate and rep load"],
            ],
        ),
        (
            "2",
            "Prescribe",
            "SciPy mixed-integer optimization",
            "Choose the plan",
            [
                [
                    "Chooses where every rep sits",
                    "and which leads go to sales,",
                    "maximizing Closed-Won ARR",
                    "within these limits:",
                ]
            ],
        ),
        (
            "3",
            "Stress-test",
            "Statistics and scenarios",
            "Check the plan",
            [
                ["Significance tests and", "control groups"],
                ["Confounder and", "false-signal checks"],
                ["Sensitivity, P10 to P90", "range, value of one", "more hire"],
            ],
        ),
    ]
    ex, sw, gap = 370, 290, 22
    s.text(ex, top, "ENGINE", 14, MUTED, 700, spacing=1.2)
    for i, (n, name, tech, q, body) in enumerate(stages):
        x = ex + i * (sw + gap)
        fill = NAVY if n == "2" else WHITE
        ink = WHITE if n == "2" else INK
        sub = "#C9D6E3" if n == "2" else MUTED
        s.rect(x, top + 20, sw, BOX_H, fill, None if n == "2" else LIGHT, 14)
        s.parts.append(f'<circle cx="{x + 38}" cy="{top + 62}" r="18" fill="{WHITE if n == "2" else NAVY}"/>')
        s.text(x + 38, top + 69, n, 18, NAVY if n == "2" else WHITE, 800, "middle")
        s.text(x + 66, top + 69, name, 24, ink, 800)
        s.text(x + 22, top + 106, tech, 13.5, sub, 600)
        s.lines(x + 22, top + 150, [q], 17, ink, 700)
        by_ = top + 190
        for item in body:
            if n != "2":
                s.rect(x + 22, by_ - 10, 7, 7, SLATE, rx=1.5)
            end = s.lines(x + (22 if n == "2" else 38), by_, item, 15, sub, 400, 1.42)
            by_ = end + 12
        if n == "2":
            py, px = top + 290, x + 22
            for chip in [
                "Headcount budget",
                "Rep SLA cap",
                "Coverage floor",
                "Quota ceiling",
                "PQL supply",
                "Ramp at 60%",
            ]:
                cw = len(chip) * 13 * 0.56 + 24
                if px + cw > x + sw - 14:
                    px, py = x + 22, py + 38
                s.rect(px, py, cw, 27, "#2A4A72", None, 13.5)
                s.text(px + cw / 2, py + 18, chip, 13, WHITE, 500, "middle")
                px += cw + 8
        if i < 2:
            s.arrow(x + sw + 2, top + MID, x + sw + gap - 2, top + MID, GRAY, 2.5)
    s.arrow(60 + 250 + 4, top + MID, ex - 4, top + MID, GRAY, 2.5)
    # Re-solve loop from stage 3 back to stage 2
    x2 = ex + (sw + gap)
    x3 = ex + 2 * (sw + gap)
    bot = top + 20 + BOX_H
    ly = bot + 30
    s.parts.append(
        f'<path d="M {x3 + sw / 2} {bot + 2} L {x3 + sw / 2} {ly} L {x2 + sw / 2} {ly} '
        f'L {x2 + sw / 2} {bot + 14}" fill="none" stroke="{GRAY}" stroke-width="2" stroke-dasharray="6 5"/>'
        f'<polygon points="{x2 + sw / 2},{bot + 3} {x2 + sw / 2 - 7},{bot + 15} {x2 + sw / 2 + 7},{bot + 15}" '
        f'fill="{GRAY}"/>'
    )
    s.text((x2 + x3 + sw) / 2, ly + 22, "re-solved under every scenario", 13.5, MUTED, 500, "middle")

    # Decisions
    dx, dw = 1316, 224
    s.text(dx, top, "DECISIONS", 14, MUTED, 700, spacing=1.2)
    s.arrow(ex + 2 * (sw + gap) + sw + 2, top + MID, dx - 4, top + MID, GRAY, 2.5)
    dy = top + 20
    for title, body in [
        ("Rep placement", ["how many AEs each", "territory should gain", "or lose"]),
        ("Lead routing rule", ["which accounts go to", "sales, at what score"]),
        ("Funnel fix and test", ["what broke and how", "long the A/B test runs"]),
        ("Hiring case", ["ARR value of one more", "AE, by territory"]),
    ]:
        h = 52 + 20 * len(body)
        s.rect(dx, dy, dw, h, PANEL, rx=12)
        s.rect(dx, dy, 6, h, SLATE, rx=3)
        s.text(dx + 22, dy + 32, title, 16, INK, 700)
        s.lines(dx + 22, dy + 56, body, 13.5, MUTED, 400, 1.45)
        dy += h + 10
    s.lines(dx, dy + 24, ["Output: Streamlit workbench,", "sample memo, one-page PDF"], 13.5, MUTED, 500, 1.45)

    # Results on the synthetic test company
    by = top + 20 + BOX_H + 70
    s.rect(60, by, 1480, 112, WHITE, LIGHT, 12)
    s.text(90, by + 30, "TESTED ON A SYNTHETIC COMPANY WITH KNOWN ANSWERS", 13, MUTED, 700, spacing=1.2)
    facts = [
        ("3 of 3", "built-in problems caught"),
        ("2 of 2", "false signals ignored"),
        ("+7.2%", "projected revenue, same headcount"),
        ("14.2% vs 9.6%", "fully ramped: optimizer vs usual coverage rule"),
    ]
    fx = 90
    for big, small in facts:
        s.text(fx, by + 70, big, 28, NAVY, 800)
        s.text(fx, by + 96, small, 14, MUTED, 500)
        fx += 370
    return s.render()


def architecture() -> str:
    """System architecture: data, SQL models, decision models, outputs, quality."""
    s = Svg(1600, 800)
    s.text(60, 80, "Architecture", 34, INK, 700)

    top = 150
    cols = [(60, 320), (440, 380), (880, 330), (1270, 270)]
    heads = ["Data", "SQL models (DuckDB)", "Decision models (Python)", "Outputs"]
    for (x, _w), h in zip(cols, heads, strict=True):
        s.text(x, top, h.upper(), 14, MUTED, 700, spacing=1.2)

    # Data
    x, w = cols[0]
    s.rect(x, top + 20, w, 480, PANEL, rx=14)
    s.text(x + 22, top + 60, "Synthetic B2B SaaS / AI", 18, INK, 700)
    s.text(x + 22, top + 84, "warehouse, seed 42", 18, INK, 700)
    ty = top + 128
    for name, rows in [
        ("accounts", "50,000"),
        ("product_events", "123,345"),
        ("opportunities", "10,090"),
        ("reps", "49"),
    ]:
        s.rect(x + 22, ty - 24, w - 44, 40, WHITE, LIGHT, 8, 1)
        s.text(x + 38, ty + 2, name, 15, NAVY, 600)
        s.text(x + w - 38, ty + 2, rows, 15, MUTED, 500, "end")
        ty += 50
    s.lines(
        x + 22,
        ty + 20,
        [
            "Planted in the data:",
            "3 business problems,",
            "noise, a year-end dip",
            "and a decoy signal.",
        ],
        14.5,
        MUTED,
        400,
        1.45,
    )

    # SQL models
    x, w = cols[1]
    layers = [
        ("Staging", "5 views: typing, flags, snapshot date", PANEL, NAVY),
        ("Intermediate", "int_account_funnel: one row per account", PANEL, NAVY),
    ]
    ly = top + 20
    for name, desc, fill, color in layers:
        s.rect(x, ly, w, 78, fill, rx=12)
        s.text(x + 22, ly + 32, name, 17, color, 700)
        s.text(x + 22, ly + 58, desc, 14.5, MUTED)
        ly += 90
    s.rect(x, ly, w, 300, WHITE, LIGHT, 12)
    s.text(x + 22, ly + 34, "Marts", 17, NAVY, 700)
    marts = [
        ("01  Activation funnel", "cohort matrix, z-test, diff-in-diff"),
        ("02  PQL scoring", "0-100 score, tier lift, precision / recall"),
        ("03  Rep capacity model", "coverage, win rate, opp load, whitespace"),
    ]
    my = ly + 74
    for t, d in marts:
        s.text(x + 22, my, t, 15.5, INK, 600)
        s.text(x + 22, my + 24, d, 14, MUTED)
        my += 72

    # Decision models
    x, w = cols[2]
    s.rect(x, top + 20, w, 165, NAVY, rx=12)
    s.text(x + 22, top + 56, "Capacity optimizer", 18, WHITE, 700)
    s.lines(
        x + 22,
        top + 88,
        [
            "SciPy milp (HiGHS) mixed-integer",
            "program: integer rep moves plus",
            "lead routing, maximizing ARR under",
            "SLA, ramp, floor and quota limits.",
        ],
        14.5,
        "#DCE4EC",
        400,
        1.45,
    )
    s.rect(x, top + 197, w, 150, WHITE, LIGHT, 12)
    s.text(x + 22, top + 231, "Scenario analysis", 17, NAVY, 700)
    s.lines(
        x + 22,
        top + 259,
        ["Shadow price per pod, sensitivity", "tornado, 3-quarter ramp plan with", "Monte Carlo P10 to P90 range"],
        14.5,
        MUTED,
        400,
        1.45,
    )
    s.rect(x, top + 359, w, 141, WHITE, LIGHT, 12)
    s.text(x + 22, top + 397, "Statistics", 17, NAVY, 700)
    s.lines(
        x + 22, top + 425, ["Significance tests, minimum", "detectable effect, test sizing"], 14.5, MUTED, 400, 1.45
    )

    # Outputs
    x, w = cols[3]
    outs = [
        ("Streamlit workbench", ["6 tabs, inputs that", "re-solve, SQL per mart"]),
        ("Sample memo", ["in the README: plan,", "impact, risks"]),
        ("PDF one-pager", ["QBR summary built", "from model output"]),
    ]
    oy = top + 20
    for t, d in outs:
        s.rect(x, oy, w, 152, PANEL, rx=12)
        s.text(x + 22, oy + 40, t, 17, INK, 700)
        s.lines(x + 22, oy + 72, d, 14.5, MUTED, 400, 1.45)
        oy += 164

    # Arrows between columns
    for (x1, w1), (x2, _) in zip(cols[:-1], cols[1:], strict=True):
        s.arrow(x1 + w1 + 8, top + 260, x2 - 8, top + 260)

    # Quality band
    qy = top + 530
    s.rect(60, qy, 1480, 84, WHITE, LIGHT, 12)
    s.text(84, qy + 34, "QUALITY GATES", 14, MUTED, 700, spacing=1.2)
    s.text(
        84,
        qy + 62,
        "60 pytest tests: findings, SQL blocks, optimizer, 40-company and null studies   |   "
        "ruff lint and format   |   CI on Python 3.11 and 3.12   |   deterministic data",
        15,
        INK,
        500,
    )
    return s.render()


def cover() -> str:
    """1200 x 627 social preview image: the business question, the flow and the results."""
    s = Svg(1200, 627)
    s.text(64, 70, "SALES CAPACITY PLANNING", 14, SLATE, 700, spacing=1.5)
    s.text(64, 122, "Where should the next sales rep go?", 42, INK, 800)
    s.text(64, 160, "A model that places a fixed number of sales reps and decides which leads go to them.", 19, MUTED)

    top, h = 214, 168
    # Data in
    x1, w1 = 64, 250
    s.text(x1, top - 12, "DATA IN", 12, MUTED, 700, spacing=1.2)
    s.rect(x1, top, w1, h, PANEL, rx=14)
    for i, name in enumerate(["Accounts", "Product usage", "CRM deals", "Sales team"]):
        s.text(x1 + 24, top + 36 + i * 36, name, 17, INK, 600)

    # Model
    x2, w2 = 384, 380
    s.text(x2, top - 12, "MODEL", 12, MUTED, 700, spacing=1.2)
    s.arrow(x1 + w1 + 6, top + h / 2, x2 - 8, top + h / 2, GRAY, 2.5)
    for i, (title, tech, fill, ink, sub) in enumerate(
        [
            ("1  Find what's broken", "SQL", WHITE, INK, MUTED),
            ("2  Choose the best plan", "Python optimization", NAVY, WHITE, "#C9D6E3"),
        ]
    ):
        by = top + i * 90
        s.rect(x2, by, w2, 78, fill, None if fill == NAVY else LIGHT, 14)
        s.text(x2 + 24, by + 36, title, 20, ink, 700)
        s.text(x2 + 24, by + 60, tech, 14, sub, 500)

    # Decisions out
    x3, w3 = 834, 302
    s.text(x3, top - 12, "DECISIONS OUT", 12, MUTED, 700, spacing=1.2)
    s.arrow(x2 + w2 + 6, top + h / 2, x3 - 8, top + h / 2, GRAY, 2.5)
    for i, name in enumerate(["Where to move reps", "Which leads go to sales", "What to fix in the funnel"]):
        dy = top + i * 59
        s.rect(x3, dy, w3, 50, PANEL, rx=12)
        s.rect(x3, dy, 6, 50, SLATE, rx=3)
        s.text(x3 + 22, dy + 31, name, 17, INK, 600)

    # Results on the test company
    s.parts.append(f'<line x1="64" y1="404" x2="1136" y2="404" stroke="{LIGHT}" stroke-width="1"/>')
    s.text(64, 456, "+7.2%", 34, NAVY, 800)
    s.text(64, 482, "more revenue next quarter, same team", 15, MUTED, 500)
    s.text(64, 534, "95%", 34, NAVY, 800)
    s.text(64, 560, "of 2,000 simulations beat today's plan", 15, MUTED, 500)

    bx, lw, scale = 470, 170, 30
    s.text(bx, 436, "Revenue lift once moved reps are fully ramped", 15, INK, 700)
    for i, (label, val, fill, ink) in enumerate(
        [
            ("This model", 14.2, NAVY, NAVY),
            ("Usual coverage rule", 9.6, LIGHT, MUTED),
            ("Simple ranking", 7.6, LIGHT, MUTED),
        ]
    ):
        y = 456 + i * 38
        s.text(bx, y + 19, label, 15, ink, 700 if i == 0 else 500)
        s.rect(bx + lw, y, val * scale, 26, fill, rx=4)
        s.text(bx + lw + val * scale + 10, y + 19, f"+{val}%", 15, ink, 700)
    s.text(64, 600, "Synthetic test company, 50,000 accounts, with known problems built in", 13, GRAY, 500)
    s.text(1136, 600, "github.com/smquadrat/sales-capacity-territory-planning", 13, GRAY, 500, "end")
    return s.render()


def rasterize(chrome: str | None) -> None:
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print("Playwright not installed; wrote SVG only.")
        return
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path=chrome, args=["--no-sandbox"]) if chrome else p.chromium.launch()
        for svg in sorted(OUT.glob("*.svg")):
            text = svg.read_text()
            w = int(text.split('width="')[1].split('"')[0])
            h = int(text.split('height="')[1].split('"')[0])
            page = browser.new_page(viewport={"width": w, "height": h}, device_scale_factor=2)
            page.set_content(f"<html><body style='margin:0'>{text}</body></html>")
            page.wait_for_timeout(300)
            page.screenshot(path=str(svg.with_suffix(".png")), clip={"x": 0, "y": 0, "width": w, "height": h})
            page.close()
        browser.close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--chrome", default=None, help="path to a Chrome / Chromium executable")
    args = parser.parse_args()
    for name, fn in [("system_schematic", system_schematic), ("architecture", architecture), ("social_preview", cover)]:
        (OUT / f"{name}.svg").write_text(fn())
    rasterize(args.chrome)
    print(f"Wrote diagrams to {OUT}")


if __name__ == "__main__":
    main()
