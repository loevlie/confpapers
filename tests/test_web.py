"""The local web page (confpapers.web): JSON API, exports, abstract fetching and request guards."""
import base64
import hashlib
import http.client
import json
import re
import socket
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlencode

import pytest

from confpapers import display, export, sources, web
from confpapers.sources import VENUES, Paper
from confpapers.store import Store

XSS = '<script>alert(1)</script> & "quotes"'


def sample_papers() -> dict[tuple[str, int], list[Paper]]:
    out = {
        ("ICLR", 2024): [
            Paper("ICLR", 2024, "Diffusion Models Beat GANs on Image Synthesis", ["Kaiming He", "Ross Girshick"],
                  "We show diffusion models reach better sample quality than GANs.", url="https://iclr.cc/a",
                  pdf="https://iclr.cc/a.pdf", id="iclr24-diff"),
            Paper("ICLR", 2024, XSS, ['<img src=x onerror="alert(2)">'], "<b>bold</b> abstract about attacks",
                  url="javascript:alert(3)", pdf="data:text/html,hi", id="iclr24-xss"),
        ],
        ("ICLR", 2023): [
            Paper("ICLR", 2023, "Test-Time Adaptation by Entropy Minimization", ["Dequan Wang"],
                  "Fully test-time adaptation of image models.", url="https://iclr.cc/b", id="iclr23-tta"),
        ],
        ("NeurIPS", 2023): [
            Paper("NeurIPS", 2023, "A Benchmark for Diffusion Evaluation", ["Kaiming He"], "Datasets for image GAN "
                  "and VAE evaluation.", track="datasets and benchmarks", url="https://neurips.cc/c", id="nips23-db"),
            Paper("NeurIPS", 2023, "Chain-of-Thought Prompting Elicits Reasoning", ["Jason Wei"],
                  "Chain-of-thought prompting improves reasoning.", url="https://neurips.cc/d", id="nips23-cot"),
        ],
        ("CVPR", 2024): [
            Paper("CVPR", 2024, "Image Diffusion Without Abstracts", [], "", url="https://openaccess.thecvf.com/e",
                  page="https://openaccess.thecvf.com/e.html", id="cvpr24-noabs"),
        ],
        ("EMNLP", 2023): [
            Paper("EMNLP", 2023, "A Demo of Reasoning Tools", ["Ana Ruiz"], "A demo system.", track="demo",
                  url="https://aclanthology.org/f", id="emnlp23-demo"),
        ],
        ("ICML", 2022): [
            Paper("ICML", 2022, f"Transformers for Problem {i}", [f"Author {i}", "Shared Person"],
                  f"Transformers solve problem {i}.", url=f"https://proceedings.mlr.press/{i}", id=f"icml22-{i}")
            for i in range(130)
        ],
    }
    return out


@pytest.fixture
def store(tmp_path, monkeypatch):
    papers = sample_papers()
    monkeypatch.setattr(sources, "fetch", lambda venue, year: [Paper(**p.to_dict()) for p in papers[venue, year]])
    s = Store(tmp_path / "papers.db")
    for venue, year in papers:
        s.sync(venue, year)
    return s


@pytest.fixture
def base(store):
    httpd = web.make_server("127.0.0.1", 0, store)
    threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
    yield f"127.0.0.1:{httpd.server_port}"
    httpd.shutdown()
    httpd.server_close()


def request(base, path, method="GET", body=None, headers=None):
    conn = http.client.HTTPConnection(base, timeout=10)
    conn.request(method, path, body=body, headers=headers or {})
    r = conn.getresponse()
    data = r.read()
    conn.close()
    return r.status, {k.lower(): v for k, v in r.getheaders()}, data


def api(base, path, **params):
    status, headers, data = request(base, path + ("?" + urlencode(params, doseq=True) if params else ""))
    assert headers["content-type"].startswith("application/json"), headers
    return status, json.loads(data)


def search_all(base, **params):
    """Every page of an API search: (all papers, first response)."""
    status, first = api(base, "/api/search", **params)
    assert status == 200, first
    papers = first["papers"]
    while len(papers) < first["total"]:
        status, more = api(base, "/api/search", **params, offset=len(papers))
        assert status == 200 and more["papers"], more
        assert "counts" not in more  # only the first page carries the totals
        papers += more["papers"]
    return papers, first


def test_page_is_self_contained(base):
    status, headers, page = request(base, "/")
    assert status == 200 and headers["content-type"].startswith("text/html")
    html = page.decode()
    # Nothing loads from elsewhere: no CDNs, fonts or remote scripts.
    assert not re.search(r"""(src|href)\s*=\s*["']?(https?:)?//""", html)
    assert "@import" not in html and "url(" not in html
    # The inline script and style are allowed by hash and nothing else may run.
    csp = headers["content-security-policy"]
    for tag in ("script", "style"):
        body = re.search(rf"<{tag}>(.*?)</{tag}>", html, re.S)[1]
        digest = base64.b64encode(hashlib.sha256(body.encode()).digest()).decode()
        assert f"'sha256-{digest}'" in csp
    assert "default-src 'none'" in csp and "unsafe-inline" not in csp and "frame-ancestors 'none'" in csp
    assert headers["x-content-type-options"] == "nosniff"
    # Data never goes into HTML strings: the page builds the DOM with textContent only.
    for risky in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval("):
        assert risky not in web._JS


def test_meta(base, store):
    status, meta = api(base, "/api/meta")
    assert status == 200
    assert meta["venues"] == VENUES
    assert ["ICLR", 2024, 2] in meta["stored"] and meta["total"] == 137
    assert meta["tracks"][0] == "main" and {"datasets and benchmarks", "demo"} <= set(meta["tracks"])
    assert meta["formats"] == list(export.FORMATS)
    assert meta["sorts"] == ["relevance", "year", "oldest", "title"]


SEARCHES = [
    {},
    {"q": "diffusion"},
    {"q": '"test-time adaptation"'},
    {"q": "(gan OR vae) image"},
    {"q": "diffus*"},
    {"q": "chain-of-thought"},
    {"q": "NOT"},
    {"q": "AND OR"},
    {"q": "C++"},
    {"q": "transformers", "y": "2022"},
    {"q": "image", "title": "1"},
    {"v": "iclr"},
    {"v": "ICLR,nips", "y": "2023-2024"},
    {"v": ["ICLR", "CVPR"], "y": "2019,2024"},
    {"a": "kaiming he"},
    {"t": "datasets and benchmarks"},
    {"t": "demo", "v": "emnlp"},
]


@pytest.mark.parametrize("params", SEARCHES)
def test_search_matches_the_store(base, store, params):
    papers, first = search_all(base, **params, n=50)
    args = web.filters({k: v if isinstance(v, list) else [v] for k, v in params.items()})
    expected = store.search(**args)
    assert [p["id"] for p in papers] == [p.id for p in expected]
    assert first["total"] == len(expected)
    # Matches per venue-year add up to the total and agree with the results.
    assert sum(c[2] for c in first["counts"]) == first["total"]
    assert Counter({(c[0], c[1]): c[2] for c in first["counts"]}) == Counter((p.venue, p.year) for p in expected)
    assert first["venues"] == args["venues"]


def test_paging_has_no_gaps_or_repeats(base, store):
    papers, first = search_all(base, q="transformers", n=40)
    ids = [p["id"] for p in papers]
    assert len(ids) == len(set(ids)) == first["total"] == 130
    status, past = api(base, "/api/search", q="transformers", offset=500)
    assert status == 200 and past["papers"] == []


def test_result_fields(base):
    status, r = api(base, "/api/search", q="Beat GANs")
    p = r["papers"][0]
    assert p["title"] == "Diffusion Models Beat GANs on Image Synthesis"
    assert p["authors"] == ["Kaiming He", "Ross Girshick"] and p["abstract"].startswith("We show")
    assert p["url"] == "https://iclr.cc/a" and p["pdf"] == "https://iclr.cc/a.pdf"
    assert p["bibtex"].startswith("@inproceedings{he2024diffusion,")
    assert ["Paper", "https://iclr.cc/a"] in p["links"] and ["PDF", "https://iclr.cc/a.pdf"] in p["links"]
    assert p["fetchable"] is False and "page" not in p
    status, r = api(base, "/api/search", q="Without Abstracts")
    assert r["papers"][0]["fetchable"] is True
    assert r["missing"] == [1, 137]  # for the note: papers in the filters searched by title only
    assert api(base, "/api/search", q="diffusion", v="ICLR")[1]["missing"] == [0, 3]
    assert "missing" not in api(base, "/api/search", q="diffusion", title="1")[1]


def test_untrusted_text_is_returned_verbatim_as_json(base):
    status, headers, data = request(base, "/api/search?q=attacks")
    assert headers["content-type"] == "application/json; charset=utf-8"
    assert headers["x-content-type-options"] == "nosniff"
    p = json.loads(data)["papers"][0]
    assert p["title"] == XSS and p["authors"] == ['<img src=x onerror="alert(2)">']
    assert p["url"] == "javascript:alert(3)"
    assert all(url.startswith("https://") for _, url in p["links"])  # no javascript: or data: links
    assert "safeUrl(u)" in web._JS  # and the page checks again


def test_sort(base, store):
    papers, _ = search_all(base, v="ICML", sort="title", n=200)
    assert [p["id"] for p in papers] == [p.id for p in store.search(venues=["ICML"], sort="title")]
    status, r = api(base, "/api/search", sort="bogus")
    assert status == 400 and "sort" in r["error"]


@pytest.mark.parametrize("params, message", [
    ({"v": "foo"}, "unknown venue"),
    ({"y": "last year"}, "can't read year"),
    ({"y": "0001-9999"}, "between 1950 and 2100"),
    ({"n": "ten"}, "whole number"),
    ({"offset": "-5"}, "whole number"),
    ({"q": "x" * 501}, "too long"),
])
def test_bad_parameters(base, params, message):
    status, r = api(base, "/api/search", **params)
    assert status == 400 and message in r["error"]


def test_page_size_is_capped(base, monkeypatch):
    monkeypatch.setattr(web, "MAX_PAGE", 20)
    status, r = api(base, "/api/search", n=100000)
    assert status == 200 and len(r["papers"]) == web.MAX_PAGE
    status, r = api(base, "/api/search", n=0)
    assert len(r["papers"]) == 1


@pytest.mark.parametrize("fmt", list(export.FORMATS))
def test_export(base, store, fmt):
    status, headers, body = request(base, "/export?" + urlencode({"fmt": fmt, "q": "diffusion", "v": "ICLR,NeurIPS"}))
    assert status == 200
    ext = web._EXT.get(fmt, ".txt")
    assert headers["content-disposition"] == f'attachment; filename="confpapers-diffusion-ICLR-NeurIPS{ext}"'
    found = store.search("diffusion", ["ICLR", "NeurIPS"])
    assert len(found) == 2
    assert body.decode() == export.FORMATS[fmt](found)


def test_export_rejects_unknown_format(base):
    status, headers, body = request(base, "/export?fmt=exe")
    assert status == 400 and b"fmt must be one of" in body


def test_fetch_abstracts(base, store, monkeypatch):
    pages = []
    monkeypatch.setattr(sources, "fetch_details", lambda page: pages.append(page) or ("Read from the page.", ["Ann Lee"]))
    status, headers, data = request(base, "/api/abstracts", "POST", json.dumps({"ids": ["cvpr24-noabs", "iclr24-diff"]}),
                                    {"Content-Type": "application/json"})
    assert status == 200, data
    r = json.loads(data)
    assert r["filled"] == 1 and r["missing"] == 0
    assert pages == ["https://openaccess.thecvf.com/e.html"]  # papers that have an abstract aren't fetched
    fetched = {p["id"]: p for p in r["papers"]}["cvpr24-noabs"]
    assert fetched["abstract"] == "Read from the page." and fetched["authors"] == ["Ann Lee"]
    assert fetched["fetchable"] is False
    assert store.search("Without Abstracts")[0].abstract == "Read from the page."  # saved in the store
    # and now searchable by its abstract
    assert [p["id"] for p in api(base, "/api/search", q="read page")[1]["papers"]] == ["cvpr24-noabs"]


@pytest.mark.parametrize("headers, body, status", [
    ({"Content-Type": "application/json", "Origin": "https://evil.example"}, '{"ids": []}', 403),
    ({"Content-Type": "application/json", "Origin": "null"}, '{"ids": []}', 403),
    ({"Content-Type": "text/plain"}, '{"ids": []}', 403),  # what a cross-site form could send
    ({"Content-Type": "application/x-www-form-urlencoded"}, "ids=1", 403),
    ({"Content-Type": "application/json"}, "not json", 400),
    ({"Content-Type": "application/json"}, '{"ids": "cvpr24-noabs"}', 400),
    ({"Content-Type": "application/json"}, json.dumps({"ids": ["x"] * (web.MAX_FETCH + 1)}), 400),
])
def test_abstract_fetch_guards(base, monkeypatch, headers, body, status):
    monkeypatch.setattr(sources, "fetch_details", lambda page: pytest.fail("must not fetch"))
    assert request(base, "/api/abstracts", "POST", body, headers)[0] == status


def test_same_origin_post_is_allowed(base, monkeypatch):
    monkeypatch.setattr(sources, "fetch_details", lambda page: ("x", []))
    status, _, data = request(base, "/api/abstracts", "POST", '{"ids": []}',
                              {"Content-Type": "application/json", "Origin": f"http://{base}"})
    assert status == 200 and json.loads(data)["filled"] == 0


def test_foreign_host_is_refused(base):
    """A web page whose domain resolves to 127.0.0.1 (DNS rebinding) must not read the store."""
    port = base.rsplit(":", 1)[1]
    assert request(base, "/api/search", headers={"Host": f"evil.example:{port}"})[0] == 403
    assert request(base, "/", headers={"Host": "evil.example"})[0] == 403
    assert request(base, "/api/search", headers={"Host": f"localhost:{port}"})[0] == 200


def test_other_paths(base):
    assert request(base, "/nope")[0] == 404
    assert request(base, "/favicon.ico")[0] == 204
    assert request(base, "/api/search", "POST", "{}", {"Content-Type": "application/json"})[0] == 404


def test_concurrent_requests(base):
    """Each request has its own SQLite connection, so parallel requests are safe."""
    queries = ["diffusion", "transformers", "", "image", "chain-of-thought"] * 8

    def one(q):
        status, r = api(base, "/api/search", q=q)
        return status, r["total"]

    with ThreadPoolExecutor(16) as pool:
        results = list(pool.map(one, queries))
    assert all(s == 200 for s, _ in results)
    assert len({(q, n) for q, (_, n) in zip(queries, results)}) == 5


def test_similar(base, store):
    papers, first = search_all(base, similar="iclr24-diff", n=2)
    assert first["seed"]["title"] == "Diffusion Models Beat GANs on Image Synthesis"
    ids = [p["id"] for p in papers]
    assert {"nips23-db", "cvpr24-noabs"} <= set(ids) and "iclr24-diff" not in ids
    assert len(ids) == len(set(ids)) == first["total"]
    assert sum(c[2] for c in first["counts"]) == first["total"]
    status, headers, body = request(base, "/export?" + urlencode({"fmt": "jsonl", "similar": "iclr24-diff"}))
    assert status == 200 and [json.loads(line)["id"] for line in body.decode().splitlines()] == ids
    # venue, year and track filters narrow the similar papers
    papers, first = search_all(base, similar="iclr24-diff", v="CVPR")
    assert [p["id"] for p in papers] == ["cvpr24-noabs"] and first["counts"] == [["CVPR", 2024, 1]]


def test_port_in_use(store):
    httpd = web.make_server("127.0.0.1", 0, store)
    try:
        with pytest.raises(OSError, match="already in use"):
            web.make_server("127.0.0.1", httpd.server_port, store)
    finally:
        httpd.server_close()


def test_paper_fields_pass_through(tmp_path, monkeypatch):
    paper = Paper("EMNLP", 2023, "An Oral Paper", ["Ana Ruiz"], "x", id="oral", presentation="oral",
                  doi="10.18653/v1/2023.emnlp-main.1")
    monkeypatch.setattr(sources, "fetch", lambda venue, year: [paper])
    s = Store(tmp_path / "p.db")
    s.sync("EMNLP", 2023)
    d = web.item(s.search("oral")[0])
    assert d["presentation"] == "oral" and d["doi"] == "10.18653/v1/2023.emnlp-main.1"
    assert ["DOI", "https://doi.org/10.18653/v1/2023.emnlp-main.1"] in d["links"]


def test_links_are_filtered_again(base, monkeypatch):
    """Whatever display.paper_links returns, the API only passes on safe http(s) links, each once."""
    monkeypatch.setattr(web, "paper_links", lambda p: [
        ("Paper", p.url), ("arXiv", "https://arxiv.org/abs/2105.05233"), ("Code", "https://github.com/x/y"),
        ("Bad", "javascript:alert(1)"), ("Again", p.url), ("Empty", ""), ("Escape", "https://x.org/\x1b[2J"),
        ("Spaces", "https://a.org/not a url"), ("Google Scholar", "https://scholar.google.com/scholar?q=" + p.id)])
    p = api(base, "/api/search", q="Beat GANs")[1]["papers"][0]
    assert [label for label, _ in p["links"]] == ["Paper", "arXiv", "Code", "Google Scholar"]


def test_links_are_display_links():
    p = Paper("ICLR", 2024, "Attention", ["A B"], "Code: https://github.com/a/b", url="https://iclr.cc/x",
              pdf="https://openreview.net/pdf?id=abc")
    assert web.links(p) == [list(link) for link in display.paper_links(p)]
    assert ["OpenReview", "https://openreview.net/forum?id=abc"] in web.links(p)


def test_other_sites_cannot_fetch_or_embed(base):
    """Another site's page may link to the page, but not make the browser fetch exports or results."""
    for site in ("cross-site", "same-site"):
        assert request(base, "/export?fmt=json", headers={"Sec-Fetch-Site": site})[0] == 403
        assert request(base, "/api/search?q=x", headers={"Sec-Fetch-Site": site})[0] == 403
        assert request(base, "/?q=diffusion", headers={"Sec-Fetch-Site": site})[0] == 200  # a link to a search
    for site in ("same-origin", "none"):  # the page itself; a bookmark or typed URL
        assert request(base, "/export?fmt=json", headers={"Sec-Fetch-Site": site})[0] == 200


def test_host_check_when_listening_beyond_this_computer(store):
    httpd = web.make_server("127.0.0.1", 0, store)
    httpd.loopback = False  # as if started with --host 0.0.0.0
    try:
        assert httpd.host_ok("192.168.1.20") and httpd.host_ok("::1") and httpd.host_ok("localhost")
        me = socket.gethostname().lower()
        assert httpd.host_ok(me) and httpd.host_ok(me.split(".")[0] + ".local")
        assert not httpd.host_ok("rebind.attacker.example")
    finally:
        httpd.server_close()


def test_odd_content_length(base):
    for size in ("\u00b2", "1\u00b2", "-1", "x"):
        conn = http.client.HTTPConnection(base, timeout=5)
        conn.putrequest("POST", "/api/abstracts")
        conn.putheader("Content-Type", "application/json")
        conn.putheader("Content-Length", size.encode())
        conn.endheaders()
        assert conn.getresponse().status == 400
        conn.close()


def test_stalled_client_is_dropped(base, monkeypatch):
    monkeypatch.setattr(web.Handler, "timeout", 0.3)
    host, port = base.split(":")
    with socket.create_connection((host, int(port)), timeout=5) as sock:
        sock.sendall(b"POST /api/abstracts HTTP/1.1\r\nHost: " + base.encode() +
                     b"\r\nContent-Type: application/json\r\nContent-Length: 100\r\n\r\n{\"ids\"")
        t = time.time()
        assert sock.recv(100) == b""  # closed without a response
        assert time.time() - t < 3


@pytest.mark.parametrize("loopback, warned", [(True, False), (False, True)])
def test_serve_warns_when_the_whole_network_can_reach_it(store, monkeypatch, capsys, loopback, warned):
    httpd = web.make_server("127.0.0.1", 0, store)  # bound here only; loopback=False plays --host 0.0.0.0
    httpd.loopback = loopback

    def stop(*a, **kw):
        raise KeyboardInterrupt
    monkeypatch.setattr(httpd, "serve_forever", stop)
    monkeypatch.setattr(web, "make_server", lambda host, port, store, **kw: httpd)
    web.serve("127.0.0.1" if loopback else "0.0.0.0", 0, store, open_browser=False)
    err = capsys.readouterr().err.splitlines()
    assert err[-1].startswith("Serving ")
    assert (len(err) == 2 and err[0].startswith("warning: listening on 0.0.0.0: anyone on your network")) is warned
    assert len(err) == (2 if warned else 1)
    if warned:  # Zotero and wikis are off then: the warning says where they work
        assert "can open this page and press its Fetch abstracts button" in err[0]
        assert err[0].endswith("keeps it to this computer, where the page can also add papers to Zotero and wikis")


def test_serve_moves_to_the_next_free_port_when_asked(store, monkeypatch, capsys):
    busy = socket.socket()
    busy.bind(("127.0.0.1", 0))
    busy.listen()
    port = busy.getsockname()[1]
    served = []

    def stop(self, *a, **kw):
        served.append(self.server_port)
        raise KeyboardInterrupt
    monkeypatch.setattr(web.Server, "serve_forever", stop)
    try:
        with pytest.raises(OSError, match="already in use"):
            web.serve("127.0.0.1", port, store, open_browser=False)  # a port asked for: no other
        web.serve("127.0.0.1", port, store, open_browser=False, try_next=5)
    finally:
        busy.close()
    assert served and served[0] != port
    assert f"note: port {port} is in use, so using {served[0]}" in capsys.readouterr().err
