"""A chart of how a topic grew, from Store.trend() rows: one self-contained SVG, an HTML page, or a PNG.

The chart has a headline (the latest share and where it started), a smooth curve of the share of all
papers in scope that match, and a card per venue with its own small curve on a shared scale. The SVG has
hover tooltips and a short draw-in animation in browsers, and stays readable as a still image.
Standard library only; the PNG is taken by a headless Chrome, Chromium, Edge or Brave, if one is installed.
"""
from __future__ import annotations

import html
import math
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

from .sources import VENUES

Row = tuple[str, int, int, int]  # (venue, year, matching papers, all papers)

# Venue colors: eight categorical hues per theme, assigned in a fixed order so a venue keeps its color whatever
# else is plotted. They were checked for color-blind separation and for contrast against each theme's card color:
# the dark set passes every check; in the light set four hues are below 3:1, so every card also prints its venue
# name and values as text, and the HTML page adds a table of the numbers. These are hex colors for charts, not
# display.venue_color's xterm-256 badge colors: the two media need different palettes.
_SLOTS = {"dark": ["#338ced", "#e76624", "#00a888", "#d28e05", "#e24d8b", "#0aac23", "#9887ef", "#eb6263"],
          "light": ["#257de0", "#f47230", "#00b894", "#f2a600", "#ee7fac", "#008a17", "#6a4ce2", "#ec4647"]}
THEMES = {
    "dark": dict(page="#0c0d18", card="#161829", tile="#1c1f33", ink="#f2f2f7", ink2="#a1a4b8", grid="#2a2d44",
                 axis="#3b3f5c", hero=("#9887ef", "#e24d8b"), glow=("#6a4ce2", "#e24d8b"), wash=0.32),
    "light": dict(page="#f4f2fb", card="#ffffff", tile="#f7f6fc", ink="#191919", ink2="#5f6170", grid="#e9e7f2",
                  axis="#c9c6d6", hero=("#6a4ce2", "#c2255c"), glow=("#b9a8ff", "#ffb3cf"), wash=0.22),
}
W = 1200
_FONT = 'system-ui, -apple-system, "Segoe UI", Roboto, sans-serif'
_CTRL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\u202a-\u202e\u2066-\u2069]")  # controls, bidi overrides


def venue_color(venue: str, theme: str = "dark") -> str:
    """Hex color of a venue's line in the chart: fixed for the conferences, a stable one for anything else."""
    slots = _SLOTS[theme]
    if venue in VENUES:
        return slots[VENUES.index(venue) % len(slots)]
    return slots[sum(map(ord, venue)) % len(slots)]


def _esc(s) -> str:
    return html.escape(_CTRL.sub("", str(s)), quote=True)


def _short(s: str, n: int) -> str:
    s = " ".join(_CTRL.sub("", s).split())
    return s if len(s) <= n else s[: n - 1].rstrip() + "…"


# ---------------------------------------------------------------- numbers


def _nice_max(m: float) -> tuple[float, float]:
    """(axis top, tick step) for data reaching m: 3–5 ticks at 1, 2 or 5 x 10^k."""
    if m <= 0:
        return 1.0, 0.25
    raw = m / 4
    mag = 10 ** math.floor(math.log10(raw))
    step = next(s * mag for s in (1, 2, 5, 10) if s * mag >= raw)
    return step * math.ceil(m / step - 1e-9), step


def _decimals(vmax: float) -> int:
    """Decimals for shares on a chart whose largest share is vmax, so every number has the same precision."""
    return 1 if vmax >= 1 else 2 if vmax >= 0.1 else 3


def _fmt(v: float, share: bool, step: float | None = None, dec: int = 1) -> str:
    if not share:
        return f"{v:,.0f}"
    if step is not None:  # axis ticks: as many decimals as the step needs (0.05 -> 2)
        d = 0
        while d < 3 and abs(step * 10 ** d - round(step * 10 ** d)) > 1e-9:
            d += 1
        return f"{v:.{d}f}%"
    if 0 < v < 0.5 / 10 ** dec:  # a few papers are never "0.0%"
        return f"<{10 ** -dec:.{dec}f}%"
    return f"{v:.{dec}f}%"


def _series(rows: list[Row]):
    """years, {venue: {year: (hits, total)}}, {year: (hits, total)} over all venues."""
    years = sorted({y for _, y, _, _ in rows})
    per: dict[str, dict[int, tuple[int, int]]] = {}
    for v, y, h, n in rows:
        per.setdefault(v, {})[y] = (h, n)
    combined = {y: (sum(per[v][y][0] for v in per if y in per[v]), sum(per[v][y][1] for v in per if y in per[v]))
                for y in years}
    return years, per, combined


def _value(cell: tuple[int, int], share: bool) -> float | None:
    hits, total = cell
    if not total:
        return None
    return 100 * hits / total if share else float(hits)


# ---------------------------------------------------------------- geometry


def _smooth(pts: list[tuple[float, float]]) -> str:
    """An SVG path through the points: monotone cubic (Fritsch–Carlson), so the curve never overshoots the
    data (no dips below zero, no invented peaks)."""
    if len(pts) == 1:
        return ""
    if len(pts) == 2:
        return f"M{pts[0][0]:.1f},{pts[0][1]:.1f}L{pts[1][0]:.1f},{pts[1][1]:.1f}"
    xs, ys = [p[0] for p in pts], [p[1] for p in pts]
    n = len(pts)
    d = [(ys[i + 1] - ys[i]) / (xs[i + 1] - xs[i]) for i in range(n - 1)]
    m = [d[0]] + [0.0 if d[i - 1] * d[i] <= 0 else (d[i - 1] + d[i]) / 2 for i in range(1, n - 1)] + [d[-1]]
    for i in range(n - 1):
        if d[i] == 0:
            m[i] = m[i + 1] = 0.0
            continue
        a, b = m[i] / d[i], m[i + 1] / d[i]
        s = a * a + b * b
        if s > 9:
            t = 3 / math.sqrt(s)
            m[i], m[i + 1] = t * a * d[i], t * b * d[i]
    out = [f"M{xs[0]:.1f},{ys[0]:.1f}"]
    for i in range(n - 1):
        h = (xs[i + 1] - xs[i]) / 3
        out.append(f"C{xs[i] + h:.1f},{ys[i] + m[i] * h:.1f} {xs[i + 1] - h:.1f},{ys[i + 1] - m[i + 1] * h:.1f} "
                   f"{xs[i + 1]:.1f},{ys[i + 1]:.1f}")
    return "".join(out)


def _runs(points: list[tuple[int, float | None]]) -> list[list[tuple[int, float]]]:
    """Split (year, value) points into runs, breaking only where a value is missing. Years a venue wasn't
    held (ICCV and ECCV are every other year) aren't in its points at all, so its editions join up."""
    runs, cur = [], []
    for y, v in points:
        if v is None:
            if cur:
                runs.append(cur)
            cur = []
        else:
            cur.append((y, v))
    if cur:
        runs.append(cur)
    return runs


def _wrap(text: str, width: int, lines: int = 2) -> list[str]:
    out, cur = [], ""
    for w in text.split():
        if cur and len(cur) + 1 + len(w) > width:
            out.append(cur)
            cur = w
        else:
            cur = f"{cur} {w}" if cur else w
    out.append(cur)
    if len(out) > lines:
        out = out[:lines - 1] + [_short(" ".join(out[lines - 1:]), width)]
    return out


# ---------------------------------------------------------------- the chart


FALLEN = 0.75  # a last value below this fraction of the peak is a fall from the peak, whatever the first year was


def _headline(years, combined, share, dec: int = 1) -> tuple[str, str, str]:
    """(emoji, big number, the line under it). The last year is compared with the peak when it is well below it
    (a topic that boomed and faded is falling, however small it started), else with the first year."""
    vals = [(y, _value(combined[y], share)) for y in years if combined[y][1]]
    if not vals:
        return "🤷", "–", "nothing stored in this scope"
    (y0, v0), (y1, v1) = vals[0], vals[-1]
    peak_y, peak_v = max(vals, key=lambda t: (t[1], t[0]))

    def f(v):
        return _fmt(v, share, dec=dec)
    unit = f"{'of papers' if share else 'papers'} in {y1}"
    first = next((y for y, v in vals if v > 0), None)
    if len(vals) == 1 or first is None:
        return ("🤷" if peak_v == 0 else "✨"), f(v1), unit
    if v1 < peak_v * FALLEN:
        return "📉", f(v1), f"{unit} · down from {f(peak_v)} in {peak_y}"
    emoji = "🚀" if v1 >= 3 * v0 else "📈" if v1 > v0 * 1.1 else "📉" if v1 < v0 * 0.9 else "✨"
    if peak_y not in (y0, y1) and peak_v > v1 * 1.1:
        return emoji, f(v1), f"{unit} · peak {f(peak_v)} in {peak_y}"
    if v0 == 0:
        return emoji, f(v1), f"{unit} · first in {first}"
    return emoji, f(v1), f"{unit} · {'up' if v1 >= v0 else 'down'} from {f(v0)} in {y0}"


def trend_svg(rows: list[Row], query: str = "", *, metric: str = "share", theme: str = "dark",
              title_only: bool = False, animate: bool = True, note: str = "") -> str:
    """The chart as a standalone SVG document. metric: "share" (% of each year's papers) or "count"."""
    if not rows:
        raise ValueError("nothing to plot: no stored venue-years in this scope")
    if metric not in ("share", "count"):
        raise ValueError("metric must be 'share' or 'count'")
    if theme not in THEMES:
        raise ValueError(f"theme must be one of {', '.join(THEMES)}")
    t, share = THEMES[theme], metric == "share"
    years, per, combined = _series(rows)
    venues = sorted(per, key=lambda v: (VENUES.index(v) if v in VENUES else len(VENUES), v))
    # one precision for every share on the chart, from the largest one (a venue can top the combined line)
    dec = _decimals(max([100 * h / n for _, _, h, n in rows if n] + [0]))
    emoji, big, big_sub = _headline(years, combined, share, dec)
    hits_all = sum(h for _, _, h, _ in rows)

    pad, cols = 48, min(4, len(venues))
    card_w = (W - 2 * pad - (cols - 1) * 16) / cols
    card_h = 168
    n_rows = math.ceil(len(venues) / cols) if len(venues) > 1 else 0
    hero_top, hero_h = 214, 300
    grid_top = hero_top + hero_h + 92
    H = (grid_top + n_rows * (card_h + 16) + 44) if n_rows else hero_top + hero_h + 104
    o: list[str] = []
    a = o.append

    # --- frame, gradients, styles
    a(f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {H}" width="{W}" height="{H}" '
      f'font-family=\'{_FONT}\' role="img" aria-labelledby="t d">')
    what = "share of papers" if share else "papers"
    a(f'<title id="t">{_esc(query or "all papers")}: {what} per year</title>')
    a(f'<desc id="d">{_esc(big)} {_esc(big_sub)}. Venues: {_esc(", ".join(venues))}, {years[0]}–{years[-1]}.</desc>')
    h1, h2 = t["hero"]
    g1, g2 = t["glow"]
    a("<defs>"
      f'<linearGradient id="hero" x1="0" x2="1"><stop offset="0" stop-color="{h1}"/><stop offset="1" stop-color="{h2}"/></linearGradient>'
      f'<linearGradient id="wash" x1="0" x2="0" y1="0" y2="1"><stop offset="0" stop-color="{h2}" stop-opacity="{t["wash"]}"/>'
      f'<stop offset="1" stop-color="{h1}" stop-opacity="0"/></linearGradient>'
      f'<radialGradient id="blob1" cx="0.12" cy="0" r="0.6"><stop offset="0" stop-color="{g1}" stop-opacity="0.35"/><stop offset="1" stop-color="{g1}" stop-opacity="0"/></radialGradient>'
      f'<radialGradient id="blob2" cx="0.95" cy="0.05" r="0.5"><stop offset="0" stop-color="{g2}" stop-opacity="0.28"/><stop offset="1" stop-color="{g2}" stop-opacity="0"/></radialGradient>'
      '<filter id="glow" x="-10%" y="-30%" width="120%" height="160%"><feGaussianBlur stdDeviation="6" result="b"/>'
      '<feMerge><feMergeNode in="b"/><feMergeNode in="SourceGraphic"/></feMerge></filter>')
    for v in venues:
        c = venue_color(v, theme)
        a(f'<linearGradient id="w-{_esc(_id(v))}" x1="0" x2="0" y1="0" y2="1"><stop offset="0" stop-color="{c}" stop-opacity="0.28"/>'
          f'<stop offset="1" stop-color="{c}" stop-opacity="0"/></linearGradient>')
    a("</defs>")
    if animate:
        a("<style>@media (prefers-reduced-motion: no-preference){"
          ".draw{stroke-dasharray:1;animation:draw 1.6s cubic-bezier(.22,.8,.24,1) both}"
          ".pop{animation:pop .5s cubic-bezier(.3,1.6,.5,1) 1.3s both;transform-box:fill-box;transform-origin:center}"
          ".up{animation:up .7s ease-out both}"
          "@keyframes draw{from{stroke-dashoffset:1}to{stroke-dashoffset:0}}"
          "@keyframes pop{from{transform:scale(0)}to{transform:scale(1)}}"
          "@keyframes up{from{opacity:0;transform:translateY(10px)}to{opacity:1;transform:none}}}"
          "</style>")
    a(f'<rect width="{W}" height="{H}" fill="{t["page"]}"/>')
    a(f'<rect width="{W}" height="{H}" fill="url(#blob1)"/><rect width="{W}" height="{H}" fill="url(#blob2)"/>')

    # --- header
    q = " ".join(_CTRL.sub("", query).split()) or "every paper"
    size = 44 if len(q) <= 24 else max(30, round(44 * 24 / len(q)))  # smaller for a long query, then cut to fit
    q = _short(q, round(24 * 44 / size))  # left of the headline box
    a(f'<text x="{pad}" y="78" font-size="{size}" font-weight="800" fill="{t["ink"]}" letter-spacing="-1">'
      f'<tspan>{emoji} </tspan><tspan>{_esc("“" + q + "”" if query.strip() else q)}</tspan></text>')
    names = ", ".join(venues[:-1]) + (" and " if len(venues) > 1 else "") + venues[-1]
    basis = "titles" if title_only else "titles and abstracts"
    sub = (f"Share of {names} papers whose {basis} match, by year" if share
           else f"{names} papers whose {basis} match, by year")
    for i, line in enumerate(_wrap(sub, 70)):  # stays left of the headline box
        a(f'<text x="{pad}" y="{114 + 24 * i}" font-size="18" fill="{t["ink2"]}">{_esc(line)}</text>')
    # headline pill
    pill_w = 360
    px = W - pad - pill_w
    a(f'<g class="up"><rect x="{px}" y="36" width="{pill_w}" height="112" rx="24" fill="{t["card"]}" '
      f'stroke="url(#hero)" stroke-width="2"/>'
      f'<text x="{px + 28}" y="104" font-size="54" font-weight="800" fill="{t["ink"]}" letter-spacing="-1.5">{_esc(big)}</text>'
      f'<text x="{px + 28}" y="132" font-size="15" fill="{t["ink2"]}">{_esc(_short(big_sub, 44))}</text></g>')

    # --- hero chart
    left, right = pad + 56, W - pad - 64
    top, bottom = hero_top, hero_top + hero_h
    a(f'<rect x="{pad}" y="{top - 44}" width="{W - 2 * pad}" height="{hero_h + 96}" rx="24" fill="{t["card"]}"/>')
    label = "all venues combined" if len(venues) > 1 else venues[0]
    a(f'<text x="{pad + 24}" y="{top - 14}" font-size="14" font-weight="600" fill="{t["ink2"]}" '
      f'letter-spacing="1.2">{_esc(label.upper())}</text>')
    pts_all = [(y, _value(combined[y], share)) for y in years]
    vmax = max([v for _, v in pts_all if v is not None] + [0])
    top_v, step = _nice_max(vmax)
    span = max(years[-1] - years[0], 1)

    def X(y):
        return (left + right) / 2 if years[0] == years[-1] else left + (y - years[0]) / span * (right - left)

    def Y(v):
        return bottom - v / top_v * (bottom - top - 20)

    k = 0
    while k * step <= top_v + 1e-9:  # gridlines and ticks
        v = k * step
        y = Y(v)
        a(f'<line x1="{left}" x2="{right}" y1="{y:.1f}" y2="{y:.1f}" stroke="{t["axis"] if k == 0 else t["grid"]}" stroke-width="1"/>'
          f'<text x="{left - 12}" y="{y + 5:.1f}" font-size="13" text-anchor="end" fill="{t["ink2"]}" '
          f'style="font-variant-numeric:tabular-nums">{_fmt(v, share, step)}</text>')
        k += 1
    every = max(1, math.ceil(len(years) / 14))
    for i, y in enumerate(years):  # every few years, and the last one (with room before it: not "20252026")
        if (i % every == 0 and len(years) - 1 - i >= every / 2) or y == years[-1]:
            a(f'<text x="{X(y):.1f}" y="{bottom + 26}" font-size="13" text-anchor="middle" fill="{t["ink2"]}">{y}</text>')
    for run in _runs(pts_all):
        p = [(X(y), Y(v)) for y, v in run]
        if len(p) > 1:
            path = _smooth(p)
            a(f'<path d="{path}L{p[-1][0]:.1f},{bottom}L{p[0][0]:.1f},{bottom}Z" fill="url(#wash)" class="up"/>')
            a(f'<path d="{path}" fill="none" stroke="url(#hero)" stroke-width="4" stroke-linecap="round" '
              f'stroke-linejoin="round" filter="url(#glow)" pathLength="1" class="draw"/>')
    vals = [(y, v) for y, v in pts_all if v is not None]
    if vals:
        ly, lv = vals[-1]
        py, pv = max(vals, key=lambda t_: (t_[1], t_[0]))
        a(f'<circle cx="{X(ly):.1f}" cy="{Y(lv):.1f}" r="7" fill="{h2}" stroke="{t["card"]}" stroke-width="3" class="pop"/>')
        a(f'<text x="{X(ly) + 14:.1f}" y="{Y(lv) + 5:.1f}" font-size="16" font-weight="700" fill="{t["ink"]}">{_esc(_fmt(lv, share, dec=dec))}</text>')
        if py != ly and pv > 0 and pv > lv * 1.1:
            # above the dot, or beside it when it's the first year (clear of the axis labels)
            tx, ty, anchor = (X(py) + 14, Y(pv) + 5, "start") if py == years[0] else (X(py), Y(pv) - 16, "middle")
            a(f'<circle cx="{X(py):.1f}" cy="{Y(pv):.1f}" r="6" fill="{h1}" stroke="{t["card"]}" stroke-width="3" class="pop"/>'
              f'<text x="{tx:.1f}" y="{ty:.1f}" font-size="14" font-weight="600" text-anchor="{anchor}" '
              f'fill="{t["ink"]}">peak · {_esc(_fmt(pv, share, dec=dec))}</text>')
    for y, v in vals:  # hover targets: much bigger than the line
        h, n = combined[y]
        tip = f"{y}: {_fmt(100 * h / n, True, dec=dec)} — {h:,} of {n:,} papers"
        a(f'<rect x="{X(y) - max(12, (right - left) / span / 2):.1f}" y="{top - 20}" '
          f'width="{max(24, (right - left) / span):.1f}" height="{hero_h + 20}" fill="transparent" class="hit">'
          f'<title>{_esc(tip)}</title></rect>')

    # --- small multiples: one card per venue, shared y scale
    if n_rows:
        a(f'<text x="{pad}" y="{grid_top - 18}" font-size="14" font-weight="600" fill="{t["ink2"]}" '
          f'letter-spacing="1.2">BY VENUE · SAME SCALE</text>')
        vmax_v = max([_value(c, share) or 0 for v in venues for c in per[v].values()] + [0])
        top_s, _ = _nice_max(vmax_v)
        vdec = dec
        for i, v in enumerate(venues):
            cx = pad + (i % cols) * (card_w + 16)
            cy = grid_top + (i // cols) * (card_h + 16)
            c = venue_color(v, theme)
            pts = [(y, _value(per[v][y], share)) for y in sorted(per[v])]
            vs = [(y, x) for y, x in pts if x is not None]
            last = vs[-1] if vs else None
            a(f'<g class="up" style="animation-delay:{0.15 + 0.07 * i:.2f}s">'
              f'<rect x="{cx:.1f}" y="{cy}" width="{card_w:.1f}" height="{card_h}" rx="18" fill="{t["card"]}"/>'
              f'<circle cx="{cx + 24:.1f}" cy="{cy + 28}" r="6" fill="{c}"/>'
              f'<text x="{cx + 38:.1f}" y="{cy + 33}" font-size="15" font-weight="700" fill="{t["ink"]}">{_esc(_short(v, 22))}</text>')
            if last:
                hits, total = per[v][last[0]]
                other = f"{hits:,} paper{'s' * (hits != 1)} in {last[0]}" if share else f"{_fmt(100 * hits / total, True, dec=vdec)} of {last[0]} papers"
                a(f'<text x="{cx + card_w - 20:.1f}" y="{cy + 36}" font-size="24" font-weight="800" text-anchor="end" '
                  f'fill="{t["ink"]}">{_esc(_fmt(last[1], share, dec=vdec))}</text>'
                  f'<text x="{cx + card_w - 20:.1f}" y="{cy + 56}" font-size="12" text-anchor="end" fill="{t["ink2"]}">'
                  f'{_esc(other)}</text>')
            sl, sr, st, sb = cx + 20, cx + card_w - 20, cy + 70, cy + card_h - 34
            a(f'<line x1="{sl:.1f}" x2="{sr:.1f}" y1="{sb}" y2="{sb}" stroke="{t["axis"]}" stroke-width="1"/>')

            def sx(y):
                return (sl + sr) / 2 if years[0] == years[-1] else sl + (y - years[0]) / span * (sr - sl)

            def sy(x):
                return sb - x / top_s * (sb - st)

            for run in _runs(pts):
                p = [(sx(y), sy(x)) for y, x in run]
                if len(p) > 1:
                    path = _smooth(p)
                    a(f'<path d="{path}L{p[-1][0]:.1f},{sb}L{p[0][0]:.1f},{sb}Z" fill="url(#w-{_esc(_id(v))})"/>'
                      f'<path d="{path}" fill="none" stroke="{c}" stroke-width="2.5" stroke-linecap="round" '
                      f'stroke-linejoin="round" pathLength="1" class="draw"/>')
                elif p:
                    a(f'<circle cx="{p[0][0]:.1f}" cy="{p[0][1]:.1f}" r="4" fill="{c}"/>')
            if last:
                a(f'<circle cx="{sx(last[0]):.1f}" cy="{sy(last[1]):.1f}" r="4.5" fill="{c}" stroke="{t["card"]}" stroke-width="2"/>')
            a(f'<text x="{sl:.1f}" y="{cy + card_h - 14}" font-size="11" fill="{t["ink2"]}">{years[0]}</text>'
              f'<text x="{sr:.1f}" y="{cy + card_h - 14}" font-size="11" text-anchor="end" fill="{t["ink2"]}">{years[-1]}</text>')
            for y, x in vs:
                hits, total = per[v][y]
                a(f'<rect x="{sx(y) - 10:.1f}" y="{st - 6}" width="20" height="{sb - st + 12}" fill="transparent">'
                  f'<title>{_esc(f"{v} {y}: {_fmt(100 * hits / total, True, dec=vdec)} — {hits:,} of {total:,} papers")}</title></rect>')
            a("</g>")

    # --- footer
    foot = f"{hits_all:,} matching papers · {len(rows)} venue-years · official proceedings"
    if note:
        foot += " · " + note
    a(f'<text x="{pad}" y="{H - 18}" font-size="13" fill="{t["ink2"]}">{_esc(_short(foot, 120))}</text>'
      f'<text x="{W - pad}" y="{H - 18}" font-size="13" font-weight="700" text-anchor="end" fill="{t["ink2"]}">'
      f'made with confpapers ✦</text>')
    a("</svg>")
    return "".join(o)


def _id(v: str) -> str:
    return re.sub(r"[^A-Za-z0-9_-]", "_", v)


# ---------------------------------------------------------------- files


def trend_html(rows: list[Row], query: str = "", **kw) -> str:
    """A page with the chart and, under it, the numbers as a table."""
    svg = trend_svg(rows, query, **kw)
    t = THEMES[kw.get("theme", "dark")]
    years, per, combined = _series(rows)
    venues = sorted(per, key=lambda v: (VENUES.index(v) if v in VENUES else len(VENUES), v))
    head = "".join(f"<th>{_esc(v)}</th>" for v in venues) + ("<th>all</th>" if len(venues) > 1 else "")

    def cell(c):
        return f"<td>{c[0]:,} <span>{_esc(_fmt(100 * c[0] / c[1], True))}</span></td>" if c and c[1] else "<td>–</td>"

    body = "".join(f"<tr><th>{y}</th>" + "".join(cell(per[v].get(y)) for v in venues)
                   + (cell(combined[y]) if len(venues) > 1 else "") + "</tr>" for y in years)
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{_esc(query or "papers")} · trend</title>
<style>
body{{margin:0;background:{t["page"]};color:{t["ink"]};font-family:{_FONT}}}
main{{max-width:{W}px;margin:0 auto;padding:16px}}
svg{{width:100%;height:auto;display:block;border-radius:28px}}
details{{margin:20px 4px;color:{t["ink2"]}}} summary{{cursor:pointer;font-weight:600}}
table{{border-collapse:collapse;margin-top:12px;font-variant-numeric:tabular-nums;font-size:14px}}
th,td{{padding:6px 14px;text-align:right;border-bottom:1px solid {t["grid"]}}}
td{{color:{t["ink"]}}} td span{{color:{t["ink2"]}}}
</style></head><body><main>
{svg}
<details><summary>The numbers (matching papers and share of all papers)</summary>
<table><thead><tr><th>year</th>{head}</tr></thead><tbody>{body}</tbody></table></details>
</main></body></html>
"""


def _chrome() -> str | None:
    """A Chromium-based browser that can take a headless screenshot: Chrome, Chromium, Edge or Brave."""
    for name in ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser", "chrome", "microsoft-edge",
                 "microsoft-edge-stable", "brave-browser", "brave"):
        if p := shutil.which(name):
            return p
    for p in ("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
              "/Applications/Chromium.app/Contents/MacOS/Chromium",
              "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
              "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser"):
        if os.path.exists(p):
            return p
    return None


def _png(svg: str, path: Path, scale: int = 2) -> None:
    exe = _chrome()
    if not exe:
        raise RuntimeError("saving a .png needs Chrome, Chromium, Edge or Brave installed; "
                           "save as .svg or .html instead (both open in any browser)")
    m = re.search(r'viewBox="0 0 (\d+) (\d+)"', svg)
    w, h = int(m.group(1)), int(m.group(2))
    page = f'<!DOCTYPE html><html><head><meta charset="utf-8"><style>html,body{{margin:0}}</style></head><body>{svg}</body></html>'
    with tempfile.TemporaryDirectory() as d:
        src = Path(d, "chart.html")
        src.write_text(page, encoding="utf-8")
        out = Path(d, "chart.png")
        # The last two make Chrome draw the whole page before the screenshot: once in about 20 runs without them,
        # the bottom of the chart came out blank.
        cmd = [exe, "--headless=new", "--disable-gpu", "--hide-scrollbars", "--no-first-run",
               "--no-default-browser-check", f"--user-data-dir={Path(d, 'profile')}",
               "--run-all-compositor-stages-before-draw", "--virtual-time-budget=1000",
               f"--force-device-scale-factor={scale}", f"--window-size={w},{h}",
               f"--screenshot={out}", src.as_uri()]
        try:
            subprocess.run(cmd, capture_output=True, timeout=90, check=False)
        except subprocess.TimeoutExpired:
            raise RuntimeError("the browser took too long to draw the .png; save as .svg instead") from None
        if not out.exists() or out.stat().st_size == 0:
            raise RuntimeError("the browser didn't produce a .png; save as .svg instead")
        shutil.copyfile(out, path)


def save_trend(rows: list[Row], path: str | os.PathLike, query: str = "", *, metric: str = "share",
               theme: str = "dark", title_only: bool = False, note: str = "") -> Path:
    """Write the chart; the extension picks the format: .svg (default for others), .html or .png."""
    path = Path(path).expanduser()
    ext = path.suffix.lower()
    kw = dict(metric=metric, theme=theme, title_only=title_only, note=note)
    if ext == ".png":
        _png(trend_svg(rows, query, animate=False, **kw), path)
    elif ext in (".html", ".htm"):
        path.write_text(trend_html(rows, query, **kw), encoding="utf-8")
    else:
        if ext != ".svg":
            path = path.with_suffix(path.suffix + ".svg") if ext else path.with_suffix(".svg")
        path.write_text(trend_svg(rows, query, **kw), encoding="utf-8")
    return path


def default_name(query: str, ext: str = ".svg") -> str:
    """trend-state-space-model.svg"""
    slug = re.sub(r"[^a-z0-9]+", "-", query.lower()).strip("-")[:48].strip("-") or "papers"
    return f"trend-{slug}{ext}"
