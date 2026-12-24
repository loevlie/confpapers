"""Who cited a paper, and what it cites, from OpenAlex's citation graph, cross-referenced with the local paper store.

OpenAlex bills by request: a list or filter costs 1 credit, a title search 10, a single record nothing. Without a
key a network gets 1,000 credits a day. So lookups and lists are cached in the store (table `citing`: compressed
compact rows, kept 7 days, 50 MB at most), the pages of a long list are fetched a few at a time, and a list that
would take too many requests is refused up front.
"""
from __future__ import annotations

import dataclasses
import difflib
import json
import os
import re
import time
import unicodedata
import warnings
import zlib
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import requests

from .sources import Paper, Unreachable, _openalex_abstract, http_get
from .text import bib_names, norm_title, squash

API = "https://api.openalex.org/"
# Matching against the store needs only these; a page of them is 8x smaller and 3x faster than with the rest.
_LITE = "id,display_name,publication_year,cited_by_count,doi,primary_location"
_FIELDS = _LITE + ",authorships,best_oa_location,abstract_inverted_index"
_TARGET_FIELDS = "id,display_name,publication_year,cited_by_count,primary_location,doi"
NO_KEY_CAP = 10_000  # OpenAlex pages past this need an API key (cursor paging)
PER_PAGE = 200
WORKERS = 4          # requests at a time; OpenAlex allows 10 a second without a key
MAX_REQUESTS = 100   # default limit on the requests one list may take
CACHE_DAYS = 7
CACHE_MB = 50        # the cache drops its oldest entries beyond this
budget: dict[str, int] = {}  # from the last response: credits "remaining" today, seconds until "reset"


class Ambiguous(Exception):
    """The text matched several papers, or none well. .candidates holds the closest OpenAlex works."""

    def __init__(self, message: str, candidates: list[dict]):
        super().__init__(message)
        self.candidates = candidates


class OverBudget(ValueError):
    """Fetching would take more OpenAlex requests than allowed or left today, or today's budget is spent."""


# ---------------------------------------------------------------- requests

def _get(path: str, **params) -> dict:
    """One OpenAlex request. Waits out per-second limits, server errors and dropped connections; fails at once if
    the day's budget is spent or OpenAlex can't be reached at all (sources.Unreachable)."""
    key = os.environ.get("OPENALEX_API_KEY")
    params = {**params, **({"api_key": key} if key else {})}
    for attempt in range(4):
        try:
            r = http_get(API + path, tries=1, params=params)
            break
        except Unreachable:  # http_get already tried twice; no network won't come back in a few seconds
            raise
        except requests.HTTPError as e:
            r = e.response
            wait = _seconds(r.headers.get("Retry-After"))
            if r.status_code == 429 and (_reason(r) in ("daily_budget", "not_enough_credits") or wait > 60):
                _note(r.headers)
                raise OverBudget(_spent(wait or budget.get("reset", 0))) from None
            if attempt == 3 or (r.status_code != 429 and r.status_code < 500):
                raise
            time.sleep(min(wait, 10) or 2 * (attempt + 1))
        except (requests.ConnectionError, requests.Timeout, requests.exceptions.ChunkedEncodingError):
            if attempt == 3:
                raise
            time.sleep(2 * (attempt + 1))
    _note(r.headers)
    return r.json()


def _seconds(value) -> int:
    try:
        return max(0, int(float(value)))
    except (TypeError, ValueError):
        return 0


def _reason(r: requests.Response) -> str:
    try:
        body = r.json()
        return body.get("reason") or body.get("error") or ""
    except ValueError:
        return ""


def _note(headers) -> None:
    for name, field in (("X-RateLimit-Remaining", "remaining"), ("X-RateLimit-Reset", "reset")):
        if (value := headers.get(name)) is not None and value.lstrip("-").isdigit():
            budget[field] = int(value)


def _refill(seconds: int) -> str:
    return f" It refills in {seconds // 3600}h {seconds % 3600 // 60:02d}m." if seconds else ""


def _spent(seconds: int) -> str:
    if os.environ.get("OPENALEX_API_KEY"):
        return "OpenAlex's daily budget for your key is used up." + _refill(seconds)
    return ("OpenAlex's free daily budget for your network is used up." + _refill(seconds) +
            " A free key from openalex.org, set as OPENALEX_API_KEY, has a budget of its own (10x bigger).")


def _check(needed: int, max_requests: int | None, what: str) -> None:
    """Refuse a fetch that needs more requests than max_requests (None: no limit) or than are left today."""
    if max_requests is not None and needed > max_requests:
        raise OverBudget(f"{what}: fetching them takes {needed:,} more OpenAlex requests, above the limit of "
                         f"{max_requests:,}. Narrow the years, or raise the limit (--max-requests {needed}).")
    left = budget.get("remaining")
    if left is not None and needed > left:
        raise OverBudget(f"{what}: fetching them takes {needed:,} more OpenAlex requests, but only {left:,} are left "
                         f"today.{_refill(budget.get('reset', 0))} Narrow the years"
                         + ("." if os.environ.get("OPENALEX_API_KEY") else ", or set OPENALEX_API_KEY (a free key)."))


def _parallel(fn, items: list) -> list:
    """[fn(x) for x in items], WORKERS at a time. On an error, requests not yet sent are dropped."""
    if len(items) < 2:
        return [fn(x) for x in items]
    pool = ThreadPoolExecutor(WORKERS)
    try:
        return list(pool.map(fn, items))
    finally:
        pool.shutdown(cancel_futures=True)


# ---------------------------------------------------------------- works

def short_id(work: dict) -> str:
    """The work's OpenAlex id without the URL: "W2963403868"."""
    return work["id"].rsplit("/", 1)[-1]


def venue_of(work: dict) -> str:
    """The name of the venue OpenAlex files the work under, or ""."""
    return squash(((work.get("primary_location") or {}).get("source") or {}).get("display_name") or "")


def describe(work: dict) -> str:
    """One line for a work: title (year, venue, citations) [id]."""
    bits = [str(work.get("publication_year") or "?"), venue_of(work), f"{work.get('cited_by_count', 0):,} citations"]
    return f"{work['display_name']} ({', '.join(b for b in bits if b)}) [{short_id(work)}]"


def _names(work: dict) -> list[str]:
    names = [(a.get("author") or {}).get("display_name") or "" for a in work.get("authorships") or []]
    return [bib_names(n)[0] if "," in n else n for n in names if n]


def _row(w: dict) -> dict:
    """An OpenAlex work as a compact row of what this module uses (a full record is ~20x bigger). It has
    "authors" and "abstract" only if the work was fetched with them."""
    loc, oa = w.get("primary_location") or {}, w.get("best_oa_location") or {}
    row = {"id": short_id(w), "title": squash(w.get("display_name") or ""), "year": w.get("publication_year") or 0,
           "cites": w.get("cited_by_count") or 0, "venue": venue_of(w), "url": loc.get("landing_page_url") or "",
           "doi": w.get("doi") or "", "pdf": oa.get("pdf_url") or loc.get("pdf_url") or ""}
    if "authorships" in w:
        row["authors"] = _names(w)
    if "abstract_inverted_index" in w:
        row["abstract"] = _openalex_abstract(w["abstract_inverted_index"])
    return row


def to_paper(row: dict) -> Paper:
    """A compact row (_row) as a Paper with source "openalex"."""
    return Paper(row["venue"], row["year"], row["title"], row.get("authors", []), row.get("abstract", ""), track="",
                 url=row["url"] or row["doi"] or "https://openalex.org/" + row["id"], pdf=row["pdf"],
                 source="openalex", id=row["id"], citations=row["cites"])


# ---------------------------------------------------------------- cache (table `citing` in the store)

def _fresh(store) -> str:
    """The oldest time a cache entry may have; also makes sure the table exists."""
    store.db.execute("CREATE TABLE IF NOT EXISTS citing(key TEXT PRIMARY KEY, at TEXT, total INTEGER, data TEXT)")
    return (datetime.now(timezone.utc) - timedelta(days=CACHE_DAYS)).isoformat(timespec="seconds")


def _load(store, key: str):
    """(total, data) cached under key in the last CACHE_DAYS days, or None. Entries are zlib-compressed JSON;
    an entry stored any other way is ignored here and dropped by _save."""
    row = store.db.execute("SELECT total, data FROM citing WHERE key=? AND at>?", (key, _fresh(store))).fetchone()
    return (row[0], json.loads(zlib.decompress(row[1]))) if row and isinstance(row[1], bytes) else None


def _save(store, key: str, total: int, data, keep_date: bool = False) -> None:
    """Cache data under key. Drops expired entries and any not stored as compressed JSON, then the oldest beyond
    CACHE_MB."""
    blob = zlib.compress(json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode())
    fresh = _fresh(store)
    with store.db:
        if keep_date:
            store.db.execute("UPDATE citing SET data=? WHERE key=?", (blob, key))
            return
        store.db.execute("INSERT OR REPLACE INTO citing VALUES (?,?,?,?)",
                         (key, datetime.now(timezone.utc).isoformat(timespec="seconds"), total, blob))
        store.db.execute("DELETE FROM citing WHERE at<=? OR typeof(data)<>'blob'", (fresh,))
        size, drop = 0, []
        for k, n in store.db.execute("SELECT key, length(data) FROM citing ORDER BY key=? DESC, at DESC", (key,)):
            size += n
            if size > CACHE_MB * 1_000_000 and k != key:
                drop.append((k,))
        store.db.executemany("DELETE FROM citing WHERE key=?", drop)


# ---------------------------------------------------------------- finding the paper

def _clean_search(text: str) -> str:
    return squash(re.sub(r"[,|:;!?()\[\]\"]+", " ", text))  # commas and | are filter syntax


def _title_search(title: str) -> list[dict]:
    return _get("works", filter=f"title.search:{_clean_search(title)}", per_page=25, select=_TARGET_FIELDS)["results"]


def _twins(work: dict, pool: list[dict]) -> list[dict]:
    """The work plus any other record of the same paper (preprint vs published), which splits citations.

    Same title and at most two years apart: later reprints and uploads with the title of a famous paper are not it.
    """
    key, year = norm_title(work["display_name"] or ""), work.get("publication_year") or 0
    out = {short_id(w): w for w in pool if norm_title(w["display_name"] or "") == key
           and abs((w.get("publication_year") or year) - year) <= 2}
    out[short_id(work)] = work
    return sorted(out.values(), key=lambda w: -(w.get("cited_by_count") or 0))


def find_work(text: str) -> list[dict]:
    """Records for the paper named by a title, DOI, arXiv id/URL or OpenAlex id. Raises Ambiguous."""
    text = text.strip()
    m_w = re.fullmatch(r"(?:https?://openalex\.org/)?(W\d+)", text, re.I)
    m_doi = re.search(r"(10\.\d{4,9}/\S+)$", text)
    m_arxiv = re.fullmatch(r"(?:https?://arxiv\.org/(?:abs|pdf)/)?(\d{4}\.\d{4,5})(?:v\d+)?(?:\.pdf)?", text)
    path = (f"works/{m_w[1].upper()}" if m_w else f"works/doi:{m_doi[1]}" if m_doi else
            f"works/doi:10.48550/arXiv.{m_arxiv[1]}" if m_arxiv else None)
    if path:
        try:
            work = _get(path, select=_TARGET_FIELDS)
        except requests.HTTPError as e:
            if e.response.status_code == 404:
                raise Ambiguous(f"OpenAlex has no record for {text!r}", []) from None
            raise
        return _twins(work, _title_search(work["display_name"]))

    hits = _title_search(text)
    key = norm_title(text)
    scored = sorted(hits, key=lambda w: (-difflib.SequenceMatcher(None, key, norm_title(w["display_name"] or "")).ratio(),
                                         -(w.get("cited_by_count") or 0)))
    best = scored[0] if scored else None
    if best and difflib.SequenceMatcher(None, key, norm_title(best["display_name"] or "")).ratio() >= 0.9:
        return _twins(best, hits)
    # A vague title most likely means the well-known paper, so list the most cited first.
    close = sorted(scored[:10], key=lambda w: -(w.get("cited_by_count") or 0))[:6]
    raise Ambiguous(f"no paper titled {text!r}; closest matches below. Pass the full title, a DOI, an arXiv id "
                    "or one of the W ids", close)


def _completion(store, text: str) -> str:
    """The one stored title that contains text (ignoring case and punctuation), if exactly one does."""
    key, words = norm_title(text), re.findall(r"[A-Za-z0-9]+", text)
    if len(key) < 8 or not words:
        return ""
    rows = store.db.execute("SELECT DISTINCT title FROM papers WHERE title LIKE ?", ("%" + "%".join(words) + "%",))
    hits = {norm_title(t): t for (t,) in rows if key in norm_title(t)}
    return next(iter(hits.values())) if len(hits) == 1 and key not in hits else ""


_LOOKUP_LINK = re.compile(r"arxiv\.org/(?:abs|pdf)/\d{4}\.\d{4,5}|doi\.org/10\.|openalex\.org/W\d", re.I)


def lookup_text(store, text: str) -> str:
    """What to look a paper up by in OpenAlex: for a stored paper's id ("ICML-2023/pmlr-v202-leviathan23a") its DOI,
    else an arXiv, DOI or OpenAlex link of its own, else its title; any other text as it is."""
    p = next(iter(store.by_ids([text.strip()])), None) if "/" in text else None
    if p is None:
        return text
    return p.doi or next((u for u in (p.url, p.pdf) if u and _LOOKUP_LINK.search(u)), "") or p.title


def resolve(store, text: str, refresh: bool = False) -> list[dict]:
    """find_work, remembered for CACHE_DAYS (a title search costs 10 credits). text may also be a stored paper's id.

    If OpenAlex has nothing close to the text but it is part of exactly one stored title ("Adaptive Budget
    Allocation"), that title is looked up instead.
    """
    text = lookup_text(store, text)
    key = "find:" + squash(text).lower()
    hit = None if refresh else _load(store, key)
    if hit:
        return hit[1]
    try:
        records = find_work(text)
    except Ambiguous:
        title = _completion(store, text)
        if not title:
            raise
        records = find_work(title)
    _save(store, key, len(records), records)
    return records


# ---------------------------------------------------------------- matching works to stored papers

_TEX = re.compile(r"\\[A-Za-z]+")
_WORD = re.compile(r"[a-z0-9]+")
_STOP = frozenset("a an and are as at by for from in is of on or the to towards via with".split())


def _loose(title: str) -> str:
    """norm_title ignoring LaTeX commands, so 'PixArt-$\\alpha$' and 'PixArt-$α$' agree."""
    return norm_title(_TEX.sub("", title))


def _fold(s: str) -> str:
    return s.lower() if s.isascii() else unicodedata.normalize("NFKD", s).lower()


def _native():
    """The optional Rust extension (pip install "confpapers[fast]"), unless CONFPAPERS_PURE is set."""
    if os.environ.get("CONFPAPERS_PURE"):
        return None
    try:
        import confpapers_core
    except ImportError:
        return None
    return confpapers_core


def _words(title: str) -> set[str]:
    """Word stems, for finding titles that differ by a word or two."""
    return {w[:6] for w in _WORD.findall(_fold(_TEX.sub(" ", title))) if w not in _STOP}


def _link(url: str) -> str:
    """A paper URL or DOI in comparable form. ACL DOIs (10.18653/v1/X; from 2026 10.18653/X) are aclanthology.org/X."""
    u = url.split("://", 1)[-1].lower().rstrip("/").removeprefix("www.").removeprefix("dx.")
    if u.startswith("doi.org/10.18653/"):
        return "aclanthology.org/" + u[len("doi.org/10.18653/"):].removeprefix("v1/")
    if u.startswith("doi.org/10.48550/arxiv."):
        return "arxiv.org/abs/" + u[len("doi.org/10.48550/arxiv."):]
    return u.replace("openreview.net/pdf?", "openreview.net/forum?").replace("arxiv.org/pdf/", "arxiv.org/abs/")


def _people(names) -> set[str]:
    """'Ann B. Lee' and 'Lee, Ann' -> {'a lee'}: first initial and last name."""
    out = set()
    for n in names:
        n = _fold(n)
        if "," in n:
            last, first = n.split(",", 1)
        else:
            first, _, last = n.rpartition(" ")
        last, first = re.sub(r"[^a-z]", "", last), re.sub(r"[^a-z]", "", first)
        if last:
            out.add(f"{first[:1]} {last}")
    return out


def _same_people(a: set[str], b: set[str]) -> bool:
    return bool(a and b) and len(a & b) >= max(1, (min(len(a), len(b)) + 1) // 2)


class _Pool:
    """Stored papers in scope, for matching by official link, LaTeX-free title and near-identical title."""

    def __init__(self, db, venues: list[str], years: list[int]):
        where, args = [], []
        for col, vals in (("venue", venues), ("year", years)):
            if vals:
                where.append(f"{col} IN ({','.join('?' * len(vals))})")
                args += vals
        self.db = db
        self.rows = db.execute("SELECT id, year, title, url FROM papers" +
                               (" WHERE " + " AND ".join(where) if where else ""), args).fetchall()

    def same(self, works: list[dict]) -> dict[str, str]:
        """Work id -> stored id with the same official link, or the same title once LaTeX is dropped."""
        links = {}
        for w in works:
            for url in (w["url"], w["doi"]):
                if url:
                    links.setdefault(_link(url), w["id"])
        tails = {k.rsplit("/", 1)[-1] for k in links}  # cheap test before normalising every stored URL
        out = {}
        for pid, _, _, url in self.rows:
            if url and url.rstrip("/").rsplit("/", 1)[-1].lower() in tails and (wid := links.get(_link(url))):
                out.setdefault(wid, pid)
        loose = {_loose(title): pid for pid, _, title, _ in self.rows if "\\" in title}
        for w in works:
            if w["id"] not in out and (pid := loose.get(_loose(w["title"]))):
                out[w["id"]] = pid
        return out

    def near(self, works: list[dict]) -> dict[str, str]:
        """Work id -> stored id whose title is >= 88% similar, from a year before to two years after the work.

        Candidates share two of the work's three rarest words and most of its other words; titles made only of
        common words are skipped.
        """
        years = [w["year"] for w in works if w["year"]]
        if not years:
            return {}
        if core := _native():
            return self._near_native(core, works)
        lo, hi = min(years) - 1, max(years) + 2
        rows = [(pid, year, title, _words(title)) for pid, year, title, _ in self.rows if lo <= year <= hi]
        df: Counter[str] = Counter()  # titles in range with the word
        for row in rows:
            df.update(row[3])
        index: dict[tuple[str, int], set[str]] = defaultdict(set)
        for pid, year, _, ws in rows:
            for x in ws:
                if df[x] <= 2000:  # the commonest words are never among a title's three rarest that matter
                    index[x, year].add(pid)
        title_of = {pid: title for pid, _, title, _ in rows}
        words_of = {pid: ws for pid, _, _, ws in rows}
        keys: dict[str, str] = {}
        sm = difflib.SequenceMatcher(None, autojunk=False)
        out = {}
        for w in works:
            title, wy = w["title"], w["year"]
            if not title or not wy:
                continue
            ws = _words(title)
            rare = sorted((x for x in ws if x in df), key=df.__getitem__)[:3]
            if len(rare) < 2 or df[rare[0]] > 500:
                continue
            span = range(wy - 1, wy + 3)
            sets = [set().union(*(index.get((x, y), ()) for y in span)) for x in rare]
            cands = set().union(*(a & b for i, a in enumerate(sets) for b in sets[i + 1:]))
            cands = [pid for pid in cands if len(ws & words_of[pid]) >= 0.6 * min(len(ws), len(words_of[pid]))]
            if not cands:
                continue
            k = _loose(title)
            sm.set_seq2(k)
            best, best_ratio = None, 0.88  # 0.85-0.88 let in follow-ups by the same authors
            for pid in cands:
                k2 = keys.get(pid) or keys.setdefault(pid, _loose(title_of[pid]))
                if not 0.78 * len(k) <= len(k2) <= len(k) / 0.78:  # else the ratio is < 0.88
                    continue
                sm.set_seq1(k2)
                if sm.quick_ratio() >= best_ratio and (r := sm.ratio()) >= best_ratio:
                    best, best_ratio = pid, r
            if best:
                out[w["id"]] = best
        return out

    def _near_native(self, core, works: list[dict]) -> dict[str, str]:
        """near() run by the optional Rust extension on every core; same rules, same results."""
        def entry(pid, year, title):
            if title.isascii() and "&" not in title:  # the extension normalises these itself
                return pid, year, title, None, None
            return pid, year, title, _loose(title), sorted(_words(title))
        found = core.near([entry(w["id"], w["year"] or None, w["title"] or "") for w in works],
                          [entry(pid, year, title) for pid, year, title, _ in self.rows])
        return dict(found)

    def _rows(self, cols: str, ids: list[str]):
        for i in range(0, len(ids), 500):
            chunk = ids[i:i + 500]
            cur = self.db.execute(f"SELECT {cols} FROM papers WHERE id IN ({','.join('?' * len(chunk))})", chunk)
            names = [c[0] for c in cur.description]
            yield from (dict(zip(names, row)) for row in cur)

    def authors(self, ids) -> dict[str, set[str]]:
        return {d["id"]: _people(json.loads(d["authors"] or "[]")) for d in self._rows("id, authors", list(ids))}

    def papers(self, ids) -> dict[str, Paper]:
        fields = {f.name for f in dataclasses.fields(Paper)}
        out = {}
        for d in self._rows("*", list(ids)):
            d["authors"] = json.loads(d.get("authors") or "[]")
            out[d["id"]] = Paper(**{k: v for k, v in d.items() if k in fields})
        return out


def _fill_authors(works: list[dict]) -> bool:
    """Add authors to rows fetched without them (1 request per 100). Returns whether any were fetched."""
    todo = [w for w in works if "authors" not in w]
    chunks = [todo[i:i + 100] for i in range(0, len(todo), 100)]
    pages = _parallel(lambda c: _get("works", filter="openalex_id:" + "|".join(w["id"] for w in c),
                                     per_page=100, select="id,authorships")["results"], chunks)
    got = {short_id(r): _names(r) for page in pages for r in page}
    for w in todo:
        w["authors"] = got.get(w["id"], [])
    return bool(todo)


def match(store, works: list[dict], venues: list[str], years: list[int],
          thorough: bool = True) -> tuple[dict[str, Paper], bool]:
    """Work id -> the stored paper it is, among stored papers of these venues and years (all if empty).

    A work is a stored paper if it has the same title (ignoring case and punctuation). With thorough, also if it
    has the same title ignoring LaTeX, the same official link (proceedings page, ACL DOI), or a title within a word
    or two of a stored title from around the same year with at least half the same authors: that catches papers
    renamed between preprint and conference version without matching different papers with similar titles. It
    costs up to a second when the scope is the whole store. Returns (matches, whether author lists were fetched
    into works).
    """
    keys = {w["id"]: norm_title(w["title"]) for w in works}
    tex = {w["id"]: _loose(w["title"]) for w in works if "\\" in w["title"]}
    out = {}
    by_key = store.by_title(venues, years, (set(keys.values()) | set(tex.values())) - {""})
    for w in works:
        if (p := by_key.get(keys[w["id"]]) or by_key.get(tex.get(w["id"], ""))) is not None:
            out[w["id"]] = p
    rest = [w for w in works if w["id"] not in out and keys[w["id"]]]
    if not rest or not thorough:
        return out, False
    pool = _Pool(store.db, venues, years)
    found = pool.same(rest)
    near = pool.near([w for w in rest if w["id"] not in found])
    fetched = False
    if near:
        cands = [w for w in rest if w["id"] in near]
        fetched = _fill_authors(cands)
        stored = pool.authors(set(near.values()))
        found.update({w["id"]: near[w["id"]] for w in cands
                      if _same_people(_people(w["authors"]), stored.get(near[w["id"]], set()))})
    have = {p.id: p for p in out.values()}
    papers = pool.papers({pid for pid in found.values() if pid not in have})
    out.update({wid: have.get(pid) or papers[pid] for wid, pid in found.items()})
    return out, fetched


def _crossref(store, works: list[dict], vs, ys, local_only: bool, query: str, sort: str):
    """Papers for works: the stored paper where one matches, else OpenAlex's record unless only stored papers are
    wanted. One entry per paper. Returns (papers, whether works gained author lists)."""
    # When everything is listed, a missed match only means a paper shows under its OpenAlex venue.
    matched, fetched = match(store, works, vs, ys, thorough=bool(vs or ys or local_only))
    out: dict[str, Paper] = {}
    for w in works:
        p = matched.get(w["id"])
        if p is not None:  # preprint and published records can both match; keep the larger count
            p.citations = max(p.citations or 0, w["cites"])
            out["stored:" + p.id] = p
        elif not (vs or ys or local_only):
            p = to_paper(w)
            key = norm_title(p.title)
            prev = out.get(key)
            if key and (prev is None or (p.citations or 0) > (prev.citations or 0)):
                out[key] = p
    found = list(out.values())
    if query:
        words = [w.lower() for w in query.split()]
        found = [p for p in found if all(w in f"{p.title} {p.abstract}".lower() for w in words)]
    if sort == "year":
        found.sort(key=lambda p: (-p.year, -(p.citations or 0)))
    else:
        found.sort(key=lambda p: (-(p.citations or 0), -p.year))
    return found, fetched


def _scope(store, venues, years, log):
    from .store import _venues
    from .text import parse_years

    vs = _venues(venues or [])  # "all" means every venue
    ys = parse_years(years)
    if vs and ys:
        store.ensure(vs, ys, log)
    return vs, ys


# ---------------------------------------------------------------- citing works

def fetch_citing(ids: list[str], years: tuple[int, int] | None = None, lite: bool = False,
                 max_requests: int | None = MAX_REQUESTS, log=lambda s: None) -> tuple[list[dict], int]:
    """Works citing any of ids, most cited first, as compact rows. Returns (works, total citing works).

    lite leaves out authors, abstracts and PDF links (enough for matching against the store). The first page
    gives the count; the rest are fetched WORKERS at a time. Without an API key only the 10,000 most cited can be
    reached. Raises OverBudget if the remaining pages exceed max_requests or today's budget.
    """
    flt = "cites:" + "|".join(ids) + (f",publication_year:{years[0]}-{years[1]}" if years else "")
    base = dict(filter=flt, per_page=PER_PAGE, select=_LITE if lite else _FIELDS, sort="cited_by_count:desc")
    keyed = bool(os.environ.get("OPENALEX_API_KEY"))
    first = _get("works", **base, **({"cursor": "*"} if keyed else {"page": 1}))
    total = first["meta"]["count"]
    want = total if keyed else min(total, NO_KEY_CAP)
    pages = -(-want // PER_PAGE)
    what = f"{total:,} citing works" + (f" ({want:,} reachable without a key)" if want < total else "")
    _check(pages - 1, max_requests, what)
    if pages > 1:
        log(f"fetching {want:,} citing works from OpenAlex ({pages} requests) ...")
    results = [first["results"]]
    if keyed and want > NO_KEY_CAP:  # page numbers stop at 10,000 results, so follow the cursor
        d = first
        while d["results"] and d["meta"].get("next_cursor"):
            d = _get("works", **base, cursor=d["meta"]["next_cursor"])
            results.append(d["results"])
    else:
        results += _parallel(lambda p: _get("works", **base, page=p)["results"], list(range(2, pages + 1)))
    works = list({r["id"]: r for r in map(_row, (w for page in results for w in page))}.values())
    # A complete list may hold a few less than the count (a work shifting pages mid-fetch); report what we have.
    return works, len(works) if want == total else total


def _cached_citing(store, ids, window, lite, refresh, max_requests, log):
    """(works, total, cache key, the list cached under it) from the cache or OpenAlex. A full list serves a lite
    request, and a complete list over all years serves any year window."""
    base = ",".join(sorted(ids))
    span = f"|{window[0]}-{window[1]}" if window else ""
    if not refresh:
        for k in dict.fromkeys([base + span, base + span + ("|lite" if lite else "")]):
            if hit := _load(store, k):
                return hit[1], hit[0], k, hit[1]
        for k in dict.fromkeys([base, base + ("|lite" if lite else "")]) if window else ():
            hit = _load(store, k)
            if hit and len(hit[1]) >= hit[0]:
                works = [w for w in hit[1] if window[0] <= w["year"] <= window[1]]
                return works, len(works), k, hit[1]
    works, total = fetch_citing(ids, window, lite, max_requests, log)
    key = base + span + ("|lite" if lite else "")
    _save(store, key, total, works)
    return works, total, key, works


def cited_by(store, target: str, venues=None, years=None, query: str = "", local_only: bool = False,
             sort: str = "citations", refresh: bool = False, log=lambda s: None,
             max_requests: int | None = MAX_REQUESTS):
    """Papers citing target. Returns (target records, citing papers, total citing works, works fetched).

    venues/years keep only citing papers stored locally for those venue-years (downloading any missing);
    local_only keeps citing papers stored for any venue-year; query keeps papers whose title or abstract
    contains every word. max_requests caps the OpenAlex requests one list may take (None: no cap).
    """
    vs, ys = _scope(store, venues, years, log)
    records = resolve(store, target, refresh)
    # A paper's preprint can come a year before the conference version.
    window = (min(ys) - 1, max(ys)) if ys else None
    lite = bool(vs or ys or local_only)  # only stored papers are shown, so OpenAlex's details aren't needed
    ids = [short_id(w) for w in records]
    works, total, key, cached = _cached_citing(store, ids, window, lite, refresh, max_requests, log)
    found, fetched = _crossref(store, works, vs, ys, local_only, query, sort)
    if fetched:  # keep the author lists fetched (into the same dicts) for checking near-identical titles
        _save(store, key, total, cached, keep_date=True)
    return records, found, total, len(works)


# ---------------------------------------------------------------- references

def references(store, target: str, venues=None, years=None, query: str = "", local_only: bool = False,
               sort: str = "citations", refresh: bool = False, log=lambda s: None,
               max_requests: int | None = MAX_REQUESTS):
    """Papers target cites, from its reference list in OpenAlex. Same arguments as cited_by.

    Returns (target records, papers, references OpenAlex lists, references fetched). Costs 1 credit per 100
    references; the records themselves are free.
    """
    vs, ys = _scope(store, venues, years, log)
    records = resolve(store, target, refresh)
    ids = sorted(short_id(w) for w in records)
    key = "refs:" + ",".join(ids)
    hit = None if refresh else _load(store, key)
    if hit:
        total, works = hit
    else:
        refs = sorted({r.rsplit("/", 1)[-1] for i in ids
                       for r in _get(f"works/{i}", select="id,referenced_works").get("referenced_works") or []})
        chunks = [refs[i:i + 100] for i in range(0, len(refs), 100)]
        _check(len(chunks), max_requests, f"{len(refs):,} references")
        pages = _parallel(lambda c: _get("works", filter="openalex_id:" + "|".join(c), per_page=100,
                                         select=_FIELDS)["results"], chunks)
        works, total = [_row(w) for page in pages for w in page], len(refs)
        _save(store, key, total, works)
    found, _ = _crossref(store, works, vs, ys, local_only, query, sort)
    return records, found, total, len(works)


# ---------------------------------------------------------------- citation counts for any papers

def _count(p: Paper) -> int | None:
    """Times cited per OpenAlex: the most cited work with the paper's title (ignoring case, punctuation and
    LaTeX) whose author hint, if any, names one of the paper's authors, or with a 90% similar title whose hint
    does. None if there is no such work."""
    key, names = _loose(p.title), {_fold(a).split()[-1] for a in p.authors if a.split()}
    q = squash(_TEX.sub(" ", p.title).replace("$", " "))
    best = None
    # Autocomplete matches phrases, so "X: A Y" isn't found by "X: Y"; the longer half of the title often is.
    for query in [q] + ([max(q.split(":"), key=len).strip()] if ":" in q else []):
        for r in _get("autocomplete/works", q=query).get("results") or []:
            hint, k = _fold(r.get("hint") or ""), _loose(r.get("display_name") or "")
            people = any(n in hint for n in names)
            if (k == key and (people or not names or not hint)) or \
                    (people and difflib.SequenceMatcher(None, k, key, autojunk=False).ratio() >= 0.9):
                best = max(best or 0, r.get("cited_by_count") or 0)
        if best is not None:
            return best
    return None


def citation_counts(store, papers: list[Paper], refresh: bool = False, log=lambda s: None) -> int:
    """Set p.citations for papers that lack it, e.g. a page of search results. Returns how many have a count.

    Uses OpenAlex's autocomplete, which costs no credits: one or two requests per paper, WORKERS at a time, each
    answer cached for CACHE_DAYS (papers OpenAlex doesn't have too). If OpenAlex can't be reached or fails, the
    papers not yet looked up keep citations None and one warning says so: the papers themselves are still good.
    """
    todo = []
    for p in papers:
        if p.citations is None:
            hit = None if refresh else _load(store, "count:" + p.id)
            if hit:
                p.citations = hit[0] if hit[0] >= 0 else None
            else:
                todo.append(p)
    if len(todo) > 8:
        log(f"looking up citation counts for {len(todo)} papers ...")
    failed: list[Exception] = []

    def count(p: Paper):
        if failed:  # one failure stops the rest: no network, a spent budget or a struggling server won't change
            return failed
        try:
            return _count(p)
        except (requests.RequestException, OverBudget) as e:
            failed.append(e)
            return failed
    missing = 0
    for p, n in zip(todo, _parallel(count, todo)):
        if n is failed:
            missing += 1
        else:
            p.citations = n
            _save(store, "count:" + p.id, -1 if n is None else n, None)
    if failed:
        e = failed[0]
        why = (str(e) if isinstance(e, (Unreachable, OverBudget)) else f"HTTP {e.response.status_code}"
               if isinstance(e, requests.HTTPError) and e.response is not None else e.__class__.__name__)
        warnings.warn(f"no citation counts for {missing} of {len(todo)} papers: {why}")
    return sum(p.citations is not None for p in papers)
