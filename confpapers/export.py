"""Export formats for papers (JSON, JSON Lines, CSV, BibTeX, RIS, Markdown, HTML, text) and trend tables."""
from __future__ import annotations

import csv
import dataclasses
import html
import io
import itertools
import json
import re

from .display import (_cites, _links, _presentation, _track, _venue_label, as_html, clean, join_names, render, safe_url,
                      short_authors)
from .sources import Paper
from .text import norm_title, split_name

FIELDS = ["venue", "year", "track", "title", "authors", "abstract", "url", "pdf", "id"]
OPTIONAL = ["presentation", "doi", "citations"]  # exported only when some paper has one
BOOKTITLE = {
    "ICML": "International Conference on Machine Learning",
    "NeurIPS": "Advances in Neural Information Processing Systems",
    "ICLR": "International Conference on Learning Representations",
    "CVPR": "IEEE/CVF Conference on Computer Vision and Pattern Recognition",
    "ICCV": "IEEE/CVF International Conference on Computer Vision",
    "ECCV": "European Conference on Computer Vision",
    "EMNLP": "Conference on Empirical Methods in Natural Language Processing",
    "EMNLP-Findings": "Findings of the Association for Computational Linguistics: EMNLP",
}
_EMNLP_JOINT = {  # years EMNLP was held jointly with another conference, as the ACL Anthology names them
    2007: "Proceedings of the 2007 Joint Conference on Empirical Methods in Natural Language Processing and "
          "Computational Natural Language Learning (EMNLP-CoNLL)",
    2012: "Proceedings of the 2012 Joint Conference on Empirical Methods in Natural Language Processing and "
          "Computational Natural Language Learning",
    2019: "Proceedings of the 2019 Conference on Empirical Methods in Natural Language Processing and the 9th "
          "International Joint Conference on Natural Language Processing (EMNLP-IJCNLP)",
}
_ACL = "Association for Computational Linguistics"


# Control and bidi characters, except newline and tab. Stored text comes from many sites; an exported file
# shouldn't be able to move the cursor or reorder text when printed in a terminal.
_UNSAFE = re.compile("[\x00-\x08\x0b-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]")
_TEXT = ("venue", "title", "abstract", "track", "url", "pdf", "page", "source", "id", "presentation", "doi")


def _safe(ps: list[Paper]) -> list[Paper]:
    """The papers, with any that contain control or bidi characters replaced by a copy without them."""
    out = []
    for p in ps:
        texts = [p.venue, p.title, p.abstract, p.track, p.url, p.pdf, p.page, p.source, p.id, p.presentation, p.doi,
                 *p.authors]
        text = " ".join(t for t in texts if isinstance(t, str))
        if text.isprintable() or not _UNSAFE.search(text):  # isprintable() is False for every unsafe character
            out.append(p)
            continue
        fix = {f: _UNSAFE.sub(" ", v) for f in _TEXT if isinstance(v := getattr(p, f), str)}
        out.append(dataclasses.replace(p, **fix, authors=[_UNSAFE.sub(" ", a) for a in p.authors]))
    return out


def _ordinal(n: int) -> str:
    return f"{n}{'th' if 10 <= n % 100 <= 20 else {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th')}"


def proceedings(p: Paper) -> dict[str, str]:
    """Where the paper was published, as each venue's own citations write it: booktitle and, when known,
    volume, series and publisher. Empty for venues other than the supported conferences."""
    v, y = p.venue, p.year
    if v == "ICML":
        out = {"booktitle": f"Proceedings of the {_ordinal(y - 1983)} International Conference on Machine Learning",
               "series": "Proceedings of Machine Learning Research", "publisher": "PMLR"}
        if m := re.search(r"proceedings\.mlr\.press/v(\d+)/", f"{p.url} {p.pdf}"):
            out["volume"] = m[1]
        return out
    if v == "NeurIPS":
        return {"booktitle": BOOKTITLE[v], **({"volume": str(y - 1987)} if y > 1987 else {})}
    if v in ("CVPR", "ICCV"):
        name = ("Conference on Computer Vision and Pattern Recognition" if v == "CVPR" else
                "International Conference on Computer Vision")
        return {"booktitle": f"Proceedings of the {'IEEE/CVF' if y >= 2019 else 'IEEE'} {name} ({v})"}
    if v == "ECCV":
        return {"booktitle": "Proceedings of the European Conference on Computer Vision (ECCV)"}
    if v == "EMNLP":
        book = _EMNLP_JOINT.get(y, f"Proceedings of the {y} Conference on Empirical Methods in Natural Language "
                                   "Processing")
        book += {"demo": ": System Demonstrations", "industry": ": Industry Track"}.get(p.track, "")
        return {"booktitle": book, "publisher": _ACL}
    if v == "EMNLP-Findings":
        return {"booktitle": f"Findings of the Association for Computational Linguistics: EMNLP {y}", "publisher": _ACL}
    if v in BOOKTITLE:
        return {"booktitle": BOOKTITLE[v]}
    return {}


def _fields(ps: list[Paper]) -> list[str]:
    return FIELDS + [f for f in OPTIONAL if any(getattr(p, f, None) not in (None, "") for p in ps)]


def _row(p: Paper, fields: list[str]) -> dict:
    d = p.to_dict()
    return {k: d[k] for k in fields}


def record(p: Paper, fields: list[str]) -> dict:
    """A paper as the JSON and JSON Lines exports write it: `fields`, then doi, cite_key (its BibTeX key when
    exported on its own), code (code links found in its abstract) and has_abstract."""
    r = _row(p, fields)
    r.setdefault("doi", p.doi or "")
    r["cite_key"] = bib_key(p)
    r["code"] = [url for label, url, _ in _links(p, search=False) if label == "Code"]
    r["has_abstract"] = bool(clean(p.abstract))
    return r


def as_json(ps: list[Paper]) -> str:
    """A JSON array of records (see record)."""
    ps = _safe(ps)
    fields = _fields(ps)
    return json.dumps([record(p, fields) for p in ps], ensure_ascii=False, indent=2) + "\n"


def as_jsonl(ps: list[Paper]) -> str:
    """JSON Lines: one record per line (see record)."""
    ps = _safe(ps)
    fields = _fields(ps)
    return "".join(json.dumps(record(p, fields), ensure_ascii=False) + "\n" for p in ps)


def as_csv(ps: list[Paper]) -> str:
    """CSV with a header row; authors are joined with "; "."""
    ps = _safe(ps)
    fields = _fields(ps)
    buf = io.StringIO()
    w = csv.DictWriter(buf, fields, lineterminator="\n")
    w.writeheader()
    for p in ps:
        w.writerow({**_row(p, fields), "authors": "; ".join(p.authors)})
    return buf.getvalue()


_MD_SPECIAL = re.compile(r"([\\`*_\[\]<>|#])")


def _md(s: str) -> str:
    return _MD_SPECIAL.sub(r"\\\1", clean(s))


def _md_url(url: str) -> str:
    return url.replace("(", "%28").replace(")", "%29")


_TAG_START = re.compile(r"<(?=[A-Za-z/!?])")


def as_md(ps: list[Paper], abstracts: bool = True, start: int = 1) -> str:
    """A Markdown reading list that reads well raw or rendered: a numbered heading per paper (linked title), a
    line with venue, year and authors, a line of links, and the abstract as a quote. start: the first number."""
    ps = _safe(ps)
    out = []
    for i, p in enumerate(ps, start):
        title, url = _md(p.title) or "(untitled)", safe_url(p.url)
        head = f"## {i}. [{title}]({_md_url(url)})" if url else f"## {i}. {title}"
        meta = [_md(x) for x in (_venue_label(p), _presentation(p), _track(p), _cites(p)) if x]
        names = short_authors(p.authors, most=10)
        who = join_names(["…" if n is None else _md(n) for n in names], names) or "authors unknown"
        total = sum(1 for a in p.authors if clean(a))
        if len(names) < total:
            who += f" ({total} authors)"
        links = [(label, u) for label, u, kind in _links(p) if not (kind == "page" and u == url)
                 and label not in ("Semantic Scholar", "arXiv search")]
        parts = [head, " · ".join(meta + [who])]
        if links:
            parts.append(" · ".join(f"[{_md(label)}]({_md_url(u)})" for label, u in links))
        if abstracts and clean(p.abstract):
            # Only a "<" that could open an HTML tag is escaped, so no HTML gets through while math ($x_i < y$,
            # \\alpha) stays as written for viewers that render it; a leading "#" can't make the quote a heading.
            text = _TAG_START.sub("&lt;", clean(p.abstract))
            parts.append("> " + ("\\" + text if text.startswith("#") else text))
        out.append("\n\n".join(parts) + "\n")
    return "\n".join(out)


# ---------------------------------------------------------------- BibTeX

_SUFFIX = {"jr", "sr", "ii", "iii", "iv"}
# Words that say nothing about a paper's topic, skipped when choosing its key word.
_FILLER = {"towards", "toward", "with", "from", "into", "onto", "upon", "over", "about", "beyond", "through",
           "without", "within", "when", "what", "where", "which", "while", "does", "this", "that", "these", "those",
           "their", "your"}
_PLAIN = re.compile(r"[a-z0-9]+").fullmatch  # keys must be ASCII; norm_title keeps CJK, for instance
_KEY_WORDS = 3  # most title words in a key


def _key_head(p) -> str:
    """The first author's last name and the year: lee2024."""
    names = p.authors[0].split() if p.authors else []
    while len(names) > 1 and norm_title(names[-1]) in _SUFFIX:
        names.pop()
    last = norm_title(names[-1]) if names else ""
    return f"{last if _PLAIN(last) else 'anon'}{p.year}"


def _key_words(title: str):
    """The title's words that can go in a key, in order: four or more letters, ASCII, not filler."""
    for w in map(norm_title, title.split()):
        if len(w) > 3 and w not in _FILLER and _PLAIN(w):
            yield w


def bib_key(p: Paper, words: int = 1) -> str:
    """Google Scholar style key: first author's last name, year, and the first title word of four or more
    letters that isn't filler such as "towards" (vaswani2017attention). words=2 adds the next such word."""
    return _key_head(p) + ("".join(itertools.islice(_key_words(p.title), words)) or "paper")


def _bib_keys(ps: list[Paper]) -> list[str]:
    """Unique keys that depend only on each paper, not on the list's order.

    A paper's key is bib_key(p) unless another paper in the list has the same one; then each of them adds title
    words, up to three, until they differ (lee2024learningthings, lee2024learningother). Only papers whose first
    three key words are the same get b, c, ... after the first by id.
    """
    n = [1] * len(ps)
    keys = [bib_key(p) for p in ps]
    words: dict[int, tuple[str, ...]] = {}  # the key words a key may use, only for papers that share a key

    def all_words(i: int) -> tuple[str, ...]:
        if i not in words:
            words[i] = tuple(itertools.islice(_key_words(ps[i].title), _KEY_WORDS))
        return words[i]

    groups: dict[str, list[int]] = {}
    for i, k in enumerate(keys):
        groups.setdefault(k, []).append(i)
    check = set(groups)
    while check:  # every round, all the papers that still share a key and can be told apart take one more word
        grow = [i for k in check if len(g := groups[k]) > 1 and len({all_words(j) for j in g}) > 1
                for i in g if n[i] < len(all_words(i))]
        check = set()
        for i in grow:
            groups[keys[i]].remove(i)
            n[i] += 1
            keys[i] = bib_key(ps[i], n[i])
            groups.setdefault(keys[i], []).append(i)
            check.add(keys[i])
    used = set(keys)
    for k, idx in groups.items():  # the same key words: the same title, or nearly
        if len(idx) < 2:
            continue
        suffixes = (chr(98 + n) if n < 25 else str(n + 2) for n in itertools.count())  # b ... z, 27, 28 ...
        for i in sorted(idx, key=lambda i: (ps[i].id, ps[i].title))[1:]:
            keys[i] = next(f"{k}{c}" for c in suffixes if f"{k}{c}" not in used)
            used.add(keys[i])
    return keys


_BIB_SPECIAL = re.compile(r"[\\&%#_$~^{}]")


def bib_escape(s: str) -> str:
    """Escape text for a BibTeX value, leaving $math$ alone."""
    if not _BIB_SPECIAL.search(s or ""):
        return s or ""
    parts = re.split(r"(?<!\\)(\$[^$]+\$)", s)
    for i in range(0, len(parts), 2):
        t = re.sub(r"\\(?![&%#_$])", r"\\textbackslash{}", parts[i])
        t = re.sub(r"(?<!\\)([&%#_$])", r"\\\1", t)
        t = t.replace("~", r"\textasciitilde{}").replace("^", r"\textasciicircum{}")
        parts[i] = t
    s = "".join(parts)
    if "{" not in s and "}" not in s:
        return s
    depth = 0
    for c in s:  # unbalanced braces would end the field early: drop them all
        depth += (c == "{") - (c == "}")
        if depth < 0:
            break
    return s if depth == 0 else s.replace("{", "").replace("}", "")


def _bib_entries(ps: list[Paper]) -> list[str]:
    """One BibTeX entry per paper, with keys unique across the list."""
    out = []
    for p, key in zip(ps, _bib_keys(ps)):
        where = proceedings(p)
        fields = {"title": "{" + bib_escape(p.title) + "}", "author": bib_escape(" and ".join(p.authors))}
        if where:
            kind = "inproceedings"
            fields.update({k: bib_escape(v) for k, v in where.items() if k != "volume"})
        else:  # a citing work from elsewhere (journal, arXiv, ...)
            kind = "misc"
            fields["howpublished"] = bib_escape(p.venue) or "Unknown"
        if where.get("volume"):
            fields["volume"] = where["volume"]
        fields["year"] = str(p.year)
        fields["doi"] = getattr(p, "doi", "")
        fields["url"] = safe_url(p.url)  # never javascript: or the like, even from odd data
        body = ",\n".join(f"  {k} = {{{v}}}" for k, v in fields.items() if v)
        out.append(f"@{kind}{{{key},\n{body}\n}}\n")
    return out


def as_bibtex(ps: list[Paper]) -> str:
    """BibTeX entries with unique keys: @inproceedings for the conferences, @misc for anything else."""
    ps = _safe(ps)
    return "\n".join(_bib_entries(ps))


# ---------------------------------------------------------------- RIS (Zotero, EndNote, Mendeley)

def as_ris(ps: list[Paper]) -> str:
    """RIS records (CPAPER for the conferences, GEN for anything else)."""
    ps = _safe(ps)
    out = []
    for p in ps:
        where = proceedings(p)
        lines = [("TY", "CPAPER" if where else "GEN"), ("TI", p.title)]
        for name in p.authors:
            first, last, suffix = split_name(name)
            lines.append(("AU", ", ".join(x for x in (last, first, suffix) if x)))
        lines += [("PY", str(p.year or "")), ("T2", where.get("booktitle") or p.venue),
                  ("PB", where.get("publisher", "")), ("VL", where.get("volume", "")),
                  ("AB", " ".join((p.abstract or "").split())), ("DO", getattr(p, "doi", "")), ("UR", safe_url(p.url))]
        if safe_url(p.pdf) and p.pdf != p.url:
            lines.append(("L1", p.pdf))
        out.append("".join(f"{tag}  - {val}\n" for tag, val in lines if val) + "ER  - \n")
    return "\n".join(out)


# ---------------------------------------------------------------- plain text

def as_text(ps: list[Paper], query: str = "", style: str = "cards") -> str:
    """Cards in plain text: venue and year, title, authors, abstract snippet, links. display.show prints them
    with colors and clickable links."""
    ps = _safe(ps)
    return render(ps, query=query, style=style, numbered=False)


def trend_text(rows: list[tuple[str, int, int, int]]) -> str:
    """Store.trend() rows as a table: a row per year, a column per venue, each cell 'matches share%'."""
    venues = list(dict.fromkeys(r[0] for r in rows))
    years = sorted({r[1] for r in rows})
    cell = {(v, y): (n, total) for v, y, n, total in rows}
    cols = venues + (["all"] if len(venues) > 1 else [])
    for y in years:
        got = [cell[v, y] for v in venues if (v, y) in cell]
        cell["all", y] = (sum(n for n, _ in got), sum(t for _, t in got))
    def show(v, y):
        n, total = cell.get((v, y), (0, 0))
        return f"{n:,} {share_text(n, total, 1, 4)}" if total else "-"

    width = max([16] + [len(v) + 2 for v in cols])
    lines = ["year" + "".join(f"{v:>{width}}" for v in cols)]
    lines += [f"{y:<4}" + "".join(f"{show(v, y):>{width}}" for v in cols) for y in years]
    return "\n".join(lines) + "\n"


def share_text(n: int, total: int, decimals: int = 1, width: int = 0) -> str:
    """n of total as a percentage, never "0.0%" for a nonzero n: "<0.1%" instead."""
    share = 100 * n / total
    if 0 < share < 0.5 / 10 ** decimals:
        return f"<{10 ** -decimals:.{decimals}f}%".rjust(width + 1)
    return f"{share:{width}.{decimals}f}%"


def trend_json(rows: list[tuple[str, int, int, int]]) -> str:
    """Store.trend() rows as JSON: venue, year, matching papers, all papers and share (a fraction, None without
    papers)."""
    return json.dumps([{"venue": v, "year": y, "matches": n, "papers": t, "share": round(n / t, 6) if t else None}
                       for v, y, n, t in rows], indent=2) + "\n"


def trend_csv(rows: list[tuple[str, int, int, int]]) -> str:
    """Store.trend() rows as CSV: venue, year, papers (matching), total and share (a fraction)."""
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(["venue", "year", "papers", "total", "share"])
    w.writerows((v, y, n, t, f"{n / t:.4f}" if t else "") for v, y, n, t in rows)
    return buf.getvalue()


FORMATS = {"text": as_text, "json": as_json, "jsonl": as_jsonl, "csv": as_csv, "bibtex": as_bibtex, "ris": as_ris,
           "md": as_md, "html": as_html}
# When several extensions share a format, the last one is what the web page names its downloads.
EXTENSIONS = {".json": "json", ".jsonl": "jsonl", ".csv": "csv", ".bib": "bibtex", ".ris": "ris", ".markdown": "md",
              ".md": "md", ".txt": "text", ".htm": "html", ".html": "html"}


def format_papers(fmt: str, ps: list[Paper], query: str = "", author: str = "") -> str:
    """Papers in one of FORMATS. The text and html formats also use the query and author: html highlights them
    and titles the page after the query; text picks the abstract snippet around the matches."""
    ps = _safe(ps)
    if fmt == "html":
        return as_html(ps, query=query, author=author)
    if fmt == "text":
        return as_text(ps, query=query)
    return FORMATS[fmt](ps)
