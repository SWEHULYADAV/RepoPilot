#!/usr/bin/env python3
"""Generate GitRepoWorkbench's icon as a modern multi-resolution .ico.

Design: GitHub's cut-out Octocat mark (user-supplied SVG path) as a solid
white plate on a vibrant diagonal sunset gradient (amber -> Git-orange ->
magenta), clipped to a rounded square with a glass sheen, carrying the two
verbs this app exists for: an upload arrow rising from behind the plate
(push) and a magnifier held in the octocat's raised arm (find). Each badge is
separated from what it overlaps by a thin knock-out gap, so 'behind' and
'held' read at a glance; below BADGE_MIN_SIZE the badges are dropped and the
icon stays a clean octocat. Note: GitHub's brand guidelines restrict logo use
to personal / non-commercial contexts - swap in a custom mark before
commercial redistribution.

Implementation: the SVG path is parsed and flattened at build time
(M/L/H/V/C/S/Z, absolute + relative, implicit repeats), scaled to the tile
from its own bounding box, and drawn as filled subpaths. The magnifier is
anchored to HAND_REL, the arm's hand in mark-bounding-box coordinates, so it
follows the plate wherever the margin puts it.

Usage: python scripts/make_icon.py [--out assets/icon.ico] [--png-dir assets]
Requires Pillow (dev machine only; the app itself stays stdlib-only).
"""
from __future__ import annotations

import argparse
import math
import re
from pathlib import Path

from PIL import Image, ImageChops, ImageDraw, ImageFilter

# Gradient stops, top-left -> bottom-right (diagonal flow).
GRADIENT_TL = (255, 196, 96)   # warm amber
GRADIENT_MID = (240, 80, 50)   # Git orange #F05032 — the app's --accent
GRADIENT_BR = (196, 44, 108)   # magenta/raspberry

MARK = (255, 255, 255)         # white octocat silhouette
SHEEN = (255, 255, 255, 46)    # glass sheen top half
EDGE_DEEP = (122, 22, 64, 90)  # subtle inner bottom edge for depth

SIZES = [16, 20, 24, 32, 40, 48, 64, 128, 256]
# The .ico format tops out at 256, but the app window and taskbar icon come
# from the page's favicon set, so larger PNGs are written for those.
PNG_EXTRA_SIZES = [192, 512]

# Official GitHub mark path (24x24 viewBox), as supplied by the user.
GITHUB_PATH = (
    "M12 0c-6.626 0-12 5.373-12 12 0 5.302 3.438 9.8 8.207 11.387.599.111"
    ".793-.261.793-.577v-2.234c-3.338.726-4.033-1.416-4.033-1.416-.546-1.387"
    "-1.333-1.756-1.333-1.756-1.089-.745.083-.729.083-.729 1.205.084 1.839 "
    "1.237 1.839 1.237 1.07 1.834 2.807 1.304 3.492.997.107-.775.418-1.305."
    "762-1.604-2.665-.305-5.467-1.334-5.467-5.931 0-1.311.469-2.381 1.236"
    "-3.221-.124-.303-.535-1.524.117-3.176 0 0 1.008-.322 3.301 1.23.957-.266 "
    "1.983-.399 3.003-.404 1.02.005 2.047.138 3.006.404 2.291-1.552 3.297-1.23 "
    "3.297-1.23.653 1.653.242 2.874.118 3.176.77.84 1.235 1.911 1.235 3.221 0 "
    "4.609-2.807 5.624-5.479 5.921.43.372.823 1.102.823 2.222v3.293c0 .319."
    "192.694.801.576 4.765-1.589 8.199-6.086 8.199-11.386 0-6.627-5.373-12-12-12z"
)

_TOKEN_RE = re.compile(r"([MmLlHhVvCcSsZz])|(-?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?)")


def _tokenize(d: str) -> list:
    out: list = []
    for m in _TOKEN_RE.finditer(d):
        if m.group(1):
            out.append(m.group(1))
        else:
            out.append(float(m.group(2)))
    return out


def _flatten(elems: list, start: tuple) -> list:
    """Flatten line/cubic elements to a polyline (cubics sampled at 40 steps)."""
    pts = [tuple(start)]
    for e in elems:
        if e[0] == "L":
            pts.append(e[1])
        else:  # ("C", c1, c2, c3)
            _, c1, c2, c3 = e
            p0 = pts[-1]
            steps = 40
            for k in range(1, steps + 1):
                t = k / steps
                mt = 1.0 - t
                x = (mt**3 * p0[0] + 3 * mt * mt * t * c1[0]
                     + 3 * mt * t * t * c2[0] + t**3 * c3[0])
                y = (mt**3 * p0[1] + 3 * mt * mt * t * c1[1]
                     + 3 * mt * t * t * c2[1] + t**3 * c3[1])
                pts.append((x, y))
    return pts


def _parse_subpaths(d: str) -> list:
    """Parse an SVG path into a list of closed polylines (path coordinates)."""
    toks = _tokenize(d)
    subpaths: list = []
    cur = [0.0, 0.0]
    start = [0.0, 0.0]
    elems: list = []
    i = 0
    cmd = ""
    prev_cmd = ""

    def flush():
        if elems:
            subpaths.append(_flatten(elems, tuple(start)))
            elems.clear()

    n = len(toks)
    while i < n:
        t = toks[i]
        if isinstance(t, str):
            cmd = t
            i += 1
        else:
            cmd = prev_cmd  # implicit repetition of the previous command
        prev_cmd = cmd
        low = cmd.lower()
        rel = cmd.islower()

        def coord(v: float, idx: int) -> float:
            return v + cur[idx] if rel else v

        if low == "m":
            x, y = coord(float(toks[i]), 0), coord(float(toks[i + 1]), 1)
            i += 2
            flush()
            cur, start = [x, y], [x, y]
        elif low == "l":
            x, y = coord(float(toks[i]), 0), coord(float(toks[i + 1]), 1)
            i += 2
            elems.append(("L", (x, y)))
            cur = [x, y]
        elif low == "h":
            x = coord(float(toks[i]), 0)
            i += 1
            elems.append(("L", (x, cur[1])))
            cur = [x, cur[1]]
        elif low == "v":
            y = coord(float(toks[i]), 1)
            i += 1
            elems.append(("L", (cur[0], y)))
            cur = [cur[0], y]
        elif low == "c":
            c1 = (coord(float(toks[i]), 0), coord(float(toks[i + 1]), 1))
            c2 = (coord(float(toks[i + 2]), 0), coord(float(toks[i + 3]), 1))
            end = (coord(float(toks[i + 4]), 0), coord(float(toks[i + 5]), 1))
            i += 6
            elems.append(("C", c1, c2, end))
            cur = [end[0], end[1]]
        elif low == "s":
            c2 = (coord(float(toks[i]), 0), coord(float(toks[i + 1]), 1))
            end = (coord(float(toks[i + 2]), 0), coord(float(toks[i + 3]), 1))
            i += 4
            if elems and elems[-1][0] == "C":
                pc = elems[-1][2]
                c1 = (2 * cur[0] - pc[0], 2 * cur[1] - pc[1])
            else:
                c1 = (cur[0], cur[1])
            elems.append(("C", c1, c2, end))
            cur = [end[0], end[1]]
        elif low == "z":
            elems.append(("L", tuple(start)))
            cur = list(start)
            flush()
        else:
            raise ValueError(f"unsupported path command: {cmd!r}")
    flush()
    return subpaths


def _mark_geometry(size: int, margin_ratio: float, shift: tuple) -> tuple:
    """Placement of the mark's bounding box inside the tile: (scale, ox, oy)."""
    polys = _parse_subpaths(GITHUB_PATH)
    xs = [p[0] for poly in polys for p in poly]
    ys = [p[1] for poly in polys for p in poly]
    x0, x1, y0, y1 = min(xs), max(xs), min(ys), max(ys)
    w, h = x1 - x0, y1 - y0
    scale = size * (1 - 2 * margin_ratio) / max(w, h)
    ox = (size - w * scale) / 2 - x0 * scale + shift[0] * size
    oy = (size - h * scale) / 2 - y0 * scale + shift[1] * size
    return polys, scale, ox, oy


def _mark_mask(size: int, margin_ratio: float = 0.11, shift: tuple = (0.0, 0.0)) -> Image.Image:
    """The octocat plate as an L-mode mask.

    This is GitHub's cut-out mark: the plate is solid and the cat is the
    negative space, exactly the way the source SVG renders in a browser.
    """
    polys, scale, ox, oy = _mark_geometry(size, margin_ratio, shift)
    mask = Image.new("L", (size, size), 0)
    d = ImageDraw.Draw(mask)
    for poly in polys:
        d.polygon([(px * scale + ox, py * scale + oy) for px, py in poly], fill=255)
    return mask


def _cat_mask(size: int, margin_ratio: float = 0.16) -> Image.Image:
    """The octocat as a solid silhouette, derived from the cut-out plate.

    The shipped mark is GitHub's cut-out variant: a filled plate with the cat
    as negative space. That is three nested layers (tile, plate, cat) and at
    16-32 px each gets about two pixels, so the cat turns to mush. Dropping a
    layer - drawing the cat itself, solid - is what keeps small icons crisp.

    The cat is recovered by flood-filling the plate's exterior away. The legs
    reach the plate's bottom edge, which would let the fill leak in, so the
    bottom is sealed first; the legs simply end flat, which is invisible at
    these sizes.
    """
    plate = _mark_mask(size, margin_ratio)
    pixels = plate.load()
    rows = [y for y in range(size) if any(pixels[x, y] > 128 for x in range(0, size, 2))]
    if not rows:
        return plate
    sealed = plate.copy()
    ImageDraw.Draw(sealed).rectangle([0, rows[-1] - max(1, size // 200), size, size], fill=255)
    cat = ImageChops.invert(sealed)
    ImageDraw.floodfill(cat, (0, 0), 0)
    return cat


# --- The two verbs, on the mark ---------------------------------------------
# Push (an upload arrow rising from behind the plate) and find (a magnifier the
# octocat holds in its raised arm). The arrow is knocked back so it reads as
# behind; the magnifier is knocked forward so it reads as held.

MARK_MARGIN = 0.185
MARK_SHIFT = (-0.015, 0.0)
GAP = 0.019                # knock-out gap between overlapping shapes

ARROW_CX = 0.745           # upload arrow, rising from behind the top right
ARROW_TIP = 0.075
ARROW_SHOULDER = 0.245
ARROW_HALF = 0.132
ARROW_STEM = 0.058
ARROW_FOOT = 0.520

# Where the octocat's raised arm ends, as a fraction of the mark's bounding
# box (measured off the rendered mark), so the magnifier follows the plate
# wherever the margin puts it.
HAND_REL = (0.200, 0.712)
LENS_R = 0.088             # glass radius, tile fraction
LENS_W = 0.036             # rim thickness
LENS_REACH = 0.185         # distance from the hand to the glass centre
LENS_DIR = (-0.58, 0.815)  # down-left from the hand, screen coords


def _hand_point(size: int) -> tuple:
    polys, scale, ox, oy = _mark_geometry(size, MARK_MARGIN, MARK_SHIFT)
    xs = [p[0] for poly in polys for p in poly]
    ys = [p[1] for poly in polys for p in poly]
    w = max(xs) - min(xs)
    h = max(ys) - min(ys)
    return (ox + min(xs) * scale + HAND_REL[0] * w * scale,
            oy + min(ys) * scale + HAND_REL[1] * h * scale)


def _arrow_mask(size: int, grow: float = 0.0) -> Image.Image:
    mask = Image.new("L", (size, size), 0)
    d = ImageDraw.Draw(mask)
    g = grow * size
    ax = ARROW_CX * size
    d.polygon(
        [
            (ax, ARROW_TIP * size - g * 1.4),
            (ax + ARROW_HALF * size + g, ARROW_SHOULDER * size + g * 0.4),
            (ax - ARROW_HALF * size - g, ARROW_SHOULDER * size + g * 0.4),
        ],
        fill=255,
    )
    d.rectangle(
        [ax - ARROW_STEM * size - g, ARROW_SHOULDER * size - g,
         ax + ARROW_STEM * size + g, ARROW_FOOT * size + g],
        fill=255,
    )
    return mask


def _lens_mask(size: int, *, solid: bool = False, grow: float = 0.0) -> Image.Image:
    """Magnifier: rim + handle, positioned so the handle ends in the octocat's
    hand. `solid` fills the glass as well (used to cut the gap underneath);
    `grow` dilates every stroke."""
    mask = Image.new("L", (size, size), 0)
    d = ImageDraw.Draw(mask)
    g = grow * size
    hx, hy = _hand_point(size)
    norm = math.hypot(*LENS_DIR)
    ux, uy = LENS_DIR[0] / norm, LENS_DIR[1] / norm
    cx, cy = hx + ux * LENS_REACH * size, hy + uy * LENS_REACH * size
    rim = LENS_R * size
    half = (LENS_W * size) / 2

    width = LENS_W * size * 1.1 + 2 * g
    h0 = (cx - ux * (rim - half), cy - uy * (rim - half))
    d.line([h0, (hx, hy)], fill=255, width=max(1, int(round(width))))
    for px, py in (h0, (hx, hy)):
        d.ellipse([px - width / 2, py - width / 2, px + width / 2, py + width / 2], fill=255)

    outer = rim + half + g
    d.ellipse([cx - outer, cy - outer, cx + outer, cy + outer], fill=255)
    if not solid:
        inner = rim - half
        d.ellipse([cx - inner, cy - inner, cx + inner, cy + inner], fill=0)
    return mask


def rounded_square(img: Image.Image, size: int, radius_ratio: float = 0.225) -> None:
    """Diagonal gradient clipped to a rounded square, plus depth + sheen."""
    radius = max(2, int(size * radius_ratio))
    grad = Image.new("RGB", (size, size))
    gd = grad.load()
    for y in range(size):
        for x in range(size):
            t = (x + y) / (2 * max(1, size - 1))
            if t < 0.5:
                k = t / 0.5
                c = tuple(int(a + (b - a) * k) for a, b in zip(GRADIENT_TL, GRADIENT_MID))
            else:
                k = (t - 0.5) / 0.5
                c = tuple(int(a + (b - a) * k) for a, b in zip(GRADIENT_MID, GRADIENT_BR))
            gd[x, y] = c
    mask = Image.new("L", (size, size), 0)
    ImageDraw.Draw(mask).rounded_rectangle(
        [0, 0, size - 1, size - 1], radius=radius, fill=255
    )
    img.paste(grad, (0, 0), mask)

    sheen = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    ImageDraw.Draw(sheen).rounded_rectangle(
        [0, 0, size - 1, int(size * 0.55)], radius=radius, fill=SHEEN
    )
    img.alpha_composite(sheen)

    depth = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    ImageDraw.Draw(depth).rounded_rectangle(
        [int(size * 0.04), int(size * 0.72), size - 1, size - 1],
        radius=radius, fill=EDGE_DEEP,
    )
    depth = depth.filter(ImageFilter.GaussianBlur(max(1, size // 32)))
    img.alpha_composite(depth)


# Size-specific artwork, the way real app icons are drawn. Measured against a
# live Windows 11 taskbar: at 32-48 px the badges and the shrunken plate blur
# into an unreadable blob, so those sizes render the octocat alone, larger in
# the tile. From 64 px up the full composition reads cleanly.
# One artwork at every size, by request: the full composition - cut-out plate,
# upload arrow behind it, magnifier in the octocat's arm - is rendered for 16
# px exactly as for 256. Size-specific simplification is the usual way to keep
# tiny icons crisp (_cat_mask is kept for that), but a single recognisable mark
# across every context was the call.
SMALL_MARGIN = 0.150     # used by _cat_mask, kept for the simplified variant


def build(size: int) -> Image.Image:
    ss = max(size * 4, 64)  # supersample for smooth edges
    img = Image.new("RGBA", (ss, ss), (0, 0, 0, 0))
    rounded_square(img, ss)
    plate = _mark_mask(ss, MARK_MARGIN, MARK_SHIFT)
    # Arrow behind the plate: cut it back where the plate covers it.
    behind = ImageChops.subtract(_arrow_mask(ss), _mark_mask(ss, MARK_MARGIN - GAP, MARK_SHIFT))
    white = ImageChops.lighter(plate, behind)
    # Magnifier in front, held by the arm: clear a gap, then lay it on top.
    white = ImageChops.subtract(white, _lens_mask(ss, solid=True, grow=GAP))
    white = ImageChops.lighter(white, _lens_mask(ss))
    img.paste(MARK, (0, 0), white)
    return img.resize((size, size), Image.LANCZOS)

def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, default=Path(__file__).resolve().parents[1] / "assets" / "icon.ico")
    ap.add_argument("--png-dir", type=Path, default=None, help="also write per-size PNGs here")
    args = ap.parse_args()

    args.out.parent.mkdir(parents=True, exist_ok=True)
    frames = [build(s) for s in SIZES]
    frames[-1].save(args.out, format="ICO", sizes=[(s, s) for s in SIZES], append_images=frames[:-1])
    print(f"wrote {args.out} with sizes {SIZES}")

    if args.png_dir:
        args.png_dir.mkdir(parents=True, exist_ok=True)
        for frame in frames:
            frame.save(args.png_dir / f"icon-{frame.width}.png")
        for extra in PNG_EXTRA_SIZES:
            build(extra).save(args.png_dir / f"icon-{extra}.png")
        print(f"wrote PNGs to {args.png_dir} (incl. {PNG_EXTRA_SIZES})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
