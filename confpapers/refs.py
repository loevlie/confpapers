"""Reference lists: titles and ids to stored papers, reading .bib files, and adding to them.

    resolve(store, ["Attention Is All You Need", "10.18653/v1/2024.emnlp-main.1"])  -> [Match, ...]
    get(store, ["ICLR-2023/11003", "https://aclanthology.org/2024.emnlp-main.1/", "vaswani2017attention"])
        -> [Paper | None, ...]
    read_bib("refs.bib") -> [Entry, ...];  missing(papers, entries) -> the papers the file doesn't have
    append_bib("refs.bib", papers) adds only the new ones, under keys the file doesn't use yet.

Everything here reads the local store only; nothing goes online.
"""
from __future__ import annotations

import difflib
import json
import os
import re
import tempfile
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path

from .citations import _link, _loose, _people, _same_people
from .sources import VENUES, Paper, venue_name
from .text import bib_names, delatex, norm_title, parse_years, squash

CLOSE = 0.88   # title similarity of a close match, as in citations._Pool.near
COMMON = 2000  # titles a word may be in and still count as rare, as in _Pool.near
CANDIDATES = 200  # stored titles compared with each query, the best by the search index's ranking
HINT = 0.6     # similarity of "did you mean" candidates: difflib.get_close_matches' default cutoff
_STOP = frozenset("a an and are as at by for from in is of on or the to towards via with".split())  # citations._STOP
_TEX = re.compile(r"\\[A-Za-z]+")


@dataclass
class Match:
    """What one item of a list resolved to.

    level is "exact" for the same title (ignoring case, accents, punctuation and LaTeX markup) or the same id, DOI
    or link; "close" for a near-identical title, or the same title with or without its subtitle, worth a look;
    "none" for no paper. candidates holds other likely papers, best first, when unsure."""
    query: str
    paper: Paper | None = None
    level: str = "none"
    score: float = 0.0
    candidates: list[Paper] = field(default_factory=list)
    key: str = ""  # the cite key, when the item was a .bib entry


@dataclass
class Entry:
    """A BibTeX entry: key, plain-text title, bare lowercase DOI and URL. fields has every field as written
    (lowercase names, outer braces or quotes removed, @string macros expanded)."""
    key: str
    title: str = ""
    doi: str = ""
    url: str = ""
    kind: str = ""
    fields: dict[str, str] = field(default_factory=dict)


# ---------------------------------------------------------------- ids, DOIs and links

_DOI = re.compile(r"(?:doi:\s*|https?://(?:dx\.)?doi\.org/)?(10\.\d{4,9}/\S+)", re.I)
_ARXIV = re.compile(r"(?:arxiv:\s*|https?://(?:www\.|export\.)?arxiv\.org/(?:abs|pdf)/)?(\d{4}\.\d{4,5})(?:v\d+)?"
                    r"(?:\.pdf)?/?", re.I)
_STORED = re.compile(r"([A-Za-z-]+)-(\d{4})/(\S+)")
_CITE_KEY = re.compile(r"([a-z]+)(\d{4})([a-z0-9]+)")  # export.bib_key: last name, year, title words
_NIPS = re.compile(r"(?:papers|proceedings)\.(?:nips|neurips)\.cc/paper(?:_files/paper)?/(\d{4})/(?:hash|file)/"
                   r"([0-9a-f]{32})-")
# The sites stored links point to, and the venues whose papers can link there: a link elsewhere can't be stored.
_HOSTS = {"mlr.press": ["ICML"], "githubusercontent.com": ["ICML"], "thecvf.com": ["CVPR", "ICCV"],
          "ecva.net": ["ECCV"], "aclanthology.org": ["EMNLP", "EMNLP-Findings"], "neurips.cc": ["NeurIPS"],
          "nips.cc": ["NeurIPS"], "iclr.cc": ["ICLR"], "openreview.net": ["ICLR", "NeurIPS"], "arxiv.org": VENUES}


def identify(text: str) -> tuple[str, str] | None:
    """("id" | "doi" | "link" | "key", value) for a stored id, DOI, URL (an arXiv id becomes its arXiv link) or a
    BibTeX key as confpapers writes them (vaswani2017attention); None for anything else, such as a title."""
    s = text.strip()
    if m := _ARXIV.fullmatch(s):
        return "link", f"https://arxiv.org/abs/{m[1]}"
    if m := _DOI.fullmatch(s):
        return "doi", m[1].rstrip(".").lower()
    if re.fullmatch(r"https?://\S+", s, re.I):
        return "link", s
    if re.fullmatch(r"(?:www\.)?[a-z0-9-]+(?:\.[a-z0-9-]+)+/\S*", s, re.I):  # a URL without https://
        return "link", "https://" + s
    if m := _STORED.fullmatch(s):
        try:
            return "id", f"{venue_name(m[1])}-{m[2]}/{m[3]}"
        except ValueError:
            return None
    if _CITE_KEY.fullmatch(s):
        return "key", s
    return None


def norm_link(url: str) -> str:
    """A paper URL in comparable form (citations._link: no scheme or www, ACL DOI links as anthology pages), also
    without fragment; an OpenReview link as its forum id, an arXiv link as its abstract page without version."""
    u = _link(url.split("#", 1)[0].strip())
    if u.startswith("openreview.net/") and (m := re.search(r"[?&]id=([^&]+)", u)):
        return f"openreview.net/forum?id={m[1]}"
    if m := re.fullmatch(r"(?:export\.)?arxiv\.org/abs/(\d{4}\.\d{4,5})(?:v\d+)?(?:\.pdf)?", u):
        return f"arxiv.org/abs/{m[1]}"
    return u


def _tail(url: str) -> str:
    """The end of a link, the same for every form norm_link equates: a cheap first test."""
    t = url.partition("#")[0].rstrip("/").rpartition("/")[2].lower().partition("&")[0].removesuffix(".pdf")
    if t.startswith("pdf?id="):
        return "forum" + t[3:]
    return _VERSION.sub("", t) if t[-1:].isdigit() else t


_VERSION = re.compile(r"v\d+$")


def _doi_link(doi: str) -> str:
    return norm_link("https://doi.org/" + doi) if doi else ""


def _chunked(db, sql: str, values, extra: list = ()) -> list[tuple]:
    """Rows of sql, whose {} takes up to 500 of values at a time, followed by the extra arguments."""
    values, out = list(values), []
    for i in range(0, len(values), 500):
        chunk = values[i:i + 500]
        out += db.execute(sql.format(",".join("?" * len(chunk))), chunk + list(extra)).fetchall()
    return out


def get(store, ids: list[str]) -> list[Paper | None]:
    """The stored paper for each id, in order (None where there's none). An id can be a stored id
    ("ICLR-2023/11003"), a DOI (bare, doi:... or https://doi.org/...), an official paper URL (proceedings page or
    PDF, ACL Anthology, OpenReview, neurips.cc), an arXiv id or URL where the store has the paper's arXiv link, or
    a BibTeX key confpapers writes (vaswani2017attention) when exactly one stored paper has it (see by_cite_key)."""
    kinds = [identify(s) for s in ids]
    found: dict[int, str] = {}  # index -> stored id
    links: dict[str, list[int]] = {}  # normalised link -> indexes
    for i, k in enumerate(kinds):
        if not k or k[0] == "key":  # maybe an id exactly as stored
            found[i] = ids[i].strip()
        elif k[0] == "id":
            found[i] = k[1]
        else:
            if m := _NIPS.search(k[1]):  # papers.nips.cc and proceedings.neurips.cc links name the same paper
                found[i] = f"NeurIPS-{m[1]}/{m[2]}"
            links.setdefault(_doi_link(k[1]) if k[0] == "doi" else norm_link(k[1]), []).append(i)
    if dois := {k[1] for k in kinds if k and k[0] == "doi"}:
        by_doi = {d: pid for pid, d in _chunked(store.db, "SELECT id, lower(doi) FROM papers WHERE doi <> '' AND "
                                                          "lower(doi) IN ({})", dois)}
        for i, k in enumerate(kinds):
            if k and k[0] == "doi" and k[1] in by_doi:
                found.setdefault(i, by_doi[k[1]])
    papers = {p.id: p for p in store.by_ids(set(found.values()))}
    found = {i: pid for i, pid in found.items() if pid in papers}  # an id derived from a link may not be stored
    if todo := {k: v for k, v in links.items() if any(i not in found for i in v)}:
        for k, pid in _by_links(store.db, todo).items():
            for i in todo[k]:
                found.setdefault(i, pid)
        papers.update((p.id, p) for p in store.by_ids(set(found.values()) - set(papers)))
    for i, k in enumerate(kinds):
        if k and k[0] == "key" and i not in found and len(got := by_cite_key(store, k[1])) == 1:
            found[i] = got[0].id
            papers[got[0].id] = got[0]
    return [papers.get(found.get(i, "")) for i in range(len(ids))]


def by_cite_key(store, key: str) -> list[Paper]:
    """The stored papers whose BibTeX key, as confpapers writes it for the paper on its own, is key: first author's
    last name, year and first title word (export.bib_key), or its next title words too, as when keys clash in one
    file. A letter added to tell two keys apart (lee2024learningb) depends on the file, so it matches nothing."""
    from .export import bib_key
    m = _CITE_KEY.fullmatch(key.strip())
    if not m:
        return []
    sql, args = "SELECT id, title, authors FROM papers WHERE year = ?", [int(m[2])]
    if m[3] != "paper":  # the first title word's first four letters are in the title key
        sql, args = sql + " AND instr(tkey, ?) > 0", args + [m[3][:4]]
    year, hits = int(m[2]), []
    for pid, title, authors in store.db.execute(sql, args):
        p = Paper("", year, title, json.loads(authors or "[]"))
        if any(bib_key(p, n) == m[0] for n in (1, 2, 3)):
            hits.append(pid)
    return store.by_ids(hits)


def _by_links(db, wanted) -> dict[str, str]:
    """Normalised link -> id of the stored paper with that page, PDF or abstract page. Reads only the venues the
    links' sites host (every venue for other sites) and compares link endings before whole links."""
    venues: set[str] = set()
    for k in wanted:
        host = k.split("/", 1)[0]
        if host != "arxiv.org":  # any venue may link to arXiv, but few papers do: those are found below
            venues.update(next((vs for h, vs in _HOSTS.items() if host == h or host.endswith("." + h)), ()))
    where = [f"venue IN ({','.join('?' * len(venues))})"] if venues else []
    if any(k.startswith("arxiv.org/") for k in wanted):
        where.append("url LIKE '%arxiv.org/%' OR pdf LIKE '%arxiv.org/%'")
    if not where:
        return {}
    tails, out = {_tail(k) for k in wanted}, {}
    for pid, *urls in db.execute(f"SELECT id, url, pdf, page FROM papers WHERE {' OR '.join(where)}", sorted(venues)):
        for u in urls:
            if u and _tail(u) in tails and (k := norm_link(u)) in wanted:
                out.setdefault(k, pid)
    return out


# ---------------------------------------------------------------- titles

_GREEK = {unicodedata.name(c).split()[-1].lower(): c for c in map(chr, range(0x3B1, 0x3CA)) if c != "\u03c2"}
_LATEX_GREEK = re.compile(r"\\(?:var)?(" + "|".join(_GREEK) + r")(?![A-Za-z])", re.I)


def _symbols(title: str) -> str:
    """What norm_title drops but tells papers apart: + and # ("Hyperbolic Neural Networks++" is another paper)
    and Greek letters, written as such or in LaTeX ("PixArt-$\\Sigma$" is "PixArt-Σ", not "PixArt-α")."""
    if title.isascii() and "\\" not in title:
        return "".join(c for c in title if c in "+#")
    t = unicodedata.normalize("NFKC", _LATEX_GREEK.sub(lambda m: _GREEK[m[1].lower()], title)).lower()
    return "".join(c for c in t if c in "+#" or "\u03b1" <= c <= "\u03c9")


def _head(title: str) -> str:
    """The title before its subtitle ("LoRA" for "LoRA: Low-Rank Adaptation of ..."), or "" if it has none."""
    m = re.match(r"(.+?)(?::| [-–—] )\s*\S", title)
    return m[1] if m and len(norm_title(m[1])) >= 4 else ""


def clean_title(line: str) -> str:
    """A title the way people paste it: no list marker ("1.", "-", "[3]"), surrounding quotes or final full stop,
    LaTeX accents and braces as text."""
    s = re.sub(r"^(?:[-*•]\s+|\[\d+\]\s*|\d+[.)]\s+)", "", squash(line))
    s = s.strip("\"'“”‘’` ")
    if "\\" in s or "{" in s:
        s = delatex(s)
    return s[:-1] if s.endswith(".") and not s.endswith("..") else s


def _tokens(title: str) -> list[str]:
    """The title's words in order, lowercase ASCII, without LaTeX commands and filler words."""
    s = unicodedata.normalize("NFKD", _TEX.sub(" ", title)).lower()
    return [w for w in re.findall(r"[a-z0-9]+", s) if w not in _STOP]


def _words(title: str) -> list[str]:
    return list(dict.fromkeys(_tokens(title)))


def _title_df(db, words: list[str]) -> dict[str, int]:
    """How many stored titles have each word, stemmed the way the search index stems it ("nets" counts "net")."""
    if not words:
        return {}
    db.execute("CREATE VIRTUAL TABLE IF NOT EXISTS temp.refs_q USING fts5(w, "
               "tokenize='porter unicode61 remove_diacritics 2')")
    db.execute("CREATE VIRTUAL TABLE IF NOT EXISTS temp.refs_terms USING fts5vocab(temp, refs_q, 'instance')")
    db.execute("CREATE VIRTUAL TABLE IF NOT EXISTS temp.refs_vocab USING fts5vocab(main, fts, 'col')")
    with db:  # writes only to the in-memory temp database
        db.execute("DELETE FROM temp.refs_q")
        db.executemany("INSERT INTO temp.refs_q(rowid, w) VALUES (?, ?)", enumerate(words))
        rows = db.execute("SELECT m.doc, v.doc FROM temp.refs_terms m JOIN temp.refs_vocab v "
                          "ON v.term = m.term AND v.col = 'title'").fetchall()
    return {words[i]: df for i, df in rows}


def _candidate_query(words: list[str], df: dict[str, int]) -> str:
    """FTS query for stored titles that may be near-identical to one with these words: two of its three rarest
    words, as _Pool.near asks (or its one word)."""
    rare = [f'"{w}"' for w in sorted((w for w in words if df.get(w)), key=df.__getitem__)[:3]]
    if len(rare) < 2:
        return "{title} : " + rare[0] if rare else ""
    return "{title} : (" + " OR ".join(f"({a} AND {b})" for j, a in enumerate(rare) for b in rare[j + 1:]) + ")"


def _scope(venues, years) -> tuple[str, list]:
    vs = [] if venues is None else [venues] if isinstance(venues, str) else list(venues)
    vs = list(VENUES) if any(str(v).strip().lower() == "all" for v in vs) else [venue_name(v) for v in vs]
    where, args = "", []
    for col, vals in (("venue", vs), ("year", parse_years(years))):
        if vals:
            where += f" AND p.{col} IN ({','.join('?' * len(vals))})"
            args += vals
    return where, args


def _first(venue: str, year: int) -> tuple:
    """Among papers with the same title, the first published (then by venue order) is most likely the one meant."""
    return year, VENUES.index(venue) if venue in VENUES else len(VENUES)


def resolve(store, titles: list, *, venues=None, years=None) -> list[Match]:
    """A Match for each item, in order.

    Items are titles; stored ids, DOIs, paper URLs, arXiv ids and BibTeX keys (found with get(), exact when found);
    or Entry objects from read_bib (their DOI or URL first, then their title). venues and years limit which stored
    papers a title can match.

    exact: the same title ignoring case, accents, punctuation and LaTeX markup (not + or #). If several stored
    papers have it, the earliest, with the others as candidates.
    close: a title at least 88% similar that shares the query's rarest words, or the same title with or without a
    subtitle when only one stored paper fits. Never exact, so a list can show what to check.
    """
    out = [Match(t.title, key=t.key) if isinstance(t, Entry) else Match(str(t)) for t in titles]
    ids = [(i, x) for i, t in enumerate(titles) for x in ((t.doi, t.url) if isinstance(t, Entry) else (str(t),)) if x]
    for (i, _), p in zip(ids, get(store, [x for _, x in ids]) if ids else []):
        if p is not None and out[i].paper is None:
            out[i].paper, out[i].level, out[i].score = p, "exact", 1.0
    todo = {i: clean_title(t.title if isinstance(t, Entry) else str(t)) for i, t in enumerate(titles)
            if out[i].paper is None and (isinstance(t, Entry) or (identify(str(t)) or ("key",))[0] == "key")}
    todo = {i: q for i, q in todo.items() if norm_title(q)}
    if not todo:
        return out
    where, args = _scope(venues, years)
    sql = "SELECT p.id, p.tkey, p.title, p.venue, p.year FROM papers p WHERE "
    keys = {k for q in todo.values() for k in (norm_title(q), _loose(q))}
    rows = _chunked(store.db, sql + "p.tkey IN ({})" + where, keys, args)
    rows += store.db.execute(sql + "instr(p.title, '\\') > 0" + where, args).fetchall()  # LaTeX in the title
    by_key: dict[str, dict[str, tuple]] = {}
    for pid, tkey, title, venue, year in rows:
        for k in (tkey, _loose(title)):
            by_key.setdefault(k, {})[pid] = (title, venue, year)
    picks = {}
    for i, q in todo.items():
        same = {pid: r for k in (norm_title(q), _loose(q)) for pid, r in by_key.get(k, {}).items()
                if _symbols(r[0]) == _symbols(q)}
        if same:
            picks[i] = sorted(same, key=lambda pid: (_first(*same[pid][1:]), pid))
    papers = {p.id: p for p in store.by_ids({pid for v in picks.values() for pid in v})}
    for i, pids in picks.items():
        out[i].paper, out[i].level, out[i].score = papers[pids[0]], "exact", 1.0
        out[i].candidates = [papers[pid] for pid in pids[1:]]
        del todo[i]
    if todo:
        people = {i: _people(bib_names(delatex(titles[i].fields.get("author", "")))) for i in todo
                  if isinstance(titles[i], Entry) and titles[i].fields.get("author")}
        _close(store, todo, out, where, args, people)
    return out


def _same_words(a: str, b: str) -> bool:
    """Whether two titles have the same words in the same order, each spelled alike (a plural, a typo, British
    spelling: four letters in five the same), ignoring punctuation, spacing and filler words. "Generative
    Adversarial Networks" isn't "Generative Adversarial Nets", nor "Stacked Generative Adversarial Networks"."""
    wa, wb = _tokens(a), _tokens(b)
    return "".join(wa) == "".join(wb) or len(wa) == len(wb) and all(
        x == y or difflib.SequenceMatcher(None, x, y).ratio() >= 0.8 for x, y in zip(wa, wb))


def _close(store, todo: dict[int, str], out: list[Match], where: str, args: list, people: dict[int, set]) -> None:
    """Close matches and candidates for the titles left (index -> title), among stored titles the search index
    finds for the title and, if it has a subtitle, for its main title.

    Close: at least 88% similar (as citations._Pool.near) with the same words (_same_words), or, for a .bib entry
    with authors, with half the same authors as well (as citations.match). Or one side is the other without its
    subtitle, the shorter one has a rare word, and only one stored paper fits.
    """
    db = store.db
    forms = {i: [q] + ([h] if (h := _head(q)) else []) for i, q in todo.items()}
    words = {i: [_words(t) for t in ts] for i, ts in forms.items()}
    df = _title_df(db, sorted({w for ws in words.values() for w_ in ws for w in w_}))
    rare = lambda t: any(0 < df.get(w, 0) <= COMMON for w in _words(t))
    sql = (f"SELECT p.id, p.title FROM papers p JOIN fts ON fts.rowid = p.rid WHERE fts MATCH ?{where} "
           f"ORDER BY bm25(fts, 1, 0, 0) LIMIT {CANDIDATES}")
    sm = difflib.SequenceMatcher(None, autojunk=False)
    starts = f"SELECT p.id, p.title FROM papers p JOIN fts ON fts.rowid = p.rid WHERE fts MATCH ?{where} LIMIT 1000"
    heads: dict[str, list[int]] = {}
    for i, ts in forms.items():
        for h in ts[1:]:
            heads.setdefault(norm_title(h), []).append(i)
    by_head: dict[int, list[tuple[str, str]]] = {}  # stored titles that are a query's main title, all of them
    for pid, title, tkey in _chunked(db, "SELECT p.id, p.title, p.tkey FROM papers p WHERE p.tkey IN ({})" + where,
                                     heads, args):
        for i in heads[tkey]:
            by_head.setdefault(i, []).append((pid, title))
    ranked: dict[int, list[tuple[float, bool, str, str]]] = {}  # (similarity, subtitle match, id, title)
    for i, q in todo.items():
        cands = dict(by_head.get(i, []))
        for ws in words[i]:
            if match := _candidate_query(ws, df):
                cands.update(db.execute(sql, [match] + args).fetchall())
        # every stored title that starts with this one, so a title without its subtitle is found if it's unique
        cands.update(db.execute(starts, ['{title} : ^"' + _TEX.sub(" ", q).replace('"', " ") + '"'] + args))
        k, head, sym = _loose(q), _loose(_head(q)), _symbols(q)
        k_rare, head = rare(q), head if head and rare(_head(q)) else None  # too common to stand for a paper
        sm.set_seq2(k)
        rough = []  # (upper bound of the similarity, subtitle match, id, title)
        for pid, title in cands.items():
            if _symbols(title) != sym:
                continue
            k2 = _loose(title)
            sm.set_seq1(k2)
            sub = (k_rare and k == _loose(_head(title))) or head == k2
            if sub or (sm.real_quick_ratio() >= HINT and (r := sm.quick_ratio()) >= HINT):
                rough.append((1.0 if sub else r, bool(sub), pid, title))
        ranked[i] = []
        for _, sub, pid, title in sorted(rough, key=lambda s: -s[0])[:30]:  # the exact ratio only for the likeliest
            sm.set_seq1(_loose(title))
            ranked[i].append((round(sm.ratio(), 3), sub, pid, title))
        ranked[i].sort(key=lambda s: (-s[0], s[2]))
    authors = {}
    if people:  # stored authors of the near titles, for .bib entries with authors
        near = {pid for i in people for r, _, pid, _ in ranked.get(i, []) if r >= CLOSE}
        authors = {p.id: _people(p.authors) for p in store.by_ids(near)}
    picks: dict[int, tuple[float, str | None, list[str]]] = {}
    for i, rows in ranked.items():
        near = [(r, pid) for r, _, pid, title in rows if r >= CLOSE and (
            _same_words(todo[i], title) or _same_people(people.get(i, set()), authors.get(pid, set())))]
        sub = [(r, pid) for r, s, pid, _ in rows if s]
        score, pick = (near or sub)[0] if near or len(sub) == 1 else (0.0, None)
        picks[i] = score, pick, [pid for r, s, pid, _ in rows if (r >= HINT or s) and pid != pick][:3]
    papers = {p.id: p for p in store.by_ids({pid for _, pick, more in picks.values() for pid in [pick, *more]})}
    for i, (score, pick, more) in picks.items():
        if pick:
            out[i].paper, out[i].level, out[i].score = papers[pick], "close", score
        out[i].candidates = [papers[pid] for pid in more]


# ---------------------------------------------------------------- BibTeX files

_MONTHS = {m: m.capitalize() for m in "january february march april may june july august september october november "
                                     "december".split()}
_MONTHS.update({m[:3]: name for m, name in _MONTHS.items()})
_AT = re.compile(r"@\s*([A-Za-z]+)\s*([{(])")
_NAME = re.compile(r"\s*([^\s=,{}()\"#%]+)\s*=", re.S)
_KEY = re.compile(r"\s*([^,\s{}()]*)")
_WORD = re.compile(r"[^\s,#{}()\"=%]+")


class _Bad(ValueError):
    pass


def parse_bib(text: str) -> list[Entry]:
    """The entries of BibTeX text, as written by Zotero, Better BibTeX, Google Scholar, JabRef or confpapers:
    {braced} and "quoted" values, # concatenation, @string macros (and month names), @comment and @preamble,
    entries in (parentheses), % comment lines. A broken entry is skipped; the rest are still read."""
    strings, out, pos = dict(_MONTHS), [], 0
    while (at := text.find("@", pos)) != -1:
        pos = at + 1
        line = text[text.rfind("\n", 0, at) + 1:at]
        if line.lstrip().startswith("%") or not (m := _AT.match(text, at)):
            continue
        kind, close = m[1].lower(), "}" if m[2] == "{" else ")"
        try:
            if kind in ("comment", "preamble"):
                pos = _group(text, m.end() - 1)
            elif kind == "string":
                name, value, j = _field(text, m.end(), strings)
                strings[name] = value
                pos = _expect(text, j, close)
            else:
                head = _KEY.match(text, m.end())
                key, j = head[1], head.end()
                fields: dict[str, str] = {}
                while (j := _skip(text, j, ",")) < len(text) and text[j] != close:
                    name, value, j = _field(text, j, strings)
                    fields.setdefault(name, value)
                pos = _expect(text, j, close)
                out.append(_entry(kind, key, fields))
        except _Bad:
            continue  # look for the next entry after this "@"
    return out


def read_bib(path) -> list[Entry]:
    """parse_bib() of a file (UTF-8; a byte-order mark or a stray non-UTF-8 byte doesn't stop it)."""
    return parse_bib(Path(path).expanduser().read_text(encoding="utf-8-sig", errors="replace"))


def _skip(text: str, j: int, chars: str = "") -> int:
    """Past whitespace, % comment lines and any of chars."""
    while j < len(text):
        if text[j].isspace() or text[j] in chars:
            j += 1
        elif text[j] == "%":
            k = text.find("\n", j)
            j = len(text) if k == -1 else k + 1
        else:
            break
    return j


def _expect(text: str, j: int, char: str) -> int:
    j = _skip(text, j)
    if j >= len(text) or text[j] != char:
        raise _Bad(f"expected {char!r} at {j}")
    return j + 1


def _group(text: str, j: int) -> int:
    """Index just past the balanced {...} or (...) starting at text[j]; backslash-escaped braces don't count."""
    open_, close = text[j], "}" if text[j] == "{" else ")"
    depth, k = 0, j
    while k < len(text):
        c = text[k]
        if c == "\\":
            k += 2
            continue
        depth += (c == open_) - (c == close)
        k += 1
        if depth == 0:
            return k
    raise _Bad("unbalanced")


def _field(text: str, j: int, strings: dict[str, str]) -> tuple[str, str, int]:
    """name = value # value ..., returning (lowercase name, value, index after it)."""
    m = _NAME.match(text, j)
    if not m:
        raise _Bad(f"expected a field at {j}")
    parts, j = [], m.end()
    while True:
        j = _skip(text, j)
        c = text[j] if j < len(text) else ""
        if c == "{":
            k = _group(text, j)
            parts.append(text[j + 1:k - 1])
        elif c == '"':
            k, depth = j + 1, 0
            while k < len(text) and not (text[k] == '"' and depth == 0):
                depth += (text[k] == "{") - (text[k] == "}") if text[k - 1] != "\\" else 0
                k += 1
            if k >= len(text):
                raise _Bad("unterminated quote")
            parts.append(text[j + 1:k])
            k += 1
        elif w := _WORD.match(text, j):
            k = w.end()
            parts.append(w[0] if w[0].isdigit() else strings.get(w[0].lower(), ""))
        else:
            raise _Bad(f"expected a value at {j}")
        j = _skip(text, k)
        if j < len(text) and text[j] == "#":
            j += 1
            continue
        return m[1].lower(), "".join(parts), j


def _plain(value: str) -> str:
    """A URL or DOI field as text: no braces, \\_ as _, \\url{...} unwrapped."""
    value = re.sub(r"\\url\s*\{([^{}]*)\}", r"\1", value)
    return squash(re.sub(r"\\([_%#&$~])", r"\1", value).replace("{", "").replace("}", ""))


def _entry(kind: str, key: str, fields: dict[str, str]) -> Entry:
    url = _plain(fields.get("url", ""))
    if not url:  # \url{...} in howpublished or note; an arXiv eprint (Better BibTeX, Google Scholar's journal field)
        loose = " ".join(fields.get(f, "") for f in ("howpublished", "note", "eprint", "journal", "archiveprefix",
                                                    "eprinttype"))
        if m := re.search(r"\\url\s*\{([^{}]+)\}", loose):
            url = _plain(m[1])
        elif (m := re.search(r"(?<![\d.])(\d{4}\.\d{4,5})(?:v\d+)?", loose)) and re.search(r"arxiv", loose, re.I):
            url = f"https://arxiv.org/abs/{m[1]}"
    doi = _plain(fields.get("doi", ""))
    if not (m := _DOI.search(doi or url)):
        doi = ""
    else:
        doi = m[1].rstrip(".").lower()
    return Entry(key, delatex(fields.get("title", "")), doi, url, kind, fields)


# ---------------------------------------------------------------- what a .bib already has

def _title_keys(title: str, raw: str = "") -> set[str]:
    """Keys under which two titles are the same paper: norm_title, and the key without LaTeX commands (of the
    title as written in the .bib, if given), each with the title's + and #."""
    return {k + _symbols(title) for k in (norm_title(title), _loose(raw or title)) if k}


def missing(papers: list[Paper], entries: list[Entry]) -> list[Paper]:
    """The papers no entry stands for: none with the same DOI, the same title (ignoring case, accents,
    punctuation and LaTeX markup), or the same paper URL (page, PDF or DOI link). In order, each paper once."""
    titles, links = set(), set()
    for e in entries:
        if e.title:
            titles |= _title_keys(e.title, e.fields.get("title", ""))
        links.update(x for x in (norm_link(e.url) if e.url else "", _doi_link(e.doi)) if x)
    out, seen = [], set()
    for p in papers:
        mine = {norm_link(u) for u in (p.url, p.pdf, p.page) if u} | ({_doi_link(p.doi)} if p.doi else set())
        if not (mine & links or _title_keys(p.title) & titles or (p.id and p.id in seen)):
            out.append(p)
            seen.add(p.id)  # the same paper twice in the list counts once
    return out


def bibtex(papers: list[Paper], keys: list[str] | None = None, taken=()) -> tuple[str, list[str]]:
    """(BibTeX, the keys used) for papers, as export.as_bibtex writes it, except that keys[i] (where given and
    not empty) replaces paper i's key, and no key is one of taken or used twice, ignoring case (as BibTeX does):
    such a key gets b, c, ... added."""
    from .export import as_bibtex
    text = as_bibtex(papers)
    heads = list(re.finditer(r"^@(\w+)\{(.*),$", text, re.M))
    if len(heads) != len(papers):  # not one header line per paper: write them one by one
        chunks = [as_bibtex([p]) for p in papers]
        text = "\n".join(chunks)
        heads, at = [], 0
        for c in chunks:
            heads.append(re.compile(r"@(\w+)\{(.*),$", re.M).match(text, at))
            at += len(c) + 1
    used = {k.lower() for k in taken}
    parts, done, last = [], [], 0
    for i, h in enumerate(heads):
        base = (keys[i] if keys and keys[i] else h[2]) or "paper"
        key = base
        for n in range(1, 10_000):
            if key.lower() not in used:
                break
            key = base + (chr(97 + n) if n < 26 else str(n + 1))
        used.add(key.lower())
        done.append(key)
        parts += [text[last:h.start(2)], key]
        last = h.end(2)
    return "".join(parts) + text[last:], done


def append_bib(path, papers: list[Paper]) -> tuple[list[Paper], list[str]]:
    """Add to a .bib file the papers it doesn't have yet (see missing), under keys it doesn't use yet. Returns
    (papers added, their keys). The file is created if needed; otherwise its text is kept byte for byte and the
    new entries go at the end (written to a temporary file first, so it is never left half-written)."""
    path = Path(path).expanduser()
    path = path.resolve() if path.is_symlink() else path  # keep a link (say, into a synced folder) a link
    old = path.read_bytes() if path.exists() else b""
    entries = parse_bib(old.decode("utf-8-sig", errors="replace"))
    new = missing(papers, entries)
    if not new:
        return [], []
    text, keys = bibtex(new, taken=[e.key for e in entries])
    if b"\r\n" in old:
        text = text.replace("\n", "\r\n")
    nl = b"\r\n" if b"\r\n" in old else b"\n"
    sep = b"" if not old.strip() else nl if old.endswith(nl + nl) else nl * (1 + (not old.endswith(nl)))
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(old + sep + text.encode("utf-8"))
        if path.exists():
            os.chmod(tmp, path.stat().st_mode & 0o7777)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    return new, keys


# ---------------------------------------------------------------- reading a list

def parse_list(text: str) -> list:
    """The items of a reference list: Entry objects if the text is BibTeX, else one title, id, DOI or URL per line
    (blank lines and lines starting with # or % are skipped; list markers and quotes are removed)."""
    if re.search(r"^\s*@\s*[A-Za-z]+\s*[{(]", text, re.M) and (entries := parse_bib(text)):
        return entries
    items = []
    for line in text.splitlines():
        s = line.strip()
        if s and s[0] not in "#%":
            items.append(s if identify(s) else clean_title(s))
    return [s for s in items if s]
