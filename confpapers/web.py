"""Local web page for browsing the paper store: `confpapers serve`.

One page (inline HTML, CSS and JS, no external requests) on top of a small JSON API:

  GET  /              the page
  GET  /api/meta      venues, stored venue-years, tracks, sort orders and export formats
  GET  /api/search    q, v, y, a, t, title (as in the CLI), sort, offset, n -> papers and matches per venue-year;
                      similar=<paper id> instead lists papers like that one (within v, y and t)
  GET  /export        the same parameters plus fmt -> every match as a download, sent as it's made (HTML: at
                      most MAX_HTML papers)
  POST /api/abstracts {"ids": [...]} -> read missing abstracts from the papers' official pages
  GET  /api/zotero    the Zotero picker: each library's collections, and whether the library can be read
  POST /api/zotero    {"ids": [...]} or {"search": "<the /api/search query string>"}, "collection", "skip",
                      "confirm" -> add those papers to Zotero (zotero.save)
  POST /api/wiki      the same papers, and "wiki": the name of a folder given when the server started
                      (make_server's wikis) -> add notes for them to that wiki (wiki.build)

Only the abstract fetch writes to the store. SQLite connections can't be shared between the server's
threads, so each request opens its own. Zotero and wikis are reached only from this computer's own pages:
a server listening beyond it (--host 0.0.0.0) refuses those routes unless remote_actions is set.
"""
from __future__ import annotations

import base64
import csv
import errno
import hashlib
import io
import ipaddress
import itertools
import json
import os
import re
import socket
import socketserver
import sqlite3
import sys
import threading
import time
import traceback
import webbrowser
from collections import Counter
from collections.abc import Callable, Iterator
from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from . import export, zotero
from .display import paper_links, safe_url
from .sources import VENUES, Paper, venue_name
from .store import SORTS, Store
from .text import parse_years

PAGE_SIZE, MAX_PAGE, MAX_FETCH, MAX_SIMILAR = 50, 500, 100, 100
_HEADERS = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer"}
EXPORT_CHUNK = 500  # papers formatted at a time by /export
MAX_HTML = 10_000  # papers in one exported HTML page (about 20 MB, built whole); the largest conference year fits
_EXT = {fmt: ext for ext, fmt in export.EXTENSIONS.items()}
# Papers added to Zotero or a wiki in one go before the page has to confirm: the command line's limits for --zotero
# (without --yes) and for `wiki` (without -n).
MAX_ZOTERO, MAX_WIKI = 500, 1000
_POSTS = {"/api/abstracts": ("fetching abstracts", 65536),  # path: (what it does, longest body in bytes)
          "/api/zotero": ("adding papers to Zotero", 1 << 18), "/api/wiki": ("adding papers to a wiki", 1 << 18)}
_ACTIONS = ("/api/zotero", "/api/wiki")  # what only this computer's own pages may do (Server.actions)
ACTIONS_OFF = ("adding to Zotero or a wiki is off while the page is open to your network (--host): anyone there "
               "could use it")
SKIP_OFF = ("To leave out papers your library already has, turn on Zotero's local API: Settings → Advanced → "
            "\"Allow other applications on this computer to communicate with Zotero\".")


# ---------------------------------------------------------------- API

def _one(qs: dict, key: str, cap: int = 300) -> str:
    value = (qs.get(key) or [""])[-1].strip()
    if len(value) > cap:
        raise ValueError(f"{key} is too long")
    return value


def _int(qs: dict, key: str, default: int, lo: int, hi: int) -> int:
    raw = _one(qs, key)
    if not raw:
        return default
    if not raw.isdigit():
        raise ValueError(f"{key} must be a whole number")
    return min(max(int(raw), lo), hi)


def filters(qs: dict[str, list[str]]) -> dict:
    """Store.search arguments from query-string parameters; raises ValueError on bad input."""
    def many(key: str) -> list[str]:
        return [x.strip() for v in qs.get(key, []) for x in v.split(",") if x.strip()]

    names = many("v")
    venues = [] if any(v.lower() == "all" for v in names) else list(dict.fromkeys(map(venue_name, names)))
    years = parse_years(_one(qs, "y", 100))
    if years and (years[0] < 1950 or years[-1] > 2100):
        raise ValueError("years must be between 1950 and 2100")
    return {"query": _one(qs, "q", 500), "venues": venues, "years": years, "author": _one(qs, "a"),
            "track": many("t"), "title_only": _one(qs, "title") in ("1", "true", "on", "yes")}


def _sort(qs: dict) -> dict:
    sort = _one(qs, "sort")
    if not sort or sort == "relevance":
        return {}
    if sort not in SORTS:
        raise ValueError(f"sort must be one of {', '.join(SORTS)}")
    return {"sort": sort}


def _similar(store: Store, f: dict, seed: str) -> list[Paper]:
    return store.similar(seed, f["venues"], f["years"], f["track"], limit=MAX_SIMILAR)


def counts(store: Store, f: dict) -> list[list]:
    """[venue, year, matches, papers stored for that venue-year] for each venue-year with matches."""
    return [[v, y, k, n] for v, y, k, n in store.trend(**f) if k]


def links(p: Paper) -> list[list[str]]:
    """[label, url] for each link worth showing with a paper (display.paper_links); only safe http(s) URLs,
    each once."""
    out, seen = [], set()
    for label, url in paper_links(p):
        if safe_url(url) and url not in seen:
            seen.add(url)
            out.append([label, url])
    return out


def item(p: Paper) -> dict:
    d = p.to_dict()
    page = d.pop("page", "")
    d.pop("source", None)
    d["fetchable"] = bool(page) and not (p.abstract and p.authors)
    d["links"] = links(p)
    d["bibtex"] = export.as_bibtex([p])
    return d


_tracks: dict[str, list[str]] = {}


def tracks(store: Store) -> list[str]:
    """Tracks in the store. Listing them reads the whole table, so it's done once per database."""
    key = str(store.path)
    if key not in _tracks:
        found = {t for (t,) in store.db.execute("SELECT DISTINCT track FROM papers") if t}
        _tracks[key] = sorted(found, key=lambda t: (t != "main", t))
    return _tracks[key]


def api_meta(store: Store, qs: dict) -> dict:
    stored = store.db.execute("SELECT venue, year, COUNT(*) FROM papers GROUP BY 1, 2").fetchall()
    return {"venues": VENUES, "stored": stored, "tracks": tracks(store), "formats": list(export.FORMATS),
            "sorts": SORTS, "total": sum(r[2] for r in stored), "path": str(store.path), "max_html": MAX_HTML}


def api_search(store: Store, qs: dict) -> dict:
    t = time.perf_counter()
    f = filters(qs)
    offset, n = _int(qs, "offset", 0, 0, 1_000_000), _int(qs, "n", PAGE_SIZE, 1, MAX_PAGE)
    out: dict = {"offset": offset, "venues": f["venues"]}
    if seed := _one(qs, "similar"):  # papers like one paper, within the venue, year and track filters
        found = _similar(store, f, seed)
        out["papers"] = [item(p) for p in found[offset:offset + n]]
        out["seed"] = next((item(p) for p in store.by_ids([seed])), None)
        if offset == 0:
            out["total"] = len(found)
            out["counts"] = [[v, y, k] for (v, y), k in sorted(Counter((p.venue, p.year) for p in found).items())]
    else:
        out["papers"] = [item(p) for p in store.search(**f, limit=n, offset=offset, **_sort(qs))]
        if offset == 0:  # later pages of the same search don't need the totals again
            out["counts"] = counts(store, f)
            out["total"] = sum(c[2] for c in out["counts"])
            if f["query"] and not f["title_only"]:
                out["missing"] = store.missing_abstracts(f["venues"], f["years"], f["track"])
    out["ms"] = round((time.perf_counter() - t) * 1000, 1)
    return out


def api_export(store: Store, qs: dict) -> tuple[Iterator[str], dict]:
    """(every match in one of export.FORMATS, as pieces of text, headers). Bad input raises ValueError at once.

    The same text as export.FORMATS[fmt](all matches), but papers are read and formatted EXPORT_CHUNK at a time,
    so exporting the whole store takes little memory. An HTML page is built whole, so it holds at most MAX_HTML."""
    fmt = _one(qs, "fmt") or "bibtex"
    if fmt not in export.FORMATS:
        raise ValueError(f"fmt must be one of {', '.join(export.FORMATS)}")
    f, seed = filters(qs), _one(qs, "similar")
    sort = {} if seed else _sort(qs)
    if fmt == "html" and not seed and (n := store.count(**f)) > MAX_HTML:
        raise ValueError(f"an HTML export holds at most {MAX_HTML:,} papers and {n:,} match: narrow the search or "
                         "choose another format")
    write = _WRITERS.get(fmt) or _whole(fmt)
    if seed:
        found = _similar(store, f, seed)  # at most MAX_SIMILAR
        body = write(lambda: iter([found] if found else []))
    else:
        body = _matches(store.path, f, sort, write)
    words = ["similar" if seed else f["query"], f["author"], *f["venues"],
             f"{f['years'][0]}-{f['years'][-1]}" if f["years"] else ""]
    name = re.sub(r"[^A-Za-z0-9]+", "-", " ".join(["confpapers", *words])).strip("-")[:80]
    ctype = {"csv": "text/csv", "json": "application/json"}.get(fmt, "text/plain")
    return body, {"Content-Type": f"{ctype}; charset=utf-8", "Content-Security-Policy": "sandbox; default-src 'none'",
                  "Content-Disposition": f'attachment; filename="{name}{_EXT.get(fmt, ".txt")}"'}


# ---------------------------------------------------------------- exports, a chunk at a time
# Each writer takes chunks, a function that starts a pass over the papers (yielding a list at a time), and
# yields text. Formats whose output depends on all the papers (CSV and JSON columns, unique BibTeX keys,
# numbering) make a first pass for that.

class _Streaming(Store):
    """A Store whose search() hands out papers as SQLite finds them, rather than building the whole list first
    (Store._search returns what _papers gives it unless it has an author to check). Only exports use it."""

    def __init__(self, path):
        super().__init__(path)
        self.db.execute("PRAGMA cache_size=-8192")  # reading each paper once, a big page cache buys nothing

    def _papers(self, rows):
        return (Store._papers(self, [row])[0] for row in rows)


def _matches(path, f: dict, sort: dict, write) -> Iterator[str]:
    """write(chunks) over every paper matching filters f, read through a connection of its own. Every pass
    sees the same papers (one read transaction), even if abstracts are saved meanwhile."""
    reader = _Streaming(path)
    try:
        reader.db.execute("BEGIN")

        def chunks() -> Iterator[list[Paper]]:
            found = iter(reader.search(**f, **sort))
            while ps := list(itertools.islice(found, EXPORT_CHUNK)):
                yield ps
        yield from write(chunks)
    finally:
        reader.db.close()  # ending the read transaction


def _columns(chunks) -> list[str]:
    """export._fields for all the papers together: optional columns that any of them has."""
    have = {c for ps in chunks() for c in export._fields(ps)}
    return export.FIELDS + [c for c in export.OPTIONAL if c in have]


def _joined(text: Callable[[list[Paper]], str], chunks) -> Iterator[str]:
    """Formats whose papers are separated by a blank line: text(chunk) for each chunk, joined by "\\n"."""
    sep = ""
    for ps in chunks():
        yield sep + text(ps)
        sep = "\n"


def _json(chunks) -> Iterator[str]:
    cols, sep = _columns(chunks), "[\n"
    for ps in chunks():  # one array: the items of each chunk's array, without its brackets
        yield sep + json.dumps([export.record(p, cols) for p in ps], ensure_ascii=False, indent=2)[2:-2]
        sep = ",\n"
    yield "[]\n" if sep == "[\n" else "\n]\n"


def _jsonl(chunks) -> Iterator[str]:
    cols = _columns(chunks)
    for ps in chunks():
        yield "".join(json.dumps(export.record(p, cols), ensure_ascii=False) + "\n" for p in ps)


def _csv(chunks) -> Iterator[str]:
    buf = io.StringIO()
    out = csv.DictWriter(buf, _columns(chunks), lineterminator="\n")
    out.writeheader()
    for ps in chunks():
        out.writerows({**export._row(p, out.fieldnames), "authors": "; ".join(p.authors)} for p in ps)
        yield buf.getvalue()
        buf.seek(0)
        buf.truncate()
    yield buf.getvalue()  # just the header, if nothing matched


class _KeyParts:
    """What a paper's BibTeX key is made of (export.bib_key) and how ties are settled (export._bib_keys)."""
    __slots__ = ("year", "title", "authors", "id")

    def __init__(self, p: Paper):
        self.year, self.title, self.authors, self.id = p.year, p.title, p.authors[:1], p.id


def _bibtex(chunks) -> Iterator[str]:
    keys = iter(export._bib_keys([_KeyParts(p) for ps in chunks() for p in ps]))  # unique across the whole export

    def entries(ps: list[Paper]) -> str:  # each entry starts "@kind{key,": swap the chunk's key for the export's
        return "\n".join(entry.replace("{" + mine + ",", "{" + next(keys) + ",", 1)
                         for mine, entry in zip(export._bib_keys(ps), export._bib_entries(ps)))
    return _joined(entries, chunks)


def _md(chunks) -> Iterator[str]:
    done = 0  # one numbering across chunks

    def text(ps: list[Paper]) -> str:
        nonlocal done
        done += len(ps)
        return export.as_md(ps, start=done - len(ps) + 1)
    return _joined(text, chunks)


def _whole(fmt: str):
    """A writer for formats built in one go: HTML, and any format export.py gains that has no writer here."""
    def write(chunks) -> Iterator[str]:
        yield export.FORMATS[fmt]([p for ps in chunks() for p in ps])
    return write


_WRITERS = {
    "json": _json, "jsonl": _jsonl, "csv": _csv, "bibtex": _bibtex, "md": _md,
    "ris": lambda chunks: _joined(export.as_ris, chunks),
    "text": lambda chunks: _joined(export.as_text, chunks),
}


def api_abstracts(store: Store, body: dict) -> dict:
    ids = body.get("ids") if isinstance(body, dict) else None
    if not isinstance(ids, list) or not all(isinstance(i, str) for i in ids):
        raise ValueError('send {"ids": ["paper id", ...]}')
    if len(ids) > MAX_FETCH:
        raise ValueError(f"at most {MAX_FETCH} papers at a time")
    papers = store.by_ids(ids)
    filled, missing = store.fetch_abstracts(papers)
    return {"filled": filled, "missing": missing, "papers": [item(p) for p in papers]}


# ---------------------------------------------------------------- adding papers to Zotero or a wiki

def _described(qs: dict, f: dict, seed: str) -> str | None:
    """A search as the command line would write it, for the wiki's log: diffusion -v ICLR NeurIPS -y 2024."""
    if seed:
        return f"similar to {seed}"
    quote = lambda s: f'"{s}"' if " " in s else s
    words = [f["query"]] if f["query"] else []
    for flag, value in (("-a", quote(f["author"])), ("-v", " ".join(f["venues"])), ("-y", _one(qs, "y")),
                        ("-t", " ".join(map(quote, f["track"])))):
        if value:
            words.append(f"{flag} {value}")
    return " ".join(words + (["--title"] if f["title_only"] else [])) or None


def _chosen(store: Store, body, cap: int, where: str) -> tuple[list[Paper], str | None]:
    """The papers an action is for, and the search they came from (None for papers picked one by one).
    body["ids"]: the papers the user ticked; body["search"]: every match of a search, as /api/search's query string.
    More than cap papers need body["confirm"], as --zotero needs --yes on the command line."""
    ids, search = (body.get("ids"), body.get("search")) if isinstance(body, dict) else (None, None)
    if isinstance(ids, list) and all(isinstance(i, str) for i in ids) and search is None:
        ids, query, found = list(dict.fromkeys(ids)), None, None
        n = len(ids)
    elif isinstance(search, str) and len(search) <= 2000 and ids is None:
        qs = parse_qs(search)
        f, seed = filters(qs), _one(qs, "similar")
        found, query = (_similar(store, f, seed) if seed else None), _described(qs, f, seed)
        n = len(found) if seed else store.count(**f)
    else:
        raise ValueError('send {"ids": ["paper id", ...]} or {"search": "q=...&v=..."}')
    if n > cap and body.get("confirm") is not True:
        raise ValueError(f"that would add {n:,} papers {where}; more than {cap:,} need confirming")
    papers = store.by_ids(ids) if ids is not None else found if found is not None else \
        store.search(**f, **_sort(qs))
    if not papers:
        raise ValueError("no papers to add")
    return papers, query


def zotero_targets() -> dict:
    """What the page's Zotero picker shows, read when it opens (only reads, as zotero.status does).
    default: the collection the Zotero app saves to unless told otherwise (None through zotero.org);
    libraries: [library, [[path for zotero.save, label within the library, name on its own], ...]];
    skip: why papers the library has can't be left out, or "" if they can (zotero.missing works).
    Raises zotero.ZoteroError when Zotero can't be reached."""
    if key := os.environ.get("ZOTERO_API_KEY", ""):  # zotero.save goes to zotero.org, and finds collections there
        api = zotero._API(zotero.WEB, key)
        data = {c["key"]: c["data"] for c in api.pages(zotero._library(api, None) + "/collections")}

        def parts(k: str) -> list[str]:
            out = []
            while k in data and len(out) <= len(data):  # (a parent loop can't run forever)
                out.insert(0, data[k]["name"])
                k = data[k].get("parentCollection") or ""
            return out
        paths = sorted((parts(k) for k in data), key=lambda ps: [p.casefold() for p in ps])
        cols = [["", "Top level", "your zotero.org library"]] + [["/".join(ps), " / ".join(ps), " / ".join(ps)]
                                                                 for ps in paths]
        return {"default": None, "libraries": [["zotero.org", cols]], "skip": ""}
    s = zotero._local()
    zotero._ping(s)
    r = zotero._call(s, "POST", "/connector/getSelectedCollection", json={})
    if r.status_code != 200:
        raise zotero.ZoteroError(f"Zotero didn't list its collections (HTTP {r.status_code})")
    sel, libraries, stack = r.json(), [], []
    for t in sel.get("targets") or []:  # depth first, with levels, as zotero._paths reads them
        level = int(t.get("level") or 0)
        stack[level:] = [str(t.get("name", ""))]
        if level == 0:
            libraries.append([stack[0], []])
        if libraries:
            below = " / ".join(stack[1:])
            name = below if below and len(libraries) == 1 else " / ".join(stack)  # the first is the user's own
            libraries[-1][1].append(["/".join(stack), below or "Top level", name])
    local = zotero._call(s, "GET", "/api/", headers={"Zotero-API-Version": "3"})
    skip = "" if local.ok else SKIP_OFF if local.status_code == 403 else \
        "Leaving out papers your library already has needs Zotero 7 or later."
    return {"default": str(sel.get("name") or sel.get("libraryName") or ""), "libraries": libraries, "skip": skip}


def api_zotero(store: Store, body) -> dict:
    """Add papers to Zotero (zotero.save): to body["collection"], a path as zotero_targets lists them, or "" for
    the collection selected in the app. body["skip"] leaves out papers the library already has (zotero.missing)."""
    papers, _ = _chosen(store, body, MAX_ZOTERO, "to Zotero")
    collection = body.get("collection") or None
    if collection is not None and not (isinstance(collection, str) and len(collection) <= 1000):
        raise ValueError("collection must be a collection's path, as GET /api/zotero lists them")
    n = len(papers)
    if body.get("skip") is True:
        papers = zotero.missing(papers)
    saved = zotero.save(papers, collection)
    return {"added": saved.count, "skipped": n - len(papers), "where": saved.where,
            "failed": [[p.title, why] for p, why in saved.failed]}


def api_wiki(store: Store, body, wikis: dict[str, Path]) -> dict:
    """Add papers to one of the wikis given when the server started (wiki.build). body["wiki"] is its label, as
    /api/meta lists them: the browser never names a folder."""
    name = body.get("wiki") if isinstance(body, dict) else None
    if not isinstance(name, str) or name not in wikis:
        raise ValueError("no such wiki: the page adds only to the folders given with confpapers serve --wiki DIR")
    papers, query = _chosen(store, body, MAX_WIKI, f"to {name}")
    from . import wiki
    try:
        report = wiki.build(store, wikis[name], papers, query=query)
    except OSError as e:
        raise ValueError(f"can't write to {wikis[name]}: {e.strerror or e}") from None
    return {"wiki": name, "added": len(report.added), "already": len(papers) - len(report.added) - len(report.skipped),
            "papers": report.papers, "seconds": round(report.seconds, 1)}


def wiki_labels(folders) -> dict[str, Path]:
    """Label -> folder for each wiki the page may add to: the folder's last two path parts ("Research/confpapers"),
    with (2), (3) added if two are alike. A folder that doesn't exist yet is fine: the first add creates it."""
    out: dict[str, Path] = {}
    for d in folders or ():
        path = Path(d).expanduser().resolve()
        if path in out.values():
            continue
        if path.exists() and not path.is_dir():
            raise NotADirectoryError(errno.ENOTDIR, f"{path} is a file, not a folder for a wiki")
        label = "/".join(p for p in path.parts[-2:] if p != path.anchor) or str(path)
        name, n = label, 1
        while name in out:
            n += 1
            name = f"{label} ({n})"
        out[name] = path
    return out


# ---------------------------------------------------------------- server

class Handler(BaseHTTPRequestHandler):
    server: "Server"
    server_version = "confpapers"
    timeout = 30  # a client that stalls mid-request doesn't hold a thread forever

    def do_GET(self) -> None:
        url = urlsplit(self.path)
        if not self._trusted():
            return self._error(403, "forbidden")
        if url.path == "/":
            return self._send(200, PAGE, {"Content-Type": "text/html; charset=utf-8", "Content-Security-Policy": CSP})
        if url.path == "/favicon.ico":
            return self._send(204)
        meta = lambda store, qs: api_meta(store, qs) | self.server.meta()
        route = {"/api/meta": meta, "/api/search": api_search, "/export": api_export,
                 "/api/zotero": lambda store, qs: zotero_targets()}.get(url.path)
        if not route:
            return self._error(404, "not found")
        if url.path in _ACTIONS and not self.server.actions:  # (collection names are the user's business too)
            return self._error(403, ACTIONS_OFF)
        self._run(route, parse_qs(url.query))

    def do_POST(self) -> None:
        if not self._trusted():
            return self._error(403, "forbidden")
        path = urlsplit(self.path).path
        if path not in _POSTS:
            return self._error(404, "not found")
        if path in _ACTIONS and not self.server.actions:
            return self._error(403, ACTIONS_OFF)
        doing, most = _POSTS[path]
        size = self.headers.get("Content-Length", "0")
        if not (size.isascii() and size.isdigit()) or int(size) > most:
            return self._error(413 if size.isascii() and size.isdigit() else 400, "bad Content-Length")
        try:
            body = json.loads(self.rfile.read(int(size)) or b"{}")
        except ValueError:
            return self._error(400, "body must be JSON")
        lock = self.server.locks[path]
        if not lock.acquire(blocking=False):  # one at a time of each kind, even from two tabs
            return self._error(409, f"already {doing}; wait for that to finish")
        held = [lock]

        def done() -> None:  # free the lock once the work is done, before the reply: the next click may follow it
            while held:
                held.pop().release()
        try:
            self._run({"/api/abstracts": api_abstracts, "/api/zotero": api_zotero,
                       "/api/wiki": partial(api_wiki, wikis=self.server.wikis)}[path], body, done)
        finally:
            done()

    def _trusted(self) -> bool:
        """Refuse other websites: a foreign Host (DNS rebinding) and requests made from another site's page."""
        host = self.headers.get("Host", "")
        # Browsers say where a request comes from. Other sites may link to the page, but not fetch, embed or post
        # to anything else: a hidden <img src=".../export"> would otherwise make the server build a huge export.
        if self.headers.get("Sec-Fetch-Site", "none") not in ("same-origin", "none") and \
                urlsplit(self.path).path != "/":
            return False
        try:
            if not self.server.host_ok(urlsplit("//" + host).hostname or ""):
                return False
            if self.command == "POST":
                origin = self.headers.get("Origin")
                if origin is not None and urlsplit(origin).netloc != host:
                    return False
                # JSON bodies can't be sent cross-site without a CORS preflight, which this server never grants.
                return self.headers.get("Content-Type", "").split(";")[0].strip() == "application/json"
        except ValueError:
            return False
        return True

    def _run(self, route, arg, done=None) -> None:
        """Reply with route(store, arg); done(), if given, is called when route returns or raises."""
        store = pieces = None
        try:
            try:
                store = Store(self.server.db_path)
                try:
                    result = route(store, arg)
                finally:
                    if done:
                        done()
                if isinstance(result, dict):
                    result = (json.dumps(result, ensure_ascii=False).encode(errors="replace"),
                              {"Content-Type": "application/json; charset=utf-8"})
                body, headers = result
                if not isinstance(body, bytes):  # an export, made as it's sent; errors before its first piece get a status
                    pieces = body
                    body = itertools.chain([next(pieces, "")], pieces)
            except ValueError as e:
                return self._error(400, str(e))
            except zotero.ZoteroError as e:  # Zotero isn't running, its local API is off, ...: what to do
                return self._error(502, str(e))
            except sqlite3.OperationalError as e:
                traceback.print_exc()
                return self._error(400 if "fts5" in str(e) else 500, f"database error: {e}")
            except Exception as e:
                traceback.print_exc()
                return self._error(500, f"internal error: {e.__class__.__name__}")
            if isinstance(body, bytes):
                self._send(200, body, headers)
            else:
                self._stream(body, headers)
        finally:
            if pieces is not None:
                pieces.close()  # ends its read transaction, even if the client went away mid-way
            if store is not None:
                store.db.close()

    def _error(self, status: int, message: str) -> None:
        self._send(status, json.dumps({"error": message}).encode(), {"Content-Type": "application/json; charset=utf-8"})

    def _send(self, status: int, body: bytes = b"", headers: dict | None = None) -> None:
        try:
            self.send_response(status)
            for k, v in {"Content-Length": str(len(body)), **_HEADERS, **(headers or {})}.items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):  # the page cancelled a search it no longer needs
            pass

    def _stream(self, pieces: Iterator[str], headers: dict) -> None:
        """Send text as it's made. HTTP/1.1 clients get it chunked, so a download that an error cuts short shows
        as failed rather than complete; HTTP/1.0 ones get it until the connection closes."""
        chunked = self.request_version == "HTTP/1.1"
        if chunked:
            self.protocol_version = "HTTP/1.1"
        try:
            self.send_response(200)
            for k, v in {**_HEADERS, **headers, "Connection": "close",
                         **({"Transfer-Encoding": "chunked"} if chunked else {})}.items():
                self.send_header(k, v)
            self.end_headers()
            for piece in pieces:
                if data := piece.encode(errors="replace"):  # an empty chunk would end the response
                    self.wfile.write(b"%x\r\n%s\r\n" % (len(data), data) if chunked else data)
            if chunked:
                self.wfile.write(b"0\r\n\r\n")
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception:  # too late for an error status: the response stops short of its end
            traceback.print_exc()

    def log_message(self, format, *args) -> None:  # keep the terminal quiet; errors print a traceback
        pass


class Server(ThreadingHTTPServer):
    daemon_threads = True
    # On Windows SO_REUSEADDR lets a second program bind a port that is in use, so ask for the port to ourselves.
    allow_reuse_address = sys.platform != "win32"
    request_queue_size = 64  # the default of 5 resets connections when a page fires several requests at once

    def __init__(self, host: str, port: int, db_path, wikis: dict[str, Path] | None = None,
                 remote_actions: bool = False):
        if ":" in host:
            self.address_family = socket.AF_INET6
        super().__init__((host, port), Handler)
        self.db_path = db_path
        self.wikis, self.remote_actions = wikis or {}, remote_actions
        self.locks = {path: threading.Lock() for path in _POSTS}
        self.fetching = self.locks["/api/abstracts"]
        self.loopback = ipaddress.ip_address(self.server_address[0]).is_loopback

    @property
    def actions(self) -> bool:
        """May the page add papers to Zotero and wikis? Only from this computer, unless remote_actions says so."""
        return self.loopback or self.remote_actions

    def meta(self) -> dict:
        """What the page needs to know about this server, for /api/meta."""
        return {"actions": self.actions, "wikis": [[name, str(path)] for name, path in self.wikis.items()],
                "max_zotero": MAX_ZOTERO, "max_wiki": MAX_WIKI}

    def host_ok(self, name: str) -> bool:
        """Is this a name the server can rightly be reached by? Any other name means DNS rebinding."""
        if name in ("127.0.0.1", "localhost", "::1"):
            return True
        if self.loopback:
            return False
        try:  # listening beyond this computer (--host 0.0.0.0): its addresses and its own names
            ipaddress.ip_address(name)
            return True
        except ValueError:
            me = socket.gethostname().lower()
            return name in (me, me.split(".")[0] + ".local")

    def server_bind(self) -> None:  # HTTPServer's version looks up the host name, which can take seconds
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):  # Windows
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]


def make_server(host: str = "127.0.0.1", port: int = 8765, store: Store | None = None, *, wikis=(),
                remote_actions: bool = False) -> Server:
    """Bind the server without starting it (port=0 picks a free port). Only store's path is used.
    wikis: folders the page may add papers to (wiki.build), listed by label (wiki_labels); none, and it can't.
    remote_actions: let pages from other computers add to Zotero and the wikis when host isn't this computer's
    (off: with --host 0.0.0.0, anyone on the network could otherwise)."""
    labels = wiki_labels(wikis)  # (a file where a folder should be: NotADirectoryError, an OSError)
    if store is None:
        store = Store()
        store.db.close()
    path = store.path
    try:
        return Server(host, port, path, labels, remote_actions)
    except OSError as e:
        # Windows says 10048 (in use) or 10013 (another program holds the port exclusively)
        if e.errno == errno.EADDRINUSE or getattr(e, "winerror", None) in (10048, 10013):
            raise OSError(e.errno, f"port {port} is already in use (is confpapers serve already running?); "
                                   "choose another port") from None
        raise


def _warm_up(path) -> None:
    store = Store(path)
    try:
        tracks(store)
    finally:
        store.db.close()


def serve(host: str = "127.0.0.1", port: int = 8765, store: Store | None = None, open_browser: bool = True, *,
          wikis=(), remote_actions: bool = False) -> None:
    """Serve the paper store as a web page at http://host:port/ until Ctrl-C. wikis and remote_actions: as in
    make_server."""
    httpd = make_server(host, port, store, wikis=wikis, remote_actions=remote_actions)
    url = f"http://{f'[{host}]' if ':' in host else host or '127.0.0.1'}:{httpd.server_port}/"
    if not httpd.loopback:
        can = ("add papers to your Zotero and wikis, and " if httpd.actions else "") + \
            "press its Fetch abstracts button"
        print(f"warning: listening on {host or 'every address'}: anyone on your network can open this page and "
              f"{can}, which sends requests from this computer; host 127.0.0.1 (the default) keeps it to this "
              "computer" + ("" if httpd.actions else ", where the page can also add papers to Zotero and wikis"),
              file=sys.stderr, flush=True)
    if httpd.wikis:
        print("Adding to wikis in " + ", ".join(map(str, httpd.wikis.values())), file=sys.stderr, flush=True)
    print(f"Browsing {httpd.db_path} at {url}  (Ctrl-C to stop)", file=sys.stderr, flush=True)
    threading.Thread(target=_warm_up, args=(httpd.db_path,), daemon=True).start()
    if open_browser:
        webbrowser.open(url)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()


# ---------------------------------------------------------------- page

_CSS = r"""
:root { --bg: #fff; --fg: #1f2328; --muted: #656d76; --line: #e3e5e8; --soft: #f5f6f8; --accent: #2457d6;
  --sel: #eef3fe; --bad: #b42318; --head: 62px; color-scheme: light dark; }
@media (prefers-color-scheme: dark) {
  :root { --bg: #121315; --fg: #e3e4e6; --muted: #979ca4; --line: #2a2d32; --soft: #1b1d21; --accent: #8db2ff;
    --sel: #19212f; --bad: #ff8a80; }
}
* { box-sizing: border-box; }
[hidden] { display: none !important; }
body { margin: 0; background: var(--bg); color: var(--fg); font: 15px/1.5 system-ui, -apple-system, "Segoe UI",
  Roboto, sans-serif; display: grid; grid-template-columns: 320px minmax(0, 1fr); grid-template-areas: "head head" "side main"; }
form { display: contents; }
header { grid-area: head; position: sticky; top: 0; z-index: 2; height: var(--head); display: flex; align-items: center;
  gap: 16px; padding: 0 24px; background: var(--bg); border-bottom: 1px solid var(--line); }
.brand { font-weight: 650; letter-spacing: -.01em; width: 272px; flex: none; }
.brand span { color: var(--muted); font-weight: 400; }
.search { flex: 1; max-width: 860px; position: relative; }
#q { width: 100%; font: inherit; font-size: 16px; padding: 8px 40px 8px 12px; border: 1px solid var(--line);
  border-radius: 8px; background: var(--soft); color: inherit; }
.search kbd { position: absolute; right: 10px; top: 9px; pointer-events: none; }
#q:focus + kbd, #q:not(:placeholder-shown) + kbd { display: none; }
kbd { font: 11px/1 ui-monospace, SFMono-Regular, Menlo, monospace; padding: 3px 5px; border: 1px solid var(--line);
  border-bottom-width: 2px; border-radius: 4px; color: var(--muted); background: var(--bg); }
input:focus, select:focus { outline: 2px solid var(--accent); outline-offset: -1px; }
#q:focus { background: var(--bg); }
aside { grid-area: side; align-self: start; position: sticky; top: var(--head); max-height: calc(100vh - var(--head));
  overflow: auto; padding: 16px 18px 24px 24px; border-right: 1px solid var(--line); }
aside h2 { font-size: 11px; font-weight: 600; text-transform: uppercase; letter-spacing: .06em; color: var(--muted);
  margin: 18px 0 6px; }
aside h2:first-child { margin-top: 0; }
#share { font-size: 11px; text-transform: none; letter-spacing: 0; margin-left: 6px; }
aside label { display: block; font-size: 12px; color: var(--muted); margin-top: 12px; }
aside input:not([type=checkbox]), aside select { display: block; width: 100%; margin-top: 3px; font: inherit;
  font-size: 14px; padding: 5px 8px; border: 1px solid var(--line); border-radius: 6px; background: var(--bg); color: inherit; }
aside label.check { display: flex; gap: 6px; align-items: center; font-size: 13px; color: var(--fg); }
.chips { display: flex; flex-wrap: wrap; gap: 5px; }
.chips button, .plain { font: inherit; font-size: 13px; padding: 2px 9px; border-radius: 999px; border: 1px solid var(--line);
  background: var(--bg); color: var(--fg); cursor: pointer; }
.chips button[aria-pressed=true] { background: var(--accent); border-color: var(--accent); color: var(--bg); }
.plain { border-radius: 6px; margin-top: 14px; color: var(--muted); }
#grid table { border-collapse: collapse; font-size: 10.5px; font-variant-numeric: tabular-nums; }
#grid th { font-weight: 500; color: var(--muted); }
#grid th, #grid td { padding: 0 0 1px 1px; }
#grid button { all: unset; box-sizing: border-box; display: block; width: 100%; min-width: 22px; padding: 1px 2px;
  text-align: right; border-radius: 3px; cursor: pointer; }
#grid thead button { writing-mode: vertical-rl; transform: rotate(180deg); text-align: left; padding: 3px 0; margin: auto; width: auto; }
#grid td button { background: color-mix(in srgb, var(--accent) calc(var(--a, 0) * 45%), transparent); }
#grid button:hover, #grid button:focus-visible { outline: 1px solid var(--accent); }
#grid tr.total th, #grid tr.total td { border-top: 1px solid var(--line); }
.keys { margin-top: 22px; font-size: 12px; color: var(--muted); line-height: 2; }
main { grid-area: main; min-width: 0; padding: 0 24px 40px; max-width: 960px; }
#bar { display: flex; flex-wrap: wrap; gap: 6px 18px; align-items: center; padding: 12px 0 10px; font-size: 13px;
  color: var(--muted); border-bottom: 1px solid var(--line); }
#status { color: var(--fg); }
#status.bad, .bad { color: var(--bad); }
#exports a { color: var(--accent); text-decoration: none; margin-left: 6px; }
#exports a.off { color: var(--muted); cursor: not-allowed; text-decoration: none; }
#exports a:hover, .links a:hover { text-decoration: underline; }
#fetch { margin: 0; padding: 2px 10px; color: var(--fg); }
#fetch:disabled { opacity: .6; cursor: progress; }
#adds .link { margin-left: 6px; }
#adds .link:hover, #act .link:hover { text-decoration: underline; }
#adds .link[aria-expanded=true] { text-decoration: underline; text-underline-offset: 3px; }
.pick { margin: 0; accent-color: var(--accent); cursor: pointer; }
#act { margin: 12px 0 0; padding: 10px 14px 12px; border: 1px solid var(--line); border-radius: 8px;
  background: var(--soft); font-size: 13px; }
#act .row { display: flex; flex-wrap: wrap; align-items: center; gap: 6px 10px; }
#act > * + * { margin-top: 8px; }
#act .tools { margin-left: auto; display: flex; gap: 14px; color: var(--muted); }
#act select { font: inherit; max-width: 100%; padding: 3px 6px; border: 1px solid var(--line); border-radius: 6px;
  background: var(--bg); color: var(--fg); }
#act label { display: flex; gap: 6px; align-items: center; width: fit-content; }
#go { margin: 0; padding: 3px 12px; background: var(--accent); border-color: var(--accent); color: var(--bg); }
#go:disabled { opacity: .5; cursor: default; }
#actmsg:empty, #acthint:empty { display: none; }
#actmsg ul { margin: 4px 0 0; padding-left: 18px; }
#acthint { margin-bottom: 0; color: var(--muted); }
#act code { font: 12px ui-monospace, SFMono-Regular, Menlo, monospace; }
#note { font-size: 13px; color: var(--muted); margin: 10px 0 0; }
#seed { font-size: 14px; margin: 12px 0 0; padding: 8px 12px; background: var(--sel); border-radius: 6px; }
#sort { font: inherit; font-size: 13px; padding: 2px 6px; border: 1px solid var(--line);
  border-radius: 6px; background: var(--bg); color: var(--fg); }
#results { list-style: none; margin: 0; padding: 0; }
.paper { scroll-margin-top: calc(var(--head) + 8px); padding: 12px 14px 12px 12px; border-bottom: 1px solid var(--line); border-left: 3px solid transparent; }
.paper.sel { background: var(--sel); border-left-color: var(--accent); }
.meta { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; font-size: 12px; color: var(--muted); }
.badge { color: var(--accent); font-weight: 600; text-transform: capitalize; }
.venue { font-weight: 600; color: var(--fg); background: var(--soft); border: 1px solid var(--line); border-radius: 4px; padding: 0 6px; }
.paper h3 { margin: 3px 0 1px; font-size: 16px; font-weight: 600; line-height: 1.35; }
button.title { all: unset; cursor: pointer; overflow-wrap: anywhere; }
button.title:hover { color: var(--accent); }
button.title:focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; }
.authors { font-size: 13.5px; color: var(--muted); }
.authors a { color: inherit; text-decoration: none; }
.authors a:hover { color: var(--accent); text-decoration: underline; }
.links { display: flex; flex-wrap: wrap; gap: 2px 14px; font-size: 13px; margin-top: 3px; }
.links .actions { display: flex; gap: 14px; padding-left: 14px; border-left: 1px solid var(--line); }
.links a.lookup { color: var(--muted); }
.links a, .link { color: var(--accent); background: none; border: 0; padding: 0; font: inherit; cursor: pointer; text-decoration: none; }
.abstract { margin: 8px 0 2px; font-size: 14px; line-height: 1.6; max-width: 78ch; overflow-wrap: anywhere; }
.muted { color: var(--muted); }
pre.bib { font-size: 12px; background: var(--soft); border: 1px solid var(--line); border-radius: 6px; padding: 8px;
  overflow: auto; user-select: all; }
.empty { padding: 40px 12px; color: var(--muted); }
#more { display: block; margin: 16px auto; }
@media (max-width: 820px) {
  body { display: block; }
  header { position: static; height: auto; padding: 10px 14px; flex-wrap: wrap; gap: 8px; }
  .brand { width: auto; }
  .search { flex-basis: 100%; }
  .keys, #grid, #gridhead { display: none; }
  aside { position: static; max-height: none; border-right: 0; border-bottom: 1px solid var(--line); padding: 12px 14px; }
  main { padding: 0 10px 40px; }
}
"""

_JS = r"""
"use strict";
const $ = id => document.getElementById(id);
const q = $("q"), y = $("y"), a = $("a"), t = $("t"), titleOnly = $("title"), sort = $("sort"), list = $("results");
const PAGE = 50, SHORT = {"EMNLP-Findings": "Findings"}, AUTHORS_SHOWN = 12;
const LABEL = {bibtex: "BibTeX", ris: "RIS", csv: "CSV", json: "JSON", jsonl: "JSONL", md: "Markdown", html: "HTML",
               text: "Text"};
const SORT_LABEL = {relevance: "Best match", year: "Newest first", oldest: "Oldest first", title: "Title A-Z"};
let meta = {venues: [], formats: [], sorts: [], total: 0, actions: false, wikis: []};
let venues = new Set(), papers = [], total = 0, sel = -1;
let like = "";  // id of the paper whose similar papers are shown, if any
let lastQs = "", seq = 0, ctrl = null, loading = false, ready = false, typed = false, timer = 0, ms = 0;
let counts = [], share = false;
const tried = new Set();

function el(tag, cls, text) {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text != null) e.textContent = text;
  return e;
}
const button = (cls, text, act) => { const b = el("button", cls, text); b.type = "button"; if (act) b.dataset.act = act; return b; };
const safeUrl = u => /^https?:\/\//i.test(u || "") ? u : null;
const LOOKUP = /^https?:\/\/(scholar\.google\.|www\.semanticscholar\.org\/search|arxiv\.org\/search|www\.google\.)/i;
const num = n => n.toLocaleString("en-US");
const plural = (n, w) => `${num(n)} ${w}${n === 1 ? "" : "s"}`;
const compact = n => n >= 10000 ? `${Math.round(n / 1000)}k` : String(n);

async function get(url, opts) {
  try {
    const res = await fetch(url, opts);
    const body = await res.json();
    return res.ok ? body : {error: body.error || res.statusText};
  } catch (e) {
    return e.name === "AbortError" ? null : {error: "Can't reach the server. Is confpapers serve still running?"};
  }
}

// ---- form <-> URL

function params() {
  const p = new URLSearchParams();
  const set = (k, v) => { if (v) p.set(k, v); };
  set("q", q.value.trim());
  set("v", [...venues].join(","));
  set("y", y.value.trim());
  set("a", a.value.trim());
  set("t", t.value);
  set("title", titleOnly.checked ? "1" : "");
  set("sort", sort.value === "relevance" ? "" : sort.value);
  set("similar", like);
  return p;
}

function fill(p) {
  q.value = p.get("q") || ""; y.value = p.get("y") || ""; a.value = p.get("a") || "";
  const track = p.get("t") || "";
  if (track && ![...t.options].some(o => o.value === track)) t.append(new Option(track, track));
  t.value = track;
  titleOnly.checked = ["1", "true", "on", "yes"].includes(p.get("title"));
  sort.value = meta.sorts.includes(p.get("sort")) ? p.get("sort") : "relevance";
  like = p.get("similar") || "";
  venues = new Set((p.get("v") || "").split(",").filter(Boolean));
  drawVenues();
}

// ---- searching

// history_: "push" a new history entry, "replace" the current one, or "none" (going back or forward).
// place: {n, y, sel} to show that many papers, scrolled and selected as before, instead of the first page.
async function run(history_ = "replace", place = null, fromTyping = false) {
  clearTimeout(timer);
  const qs = params().toString();
  const url = qs ? "?" + qs : location.pathname, same = (qs ? "?" + qs : "") === location.search;
  if (history_ === "push" && !same) {
    history.replaceState(here(), "", location.href);  // so Back returns to this spot
    history.pushState(null, "", url);
  } else if (history_ !== "none") history.replaceState(null, "", url);
  typed = fromTyping;
  const what = like ? "similar papers" : q.value.trim() || a.value.trim();
  document.title = what ? `${what} · confpapers` : "confpapers";
  lastQs = qs;
  drawExports();
  const my = ++seq;
  if (ctrl) ctrl.abort();
  ctrl = new AbortController();
  setStatus("Searching…");
  ready = false;
  const n = place ? Math.min(Math.max(place.n || 0, PAGE), 500) : PAGE;
  const r = await get(`/api/search?${qs}${qs ? "&" : ""}n=${n}`, {signal: ctrl.signal});
  if (my !== seq || !r) return;
  if (r.error) return setStatus(r.error, true);
  ready = true;
  papers = r.papers; total = r.total; ms = r.ms; sel = -1;
  venues = new Set(r.venues); drawVenues();
  list.replaceChildren(...papers.map(card));
  if (!papers.length) list.append(emptyMessage());
  counts = r.counts; drawGrid(); drawStatus(); drawNote(r.missing); drawFetch(); drawSeed(r.seed); drawExports();
  drawAdds();
  window.scrollTo(0, place ? place.y || 0 : 0);
  if (place && place.sel >= 0) select(place.sel, false, true);
}

function here() { return {n: papers.length, y: window.scrollY, sel}; }

async function more() {
  if (loading || !ready || papers.length >= total) return;
  loading = true;
  const my = seq, p = new URLSearchParams(lastQs);
  p.set("offset", papers.length); p.set("n", PAGE);
  const r = await get("/api/search?" + p);
  loading = false;
  if (my !== seq || !r) return;
  if (r.error) return setStatus(r.error, true);
  papers.push(...r.papers);
  list.append(...r.papers.map(card));
  drawStatus(); drawFetch(); drawAdds();
}

// Live search while typing: the first search after anything else gets its own history entry, the rest update it.
function later() { clearTimeout(timer); timer = setTimeout(() => run(typed ? "replace" : "push", null, true), 250); }

// ---- drawing

function setStatus(text, bad) { const s = $("status"); s.textContent = text; s.className = bad ? "bad" : ""; }

function drawStatus() {
  let s = plural(total, "paper");
  if (papers.length < total) s += ` · showing ${num(papers.length)}`;
  setStatus(`${s} · ${ms} ms`);
  $("more").hidden = papers.length >= total;
}

function drawVenues() {
  $("venues").replaceChildren(...meta.venues.map(v => {
    const b = button("", v, "venue");
    b.dataset.v = v;
    b.setAttribute("aria-pressed", venues.has(v));
    return b;
  }));
}

function drawExports() {
  const box = $("exports");
  box.replaceChildren("Export:");
  for (const f of meta.formats) {
    const link = el("a", "", LABEL[f] || f);
    if (f === "html" && ready && total > meta.max_html) {  // the server would refuse: one page can't hold them all
      link.className = "off";
      link.title = `An HTML page holds at most ${num(meta.max_html)} papers. Narrow the search, or pick another format.`;
    } else {
      link.href = `/export?fmt=${f}${lastQs ? "&" + lastQs : ""}`;
      link.download = "";
    }
    box.append(link);
  }
}

function drawNote(missing) {
  const n = $("note");
  n.hidden = !(missing && missing[0]);
  if (!n.hidden) n.textContent = `Only titles were searched for ${num(missing[0])} of the ${plural(missing[1], "paper")} `
    + "in these filters: their abstracts aren't stored yet (Fetch button above, or confpapers abstracts).";
}

function drawSeed(seed) {
  const box = $("seed");
  box.hidden = !like;
  sort.disabled = !!like;
  if (!like) return;
  const title = el("b", "", seed ? seed.title : like);
  box.replaceChildren("Papers most like ", title, seed ? ` (${seed.venue} ${seed.year})` : "",
                      " within the venue, year and track filters. ", button("link", "Back to search", "unlike"));
}

function drawFetch() {
  const b = $("fetch"), n = papers.filter(p => p.fetchable && !tried.has(p.id)).length;
  b.hidden = !n;
  b.textContent = n > 100 ? "Fetch the first 100 missing abstracts" : `Fetch ${plural(n, "missing abstract")}`;
}

function emptyMessage() {
  const d = el("li", "empty");
  d.textContent = !meta.total ? "Nothing is stored yet. Download some papers first, e.g. confpapers sync ICLR 2024, then reload."
    : like ? "No similar papers found: its title and abstract share no distinctive words with other papers in these "
             + "filters. Papers without an abstract stored give little to go on."
    : "No papers match. Try fewer words, OR, a prefix like learn*, or fewer filters.";
  return d;
}

function card(p) {
  const li = el("li", "paper");
  li.dataset.id = p.id;
  li.paper = p;
  const top = el("div", "meta");
  if (meta.actions) {  // ticked papers can be added to Zotero or a wiki
    const box = el("input", "pick");
    box.type = "checkbox"; box.checked = picked.has(p.id); box.dataset.act = "pick";
    box.title = "Pick this paper to add it to Zotero or a wiki (x)";
    box.setAttribute("aria-label", "Pick this paper");
    top.append(box);
  }
  top.append(el("span", "venue", `${p.venue} ${p.year}`));
  if (["oral", "spotlight"].includes(p.presentation)) top.append(el("span", "badge", p.presentation));
  if (p.track && !["main", "findings"].includes(p.track)) top.append(el("span", "", p.track));
  if (p.citations != null) top.append(el("span", "", `cited ${num(p.citations)}×`));
  const h = el("h3");
  const tb = button("title", p.title, "abs");
  tb.setAttribute("aria-expanded", "false");
  tb.title = "Show the abstract (o)";
  h.append(tb);
  const au = el("div", "authors"), rest = el("span", "rest");
  rest.hidden = true;
  if (!p.authors.length) au.append(el("span", "", "authors unknown"));
  p.authors.forEach((name, i) => {
    const box = i < AUTHORS_SHOWN ? au : rest, link = el("a", "", name);
    link.href = "?" + new URLSearchParams({a: name});
    link.dataset.act = "author";
    box.append(i ? ", " : "", link);
  });
  if (rest.childNodes.length) au.append(rest, " ", button("link", `+${p.authors.length - AUTHORS_SHOWN} more`, "allauthors"));
  const links = el("div", "links"), lookups = [];
  for (const [label, u] of p.links || []) {
    if (!safeUrl(u)) continue;
    const l = el("a", "", label);
    l.href = u; l.target = "_blank"; l.rel = "noopener noreferrer";
    // searches for the title elsewhere go last, quieter than the paper's own links
    if (LOOKUP.test(u)) { l.className = "lookup"; lookups.push(l); } else links.append(l);
  }
  const actions = el("span", "actions");
  actions.append(button("link", "Copy BibTeX", "bib"));
  actions.append(button("link", "Similar", "similar"));
  links.append(actions, ...lookups);
  const abs = el("p", "abstract" + (p.abstract ? "" : " muted"), p.abstract ||
    (p.fetchable ? "No abstract stored yet. Use the Fetch button above to read it from the official page."
                 : "No abstract available."));
  abs.hidden = true;
  li.append(top, h, au, links, abs);
  return li;
}

function drawGrid() {
  const g = $("grid"), shares = counts.length && counts[0].length > 3;  // shares need papers per venue-year
  g.replaceChildren();
  $("gridhead").hidden = !counts.length;
  $("share").hidden = !shares;
  $("share").textContent = share ? "show counts" : "show % of papers";
  if (!counts.length) return;
  const mode = shares && share;
  const vs = meta.venues.filter(v => counts.some(c => c[0] === v));
  const ys = [...new Set(counts.map(c => c[1]))].sort((x, z) => z - x);
  const cell = new Map(counts.map(c => [`${c[0]} ${c[1]}`, c]));
  const value = c => mode ? c[2] / c[3] : c[2], max = Math.max(...counts.map(value));
  const pct = (n, of) => (100 * n / of).toFixed(n < of / 100 ? 2 : n < of / 10 ? 1 : 0);
  const ofAll = (n, of) => of ? ` of ${num(of)} (${pct(n, of)}%)` : "";
  const cellButton = (text, v, yr, n, of) => {
    const b = button("", text, "cell");
    if (v) b.dataset.v = v;
    if (yr) b.dataset.y = yr;
    if (n != null) b.title = `${v || "All venues"} ${yr || ""}: ${plural(n, "paper")}${ofAll(n, of)} match`;
    return b;
  };
  const table = el("table"), thead = el("thead"), head = el("tr");
  head.append(el("th"));
  for (const v of vs) { const th = el("th"); th.append(cellButton(SHORT[v] || v, v)); th.firstChild.title = `Only ${v}`; head.append(th); }
  thead.append(head);
  table.append(thead);
  for (const yr of ys) {
    const tr = el("tr"), th = el("th");
    th.append(cellButton(String(yr), null, yr));
    th.firstChild.title = `Only ${yr}`;
    tr.append(th);
    for (const v of vs) {
      const td = el("td"), c = cell.get(`${v} ${yr}`), n = c && c[2];
      if (n) {
        const b = cellButton(mode ? pct(n, c[3]) : compact(n), v, yr, n, c[3]);
        b.style.setProperty("--a", Math.sqrt(value(c) / max).toFixed(3));
        td.append(b);
      }
      tr.append(td);
    }
    table.append(tr);
  }
  const tot = el("tr", "total");
  tot.append(el("th", "", "all"));
  for (const v of vs) {
    const td = el("td"), n = counts.filter(c => c[0] === v).reduce((s, c) => s + c[2], 0);
    td.append(cellButton(compact(n), v, null, n));
    tot.append(td);
  }
  table.append(tot);
  g.append(table);
}

// ---- actions

function select(i, scroll = true, focus = scroll) {
  const items = list.querySelectorAll(".paper");
  if (!items.length) return;
  i = Math.max(0, Math.min(i, items.length - 1));
  if (items[sel]) items[sel].classList.remove("sel");
  sel = i;
  items[i].classList.add("sel");
  if (focus) items[i].querySelector("button.title").focus({preventScroll: true});
  if (scroll) items[i].scrollIntoView({block: "nearest"});
  if (i >= items.length - 3) more();
}

function toggle(li) {
  const abs = li.querySelector(".abstract"), b = li.querySelector("button.title");
  abs.hidden = !abs.hidden;
  b.setAttribute("aria-expanded", !abs.hidden);
}

async function copyBib(li) {
  const b = li.querySelector('[data-act="bib"]'), text = li.paper.bibtex;
  try {
    await navigator.clipboard.writeText(text);
    b.textContent = "Copied";
    setTimeout(() => { b.textContent = "Copy BibTeX"; }, 1200);
  } catch {
    let pre = li.querySelector("pre.bib");
    if (pre) return pre.remove();
    pre = el("pre", "bib", text);
    li.append(pre);
  }
}

function showSimilar(li) {
  like = li.dataset.id;
  run("push");
}

async function fetchAbstracts() {
  const ids = papers.filter(p => p.fetchable && !tried.has(p.id)).slice(0, 100).map(p => p.id);
  if (!ids.length) return;
  const b = $("fetch"), my = seq;
  b.disabled = true;
  b.textContent = `Reading ${plural(ids.length, "paper page")}…`;
  const r = await get("/api/abstracts", {method: "POST", headers: {"Content-Type": "application/json"},
                                         body: JSON.stringify({ids})});
  b.disabled = false;
  ids.forEach(id => tried.add(id));
  if (my !== seq) return drawFetch();  // a newer search has replaced these results
  if (!r || r.error) { drawFetch(); return setStatus(r ? r.error : "Stopped", true); }
  // New abstracts change which papers match and how they rank, so reload what's shown, keeping the place.
  await run("none", here());
  if (my + 1 === seq) setStatus(`${$("status").textContent} · got ${plural(r.filled, "abstract")}` +
                                (r.missing ? `, ${num(r.missing)} not available from the official pages` : ""));
}

// ---- adding papers to Zotero or a wiki: the papers ticked (kept across searches), or every match of the search

const picked = new Set(), dests = {};  // ids of the ticked papers; the destination last chosen in each panel
let panel = "", want = "", armed = "", busy = false, zot = null, zseq = 0;  // zot: what /api/zotero said

function pick(li, on) {
  if (on) picked.add(li.dataset.id); else picked.delete(li.dataset.id);
  const box = li.querySelector(".pick");
  if (box) box.checked = on;
}

const chosen = () => $("which").value === "picked" ? picked.size : ready ? total : 0;
const cap = () => panel === "zotero" ? meta.max_zotero : meta.max_wiki;
const stake = () => `${$("which").value} ${chosen()} ${lastQs}`;  // what a confirmation to add many papers was for

function drawAdds() {
  $("adds").hidden = !meta.actions;
  $("towiki").hidden = !meta.wikis.length;
  $("addlabel").textContent = picked.size ? `Add ${num(picked.size)} picked to:` : "Add to:";
  for (const b of $("adds").querySelectorAll("button")) b.setAttribute("aria-expanded", b.dataset.to === panel);
  if (!panel) return;
  const which = $("which"), all = !ready ? "all matches" : total === 1 ? "the 1 match" : `all ${num(total)} matches`;
  which.replaceChildren(...(picked.size ? [new Option(`the ${plural(picked.size, "picked paper")}`, "picked")] : []),
                        new Option(all, "all"));
  which.value = picked.size && want !== "all" ? "picked" : "all";
  const shown = list.querySelectorAll(".paper").length, tools = $("act").querySelector(".tools");
  tools.children[0].textContent = `Pick the ${num(shown)} shown`;
  tools.children[0].hidden = !shown;
  tools.children[1].hidden = !picked.size;
  if (armed && armed !== stake()) { armed = ""; say(""); }  // the papers have changed since
  drawGo();
}

function drawGo() {
  const go = $("go"), n = chosen();
  go.disabled = busy || !n || (panel === "zotero" && !zot);
  go.textContent = busy ? "Adding…" : armed ? `Yes, add all ${num(n)}` : `Add ${plural(n, "paper")}`;
}

function say(text, bad = false, retry = false) {
  const m = $("actmsg");
  m.className = bad ? "bad" : "";
  m.replaceChildren(text);
  if (retry) m.append(" ", button("link", "Try again", "retry"));
}

function openPanel(to) {
  if (busy) return;  // an add can't be stopped: its panel stays to say how it went
  if (panel === to) return closePanel();
  panel = to; want = ""; armed = "";
  $("act").hidden = false;
  $("acttitle").textContent = to === "zotero" ? "Add to Zotero" : "Add to a wiki";
  say("");
  $("acthint").replaceChildren(...(to === "zotero" && !meta.wikis.length ? ["To add papers to a research wiki of "
    + "notes too, start the page with ", el("code", "", "confpapers serve --wiki DIR"), "."] : []));
  if (to === "zotero") loadZotero();
  else {
    const dest = $("dest");
    dest.replaceChildren(...meta.wikis.map(([name, path]) => {
      const o = new Option(name, name); o.title = path; return o;  // the label goes back, never the folder
    }));
    dest.disabled = false;
    if (meta.wikis.some(w => w[0] === dests.wiki)) dest.value = dests.wiki;
    dest.title = dest.selectedOptions[0] ? dest.selectedOptions[0].title : "";
    $("skiprow").hidden = true;
  }
  drawAdds();
}

function closePanel() {
  if (busy) return;
  panel = ""; zseq++;
  $("act").hidden = true;
  drawAdds();
}

// Zotero's collections are read each time the panel opens, so new ones show up.
async function loadZotero() {
  const dest = $("dest"), skip = $("skip"), my = ++zseq;
  zot = null;
  $("skiprow").hidden = true;  // until Zotero says whether the library can be read
  dest.replaceChildren(new Option("Reading your Zotero collections…", ""));
  dest.disabled = skip.disabled = true;
  dest.title = "";
  say(""); drawGo();
  const r = await get("/api/zotero");
  if (my !== zseq) return;
  if (!r || r.error) {
    dest.replaceChildren(new Option("Zotero can't be reached", ""));
    return say(r ? r.error : "Stopped", true, true);
  }
  zot = r;
  const option = ([value, label, name]) => { const o = new Option(label, value); o.dataset.name = name; return o; };
  dest.replaceChildren(...(r.default != null ? [option(["", `Selected in Zotero: ${r.default}`, r.default])] : []),
    ...r.libraries.map(([lib, cols]) => {
      const g = el("optgroup"); g.label = lib; g.append(...cols.map(option)); return g;
    }));
  if ([...dest.options].some(o => o.value === dests.zotero)) dest.value = dests.zotero;
  dest.disabled = false;
  skip.disabled = !!r.skip; skip.checked = !r.skip;
  $("skiprow").hidden = false;
  if (r.skip) $("acthint").prepend(r.skip, " ");
  drawGo();
}

async function add() {
  const to = panel, n = chosen();
  if (n > cap() && armed !== stake()) {  // as the command line's --zotero needs --yes past 500
    armed = stake(); drawGo();
    return say(`That's ${plural(n, "paper")}, more than ${num(cap())} at once. Add them all?`);
  }
  const opt = $("dest").selectedOptions[0];
  const body = $("which").value === "picked" ? {ids: [...picked]} : {search: lastQs};
  if (armed) body.confirm = true;
  if (to === "zotero") Object.assign(body, {collection: opt.value, skip: !$("skip").disabled && $("skip").checked});
  else body.wiki = opt.value;
  busy = true; armed = ""; drawGo();
  say(to === "zotero" ? `Adding ${plural(n, "paper")} to Zotero…` : `Writing notes for ${plural(n, "paper")}…`);
  const r = await get(`/api/${to}`, {method: "POST", headers: {"Content-Type": "application/json"},
                                     body: JSON.stringify(body)});
  busy = false; drawGo();
  if (!r || r.error) return say(r ? r.error : "Stopped", true);
  if (to === "wiki") return say((r.added ? `Added ${plural(r.added, "note")} to ${r.wiki}` +
    (r.already ? `, ${num(r.already)} already there` : "")
    : `${r.already === 1 ? "The paper is" : `All ${num(r.already)} papers are`} already in ${r.wiki}`)
    + ` · ${plural(r.papers, "paper")} in the wiki now.`);
  say(r.added ? `Added ${plural(r.added, "paper")} to ${opt.dataset.name}.` : "Nothing added.");
  const m = $("actmsg");
  if (r.skipped) m.append(` Left out ${num(r.skipped)} already in your library.`);
  if (r.failed.length) {
    m.className = "bad";
    const ul = el("ul");
    for (const [title, why] of r.failed.slice(0, 10)) ul.append(el("li", "", `Not added: ${title} (${why})`));
    if (r.failed.length > 10) ul.append(el("li", "", `and ${num(r.failed.length - 10)} more`));
    m.append(ul);
  }
}

list.addEventListener("click", e => {
  const li = e.target.closest(".paper"), act = e.target.closest("[data-act]");
  if (!li) return;
  select([...list.querySelectorAll(".paper")].indexOf(li), false);
  if (!act) return;
  const kind = act.dataset.act;
  if (kind === "abs") toggle(li);
  else if (kind === "bib") copyBib(li);
  else if (kind === "allauthors") { li.querySelector(".rest").hidden = false; act.remove(); }
  else if (kind === "similar") showSimilar(li);
  else if (kind === "pick") { pick(li, act.checked); drawAdds(); }
  else if (kind === "author" && !(e.metaKey || e.ctrlKey || e.shiftKey || e.altKey)) {
    e.preventDefault();
    fill(new URLSearchParams({a: act.textContent}));
    run("push");
  }
});

$("venues").addEventListener("click", e => {
  const v = e.target.closest("button")?.dataset.v;
  if (!v) return;
  if (venues.has(v)) venues.delete(v); else venues.add(v);
  drawVenues();
  run("push");
});

$("share").addEventListener("click", () => { share = !share; drawGrid(); });
$("grid").addEventListener("click", e => {
  const b = e.target.closest("button");
  if (!b) return;
  if (b.dataset.v) { venues = new Set([b.dataset.v]); drawVenues(); }
  if (b.dataset.y) y.value = b.dataset.y;
  run("push");
});

$("f").addEventListener("submit", e => { e.preventDefault(); run("push"); });
for (const input of [q, y, a]) {
  input.addEventListener("input", () => { if (input !== y) like = ""; later(); });
  input.addEventListener("blur", () => { typed = false; });  // the next thing typed is a new search
  input.addEventListener("keydown", e => { if (e.key === "Enter") { e.preventDefault(); run("push"); } });
}
for (const input of [t, titleOnly, sort]) input.addEventListener("change", () => run("push"));
$("clear").addEventListener("click", () => { venues.clear(); y.value = a.value = t.value = ""; titleOnly.checked = false; drawVenues(); run("push"); });
$("fetch").addEventListener("click", fetchAbstracts);
$("seed").addEventListener("click", e => { if (e.target.dataset.act === "unlike") { like = ""; run("push"); } });
$("more").addEventListener("click", more);
$("adds").addEventListener("click", e => { const b = e.target.closest("button"); if (b) openPanel(b.dataset.to); });
$("act").addEventListener("click", e => {
  const act = e.target.closest("[data-act]")?.dataset.act;
  if (act === "close") closePanel();
  else if (act === "pickall") { for (const li of list.querySelectorAll(".paper")) pick(li, true); drawAdds(); }
  else if (act === "clear") { picked.clear(); for (const b of list.querySelectorAll(".pick")) b.checked = false; drawAdds(); }
  else if (act === "retry") loadZotero();
});
$("which").addEventListener("change", () => { want = $("which").value; drawAdds(); });
$("dest").addEventListener("change", () => {
  dests[panel] = $("dest").value;
  $("dest").title = $("dest").selectedOptions[0].title;
  drawAdds();
});
$("go").addEventListener("click", add);
window.addEventListener("popstate", e => { fill(new URLSearchParams(location.search)); run("none", e.state); });
new IntersectionObserver(es => { if (es[0].isIntersecting && papers.length) more(); }, {rootMargin: "800px"}).observe($("sentinel"));

document.addEventListener("keydown", e => {
  const typing = e.target.matches("input:not([type=checkbox]), select, textarea");  // (j still moves after a tick)
  if (e.key === "Escape" && typing) { e.preventDefault(); return e.target.blur(); }  // Esc would clear a search box
  if (typing || e.metaKey || e.ctrlKey || e.altKey) return;
  const li = list.querySelectorAll(".paper")[sel], p = li && li.paper;
  const open = u => { if (safeUrl(u)) window.open(u, "_blank", "noopener"); };
  const keys = {
    "/": () => { q.focus(); q.select(); },
    j: () => select(sel + 1), k: () => select(sel - 1),
    o: () => li && toggle(li),
    p: () => p && open(p.pdf || p.url), u: () => p && open(p.url), b: () => li && copyBib(li),
    s: () => li && showSimilar(li),
    x: () => { if (li && meta.actions) { pick(li, !picked.has(li.dataset.id)); drawAdds(); } },
    Escape: () => { if (li) li.classList.remove("sel"); sel = -1; },
  };
  if (keys[e.key]) { e.preventDefault(); keys[e.key](); }
});

(async () => {
  const m = await get("/api/meta");
  if (!m || m.error) return setStatus(m ? m.error : "Can't load", true);
  meta = m;
  for (const tr of meta.tracks) t.append(new Option(tr, tr));
  for (const so of meta.sorts) sort.append(new Option(SORT_LABEL[so] || so, so));
  const years = meta.stored.map(s => s[1]);
  if (years.length) y.placeholder = `${Math.min(...years)}-${Math.max(...years)}, or 2019,2023`;
  $("store").textContent = `${plural(meta.total, "paper")} stored`;
  $("store").title = meta.path;
  $("pickkey").hidden = !meta.actions;
  drawAdds();
  fill(new URLSearchParams(location.search));
  if (!location.search) q.focus();  // a bookmarked search opens ready for j/k instead
  run("replace");
})();
"""

_HTML = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="color-scheme" content="light dark">
<title>confpapers</title>
<link rel="icon" href="data:,">
<style>{css}</style>
</head>
<body>
<form id="f" role="search" autocomplete="off">
<header>
  <div class="brand">confpapers <span id="store"></span></div>
  <div class="search">
    <input id="q" type="search" aria-label="Search titles and abstracts"
      placeholder='diffusion, "test-time adaptation", (gan OR vae) image, sparse autoenc*'>
    <kbd>/</kbd>
  </div>
</header>
<aside>
  <h2>Venues</h2>
  <div id="venues" class="chips"></div>
  <label>Years <input id="y" placeholder="2022-2025, or 2019,2023"></label>
  <label>Author <input id="a" placeholder="name, e.g. Kaiming He"></label>
  <label>Track <select id="t"><option value="">any</option></select></label>
  <label class="check"><input id="title" type="checkbox"> Match titles only</label>
  <button type="button" id="clear" class="plain">Clear filters</button>
  <h2 id="gridhead" hidden>Matches by year <button type="button" id="share" class="link"></button></h2>
  <div id="grid"></div>
  <div class="keys"><kbd>/</kbd> search &nbsp;<kbd>j</kbd> <kbd>k</kbd> move &nbsp;<kbd>o</kbd> abstract<br>
    <kbd>p</kbd> PDF &nbsp;<kbd>u</kbd> paper page &nbsp;<kbd>b</kbd> copy BibTeX<br>
    <kbd>s</kbd> similar papers &nbsp;<span id="pickkey" hidden><kbd>x</kbd> pick</span><br>
    <kbd>esc</kbd> leave a box</div>
</aside>
</form>
<main>
  <div id="bar">
    <span id="status" role="status">Loading…</span>
    <select id="sort" aria-label="Sort"></select>
    <span id="exports"></span>
    <span id="adds" hidden><span id="addlabel">Add to:</span><button type="button" class="link" data-to="zotero"
      aria-controls="act">Zotero</button><button type="button" class="link" data-to="wiki" id="towiki"
      aria-controls="act">Wiki</button></span>
    <button type="button" id="fetch" class="plain" hidden></button>
  </div>
  <section id="act" hidden aria-labelledby="acttitle">
    <div class="row"><b id="acttitle"></b><span class="tools"><button type="button" class="link" data-act="pickall">
      </button><button type="button" class="link" data-act="clear">Clear picks</button><button type="button"
      class="link" data-act="close">Close</button></span></div>
    <div class="row"><select id="which" aria-label="Papers to add"></select> to <select id="dest"
      aria-label="Where to add them"></select><button type="button" id="go" class="plain"></button></div>
    <div id="actmsg" role="status"></div>
    <label id="skiprow"><input id="skip" type="checkbox"> Leave out papers already in my library</label>
    <p id="acthint"></p>
  </section>
  <p id="seed" hidden></p>
  <p id="note" hidden></p>
  <ol id="results"></ol>
  <button type="button" id="more" class="plain" hidden>Load more</button>
  <div id="sentinel"></div>
</main>
<script>{js}</script>
</body>
</html>
"""


def _sha(s: str) -> str:
    return "'sha256-" + base64.b64encode(hashlib.sha256(s.encode()).digest()).decode() + "'"


PAGE = _HTML.replace("{css}", _CSS).replace("{js}", _JS).encode()
CSP = (f"default-src 'none'; script-src {_sha(_JS)}; style-src {_sha(_CSS)}; connect-src 'self'; img-src data:; "
       "base-uri 'none'; form-action 'none'; frame-ancestors 'none'")
