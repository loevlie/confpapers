"""The interactive part of `confpapers setup`: three short questions, then live download progress.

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
_FANCY = dict(more="…", sep="·", on="◉", off="○", cursor="❯", bar="━", rest="─", ok="✓", fail="✗", dash="–",
              rail="│", end="└", active="◆", done="◇", spin="⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏")
_PLAIN = dict(more="...", sep="-", on="(x)", off="( )", cursor=">", bar="#", rest="-", ok="ok", fail="x", dash="-",
              rail="|", end="`", active="*", done="o", spin="|/-\\")
FIELDS = [("Machine learning", ["ICML", "NeurIPS", "ICLR"]), ("Computer vision", ["CVPR", "ICCV", "ECCV"]),
          ("Language", ["EMNLP", "EMNLP-Findings"]), ("Everything", list(VENUES))]
YEAR_SPANS = [("Last 3 years", 3), ("Last 5 years", 5), ("Last 10 years", 10)]
# Papers per venue-year, for the sizes setup shows before downloading.
PAPERS = {
    "ICML": {2013: 283, 2014: 310, 2015: 270, 2016: 322, 2017: 434, 2018: 621, 2019: 773, 2020: 1084, 2021: 1183,
             2022: 1233, 2023: 1828, 2024: 2610, 2025: 3330, 2026: 6552},
    "NeurIPS": {1987: 90, 1988: 94, 1989: 101, 1990: 143, 1991: 144, 1992: 127, 1993: 158, 1994: 140, 1995: 152,
                1996: 152, 1997: 150, 1998: 151, 1999: 150, 2000: 152, 2001: 197, 2002: 207, 2003: 198, 2004: 207,
                2005: 207, 2006: 204, 2007: 217, 2008: 250, 2009: 262, 2010: 292, 2011: 306, 2012: 370, 2013: 360,
                2014: 411, 2015: 403, 2016: 569, 2017: 679, 2018: 1009, 2019: 1428, 2020: 1898, 2021: 2334,
                2022: 2834, 2023: 3540, 2024: 4493, 2025: 5857, 2026: 9094},
    "ICLR": {2013: 24, 2014: 35, 2015: 31, 2016: 80, 2017: 198, 2018: 336, 2019: 495, 2020: 687, 2021: 860, 2022: 1095,
             2023: 1584, 2024: 2260, 2025: 3703, 2026: 5351},
    "CVPR": {2013: 471, 2014: 540, 2015: 602, 2016: 643, 2017: 783, 2018: 979, 2019: 1294, 2020: 1466, 2021: 1660,
             2022: 2074, 2023: 2353, 2024: 2716, 2025: 2871, 2026: 4042},
    "ICCV": {2013: 454, 2015: 526, 2017: 621, 2019: 1075, 2021: 1612, 2023: 2156, 2025: 2701},
    "ECCV": {2018: 776, 2020: 1358, 2022: 1645, 2024: 2387, 2026: 2834},
    "EMNLP": {2007: 131, 2008: 114, 2009: 163, 2010: 125, 2011: 149, 2012: 139, 2013: 205, 2014: 226, 2015: 312,
              2016: 264, 2017: 344, 2018: 577, 2019: 725, 2020: 780, 2021: 889, 2022: 935, 2023: 1176, 2024: 1441,
              2025: 2079, 2026: 3056},
    "EMNLP-Findings": {2020: 447, 2021: 424, 2022: 548, 2023: 1059, 2024: 1003, 2025: 1405, 2026: 2478},
}


def interactive(stream=None) -> bool:
    """Whether setup can draw its picker: stdin and the stream are terminals, and TERM isn't dumb."""
    stream = stream or sys.stderr
    tty = getattr(stream, "isatty", lambda: False)()
    return sys.stdin.isatty() and tty and os.environ.get("TERM") != "dumb"


def latest_year(today: date | None = None) -> int:
    return (today or date.today()).year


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


def _estimate(pairs) -> int:
    """About how many papers these venue-years hold: the stored count of each, or the venue's latest for a newer
    year."""
    total = 0
    for v, y in pairs:
        known = PAPERS.get(v, {})
        total += known.get(y) or (known[max(known)] if known and y > max(known) else 0)
    return total


def _about(n: int) -> str:
    return f"about {n:,}" if n < 1000 else f"about {round(n, -3):,}"


class _Step:
    """One question: a list to pick from (select), a checklist (multi) or a yes/no (confirm)."""

    def __init__(self, kind: str, title: str, options=(), row: int = 0, chosen=()):
        self.kind, self.title, self.options, self.row = kind, title, list(options), row
        self.chosen = set(chosen)


def pick(store, saved: dict | None = None, keys=None, out=None, today: date | None = None, width: int | None = None):
    """Ask, in three short steps, which conferences and years to keep. Returns (venues, saved form of the years),
    or None if the user quits.

    Enter takes the highlighted answer at every step. saved: an earlier choice, {"venues": [...], "years": "2024-"},
    to start from. keys: key names to use instead of the keyboard (for tests)."""
    out = out or sys.stderr
    g, st = _glyphs(out), _Style(use_color("auto", out))
    have, saved, last = store.synced(), saved or {}, latest_year(today)
    screen = _Screen(out, width)

    fields = [(label, list(vs)) for label, vs in FIELDS]
    if saved.get("venues") and saved["venues"] not in [vs for _, vs in fields]:
        fields.insert(0, ("As before", list(saved["venues"])))
    field_row = next((i for i, (_, vs) in enumerate(fields) if vs == saved.get("venues")), 0)
    spans = [(label, f"{last - n + 1}-") for label, n in YEAR_SPANS] + [("All years", "all")]
    if saved.get("years") and saved["years"] not in [spec for _, spec in spans]:
        spans.insert(0, ("As before", saved["years"]))
    years_row = next((i for i, (_, spec) in enumerate(spans) if spec == saved.get("years")), 0)

    field = _Step("select", "What do you work on?", fields + [("Choose conferences", None)], field_row)
    custom = _Step("multi", "Which conferences?", [(v, [v]) for v in VENUES], 0,
                   saved.get("venues") or DEFAULT_VENUES)
    years = _Step("select", "Which years?", spans, years_row)
    confirm = _Step("confirm", "")
    done: list[tuple[str, str]] = []  # (question, answer) of the steps answered
    step, note = field, ""

    def venues() -> list[str]:
        vs = field.options[field.row][1]
        return [v for v in VENUES if v in custom.chosen] if vs is None else vs

    def todo(spec: str) -> list[tuple[str, int]]:
        return [p for p in venue_years(venues(), resolve_years(spec, last)) if p not in have]

    def rail(text: str = "") -> str:
        return "  " + st(g["rail"], 2) + ("  " + text if text else "")

    def option_lines() -> list[str]:
        rows = []
        if step.kind == "select" and step is field:
            w = max(len(label) for label, _ in step.options) + 3
            for i, (label, vs) in enumerate(step.options):
                here = i == step.row
                detail = "pick any combination" if vs is None else ("all 8 conferences" if vs == list(VENUES)
                                                                     else ", ".join(vs))
                rows.append(rail(f"{st(g['cursor'], 36) if here else ' '} "
                                 f"{st(f'{label:<{w}}', *((1, 36) if here else ()))}{st(detail, 2)}"))
        elif step.kind == "select":
            for i, (label, spec) in enumerate(step.options):
                here = i == step.row
                span = years_label(spec, last, g["dash"]) if spec != "all" else \
                    f"{min(FIRST_YEAR[v] for v in venues())}{g['dash']}{last}"
                n = todo(spec)
                size = (f"{_about(_estimate(n))} papers" if n else "already stored")
                rows.append(rail(f"{st(g['cursor'], 36) if here else ' '} "
                                 f"{st(f'{label:<15}', *((1, 36) if here else ()))}"
                                 f"{st(f'{span:<12}', 2)}{st(size, 2)}"))
        elif step.kind == "multi":
            for i, (v, _) in enumerate(step.options):
                here, on = i == step.row, v in step.chosen
                mark = st(g["on"], 1, f"38;5;{venue_color(v)}") if on else st(g["off"], 2)
                rows.append(rail(f"{st(g['cursor'], 36) if here else ' '} {mark}  {st.badge(v, 16, on)}  "
                                 f"{st(NAMES[v], *(() if on or here else (2,)))}"))
        return rows

    def lines(final: bool = False) -> list[str]:
        out_lines = ["", "  " + st("confpapers setup", 1), ""]
        for question, answer in done:
            out_lines += ["  " + st(g["done"], 32) + "  " + st(question, 2), rail(answer), rail()]
        if final:
            return out_lines[:-1]
        if step.kind == "confirm":
            n = todo(years.options[years.row][1])
            question = (f"Download {_about(_estimate(n))} papers from {len(n)} venue-year{'s' * (len(n) != 1)}?")
            out_lines.append("  " + st(g["active"], 36) + "  " + question + "  " + st("(Y/n)", 2))
            out_lines.append(rail(st("Progress is saved as it goes, so you can stop with Ctrl-C and resume.", 2)))
        else:
            hint = "  " + st("space to select, enter to continue", 2) if step.kind == "multi" else ""
            out_lines.append("  " + st(g["active"], 36) + "  " + step.title + hint)
            out_lines += option_lines()
        if note:
            out_lines.append(rail(st(note, 33)))
        legend = {"select": "↑↓ move   enter select", "multi": "↑↓ move   space select   a all   enter continue",
                  "confirm": "enter yes   n no"}[step.kind]
        legend += "   esc back" if trail else "   esc quit"
        if g is _PLAIN:
            legend = legend.replace("↑↓", "up/down")
        out_lines.append("  " + st(g["end"], 2) + "  " + st(legend, 2))
        return out_lines

    trail: list[_Step] = []  # the steps answered, to go back to with esc

    def answer(question: str, text: str) -> None:
        done.append((question, text))
        trail.append(step)

    ctx = _Keys() if keys is None else contextlib.nullcontext(iter(keys))
    _start(out)
    try:
        screen.draw(lines())
        with ctx as stream:
            for key in stream:
                note = ""
                if key in ("q", "\x03"):
                    screen.draw(lines(final=True) + ["  " + st("Nothing downloaded.", 2)])
                    return None
                if key == "esc" or (step is confirm and key in ("n", "N")):
                    if not trail:
                        screen.draw(lines(final=True) + ["  " + st("Nothing downloaded.", 2)])
                        return None
                    done.pop()
                    step = trail.pop()
                    screen.draw(lines())
                    continue
                if step.kind in ("select", "multi") and key in ("up", "k"):
                    step.row = (step.row - 1) % len(step.options)
                elif step.kind in ("select", "multi") and key in ("down", "j"):
                    step.row = (step.row + 1) % len(step.options)
                elif step.kind == "select" and key.isdigit() and 1 <= int(key) <= len(step.options):
                    step.row = int(key) - 1
                    key = "enter"
                elif step.kind == "multi" and key in ("space", "x"):
                    step.chosen ^= {step.options[step.row][0]}
                elif step.kind == "multi" and key == "a":
                    step.chosen = set() if len(step.chosen) == len(VENUES) else set(VENUES)
                elif step.kind == "multi" and key in ("left", "right"):
                    note = "Use space to select a conference, enter to continue."
                if key == "enter" or (step is confirm and key in ("y", "Y")):
                    if step is field:
                        label, vs = field.options[field.row]
                        if vs is None:
                            step = custom
                        else:
                            answer("What do you work on?", f"{label}  {st(', '.join(vs), 2)}")
                            step = years
                    elif step is custom:
                        if not custom.chosen:  # enter with nothing ticked takes the highlighted one
                            custom.chosen = {custom.options[custom.row][0]}
                        answer("Which conferences?", ", ".join(venues()))
                        step = years
                    elif step is years:
                        label, spec = years.options[years.row]
                        answer("Which years?", years_label(spec, last, g["dash"]) if spec != "all" else "All years")
                        if not todo(spec):
                            screen.draw(lines(final=True) + ["  " + st(g["ok"], 32) + " Everything you chose is "
                                                             "already stored."])
                            return venues(), spec
                        step = confirm
                    elif step is confirm:
                        screen.draw(lines(final=True))
                        return venues(), years.options[years.row][1]
                screen.draw(lines())
        return None
    finally:
        _end(out)


def ask(store, saved: dict | None = None, read=input, out=None, today: date | None = None):
    """pick() as numbered questions, for terminals that can't draw it. Returns (venues, saved form) or None."""
    from .sources import venue_name
    out = out or sys.stderr
    saved, last, have = saved or {}, latest_year(today), store.synced()

    def choose(question: str, options: list[str], default: int = 1) -> int:
        print(question, file=out)
        for i, text in enumerate(options, 1):
            print(f"  {i}) {text}", file=out)
        while True:
            text = read(f"Number [{default}]: ").strip()
            if not text:
                return default - 1
            if text.isdigit() and 1 <= int(text) <= len(options):
                return int(text) - 1
            print(f"Type a number from 1 to {len(options)}.", file=out)

    fields = [(label, vs) for label, vs in FIELDS]
    i = choose("What do you work on?", [f"{label:<18} {', '.join(vs)}" for label, vs in fields] +
               ["Choose conferences"])
    if i < len(fields):
        venues = fields[i][1]
    else:
        default = saved.get("venues") or DEFAULT_VENUES
        while True:
            text = read(f"Conferences, separated by spaces ({', '.join(VENUES)}) [{' '.join(default)}]: ").strip()
            try:
                venues = list(dict.fromkeys(venue_name(v) for v in text.replace(",", " ").split())) or default
                break
            except ValueError as e:
                print(e, file=out)
    spans = [(label, f"{last - n + 1}-") for label, n in YEAR_SPANS] + [("All years", "all")]
    sizes = [_estimate([p for p in venue_years(venues, resolve_years(spec, last)) if p not in have])
             for _, spec in spans]
    j = choose("Which years?", [f"{label:<14} {years_label(spec, last):<10} "
                                f"{f'{_about(n)} papers' if n else 'already stored'}"
                                for (label, spec), n in zip(spans, sizes)])
    spec = spans[j][1]
    if sizes[j] and read(f"Download {_about(sizes[j])} papers? [Y/n]: ").strip().lower() in ("n", "no"):
        return None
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
    for e in group_failures(errors, g["dash"]):
        text = textwrap.fill(e, max(40, screen.cols - 6), subsequent_indent="    ")
        out.write("  " + st(g["fail"], 31) + " " + text + "\n")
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


def group_failures(errors: list[str], dash: str = "-") -> list[str]:
    """One line per cause: "CVPR 2013: refused" and "CVPR 2014: refused" become "CVPR 2013-2014: refused"."""
    causes: dict[str, dict[str, list[int]]] = {}
    for e in errors:
        m = re.match(r"(\S+) (\d{4}): (.*)", e, re.S)
        if not m:
            causes.setdefault(e, {})
            continue
        causes.setdefault(m[3], {}).setdefault(m[1], []).append(int(m[2]))
    out = []
    for cause, venues in causes.items():
        if not venues:
            out.append(cause)
            continue
        named = []
        for v in sorted(venues, key=lambda v: VENUES.index(v) if v in VENUES else len(VENUES)):
            ys = sorted(venues[v])
            span = f"{ys[0]}" if len(ys) == 1 else f"{ys[0]}{dash}{ys[-1]}" if len(ys) > 2 else f"{ys[0]}, {ys[1]}"
            named.append(f"{v} {span}")
        out.append(f"{', '.join(named)}: {cause}")
    return out


def _elapsed(s: float) -> str:
    s = int(s)
    return f"{s // 60}m {s % 60:02d}s" if s >= 60 else f"{s}s"
