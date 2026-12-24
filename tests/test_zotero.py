"""Offline tests for confpapers.zotero. Every request goes to a fake server on a random local port, which records
it so payloads can be checked against the documented shapes. A guard fails any request sent anywhere else, so the
real Zotero app (port 23119) and api.zotero.org are never contacted."""
import json
import re
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

import pytest
import requests

from confpapers import zotero as Z
from confpapers.sources import Paper


class Fake:
    """A local HTTP server. routes maps "METHOD /path" to a function (request dict) -> (status, headers, body) or
    to such a tuple; requests holds every request: method, path, query, headers, json."""

    def __init__(self):
        self.routes, self.requests = {}, []
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _any(self):
                url = urlsplit(self.path)
                n = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(n) if n else b""
                req = {"method": self.command, "path": url.path, "query": {k: v[0] for k, v in parse_qs(url.query).items()},
                       "headers": dict(self.headers), "json": json.loads(raw) if raw else None}
                fake.requests.append(req)
                route = fake.routes.get(f"{self.command} {url.path}", (404, {}, "No endpoint found"))
                status, headers, body = route(req) if callable(route) else route
                data = body if isinstance(body, bytes) else (body if isinstance(body, str) else json.dumps(body)).encode()
                self.send_response(status)
                for k, v in headers.items():
                    self.send_header(k, str(v))
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            do_GET = do_POST = _any

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, args=(0.01,), daemon=True).start()

    def sent(self, method, path):
        return [r for r in self.requests if r["method"] == method and r["path"] == path]


@pytest.fixture
def fake(monkeypatch):
    f = Fake()
    monkeypatch.setattr(Z, "LOCAL", f"http://127.0.0.1:{f.port}")
    monkeypatch.setattr(Z, "WEB", f"http://127.0.0.1:{f.port}/web")
    yield f
    f.server.shutdown()
    f.server.server_close()


@pytest.fixture(autouse=True)
def only_the_fake(monkeypatch):
    """No request may leave for the real Zotero or zotero.org; no Zotero settings from the environment. The fake
    zotero.org is on 127.0.0.1, which a proxy set in the environment (HTTP_PROXY) would otherwise be asked for."""
    for var in ("ZOTERO_API_KEY", "ZOTERO_LIBRARY_ID", "ZOTERO_LIBRARY_TYPE", "CONFPAPERS_OFFLINE"):
        monkeypatch.delenv(var, raising=False)
    for var in ("NO_PROXY", "no_proxy"):
        monkeypatch.setenv(var, "127.0.0.1")
    send = requests.Session.send

    def guarded(self, request, **kw):
        url = urlsplit(request.url)
        assert url.hostname == "127.0.0.1" and url.port not in (None, 23119), f"request to {request.url}"
        return send(self, request, **kw)
    monkeypatch.setattr(requests.Session, "send", guarded)
    waits = []
    monkeypatch.setattr(Z, "sleep", waits.append)
    return waits


def paper(n=0, venue="ICML", year=2023, **kw):
    base = dict(authors=["Yang Song", "Laurens van der Maaten", "Ruben Gonzalez Jr.", "Mohammad"],
                abstract="We propose consistency models.", url=f"https://proceedings.mlr.press/v202/p{n}.html",
                pdf=f"https://proceedings.mlr.press/v202/p{n}/p{n}.pdf", source="proceedings.mlr.press",
                id=f"{venue}-{year}/p{n}")
    return Paper(venue, year, f"Paper number {n}", **(base | kw))


ZOTERO_HEADERS = {"X-Zotero-Version": "7.0.11", "X-Zotero-Connector-API-Version": "3"}
TARGETS = {"libraryID": 1, "libraryName": "My Library", "libraryEditable": True, "editable": True, "id": 3,
           "name": "Inbox", "targets": [
               {"id": "L1", "name": "My Library", "level": 0},
               {"id": "C3", "name": "Inbox", "level": 1},
               {"id": "C4", "name": "Reading", "level": 1},
               {"id": "C5", "name": "2024", "level": 2},
               {"id": "C6", "name": "Theory", "level": 1},
               {"id": "C7", "name": "2024", "level": 2},
               {"id": "L2", "name": "Lab group", "level": 0},
               {"id": "C9", "name": "Diffusion", "level": 1}]}


def app(fake, save=(201, {}, ""), update=(200, {}, {})):
    fake.routes.update({
        "GET /connector/ping": (200, {**ZOTERO_HEADERS, "Content-Type": "text/html"},
                                "<!DOCTYPE html><html><body>Zotero is running</body></html>"),
        "POST /connector/getSelectedCollection": (200, ZOTERO_HEADERS, TARGETS),
        "POST /connector/saveItems": save,
        "POST /connector/updateSession": update})


# ---------------------------------------------------------------- items

def test_item_is_a_conference_paper_with_venue_proceedings():
    it = Z.item(paper(doi="10.5555/x"))
    assert it["itemType"] == "conferencePaper"
    assert it["title"] == "Paper number 0" and it["date"] == "2023"
    assert it["proceedingsTitle"] == "Proceedings of the 40th International Conference on Machine Learning"
    assert it["series"] == "Proceedings of Machine Learning Research" and it["publisher"] == "PMLR"
    assert it["volume"] == "202" and it["DOI"] == "10.5555/x" and it["url"].endswith("/p0.html")
    assert it["abstractNote"] == "We propose consistency models." and it["libraryCatalog"] == "proceedings.mlr.press"
    assert it["creators"] == [
        {"creatorType": "author", "firstName": "Yang", "lastName": "Song"},
        {"creatorType": "author", "firstName": "Laurens", "lastName": "van der Maaten"},
        {"creatorType": "author", "firstName": "Ruben, Jr.", "lastName": "Gonzalez"},
        {"creatorType": "author", "name": "Mohammad"}]
    assert it["tags"] == [] and "" not in it.values()


def test_item_for_other_venues():
    emnlp = Z.item(Paper("EMNLP", 2024, "T", ["A B"], track="industry", doi="10.18653/v1/2024.emnlp-industry.1"))
    assert emnlp["proceedingsTitle"].endswith("Natural Language Processing: Industry Track")
    assert emnlp["publisher"] == "Association for Computational Linguistics"
    assert Z.item(Paper("arXiv (Cornell University)", 2024, "T"))["itemType"] == "preprint"
    journal = Z.item(Paper("Nature", 2024, "T"))
    assert journal["itemType"] == "journalArticle" and journal["publicationTitle"] == "Nature"
    unsafe = Z.item(Paper("ICML", 2024, "T\x1b[2J", url="javascript:alert(1)"))
    assert "url" not in unsafe and "\x1b" not in unsafe["title"]


# ---------------------------------------------------------------- the app, through the connector server

def test_save_to_app_sends_connector_items(fake):
    app(fake)
    got = Z.save([paper(0), paper(1, pdf="")])
    assert got.count == 2 and "Inbox" in got.where and not got.failed
    assert not fake.sent("POST", "/connector/updateSession")  # the selected collection: nothing to move
    (req,) = fake.sent("POST", "/connector/saveItems")
    h = req["headers"]
    # What Zotero's server.js checks: a local Host, no Origin, no browser User-Agent; JSON body.
    assert re.fullmatch(r"127\.0\.0\.1:\d+", h["Host"]) and "Origin" not in h
    assert not h["User-Agent"].startswith("Mozilla/") and h["Content-Type"] == "application/json"
    assert "X-Zotero-Connector-API-Version" not in h  # an old version here would make Zotero ask to update
    body = req["json"]
    assert re.fullmatch(r"[0-9a-f]{16}", body["sessionID"])
    a, b = body["items"]
    assert a["id"] != b["id"]  # saveSession.js finds items by id
    assert a["itemType"] == "conferencePaper" and a["title"] == "Paper number 0"
    assert a["attachments"] == [{"id": a["id"] + "-pdf", "parentItem": a["id"], "title": "PDF",
                                 "url": "https://proceedings.mlr.press/v202/p0/p0.pdf", "mimeType": "text/html",
                                 "snapshot": False}]
    assert b["attachments"] == []


def test_save_to_app_batches_and_moves_to_a_named_collection(fake):
    app(fake)
    got = Z.save_to_app([paper(i) for i in range(120)], "reading/2024")
    saves = fake.sent("POST", "/connector/saveItems")
    assert [len(r["json"]["items"]) for r in saves] == [50, 50, 20]
    assert len({i["id"] for r in saves for i in r["json"]["items"]}) == 120
    moves = fake.sent("POST", "/connector/updateSession")
    assert [m["json"] for m in moves] == [{"sessionID": r["json"]["sessionID"], "target": "C5", "tags": []}
                                          for r in saves]
    assert got.count == 120 and "My Library/Reading/2024" in got.where


def test_app_collection_names(fake):
    paths = Z._paths(TARGETS["targets"])
    assert Z.find_collection(paths, "Diffusion") == "C9"
    assert Z.find_collection(paths, " Theory / 2024 ") == "C7"
    assert Z.find_collection(paths, "lab group") == "L2"
    assert Z.find_collection(paths, "My Library") == "L1"
    with pytest.raises(Z.ZoteroError, match="several.*Reading/2024.*Theory/2024"):
        Z.find_collection(paths, "2024")
    with pytest.raises(Z.ZoteroError, match="no collection called 'Nope'.*Create it in Zotero"):
        Z.find_collection(paths, "Nope")
    app(fake)
    with pytest.raises(Z.ZoteroError, match="no collection"):
        Z.save_to_app([paper()], "Nope")
    assert not fake.sent("POST", "/connector/saveItems")  # nothing saved before the name is known


def test_app_not_running(monkeypatch):
    with socket.socket() as sock:  # a port nothing listens on
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    monkeypatch.setattr(Z, "LOCAL", f"http://127.0.0.1:{port}")
    with pytest.raises(Z.ZoteroError, match="Zotero isn't running.*ZOTERO_API_KEY"):
        Z.save([paper()])
    with pytest.raises(Z.ZoteroError, match="Zotero isn't running"):
        Z.library_items()


def test_app_errors(fake):
    with pytest.raises(Z.ZoteroError, match="something other than Zotero"):
        Z.save_to_app([paper()])
    app(fake, save=(500, {}, ""))
    with pytest.raises(Z.ZoteroError, match="HTTP 500.*0 of 1 were saved"):
        Z.save_to_app([paper()])
    app(fake, update=(400, {}, {"error": "SESSION_NOT_FOUND"}))
    with pytest.raises(Z.ZoteroError, match="didn't move them.*SESSION_NOT_FOUND"):
        Z.save_to_app([paper()], "Diffusion")


def test_nothing_to_save_sends_nothing(fake):
    assert Z.save([]).count == 0 and not fake.requests


# ---------------------------------------------------------------- zotero.org, through the Web API

def web(fake, collections=(), items=None, me=None):
    """Routes for user 123's library; POSTs to /items answer with every object successful unless items does."""
    cols = list(collections)

    def list_collections(req):
        start, limit = int(req["query"].get("start", 0)), int(req["query"].get("limit", 25))
        return 200, {"Total-Results": len(cols)}, cols[start:start + limit]

    def new_collection(req):
        obj = req["json"][0]
        key = f"NEW{len(cols):05d}"[:8]
        cols.append({"key": key, "data": {"key": key, **obj}})
        return 200, {}, {"successful": {"0": {"key": key, "data": obj}}, "success": {"0": key}, "unchanged": {},
                         "failed": {}}

    def new_items(req):
        if items:
            return items(req)
        objs = req["json"]
        return 200, {}, {"successful": {str(i): {"key": o["key"] if "key" in o else f"K{i:07d}", "data": o}
                                        for i, o in enumerate(objs)},
                         "success": {str(i): o.get("key", f"K{i:07d}") for i, o in enumerate(objs)},
                         "unchanged": {}, "failed": {}}

    fake.routes.update({
        "GET /web/keys/current": (200, {}, me or {"key": "k", "userID": 123, "username": "z",
                                                  "access": {"user": {"library": True, "write": True}}}),
        "GET /web/users/123/collections": list_collections,
        "POST /web/users/123/collections": new_collection,
        "POST /web/users/123/items": new_items})
    return cols


def test_save_to_web_writes_items_with_linked_pdfs(fake, monkeypatch):
    monkeypatch.setenv("ZOTERO_API_KEY", "secret")
    web(fake)
    got = Z.save([paper(i, pdf="" if i == 1 else f"https://x.org/{i}.pdf") for i in range(40)])
    assert got.count == 40 and got.where == "your zotero.org library" and not got.failed
    assert not fake.sent("POST", "/connector/saveItems")
    (me,) = fake.sent("GET", "/web/keys/current")
    assert me["headers"]["Zotero-API-Key"] == "secret" and me["headers"]["Zotero-API-Version"] == "3"
    writes = fake.sent("POST", "/web/users/123/items")
    # 40 items and 39 PDF links, at most 50 objects a request, an item and its PDF link in the same one
    assert [len(w["json"]) for w in writes] == [49, 30]
    for w in writes:
        h = w["headers"]
        assert h["Zotero-API-Key"] == "secret" and h["Zotero-API-Version"] == "3"
        assert h["Content-Type"] == "application/json" and re.fullmatch(r"[0-9a-f]{32}", h["Zotero-Write-Token"])
        objs = w["json"]
        keys = {o["key"] for o in objs if o["itemType"] != "attachment"}
        for i, o in enumerate(objs):
            if o["itemType"] == "attachment":  # right after its parent, in the same request
                assert o["parentItem"] == objs[i - 1]["key"] and o["parentItem"] in keys
                assert o == {"itemType": "attachment", "parentItem": o["parentItem"], "linkMode": "linked_url",
                             "title": "PDF", "url": o["url"], "contentType": "application/pdf", "tags": [],
                             "collections": [], "relations": {}}
            else:
                assert re.fullmatch(r"[23456789ABCDEFGHIJKLMNPQRSTUVWXYZ]{8}", o["key"])
                assert o["collections"] == [] and o["relations"] == {} and o["itemType"] == "conferencePaper"
    tokens = [w["headers"]["Zotero-Write-Token"] for w in writes]
    assert len(set(tokens)) == len(tokens)


def test_save_to_web_finds_or_creates_the_collection(fake, monkeypatch):
    monkeypatch.setenv("ZOTERO_API_KEY", "secret")
    existing = [{"key": f"C{i:07d}", "data": {"key": f"C{i:07d}", "name": f"Old {i}", "parentCollection": False}}
                for i in range(130)]
    existing.append({"key": "READ0001", "data": {"key": "READ0001", "name": "Reading", "parentCollection": False}})
    cols = web(fake, existing)
    got = Z.save([paper()], "Reading")
    pages = fake.sent("GET", "/web/users/123/collections")
    assert [(r["query"].get("start"), r["query"]["limit"]) for r in pages] == [(None, "100"), ("100", "100")]
    (w,) = fake.sent("POST", "/web/users/123/items")
    assert w["json"][0]["collections"] == ["READ0001"] and "'Reading'" in got.where
    assert not fake.sent("POST", "/web/users/123/collections")
    Z.save([paper()], "Reading/Diffusion 2024")  # missing: created under Reading
    (made,) = fake.sent("POST", "/web/users/123/collections")
    assert made["json"] == [{"name": "Diffusion 2024", "parentCollection": "READ0001"}]
    assert re.fullmatch(r"[0-9a-f]{32}", made["headers"]["Zotero-Write-Token"])
    new_key = cols[-1]["key"]
    assert fake.sent("POST", "/web/users/123/items")[-1]["json"][0]["collections"] == [new_key]


def test_web_backoff_and_retry_after(fake, monkeypatch, only_the_fake):
    monkeypatch.setenv("ZOTERO_API_KEY", "secret")
    calls = []

    def flaky(req):
        calls.append(req["headers"]["Zotero-Write-Token"])
        if len(calls) == 1:
            return 429, {"Retry-After": "7"}, "Too many requests"
        return 200, {"Backoff": "30"}, {"successful": {"0": {"key": req["json"][0]["key"]}}, "failed": {}}
    web(fake, items=flaky)
    Z.save([paper(0, pdf=""), paper(1, pdf="")] * 30)  # 60 items: two requests
    assert calls[0] == calls[1]  # the retry sends the same write token, so it can't be applied twice
    waits = only_the_fake
    assert waits[0] == pytest.approx(7, abs=0.5)  # Retry-After
    assert waits[1] == pytest.approx(30, abs=0.5)  # Backoff before the next request
    assert len(calls) == 3


def test_web_gives_up_on_long_waits_and_busy_servers(fake, monkeypatch):
    monkeypatch.setenv("ZOTERO_API_KEY", "secret")
    web(fake, items=lambda req: (503, {"Retry-After": "3600"}, "maintenance"))
    with pytest.raises(Z.ZoteroError, match="asked to wait 3600 s"):
        Z.save([paper()])
    web(fake, items=lambda req: (429, {}, "slow down"))
    with pytest.raises(Z.ZoteroError, match="busy"):
        Z.save([paper()])


def test_web_bad_key_and_read_only_key(fake, monkeypatch):
    monkeypatch.setenv("ZOTERO_API_KEY", "wrong")
    fake.routes["GET /web/keys/current"] = (403, {}, "Invalid key")
    with pytest.raises(Z.ZoteroError, match="refused the API key.*settings/keys"):
        Z.save([paper()])
    web(fake, me={"userID": 123, "access": {"user": {"library": True}}})
    with pytest.raises(Z.ZoteroError, match="can't write"):
        Z.save([paper()])
    monkeypatch.delenv("ZOTERO_API_KEY")
    with pytest.raises(Z.ZoteroError, match="needs an API key"):
        Z.save_to_web([paper()])


def test_web_reports_failed_items(fake, monkeypatch):
    def partly(req):
        objs = req["json"]
        return 200, {}, {"successful": {"0": {"key": objs[0]["key"]}, "2": {"key": objs[2]["key"]}},
                         "failed": {"1": {"code": 400, "message": "Invalid URL"},
                                    "3": {"code": 413, "message": "Too long"},
                                    "4": {"key": objs[4]["key"], "code": 400, "message": "Parent item missing"}}}
    web(fake, items=partly)
    a, b, c = paper(0), paper(1), paper(2, pdf="")
    got = Z.save([a, b, c], api_key="k")  # objects: a, a's PDF, b, b's PDF, c
    assert got.count == 2
    assert got.failed == [(a, "saved, but not its PDF link: Invalid URL"), (b, "saved, but not its PDF link: Too long"),
                          (c, "Parent item missing")]


def test_group_library_from_the_environment(fake, monkeypatch):
    monkeypatch.setenv("ZOTERO_LIBRARY_ID", "456")
    monkeypatch.setenv("ZOTERO_LIBRARY_TYPE", "group")
    fake.routes["POST /web/groups/456/items"] = lambda req: (200, {}, {"successful": {"0": {"key": "A"}}})
    got = Z.save([paper(pdf="")], api_key="k")
    assert got.count == 1 and got.where == "zotero.org group 456"
    assert not fake.sent("GET", "/web/keys/current")
    monkeypatch.setenv("ZOTERO_LIBRARY_ID", "me")
    with pytest.raises(Z.ZoteroError, match="ZOTERO_LIBRARY_ID"):
        Z.save([paper()], api_key="k")


# ---------------------------------------------------------------- reading the library

LIBRARY = [
    {"key": "AAAA1111", "data": {"key": "AAAA1111", "itemType": "conferencePaper", "title": "Paper Number 0!",
                                 "DOI": "", "url": ""}},
    {"key": "BBBB2222", "data": {"key": "BBBB2222", "itemType": "journalArticle", "title": "Other title",
                                 "DOI": "https://doi.org/10.5555/P1"}},
    {"key": "CCCC3333", "data": {"key": "CCCC3333", "itemType": "report", "title": "Report",
                                 "extra": "Citation Key: x\nDOI: 10.5555/p2"}},
    {"key": "DDDD4444", "data": {"key": "DDDD4444", "itemType": "webpage", "title": "Page",
                                 "url": "http://proceedings.mlr.press/v202/p3/p3.pdf"}},
    {"key": "EEEE5555", "data": {"key": "EEEE5555", "itemType": "note", "note": "<p>Paper number 4</p>"}},
]


def test_missing_reads_the_local_api(fake):
    fake.routes["GET /api/users/0/items/top"] = (200, {"Total-Results": len(LIBRARY)}, LIBRARY)
    ps = [paper(i, doi=f"10.5555/p{i}") for i in range(5)]
    assert [p.id for p in Z.missing(ps)] == ["ICML-2023/p4"]
    (req,) = fake.sent("GET", "/api/users/0/items/top")
    assert req["headers"]["Zotero-API-Version"] == "3" and "limit" not in req["query"]
    assert "Zotero-API-Key" not in req["headers"]


def test_local_api_errors(fake):
    fake.routes["GET /api/users/0/items/top"] = (403, {}, "Local API is not enabled")
    with pytest.raises(Z.ZoteroError, match="Settings → Advanced.*Allow other applications"):
        Z.library_items()
    del fake.routes["GET /api/users/0/items/top"]  # Zotero 6 has no /api/
    with pytest.raises(Z.ZoteroError, match="no local API.*Zotero 7"):
        Z.library_items()


def test_library_items_from_zotero_org_in_pages(fake, monkeypatch):
    monkeypatch.setenv("ZOTERO_API_KEY", "secret")
    web(fake)
    lib = [{"key": f"K{i:07d}", "data": {"key": f"K{i:07d}", "itemType": "book", "title": f"T{i}"}}
           for i in range(250)]

    def top(req):
        start, limit = int(req["query"].get("start", 0)), int(req["query"]["limit"])
        return 200, {"Total-Results": len(lib)}, lib[start:start + limit]
    fake.routes["GET /web/users/123/items/top"] = top
    got = Z.library_items()
    assert [d["title"] for d in got] == [f"T{i}" for i in range(250)]
    starts = sorted(int(r["query"].get("start", 0)) for r in fake.sent("GET", "/web/users/123/items/top"))
    assert starts == [0, 100, 200]


def test_status_reports_each_way_in(fake, monkeypatch):
    app(fake)
    fake.routes["GET /api/"] = (403, {}, "Local API is not enabled")
    got = Z.status()
    assert [(w, ok) for w, ok, _ in got] == [("Zotero app", True), ("local API", False), ("zotero.org", False)]
    assert "'Inbox'" in got[0][2] and "Allow other applications" in got[1][2] and "ZOTERO_API_KEY" in got[2][2]
    monkeypatch.setenv("ZOTERO_API_KEY", "secret")
    web(fake)
    fake.routes["GET /api/"] = (200, {"Zotero-API-Version": "3"}, "Nothing to see here.")
    del fake.routes["GET /connector/ping"]
    got = Z.status()
    assert [(w, ok) for w, ok, _ in got] == [("Zotero app", False), ("zotero.org", True)]
    assert "user 123" in got[1][2] and "can write" in got[1][2]
    assert all(r["method"] == "GET" or r["path"] == "/connector/getSelectedCollection" for r in fake.requests)


def test_the_app_is_reached_past_a_proxy_but_zotero_org_through_it(fake, monkeypatch):
    """A proxy in the environment (as behind a corporate proxy) is for the internet, not for the Zotero app on
    this computer: the app and its local API are asked directly, zotero.org through the proxy."""
    for var in ("NO_PROXY", "no_proxy"):
        monkeypatch.delenv(var, raising=False)  # on Windows the two names are one variable
    for var in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy", "ALL_PROXY", "all_proxy"):
        monkeypatch.setenv(var, "http://127.0.0.1:9")  # nothing listens there
    app(fake)
    fake.routes["GET /api/users/0/items/top"] = (200, {"Total-Results": 1}, LIBRARY[:1])
    assert Z.save([paper()], "Diffusion").count == 1 and Z.missing([paper(0), paper(1)]) == [paper(1)]
    assert Z.status()[0][1] and len(fake.requests) == 8
    proxy = Fake()  # a stand-in proxy: it answers for zotero.org and records what it was asked
    try:
        for var in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"):
            monkeypatch.setenv(var, f"http://127.0.0.1:{proxy.port}")
        web(proxy)
        assert Z.save([paper(pdf="")], api_key="k").count == 1
        assert proxy.sent("GET", "/web/keys/current") and proxy.sent("POST", "/web/users/123/items")
        assert not [r for r in fake.requests if r["path"].startswith("/web/")]
    finally:
        proxy.server.shutdown()
        proxy.server.server_close()


def test_offline_mode_keeps_to_this_computer(fake, monkeypatch):
    monkeypatch.setenv("CONFPAPERS_OFFLINE", "1")
    app(fake)
    assert Z.save([paper()]).count == 1  # the app is on this computer
    with pytest.raises(Z.ZoteroError, match="offline mode: zotero.org isn't contacted"):
        Z.save([paper()], api_key="k")
    assert not [r for r in fake.requests if r["path"].startswith("/web/")]


# ---------------------------------------------------------------- the command line and Results

@pytest.fixture
def cli_store(tmp_path, monkeypatch):
    from confpapers import cli, sources
    from confpapers.store import Store
    monkeypatch.setattr(sources, "fetch", lambda v, y: [paper(i) for i in range(600)])
    s = Store(tmp_path / "p.db")
    s.ensure(["ICML"], [2023])
    monkeypatch.setattr(cli, "Store", lambda: s)
    monkeypatch.setenv("NO_COLOR", "1")
    return s


def _cli(capsys, *argv):
    from confpapers import cli
    try:
        cli.main(list(argv))
        code = 0
    except SystemExit as e:
        code = e.code
    out, err = capsys.readouterr()
    return code, out, err


def test_cli_zotero_needs_yes_past_500(fake, cli_store, capsys, tmp_path):
    app(fake)
    code, _, _ = _cli(capsys, "search", "paper", "-f", "json", "--zotero")
    assert code == "error: --zotero would save 600 papers; add --yes to save them all, or -n N to save fewer"
    assert not fake.requests  # nothing was sent
    code, out, err = _cli(capsys, "search", "paper", "-n", "60", "-f", "jsonl", "--zotero", "diffusion")
    assert code == 0 and len(out.splitlines()) == 60 and "saved 60 to Zotero, in 'Lab group/Diffusion'" in err
    assert [len(r["json"]["items"]) for r in fake.sent("POST", "/connector/saveItems")] == [50, 10]
    assert {m["json"]["target"] for m in fake.sent("POST", "/connector/updateSession")} == {"C9"}
    fake.requests.clear()
    code, _, err = _cli(capsys, "search", "paper", "-o", str(tmp_path / "all.json"), "--zotero", "--yes")
    assert code == 0 and "saved 600 to" in err and len(fake.sent("POST", "/connector/saveItems")) == 12


def test_cli_not_in_zotero_and_get_cite(fake, cli_store, capsys, tmp_path):
    app(fake)
    fake.routes["GET /api/users/0/items/top"] = (200, {}, LIBRARY)  # has papers 0 (title), 1 (DOI), 3 (URL)
    code, out, err = _cli(capsys, "get", *[f"ICML-2023/p{i}" for i in range(5)], "--not-in-zotero", "--zotero",
                          "-f", "json")
    titles = [r["title"] for r in __import__("json").loads(out)]
    assert code == 0 and titles == ["Paper number 1", "Paper number 2", "Paper number 4"]  # no DOIs stored here
    assert "left out 2 already in your Zotero library" in err and "saved 3 to" in err
    (save,) = fake.sent("POST", "/connector/saveItems")
    assert [i["title"] for i in save["json"]["items"]] == titles
    lst = tmp_path / "list.txt"
    lst.write_text("Paper number 7\nPaper numbr 8\n", encoding="utf-8")
    code, out, err = _cli(capsys, "cite", str(lst), "--zotero", "Reading/2024")
    assert code == 0 and out == "" and "1 exact, 1 close, 0 not found" in err and "saved 2 to" in err
    code, _, err = _cli(capsys, "cite", str(lst), "--zotero", "2024")
    assert code.startswith("error: several Zotero collections are called '2024'") and "\n" not in code


def test_cli_zotero_status_and_errors(fake, cli_store, capsys, monkeypatch):
    app(fake)
    fake.routes["GET /api/"] = (403, {}, "Local API is not enabled")
    code, out, _ = _cli(capsys, "zotero")
    lines = out.splitlines()
    assert code == 0 and lines[0].startswith("Zotero app: yes  running; saves go to 'Inbox'")
    assert lines[1].startswith("local API:  no   ") and "Allow other applications" in lines[1]
    assert lines[2].startswith("zotero.org: no   no ZOTERO_API_KEY set")
    fake.routes.clear()
    code, out, _ = _cli(capsys, "zotero")
    assert code == 1 and "something other than Zotero" in out
    code, _, _ = _cli(capsys, "get", "ICML-2023/p1", "--zotero")
    assert code.startswith("error: ") and "Zotero" in code
    monkeypatch.setenv("ZOTERO_API_KEY", "k")
    code, _, _ = _cli(capsys, "--offline", "get", "ICML-2023/p1", "--zotero")
    assert code == "error: offline mode: zotero.org isn't contacted (the Zotero app on this computer still is)"


def test_results_to_zotero(fake):
    from confpapers.display import Results
    app(fake)
    got = Results([paper(0), paper(1)]).to_zotero("Theory/2024")
    assert got.count == 2 and fake.sent("POST", "/connector/updateSession")[0]["json"]["target"] == "C7"
    fake.routes["GET /api/users/0/items/top"] = (200, {}, LIBRARY)
    assert [p.title for p in Results([paper(0), paper(2)]).not_in_zotero()] == ["Paper number 2"]
