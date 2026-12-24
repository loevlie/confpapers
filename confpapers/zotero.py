"""Saving papers to Zotero, and finding which ones it already has.

Two ways in:
- The Zotero app, with no account or key, through the local connector server the browser extension uses:
  http://127.0.0.1:23119/connector/ (zotero/zotero, chrome/content/zotero/xpcom/server/server_connector.js and
  saveSession.js). The app must be running. Items go to the collection selected in Zotero, or to the one named.
- The Zotero Web API v3 with an API key (ZOTERO_API_KEY; https://www.zotero.org/support/dev/web_api/v3/basics):
  works without the app (it syncs the items in later) and creates a named collection if needed.

To leave out papers the library already has, it is read through Zotero 7's local API (http://127.0.0.1:23119/api/,
read-only, off until enabled in Zotero's Settings → Advanced; zotero.org/support/dev/web_api/v3/local_api), or
through the Web API when a key is set.

Nothing here runs unless asked: importing this module sends no request.
"""
from __future__ import annotations

import json
import os
import re
import secrets
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

import requests

from .display import clean, safe_url
from .export import proceedings
from .sources import USER_AGENT, Paper, offline
from .text import split_name

LOCAL = "http://127.0.0.1:23119"  # Zotero's own server: connector endpoints and, from Zotero 7, the local API
WEB = "https://api.zotero.org"
BATCH = 50          # the most objects one Web API write may hold; also papers per save in the app
TIMEOUT = 60        # seconds
MAX_WAIT = 600      # longest wait a Backoff or Retry-After header is honoured for; longer, and the save stops
KEYS_PAGE = "https://www.zotero.org/settings/keys"
NOT_RUNNING = ("Zotero isn't running: start the Zotero app and try again, or set ZOTERO_API_KEY to use "
               f"zotero.org instead (make a key at {KEYS_PAGE})")
LOCAL_OFF = ("Zotero's local API is off, so the library can't be read: in Zotero, open Settings → Advanced and "
             "turn on \"Allow other applications on this computer to communicate with Zotero\". Or set "
             f"ZOTERO_API_KEY to read it from zotero.org ({KEYS_PAGE})")
BAD_KEY = f"zotero.org refused the API key (check ZOTERO_API_KEY, or make a new key at {KEYS_PAGE})"
sleep = time.sleep  # looked up at call time, so it can be replaced


class ZoteroError(Exception):
    """Something the user can fix: Zotero not running, its local API off, a bad key, an unknown collection."""


@dataclass
class Saved:
    """What a save did: how many papers were saved, where, and the papers that failed with the reason."""
    count: int
    where: str
    failed: list[tuple[Paper, str]] = field(default_factory=list)


# ---------------------------------------------------------------- items

_ITEM_KEY = "23456789ABCDEFGHIJKLMNPQRSTUVWXYZ"  # the characters of a Zotero object key


def _creator(name: str) -> dict:
    first, last, suffix = split_name(clean(name))
    if not first:  # one name only
        return {"creatorType": "author", "name": last}
    return {"creatorType": "author", "firstName": first + (f", {suffix}" if suffix else ""), "lastName": last}


def item(p: Paper) -> dict:
    """The paper as a Zotero item (Web API JSON; the connector reads the same field names). A paper from one of
    the conferences is a conferencePaper with the proceedings named as in confpapers' BibTeX; a citing work from
    elsewhere is a preprint (arXiv) or a journalArticle under its venue's name."""
    where = proceedings(p)
    out = {"itemType": "conferencePaper", "title": clean(p.title),
           "creators": [_creator(a) for a in p.authors if clean(a)], "date": str(p.year or "")}
    if where:
        out.update({"proceedingsTitle": where["booktitle"], "publisher": where.get("publisher", ""),
                    "volume": where.get("volume", ""), "series": where.get("series", "")})
    elif "arxiv" in p.venue.lower():
        out.update(itemType="preprint", repository="arXiv")
    else:
        out.update(itemType="journalArticle", publicationTitle=clean(p.venue))
    out.update({"DOI": clean(p.doi), "url": safe_url(p.url), "abstractNote": clean(p.abstract),
                "libraryCatalog": clean(p.source)})
    return {k: v for k, v in out.items() if v not in ("", None)} | {"tags": []}


def _pdf(p: Paper) -> str:
    pdf = safe_url(p.pdf)
    return pdf if pdf and pdf != safe_url(p.url) else ""


# ---------------------------------------------------------------- the Zotero app (connector server)

def _local() -> requests.Session:
    s = requests.Session()
    s.trust_env = False  # never through a proxy: this is a server on this computer
    # Not a browser: Zotero cancels requests whose User-Agent starts with Mozilla/ or that carry an Origin header
    # (server.js), and a connector API version header older than its own makes saveItems ask the user to update.
    s.headers.update({"User-Agent": USER_AGENT})
    return s


def _call(s: requests.Session, method: str, path: str, **kw) -> requests.Response:
    try:
        return s.request(method, LOCAL + path, timeout=kw.pop("timeout", TIMEOUT), **kw)
    except requests.ConnectionError:
        raise ZoteroError(NOT_RUNNING) from None
    except requests.Timeout:
        raise ZoteroError(f"Zotero didn't answer within {TIMEOUT} s; is a dialog open in the app?") from None


def _ping(s: requests.Session) -> None:
    r = _call(s, "GET", "/connector/ping", timeout=5)
    if r.status_code != 200 or ("X-Zotero-Version" not in r.headers and "Zotero is running" not in r.text):
        raise ZoteroError(f"something other than Zotero answers at {LOCAL} (HTTP {r.status_code})")


def _paths(targets: list[dict]) -> list[tuple[str, str]]:
    """(id, path) for the app's save targets, listed depth first with levels: "My Library",
    "My Library/Reading/2024", ..."""
    out, stack = [], []
    for t in targets:
        level = int(t.get("level") or 0)
        stack[level:] = [str(t.get("name", ""))]
        out.append((str(t["id"]), "/".join(stack)))
    return out


def _parts(name: str) -> list[str]:
    return [part.strip() for part in name.strip().strip("/").split("/") if part.strip()]


def _named(paths: list[tuple[str, str]], name: str) -> list[tuple[str, str]]:
    """The (id, path) whose path is `name` or ends with it, ignoring case: a collection's name, its path below the
    library ("Reading/2024"), its full path, or a library's name."""
    want = "/".join(_parts(name)).lower()
    return [(i, path) for i, path in paths if path.lower() == want or path.lower().endswith("/" + want)]


def _several(name: str, hits: list[tuple[str, str]]) -> ZoteroError:
    return ZoteroError(f"several Zotero collections are called {name!r}: "
                       + ", ".join(repr(p) for _, p in hits[:6]) + "; give the one you mean as a path")


def find_collection(paths: list[tuple[str, str]], name: str) -> str:
    """The id of the one save target of the app called `name` (see _named). Raises ZoteroError if none or several
    are."""
    hits = _named(paths, name)
    if len(hits) == 1:
        return hits[0][0]
    if hits:
        raise _several(name, hits)
    known = ", ".join(repr(p.split("/", 1)[-1]) for _, p in paths if "/" in p)
    raise ZoteroError(f"Zotero has no collection called {name!r}" + (f" (it has {known[:300]})" if known else "")
                      + ". Create it in Zotero first (the app saves only to collections that exist), or set "
                        "ZOTERO_API_KEY to save through zotero.org, which creates it")


def _app_item(p: Paper, n: int) -> dict:
    """item(p) in the form the connector's saveItems takes: an id, unique within the save, which the app uses to
    find the item again (saveSession.js keys items by it, so without one updateSession would move only the
    last), and the PDF as a link. Zotero 7 keeps only linked web pages among connector attachments
    (translate_item.js, _canSaveAttachment), so the PDF link is typed text/html; it opens in the browser."""
    out = item(p) | {"id": f"confpapers-{n}", "notes": []}
    pdf = _pdf(p)
    out["attachments"] = [{"id": f"confpapers-{n}-pdf", "parentItem": out["id"], "title": "PDF", "url": pdf,
                           "mimeType": "text/html", "snapshot": False}] if pdf else []
    return out


def save_to_app(papers: list[Paper], collection: str | None = None) -> Saved:
    """Save papers to the running Zotero app, BATCH per request, with no API key. They go to the collection
    selected in Zotero, or to `collection` (a name or path; it must exist). Raises ZoteroError."""
    s = _local()
    _ping(s)
    r = _call(s, "POST", "/connector/getSelectedCollection", json={})
    if r.status_code != 200:
        raise ZoteroError(f"Zotero didn't say where it would save (HTTP {r.status_code})")
    sel = r.json()
    paths = _paths(sel.get("targets") or [])
    target, where = None, str(sel.get("name") or sel.get("libraryName") or "the selected collection")
    if collection:
        target = find_collection(paths, collection)
        where = dict(paths).get(target, collection)
        selected = f"C{sel['id']}" if sel.get("id") else f"L{sel.get('libraryID')}"
        target = None if target == selected else target
    for i in range(0, len(papers), BATCH):
        session = secrets.token_hex(8)
        batch = [_app_item(p, n) for n, p in enumerate(papers[i:i + BATCH], i)]
        r = _call(s, "POST", "/connector/saveItems", json={"sessionID": session, "items": batch})
        if r.status_code != 201:
            raise ZoteroError(f"Zotero didn't save the papers (HTTP {r.status_code}: {clean(r.text)[:200]}); "
                              f"{i} of {len(papers)} were saved")
        if target:  # move this save's items to the named collection, as the browser extension's popup does
            r = _call(s, "POST", "/connector/updateSession", json={"sessionID": session, "target": target,
                                                                  "tags": []})
            if r.status_code != 200:
                raise ZoteroError(f"Zotero saved the papers but didn't move them to {where!r} "
                                  f"(HTTP {r.status_code}: {clean(r.text)[:200]})")
    return Saved(len(papers), f"Zotero, in {where!r}")


# ---------------------------------------------------------------- zotero.org (Web API v3) and the local API

def _seconds(value) -> float:
    try:
        return max(0.0, float(value))
    except (TypeError, ValueError):
        return 0.0


class _API:
    """Requests to the Web API (or the local API, which answers the same requests) with the documented headers,
    honouring Backoff (wait before the next request) and 429/503 with Retry-After (wait, then retry)."""

    def __init__(self, base: str, key: str = "", local: bool = False):
        self.base, self.local, self.resume = base, local, 0.0
        self.s = _local() if local else requests.Session()
        self.s.headers.update({"User-Agent": USER_AGENT, "Zotero-API-Version": "3"})
        if key:
            self.s.headers["Zotero-API-Key"] = key

    def __call__(self, method: str, path: str, **kw) -> requests.Response:
        if offline() and not self.local:
            raise ZoteroError("offline mode: zotero.org isn't contacted (the Zotero app on this computer still is)")
        for attempt in range(6):
            if (wait := self.resume - time.monotonic()) > 0:
                sleep(wait)
            try:
                r = self.s.request(method, self.base + path, timeout=TIMEOUT, **kw)
            except requests.ConnectionError as e:
                raise ZoteroError(NOT_RUNNING if self.local else f"can't reach {self.base}: {e}") from None
            except requests.Timeout:
                raise ZoteroError(f"{self.base} didn't answer within {TIMEOUT} s") from None
            if back := _seconds(r.headers.get("Backoff")):
                self._pause(back)
            if r.status_code not in (429, 503):
                return self._check(r)
            self._pause(_seconds(r.headers.get("Retry-After")) or 2 ** attempt)
        raise ZoteroError(f"{self.base} is busy (HTTP {r.status_code}); try again later")

    def _pause(self, seconds: float) -> None:
        if seconds > MAX_WAIT:
            raise ZoteroError(f"{self.base} asked to wait {seconds:.0f} s before the next request; try again later")
        self.resume = max(self.resume, time.monotonic() + seconds)

    def _check(self, r: requests.Response) -> requests.Response:
        if r.ok:
            return r
        text = clean(r.text)[:200]
        if self.local and r.status_code == 403:
            raise ZoteroError(LOCAL_OFF)
        if self.local and r.status_code == 404:
            raise ZoteroError("this Zotero has no local API (it came with Zotero 7): update Zotero, or set "
                              "ZOTERO_API_KEY to read the library from zotero.org")
        if r.status_code in (401, 403):
            raise ZoteroError(BAD_KEY + (f": {text}" if text else ""))
        raise ZoteroError(f"{self.base} answered HTTP {r.status_code}: {text}")

    def pages(self, path: str, params: dict | None = None, limit: int | None = 100) -> list:
        """Every object of a multi-object request: the first page, then the rest (Total-Results says how many)
        up to 4 at a time, as the API asks."""
        params = dict(params or {}) | ({"limit": limit} if limit else {})
        r = self("GET", path, params=params)
        got = r.json()
        total, step = int(r.headers.get("Total-Results") or len(got)), len(got) or 1
        if len(got) < total:
            with ThreadPoolExecutor(4) as pool:
                for page in pool.map(lambda start: self("GET", path, params=params | {"limit": step,
                                                                                    "start": start}).json(),
                                     range(len(got), total, step)):
                    got += page
        return got

    def write(self, path: str, objects: list[dict]) -> dict:
        """POST up to BATCH new objects; {"successful": {index: object}, "failed": {index: {...}}, ...}. The write
        token makes a retry after a 429 or 503 safe: the API never applies one token twice."""
        r = self("POST", path, data=json.dumps(objects), headers={"Content-Type": "application/json",
                                                                  "Zotero-Write-Token": secrets.token_hex(16)})
        return r.json()


def _library(api: _API, library: str | None, write: bool = False) -> str:
    """The library's path prefix, "/users/123" or "/groups/456": from `library` or ZOTERO_LIBRARY_ID (with
    ZOTERO_LIBRARY_TYPE user or group), else the key's own user library (GET /keys/current)."""
    lib = (library or os.environ.get("ZOTERO_LIBRARY_ID", "")).strip().strip("/")
    if lib:
        if re.fullmatch(r"(users|groups)/\d+", lib):
            return "/" + lib
        if not lib.isdigit():
            raise ZoteroError(f"ZOTERO_LIBRARY_ID should be a number, users/NUMBER or groups/NUMBER, not {lib!r}")
        kind = os.environ.get("ZOTERO_LIBRARY_TYPE", "user").strip().lower().rstrip("s")
        if kind not in ("user", "group"):
            raise ZoteroError(f"ZOTERO_LIBRARY_TYPE should be user or group, not {kind!r}")
        return f"/{kind}s/{lib}"
    me = api("GET", "/keys/current").json()
    if write and not (me.get("access", {}).get("user", {}).get("write")):
        raise ZoteroError(f"this API key can't write to your library: give it write access at {KEYS_PAGE}")
    return f"/users/{me['userID']}"


def _new_key() -> str:
    return "".join(secrets.choice(_ITEM_KEY) for _ in range(8))


def _web_collection(api: _API, prefix: str, name: str) -> tuple[str, str]:
    """(key, path) of the collection called `name` (a name or path), created (with any missing parents) if the
    library has none. Several with that name: ZoteroError."""
    cols = api.pages(prefix + "/collections")
    data = {c["key"]: c["data"] for c in cols}

    def path(key: str) -> str:
        parts, seen = [], set()
        while key in data and key not in seen:
            seen.add(key)
            parts.append(data[key]["name"])
            key = data[key].get("parentCollection") or ""
        return "/".join(reversed(parts))
    hits = _named([(k, "/" + path(k)) for k in data], name)
    if len(hits) > 1:
        raise _several(name, hits)
    if hits:
        return hits[0][0], hits[0][1][1:]
    parent, made = "", []
    for part in _parts(name):
        made.append(part)
        have = [k for k, d in data.items() if d["name"].lower() == part.lower() and
                (d.get("parentCollection") or "") == parent]
        if have:
            parent = have[0]
            continue
        res = api.write(prefix + "/collections", [{"name": part, "parentCollection": parent or False}])
        if "0" not in (res.get("successful") or res.get("success") or {}):
            raise ZoteroError(f"zotero.org didn't create the collection {part!r}: {res.get('failed')}")
        got = (res.get("successful") or {}).get("0", {}).get("key") or res["success"]["0"]
        data[got] = {"name": part, "parentCollection": parent or False}
        parent = got
    return parent, "/".join(made)


def save_to_web(papers: list[Paper], collection: str | None = None, *, api_key: str | None = None,
                library: str | None = None) -> Saved:
    """Save papers through the Zotero Web API: each paper an item, its PDF a linked-URL child attachment, in
    requests of up to 50 objects (a parent and its attachment always together). collection: a name or path,
    created if it doesn't exist. Raises ZoteroError."""
    key = api_key or os.environ.get("ZOTERO_API_KEY", "")
    if not key:
        raise ZoteroError(f"saving through zotero.org needs an API key: set ZOTERO_API_KEY (make one at {KEYS_PAGE})")
    api = _API(WEB, key)
    prefix = _library(api, library, write=True)
    col, where = (_web_collection(api, prefix, collection) if collection else ("", ""))
    batches, batch = [], []
    for p in papers:
        parent = item(p) | {"key": _new_key(), "collections": [col] if col else [], "relations": {}}
        objs = [(p, parent)]
        if pdf := _pdf(p):
            objs.append((p, {"itemType": "attachment", "parentItem": parent["key"], "linkMode": "linked_url",
                             "title": "PDF", "url": pdf, "contentType": "application/pdf", "tags": [],
                             "collections": [], "relations": {}}))
        if len(batch) + len(objs) > BATCH:
            batches.append(batch)
            batch = []
        batch += objs
    if batch:
        batches.append(batch)
    saved, failed = 0, []
    for b in batches:
        res = api.write(prefix + "/items", [o for _, o in b])
        done = {**(res.get("success") or {}), **(res.get("successful") or {}), **(res.get("unchanged") or {})}
        saved += sum(str(n) in done for n, (_, o) in enumerate(b) if o["itemType"] != "attachment")
        for n, why in sorted((res.get("failed") or {}).items(), key=lambda kv: int(kv[0])):
            p, o = b[int(n)]
            reason = clean(why.get("message", "")) or f"HTTP {why.get('code')}"
            if o["itemType"] != "attachment":
                failed.append((p, reason))
            elif not any(q is p for q, _ in failed):  # the paper was saved; only its PDF link wasn't
                failed.append((p, f"saved, but not its PDF link: {reason}"))
    lib = "your zotero.org library" if prefix.startswith("/users/") else f"zotero.org group {prefix.split('/')[-1]}"
    return Saved(saved, f"{lib}, in {where!r}" if where else lib, failed)


def save(papers: list[Paper], collection: str | None = None, *, api_key: str | None = None,
         library: str | None = None) -> Saved:
    """Save papers to Zotero: through zotero.org if an API key is given or ZOTERO_API_KEY is set, else to the
    running Zotero app. collection: a collection's name or path ("Reading/2024"); None means the collection
    selected in the app (or the library's top level on zotero.org). Raises ZoteroError with what to do."""
    papers = list(papers)
    if not papers:
        return Saved(0, "")
    if api_key or os.environ.get("ZOTERO_API_KEY"):
        return save_to_web(papers, collection, api_key=api_key, library=library)
    return save_to_app(papers, collection)


def status(*, api_key: str | None = None, library: str | None = None) -> list[tuple[str, bool, str]]:
    """(what, works, details) for each way in: the Zotero app, its local API and a zotero.org key. Only reads:
    a ping, the app's save target, the local API's root and the key's own record."""
    out, s = [], _local()
    try:
        _ping(s)
        sel = _call(s, "POST", "/connector/getSelectedCollection", json={}).json()
        where = sel.get("name") or sel.get("libraryName")
        out.append(("Zotero app", True, f"running; saves go to {where!r} unless a collection is named"))
        r = _call(s, "GET", "/api/", headers={"Zotero-API-Version": "3"})
        out.append(("local API", r.ok, "on: the library can be read" if r.ok else
                    LOCAL_OFF if r.status_code == 403 else f"not available (HTTP {r.status_code}; needs Zotero 7)"))
    except ZoteroError as e:
        out.append(("Zotero app", False, str(e)))
    key = api_key or os.environ.get("ZOTERO_API_KEY", "")
    if not key:
        out.append(("zotero.org", False, f"no ZOTERO_API_KEY set (make a key at {KEYS_PAGE})"))
        return out
    try:
        api = _API(WEB, key)
        me = api("GET", "/keys/current").json()
        write = me.get("access", {}).get("user", {}).get("write")
        out.append(("zotero.org", True, (f"key for user {me.get('userID')} ({me.get('username', '')}), "
                                         f"{'can' if write else 'cannot'} write; library {_library(api, library)}")))
    except ZoteroError as e:
        out.append(("zotero.org", False, str(e)))
    return out


# ---------------------------------------------------------------- reading the library

def library_items(*, api_key: str | None = None, library: str | None = None) -> list[dict]:
    """The `data` of every top-level item in the library (title, DOI, url, extra, ...): from zotero.org with an
    API key, else from the Zotero app's local API (Zotero 7+, enabled in Settings → Advanced). Raises ZoteroError
    saying how to enable one of them."""
    key = api_key or os.environ.get("ZOTERO_API_KEY", "")
    if key:
        api = _API(WEB, key)
        got = api.pages(_library(api, library) + "/items/top")
    else:
        api = _API(LOCAL + "/api", local=True)
        lib = (library or os.environ.get("ZOTERO_LIBRARY_ID", "")).strip().strip("/")
        prefix = "/" + lib if re.fullmatch(r"groups/\d+", lib) else "/users/0"  # 0: this computer's own library
        got = api.pages(prefix + "/items/top", limit=None)  # the local API sends everything in one answer
    return [x.get("data", x) for x in got if isinstance(x, dict)]


def entries(items: list[dict]) -> list:
    """Library items as refs.Entry objects (key, title, DOI, URL), for refs.missing."""
    from .refs import _DOI, Entry
    out = []
    for d in items:
        if d.get("itemType") in ("note", "annotation"):
            continue
        doi = d.get("DOI") or ""
        if not doi and (m := re.search(r"^\s*DOI:\s*(\S+)", d.get("extra") or "", re.I | re.M)):
            doi = m[1]  # item types without a DOI field keep it in Extra
        m = _DOI.search(doi)
        out.append(Entry(d.get("key", ""), d.get("title") or "", m[1].rstrip(".").lower() if m else "",
                         d.get("url") or "", d.get("itemType", "")))
    return out


def missing(papers: list[Paper], *, api_key: str | None = None, library: str | None = None) -> list[Paper]:
    """The papers the Zotero library doesn't have yet (same DOI, title or URL; see refs.missing), in order."""
    from .refs import missing as _missing
    papers = list(papers)
    return _missing(papers, entries(library_items(api_key=api_key, library=library))) if papers else []
