"""Offline tests: parsers run on trimmed copies of the real page formats."""
import json

import pytest

from confpapers import export, sources
from confpapers.sources import Paper
from confpapers.store import Store
from confpapers.text import bib_names, delatex, fts_query, parse_years


def test_parse_years():
    assert parse_years("2024") == [2024]
    assert parse_years("2020-2022") == [2020, 2021, 2022]
    assert parse_years(["2019,2022-2023", "2025"]) == [2019, 2022, 2023, 2025]
    assert parse_years(2021) == [2021]
    assert parse_years(range(2020, 2022)) == [2020, 2021]
    with pytest.raises(ValueError):
        parse_years("last year")


def test_delatex():
    assert delatex("{TUR}-{DPO}: Topology") == "TUR-DPO: Topology"
    assert delatex(r"Schr{\"o}dinger and Erd\H{o}s, Ram\'{\i}rez, \c{C}a\u{g}lar") == "Schrödinger and Erdős, Ramírez, Çağlar"
    assert delatex(r"Bounds in $\mathcal{O}(\sqrt{T})$ time \& space") == r"Bounds in $\mathcal{O}(\sqrt{T})$ time & space"
    assert delatex(r"see \cite{x} and \textsc{Foo}") == "see x and Foo"
    assert delatex(r"$\mathcal{O}(n)$ via \emph{fast} sums") == r"$\mathcal{O}(n)$ via fast sums"
    assert delatex(r"Stra{\ss}e \o{}l") == "Straße øl"


def test_bib_names():
    assert bib_names("Abad Rocamora, Elias and Wu, Yongtao") == ["Elias Abad Rocamora", "Yongtao Wu"]


@pytest.mark.parametrize("q", ["chain-of-thought", "C++", '"open vocabulary', "diffus*", "a OR b", "(x OR y) z",
                               "NOT", "x NOT y", "'quote'", "--", "AND OR"])
def test_fts_query_never_breaks(tmp_path, q):
    s = Store(tmp_path / "t.db")
    s.db.execute("INSERT INTO papers(id, venue, year, title, authors, abstract) VALUES ('a','ICML',2024,'x','[]','')")
    s.search(q)  # must not raise


def test_fts_query_shapes():
    assert fts_query("chain-of-thought") == '"chain-of-thought"'
    assert fts_query('"in context" learn*') == '"in context" AND "learn"*'
    assert fts_query("(gan OR vae) image") == '( "gan" OR "vae" ) AND "image"'


PMLR = r"""
@Proceedings{ICML2024,
  title =     {Proceedings of the 41st International Conference on Machine Learning},
  volume =    235
}

@InProceedings{pmlr-v235-abas24a,
  title = 	 {{TUR}-{DPO}: Preference Optimization},
  author =       {Abas, Abdulhady and M{\"u}ller, J{\"o}rg},
  booktitle = 	 {Proceedings of the 41st International Conference on Machine Learning},
  pages = 	 {1--21},
  pdf = 	 {http://proceedings.mlr.press/v235/abas24a.pdf},
  url = 	 {https://proceedings.mlr.press/v235/abas24a.html},
  abstract = 	 {We show a {gap of $O(n)$}.
Second line with a stray } brace.}
}

@InProceedings{pmlr-v235-b24a,
  title = 	 {Second},
  author =       {B, A},
  url = 	 {https://proceedings.mlr.press/v235/b24a.html}
}
"""


def test_parse_pmlr_bib():
    a, b = sources.parse_pmlr_bib(PMLR, 2024)
    assert a.title == "TUR-DPO: Preference Optimization"
    assert a.authors == ["Abdulhady Abas", "Jörg Müller"]
    assert a.abstract.startswith("We show a gap of $O(n)$. Second line")
    assert a.pdf.startswith("https://") and a.id == "pmlr-v235-abas24a"
    assert b.title == "Second" and b.authors == ["A B"]


NEURIPS = """<ul class="paper-list">
<li class="conference"><div class="paper-content">
  <a title="paper title" href="/paper_files/paper/2024/hash/abc-Abstract-Conference.html">MicroAdam</a>
  <span class="paper-authors">Ionut-Vlad Modoranu, Dan Alistarh</span></div>
  <span class="paper-track-badge">Main Conference Track</span></li>
<li class="datasets_and_benchmarks"><div class="paper-content">
  <a title="paper title" href="/paper_files/paper/2024/hash/def-Abstract-Datasets_and_Benchmarks_Track.html">A Benchmark</a>
  <span class="paper-authors">X Y</span></div>
  <span class="paper-track-badge">Datasets and Benchmarks Track</span></li>
<li><a href="/paper_files/paper/1987/hash/123-Abstract.html">Old Paper</a> <i>Jacques J. Vidal</i></li>
</ul>"""


def test_parse_neurips():
    a, b, c = sources.parse_neurips(NEURIPS, "NeurIPS", 2024, "proceedings.neurips.cc")
    assert (a.title, a.authors, a.track) == ("MicroAdam", ["Ionut-Vlad Modoranu", "Dan Alistarh"], "main")
    assert a.pdf == "https://proceedings.neurips.cc/paper_files/paper/2024/file/abc-Paper-Conference.pdf"
    assert b.track == "datasets and benchmarks"
    assert b.pdf.endswith("/file/def-Paper-Datasets_and_Benchmarks_Track.pdf")
    assert c.authors == ["Jacques J. Vidal"] and c.pdf.endswith("/file/123-Paper.pdf")


SCHEDULE = """
<div class="showDetailBtn"><div class="maincard narrower poster" id="maincard_2">
  <div class="maincardBody">Deep &amp; Complex</div><div class="maincardFooter">Ann Lee &middot; Bo Wu</div>
  [<a href="https://openreview.net/forum?id=H1T2" class="btn">PDF</a>]</div></div>
<div class="showDetailBtn"><div class="maincard narrower poster" id="maincard_9">
  <div class="maincardBody">Deep &amp; Complex</div><div class="maincardFooter">Ann Lee &middot; Bo Wu</div></div></div>
<div class="showDetailBtn"><div class="maincard narrower poster" id="maincard_3">
  <div class="maincardBody">Other</div><div class="maincardFooter">Cy Dee ⋅ Ed Fay</div></div></div>"""


def test_parse_schedule():
    a, b = sources.parse_schedule(SCHEDULE, "NeurIPS", 2026, "neurips.cc")
    assert (a.title, a.authors, a.url) == ("Deep & Complex", ["Ann Lee", "Bo Wu"], "https://openreview.net/forum?id=H1T2")
    assert a.page == "https://neurips.cc/virtual/2026/poster/2" and a.pdf == "https://openreview.net/pdf?id=H1T2"
    assert b.authors == ["Cy Dee", "Ed Fay"] and b.url == b.page


CVF = """<dl>
<dt class="ptitle"><br><a href="/content/CVPR2024/html/Zeng_Unmixing_CVPR_2024_paper.html">Unmixing Diffusion</a></dt>
<dd><form><input type="hidden" name="query_author" value="Haijin Zeng"><a href="#">Haijin Zeng</a>,</form>
<form><input type="hidden" name="query_author" value="Kai Zhang"></form></dd>
<dd>[<a href="/content/CVPR2024/papers/Zeng_Unmixing_CVPR_2024_paper.pdf">pdf</a>]</dd>
<dt class="ptitle"><br><a href="content_cvpr_2013/html/Kim_Deformable_2013_CVPR_paper.html">Deformable</a></dt>
<dd><form><input type="hidden" name="query" value="Jaechul Kim"></form></dd>
<dd>[<a href="content_cvpr_2013/papers/Kim_Deformable_2013_CVPR_paper.pdf">pdf</a>]</dd>
</dl>"""


def test_parse_cvf():
    a, b = sources.parse_cvf(CVF, "CVPR", 2024)
    assert (a.title, a.authors) == ("Unmixing Diffusion", ["Haijin Zeng", "Kai Zhang"])
    assert a.pdf == "https://openaccess.thecvf.com/content/CVPR2024/papers/Zeng_Unmixing_CVPR_2024_paper.pdf"
    assert b.url == "https://openaccess.thecvf.com/content_cvpr_2013/html/Kim_Deformable_2013_CVPR_paper.html"
    assert a.id == "Zeng_Unmixing_CVPR_2024"


ECVA = """<?xml version="1.0" encoding="utf-8"?><html><body>
<dt class="ptitle"><br><a href=papers/eccv_2024/papers_ECCV/html/4_ECCV_2024_paper.php>
Is Retain Set All You Need?</a></dt><dd>
Jacopo Bonato*, Marco Cotogni, Luigi Sabetta*</dd>
<dd>[<a href='papers/eccv_2024/papers_ECCV/papers/00004.pdf'>pdf</a>]</dd>
<dt class="ptitle"><br><a href='papers/eccv_2018/papers_ECCV/html/Ling_ECCV_2018_paper.php'>Modeling</a></dt>
<dd>Ling, Yonggen and Bao, Linchao</dd>
<dd>[<a href='papers/eccv_2018/papers_ECCV/papers/Ling_ECCV_2018_paper.pdf'>pdf</a>]</dd>
</body></html>"""


def test_parse_ecva():
    (a,) = sources.parse_ecva(ECVA, 2024)
    assert (a.title, a.authors) == ("Is Retain Set All You Need?", ["Jacopo Bonato", "Marco Cotogni", "Luigi Sabetta"])
    assert a.pdf == "https://www.ecva.net/papers/eccv_2024/papers_ECCV/papers/00004.pdf"
    (b,) = sources.parse_ecva(ECVA, 2018)
    assert b.authors == ["Yonggen Ling", "Linchao Bao"]


ACL_OLD = b"""<?xml version='1.0' encoding='UTF-8'?>
<collection id="D19">
  <volume id="1"><meta><booktitle>Proceedings of EMNLP-IJCNLP</booktitle></meta>
    <paper id="1"><title><fixed-case>BERT</fixed-case> things</title>
      <author><first>Ann</first><last>Lee</last></author><abstract>Some <tex-math>x</tex-math> text.</abstract></paper>
    <paper id="2"><title>Gone</title><removed>2019-12-01</removed></paper></volume>
  <volume id="2"><meta><booktitle>Proceedings of EMNLP-IJCNLP: Tutorial Abstracts</booktitle></meta>
    <paper id="1"><title>Tutorial</title></paper></volume>
  <volume id="3"><meta><booktitle>Proceedings of EMNLP-IJCNLP: System Demonstrations</booktitle></meta>
    <paper id="7"><title>Demo</title></paper></volume>
  <volume id="50"><meta><booktitle>Workshop on Something</booktitle></meta>
    <paper id="1"><title>Workshop paper</title></paper></volume>
</collection>"""

ACL_FINDINGS = b"""<collection id="2024.findings">
  <volume id="acl"><meta><booktitle>Findings of ACL</booktitle></meta><paper id="1"><title>Not this</title></paper></volume>
  <volume id="emnlp"><meta><booktitle>Findings of EMNLP</booktitle></meta><paper id="3"><title>This</title></paper></volume>
</collection>"""


def test_parse_acl():
    main, demo = sources.parse_acl(ACL_OLD, "EMNLP", 2019)
    assert (main.title, main.authors, main.abstract) == ("BERT things", ["Ann Lee"], "Some x text.")
    assert main.url == "https://aclanthology.org/D19-1001/" and main.pdf == "https://aclanthology.org/D19-1001.pdf"
    assert (demo.track, demo.id) == ("demo", "D19-3007")
    (f,) = sources.parse_acl(ACL_FINDINGS, "EMNLP-Findings", 2024)
    assert (f.title, f.track, f.id) == ("This", "findings", "2024.findings-emnlp.3")


def test_parse_iclr_2014():
    page = """<table class="sites-layout-name-one-column"><tr><td>
    <p><i>Listed below are the conference papers accepted to ICLR 2014.</i></p>
    <p><b><a href="http://arxiv.org/abs/1312.6173">Multilingual Distributed Representations</a></b></p>
    <p>    Karl Moritz Hermann; Phil Blunsom</p>
    <p><a href="http://arxiv.org/abs/1312.6120v3">Exact solutions</a></p><p>Andrew M. Saxe; Surya Ganguli</p>
    </td></tr></table>"""
    a, b = sources.parse_iclr_2014(page)
    assert (a.title, a.authors, a.pdf) == ("Multilingual Distributed Representations", ["Karl Moritz Hermann", "Phil Blunsom"],
                                           "https://arxiv.org/pdf/1312.6173")
    assert b.authors == ["Andrew M. Saxe", "Surya Ganguli"] and b.id == "1312.6120"


def test_parse_iclr_wiki():
    page = """<h3 id="main_conference_-_oral_presentations">Orals</h3><ol>
    <li class="level1"><div class="li"> <a href="http://arxiv.org/abs/1412.6623" class="urlextern">Word Gaussian</a>, Luke Vilnis and Andrew McCallum</div></li></ol>
    <h3 id="poster_presentations">Posters</h3><ol>
    <li class="level1"><div class="li"> <a href="http://arxiv.org/abs/1511.06279" class="urlextern">NPI</a> <a href="https://github.com/x" class="urlextern">[code]</a><br/>
    Scott Reed,  Nando de Freitas</div></li></ol>
    <h3 id="workshop_papers">Workshop</h3><ol>
    <li class="level1"><div class="li"><a href="http://arxiv.org/abs/1" class="urlextern">Workshop</a>, A B</div></li></ol>"""
    a, b = sources.parse_iclr_wiki(page, 2015)
    assert (a.title, a.authors) == ("Word Gaussian", ["Luke Vilnis", "Andrew McCallum"])
    assert (b.title, b.authors) == ("NPI", ["Scott Reed", "Nando de Freitas"])


def test_openalex_abstract():
    assert sources._openalex_abstract({"world": [1], "hello": [0, 2]}) == "hello world hello"


def test_dedupe():
    p = lambda t, a: Paper("ICLR", 2015, t, a)
    out = sources._dedupe([p("Memory Networks", ["J W"]), p("Memory networks", ["J W"]), p("X", []), p("X", ["A"]),
                           p("Coffee Break", ["A"]), p("Coffee Break", ["B"])])
    assert [(x.title, x.authors) for x in out] == [("Memory Networks", ["J W"]), ("X", ["A"]),
                                                   ("Coffee Break", ["A"]), ("Coffee Break", ["B"])]


def test_check_year():
    with pytest.raises(sources.NotAvailable):
        sources.check_year("ICCV", 2024)
    with pytest.raises(sources.NotAvailable):
        sources.check_year("ECCV", 2016)
    assert sources.venue_name("nips") == "NeurIPS" and sources.venue_name("emnlp findings") == "EMNLP-Findings"


# ---------------------------------------------------------------- store

def _fake(venue, year):
    if venue == "ICCV":
        raise sources.NotAvailable("odd years only")
    papers = [
        Paper(venue, year, "Diffusion Models Beat GANs", ["Prafulla Dhariwal", "Alex Nichol"], "", id="a", page="p/a"),
        Paper(venue, year, "Attention Is All You Need", ["Ashish Vaswani"], "Transformers and self-attention.",
              track="main", id="b"),
        Paper(venue, year, "A Demo of Diffusion", ["Ann Lee"], "", track="demo", id="c"),
    ]
    for p in papers:
        p.id = f"{venue}-{year}/{p.id}"
    return papers


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setattr(sources, "fetch", _fake)
    s = Store(tmp_path / "p.db")
    s.ensure(["ICML", "EMNLP"], [2023, 2024])
    return s


def test_search(store):
    assert len(store.search()) == 12
    assert {p.venue for p in store.search("diffusion", venues="EMNLP")} == {"EMNLP"}
    assert len(store.search("diffusion", years="2024")) == 4
    assert len(store.search("diffusion", years=2024, track="main")) == 2
    assert [p.title for p in store.search("transformers", venues="ICML", years=2024)] == ["Attention Is All You Need"]
    assert store.search("transformers", title_only=True) == []
    assert len(store.search(author="vaswani", years=2023)) == 2
    assert store.search(author="Alex Dhariwal") == []  # names must be adjacent
    ranked = store.search("transformers OR beat", venues="ICML", years=2024)  # equally rare words
    assert ranked[-1].title == "Attention Is All You Need"  # abstract-only match ranks below title matches
    assert store.missing_abstracts("ICML", 2024) == (2, 3)


def test_refresh_keeps_fetched_abstracts(store, monkeypatch):
    store.db.execute("UPDATE papers SET abstract='fetched' WHERE title LIKE 'Diffusion%'")
    store.sync("ICML", 2024, refresh=True)
    assert store.search("fetched", venues="ICML", years=2024)[0].abstract == "fetched"
    monkeypatch.setattr(sources, "fetch", lambda v, y: _fake(v, y)[:1])
    with pytest.raises(RuntimeError):
        store.sync("ICML", 2024, refresh=True)
    assert len(store.search(venues="ICML", years=2024)) == 3


def test_fetch_abstracts(store, monkeypatch):
    monkeypatch.setattr(sources, "fetch_details", lambda page: (f"text from {page}", ["New Person"]))
    store.db.execute("UPDATE papers SET authors='[]' WHERE id='ICML-2024/a'")
    filled, failed = store.fetch_abstracts(store.search(venues="ICML", years=2024))
    assert (filled, failed) == (1, 1)  # one has a page to read, one doesn't
    (p,) = store.search("text from", venues="ICML")
    assert (p.abstract, p.authors) == ("text from p/a", ["New Person"])
    assert store.search(author="new person")  # the index sees the new authors


def test_exports():
    ps = [Paper("ICML", 2024, "Costs & 100% of $O(n_1)$ gains", ["Ann Lee", "Bo Wu"], url="u", id="x")]
    bib = export.as_bibtex(ps)
    assert "@inproceedings{lee2024costs," in bib and r"Costs \& 100\% of $O(n_1)$ gains" in bib
    assert "author = {Ann Lee and Bo Wu}" in bib
    assert export.as_csv(ps).splitlines()[1].split(",")[4] == "Ann Lee; Bo Wu"
    assert json.loads(export.as_json(ps))[0]["authors"] == ["Ann Lee", "Bo Wu"]


def test_cli(store, monkeypatch, capsys, tmp_path):
    from confpapers import cli
    monkeypatch.setattr(cli, "Store", lambda: store)
    cli.main(["search", "attention", "-v", "icml,iccv", "-y", "2024"])
    out, err = capsys.readouterr()
    assert "[ICML 2024] Attention Is All You Need" in out and "skipped: ICCV is held in odd years" in err
    cli.main(["search", "-v", "emnlp", "-y", "2023-2024", "-t", "demo", "-o", str(tmp_path / "x.csv")])
    assert (tmp_path / "x.csv").read_text().count("A Demo of Diffusion") == 2


# ---------------------------------------------------------------- citations

def _work(wid, title, year=2024, cites=0, venue="arXiv", abstract=None):
    return {"id": f"https://openalex.org/{wid}", "display_name": title, "publication_year": year,
            "cited_by_count": cites, "primary_location": {"source": {"display_name": venue}},
            "authorships": [{"author": {"display_name": "Lee, Ann"}}],
            "abstract_inverted_index": abstract, "doi": None}


class FakeOpenAlex:
    def __init__(self):
        self.calls = []
        self.target = _work("W1", "LoRA: Low-Rank Adaptation of Large Language Models", 2022, 40000, "ICLR")
        self.preprint = _work("W2", "LoRA: Low-rank adaptation of large language models.", 2021, 900)
        self.citing = [_work("W10", "Attention Is All You Need", 2024, 50),          # stored locally (ICML 2024)
                       _work("W11", "Some Journal Paper", 2023, 7, "Nature", {"diffusion": [0], "rocks": [1]}),
                       _work("W12", "attention is all you need", 2023, 3),            # preprint twin of W10
                       _work("W13", "Old Paper", 2019, 99)]

    def __call__(self, path, **params):
        self.calls.append((path, params))
        if path.startswith("works/"):
            return self.target
        flt = params["filter"]
        if flt.startswith("title.search:"):
            return {"results": [self.target, self.preprint, _work("W3", "QA-LoRA", 2024, 400)]}
        works = self.citing
        if "publication_year:" in flt:
            a, b = map(int, flt.split("publication_year:")[1].split("-"))
            works = [w for w in works if a <= w["publication_year"] <= b]
        return {"results": works if params.get("page", 1) == 1 else [], "meta": {"count": len(works)}}


@pytest.fixture
def oa(monkeypatch):
    from confpapers import citations
    fake = FakeOpenAlex()
    monkeypatch.setattr(citations, "_get", fake)
    monkeypatch.delenv("OPENALEX_API_KEY", raising=False)
    return fake


def test_find_work(oa):
    from confpapers import citations
    recs = citations.find_work("LoRA: Low-Rank Adaptation of Large Language Models")
    assert [citations.short_id(w) for w in recs] == ["W1", "W2"]  # published + preprint, citations combined
    assert citations.find_work("2106.09685")[0]["id"].endswith("W1")
    assert oa.calls[-2][0] == "works/doi:10.48550/arXiv.2106.09685"
    citations.find_work("https://openalex.org/w1")
    assert oa.calls[-2][0] == "works/W1"
    citations.find_work("https://doi.org/10.1000/xyz")
    assert oa.calls[-2][0] == "works/doi:10.1000/xyz"
    with pytest.raises(citations.Ambiguous) as e:
        citations.find_work("lora")
    assert citations.short_id(e.value.candidates[0]) == "W1"  # most cited first
    assert "," not in oa.calls[-1][1]["filter"].split(":", 1)[1]


def test_cited_by(store, oa):
    from confpapers import citations
    _, found, total, fetched = citations.cited_by(store, "LoRA: Low-Rank Adaptation of Large Language Models")
    assert (total, fetched) == (4, 4)
    assert [p.title for p in found] == ["Old Paper", "Attention Is All You Need", "Some Journal Paper"]
    att = found[1]
    assert (att.venue, att.year, att.citations, att.source) == ("ICML", 2024, 50, "")  # the stored copy, not W12
    assert found[2].authors == ["Ann Lee"] and found[2].abstract == "diffusion rocks"
    _, local, *_ = citations.cited_by(store, "LoRA: Low-Rank Adaptation of Large Language Models", venues="ICML",
                                      years=2024)
    assert [p.title for p in local] == ["Attention Is All You Need"]
    assert oa.calls[-1][1].get("filter", "").count("publication_year") == 0  # served from the unfiltered cache
    _, q, *_ = citations.cited_by(store, "LoRA: Low-Rank Adaptation of Large Language Models", query="Diffusion")
    assert [p.title for p in q] == ["Some Journal Paper"]
    _, by_year, *_ = citations.cited_by(store, "LoRA: Low-Rank Adaptation of Large Language Models", sort="year")
    assert [p.year for p in by_year] == [2024, 2023, 2019]


def test_cited_by_year_window_and_cache(store, oa):
    from confpapers import citations
    _, found, total, _ = citations.cited_by(store, "W1", years=2024)
    assert total == 3  # 2023-2024: a preprint can come a year early
    assert [p.title for p in found] == ["Attention Is All You Need"]
    n = len(oa.calls)
    citations.cited_by(store, "W1", years=2024, venues="EMNLP")
    assert all("cites:" not in c[1].get("filter", "") for c in oa.calls[n:])  # cached


def test_bibtex_for_other_venues():
    bib = export.as_bibtex([Paper("Nature", 2023, "X & Y", ["Ann Lee"], url="u", citations=3)])
    assert bib.startswith("@misc{lee2023paper,") and "howpublished = {Nature}" in bib
    assert export.as_csv([Paper("Nature", 2023, "X", citations=3)]).splitlines()[0].endswith(",citations")
