"""Follow-ups: Store.lookup and similar(fetch=True), exports streamed a chunk at a time, and source clean-up
((cid:NNN) codes in abstracts, stray dots in author names)."""
import http.client
import json
import threading
import warnings
from urllib.parse import urlencode

import pytest
import requests

from confpapers import export, sources, web
from confpapers.sources import Paper
from confpapers.store import Store

PAGE = "https://proceedings.neurips.cc/paper/2017/hash/3f5e-Abstract.html"


def make_store(tmp_path, monkeypatch, papers: list[Paper]) -> Store:
    by_vy: dict[tuple[str, int], list[Paper]] = {}
    for p in papers:
        by_vy.setdefault((p.venue, p.year), []).append(p)
    monkeypatch.setattr(sources, "fetch", lambda v, y: [Paper(**p.to_dict()) for p in by_vy[v, y]])
    s = Store(tmp_path / "papers.db")
    for v, y in by_vy:
        s.sync(v, y)
    return s


# ---------------------------------------------------------------- lookup and similar(fetch=True)

def seeded(tmp_path, monkeypatch) -> Store:
    return make_store(tmp_path, monkeypatch, [
        Paper("NeurIPS", 2017, "Attention Is All You Need", ["Ashish Vaswani"], "", url=PAGE, page=PAGE, id="nips17-att"),
        Paper("ICLR", 2024, "Attention Is All You Need", ["Someone Else"], "A workshop rerun.", id="iclr24-att"),
        Paper("ICLR", 2023, "Linear Attention Is All You Need Too", ["A B"], "Kernels make attention linear.", id="lin"),
        Paper("EMNLP", 2018, "Faster Machine Translation Decoders", ["C D"],
              "Sequence transduction for machine translation with recurrent encoder decoder models.", id="mt"),
        Paper("CVPR", 2016, "Deep Residual Learning", ["K H"], "", url="https://openaccess.thecvf.com/r.html",
              page="https://openaccess.thecvf.com/r.html", id="resnet"),
    ])


def test_lookup(tmp_path, monkeypatch):
    s = seeded(tmp_path, monkeypatch)
    assert s.lookup("lin").title == "Linear Attention Is All You Need Too"  # by id
    assert s.lookup("attention is all you need!").id == "iclr24-att"  # by title, newest first
    assert s.lookup("nips17-att").year == 2017
    assert s.lookup("Not A Stored Title") is None and s.lookup("") is None and s.lookup("!!!") is None


def test_similar_without_fetch_stays_offline(tmp_path, monkeypatch):
    s = seeded(tmp_path, monkeypatch)
    monkeypatch.setattr(sources, "fetch_details", lambda page: pytest.fail("fetch=False must not read pages"))
    seed = s.lookup("nips17-att")
    assert [p.id for p in s.similar(seed)] == ["lin"]  # title words only
    assert [p.id for p in s.similar("nips17-att")] == ["lin"]


def test_similar_fetches_a_missing_abstract_once(tmp_path, monkeypatch):
    s = seeded(tmp_path, monkeypatch)
    pages = []
    abstract = "The dominant sequence transduction models are recurrent encoder decoder models for translation."
    monkeypatch.setattr(sources, "fetch_details", lambda page: pages.append(page) or (abstract, []))
    seed = s.lookup("nips17-att")
    found = [p.id for p in s.similar(seed, fetch=True)]
    assert pages == [PAGE] and found[0] == "mt"  # the abstract's words now count
    assert seed.abstract == abstract  # the Paper passed in gets it too (the CLI says whether it was found)
    assert s.lookup("nips17-att").abstract == abstract  # and it is saved
    assert [p.id for p in s.similar("nips17-att", fetch=True)] == found and pages == [PAGE]  # no second request
    s.similar("iclr24-att", fetch=True)  # has an abstract already: nothing to read
    s.similar("some text about translation", fetch=True)  # not a stored paper
    assert pages == [PAGE]


@pytest.mark.parametrize("failure", ["network", "refused", "no abstract", "bug"])
def test_similar_falls_back_silently(tmp_path, monkeypatch, failure):
    s = seeded(tmp_path, monkeypatch)

    def details(page):
        if failure == "network":
            raise requests.ConnectionError("down")
        if failure == "refused":  # what fetch_details does after a 403
            warnings.warn("openaccess.thecvf.com is refusing requests (HTTP 403 Forbidden)")
            return "", []
        if failure == "bug":
            raise ValueError("unexpected page")
        return "", []

    monkeypatch.setattr(sources, "fetch_details", details)
    with warnings.catch_warnings():
        warnings.simplefilter("error")  # any warning escaping would fail the test
        for seed in ("resnet", "nips17-att"):
            assert [p.id for p in s.similar(seed, fetch=True)] == [p.id for p in s.similar(seed)]
    assert s.lookup("resnet").abstract == ""


def test_web_similar_button_never_fetches(tmp_path, monkeypatch):
    s = seeded(tmp_path, monkeypatch)
    monkeypatch.setattr(sources, "fetch_details", lambda page: pytest.fail("the web page promises to work offline"))
    r = web.api_search(s, {"similar": ["nips17-att"]})
    assert [p["id"] for p in r["papers"]] == ["lin"]


# ---------------------------------------------------------------- exports, a chunk at a time

def export_papers() -> list[Paper]:
    out = [Paper("ICML", 2022, f"Transformers for Problem {i}", [f"Author {i}", "Shared Person"],
                 f"Transformers solve problem {i}.\nSecond line.", url=f"https://proceedings.mlr.press/{i}",
                 id=f"icml22-{i:02d}") for i in range(7)]
    # Same BibTeX key (lee2023learning) in different chunks: each paper lengthens its own key with its next title
    # word, as export does for the whole list, so the keys stay unique however the stream is chunked.
    out += [Paper("ICLR", 2023, "Learning Things", ["Ann Lee"], "Things are learned.", id="z-iclr23"),
            Paper("NeurIPS", 2023, "Learning Stuff", ["Bo Lee", "Ann Lee"], "Stuff is learned.", id="a-nips23"),
            Paper("NeurIPS", 2023, "Learning More", ["Cy Lee"], "More.", id="m-nips23")]
    # Optional CSV/JSON columns that only a paper in the last chunk has.
    out.append(Paper("EMNLP", 2020, "An Oral With a DOI", ["Ana Ruiz"], 'Quotes " and, commas; <b>tags</b> & é',
                     url="https://aclanthology.org/x", id="emnlp20", presentation="oral", doi="10.18653/v1/x"))
    return out


@pytest.fixture
def ex_store(tmp_path, monkeypatch):
    return make_store(tmp_path, monkeypatch, export_papers())


@pytest.fixture
def server(ex_store):
    httpd = web.make_server("127.0.0.1", 0, ex_store)
    threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
    yield httpd.server_port
    httpd.shutdown()
    httpd.server_close()


def get(port, path, http10=False):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    if http10:
        conn._http_vsn, conn._http_vsn_str = 10, "HTTP/1.0"
    conn.request("GET", path, headers={"Host": f"127.0.0.1:{port}"})  # http.client sends none for HTTP/1.0
    r = conn.getresponse()
    try:
        return r.status, {k.lower(): v for k, v in r.getheaders()}, r.read()
    finally:
        conn.close()


@pytest.mark.parametrize("chunk", [1, 3, 1000])
@pytest.mark.parametrize("fmt", list(export.FORMATS))
@pytest.mark.parametrize("params", [{}, {"q": "learning OR transformers", "sort": "year"}, {"a": "Ann Lee"},
                                    {"q": "nothing-matches-this"}])
def test_streamed_export_is_byte_identical(server, ex_store, monkeypatch, fmt, chunk, params):
    monkeypatch.setattr(web, "EXPORT_CHUNK", chunk)
    status, headers, body = get(server, "/export?" + urlencode({"fmt": fmt, **params}))
    assert status == 200, body
    found = ex_store.search(params.get("q", ""), author=params.get("a", ""), sort=params.get("sort", "relevance"))
    assert body == export.FORMATS[fmt](found).encode()
    assert headers["transfer-encoding"] == "chunked" and "content-length" not in headers
    assert headers["content-security-policy"] == "sandbox; default-src 'none'"
    assert headers["content-disposition"].startswith('attachment; filename="confpapers')


def test_streamed_bibtex_keys_stay_unique(server, monkeypatch):
    monkeypatch.setattr(web, "EXPORT_CHUNK", 1)
    keys = [line.split("{")[1].rstrip(",") for line in get(server, "/export?fmt=bibtex")[2].decode().splitlines()
            if line.startswith("@")]
    assert len(keys) == len(set(keys)) == 11 and {"lee2023learningthings", "lee2023learningstuff", "lee2023learningmore"} <= set(keys)


def test_export_over_http10_and_from_similar(server, ex_store, monkeypatch):
    monkeypatch.setattr(web, "EXPORT_CHUNK", 2)
    status, headers, body = get(server, "/export?fmt=csv", http10=True)  # no chunked encoding in HTTP/1.0
    assert status == 200 and "transfer-encoding" not in headers and body == export.as_csv(ex_store.search()).encode()
    status, headers, body = get(server, "/export?fmt=md&similar=icml22-03")
    assert status == 200 and body == export.as_md(ex_store.similar("icml22-03", limit=web.MAX_SIMILAR)).encode()
    assert headers["content-disposition"] == 'attachment; filename="confpapers-similar.md"'
    status, _, body = get(server, "/export?fmt=html&similar=icml22-03")
    assert status == 200 and body == export.as_html(ex_store.similar("icml22-03", limit=web.MAX_SIMILAR)).encode()


def test_export_bad_input_still_gets_400(server, monkeypatch):
    for path, message in [("/export?fmt=exe", b"fmt must be one of"), ("/export?fmt=json&y=1800", b"years must be"),
                          ("/export?fmt=json&sort=sideways", b"sort must be one of")]:
        status, headers, body = get(server, path)
        assert status == 400 and message in body and headers["content-type"].startswith("application/json")
    monkeypatch.setattr(web, "MAX_HTML", 3)
    status, _, body = get(server, "/export?fmt=html")
    assert status == 400 and json.loads(body) == {
        "error": "an HTML export holds at most 3 papers and 11 match: narrow the search or choose another format"}
    assert get(server, "/export?fmt=html&q=learning")[0] == 200  # 3 papers
    assert get(server, "/export?fmt=json")[0] == 200  # only HTML is capped


def test_failure_mid_export_does_not_look_complete(server, monkeypatch):
    monkeypatch.setattr(web, "EXPORT_CHUNK", 2)
    calls = []

    def flaky(ps):
        calls.append(1)
        if len(calls) > 1:
            raise RuntimeError("disk on fire")
        return "x" * 10

    monkeypatch.setitem(web._WRITERS, "ris", lambda chunks: web._joined(flaky, chunks))
    with pytest.raises(http.client.IncompleteRead):  # no final chunk: the download fails rather than ends early
        get(server, "/export?fmt=ris")
    calls.clear()
    monkeypatch.setitem(web._WRITERS, "ris", lambda chunks: web._joined(lambda ps: 1 / 0, chunks))
    assert get(server, "/export?fmt=ris")[0] == 500  # failing before the first piece still gets a status


def test_export_passes_read_one_snapshot(ex_store):
    def write(chunks):
        first = [p.id for ps in chunks() for p in ps]
        other = Store(ex_store.path)  # meanwhile another connection changes the store
        with other.db:
            other.db.execute("DELETE FROM papers WHERE id = 'emnlp20'")
            other.db.execute("UPDATE papers SET abstract = 'new' WHERE id = 'icml22-01'")
        second = [(p.id, p.abstract) for ps in chunks() for p in ps]
        yield json.dumps([first, second])

    first, second = json.loads("".join(web._matches(ex_store.path, web.filters({}), {}, write)))
    assert first == [i for i, _ in second] and "emnlp20" in first and ["icml22-01", "new"] not in second
    assert len(ex_store.search()) == 10  # the change itself went through


def test_export_search_is_lazy(ex_store):
    """Exports rely on Store._search handing back what _papers returns; if that changes, memory use grows."""
    reader = web._Streaming(ex_store.path)
    try:
        found = reader.search()
        assert not isinstance(found, list) and [p.id for p in found] == [p.id for p in ex_store.search()]
        assert isinstance(reader.search(author="Ann Lee"), list)  # author matches are checked in Python: few
    finally:
        reader.db.close()


# ---------------------------------------------------------------- clean-up of names and abstracts

@pytest.mark.parametrize("raw, clean", [
    ("Sercan . Arık", "Sercan Arık"), ("Leonardo F . R. Ribeiro", "Leonardo F. R. Ribeiro"), ("Mausam .", "Mausam"),
    ("Divyansha .", "Divyansha"), (". Arık", "Arık"), ("J . Smith", "J. Smith"), ("Ö . Arık", "Ö. Arık"),
    ("A. B. Smith", "A. B. Smith"), ("Lee, J.", "Lee, J."), ("Jr. Ann Lee", "Jr. Ann Lee"), ("Ann Lee Jr.", "Ann Lee Jr."),
    ("St. John Smith", "St. John Smith"), ("Kevin Stang1", "Kevin Stang"),
])
def test_clean_name_stray_dots(raw, clean):
    assert sources.clean_name(raw) == clean


@pytest.mark.parametrize("raw, clean", [
    ("somehow inherently inaccu(cid:173) rate and therefore", "somehow inherently inaccurate and therefore"),
    ("a repre(cid:173)sentation", "a representation"),
    ("the Polak(cid:173) Ribiere method and Winner(cid:173) Take-All", "the Polak-Ribiere method and Winner-Take-All"),
    ("RE(cid:173) CURRENT nets", "RECURRENT nets"),
    ("cooperatively inter(cid:173)", "cooperatively inter"),
    ("an e(cid:14)cient x (cid:2) y map", "an ecient x y map"),
    ("No codes here.\nKeep my lines.", "No codes here.\nKeep my lines."),
    ("", ""),
])
def test_clean_abstract(raw, clean):
    assert sources.clean_abstract(raw) == clean


def test_listings_are_cleaned(monkeypatch):
    monkeypatch.setattr(sources, "_listing", lambda v, y: [
        Paper(v, y, "Old Paper", ["Sercan . Arık", "Leonardo F . R. Ribeiro"], "inaccu(cid:173) rate")])
    monkeypatch.setattr(sources, "presentations", lambda v, y: {})
    p = sources.fetch("NeurIPS", 1988)[0]
    assert p.authors == ["Sercan Arık", "Leonardo F. R. Ribeiro"] and p.abstract == "inaccurate"


def test_paper_pages_are_cleaned(tmp_path, monkeypatch):
    page = ('<html><body><p id="abstract">Abstract: evidenced for ex(cid:173) ample in the two volumes</p>'
            '<div class="event-organizers">Sercan . Arık · Ann Lee* · Mausam .</div></body></html>')
    monkeypatch.setattr(sources, "_text", lambda url, missing_ok=False: page)
    assert sources.fetch_details(PAGE) == ("evidenced for example in the two volumes",
                                           ["Sercan Arık", "Ann Lee", "Mausam"])
    s = make_store(tmp_path, monkeypatch, [Paper("NeurIPS", 1987, "T", [], url=PAGE, page=PAGE, id="t")])
    assert s.fetch_abstracts(s.search()) == (1, 0)  # store.fetch_abstracts goes through fetch_details
    p = s.lookup("t")
    assert p.abstract == "evidenced for example in the two volumes" and p.authors == ["Sercan Arık", "Ann Lee", "Mausam"]
