"""Offline tests for confpapers.citations: OpenAlex is faked, the store is a temporary file."""
import json
import os
import zlib
from datetime import datetime, timedelta, timezone

import pytest
import requests
from requests.structures import CaseInsensitiveDict

from confpapers import citations as C
from confpapers import sources
from confpapers.sources import Paper
from confpapers.store import Store

ICLR_URL = "https://proceedings.iclr.cc/paper_files/paper/2024/hash/a20c-Abstract-Conference.html"


def _listing(venue, year):
    papers = {
        ("ICLR", 2024): [
            Paper("ICLR", 2024, "AutoLoRa: An Automated Robust Fine-Tuning Framework", ["Xilie Xu", "Mohan Kankanhalli"],
                  url=ICLR_URL, id="a"),
            Paper("ICLR", 2024, r"PixArt-$\alpha$: Fast Training of Diffusion Transformer", ["Junsong Chen"], id="b"),
            Paper("ICLR", 2024, "LLaMA-Adapter: Efficient Fine-tuning of Large Language Models with Zero-initialized "
                  "Attention", ["Renrui Zhang", "Jiaming Han", "Chris Liu", "Peng Gao"], id="c"),
            Paper("ICLR", 2024, "Pixel-Aligned Language Model", ["Jiarui Xu", "Xingyi Zhou"], id="d"),
            Paper("ICLR", 2024, "Attention Is All You Need", ["Ashish Vaswani"], id="e"),
            Paper("ICLR", 2024, "Adaptive Budget Allocation for Parameter-Efficient Fine-Tuning", ["Qingru Zhang"], id="f"),
            Paper("ICLR", 2024, "Scaling Sparse Autoencoders", ["Ann Lee"], id="g"),
            Paper("ICLR", 2024, "Scaling Sparse Autoencoders to GPT-4", ["Ann Lee"], id="h"),
        ],
        ("EMNLP-Findings", 2024): [
            Paper("EMNLP-Findings", 2024, r"\textit{Refiner}: Restructure Retrieved Content", ["Zhonghao Li"],
                  url="https://aclanthology.org/2024.findings-emnlp.500/", id="r"),
        ],
    }.get((venue, year), [])
    for p in papers:
        p.id = f"{venue}-{year}/{p.id}"
    return papers


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setattr(sources, "fetch", _listing)
    s = Store(tmp_path / "p.db")
    s.ensure(["ICLR", "EMNLP-Findings"], [2024])
    return s


def W(wid, title, year=2024, cites=0, venue="arXiv", url=None, doi=None, authors=("Ann Lee",), abstract=None, refs=()):
    return {"id": f"https://openalex.org/{wid}", "display_name": title, "publication_year": year,
            "cited_by_count": cites, "doi": doi, "abstract_inverted_index": abstract, "best_oa_location": None,
            "primary_location": {"landing_page_url": url, "pdf_url": None, "source": {"display_name": venue}},
            "authorships": [{"author": {"display_name": a}} for a in authors],
            "referenced_works": [f"https://openalex.org/{r}" for r in refs]}


class FakeOpenAlex:
    """Answers like OpenAlex, honouring select (so lite fetches lack authors), filters and paging."""

    def __init__(self, target, citing=(), others=()):
        self.target, self.citing = target, list(citing)
        self.works = {C.short_id(w): w for w in [target, *citing, *others]}
        self.calls = []

    def kinds(self):
        return [c[1].get("filter", c[0]).split(":")[0] for c in self.calls]

    @staticmethod
    def _select(works, params):
        keep = params.get("select", "").split(",")
        return [{k: v for k, v in w.items() if k in keep} if keep != [""] else w for w in works]

    def __call__(self, path, **params):
        self.calls.append((path, params))
        if path.startswith("works/"):
            return self._select([self.works.get(path[6:], self.target)], params)[0]
        flt = params["filter"]
        if flt.startswith("title.search:"):
            words = flt.split(":", 1)[1].lower().split()
            hits = [w for w in self.works.values() if all(x in w["display_name"].lower() for x in words)]
            return {"results": self._select(hits or [self.target], params), "meta": {"count": len(hits)}}
        if flt.startswith("openalex_id:"):
            ids = flt.split(":", 1)[1].split("|")
            return {"results": self._select([self.works[i] for i in ids if i in self.works], params)}
        assert flt.startswith("cites:")
        works = self.citing
        if "publication_year:" in flt:
            a, b = map(int, flt.split("publication_year:")[1].split("-"))
            works = [w for w in works if a <= w["publication_year"] <= b]
        n, page = params["per_page"], params.get("page", 1)
        return {"results": self._select(works[(page - 1) * n:page * n], params), "meta": {"count": len(works)}}


@pytest.fixture
def oa(monkeypatch):
    monkeypatch.delenv("OPENALEX_API_KEY", raising=False)
    monkeypatch.setattr(C, "budget", {})

    def install(*args, **kw):
        fake = FakeOpenAlex(*args, **kw)
        monkeypatch.setattr(C, "_get", fake)
        return fake
    return install


TARGET = W("W1", "LoRA: Low-Rank Adaptation of Large Language Models", 2021, 40000)


# ---------------------------------------------------------------- matching citing works to stored papers

def _citing():
    return [
        W("W10", "Attention Is All You Need", 2024, 50),                                        # same title
        W("W11", "AutoLoRa: A Parameter-Free Automated Robust Fine-Tuning Framework", 2023, 9, url=ICLR_URL),  # link
        W("W12", "PixArt-$α$: Fast Training of Diffusion Transformer", 2023, 8),                # LaTeX vs Unicode
        W("W13", "LLaMA-Adapter: Efficient Fine-tuning of Language Models with Zero-init Attention", 2023, 7,
          authors=["Renrui Zhang", "Jiaming Han", "Peng Gao"]),                                   # renamed, same people
        W("W14", "Pixel Aligned Language Models", 2024, 6, authors=["Someone Else"]),           # similar, others
        W("W15", "Refiner: Restructure Retrieved Content", 2024, 5, doi="https://doi.org/10.18653/v1/2024.findings-emnlp.500"),
        W("W16", "Some Journal Paper", 2023, 4, venue="Nature", abstract={"low-rank": [0], "rocks": [1]}),
    ]


def test_matches_by_title_link_latex_and_near_title_with_same_authors(store, oa):
    fake = oa(TARGET, _citing())
    _, found, total, fetched = C.cited_by(store, "W1", venues=["ICLR", "EMNLP-Findings"], years=2024)
    assert (total, fetched) == (7, 7)
    assert {p.id for p in found} == {"ICLR-2024/e", "ICLR-2024/a", "ICLR-2024/b", "ICLR-2024/c",
                                     "EMNLP-Findings-2024/r"}  # not the Pixel-Aligned paper: different authors
    assert all(p.source != "openalex" for p in found) and found[0].citations == 50
    cites = [c for c in fake.calls if c[1].get("filter", "").startswith("cites:")]
    assert "authorships" not in cites[0][1]["select"]  # only stored papers are shown, so the list is fetched lite
    assert fake.kinds().count("openalex_id") == 1  # authors fetched once, for the near-title candidates only
    n = len(fake.calls)
    C.cited_by(store, "W1", venues="ICLR", years=2024)
    assert len(fake.calls) == n  # lookup, list and fetched authors all come from the cache


def test_near_titles_need_nearby_years(store, oa):
    far = W("W13", "LLaMA-Adapter: Efficient Fine-tuning of Language Models with Zero-init Attention", 2019,
            authors=["Renrui Zhang", "Jiaming Han", "Peng Gao"])
    oa(TARGET, [far])
    assert C.cited_by(store, "W1", local_only=True)[1] == []


def test_everything_listed_when_unfiltered(store, oa):
    fake = oa(TARGET, _citing())
    _, found, *_ = C.cited_by(store, "W1")
    by_title = {p.title: p for p in found}
    assert by_title["Attention Is All You Need"].venue == "ICLR"  # stored copy
    journal = by_title["Some Journal Paper"]
    assert (journal.venue, journal.source, journal.authors, journal.abstract) == ("Nature", "openalex", ["Ann Lee"],
                                                                                   "low-rank rocks")
    assert "authorships" in fake.calls[-1][1]["select"]  # shown papers need OpenAlex's details
    # A full list serves a later lite request; query and sort work on what's cached.
    n = len(fake.calls)
    _, q, *_ = C.cited_by(store, "W1", query="LOW-RANK")
    assert [p.title for p in q] == ["Some Journal Paper"]
    assert [p.title for p in C.cited_by(store, "W1", local_only=True, sort="year")[1]][:1] == ["Attention Is All You Need"]
    assert len(fake.calls) == n


def test_year_window_reuses_complete_list(store, oa):
    fake = oa(TARGET, _citing() + [W("W30", "Old Paper", 2019, 99)])
    C.cited_by(store, "W1")
    n = len(fake.calls)
    _, found, total, _ = C.cited_by(store, "W1", years=2024)
    assert total == 7 and len(fake.calls) == n  # 2023-2024 out of the complete all-years list


# ---------------------------------------------------------------- fetching

def test_pages_fetched_concurrently_and_deduplicated(store, oa, monkeypatch):
    monkeypatch.setattr(C, "PER_PAGE", 2)
    works = [W(f"W{i}", f"Paper {i}", 2024, 100 - i) for i in range(20, 27)]
    fake = oa(TARGET, works + [works[0]])  # a work that shows up on two pages
    got, total = C.fetch_citing(["W1"])
    assert [C.short_id({"id": w["id"]}) for w in got] == [f"W{i}" for i in range(20, 27)]
    assert total == 7  # complete: what was fetched, not the count with the duplicate
    assert sorted(c[1]["page"] for c in fake.calls) == [1, 2, 3, 4]


def test_over_budget_refused_after_first_page(store, oa, monkeypatch):
    monkeypatch.setattr(C, "PER_PAGE", 2)
    fake = oa(TARGET, [W(f"W{i}", f"Paper {i}") for i in range(20, 31)])  # 6 pages
    with pytest.raises(C.OverBudget, match="5 more OpenAlex requests, above the limit of 3"):
        C.fetch_citing(["W1"], max_requests=3)
    assert len(fake.calls) == 1
    C.budget["remaining"] = 4
    with pytest.raises(C.OverBudget, match="only 4 are left today"):
        C.fetch_citing(["W1"], max_requests=None)
    C.budget["remaining"] = 5
    assert len(C.fetch_citing(["W1"], max_requests=None)[0]) == 11
    assert issubclass(C.OverBudget, ValueError)  # the CLI prints ValueErrors as "error: ..."


class _Resp:
    def __init__(self, status, body=None, **headers):
        self.status_code, self._body = status, body or {}
        self.headers = CaseInsensitiveDict({k.replace("_", "-"): v for k, v in headers.items()})

    def json(self):
        return self._body


def _http(monkeypatch, responses):
    sleeps = []
    monkeypatch.setattr(C.time, "sleep", sleeps.append)

    def fake(url, tries, params):
        assert tries == 1
        r = responses.pop(0)
        if r.status_code >= 400:
            raise requests.HTTPError(response=r)
        return r
    monkeypatch.setattr(C, "http_get", fake)
    return sleeps


def test_get_waits_out_rate_limits_and_notes_budget(monkeypatch):
    monkeypatch.setattr(C, "budget", {})
    sleeps = _http(monkeypatch, [_Resp(429, {"reason": "requests_per_second"}, Retry_After="1"), _Resp(503),
                                 _Resp(200, {"ok": 1}, X_RateLimit_Remaining="640", X_RateLimit_Reset="3700")])
    assert C._get("works") == {"ok": 1}
    assert sleeps == [1, 4] and C.budget == {"remaining": 640, "reset": 3700}


def test_get_fails_fast_when_daily_budget_is_spent(monkeypatch):
    monkeypatch.setattr(C, "budget", {})
    monkeypatch.delenv("OPENALEX_API_KEY", raising=False)
    sleeps = _http(monkeypatch, [_Resp(429, {"reason": "daily_budget"}, Retry_After="7260", X_RateLimit_Remaining="0")])
    with pytest.raises(C.OverBudget, match=r"used up\. It refills in 2h 01m\. A free key"):
        C._get("works")
    assert sleeps == [] and C.budget["remaining"] == 0
    _http(monkeypatch, [_Resp(404)])
    with pytest.raises(requests.HTTPError):
        C._get("works/W0")


# ---------------------------------------------------------------- cache

def test_cache_is_compressed_and_evicts_old_expired_and_oversized(store, monkeypatch):
    db = store.db
    C._fresh(store)
    week_ago = (datetime.now(timezone.utc) - timedelta(days=8)).isoformat(timespec="seconds")
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    db.execute("INSERT INTO citing VALUES ('W9', ?, 1, '[{\"id\": \"https://openalex.org/W9\"}]')", (now,))  # old format
    db.execute("INSERT INTO citing VALUES ('W8', ?, 1, ?)", (week_ago, zlib.compress(b"[]")))
    assert C._load(store, "W9") is None and C._load(store, "W8") is None
    C._save(store, "W7", 2, [{"id": "W7"}])
    assert C._load(store, "W7") == (2, [{"id": "W7"}])
    assert [r[0] for r in db.execute("SELECT key FROM citing")] == ["W7"]
    assert db.execute("SELECT typeof(data) FROM citing").fetchone()[0] == "blob"
    monkeypatch.setattr(C, "CACHE_MB", 150 / 1e6)  # room for about one entry of 100 random bytes
    C._save(store, "W6", 1, [os.urandom(100).hex()])
    C._save(store, "W5", 1, [os.urandom(100).hex()])
    assert [r[0] for r in db.execute("SELECT key FROM citing")] == ["W5"]  # newest kept even when over the cap


# ---------------------------------------------------------------- finding the paper

def test_lookups_are_cached(store, oa):
    fake = oa(TARGET, [])
    C.cited_by(store, "LoRA: Low-Rank Adaptation of Large Language Models")
    C.cited_by(store, "lora: low-rank adaptation of large language models ")
    assert fake.kinds().count("title.search") == 1


def test_vague_title_completed_from_store(store, oa):
    adalora = W("W2", "Adaptive Budget Allocation for Parameter-Efficient Fine-Tuning", 2023, 900)
    fake = oa(adalora, [], others=[W("W3", "Adaptive Budget Allocation in Ad Auctions", 2015, 50)])
    records = C.resolve(store, "adaptive budget allocation")
    assert [C.short_id(w) for w in records] == ["W2"]
    assert fake.kinds().count("title.search") == 2
    with pytest.raises(C.Ambiguous):
        C.resolve(store, "scaling sparse autoencoders gpt")  # no stored title holds this exactly...
    with pytest.raises(C.Ambiguous):
        C.resolve(store, "sparse autoencoders")  # ...and two hold this one


def test_twins_are_close_in_time(oa):
    oa(TARGET, [], others=[W("W4", "LoRA: Low-rank adaptation of large language models.", 2022, 300),
                           W("W5", "LoRA: Low-Rank Adaptation of Large Language Models", 2025, 1)])  # a re-upload
    assert [C.short_id(w) for w in C.find_work("W1")] == ["W1", "W4"]


# ---------------------------------------------------------------- references

def test_references(store, oa):
    target = W("W1", "LoRA", 2021, refs=["W40", "W41", "W42"])
    fake = oa(target, [], others=[W("W40", "Attention Is All You Need", 2017, 90000, venue="NeurIPS"),
                                  W("W41", "Scaling Sparse Autoencoders", 2024, 5), W("W42", "A Book", 1999, 3)])
    records, found, total, fetched = C.references(store, "W1")
    assert (total, fetched) == (3, 3)
    assert [(p.title, p.source) for p in found] == [("Attention Is All You Need", ""), ("Scaling Sparse Autoencoders", ""),
                                                     ("A Book", "openalex")]
    assert fake.kinds().count("openalex_id") == 1
    n = len(fake.calls)
    _, local, *_ = C.references(store, "W1", venues="ICLR", years=2024)
    assert [p.id for p in local] == ["ICLR-2024/e", "ICLR-2024/g"] and len(fake.calls) == n


# ---------------------------------------------------------------- helpers

def test_helpers():
    assert C._people(["Ann B. Lee", "Lee, Ann", "Jörg Müller", "Plato"]) == {"a lee", "j muller", " plato"}
    assert C._same_people({"a lee", "b kim"}, {"a lee", "c park"}) and not C._same_people({"a lee"}, set())
    assert not C._same_people({"a lee", "b kim", "c wu"}, {"a lee", "d ng", "e li"})
    assert C._link("https://doi.org/10.18653/v1/2024.EMNLP-main.1") == C._link("https://aclanthology.org/2024.emnlp-main.1/")
    assert C._link("https://openreview.net/pdf?id=abc") == C._link("http://www.openreview.net/forum?id=ABC")
    assert C._loose(r"PixArt-$\alpha$") == C._loose("PixArt-$α$") == "pixart"
    row = C._row(W("W7", "T", 2020, 3, url="u", authors=["Lee, Ann"], abstract={"b": [1], "a": [0]}))
    assert (row["id"], row["authors"], row["abstract"]) == ("W7", ["Ann Lee"], "a b")
    assert "authors" not in C._row({"id": "https://openalex.org/W8", "display_name": "T"})
    assert json.dumps(row)  # rows are plain JSON


def test_citation_counts(store, monkeypatch):
    calls = []

    def fake(path, q):
        assert path == "autocomplete/works"
        calls.append(q)
        return {"results": [
            {"display_name": "Attention is all you need", "cited_by_count": 90000, "hint": "Ashish Vaswani, Noam Shazeer"},
            {"display_name": "Attention Is All You Need", "cited_by_count": 34, "hint": "A. Reuploader"},  # other people
            {"display_name": "PixArt-α: Fast Training of Diffusion Transformer", "cited_by_count": 700, "hint": ""},
            {"display_name": "Scaling Sparse Autoencoder", "cited_by_count": 9, "hint": "Bob Wu"},  # near, other people
            {"display_name": "AutoLoRa: The Automated Robust Fine-Tuning Framework", "cited_by_count": 12,
             "hint": "X. Xu, Mohan Kankanhalli"},  # near title, same people
        ]}
    monkeypatch.setattr(C, "_get", fake)
    ps = {p.id: p for p in store.search(venues="ICLR")}
    some = [ps["ICLR-2024/e"], ps["ICLR-2024/b"], ps["ICLR-2024/g"], ps["ICLR-2024/a"]]
    assert C.citation_counts(store, some) == 3
    assert [p.citations for p in some] == [90000, 700, None, 12]
    assert "$" not in calls[1] and "alpha" not in calls[1]
    again = [ps2 for ps2 in store.search(venues="ICLR") if ps2.id in {p.id for p in some}]
    n = len(calls)
    assert C.citation_counts(store, again) == 3 and len(calls) == n  # cached, misses included


# ---------------------------------------------------------------- offline, and stored ids

def test_get_gives_up_at_once_when_openalex_cant_be_reached(monkeypatch):
    sleeps = []
    monkeypatch.setattr(C.time, "sleep", sleeps.append)
    calls = []

    def down(url, tries, params):
        calls.append(url)
        raise sources.Unreachable("can't reach api.openalex.org (no network?)")
    monkeypatch.setattr(C, "http_get", down)
    with pytest.raises(sources.Unreachable, match=r"^can't reach api.openalex.org \(no network\?\)$"):
        C._get("works/W1")
    assert len(calls) == 1 and sleeps == []  # not the 2 + 4 + 6 s meant for busy servers


def test_citation_counts_survive_no_network(store, monkeypatch, recwarn):
    calls = []

    def down(path, q):
        calls.append(q)
        raise sources.Unreachable("can't reach api.openalex.org (no network?)")
    monkeypatch.setattr(C, "_get", down)
    monkeypatch.setattr(C, "WORKERS", 1)
    ps = store.search(venues="ICLR")
    assert C.citation_counts(store, ps) == 0  # no exception: the papers are still shown
    assert all(p.citations is None for p in ps) and len(calls) == 1  # the first failure stops the rest
    assert [str(w.message) for w in recwarn if w.category is UserWarning] == [f"no citation counts for {len(ps)} of {len(ps)} papers: can't reach "
                                                 "api.openalex.org (no network?)"]
    monkeypatch.setattr(C, "_get", lambda path, q: {"results": [
        {"display_name": "Attention Is All You Need", "cited_by_count": 7, "hint": "Ashish Vaswani"}]})
    assert C.citation_counts(store, ps) == 1  # nothing was cached while offline: looked up once back online


def test_citation_counts_keep_what_arrived(store, monkeypatch, recwarn):
    def flaky(path, q):
        if q == "Attention Is All You Need":
            return {"results": [{"display_name": "Attention Is All You Need", "cited_by_count": 7, "hint": ""}]}
        raise requests.HTTPError(response=_Resp(500))
    monkeypatch.setattr(C, "_get", flaky)
    monkeypatch.setattr(C, "WORKERS", 1)
    ps = sorted(store.search(venues="ICLR"), key=lambda p: p.title != "Attention Is All You Need")
    assert C.citation_counts(store, ps) == 1 and ps[0].citations == 7
    assert str(recwarn.pop(UserWarning).message) == f"no citation counts for {len(ps) - 1} of {len(ps)} papers: HTTP 500"


def test_stored_id_is_looked_up_by_its_doi_link_or_title(store, oa):
    class Fake:
        def __init__(self, paper):
            self.paper = paper

        def by_ids(self, ids):
            return [self.paper] if ids == [self.paper.id] else []

    acl = Paper("EMNLP", 2025, "T", doi="10.18653/v1/2025.emnlp-main.1", url="https://aclanthology.org/2025.emnlp-main.1/",
                id="EMNLP-2025/2025.emnlp-main.1")
    old = Paper("ICLR", 2014, "U", url="https://arxiv.org/abs/1312.6114", id="ICLR-2014/1312.6114")
    pmlr = Paper("ICML", 2023, "Fast Inference from Transformers via Speculative Decoding",
                 url="https://proceedings.mlr.press/v202/leviathan23a.html", id="ICML-2023/pmlr-v202-leviathan23a")
    assert C.lookup_text(Fake(acl), acl.id) == "10.18653/v1/2025.emnlp-main.1"
    assert C.lookup_text(Fake(old), old.id) == "https://arxiv.org/abs/1312.6114"
    assert C.lookup_text(Fake(pmlr), pmlr.id) == pmlr.title  # a proceedings page OpenAlex can't look up
    assert C.lookup_text(Fake(pmlr), "TCP/IP Offload Networks") == "TCP/IP Offload Networks"  # not an id
    # cited-by and references on a stored id: the id itself never reaches OpenAlex.
    fake = oa(W("W2", "AutoLoRa: An Automated Robust Fine-Tuning Framework", 2024), [])
    C.cited_by(store, "ICLR-2024/a")
    C.references(store, "ICLR-2024/a")
    searched = [c[1]["filter"] for c in fake.calls if c[1].get("filter", "").startswith("title.search:")]
    assert searched == ["title.search:AutoLoRa An Automated Robust Fine-Tuning Framework"]  # once: cached after


def test_acl_dois_from_2026_match_anthology_links():
    assert C._link("https://doi.org/10.18653/2026.emnlp-main.1") == C._link("https://aclanthology.org/2026.emnlp-main.1/")
    assert C._link("https://doi.org/10.18653/v1/D17-1001") == "aclanthology.org/d17-1001"
