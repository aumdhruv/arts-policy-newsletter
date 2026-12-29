"""Draw the wildflower band used at the top of the public site (web/static/florals.svg).

An original pattern: small hand-painted-looking flowers, daisies, berries and leaf sprigs on cream.
The tile repeats left to right without a seam. Run: python tools/make_florals.py"""

import math
import random
from pathlib import Path

W, H = 1100, 190
OUT = Path(__file__).resolve().parent.parent / "web" / "static" / "florals.svg"

RUST, MUSTARD, PINK, SAGE, OLIVE = "#d0673a", "#dca12e", "#cf80c4", "#9db06c", "#8f8a3a"
PINE, BLUE, LAVENDER, PEACH, MINT = "#5f7f71", "#82a5c9", "#b7a4d9", "#eea97c", "#7fbaa7"
STEM, CREAM, DOT = "#7a3a22", "#f8efc2", "#7a2a18"

rng = random.Random(7)


def f(n):
    return f"{n:.1f}"


def rot(x, y, a):
    c, s = math.cos(a), math.sin(a)
    return x * c - y * s, x * s + y * c


def petal(r, w):
    """A rounded petal pointing right from the origin, a little lopsided like a brush stroke."""
    a, b = w * (0.9 + rng.random() * 0.2), w * (0.9 + rng.random() * 0.2)
    return f"M0,0 C{f(r*.35)},{f(-a)} {f(r*.9)},{f(-a*.9)} {f(r)},0 C{f(r*.9)},{f(b*.9)} {f(r*.35)},{f(b)} 0,0Z"


def flower(x, y, r, color, n=5):
    turn = rng.random() * 360
    out = [f'<g transform="translate({f(x)},{f(y)}) rotate({f(turn)})">']
    for k in range(n):
        out.append(f'<path d="{petal(r * (0.92 + rng.random() * .16), r * .42)}" fill="{color}" transform="rotate({k * 360 / n})"/>')
        # a thin darker line down each petal, like the pencil marks in the reference style
        out.append(f'<path d="M{f(r*.25)},0 L{f(r*.7)},0" stroke="{STEM}" stroke-opacity=".35" stroke-width=".9" stroke-linecap="round" transform="rotate({k * 360 / n})"/>')
    out.append(f'<circle r="{f(r*.17)}" fill="{CREAM}"/></g>')
    return "".join(out)


def daisy(x, y, r, color):
    turn = rng.random() * 360
    out = [f'<g transform="translate({f(x)},{f(y)}) rotate({f(turn)})">']
    for k in range(11):
        out.append(f'<path d="{petal(r, r * .16)}" fill="{color}" transform="rotate({k * 360 / 11})"/>')
    out.append(f'<circle r="{f(r*.2)}" fill="{DOT}"/></g>')
    return "".join(out)


def leaf_path(length, width):
    return f"M0,0 C{f(length*.3)},{f(-width)} {f(length*.75)},{f(-width*.8)} {f(length)},0 C{f(length*.75)},{f(width*.6)} {f(length*.3)},{f(width*.8)} 0,0Z"


def sprig(x, y, length, angle, color):
    """A curved stem with leaves on both sides."""
    out = [f'<g transform="translate({f(x)},{f(y)}) rotate({f(angle)})">']
    bend = length * (rng.random() * .2 - .1)
    out.append(f'<path d="M0,0 Q{f(length*.5)},{f(bend)} {f(length)},0" fill="none" stroke="{STEM}" stroke-width="1.2" stroke-linecap="round"/>')
    steps = 4
    for i in range(1, steps + 1):
        t = i / (steps + .6)
        px = length * t
        size = length * (.42 - .18 * t)
        for side in (-1, 1):
            a = side * (38 + rng.random() * 14)
            out.append(f'<path d="{leaf_path(size, size * .26)}" fill="{color}" transform="translate({f(px)},{f(bend * 4 * t * (1 - t))}) rotate({f(a)})"/>')
    out.append(f'<path d="{leaf_path(length * .3, length * .08)}" fill="{color}" transform="translate({f(length)},0)"/></g>')
    return "".join(out)


def leaves(x, y, r, color):
    """A loose fan of three broad leaves."""
    turn = rng.random() * 360
    out = [f'<g transform="translate({f(x)},{f(y)}) rotate({f(turn)})">']
    for a in (-40, 0, 40):
        L = r * (0.85 + rng.random() * .3)
        out.append(f'<path d="{leaf_path(L, L * .32)}" fill="{color}" transform="rotate({a})"/>')
        out.append(f'<path d="M{f(L*.12)},0 L{f(L*.75)},0" stroke="{STEM}" stroke-opacity=".3" stroke-width=".8" transform="rotate({a})"/>')
    out.append("</g>")
    return "".join(out)


def berries(x, y, r, color):
    turn = rng.random() * 360
    out = [f'<g transform="translate({f(x)},{f(y)}) rotate({f(turn)})">']
    for a in (-30, 0, 32):
        L = r * (1.6 + rng.random() * .5)
        ex, ey = rot(L, 0, math.radians(a))
        out.append(f'<path d="M0,0 Q{f(ex*.5)},{f(ey*.5 - 6)} {f(ex)},{f(ey)}" fill="none" stroke="{STEM}" stroke-width="1.1" stroke-linecap="round"/>')
        out.append(f'<circle cx="{f(ex)}" cy="{f(ey)}" r="{f(r*.55)}" fill="{color}"/>')
        out.append(f'<path d="M{f(ex-r*.3)},{f(ey)} q{f(r*.15)},{f(-r*.2)} {f(r*.3)},0 t{f(r*.3)},0" fill="none" stroke="{STEM}" stroke-opacity=".45" stroke-width=".8"/>')
    out.append("</g>")
    return "".join(out)


KINDS = [
    (flower, (25, 34), [RUST, PINK, OLIVE, PINE, SAGE], 6),
    (daisy, (18, 25), [MUSTARD, PEACH], 3),
    (sprig, (70, 105), [BLUE, SAGE, LAVENDER, RUST, OLIVE], 6),
    (leaves, (30, 40), [MINT, PEACH, BLUE], 4),
    (berries, (10, 12), [LAVENDER, BLUE], 1),
]


def place():
    """Scatter shapes over the tile, keeping them apart, with sprigs and leaves underneath."""
    spots, items = [], []
    bag = [k for k in KINDS for _ in range(k[3])]
    tries = 0
    limit = {berries: 7, daisy: 18}  # small shapes fit anywhere and would otherwise fill every gap
    used = {}
    while tries < 20000 and len(items) < 110:
        tries += 1
        kind = rng.choice(bag)
        draw, (lo, hi), colors, _ = kind
        if used.get(draw, 0) >= limit.get(draw, 999):
            continue
        r = rng.uniform(lo, hi)
        x, y = rng.uniform(0, W), rng.uniform(-10, H + 10)
        reach = r * (.42 if draw is sprig else .9)
        ok = all(
            min(abs(x - sx), W - abs(x - sx)) ** 2 + (y - sy) ** 2 > (reach + sr) ** 2 for sx, sy, sr in spots
        )
        if not ok:
            continue
        spots.append((x, y, reach))
        used[draw] = used.get(draw, 0) + 1
        color = rng.choice(colors)
        angle = rng.uniform(0, 360)
        items.append((0 if draw in (sprig, leaves) else 1, draw, x, y, r, color, angle))
    return sorted(items, key=lambda i: i[0])


def main():
    parts = []
    for _, draw, x, y, r, color, angle in place():
        for dx in (-W, 0, W):  # draw again a tile to each side so the edges meet
            if draw is sprig:
                parts.append(draw(x + dx, y, r, angle, color))
            else:
                parts.append(draw(x + dx, y, r, color))
    svg = (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{H}" viewBox="0 0 {W} {H}">'
        # A slight wobble on every edge, so the shapes read as painted by hand rather than drawn by a computer.
        '<filter id="hand" x="-5%" y="-5%" width="110%" height="110%">'
        '<feTurbulence type="fractalNoise" baseFrequency=".045" numOctaves="2" seed="3"/>'
        '<feDisplacementMap in="SourceGraphic" scale="3.2"/></filter>'
        f'<rect width="{W}" height="{H}" fill="#fbf3e8"/><g filter="url(#hand)">' + "".join(parts) + "</g></svg>"
    )
    OUT.write_text(svg, encoding="utf-8")
    print(f"wrote {OUT} ({len(svg) // 1024} KB)")


if __name__ == "__main__":
    main()
