"""Presenting papers: links, terminal output, HTML, and a list type that renders as a table in Jupyter.

Nothing here touches the network or the store. Every function takes Paper objects (or anything with the same
attributes) and returns text; optional fields (presentation, doi, citations) are read with getattr.

    paper_links(p)          [(label, url)]: paper page, PDF, OpenReview, arXiv, DOI, code found in the
                            abstract, and title searches on Google Scholar, Semantic Scholar and arXiv
    render(ps, ...)         terminal text: cards (default), compact (one line each) or full
    show(ps, ...)           render to stdout, with color and clickable links when the terminal has them
    as_html(ps)             one self-contained HTML page (light and dark), safe for untrusted text
    Results(ps)             a list that shows itself as a table in Jupyter and can save/export itself
"""
from __future__ import annotations

import html
import os
import re
import shutil
import sys
import zlib
from urllib.parse import quote, quote_plus

from .text import name_matches, name_tokens, split_query, squash

# ---------------------------------------------------------------- cleaning

# C0 and C1 control characters and DEL could move the cursor or rewrite a terminal (ESC, BEL, CSI ...); bidi
# embeddings, overrides and isolates can disguise text; lone surrogates can't be written out at all.
_UNSAFE = r"\x00-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069\ud800-\udfff"
_CONTROL = re.compile(f"[{_UNSAFE}]")


def clean(s) -> str:
    """Text that is safe to print: no control characters, single spaces."""
    s = str(s or "")
    if s.isprintable() and "  " not in s:  # fast path: isprintable() is False for any control or format char
        return s.strip()
    return squash(_CONTROL.sub(" ", s))


_HTTP = re.compile(r"https?://[^\s<>\"'`\\^{}|]+", re.I)


def safe_url(url) -> str:
    """Return url if it is a plain http(s) URL, else ''.

    This keeps javascript: and data: URLs out of links, and rejects any URL with a non-printable character
    (control, bidi, zero-width), so the result is safe to print.
    """
    url = str(url or "").strip()
    return url if url.isprintable() and _HTTP.fullmatch(url) else ""


# ---------------------------------------------------------------- links

_ARXIV = re.compile(r"arxiv\.org/(?:abs|pdf)/((?:\d{4}\.\d{4,5}|[a-z][a-z.-]*/\d{7})(?:v\d+)?)", re.I)
_ARXIV_DOI = re.compile(r"10\.48550/arxiv\.(\d{4}\.\d{4,5}(?:v\d+)?)", re.I)
_OPENREVIEW = re.compile(r"openreview\.net/(?:forum|pdf|attachment)\?(?:[^#\s]*&)?id=([\w-]+)", re.I)
_DOI = re.compile(r"(?:https?://(?:dx\.)?doi\.org/|doi:\s*)?(10\.\d+(?:\.\d+)*/\S+)", re.I)
_OPENALEX = re.compile(r"W\d+")
# URLs in abstracts: anything with a scheme, plus bare github.com/... style code links.
_IN_TEXT = re.compile(r"(?:https?://|(?<![\w@./-])(?=(?:www\.)?(?:github\.com|gitlab\.com|huggingface\.co|"
                      r"bitbucket\.org)/))[^\s<>\"'`{}|\\^\[\]]+", re.I)
_HOST = re.compile(r"(?:https?://)?((?:[\w-]+\.)+[a-z]{2,})(?::\d+)?(/|\Z)", re.I)
_CODE_HOSTS = {"github.com", "gitlab.com", "bitbucket.org", "gitee.com", "codeberg.org", "git.io",
               "anonymous.4open.science"}
_VIDEO_HOSTS = {"youtu.be", "youtube.com", "vimeo.com", "bilibili.com"}


def _text_links(text: str) -> list[tuple[str, str]]:
    """(label, url) for each URL written in a piece of text, trailing punctuation removed."""
    out = []
    text = text or ""
    if not text.isprintable():  # a URL ends at any control, bidi or zero-width character
        text = "".join(c if c.isprintable() else " " for c in text)
    # split, because PDF extraction sometimes glues two URLs together
    found = [u for m in _IN_TEXT.finditer(text) for u in re.split(r"(?<=.)(?=https?://)", m.group(0))]
    for url in found:
        while url and url[-1] in ".,;:!?*'\"" or (url.endswith(")") and url.count("(") < url.count(")")):
            url = url[:-1]
        host = _HOST.match(url)
        if not host:  # "https://github. com/x" and other text that only looks like a URL
            continue
        if not url.lower().startswith(("http://", "https://")):
            url = "https://" + url
        name, path = host[1].lower().removeprefix("www."), url[host.end(1):].split("/")
        if name in _CODE_HOSTS | {"huggingface.co", "hf.co"} and not "".join(path).strip():
            continue  # a bare https://github.com/ says nothing
        if name in _CODE_HOSTS:
            label = "Code"
        elif name in ("huggingface.co", "hf.co"):
            kind = path[1] if len(path) > 2 else ""
            label = {"datasets": "Dataset", "spaces": "Demo"}.get(kind, "Hugging Face")
        elif name.endswith((".github.io", ".gitlab.io")):
            label = "Project page"
        elif name in _VIDEO_HOSTS or name.endswith(".youtube.com"):
            label = "Video"
        else:
            label = "Link"
        out.append((label, url))
    return out


def _search_title(title: str) -> str:
    return squash(re.sub(r"[\\${}^_]", " ", clean(title)))


def _links(p, search: bool = True) -> list[tuple[str, str, str]]:
    """(label, url, kind) with kind one of page, pdf, id, text (found in the abstract), search."""
    out: list[tuple[str, str, str]] = []
    seen: set[str] = set()

    def add(label: str, url: str, kind: str) -> None:
        url = safe_url(url)
        key = re.sub(r"^https?://(www\.)?", "", url.lower()).rstrip("/")
        if url and key not in seen:
            seen.add(key)
            out.append((label, url, kind))

    url, pdf, page = safe_url(p.url), safe_url(p.pdf), safe_url(getattr(p, "page", ""))
    fields = " ".join((url, pdf, page))
    forum, arxiv = _OPENREVIEW.search(fields), _ARXIV.search(fields)
    doi = _DOI.fullmatch(clean(getattr(p, "doi", "")))  # a DOI with control characters in it doesn't match
    if not arxiv and doi:
        arxiv = _ARXIV_DOI.fullmatch(doi[1])
    if url:
        label = ("OpenReview" if _OPENREVIEW.search(url) else "arXiv" if _ARXIV.search(url) else
                 "DOI" if "doi.org/" in url.lower() else "OpenAlex" if "openalex.org/" in url.lower() else "Paper")
        add(label, url, "page")
    add("PDF", pdf, "pdf")
    if forum:
        add("OpenReview", f"https://openreview.net/forum?id={forum[1]}", "id")
    if arxiv:
        add("arXiv", f"https://arxiv.org/abs/{arxiv[1]}", "id")
    if doi:
        add("DOI", "https://doi.org/" + quote(doi[1], safe="/:;()._-~"), "id")
    if page:
        add("Conference page", page, "page")  # the schedule's page: poster, video, slides
    if getattr(p, "source", "") == "openalex" and _OPENALEX.fullmatch(str(getattr(p, "id", ""))):
        add("OpenAlex", f"https://openalex.org/{p.id}", "id")
    for label, link in _text_links(getattr(p, "abstract", "")):
        add(label, link, "text")
    title = _search_title(p.title)
    if search and title:
        add("Google Scholar", "https://scholar.google.com/scholar?q=" + quote_plus(title), "search")
        add("Semantic Scholar", "https://www.semanticscholar.org/search?q=" + quote(title, safe=""), "search")
        if not arxiv:
            add("arXiv search", f"https://arxiv.org/search/?query={quote_plus(title)}&searchtype=title", "search")
    return out


def paper_links(p, search: bool = True) -> list[tuple[str, str]]:
    """Every useful link for a paper, as (label, url), most direct first.

    From its fields: the paper page, PDF, OpenReview forum, arXiv abstract, DOI, the conference's own page
    and the OpenAlex record. From its abstract: code (GitHub, GitLab, ...), Hugging Face, project pages,
    videos and other URLs the authors wrote there. With search=True, also title searches on Google Scholar,
    Semantic Scholar and (when no arXiv link is known) arXiv. Only http(s) links; nothing is guessed.
    """
    return [(label, url) for label, url, _ in _links(p, search)]


def records(papers) -> list[dict]:
    """Papers as the JSON exports write them (export.record): export's fields, then doi, cite_key, code and
    has_abstract."""
    from .export import _fields, _safe, record
    ps = _safe(list(papers))
    fields = _fields(ps)
    return [record(p, fields) for p in ps]


def records_json(papers, lines: bool = False) -> str:
    """export.as_json, or export.as_jsonl (one record per line) with lines=True."""
    from .export import as_json, as_jsonl
    return (as_jsonl if lines else as_json)(list(papers))


# ---------------------------------------------------------------- shared formatting

# Badge colors as xterm-256 indexes, with the same color in hex for HTML; white text reads on all of them.
# plot.venue_color has its own palette: a terminal has only 256 fixed colors, while chart colors are tuned for
# the chart's cards.
_XTERM = {25: "#005faf", 91: "#8700af", 30: "#008787", 124: "#af0000", 130: "#af5f00", 28: "#008700",
          162: "#d70087", 96: "#875f87", 24: "#005f87", 58: "#5f5f00", 60: "#5f5f87", 66: "#5f8787",
          95: "#875f5f", 101: "#87875f", 239: "#4e4e4e", 23: "#005f5f"}
_VENUE_COLOR = {"ICML": 25, "NeurIPS": 91, "ICLR": 30, "CVPR": 124, "ICCV": 130, "ECCV": 28, "EMNLP": 162,
                "EMNLP-Findings": 96}
_OTHER_COLORS = [24, 58, 60, 66, 95, 101, 239, 23]
_SHORT_VENUE = {"arxiv (cornell university)": "arXiv"}


def venue_color(venue: str) -> int:
    """xterm-256 color for a venue's badge: fixed for the conferences, a stable muted one for anything else."""
    if venue in _VENUE_COLOR:
        return _VENUE_COLOR[venue]
    return _OTHER_COLORS[zlib.crc32(venue.lower().encode()) % len(_OTHER_COLORS)]


def _venue_label(p, cap: int | None = None) -> str:
    venue = clean(p.venue)
    venue = _SHORT_VENUE.get(venue.lower(), venue)
    if cap and len(venue) > cap:
        venue = venue[:cap - 1].rstrip() + "…"
    return " ".join(x for x in (venue, clean(p.year)) if x) or "?"


def _presentation(p) -> str:
    pres = clean(getattr(p, "presentation", "")).lower()
    return pres if pres in ("oral", "spotlight") else ""  # "poster" is the default, not worth a badge


def _track(p) -> str:
    track = clean(p.track)
    return "" if track.lower() in ("main", "findings", "") else track


def _cites(p) -> str:
    n = getattr(p, "citations", None)
    return "" if n is None else f"{n:,} citation{'s' * (n != 1)}"


def short_authors(authors, keep=(), most: int = 6) -> list[str | None]:
    """Up to `most` names. Longer lists keep the first few, any names in `keep` (indexes) and the last author
    (usually the senior one), with None for each gap."""
    names = [clean(a) for a in authors or [] if clean(a)]
    if len(names) <= most:
        return names
    show = sorted({*range(max(3, most - 3)), len(names) - 1, *keep})
    out: list[str | None] = []
    for j, i in enumerate(show):
        if j and i != show[j - 1] + 1:
            out.append(None)
        out.append(names[i])
    return out


def join_names(parts: list[str], shown: list[str | None]) -> str:
    """Join formatted names with commas, except after the gap: 'A, B, C, … Z'."""
    return "".join((" " if shown[j - 1] is None else ", ") * (j > 0) + x for j, x in enumerate(parts))


def _author_hits(authors, author_query) -> set[int]:
    """Positions of the authors matching author_query: one name, or a list of names (any of them)."""
    queries = [author_query] if isinstance(author_query, str) else list(author_query or ())
    hits = set()
    for q in queries:
        if tokens := name_tokens(q):
            hits |= {i for i, a in enumerate(authors or []) if name_matches(tokens, a)}
    return hits


def summary(papers) -> str:
    """Papers per venue-year, conferences first, e.g. 'ICLR 2024 (12), NeurIPS 2024 (3)'."""
    counts: dict[tuple[str, int], int] = {}
    for p in papers:
        key = (_SHORT_VENUE.get(clean(p.venue).lower(), clean(p.venue)), p.year or 0)
        counts[key] = counts.get(key, 0) + 1
    rank = {v: i for i, v in enumerate(_VENUE_COLOR)}  # conferences in the usual order, then by count
    keys = sorted(counts, key=lambda k: (rank.get(k[0], len(rank)), 0 if k[0] in rank else -counts[k], k))
    parts = [f"{' '.join(x for x in (v, str(y) if y else '') if x) or '?'} ({counts[v, y]:,})" for v, y in keys]
    more = f", +{len(parts) - 8} more" if len(parts) > 8 else ""
    return ", ".join(parts[:8]) + more


# ---------------------------------------------------------------- query highlighting

_SUFFIXES = ("ational", "ization", "ations", "ation", "ments", "ment", "ness", "ings", "ing", "ions", "ion",
             "ies", "ers", "er", "ed", "es", "s", "ly")


def _word(w: str, prefix: bool) -> str:
    """Pattern for one query word, loosely matching the stemming the search index does."""
    if prefix:
        return re.escape(w) + r"\w*"
    if len(w) <= 3:
        return re.escape(w) + r"(?:s|es)?(?!\w)"
    stem = next((w[:-len(s)] for s in _SUFFIXES if w.lower().endswith(s) and len(w) - len(s) >= 4), w)
    return re.escape(stem) + r"\w*"


def highlighter(query: str) -> re.Pattern | None:
    """Regex that finds the query's words and phrases in text (not its excluded or NOT terms), or None."""
    keep, _ = split_query(query or "")
    pats, skip = [], False
    for tok in re.findall(r'"[^"]*"\*?|[()]|[^\s()"]+', keep):
        if tok in ("AND", "OR", "(", ")"):
            continue
        if tok == "NOT":
            skip = True
            continue
        if skip:
            skip = False
            continue
        words = re.findall(r"\w+", tok.rstrip("*"))
        if words:
            last = len(words) - 1
            pats.append(r"\W+".join(_word(w, tok.endswith("*") and i == last) for i, w in enumerate(words)))
    if not pats:
        return None
    return re.compile(r"(?<!\w)(?:" + "|".join(sorted(set(pats), key=len, reverse=True)) + ")", re.I)


_URLISH = re.compile(r"https?://\S+|(?<![\w./-])(?:www\.)?(?:github\.com|gitlab\.com|huggingface\.co)/\S+", re.I)


def _marks(text: str, hl: re.Pattern | None) -> list[tuple[int, int]]:
    """Spans of query matches in text, skipping any inside URLs."""
    if not hl:
        return []
    urls = [m.span() for m in _URLISH.finditer(text)] if "/" in text else []
    return [m.span() for m in hl.finditer(text) if m.end() > m.start() and not any(s <= m.start() < e for s, e in urls)]


def snippet(text: str, hl: re.Pattern | None = None, budget: int = 280) -> str:
    """About `budget` characters of text, cuts marked with "…". It starts at the beginning unless the query's
    first match would be cut off; then it starts at the sentence with the most distinct matched words."""
    text = clean(text)
    if len(text) <= budget:
        return text
    start, hits = 0, _marks(text, hl)
    if hits and hits[0][1] > budget * 0.8:
        starts = [0] + [m.end() for m in re.finditer(r"[.?!] ", text)]
        words: dict[int, set[str]] = {}
        for s, e in hits:
            words.setdefault(max(x for x in starts if x <= s), set()).add(text[s:e].lower())
        best = max(words, key=lambda x: (len(words[x]), -x))
        first = min(s for s, _ in hits if s >= best)
        start = best if first - best <= budget * 0.6 else text.rfind(" ", 0, first - budget // 4) + 1
    cut = text.rfind(" ", start, start + budget)
    end = cut if cut > start else start + budget
    if end >= len(text):
        return ("… " if start else "") + text[start:]
    return ("… " if start else "") + text[start:end].rstrip(" ,;:") + " …"


# ---------------------------------------------------------------- terminal

_OSC8_PROGRAMS = {"iTerm.app", "WezTerm", "vscode", "ghostty", "Hyper", "Tabby", "rio"}
_OSC8_SAFE = "".join(map(chr, range(0x21, 0x7f)))  # printable ASCII except space: kept as is in a link target


def use_color(mode: str = "auto", file=None) -> bool:
    """Whether to write escape codes: 'always', 'never', or 'auto' (a terminal, no NO_COLOR, TERM not dumb).
    FORCE_COLOR turns 'auto' on even for pipes; an explicit mode overrides both variables."""
    if mode in ("always", True):
        return True
    if mode in ("never", False):
        return False
    if mode != "auto":
        raise ValueError(f"color must be auto, always or never, not {mode!r}")
    env = os.environ
    if env.get("NO_COLOR"):
        return False
    if env.get("FORCE_COLOR", "") not in ("", "0", "false"):
        return True
    file = file or sys.stdout
    return bool(getattr(file, "isatty", lambda: False)()) and env.get("TERM") != "dumb"


def supports_hyperlinks(file=None, env=None) -> bool:
    """Whether the terminal shows OSC 8 escapes as clickable links. FORCE_HYPERLINK=1/0 overrides."""
    env = os.environ if env is None else env
    forced = env.get("FORCE_HYPERLINK")
    if forced is not None:
        return forced not in ("", "0", "false")
    if not getattr(file or sys.stdout, "isatty", lambda: False)():
        return False
    if env.get("TMUX") or env.get("STY") or env.get("TERM_PROGRAM") == "tmux":
        return False  # multiplexers drop them unless configured to pass them through
    term = env.get("TERM", "")
    vte = env.get("VTE_VERSION", "")
    return (env.get("TERM_PROGRAM") in _OSC8_PROGRAMS or bool(env.get("KITTY_WINDOW_ID") or env.get("WT_SESSION"))
            or term in ("xterm-kitty", "xterm-ghostty", "wezterm", "alacritty") or term.startswith("foot")
            or (vte.isdigit() and int(vte) >= 5000))


def terminal_width(file=None, color: bool = False, cap: int = 100) -> int | None:
    """Columns to wrap at: the terminal's width (at most `cap`), or None (no wrapping) for a pipe or file.
    With color forced, stderr's terminal is asked instead."""
    for f in [file or sys.stdout] + ([sys.stderr] if color else []):
        if getattr(f, "isatty", lambda: False)():
            try:
                cols = os.get_terminal_size(f.fileno()).columns
            except (OSError, ValueError, AttributeError):
                cols = shutil.get_terminal_size().columns
            return max(min(cols, cap), 40)
    return None


class _Ansi:
    """Escape codes, or nothing when they're off."""
    BOLD, DIM, HIT, URL, LINK, CITES = "1", "2", "1;31", "36", "4", "32"
    ORAL, SPOT, TRACK = "1;38;5;172", "1;38;5;33", "3"

    def __init__(self, color: bool, hyperlinks: bool):
        self.color, self.hyperlinks = color, hyperlinks

    def __call__(self, text: str, code: str) -> str:
        return f"\x1b[{code}m{text}\x1b[0m" if self.color and code and text else text

    def link(self, text: str, url: str) -> str:
        """text as an OSC 8 hyperlink to url. The target is percent-encoded to printable ASCII, as the OSC 8
        convention requires, so nothing in it can end the escape early or start another."""
        if not (self.hyperlinks and url and text):
            return text
        return f"\x1b]8;;{quote(url, safe=_OSC8_SAFE)}\x1b\\{text}\x1b]8;;\x1b\\"

    def head(self, p, cap: int = 30) -> tuple[str, int]:
        """(venue-year badge with track and oral/spotlight, its width on screen); '[ICML 2024, oral]' in
        plain text, a colored badge otherwise."""
        label, track, pres = _venue_label(p, cap), _track(p), _presentation(p)
        if not self.color:
            text = "[" + ", ".join(x for x in (label, track, pres) if x) + "]"
            return text, len(text)
        parts = [f"\x1b[1;38;5;231;48;5;{venue_color(clean(p.venue))}m {label} \x1b[0m"]
        if track:
            parts.append(self(track, self.TRACK))
        if pres:
            parts.append(self(pres, self.ORAL if pres == "oral" else self.SPOT))
        return " ".join(parts), len(label) + 2 + sum(len(x) + 1 for x in (track, pres) if x)


def _breaks(text: str, width: int | None, first: int | None = None) -> list[tuple[int, int]]:
    """Greedy word wrap of single-spaced text: (start, end) of each line, the first `first` wide.
    Words longer than a line (URLs) are kept whole."""
    limit = first if first is not None else width
    if not width or len(text) <= limit:
        return [(0, len(text))]
    lines, start = [], 0
    while len(text) - start > limit:
        cut = text.rfind(" ", start, start + limit + 1)
        if cut <= start:
            cut = text.find(" ", start + limit)
            if cut == -1:
                break
        lines.append((start, cut))
        start, limit = cut + 1, width
    lines.append((start, len(text)))
    return lines


def _paint(st: _Ansi, text: str, span: tuple[int, int], marks, base: str, hit: str) -> str:
    """text[span] in style `base`, with the marked ranges in style `hit`."""
    s, e = span
    out, pos = [], s
    for ms, me in marks:
        ms, me = max(ms, s), min(me, e)
        if ms < me:
            out += [st(text[pos:ms], base), st(text[ms:me], hit)]
            pos = me
    out.append(st(text[pos:e], base))
    return "".join(out)


def _visible(s: str) -> int:
    return len(re.sub(r"\x1b\[[\d;]*m|\x1b\]8;;[^\x1b]*\x1b\\", "", s))


def _flow(items: list[str], width: int | None, indent: int, sep: str = "") -> list[str]:
    """Styled items joined by sep into indented lines, wrapping between items."""
    pad, lines, line, used = " " * indent, [], "", indent
    for item in items:
        w = _visible(item)
        if line and width and used + _visible(sep) + w > width:
            lines.append(pad + line)
            line, used = "", indent
        if line:
            line, used = line + sep, used + _visible(sep)
        line, used = line + item, used + w
    return lines + [pad + line] if line else lines


def _author_items(st: _Ansi, p, author_query: str, most: int) -> list[str]:
    """Styled author names, matches of the author query in bold, with the commas between them."""
    names = [clean(a) for a in p.authors or [] if clean(a)]
    if not names:
        return [st("(authors unknown)", st.DIM)]
    hits = _author_hits(names, author_query)
    shown = short_authors(names, hits, most)
    hit_names = {names[i] for i in hits}
    items = [st("…", st.DIM) if n is None else st(n, st.BOLD if n in hit_names else st.DIM) for n in shown]
    items = [x + st(",", st.DIM) if n is not None else x for x, n in zip(items[:-1], shown)] + items[-1:]
    if len(shown) < len(names):
        items.append(st(f"({len(names)} authors)", st.DIM))
    return items


def _card(st: _Ansi, p, num: str, indent: int, width: int | None, hl, author_query: str, full: bool,
          key: str) -> list[str]:
    head, hw = st.head(p)
    pad, url = " " * indent, safe_url(p.url)
    title = clean(p.title) or "(untitled)"
    marks = _marks(title, hl)
    room = (width - indent) if width else None
    first = (width - len(num) - hw - 1) if width else None
    paint = lambda sp: st.link(_paint(st, title, sp, marks, st.BOLD, st.HIT), url)  # noqa: E731
    if first is not None and first < 20:  # a long badge: the title gets its own lines
        out = [num + head] + [pad + paint(sp) for sp in _breaks(title, room)]
    else:
        out = [(num + head + " " if i == 0 else pad) + paint(sp) for i, sp in enumerate(_breaks(title, room, first))]
    who = _author_items(st, p, author_query, 12 if full else 6)
    if cites := _cites(p):
        who[-1] += st(" ·", st.DIM)
        who.append(st(cites, st.CITES))
    out += _flow(who, width, indent, " ")
    abstract = clean(p.abstract)
    if abstract:
        text = abstract if full else snippet(abstract, hl, max(3 * room - 12, 120) if room else 280)
        amarks = _marks(text, hl)
        out += [pad + _paint(st, text, sp, amarks, "", st.HIT) for sp in _breaks(text, room)]
    elif full:
        out.append(pad + st("(no abstract stored)", st.DIM))
    links = _links(p)
    if full:
        w = max((len(label) for label, _, _ in links), default=0)
        out += [pad + st(f"{label:<{w}}", st.DIM) + "  " + st.link(st(u, st.URL), u) for label, u, _ in links]
        if key:
            out.append(pad + st(f"{'Cite key':<{w}}", st.DIM) + "  " + clean(key))
        return out
    main = url if links and links[0][1] == url else ""
    if st.hyperlinks:  # the plain URL, then a clickable label for every other link
        items = [st.link(st(label, st.LINK), u) for label, u, _ in links if u != main]
        if main:
            items.insert(0, st.link(st(main, st.URL), main))
        return out + _flow(items, width, indent, st(" ·", st.DIM) + " ")
    if main:
        out.append(pad + st(main, st.URL))
    found = [(label, u) for label, u, kind in links if kind == "text"][:3]  # code and project pages
    if not main:  # no landing page: show the most direct link there is
        found = [(label, u) for label, u, kind in links if kind in ("pdf", "id", "page")][:1] + found
    return out + [pad + st(f"{label}: ", st.DIM) + st(u, st.URL) for label, u in found]


def _compact(st: _Ansi, p, num: str, width: int | None, hl) -> str:
    """One line: badge, title, first author, citations. In plain text the paper's URL (or its most direct link)
    ends the line. On a terminal the title links to it; where links aren't clickable, the URL goes on the next
    line."""
    head, hw = st.head(p, 18)
    names = [clean(a) for a in p.authors or [] if clean(a)]
    who = (names[0] + (" et al." if len(names) > 2 else f" and {names[1]}" if len(names) == 2 else "")) if names else ""
    cites = _cites(p)
    tail = (" — " + who if who else "") + (" · " + cites if cites else "")
    title, url = clean(p.title) or "(untitled)", safe_url(p.url)
    if not url:
        url = next((u for _, u, kind in _links(p, search=False) if kind in ("pdf", "id", "page")), "")
    if width:
        room = width - len(num) - hw - 1 - len(tail)
        if room < 25:  # drop the authors before squeezing the title
            tail = " · " + cites if cites else ""
            room = width - len(num) - hw - 1 - len(tail)
        if len(title) > room:
            title = title[:max(room - 1, 1)].rstrip() + "…"
    styled = st.link(_paint(st, title, (0, len(title)), _marks(title, hl), st.BOLD, st.HIT), url)
    line = num + head + " " + styled + st(tail, st.DIM)
    if not url or (width and st.hyperlinks):
        return line
    if not width:
        return f"{line}  {url}"
    return line + "\n" + " " * (len(num) or 4) + st(url, st.URL)


def render(papers, *, query: str = "", author: str = "", style: str = "cards", start: int = 1,
           numbered: bool = True, color: bool = False, hyperlinks: bool = False, width: int | None = None) -> str:
    """Papers as text for reading.

    style: 'cards' (badge and title, authors, abstract snippet, links), 'compact' (one line each; with a
    width but no hyperlinks, the URL goes on a second line) or 'full' (whole abstract, every link with its URL,
    BibTeX key). query and author highlight what matched.
    color and hyperlinks add ANSI colors and OSC 8 links; width wraps lines (None: no wrapping).
    Without color the output is plain text that is the same from run to run.
    """
    if style not in ("cards", "compact", "full"):
        raise ValueError(f"style must be cards, compact or full, not {style!r}")
    papers = list(papers)
    st, hl = _Ansi(color, hyperlinks), highlighter(query)
    nw = len(str(start + max(len(papers) - 1, 0)))
    nums = [f"{i:>{nw}}. " if numbered else "" for i in range(start, start + len(papers))]
    if style == "compact":
        return "".join(_compact(st, p, n, width, hl) + "\n" for p, n in zip(papers, nums))
    keys = [""] * len(papers)
    if style == "full":
        from .export import _bib_keys
        keys = _bib_keys(papers)
    indent = nw + 2 if numbered else 4
    return "\n".join("\n".join(_card(st, p, n, indent, width, hl, author, style == "full", k)) + "\n"
                     for p, n, k in zip(papers, nums, keys))


def show(papers, *, query: str = "", author: str = "", style: str = "cards", start: int = 1,
         color: str = "auto", file=None) -> None:
    """Print papers for reading: colors, wrapping and clickable links on a terminal, plain text elsewhere.
    color is 'auto' (honors NO_COLOR and FORCE_COLOR), 'always' or 'never'."""
    file = file or sys.stdout
    ansi = use_color(color, file)
    file.write(render(papers, query=query, author=author, style=style, start=start, color=ansi,
                      hyperlinks=ansi and supports_hyperlinks(file), width=terminal_width(file, ansi)))
    file.flush()


# ---------------------------------------------------------------- HTML

def _e(s) -> str:
    return html.escape(clean(s), quote=True)


def _marked(text: str, hl) -> str:
    """Escaped text with query matches in <mark>."""
    out, pos = [], 0
    for s, e in _marks(text, hl):
        out += [html.escape(text[pos:s]), "<mark>", html.escape(text[s:e]), "</mark>"]
        pos = e
    out.append(html.escape(text[pos:]))
    return "".join(out)


def _a(label: str, url: str, cls: str = "") -> str:
    url = safe_url(url)
    attr = f' class="{cls}"' if cls else ""
    return (f'<a{attr} href="{html.escape(url, quote=True)}" target="_blank" rel="noopener noreferrer">'
            f"{html.escape(label)}</a>") if url else html.escape(label)


def _badges_html(p) -> str:
    color, label = _XTERM[venue_color(clean(p.venue))], _venue_label(p, 48)
    full = f' title="{_e(p.venue)}"' if label != _venue_label(p) else ""
    out = [f'<span class="cp-badge" style="background:{color}"{full}>{_e(label)}</span>']
    if pres := _presentation(p):
        out.append(f'<span class="cp-tag cp-{pres}">{pres}</span>')
    if track := _track(p):
        out.append(f'<span class="cp-tag">{_e(track)}</span>')
    if cites := _cites(p):
        out.append(f'<span class="cp-cites">{_e(cites)}</span>')
    return "".join(out)


def _authors_html(p, author_query: str = "", most: int = 12) -> str:
    names = [clean(a) for a in p.authors or [] if clean(a)]
    hits = _author_hits(names, author_query)
    hit_names = {names[i] for i in hits}
    shown = short_authors(names, hits, most)
    if not shown:
        return "<em>authors unknown</em>"
    parts = ["…" if n is None else f"<b>{html.escape(n)}</b>" if n in hit_names else html.escape(n) for n in shown]
    more = f" ({len(names)} authors)" if len(shown) < len(names) else ""
    return join_names(parts, shown) + more


_CSS = """
:root{color-scheme:light dark;--fg:#1d1d1f;--muted:#6b6b72;--bg:#fff;--card:#f6f6f8;--line:#e2e2e6;--link:#0b57d0;
--mark:#ffe89a;--oral:#b35c00;--spot:#0064c8}
@media (prefers-color-scheme:dark){:root{--fg:#e9e9ec;--muted:#a2a2ab;--bg:#141416;--card:#1d1d21;--line:#303036;
--link:#8ab4f8;--mark:#6b5600;--oral:#ffb454;--spot:#6cb6ff}}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--fg);font:15px/1.55 -apple-system,BlinkMacSystemFont,"Segoe UI",
Roboto,Helvetica,Arial,sans-serif}
main{max-width:880px;margin:0 auto;padding:2rem 1rem 4rem}
header h1{font-size:1.6rem;margin:0 0 .25rem}
.sub{color:var(--muted);margin:0 0 1rem}
.tools{display:none;gap:.5rem;margin:0 0 1.5rem;position:sticky;top:0;background:var(--bg);padding:.5rem 0}
.js .tools{display:flex}
.tools input{flex:1;font:inherit;padding:.45rem .7rem;border:1px solid var(--line);border-radius:8px;
background:var(--card);color:inherit}
button{font:inherit;font-size:.85rem;padding:.35rem .7rem;border:1px solid var(--line);border-radius:8px;
background:var(--card);color:inherit;cursor:pointer}
article{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:1rem 1.2rem;margin:0 0 .9rem}
article h2{font-size:1.08rem;line-height:1.35;margin:.35rem 0 .3rem}
article h2 a{color:inherit;text-decoration:none}
article h2 a:hover{text-decoration:underline}
.num{color:var(--muted);font-weight:400;margin-right:.3rem}
.cp-badge{display:inline-block;color:#fff;font-weight:600;font-size:.78rem;padding:.08rem .5rem;border-radius:6px;
margin-right:.4rem;white-space:nowrap}
.cp-tag{display:inline-block;font-size:.78rem;padding:.04rem .45rem;border:1px solid var(--line);border-radius:6px;
margin-right:.4rem;color:var(--muted)}
.cp-oral{color:var(--oral);border-color:currentColor;font-weight:600}
.cp-spotlight{color:var(--spot);border-color:currentColor;font-weight:600}
.cp-cites{font-size:.8rem;color:var(--muted)}
.authors{color:var(--muted);font-size:.92rem}
.links{margin:.45rem 0 .2rem;font-size:.88rem}
.links a{color:var(--link);text-decoration:none;margin-right:.85rem;white-space:nowrap}
.links a:hover{text-decoration:underline}
.links .search{color:var(--muted)}
details{margin-top:.4rem}
summary{cursor:pointer;color:var(--muted);font-size:.88rem}
details p{margin:.4rem 0 0}
pre{white-space:pre-wrap;word-break:break-word;font-size:.8rem;background:var(--bg);border:1px solid var(--line);
border-radius:8px;padding:.6rem;margin:.4rem 0 0}
mark{background:var(--mark);color:inherit;border-radius:2px}
footer{color:var(--muted);font-size:.8rem;margin-top:2rem}
"""

_JS = """
document.documentElement.classList.add("js");  // the filter box and buttons need this script
const fold = s => s.normalize("NFD").replace(/[\\u0300-\\u036f]/g, "").toLowerCase();  // accents don't matter
const box = document.getElementById("filter"), cards = [...document.querySelectorAll("article")];
const texts = cards.map(c => fold(c.textContent)), count = document.getElementById("count");
box.addEventListener("input", () => {
  const words = fold(box.value).split(/\\s+/).filter(Boolean);
  let n = 0;
  cards.forEach((c, i) => { c.hidden = !words.every(w => texts[i].includes(w)); n += !c.hidden; });
  count.textContent = n;
});
document.getElementById("expand").addEventListener("click", e => {
  const open = e.target.dataset.open !== "1";
  e.target.dataset.open = open ? "1" : "";
  e.target.textContent = open ? "Collapse abstracts" : "Expand abstracts";
  document.querySelectorAll("details.abstract").forEach(d => d.open = open);
});
document.addEventListener("click", e => {
  const b = e.target.closest("button.copy");
  if (b) navigator.clipboard.writeText(b.nextElementSibling.textContent).then(() => b.textContent = "Copied");
});
"""


def _card_html(p, i: int, hl, author_query: str, bib: str) -> str:
    links = _links(p)
    title = clean(p.title) or "(untitled)"
    url = safe_url(p.url)
    head = _marked(title, hl)
    if url:
        head = f'<a href="{html.escape(url, quote=True)}" target="_blank" rel="noopener noreferrer">{head}</a>'
    link_row = "".join(_a(label, u, "search" if kind == "search" else "") for label, u, kind in links)
    abstract = clean(p.abstract)
    parts = [f'<article id="p{i}"><div>{_badges_html(p)}</div>',
             f'<h2><span class="num">{i}.</span>{head}</h2>',
             f'<div class="authors">{_authors_html(p, author_query)}</div>',
             f'<div class="links">{link_row}</div>' if link_row else ""]
    if abstract:
        parts.append(f'<details class="abstract"><summary>Abstract</summary><p>{_marked(abstract, hl)}</p></details>')
    if bib:
        parts.append(f'<details><summary>BibTeX</summary><button class="copy" type="button">Copy</button>'
                     f'<pre>{html.escape(bib)}</pre></details>')
    return "".join(parts) + "</article>\n"


def as_html(papers, title: str = "", query: str = "", author: str = "") -> str:
    """One self-contained HTML page: every paper with its badges, links, abstract and BibTeX, a filter box,
    and light and dark themes. All text is escaped and a Content-Security-Policy allows only the page's own
    script, so titles or abstracts can't inject anything. The output is deterministic."""
    import base64
    import hashlib

    from .export import _bib_entries

    papers = list(papers)
    hl = highlighter(query)
    n = len(papers)
    heading = clean(title) or (f"Papers matching “{clean(query)}”" if clean(query) else "Papers")
    script_hash = base64.b64encode(hashlib.sha256(_JS.encode()).digest()).decode()
    csp = (f"default-src 'none'; style-src 'unsafe-inline'; script-src 'sha256-{script_hash}'; "
           "img-src data:; base-uri 'none'; form-action 'none'")
    cards = "".join(_card_html(p, i, hl, author, bib)
                    for i, (p, bib) in enumerate(zip(papers, _bib_entries(papers)), 1))
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="{csp}">
<meta name="generator" content="confpapers">
<title>{html.escape(heading)}</title>
<style>{_CSS}</style>
</head>
<body>
<main>
<header>
<h1>{html.escape(heading)}</h1>
<p class="sub"><span id="count">{n:,}</span> of {n:,} paper{'s' * (n != 1)}{' · ' + html.escape(summary(papers)) if papers else ''}</p>
</header>
<div class="tools"><input id="filter" type="search" placeholder="Filter by title, author, venue, abstract…" aria-label="Filter papers"><button id="expand" type="button">Expand abstracts</button></div>
{cards}<footer>Exported with confpapers{'; citation counts from OpenAlex' if any(getattr(p, 'citations', None) is not None for p in papers) else ''}.</footer>
</main>
<script>{_JS}</script>
</body>
</html>
"""


_TABLE_CSS = """<style>
.cp-results{border-collapse:collapse;width:100%;font-size:13px;line-height:1.4}
.cp-results td,.cp-results th{padding:6px 8px;border-bottom:1px solid rgba(127,127,127,.25);vertical-align:top;
text-align:left}
.cp-results th{font-weight:600;opacity:.75}
.cp-results .cp-badge{display:inline-block;color:#fff;font-weight:600;font-size:11px;padding:1px 6px;
border-radius:5px;white-space:nowrap}
.cp-results .cp-tag{display:inline-block;font-size:11px;padding:0 5px;border:1px solid rgba(127,127,127,.5);
border-radius:5px;margin-top:3px;opacity:.85}
.cp-results .cp-oral,.cp-results .cp-spotlight{font-weight:600;opacity:1}
.cp-results .cp-title{font-weight:600}
.cp-results .cp-title a{color:inherit;text-decoration:none}
.cp-results .cp-title a:hover{text-decoration:underline}
.cp-results .cp-sub{opacity:.7;margin-top:2px}
.cp-results .cp-links a{margin-right:10px;white-space:nowrap}
.cp-results details{margin-top:3px}
.cp-results summary{cursor:pointer;opacity:.7}
.cp-results mark{background:rgba(255,213,0,.45);color:inherit}
</style>"""


def html_table(papers, query: str = "", author: str = "", limit: int = 50) -> str:
    """Compact HTML table of papers for notebooks: badge, linked title, authors, links, collapsible abstract."""
    papers = list(papers)
    hl = highlighter(query)
    rows = []
    for i, p in enumerate(papers[:limit], 1):
        title = clean(p.title) or "(untitled)"
        url = safe_url(p.url)
        head = _marked(title, hl)
        if url:
            head = f'<a href="{html.escape(url, quote=True)}" target="_blank" rel="noopener noreferrer">{head}</a>'
        tags = "".join(f'<br><span class="cp-tag cp-{x}">{x}</span>' for x in [_presentation(p)] if x)
        tags += f'<br><span class="cp-tag">{_e(_track(p))}</span>' if _track(p) else ""
        links = " ".join(_a(label, u) for label, u, kind in _links(p, search=False) if kind != "page" or u != url)
        abstract = clean(p.abstract)
        abs_html = (f"<details><summary>abstract</summary>{_marked(abstract, hl)}</details>" if abstract else "")
        cites = getattr(p, "citations", None)
        color = _XTERM[venue_color(clean(p.venue))]
        rows.append(f'<tr><td>{i}</td><td><span class="cp-badge" style="background:{color}">'
                    f"{_e(_venue_label(p, 30))}</span>{tags}</td>"
                    f'<td><div class="cp-title">{head}</div><div class="cp-sub">{_authors_html(p, author, 8)}</div>'
                    f'<div class="cp-links">{links}</div>{abs_html}</td>'
                    f'<td style="text-align:right">{"" if cites is None else f"{cites:,}"}</td></tr>')
    cite_head = "cited" if any(getattr(p, "citations", None) is not None for p in papers) else ""
    more = (f'<p style="opacity:.7">Showing {limit} of {len(papers):,}. Use .to_df(), .show() or '
            f".save('papers.html') for all of them.</p>" if len(papers) > limit else "")
    caption = f"{len(papers):,} paper{'s' * (len(papers) != 1)}" + (f": {html.escape(summary(papers))}" if papers else "")
    return (f'{_TABLE_CSS}<table class="cp-results"><caption style="text-align:left;opacity:.75">{caption}</caption>'
            f'<thead><tr><th>#</th><th>venue</th><th>paper</th><th style="text-align:right">{cite_head}</th></tr>'
            f'</thead><tbody>{"".join(rows)}</tbody></table>{more}')


# ---------------------------------------------------------------- Results

class Results(list):
    """A list of papers that renders as a table in Jupyter and a readable listing in a Python shell, with
    methods to export and save. It is a real list; slices are Results too.

    >>> ps = Results(papers, query="diffusion")
    >>> ps.show()                       # cards in the terminal, with links
    >>> ps.save("diffusion.html")       # or .bib, .csv, .md, .json, .ris ...
    >>> ps.to_df()                      # pandas
    >>> ps.not_in("refs.bib").append_to("refs.bib"); ps.to_zotero("Reading")
    """

    def __init__(self, papers=(), query: str = "", author: str = ""):
        super().__init__(papers)
        self.query, self.author = query, author

    def __getitem__(self, i):
        got = super().__getitem__(i)
        return Results(got, self.query, self.author) if isinstance(i, slice) else got

    def __add__(self, other):
        if not isinstance(other, list):
            return NotImplemented
        return Results(list.__add__(self, other), self.query, self.author)

    def __repr__(self) -> str:
        n = len(self)
        head = f"<Results: {n:,} paper{'s' * (n != 1)}" + (f"; {summary(self)}" if n else "") + ">"
        if not n:
            return head
        body = render(self[:20], style="compact", query=self.query, width=110)
        return head + "\n" + body + (f"... {n - 20:,} more\n" if n > 20 else "")

    def _repr_html_(self) -> str:
        return html_table(self, self.query, self.author)

    def show(self, style: str = "cards", color: str = "auto", file=None) -> None:
        """Print for reading: style 'cards', 'compact' or 'full'."""
        show(self, query=self.query, author=self.author, style=style, color=color, file=file)

    def summary(self) -> str:
        """Papers per venue-year, e.g. 'ICLR 2024 (12), NeurIPS 2024 (3)'."""
        return summary(self)

    def links(self, search: bool = False) -> list[list[tuple[str, str]]]:
        """paper_links for each paper (without title searches unless search=True)."""
        return [paper_links(p, search) for p in self]

    def to_df(self):
        """pandas DataFrame, one row per paper (needs pandas)."""
        import pandas as pd
        return pd.DataFrame([p.to_dict() for p in self])

    def to_bibtex(self) -> str:
        """BibTeX entries with unique keys."""
        from .export import as_bibtex
        return as_bibtex(self)

    def to_ris(self) -> str:
        """RIS records, for Zotero, EndNote or Mendeley."""
        from .export import as_ris
        return as_ris(self)

    def to_csv(self) -> str:
        """CSV with a header row; authors are joined with "; "."""
        from .export import as_csv
        return as_csv(self)

    def to_json(self) -> str:
        """A JSON array of records() (export's fields plus doi, cite_key, code and has_abstract)."""
        return records_json(self)

    def to_markdown(self) -> str:
        """A Markdown reading list."""
        from .export import as_md
        return as_md(self)

    def to_html(self, title: str = "") -> str:
        """A self-contained HTML page (see as_html)."""
        return as_html(self, title, self.query, self.author)

    def save(self, path, fmt: str | None = None):
        """Write to a file; the format follows the extension (.bib .ris .csv .json .jsonl .md .html .txt)
        unless fmt names one. Returns the path."""
        from pathlib import Path

        from .export import EXTENSIONS, FORMATS, format_papers
        path = Path(path).expanduser()
        fmt = fmt or EXTENSIONS.get(path.suffix.lower())
        if fmt not in FORMATS:
            raise ValueError(f"can't tell the format from {path.name!r}; pass fmt= one of {', '.join(FORMATS)}")
        text = records_json(self, fmt == "jsonl") if fmt in ("json", "jsonl") else \
            format_papers(fmt, self, self.query, self.author)
        path.write_text(text, encoding="utf-8")
        return path

    def not_in(self, bib) -> Results:
        """The papers a .bib file doesn't have yet: none of its entries has the same DOI, title or link."""
        from .refs import missing, read_bib
        return Results(missing(self, read_bib(bib)), self.query, self.author)

    def append_to(self, bib) -> Results:
        """Append the papers a .bib file doesn't have yet (see not_in), under keys it doesn't use, and return them.
        The rest of the file is kept byte for byte; a missing file is created."""
        from .refs import append_bib
        return Results(append_bib(bib, self)[0], self.query, self.author)

    def not_in_zotero(self, **kw) -> Results:
        """The papers your Zotero library doesn't have yet, read through Zotero 7's local API, or zotero.org with
        ZOTERO_API_KEY or api_key=."""
        from .zotero import missing
        return Results(missing(self, **kw), self.query, self.author)

    def to_zotero(self, collection: str | None = None, **kw):
        """Save the papers to Zotero: the running app, or zotero.org when ZOTERO_API_KEY or api_key= is set.

        collection: a name or "Parent/Child"; without one, the collection selected in the app. Returns zotero.Saved
        (count, where, failed as [(paper, why)]). Raises zotero.ZoteroError saying what to fix.
        """
        from .zotero import save
        return save(self, collection, **kw)
