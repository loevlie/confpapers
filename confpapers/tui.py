"""The interactive part of `confpapers setup`: a conference and year picker, and live download progress.

Standard library only. Keys are read in cbreak mode on Unix and with msvcrt on Windows. Everything is drawn on
stderr, so stdout stays free for the output of the command that started setup.
"""
from __future__ import annotations

import contextlib
import logging
import os
import re
import shutil
import sys
import textwrap
import threading
import time
import warnings
from datetime import date

from .display import use_color, venue_color
from .sources import FIRST_YEAR, VENUES, NotAvailable, check_year

NAMES = {
    "ICML": "International Conference on Machine Learning",
    "NeurIPS": "Neural Information Processing Systems",
    "ICLR": "International Conference on Learning Representations",
    "CVPR": "Computer Vision and Pattern Recognition",
    "ICCV": "International Conference on Computer Vision",
    "ECCV": "European Conference on Computer Vision",
    "EMNLP": "Empirical Methods in Natural Language Processing",
    "EMNLP-Findings": "Findings of EMNLP",
}
DEFAULT_VENUES = ["ICML", "NeurIPS", "ICLR"]
_FANCY = dict(more="…", sep="·", on="◉", off="○", cursor="❯", left="◂", right="▸", bar="━", rest="─", ok="✓", fail="✗", dash="–",
              spin="⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏", keys="↑↓ move   space select   a all   ←→ years   enter download   q quit")
_PLAIN = dict(more="...", sep="-", on="(x)", off="( )", cursor=">", left="<", right=">", bar="#", rest="-", ok="ok", fail="x", dash="-",
              spin="|/-\\", keys="up/down move   space select   a all   left/right years   enter download   q quit")


def interactive(stream=None) -> bool:
    """Whether setup can draw its picker: stdin and the stream are terminals, and TERM isn't dumb."""
    stream = stream or sys.stderr
    tty = getattr(stream, "isatty", lambda: False)()
    return sys.stdin.isatty() and tty and os.environ.get("TERM") != "dumb"


def latest_year(today: date | None = None) -> int:
    return (today or date.today()).year


def year_choices(today: date | None = None) -> list[tuple[str, str]]:
    """(label, saved form) for each preset on the Years row. "2024-" means 2024 to the latest year."""
    last, d = latest_year(today), _FANCY["dash"]
    return [(f"{last}", f"{last}-"),
            (f"{last - 2}{d}{last}  last 3 years", f"{last - 2}-"),
            (f"{last - 4}{d}{last}  last 5 years", f"{last - 4}-"),
            (f"{last - 9}{d}{last}  last 10 years", f"{last - 9}-"),
            ("All years", "all")]


def resolve_years(spec: str, last: int) -> list[int]:
    """The years a saved form names, up to last: "all", "2024-", or anything text.parse_years reads."""
    from .text import parse_years
    if spec == "all":
        return list(range(min(FIRST_YEAR.values()), last + 1))
    if spec.endswith("-"):
        return list(range(int(spec[:-1]), last + 1))
    return parse_years(spec)


def years_label(spec: str, last: int, dash: str = "-") -> str:
    if spec == "all":
        return "all years"
    if spec.endswith("-"):
        start = int(spec[:-1])
        return str(start) if start >= last else f"{start}{dash}{last}"
    return spec


def years_spec(years: list[int], last: int) -> str:
    """The saved form of a list of years: "2024-" if it runs to the latest year, else ranges like "2019,2022-2024"."""
    if years and years == list(range(years[0], last + 1)):
        return f"{years[0]}-"
    runs, out = [], []
    for y in years:
        if runs and y == runs[-1][1] + 1:
            runs[-1][1] = y
        else:
            runs.append([y, y])
    for a, b in runs:
        out.append(str(a) if a == b else f"{a}-{b}")
    return ",".join(out)


def venue_years(venues, years) -> list[tuple[str, int]]:
    """The (venue, year) pairs that can exist: no ICCV in even years, nothing before a venue's coverage."""
    out = []
    for v in venues:
        for y in years:
            try:
                check_year(v, y)
            except NotAvailable:
                continue
            out.append((v, y))
    return out


class _Style:
    def __init__(self, on: bool):
        self.on = on

    def __call__(self, text: str, *codes) -> str:
        if not (self.on and codes and text):
            return text
        return f"\x1b[{';'.join(map(str, codes))}m{text}\x1b[0m"

    def badge(self, venue: str, width: int, active: bool = True) -> str:
        text = f" {venue:<{width - 2}} "
        return self(text, 1, 97, f"48;5;{venue_color(venue)}") if active else self(text, 2)


_ESCAPE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")


class _Screen:
    """Redraws a block of lines in place. Counts the rows a line takes when it wraps, so the block is always
    redrawn from its first row."""

    def __init__(self, out, cols: int | None = None):
        self.out, self.rows = out, 0
        self.cols = cols or shutil.get_terminal_size((100, 24)).columns

    def draw(self, lines: list[str]) -> None:
        up = f"\x1b[{self.rows}F" if self.rows else ""
        self.out.write(up + "\x1b[J" + "\n".join(lines) + "\n")
        self.out.flush()
        self.rows = sum(max(1, -(-len(_ESCAPE.sub("", line)) // self.cols)) for line in lines)


class _Keys:
    """Key presses from the terminal as names: up, down, left, right, enter, space, esc, or the character typed."""
    _NAMED = {"\r": "enter", "\n": "enter", " ": "space", "\x1b": "esc"}

    def __enter__(self):
        if os.name == "nt":
            import msvcrt
            self._msvcrt = msvcrt
        else:
            import termios
            import tty
            self._fd = sys.stdin.fileno()
            self._old = termios.tcgetattr(self._fd)
            tty.setcbreak(self._fd)  # keys arrive one at a time; Ctrl-C still interrupts
        return self

    def __exit__(self, *exc) -> None:
        if os.name != "nt":
            import termios
            termios.tcsetattr(self._fd, termios.TCSADRAIN, self._old)

    def __iter__(self):
        while True:
            yield self.read()

    def read(self) -> str:
        if os.name == "nt":
            ch = self._msvcrt.getwch()
            if ch in ("\x00", "\xe0"):  # an arrow key: a prefix, then its code
                return {"H": "up", "P": "down", "K": "left", "M": "right"}.get(self._msvcrt.getwch(), "")
            if ch == "\x03":
                raise KeyboardInterrupt
            return self._NAMED.get(ch, ch)
        data = os.read(self._fd, 16).decode(errors="ignore")
        if data[:2] in ("\x1b[", "\x1bO"):
            return {"A": "up", "B": "down", "C": "right", "D": "left"}.get(data[2:3], "")
        return self._NAMED.get(data[:1], data[:1])


def _glyphs(out) -> dict:
    try:
        "".join(_FANCY.values()).encode(getattr(out, "encoding", None) or "ascii")
    except (UnicodeEncodeError, LookupError):
        return _PLAIN
    return _FANCY


def _start(out) -> None:
    if os.name == "nt":
        os.system("")  # turns on escape-code handling in the classic Windows console
    out.write("\x1b[?25l")  # hide the cursor while drawing


def _end(out) -> None:
    out.write("\x1b[?25h")
    out.flush()


def pick(store, saved: dict | None = None, keys=None, out=None, today: date | None = None, width: int | None = None):
    """Let the user choose conferences and years. Returns (venues, saved form of the years), or None if they quit.

    saved: an earlier choice, {"venues": [...], "years": "2024-"}, to start from. keys: key names to use instead
    of the keyboard (for tests)."""
    out = out or sys.stderr
    g, st = _glyphs(out), _Style(use_color("auto", out))
    have = store.synced()
    saved = saved or {}
    chosen = [v for v in VENUES if v in (saved.get("venues") or {v for v, _ in have} or DEFAULT_VENUES)]
    chosen = set(chosen or DEFAULT_VENUES)
    presets = [(label.replace(_FANCY["dash"], g["dash"]), spec) for label, spec in year_choices(today)]
    specs = [spec for _, spec in presets]
    yi = specs.index(saved["years"]) if saved.get("years") in specs else 1
    row, note, last = 0, "", latest_year(today)
    cols = width or min(shutil.get_terminal_size((100, 24)).columns, 110)
    screen = _Screen(out, width)

    def lines(done: bool = False) -> list[str]:
        label, spec = presets[yi]
        if done:
            names = ", ".join(v for v in VENUES if v in chosen)
            return ["", "  " + st("confpapers setup", 1),
                    "  " + st(g["ok"], 32, 1) + f" {names}  {st(years_label(spec, last, g['dash']), 1)}"]
        years = resolve_years(spec, last)
        pairs = venue_years([v for v in VENUES if v in chosen], years)
        new = [p for p in pairs if p not in have]
        out_lines = ["", "  " + st("confpapers setup", 1),
                     "  " + st("Choose what to keep on this computer. Searches then run offline.", 2), ""]
        name_w = cols - 2 - 2 - len(g["off"]) - 2 - 16 - 2 - 2 - 9 - 12
        for i, v in enumerate(VENUES):
            on, here = v in chosen, i == row
            cursor = st(g["cursor"], 1) if here else " "
            mark = st(g["on"], 1, f"38;5;{venue_color(v)}") if on else st(g["off"], 2)
            span = f"{FIRST_YEAR[v]}{g['dash']}{last if v != 'ICCV' else last - (last % 2 == 0)}"
            stored = sum(1 for (sv, _) in have if sv == v)
            line = f"  {cursor} {mark}  {st.badge(v, 16, on)}"
            if name_w >= 12:
                name = NAMES[v] if len(NAMES[v]) <= name_w else NAMES[v][:name_w - len(g["more"])] + g["more"]
                line += "  " + st(f"{name:<{name_w}}", *(() if on or here else (2,)))
            line += "  " + st(f"{span:<9}", 2)
            if stored:
                line += "  " + st(f"{stored} stored", 2)
            out_lines.append(line)
        span, _, hint = label.partition("  ")
        shown = st(span, 1) + (st("  " + hint, 2) if hint else "")
        out_lines += ["", f"  Years   {st(g['left'], 2)} {shown} {st(g['right'], 2)}", ""]
        n = len(chosen)
        sep = f"  {g['sep']}  "
        summary = f"{n} conference{'s' * (n != 1)}{sep}{len(new)} venue-year{'s' * (len(new) != 1)} to download"
        if len(pairs) > len(new):
            summary += f"{sep}{len(pairs) - len(new)} already stored"
        out_lines.append("  " + summary)
        out_lines.append("  " + (st(note, 31) if note else ""))
        out_lines.append("  " + st(g["keys"], 2))
        return out_lines

    ctx = _Keys() if keys is None else contextlib.nullcontext(iter(keys))
    _start(out)
    try:
        screen.draw(lines())
        with ctx as stream:
            for key in stream:
                note = ""
                if key in ("up", "k"):
                    row = (row - 1) % len(VENUES)
                elif key in ("down", "j"):
                    row = (row + 1) % len(VENUES)
                elif key in ("space", "x"):
                    chosen ^= {VENUES[row]}
                elif key == "a":
                    chosen = set() if len(chosen) == len(VENUES) else set(VENUES)
                elif key in ("left", "h"):
                    yi = max(0, yi - 1)
                elif key in ("right", "l"):
                    yi = min(len(presets) - 1, yi + 1)
                elif key == "enter":
                    if chosen:
                        screen.draw(lines(done=True))
                        return [v for v in VENUES if v in chosen], presets[yi][1]
                    note = "Select at least one conference with space."
                elif key in ("q", "esc"):
                    screen.draw(["", "  " + st("confpapers setup", 1), "  Nothing downloaded."])
                    return None
                screen.draw(lines())
        return None
    finally:
        _end(out)


def ask(store, saved: dict | None = None, read=input, out=None, today: date | None = None):
    """pick() as plain questions, for terminals that can't draw it. Returns (venues, saved form) or None."""
    from .sources import venue_name
    out = out or sys.stderr
    saved = saved or {}
    last = latest_year(today)
    default_v = saved.get("venues") or sorted({v for v, _ in store.synced()}, key=VENUES.index) or DEFAULT_VENUES
    print(f"Conferences: {', '.join(VENUES)}", file=out)
    while True:
        text = read(f"Which ones? (names, or all) [{' '.join(default_v)}]: ").strip()
        try:
            venues = (list(VENUES) if text.lower() == "all" else
                      list(dict.fromkeys(venue_name(v) for v in text.replace(",", " ").split())) or default_v)
            break
        except ValueError as e:
            print(e, file=out)
    default_y = saved.get("years") or f"{last - 2}-"
    while True:
        text = read(f"Which years? (2024, 2020-{last}, or all) [{years_label(default_y, last)}]: ").strip()
        spec = text.lower() or default_y
        try:
            if spec != "all" and not spec.endswith("-"):
                years = resolve_years(spec, last)
                if not years:
                    raise ValueError("no years")
                spec = f"{years[0]}-" if years == list(range(years[0], last + 1)) else spec
            resolve_years(spec, last)
            break
        except ValueError as e:
            print(e, file=out)
    return venues, spec


def download(store, venues, years, out=None, tips: bool = True) -> int:
    """Download the venue-years not yet stored, with a progress bar per venue. Returns the number that failed."""
    out = out or sys.stderr
    g, st = _glyphs(out), _Style(use_color("auto", out))
    todo = store.missing(venues, years)
    if not todo:
        out.write("  " + st(g["ok"], 32, 1) + " Everything you chose is already stored.\n")
        return 0
    order = [v for v in VENUES if any(tv == v for tv, _ in todo)]
    rows = {v: dict(total=sum(tv == v for tv, _ in todo), done=0, papers=0, failed=[], empty=0) for v in order}
    lock, stop, start = threading.Lock(), threading.Event(), time.monotonic()
    screen = _Screen(out)
    bar_w = max(8, min(24, screen.cols - 70))
    head = (f"  Downloading {len(todo)} venue-year{'s' * (len(todo) != 1)}   " +
            st("progress is saved, so Ctrl-C is safe", 2))

    def frame(final: bool = False) -> list[str]:
        tick = int((time.monotonic() - start) * 10)
        out_lines = ["", head, ""]
        with lock:
            for v in order:
                r = rows[v]
                filled = round(bar_w * r["done"] / r["total"])
                bar = st(g["bar"] * filled, f"38;5;{venue_color(v)}") + st(g["rest"] * (bar_w - filled), 2)
                if r["done"] < r["total"]:
                    status = st(g["spin"][tick % len(g["spin"])], 36) if not final else st("stopped", 33)
                elif r["failed"]:
                    status = st(f"{g['fail']} {len(r['failed'])} failed", 31)
                else:
                    status = st(g["ok"], 32, 1)
                    if r["empty"]:
                        status += " " + st(f"{r['empty']} not online yet", 2)
                count = f"{r['papers']:>7,} papers"
                out_lines.append(f"  {st.badge(v, 16)}  {bar}  {r['done']:>2}/{r['total']:<2}  {count}  {status}")
        if not final:
            out_lines += ["", "  " + st(_elapsed(time.monotonic() - start), 2)]
        return out_lines

    def done(v, y, n) -> None:
        with lock:
            r = rows.get(v)
            if r is None:
                return
            r["done"] += 1
            if n is None:
                r["failed"].append(y)
            elif n == 0:
                r["empty"] += 1
            else:
                r["papers"] += n

    errors: list[str] = []

    def log(msg: str) -> None:
        if msg.startswith("  failed: "):
            errors.append(msg[len("  failed: "):])

    def draw_loop() -> None:
        while not stop.wait(0.08):
            screen.draw(frame())

    class Held(logging.Handler):  # e.g. urllib3's retry notes, which would otherwise print mid-frame
        def emit(self, record):
            notes.append(record.getMessage())

    notes: list[str] = []
    held, root = Held(logging.WARNING), logging.getLogger()
    _start(out)
    painter = threading.Thread(target=draw_loop, daemon=True)
    painter.start()
    interrupted = False
    root.addHandler(held)
    try:
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            try:
                store.ensure(venues, years, log=log, done=done)
            except KeyboardInterrupt:
                interrupted = True
            except Exception:  # logged through log(); the rest were saved
                pass
        notes += [str(w.message) for w in caught]
    finally:
        root.removeHandler(held)
        stop.set()
        painter.join()
        screen.draw(frame(final=True))
        _end(out)
    papers = sum(r["papers"] for r in rows.values())
    took = _elapsed(time.monotonic() - start)
    if interrupted:
        out.write("\n  Stopped. What finished is saved; run confpapers sync to download the rest.\n")
        raise SystemExit(130)
    out.write("\n  " + st(g["ok"], 32, 1) + f" Stored {papers:,} papers in {took}.\n")
    for e in errors:
        out.write("  " + st(g["fail"], 31) + f" {e}\n")
    if errors:
        out.write("  Run confpapers sync later to retry.\n")
    for note in list(dict.fromkeys(notes))[:5]:
        text = textwrap.fill(f"note: {note}", max(40, screen.cols - 4), subsequent_indent="      ")
        out.write(textwrap.indent(st(text, 2) if "\n" not in text else
                                  "\n".join(st(t, 2) for t in text.splitlines()), "  ") + "\n")
    if tips:
        out.write("\n  " + st("Try", 2) + '   confpapers search "your topic"\n'
                  "        confpapers serve\n")
    out.flush()
    return len(errors)


def _elapsed(s: float) -> str:
    s = int(s)
    return f"{s // 60}m {s % 60:02d}s" if s >= 60 else f"{s}s"
