"""Offline tests for confpapers.sources: clean-up, presentations, ECCV names, DOIs, caching, arXiv, politeness."""
import threading
import time
from datetime import date
from email.utils import formatdate

import pytest
import requests

from confpapers import sources
from confpapers.sources import Paper

# A real export.arxiv.org/api/query response (ICLR 2017 titles), trimmed to three entries and short summaries.
ARXIV_FEED = b"""<?xml version='1.0' encoding='UTF-8'?>
<feed xmlns:opensearch="http://a9.com/-/spec/opensearch/1.1/" xmlns:arxiv="http://arxiv.org/schemas/atom" xmlns="http://www.w3.org/2005/Atom">
  <id>https://arxiv.org/api/WNR5IPAv0FDF1kuFyf0zB8Lts0A</id>
  <title>arXiv Query: search_query=(ti:"a self attentive sentence embedding" OR ti:"hypernetworks") AND submittedDate:"201401010000 TO 201812312359"&amp;id_list=&amp;start=0&amp;max_results=200</title>
  <updated>2026-12-23T21:34:25Z</updated>
  <opensearch:itemsPerPage>200</opensearch:itemsPerPage>
  <opensearch:totalResults>3</opensearch:totalResults>
  <opensearch:startIndex>0</opensearch:startIndex>
  <entry>
    <id>http://arxiv.org/abs/1703.03130v1</id>
    <title>A Structured Self-attentive Sentence Embedding</title>
    <updated>2017-03-09T04:42:30Z</updated>
    <link href="https://arxiv.org/abs/1703.03130v1" rel="alternate" type="text/html"/>
    <link href="https://arxiv.org/pdf/1703.03130v1" rel="related" type="application/pdf" title="pdf"/>
    <summary>This paper proposes a new model for extracting an interpretable sentence embedding by introducing
self-attention.</summary>
    <category term="cs.CL" scheme="http://arxiv.org/schemas/atom"/>
    <published>2017-03-09T04:42:30Z</published>
    <arxiv:comment>Conference paper in 5th International Conference on Learning Representations (ICLR 2017)</arxiv:comment>
    <arxiv:primary_category term="cs.CL"/>
    <author>
      <name>Zhouhan Lin</name>
    </author>
    <author>
      <name>Yoshua Bengio</name>
    </author>
  </entry>
  <entry>
    <id>http://arxiv.org/abs/1609.09106v4</id>
    <title>HyperNetworks</title>
    <updated>2016-12-01T10:08:15Z</updated>
    <link href="https://arxiv.org/abs/1609.09106v4" rel="alternate" type="text/html"/>
    <link href="https://arxiv.org/pdf/1609.09106v4" rel="related" type="application/pdf" title="pdf"/>
    <summary>This work explores hypernetworks: an approach of using a one network, also known as a hypernetwork, to
generate the weights for another network.</summary>
    <category term="cs.LG" scheme="http://arxiv.org/schemas/atom"/>
    <published>2016-09-27T05:57:00Z</published>
    <arxiv:primary_category term="cs.LG"/>
    <author>
      <name>David Ha</name>
    </author>
    <author>
      <name>Andrew Dai</name>
    </author>
    <author>
      <name>Quoc V. Le</name>
    </author>
  </entry>
  <entry>
    <id>http://arxiv.org/abs/1710.04759v2</id>
    <title>Bayesian
  Hypernetworks</title>
    <updated>2018-04-24T20:36:16Z</updated>
    <link href="https://arxiv.org/abs/1710.04759v2" rel="alternate" type="text/html"/>
    <link href="https://arxiv.org/pdf/1710.04759v2" rel="related" type="application/pdf" title="pdf"/>
    <summary>We study Bayesian hypernetworks: a framework for approximate Bayesian inference in neural networks.</summary>
    <published>2017-10-13T00:27:57Z</published>
    <author>
      <name>David Krueger</name>
    </author>
  </entry>
</feed>
"""

# The API's documented error format (user manual, "Errors").
ARXIV_ERROR = b"""<?xml version="1.0" encoding="utf-8"?>
<feed xmlns="http://www.w3.org/2005/Atom" xmlns:opensearch="http://a9.com/-/spec/opensearch/1.1/">
  <opensearch:totalResults>1</opensearch:totalResults>
  <entry>
    <id>http://arxiv.org/api/errors#incorrect_id_format_for_1234.12345</id>
    <title>Error</title>
    <summary>incorrect id format for 1234.12345</summary>
    <updated>2007-10-12T00:00:00-04:00</updated>
    <link href="http://arxiv.org/api/errors#incorrect_id_format_for_1234.12345" rel="alternate" type="text/html"/>
    <author><name>arXiv api core</name></author>
  </entry>
</feed>
"""

ARXIV_EMPTY = b"""<?xml version='1.0' encoding='UTF-8'?>
<feed xmlns:opensearch="http://a9.com/-/spec/opensearch/1.1/" xmlns="http://www.w3.org/2005/Atom">
  <opensearch:totalResults>0</opensearch:totalResults>
</feed>
"""


def entry(title, authors, published="2016-06-01", aid="1606.00001"):
    return dict(id=aid, title=title, authors=authors, abstract="", pdf=f"https://arxiv.org/pdf/{aid}",
                published=published)


def test_parse_arxiv():
    lin, ha, krueger = sources.parse_arxiv(ARXIV_FEED)
    assert ha == dict(id="1609.09106", title="HyperNetworks", authors=["David Ha", "Andrew Dai", "Quoc V. Le"],
                      abstract="This work explores hypernetworks: an approach of using a one network, also known as "
                               "a hypernetwork, to generate the weights for another network.",
                      pdf="https://arxiv.org/pdf/1609.09106", published="2016-09-27")
    assert lin["id"] == "1703.03130" and lin["authors"] == ["Zhouhan Lin", "Yoshua Bengio"]
    assert krueger["title"] == "Bayesian Hypernetworks"  # newlines in titles are squashed
    assert sources.parse_arxiv(ARXIV_EMPTY) == []
    with pytest.raises(requests.RequestException, match="incorrect id format"):
        sources.parse_arxiv(ARXIV_ERROR)


def test_parse_arxiv_old_style_id():
    feed = ARXIV_FEED.replace(b"http://arxiv.org/abs/1609.09106v4", b"http://arxiv.org/abs/cs/0112017v12")
    assert sources.parse_arxiv(feed)[1]["id"] == "cs/0112017"


def test_arxiv_match():
    entries = sources.parse_arxiv(ARXIV_FEED)
    match = sources.arxiv_match
    assert match("HyperNetworks", [], 2017, entries)["id"] == "1609.09106"
    assert match("Hypernetworks", ["David Ha", "Quoc Le"], 2017, entries)["id"] == "1609.09106"
    assert match("HyperNetworks", ["Quoc Le"], None, entries)["id"] == "1609.09106"  # any author, not just the first
    assert match("HyperNetworks", ["Yann LeCun"], 2017, entries) is None  # first author not among arXiv's
    assert match("HyperNetworks", [], 2023, entries) is None  # posted 2016: too early for a 2023 paper
    # Near misses are not matches: retitled, a word added, a spelling variant.
    assert match("A Self-Attentive Sentence Embedding", [], 2017, entries) is None
    assert match("Bayesian HyperNetwork", [], 2017, entries) is None
    assert match("Learning to Route Transferable Representations", [],
                 2022, [entry("Learning to Route Transferrable Representations", ["K M"], "2022-02-02")]) is None


def test_arxiv_match_names_and_titles():
    match = sources.arxiv_match
    assert match("Adversarial Feature Learning", ["Philipp Krahenbuhl"], 2017,
                 [entry("Adversarial Feature Learning", ["Jeff Donahue", "Philipp Krähenbühl"])])
    assert match("Neural Networks’ Implicit Priors", ["Ben Adlam"], 2021,
                 [entry("Neural Networks' Implicit Priors", ["Ben Adlam"], "2020-10-14")])
    assert match(r"$\pi$BO: Augmenting Acquisition Functions", ["Carl Hvarfner"], 2022,
                 [entry("$π$BO: Augmenting Acquisition Functions", ["Carl Hvarfner"], "2022-04-23")])
    assert match("β-VAE: Learning Basic Visual Concepts", [], 2017,
                 [entry(r"$\beta$-VAE: Learning Basic Visual Concepts", ["Irina Higgins"])])
    assert match("Temporally-Extended ϵ-Greedy Exploration", [], 2021,
                 [entry("Temporally-Extended $\\epsilon$-Greedy Exploration", ["Will Dabney"], "2020-06-02")])
    assert match(r"$\mathrm{SO}(2)$-Equivariant RL", [], 2022, [entry("SO(2)-Equivariant RL", ["D W"], "2022-01-01")])


def test_arxiv_match_ambiguous():
    twins = [entry("Graph Networks", ["Ann Smith"], aid="1"), entry("Graph Networks", ["Bo Chen"], aid="2")]
    assert sources.arxiv_match("Graph Networks", [], 2017, twins) is None
    assert sources.arxiv_match("Graph Networks", ["Bo Chen"], 2017, twins)["id"] == "2"
    resubmitted = [entry("Graph Networks", ["Ann Smith"], "2016-05-01", "2"),
                   entry("Graph Networks", ["A. Smith"], "2016-02-01", "1")]
    assert sources.arxiv_match("Graph Networks", [], 2017, resubmitted)["id"] == "1"  # same authors: earliest


def test_arxiv_clauses():
    phrase, words = sources.arxiv_clauses("Words or Characters? Fine-grained Gating for Reading Comprehension")
    assert phrase == 'ti:"words or characters fine grained gating for reading comprehension"'
    assert words == "(ti:comprehension AND ti:characters AND ti:reading AND ti:gating AND ti:words)"
    assert sources.arxiv_clauses("Q-Prop: Sample-Efficient Policy Gradient with An Off-Policy Critic") == (
        'ti:"q prop sample efficient policy gradient with an off policy critic"',
        "(ti:gradient AND ti:policy AND ti:critic)")  # no stop words, no halves of hyphenated words
    # Math, LaTeX and non-ASCII letters: the longest plain run, so arXiv's own spelling of them doesn't matter.
    assert sources.arxiv_clauses(r"Gradient $\ell_1$ Regularization for Quantization Robustness")[0] == \
        'ti:"regularization for quantization robustness"'
    assert sources.arxiv_clauses(r"$\pi$BO: Augmenting Acquisition Functions")[0] == \
        'ti:"bo augmenting acquisition functions"'
    assert sources.arxiv_clauses("Temporally-Extended ε-Greedy Exploration") == ('ti:"temporally extended"', "")
    assert sources.arxiv_clauses("Data Poisoning Won’t Save You")[0] == "ti:\"data poisoning won't save you\""
    assert sources.arxiv_clauses("Schrödinger Bridges")[0] == 'ti:"schrodinger bridges"'
    assert sources.arxiv_clauses("HyperNetworks") == ('ti:"hypernetworks"', "")
    assert sources.arxiv_clauses("☕️") == ("", "")
    long = sources.arxiv_clauses(" ".join(f"word{i}" for i in range(30)))[0]
    assert long.count(" ") == 11 and '"' not in long[4:-1]


def test_arxiv_query():
    q = sources.arxiv_query(['ti:"a b"', "", 'ti:"c"', 'ti:"a b"'], (2014, 2018))
    assert q == '(ti:"a b" OR ti:"c") AND submittedDate:[201401010000 TO 201812312359]'
    assert sources.arxiv_query(['ti:"a"']) == 'ti:"a"'
    assert sources.arxiv_query(["", ""], (2014, 2018)) == ""


@pytest.fixture
def fake_clock(monkeypatch):
    clock = {"now": 1000.0, "sleeps": []}

    def sleep(s):
        clock["sleeps"].append(s)
        clock["now"] += s

    monkeypatch.setattr(time, "monotonic", lambda: clock["now"])
    monkeypatch.setattr(time, "sleep", sleep)
    monkeypatch.setattr(sources, "_arxiv_last", 0.0)
    return clock


def test_arxiv_rate_limit(fake_clock, monkeypatch):
    starts = []

    class R:
        content = ARXIV_EMPTY

    def fake_get(url, **kw):
        starts.append(fake_clock["now"])
        fake_clock["now"] += 0.5  # the request takes half a second
        return R

    monkeypatch.setattr(sources, "http_get", fake_get)
    for _ in range(3):
        sources._arxiv_get({})
    assert starts == [1000.0, 1003.5, 1007.0]  # 3 s from the end of each call to the start of the next
    fake_clock["now"] += 10  # long idle: no wait
    sources._arxiv_get({})
    assert starts[-1] == 1017.5 and fake_clock["sleeps"][-1] == 0


def test_arxiv_one_connection_across_threads(monkeypatch):
    monkeypatch.setattr(sources, "_ARXIV_GAP", 0.05)
    monkeypatch.setattr(sources, "_arxiv_last", 0.0)
    active, most, starts, ends = [0], [0], [], []

    class R:
        content = ARXIV_EMPTY

    def fake_get(url, **kw):
        active[0] += 1
        most[0] = max(most[0], active[0])
        starts.append(time.monotonic())
        time.sleep(0.01)
        ends.append(time.monotonic())
        active[0] -= 1
        return R

    monkeypatch.setattr(sources, "http_get", fake_get)
    threads = [threading.Thread(target=sources._arxiv_get, args=({},)) for _ in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert most[0] == 1
    assert all(s - e >= 0.05 for e, s in zip(ends, starts[1:]))


def test_arxiv_search_batches(monkeypatch):
    queries = []
    feeds = iter([ARXIV_EMPTY, ARXIV_FEED, ARXIV_EMPTY])  # empty feed once: retried; then the key-word pass

    def fake(params):
        queries.append(params)
        return next(feeds)

    monkeypatch.setattr(sources, "_arxiv_get", fake)
    items = [("HyperNetworks", ["David Ha"], 2017), ("A Self-Attentive Sentence Embedding", [], 2017),
             ("Steerable CNNs", ["Taco Cohen"], 2018)]
    found = sources.arxiv_search(items)
    assert [f and f["id"] for f in found] == ["1609.09106", None, None]
    assert len(queries) == 3 and queries[0] == queries[1]
    q = queries[0]["search_query"]
    assert q.startswith('(ti:"hypernetworks" OR ti:"a self attentive sentence embedding" OR ti:"steerable cnns")')
    assert q.endswith("AND submittedDate:[201401010000 TO 201912312359]")
    assert queries[0]["max_results"] == 60
    # Second pass: key words of the titles still missing ("HyperNetworks" alone has too few to try).
    assert queries[2]["search_query"] == ("((ti:embedding AND ti:sentence) OR (ti:steerable AND ti:cnns)) "
                                          "AND submittedDate:[201401010000 TO 201912312359]")


def test_arxiv_search_batch_size(monkeypatch):
    queries = []
    monkeypatch.setattr(sources, "_arxiv_get", lambda params: queries.append(params) or ARXIV_FEED)
    items = [(f"Title number {i}", [], 2020 + i % 3) for i in range(5)]
    sources.arxiv_search(items, batch=2)
    phrase = [q["search_query"] for q in queries if 'ti:"' in q["search_query"]]
    assert len(phrase) == 3  # 5 titles, 2 per query, sorted by year
    assert phrase[0].endswith("[201701010000 TO 202112312359]")


def test_fill_from_arxiv(monkeypatch):
    monkeypatch.setattr(sources, "_arxiv_get", lambda params: ARXIV_FEED)
    papers = [Paper("ICLR", 2017, "HyperNetworks", pdf="https://openreview.net/pdf?id=x"),
              Paper("ICLR", 2017, "HyperNetworks", ["Someone Else"], pdf="https://openreview.net/pdf?id=y"),
              Paper("ICLR", 2017, "A Self-Attentive Sentence Embedding")]
    sources.fill_from_arxiv(papers, 2017)
    a, b, c = papers
    assert a.authors == ["David Ha", "Andrew Dai", "Quoc V. Le"] and a.abstract.startswith("This work explores")
    assert a.pdf == "https://arxiv.org/pdf/1609.09106"
    assert b.authors == ["Someone Else"] and b.pdf == "https://openreview.net/pdf?id=y"  # had authors: untouched
    assert c.authors == [] and c.pdf == ""


def test_fill_from_arxiv_keeps_partial_results(monkeypatch):
    calls = []

    def fake(params):
        calls.append(params)
        if len(calls) > 1:
            raise requests.HTTPError("503")
        return ARXIV_FEED

    monkeypatch.setattr(sources, "_arxiv_get", fake)
    papers = [Paper("ICLR", 2017, "HyperNetworks"), Paper("ICLR", 2017, "Steerable CNNs")]
    with pytest.raises(requests.HTTPError):
        sources.fill_from_arxiv(papers, 2017)
    assert papers[0].authors[0] == "David Ha" and papers[1].authors == []


def test_arxiv_pdf(monkeypatch):
    monkeypatch.setattr(sources, "_arxiv_get", lambda params: ARXIV_FEED)
    assert sources.arxiv_pdf(Paper("ICLR", 2017, "HyperNetworks", ["David Ha"])) == "https://arxiv.org/pdf/1609.09106"
    assert sources.arxiv_pdf(Paper("ICLR", 2017, "HyperNetworks", ["Yann LeCun"])) == ""
    assert sources.arxiv_pdfs([]) == []


def test_arxiv_search_single_title_not_retried(monkeypatch):
    queries = []
    monkeypatch.setattr(sources, "_arxiv_get", lambda params: queries.append(params["search_query"]) or ARXIV_EMPTY)
    assert sources.arxiv_search([("Steerable CNNs", [], 2017)]) == [None]
    # An empty feed for one title is a plain miss: no retry, just the key-word pass.
    assert queries == ['(ti:"steerable cnns") AND submittedDate:[201401010000 TO 201812312359]',
                       "((ti:steerable AND ti:cnns)) AND submittedDate:[201401010000 TO 201812312359]"]


def test_arxiv_titles_for_lost_listings(monkeypatch):
    feed = ARXIV_FEED.replace(b"<name>Andrew Dai</name>", b"<name>Andrew M. Dai</name>")
    queries = []
    monkeypatch.setattr(sources, "_arxiv_get", lambda params: queries.append(params["search_query"]) or feed)
    lost = Paper("ICLR", 2017, "", ["Quoc Le", "David Ha", "Andrew Dai"])  # same people, another order
    solo = Paper("ICLR", 2017, "", ["David Krueger"])  # one author is too weak to go on
    sources._arxiv_titles([lost, solo], 2017)
    assert lost.title == "HyperNetworks" and solo.title == ""
    assert queries == ["((au:le AND au:dai)) AND submittedDate:[201401010000 TO 201812312359]"]


# ---------------------------------------------------------------- clean-up

@pytest.mark.parametrize("raw, clean", [
    ("Pierluca D&#x27;Oro", "Pierluca D'Oro"), ('Yu (&quot;Tony&quot;) Zhang', 'Yu ("Tony") Zhang'),
    ("Mingsheng Long()", "Mingsheng Long"), ("Ze Liu(†)", "Ze Liu"), ("Lihua Xie ()", "Lihua Xie"),
    ("Sujith Ravi[2]", "Sujith Ravi"), ("Kevin Stang1", "Kevin Stang"), ("Jacopo Bonato*", "Jacopo Bonato"),
    ("Dr. Enkelejda Kasneci", "Enkelejda Kasneci"), ("Prof. Kan", "Prof. Kan"), ("Prof. KC Santosh (PhD)", "KC Santosh"),
    ("Pranam Chatterjee, PhD", "Pranam Chatterjee"), (r"Benedikt B\"{u}nz", "Benedikt Bünz"),
    (r"Jes\'us Cerquides", "Jesús Cerquides"), (r"Giorgio Gia\-cin\-to", "Giorgio Giacinto"),
    ("Ognjen (Oggi) Rudovic", "Ognjen (Oggi) Rudovic"), ("(Andrew) Zhanke Zhou", "(Andrew) Zhanke Zhou"),
    ("周欣", "周欣"), ("  Ann   Lee ", "Ann Lee"), ("AT&T Labs", "AT&T Labs"),
])
def test_clean_name(raw, clean):
    assert sources.clean_name(raw) == clean


@pytest.mark.parametrize("raw, clean", [
    (r"Skyformer: Gaussian Kernel and Nystr\"om Method", "Skyformer: Gaussian Kernel and Nyström Method"),
    (r"Minimax under Polyak-{\L}ojasiewicz Condition", "Minimax under Polyak-Łojasiewicz Condition"),
    (r"Diversify \& Conquer", "Diversify & Conquer"), (r"Robust \emph{De Novo} Sequencing", "Robust De Novo Sequencing"),
    (r"Attention Layers:\\ Exact Analysis", "Attention Layers: Exact Analysis"),
    (r"{$\tau$}-bench: \underline{T}ool", r"$\tau$-bench: Tool"),
    (r"Bounds in $\mathcal{O}(\sqrt{T})$ time", r"Bounds in $\mathcal{O}(\sqrt{T})$ time"),  # math untouched
    ("CNN^{2}: Viewpoint", "CNN^{2}: Viewpoint"),  # no backslash outside math: left alone
    ("Q&amp;A with &lt;5% data", "Q&A with <5% data"),
])
def test_clean_title(raw, clean):
    assert sources.clean_title(raw) == clean


def test_comma_names_keeps_suffixes():
    assert sources._comma_names("Stephen J. Green, Guy L. Steele, Jr, Ann Lee") == ["Stephen J. Green",
                                                                                 "Guy L. Steele Jr", "Ann Lee"]
    assert sources._comma_names("") == []


def test_pmlr_entities_and_neurips_jr():
    bib = "@InProceedings{k,\n  title = {A &lt; B},\n  author = {Lee, Ann},\n  abstract = {for $x &gt; 0$}\n}\n"
    (p,) = sources.parse_pmlr_bib(bib, 2017)
    assert (p.title, p.abstract) == ("A < B", "for $x > 0$")
    html = ('<ul><li><a href="/paper_files/paper/2014/hash/1-Abstract.html">T</a>'
            '<i>Adam Pocock, Guy L. Steele, Jr</i></li></ul>')
    (n,) = sources.parse_neurips(html, "NeurIPS", 2014, "proceedings.neurips.cc")
    assert n.authors == ["Adam Pocock", "Guy L. Steele Jr"]


# ---------------------------------------------------------------- schedules and presentations

def card(eid, label, title, names, when="Thu Dec 10 11 a.m. PST", forum=""):
    link = f'[<a href="https://openreview.net/forum?id={forum}">OpenReview</a>]' if forum else ""
    return (f'<div class="showDetailBtn" data-event-id="{eid}"><div class="maincard narrower poster" '
            f'id="maincard_{eid if eid.isdigit() else "None"}">'
            f"<div class='float-end maincardHeader maincardType'>{label}</div>"
            f'<div class="maincardHeader">{when}</div><div class="maincardBody">{title}</div>'
            f"<div class='float-end maincardHeader maincardType'>In <a href='#'>Oral Session 3</a></div>"
            f'<div class="maincardFooter">{names}</div>{link}</div></div>')


def test_parse_schedule_labels():
    page = "".join([
        card("1", "Spotlight Poster", "Spot", "Ann Lee &middot; Bo Wu"),
        card("2", "Oral Poster", "Talk", "Cy Dee"),
        card("3", "Poster", "Plain", "Ed Fay"),  # the 'In Oral Session' header must not make it an oral
        card("x40516", "Findings Poster", "Find", "Zhien Dai, Zhaohui Tang, Hu Zhang"),
        card("5", "Blog Track Poster", "Blog", "Gil Ho"),
        card("6", "In-Person Poster presentation / top 25% paper", "Graded", "Ida Jo"),
    ])
    spot, talk, plain, find, blog, graded = sources.parse_schedule(page, "CVPR", 2026, "cvpr.thecvf.com")
    assert [p.presentation for p in (spot, talk, plain, find, graded)] == ["spotlight", "oral", "poster", "poster",
                                                                           "spotlight"]
    assert [p.track for p in (spot, talk, plain, find, blog, graded)] == ["main", "main", "main", "findings", "blog",
                                                                          "main"]
    assert find.authors == ["Zhien Dai", "Zhaohui Tang", "Hu Zhang"]  # commas when there are no middots
    assert find.id == "x40516" and find.page.endswith("/virtual/2026/poster/x40516")  # maincard_None


def test_parse_schedule_overwritten_card():
    # ICLR 2019 was 6-9 May; 26 April 2019 was a Friday, so a "Sat Apr 26" card holds another event's data.
    page = (card("1004", "Break", "Coffee Break", "Jesse Engel &middot; Adam Roberts", "Sat Apr 26 09:00 PM", "H1xQ")
            + card("1005", "Poster", "Real Paper", "Ann Lee", "Tue May 07 11:00 AM"))
    lost, real = sources.parse_schedule(page, "ICLR", 2019, "iclr.cc")
    assert (lost.title, lost.page, lost.presentation) == ("", "", "")
    assert lost.authors == ["Jesse Engel", "Adam Roberts"] and lost.url == "https://openreview.net/forum?id=H1xQ"
    assert real.title == "Real Paper" and real.page == "https://iclr.cc/virtual/2019/poster/1005"


def test_presentations(monkeypatch):
    pages = {"Oral": card("1", "Oral", "Talk", "A B") + card("2", "Mexico City Oral", "Talk Two", "C D"),
             "Spotlight": card("3", "Lightning Talk", "Lightning", "E F"),
             "Poster": card("4", "Spotlight Poster", "Spot", "G H") + card("5", "Oral Poster", "Talk", "A B")
             + card("6", "Poster", "Plain", "I J")}
    asked = []

    def fake(url, missing_ok=False, ttl=600):
        asked.append(url.rsplit("=", 1)[1])
        return pages[asked[-1]]

    monkeypatch.setattr(sources, "_text", fake)
    monkeypatch.setattr(sources, "_cached_text", fake)
    got = sources.presentations("NeurIPS", 2024)
    assert got == {"talk": "oral", "talktwo": "oral", "spot": "spotlight", "plain": "poster"}
    assert sorted(asked) == ["Oral", "Poster", "Spotlight"]
    asked.clear()
    pages["Oral"] = ""
    assert sources.presentations("NeurIPS", 2019) == {}  # before 2023 the poster page isn't read; nothing found
    assert sorted(asked) == ["Oral", "Spotlight"]
    assert sources.presentations("EMNLP", 2024) == {} and sources.presentations("CVPR", 2012) == {}


def fake_fetch(monkeypatch, papers, kinds):
    monkeypatch.setattr(sources, "_listing", lambda v, y: [Paper(v, y, *p) for p in papers])
    monkeypatch.setattr(sources, "presentations", lambda v, y: kinds)


def test_fetch_presentations_and_tidy(monkeypatch):
    fake_fetch(monkeypatch, [("Talk", ["Pierluca D&#x27;Oro"]), ("Spot", ["Ann Lee"]), ("Other", ["Bo Wu"]),
                             (r"Nystr\"om Methods", ["Cy Dee"]), ("", ["Lost Title"])],
               {"talk": "oral", "spot": "spotlight", "nystrommethods": "oral"})
    ps = sources.fetch("NeurIPS", 2024)
    assert [(p.title, p.presentation) for p in ps] == [("Talk", "oral"), ("Spot", "spotlight"), ("Other", "poster"),
                                                       ("Nyström Methods", "oral")]
    assert ps[0].authors == ["Pierluca D'Oro"] and ps[0].id == "NeurIPS-2024/talk"


def test_fetch_presentation_unknown(monkeypatch):
    fake_fetch(monkeypatch, [("A", ["X Y"]), ("B", ["Z W"])], {})
    assert {p.presentation for p in sources.fetch("ICML", 2019)} == {""}
    fake_fetch(monkeypatch, [("A", ["X Y"])], {})
    monkeypatch.setattr(sources, "_listing", lambda v, y: [Paper(v, y, "A", presentation="poster")])
    assert sources.fetch("ICML", 2026)[0].presentation == ""  # every paper a poster says nothing
    fake_fetch(monkeypatch, [("A", ["X Y"]), ("B", ["Z W"]), ("C", ["V U"])], {"a": "oral", "b": "spotlight", "c": "spotlight"})
    assert [p.presentation for p in sources.fetch("ICML", 2021)] == ["oral", "poster", "poster"]  # most: the norm
    fake_fetch(monkeypatch, [("A", ["X Y"]), ("B", ["Z W"])], {"a": "oral", "b": "oral"})
    assert {p.presentation for p in sources.fetch("ICML", 2019)} == {""}


def test_fetch_survives_schedule_errors(monkeypatch, recwarn):
    monkeypatch.setattr(sources, "_listing", lambda v, y: [Paper(v, y, "A", ["X Y"])])

    def down(v, y):
        raise requests.ConnectionError("down")

    monkeypatch.setattr(sources, "presentations", down)
    assert sources.fetch("ICML", 2024)[0].presentation == ""
    assert "no oral/spotlight information" in str(recwarn.pop().message)


def test_iclr_wiki_presentation():
    page = """<h3 id="main_conference_-_oral_presentations">Orals</h3><ol>
    <li class="level1"><div class="li"><a href="http://arxiv.org/abs/1412.6623" class="urlextern">A</a>, X Y</div></li></ol>
    <h3 id="main_conference_-_poster_presentations">Posters</h3><ol>
    <li class="level1"><div class="li"><a href="http://arxiv.org/abs/1412.6624" class="urlextern">B</a>, Z W</div></li></ol>"""
    assert [p.presentation for p in sources.parse_iclr_wiki(page, 2015)] == ["oral", "poster"]


# ---------------------------------------------------------------- ECCV and EMNLP

ECVA_2020 = """<html><body>
<dt class="ptitle"><br><a href=papers/eccv_2020/papers_ECCV/html/792_ECCV_2020_paper.php>Contrastive Learning</a></dt>
<dd>Taesung Park Alexei A. Efros Richard Zhang Jun-Yan Zhu </dd>
<dd>[<a href='papers/eccv_2020/papers_ECCV/papers/123540307.pdf'>pdf</a>]
<div class="link2">[<a href="https://link.springer.com/chapter/10.1007/978-3-030-58545-7_19">DOI</a>]</div></dd>
<dt class="ptitle"><br><a href=papers/eccv_2020/papers_ECCV/html/4368_ECCV_2020_paper.php>LevelSet R-CNN</a></dt>
<dd>Namdar Homayounfar Yuwen Xiong Raquel Urtasun {namdar,yuwen,urtasun}@uber.com </dd>
<dd><div class="link2">[<a href="https://link.springer.com/chapter/10.1007/978-3-030-58592-1_33">DOI</a>]</div></dd>
<dt class="ptitle"><br><a href=papers/eccv_2020/papers_ECCV/html/1_ECCV_2020_paper.php>Fine</a></dt>
<dd>Ann Lee, Bo Wu </dd>
</body></html>"""


def test_parse_ecva_doi_and_emails():
    a, b, c = sources.parse_ecva(ECVA_2020, 2020)
    assert a.doi == "10.1007/978-3-030-58545-7_19" and c.doi == ""
    assert b.authors == ["Namdar Homayounfar Yuwen Xiong Raquel Urtasun"]  # e-mail addresses dropped


def test_split_run_on_names(monkeypatch):
    papers = sources.parse_ecva(ECVA_2020, 2020)
    asked = []

    class R:
        def json(self):
            return {"results": [
                {"doi": "https://doi.org/10.1007/978-3-030-58545-7_19", "authorships": [
                    {"author": {"display_name": n}} for n in ("Taesung Park", "Alexei Efros", "Richard Zhang", "Jun‐Yan Zhu")]},
                {"doi": "https://doi.org/10.1007/978-3-030-58592-1_33", "authorships": [
                    {"author": {"display_name": n}} for n in ("Namdar Homayounfar", "Raquel Urtasun")]}]}

    monkeypatch.setattr(sources, "http_get", lambda url, params: asked.append(params) or R())
    sources.split_run_on_names(papers)
    a, b, c = papers
    assert a.authors == ["Taesung Park", "Alexei A. Efros", "Richard Zhang", "Jun-Yan Zhu"]  # ECVA's spelling kept
    assert b.authors == ["Namdar Homayounfar Yuwen Xiong Raquel Urtasun"]  # words left over: not split
    assert c.authors == ["Ann Lee", "Bo Wu"]
    assert len(asked) == 1 and asked[0]["filter"] == "doi:10.1007/978-3-030-58545-7_19|10.1007/978-3-030-58592-1_33"


def test_split_by():
    assert sources._split_by("Chunluan Zhou Zhou Ren Gang Hua", ["Chunluan Zhou", "Zhou Ren", "Gang Hua"]) == [
        "Chunluan Zhou", "Zhou Ren", "Gang Hua"]
    assert sources._split_by("In So Kweon Ann Lee", ["In-So Kweon", "Ann Lee"]) == ["In So Kweon", "Ann Lee"]
    assert sources._split_by("Ann Lee Bo Wu", ["Ann Lee", "Bo Chen"]) == []
    assert sources._split_by("Ann Lee Bo Wu Cy Dee", ["Ann Lee", "Cy Dee"]) == []  # OpenAlex lacks Bo Wu


def test_parse_acl_doi():
    xml = b"""<collection id="2024.emnlp"><volume id="main"><meta><booktitle>EMNLP</booktitle>
      <doi>10.18653/v1/2024.emnlp-main</doi></meta>
      <paper id="1"><title>T</title><doi>10.18653/v1/2024.emnlp-main.1</doi></paper>
      <paper id="2"><title>U</title></paper></volume></collection>"""
    a, b = sources.parse_acl(xml, "EMNLP", 2024)
    assert (a.doi, b.doi) == ("10.18653/v1/2024.emnlp-main.1", "")


# ---------------------------------------------------------------- ICLR title recovery

def test_openalex_recovers_lost_titles(monkeypatch):
    def work(title, names):
        return {"display_name": title, "authorships": [{"author": {"display_name": n}} for n in names],
                "abstract_inverted_index": {"text": [0]}}

    works = [work("GANSynth: Adversarial Neural Audio Synthesis.", ["Jesse Engel", "Adam Roberts", "Kumar Agrawal"]),
             work("Paper One", ["Ann Lee", "Bo Wu"]), work("Paper Two", ["Bo Wu", "Ann Lee"])]

    class R:
        def json(self):
            return {"results": works, "meta": {"count": 3}}

    monkeypatch.setattr(sources, "http_get", lambda url, params: R())
    lost = Paper("ICLR", 2019, "", ["Jesse Engel", "Kumar Agrawal", "Adam Roberts"])
    twins = Paper("ICLR", 2019, "", ["Ann Lee", "Bo Wu"])  # two works by the same people: can't tell which
    sources.fill_from_openalex([lost, twins], 2019)
    assert (lost.title, lost.abstract) == ("GANSynth: Adversarial Neural Audio Synthesis", "text")
    assert twins.title == ""


# ---------------------------------------------------------------- speed

def test_cached_text_shares_one_download(monkeypatch):
    calls = []

    def slow(url, missing_ok=False):
        calls.append(url)
        time.sleep(0.05)
        return f"page {url}"

    monkeypatch.setattr(sources, "_text", slow)
    monkeypatch.setattr(sources, "_pages", {})
    threads = [threading.Thread(target=sources._cached_text, args=("u1",)) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert calls == ["u1"] and sources._cached_text("u1") == "page u1"
    sources._cached_text("w", ttl=0)
    assert sources._cached_text("w") == "page w" and calls == ["u1", "w", "w"]  # expired: fetched again
    sources._cached_text("ecva", ttl=600)
    for i in range(6):
        sources._cached_text(f"v{i}", ttl=60)
    assert len(sources._pages) == 4 and "ecva" in sources._pages  # big pages: few kept, short-lived ones go first


def test_cvf_day_pages(monkeypatch):
    day = ('<dt class="ptitle"><a href="/content_cvpr_2019/html/{0}_CVPR_2019_paper.html">{0}</a></dt>'
           '<dd><form><input name="query_author" value="Ann Lee"></form></dd>')
    pages = {"https://openaccess.thecvf.com/CVPR2019?day=all": "",
             "https://openaccess.thecvf.com/CVPR2019": '<a href="CVPR2019?day=2019-06-18">a</a>'
                                                        '<a href="CVPR2019?day=2019-06-19">b</a>'
                                                        '<a href="CVPR2019?day=2019-06-18">a</a>',
             "https://openaccess.thecvf.com/CVPR2019?day=2019-06-18": day.format("First"),
             "https://openaccess.thecvf.com/CVPR2019?day=2019-06-19": day.format("Second")}
    monkeypatch.setattr(sources, "_text", lambda url, missing_ok=False: pages[url])
    assert [p.title for p in sources.cvf("CVPR", 2019)] == ["First", "Second"]


def test_cvpr_falls_back_to_the_schedule_when_openaccess_refuses(monkeypatch):
    def refused(venue, year):
        raise sources.Refused("openaccess.thecvf.com is refusing requests (HTTP 403 Forbidden)")
    monkeypatch.setattr(sources, "cvf", refused)
    monkeypatch.setattr(sources, "schedule", lambda venue, year: [
        sources.Paper(venue, year, "Scheduled Paper", ["Ann Lee"], url="https://cvpr.thecvf.com/virtual/2024/poster/1")])
    with pytest.warns(UserWarning, match="CVPR 2024: openaccess.thecvf.com didn't answer, so the conference schedule"):
        assert [p.title for p in sources._listing("CVPR", 2024)] == ["Scheduled Paper"]
    for venue, year in (("CVPR", 2019), ("ICCV", 2025)):  # no schedule listing to fall back on
        with pytest.raises(sources.Refused):
            sources._listing(venue, year)


def test_refused_site_is_left_alone(monkeypatch, recwarn):
    asked = []

    class Session:
        def get(self, url, **kw):
            asked.append(url)
            r = requests.Response()
            r.status_code, r.url = (403 if "blocked.org" in url else 200), url
            r._content = b"<p id='abstract'>Text</p>"
            return r

    monkeypatch.setattr(sources._local, "s", Session(), raising=False)
    monkeypatch.setattr(sources, "_refused", {})
    monkeypatch.setattr(sources, "_told", {})
    with pytest.raises(sources.Refused) as e:
        sources.http_get("https://blocked.org/a")
    assert e.value.response.status_code == 403 and "blocked.org is refusing requests" in str(e.value)
    with pytest.raises(requests.HTTPError):  # no second request within REFUSED_FOR
        sources.http_get("https://blocked.org/b")
    assert asked == ["https://blocked.org/a"] and sources._text("https://fine.org/x") == "<p id='abstract'>Text</p>"
    assert [sources.fetch_details(f"https://blocked.org/p{i}") for i in range(3)] == [("", [])] * 3
    told = [str(w.message) for w in recwarn if not issubclass(w.category, ResourceWarning)]
    assert len(told) == 1 and "blocked.org" in told[0]  # one warning, not one per page
    assert sources.fetch_details("https://fine.org/p") == ("Text", [])
    monkeypatch.setattr(sources, "REFUSED_FOR", 0)  # later on, the site is asked again
    with pytest.raises(sources.Refused):
        sources.http_get("https://blocked.org/c")
    assert asked[-1] == "https://blocked.org/c"


# ---------------------------------------------------------------- years

def test_future_years_are_refused(monkeypatch):
    nxt = date.today().year + 1
    sources.check_year("ICML", nxt)  # next year's conference may have a schedule already
    with pytest.raises(sources.NotAvailable, match=f"ICML {nxt + 1} is in the future; years up to {nxt} can be listed"):
        sources.check_year("ICML", nxt + 1)
    with pytest.raises(sources.NotAvailable, match="in the future"):
        sources.check_year("ICCV", 2205)  # odd, but a typo all the same
    monkeypatch.setattr(sources, "_listing", lambda v, y: pytest.fail("a typo must not download anything"))
    with pytest.raises(sources.NotAvailable):
        sources.fetch("ICML", 2204)


# ---------------------------------------------------------------- politeness: pacing, robots.txt, 429s

def response(url, status=200, body=b"", headers=None):
    r = requests.Response()
    r.status_code, r.url, r._content = status, url, body
    r.headers.update(headers or {})
    return r


class FakeSite(requests.Session):
    """A Session answering from a dict, recording (time.monotonic(), url) per request. Being a real Session, http_get
    treats it as live: it reads robots.txt and paces requests. An answer is a status, (status, body[, headers]),
    an exception to raise, or a list of those to give in turn; unknown URLs get 404."""

    def __init__(self, answers):
        super().__init__()
        self.answers, self.asked = answers, []

    def get(self, url, **kw):
        self.asked.append((round(time.monotonic(), 3), url))
        a = self.answers.get(url, 404)
        if isinstance(a, list):
            a = a.pop(0)
        if isinstance(a, Exception):
            raise a
        return response(url, *((a,) if isinstance(a, int) else a))


@pytest.fixture
def net(monkeypatch):
    """Fresh per-host state for http_get, and a way to plug in a FakeSite."""
    for name in ("_next", "_paused", "_pace_locks", "_robots", "_robot_locks", "_refused", "_told", "_fails", "_down"):
        monkeypatch.setattr(sources, name, {})

    def plug(answers):
        site = FakeSite(answers)
        monkeypatch.setattr(sources._local, "s", site, raising=False)
        return site
    return plug


def test_pace_spaces_requests_per_host(fake_clock, net):
    for _ in range(3):
        sources._pace("a.example", 0.25)
    sources._pace("b.example", 0.25)  # another host doesn't wait for a.example
    assert fake_clock["sleeps"] == [0.25, 0.25] and fake_clock["now"] == 1000.5
    fake_clock["now"] += 10  # idle: no wait
    sources._pace("a.example", 0.25)
    assert fake_clock["sleeps"] == [0.25, 0.25]


def test_pace_waits_for_a_pause_that_starts_meanwhile(fake_clock, net, monkeypatch):
    sources._pace("a.example", 0.25)
    sleep = time.sleep

    def another_thread_gets_429(s):
        sources._paused.setdefault("a.example", fake_clock["now"] + 10)
        sleep(s)

    monkeypatch.setattr(time, "sleep", another_thread_gets_429)
    sources._pace("a.example", 0.25)
    assert fake_clock["now"] == 1010.0  # waited out the pause, not just its own turn


def test_robots_txt_read_once_and_honoured(fake_clock, net, recwarn):
    robots = (b"User-agent: *\nDisallow: /static\nCrawl-delay: 2\n\n"
              b"User-agent: OtherBot\nDisallow: /\n")
    site = net({"https://conf.example/robots.txt": (200, robots), "https://conf.example/a": (200, b"A"),
                "https://conf.example/b": (200, b"B")})
    assert sources.http_get("https://conf.example/a").content == b"A"
    assert sources.http_get("https://conf.example/b").content == b"B"
    with pytest.raises(sources.Disallowed, match="conf.example's robots.txt asks programs not to read /static/data.json"):
        sources.http_get("https://conf.example/static/data.json")
    # robots.txt once, then its Crawl-delay (2 s) between pages; the disallowed URL is never asked for.
    assert site.asked == [(1000.0, "https://conf.example/robots.txt"), (1000.25, "https://conf.example/a"),
                          (1002.25, "https://conf.example/b")]
    assert issubclass(sources.Disallowed, requests.RequestException)  # callers handle it like any failed request
    assert [sources.fetch_details(f"https://conf.example/static/p{i}") for i in range(3)] == [("", [])] * 3
    told = [str(w.message) for w in recwarn if not issubclass(w.category, ResourceWarning)]
    assert len(told) == 1 and "robots.txt" in told[0]  # one warning, not one per page


@pytest.mark.parametrize("robots", [404, 500, (200, b"<html>Not here</html>"), requests.ConnectionError("down"),
                                    requests.Timeout("slow")])
def test_robots_txt_missing_or_unreadable_allows_all(fake_clock, net, robots):
    site = net({"https://conf.example/robots.txt": robots, "https://conf.example/a": (200, b"A"),
                "https://conf.example/b": (200, b"B")})
    assert sources.http_get("https://conf.example/a").content == b"A"
    assert sources.http_get("https://conf.example/b").content == b"B"
    assert [t for t, _ in site.asked] == [1000.0, 1000.25, 1000.5]  # the default pace


def test_robots_txt_once_across_threads(net, monkeypatch):
    monkeypatch.setattr(sources, "HOST_INTERVAL", 0.01)
    site = net({"https://conf.example/robots.txt": (200, b"User-agent: *\nDisallow: /static\n"),
                **{f"https://conf.example/p{i}": (200, b"x") for i in range(6)}})

    def get(url):
        sources._local.s = site  # the session is per thread
        sources.http_get(url)

    threads = [threading.Thread(target=get, args=(f"https://conf.example/p{i}",)) for i in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    urls = [u for _, u in site.asked]
    assert urls[0] == "https://conf.example/robots.txt" and urls.count("https://conf.example/robots.txt") == 1
    starts = sorted(t for t, _ in site.asked)
    assert len(starts) == 7 and all(b - a >= 0.009 for a, b in zip(starts, starts[1:]))  # shared by all threads


def test_apis_follow_their_terms_not_robots_txt(fake_clock, net):
    site = net({"https://export.arxiv.org/api/query?a": (200, b"1"), "https://export.arxiv.org/api/query?b": (200, b"2")})
    sources.http_get("https://export.arxiv.org/api/query?a")
    sources.http_get("https://export.arxiv.org/api/query?b")
    # export.arxiv.org's robots.txt disallows everything, but arXiv offers the API there: 3 s apart, as its terms ask.
    assert site.asked == [(1000.0, "https://export.arxiv.org/api/query?a"), (1003.0, "https://export.arxiv.org/api/query?b")]


@pytest.mark.parametrize("code", [429, 503])
def test_429_pauses_the_whole_host(fake_clock, net, code):
    site = net({"https://busy.example/a": [(code, b"", {"Retry-After": "20"}), (200, b"A")],
                "https://busy.example/b": (200, b"B"), "https://busy.example/c": (code, b"", {"Retry-After": "20"}),
                "https://calm.example/d": (200, b"D")})
    with pytest.raises(requests.HTTPError) as e:
        sources.http_get("https://busy.example/c", tries=1)  # a caller that retries by itself still sees the response
    assert e.value.response.status_code == code
    assert sources.http_get("https://calm.example/d").content == b"D"  # other hosts carry on
    assert sources.http_get("https://busy.example/b").content == b"B"  # waits out busy.example's pause
    assert sources.http_get("https://busy.example/a").content == b"A"  # retried after its own 429's pause
    pages = [(t, u) for t, u in site.asked if not u.endswith("robots.txt")]
    assert pages == [(1000.25, "https://busy.example/c"), (1000.5, "https://calm.example/d"), (1020.25, "https://busy.example/b"),
                     (1020.5, "https://busy.example/a"), (1040.5, "https://busy.example/a")]


def test_429_without_retry_after_backs_off(fake_clock, net):
    site = net({"https://busy.example/a": [429, 429, (200, b"A")]})
    assert sources.http_get("https://busy.example/a", wait=3).content == b"A"
    assert [t for t, u in site.asked if u.endswith("/a")] == [1000.25, 1003.25, 1009.25]  # 3 s, then 6 s


def test_long_retry_after_refuses_the_host(fake_clock, net):
    site = net({"https://busy.example/a": (429, b"", {"Retry-After": "3600"})})
    with pytest.raises(sources.Refused, match=r"busy.example asks clients to wait \(HTTP 429\), so it is left alone for "
                                              r"the next 10 minutes") as e:
        sources.http_get("https://busy.example/a")
    assert e.value.response.status_code == 429 and fake_clock["now"] < 1001  # no waiting an hour
    with pytest.raises(sources.Refused):  # nor asking again meanwhile
        sources.http_get("https://busy.example/b")
    assert len([u for _, u in site.asked if not u.endswith("robots.txt")]) == 1


def test_server_error_retries_only_that_request(fake_clock, net):
    site = net({"https://flaky.example/a": [500, (200, b"A")]})
    assert sources.http_get("https://flaky.example/a").content == b"A"
    assert sources._paused == {} and [t for t, u in site.asked if u.endswith("/a")] == [1000.25, 1003.25]


def test_retry_after_forms():
    assert sources._retry_after(response("u", 429, headers={"Retry-After": "7"}), 3) == 7
    assert sources._retry_after(response("u", 429), 3) == 3
    assert sources._retry_after(response("u", 429, headers={"Retry-After": "soon"}), 3) == 3
    soon = sources._retry_after(response("u", 429, headers={"Retry-After": formatdate(time.time() + 30, usegmt=True)}), 3)
    assert 28 <= soon <= 30


# ---------------------------------------------------------------- HTML in abstracts, blank pages

@pytest.mark.parametrize("raw, clean", [
    ("evolving a <i>complete</i> tree", "evolving a complete tree"),  # ICML 2013
    ("an estimation of this matrix <em>without any parametric modeling</em>. A consequence",
     "an estimation of this matrix without any parametric modeling. A consequence"),  # ICML 2017
    ("a novel Admeta (<b>A</b> <b>D</b>ouble exponential <b>M</b>oving averag<b>E</b>)",
     "a novel Admeta (A Double exponential Moving averagE)"),  # ICML 2023
    ("we propose LEN<sup>p</sup>, improving", "we propose LENp, improving"), ("H<sub>2</sub>O", "H2O"),
    ("<p>First.</p><p>Second.</p>", "First. Second."), ("line<br/>break<br />here", "line break here"),
    ('<em class="x">a</em>', "a"),
    # Not tags: math, comparisons, model tokens.
    (r"in the case $1<p\leq 2$ and when $2<p<\infty$", r"in the case $1<p\leq 2$ and when $2<p<\infty$"),
    (r"of width $r<r^*$, i.e. $P_T< \! \!<P_S$", r"of width $r<r^*$, i.e. $P_T< \! \!<P_S$"),
    ("if a<b and c>d, or $x<b$ and $b>a$", "if a<b and c>d, or $x<b$ and $b>a$"),
    ("removing tags (e.g., <think>...</think>) and <s>, <eos>, <SEG>, <P>",
     "removing tags (e.g., <think>...</think>) and <s>, <eos>, <SEG>, <P>"),
])
def test_strip_tags(raw, clean):
    assert sources.strip_tags(raw) == clean


def test_pmlr_abstract_html():
    bib = ("@InProceedings{k,\n  title = {A Title},\n  author = {Lee, Ann},\n  abstract = {We propose <em>X</em> for "
           "$1<p\\leq 2$ and $\\sigma&amp;lt;\\sigma_0$ with <b>B</b>oth.}\n}\n")
    (p,) = sources.parse_pmlr_bib(bib, 2017)
    assert p.abstract == r"We propose X for $1<p\leq 2$ and $\sigma<\sigma_0$ with Both."  # v70 escapes twice


def test_tidy_strips_tags_from_any_venue():
    p = Paper("EMNLP", 2022, "T", ["A B"], "a QA model answers <i>Yes</i> to <i>Is a sparrow a bird?</i> (<eos>)")
    sources.tidy([p], "EMNLP")
    assert p.abstract == "a QA model answers Yes to Is a sparrow a bird? (<eos>)"


def test_blank_pages_are_empty_documents(monkeypatch):
    for blank in ("", "  \n\t ", "<!-- nothing -->", "<?xml version='1.0'?>\n"):
        assert sources._doc(blank).xpath("//p") == []
    assert sources.parse_neurips("\n\n", "NeurIPS", 2024, "proceedings.neurips.cc") == []
    monkeypatch.setattr(sources, "_text", lambda url, missing_ok=False: "   \n")
    assert sources.fetch_details("https://proceedings.neurips.cc/x") == ("", [])


# ---------------------------------------------------------------- failed schedule requests

def test_failed_schedule_means_unknown_not_poster(monkeypatch, recwarn):
    monkeypatch.setattr(sources, "_listing", lambda v, y: [Paper(v, y, "Spot", ["X Y"]), Paper(v, y, "Plain", ["Z W"])])

    def text(url, missing_ok=False, ttl=600):
        if url.endswith("type=Oral"):
            raise requests.HTTPError("503 Server Error", response=response(url, 503))
        return card("1", "Spotlight", "Spot", "X Y")

    monkeypatch.setattr(sources, "_text", text)
    monkeypatch.setattr(sources, "_cached_text", text)
    # The orals are unknown, so nobody is labelled: not "poster" for an oral, nor for anyone else.
    assert [p.presentation for p in sources.fetch("NeurIPS", 2024)] == ["", ""]
    assert "no oral/spotlight information (HTTPError)" in str(recwarn.pop().message)


def test_failed_schedule_keeps_the_proceedings(monkeypatch, recwarn):
    year = date.today().year

    def down(venue, year):
        raise requests.ConnectionError("down")

    monkeypatch.setattr(sources, "schedule", down)
    monkeypatch.setattr(sources, "neurips", lambda y: [Paper("NeurIPS", y, "A", ["X Y"])])
    assert [p.title for p in sources._listing("NeurIPS", year)] == ["A"]
    assert "schedule unavailable (ConnectionError); using the proceedings (1 papers)" in str(recwarn.pop().message)
    monkeypatch.setattr(sources, "neurips", lambda y: [])
    with pytest.raises(requests.ConnectionError):  # nothing else to go on: the failure is reported, not "no papers"
        sources._listing("NeurIPS", year)


# ---------------------------------------------------------------- hosts that can't be reached

def no_route(proxy=False):
    """The error requests raises when a connection can't even start (DNS failure, refused, proxy down)."""
    from urllib3.exceptions import MaxRetryError, NewConnectionError
    err = MaxRetryError(None, "/x", NewConnectionError(None, "Failed to establish a new connection: [Errno 61] refused"))
    return requests.exceptions.ProxyError(err) if proxy else requests.ConnectionError(err)


def test_real_connection_failures_are_recognised():
    # Port 9 on this machine is closed: a refused connection and an unreachable proxy, without leaving the computer.
    for kw in ({}, {"proxies": {"https": "http://127.0.0.1:9"}}):
        try:
            requests.get("https://127.0.0.1:9/" if not kw else "https://example.invalid/", timeout=5, **kw)
        except requests.RequestException as e:
            assert sources._no_route(e), repr(e)
        else:
            pytest.skip("something is listening on port 9")
    assert not sources._no_route(requests.ConnectionError("('Connection aborted.', RemoteDisconnected())"))
    assert not sources._no_route(requests.ReadTimeout("read timed out"))
    assert sources._no_route(requests.exceptions.ConnectTimeout("connect timed out"))


def test_unreachable_api_fails_fast_then_is_left_alone(fake_clock, net):
    url = "https://api.openalex.org/works"
    site = net({url: [no_route()] * 5 + [(200, b"{}"), no_route(), no_route()]})
    with pytest.raises(sources.Unreachable, match=r"^can't reach api.openalex.org \(no network\?\)$") as e:
        sources.http_get(url)
    assert isinstance(e.value, requests.ConnectionError) and isinstance(e.value, OSError)  # the CLI's OSError catch
    assert len(site.asked) == 2 and fake_clock["sleeps"] == [sources.QUICK_RETRY]  # one quick retry, no back-off
    for _ in range(sources.DOWN_AFTER - 1):  # failing again: no more quick retries
        with pytest.raises(sources.Unreachable):
            sources.http_get(url)
    assert len(site.asked) == sources.DOWN_AFTER + 1
    for _ in range(50):  # down: refused at once, without asking
        with pytest.raises(sources.Unreachable, match="can't reach api.openalex.org"):
            sources.http_get(url)
    assert len(site.asked) == sources.DOWN_AFTER + 1 and fake_clock["now"] < 1002
    fake_clock["now"] += sources.DOWN_FOR  # later on it is tried again, once
    with pytest.raises(sources.Unreachable):
        sources.http_get(url)
    fake_clock["now"] += sources.DOWN_FOR
    assert sources.http_get(url).content == b"{}" and sources._fails == {} and sources._down == {}
    with pytest.raises(sources.Unreachable):  # reached since: a new failure gets its quick retry again
        sources.http_get(url)
    assert len(site.asked) == sources.DOWN_AFTER + 5


def test_proxy_and_connect_timeout(fake_clock, net):
    site = net({"https://api.openalex.org/a": no_route(proxy=True),
                "https://api.semanticscholar.org/b": [requests.exceptions.ConnectTimeout("timed out")] * 2})
    with pytest.raises(sources.Unreachable, match=r"can't reach api.openalex.org: the proxy isn't answering"):
        sources.http_get("https://api.openalex.org/a")
    with pytest.raises(sources.Unreachable):
        sources.http_get("https://api.semanticscholar.org/b")
    assert [u for _, u in site.asked].count("https://api.semanticscholar.org/b") == 1  # it already waited 15 s


def test_dropped_connections_still_back_off(fake_clock, net):
    site = net({"https://flaky.example/a": [requests.ConnectionError("Connection aborted."), (200, b"A")]})
    assert sources.http_get("https://flaky.example/a", wait=3).content == b"A"
    assert [t for t, u in site.asked if u.endswith("/a")] == [1000.25, 1003.25] and sources._fails == {}


def test_unreachable_site_pages_skipped_with_one_warning(fake_clock, net, recwarn):
    site = net({"https://conf.example/robots.txt": no_route()})
    got = [sources.fetch_details(f"https://conf.example/p{i}") for i in range(500)]
    assert got == [("", [])] * 500
    # Its robots.txt is asked for (once more a second later, the first time) until the host counts as down; no page is
    # asked for without it.
    assert [u for _, u in site.asked] == ["https://conf.example/robots.txt"] * (sources.DOWN_AFTER + 1)
    assert fake_clock["sleeps"].count(sources.QUICK_RETRY) == 1
    assert "conf.example" not in sources._robots  # read when it can be, not taken as "allow everything"
    told = [str(w.message) for w in recwarn if not issubclass(w.category, ResourceWarning)]  # not other tests' leftovers
    assert told == ["can't reach conf.example (no network?); its pages are skipped for now"]


# ---------------------------------------------------------------- abstracts: labels and LaTeX

@pytest.mark.parametrize("raw, clean", [
    ("Abstract: We study x.", "We study x."), ("Abstract. We study x.", "We study x."),
    ("ABSTRACT We study x.", "We study x."), ("Abstract — We study x.", "We study x."),
    ("Abstract Meaning Representation (AMR) is", "Abstract Meaning Representation (AMR) is"),  # the word, not a label
    ("Abstract reasoning matters.", "Abstract reasoning matters."), ("Abstract-level plans.", "Abstract-level plans."),
    (r"we propose \textbf{P}rompt-based \textbf{L}ogical \textbf{S}emantics", "we propose Prompt-based Logical Semantics"),
    (r"RemeMo (\underline{Re}lative Ti\underline{me} \underline{Mo}deling)", "RemeMo (Relative Time Modeling)"),
    (r"an \emph{internal} \textit{chain} of \texttt{ABEL} and \textbf{\textit{both}}",
     "an internal chain of ABEL and both"),
    (r"to {\em global optimality} via {\it decision states}", "to global optimality via decision states"),
    (r"we provide an algorithm \em Monte-Carlo UCB", "we provide an algorithm Monte-Carlo UCB"),  # PMLR lost the braces
    (r"the ``reasoning'' behind it", "the “reasoning” behind it"), ("``hyper-knowledge\". The", "“hyper-knowledge”. The"),
    (r"a\textemdash b, a \textemdash b, 1\textendash 2, x, \ldots, z", "a—b, a — b, 1–2, x, …, z"),
    (r"Code: \url{https://github.com/a/b}. 54.06\% faster, 3.3\\% more \& done", "Code: https://github.com/a/b. "
                                                                                  "54.06% faster, 3.3% more & done"),
    (r"as shown \citep{smith2020}. Next", "as shown. Next"),
    # Math stays as written, and so do commands that aren't text formatting.
    (r"for $x<y$ and $\textbf{v}$, $$\emph{e}$$, \(\emph{f}\), \alpha and \mathcal{O}(n)",
     r"for $x<y$ and $\textbf{v}$, $$\emph{e}$$, \(\emph{f}\), \alpha and \mathcal{O}(n)"),
    (r"\emph{$k$-median} clustering", "$k$-median clustering"),
    ("No codes here.\nKeep my lines.", "No codes here.\nKeep my lines."), ("``unpaired", "``unpaired"), ("", ""),
])
def test_clean_abstract_labels_and_latex(raw, clean):
    assert sources.clean_abstract(raw) == clean


def test_new_listings_get_clean_abstracts():
    xml = rb"""<collection id="2026.emnlp"><volume id="main"><meta><booktitle>EMNLP</booktitle></meta>
      <paper id="1"><title>T</title><abstract>We propose \textbf{C}lass-Conditional \textit{Sparse} ``vectors''.</abstract>
      </paper></volume></collection>"""
    papers = sources.parse_acl(xml, "EMNLP", 2026)
    sources.tidy(papers, "EMNLP")
    assert papers[0].abstract == "We propose Class-Conditional Sparse “vectors”."


@pytest.mark.parametrize("element, abstract", [
    ('<p id="abstract">Abstract: Text here.</p>', "Text here."),
    ('<div id="abstract"><h4>Abstract</h4>\n<p>Text here.</p></div>', "Text here."),
    ('<div id="abstract"><b>Abstract</b><p>Text here.</p></div>', "Text here."),  # heading run into the text
    ('<p id="abstract">Abstract Meaning Representation (AMR) is \\emph{neat}.</p>',
     "Abstract Meaning Representation (AMR) is neat."),
])
def test_paper_page_abstracts(monkeypatch, element, abstract):
    monkeypatch.setattr(sources, "_text", lambda url, missing_ok=False: f"<html><body>{element}</body></html>")
    assert sources.fetch_details("https://neurips.cc/virtual/2026/poster/1")[0] == abstract


# ---------------------------------------------------------------- EMNLP 2026 DOIs

def test_acl_2026_dois_kept_as_published():
    # Trimmed from the ACL Anthology's 2026.emnlp.xml: from 2026 its DOIs have no "v1/" (10.18653/2026.emnlp-main.1).
    xml = b"""<?xml version='1.0' encoding='UTF-8'?>
<collection id="2026.emnlp">
  <volume id="main" type="proceedings" ingest-date="2026-10-21">
    <meta>
      <booktitle>Proceedings of the 2026 Conference on Empirical Methods in Natural Language Processing</booktitle>
      <doi>10.18653/2026.emnlp-main</doi>
    </meta>
    <paper id="1">
      <title><fixed-case>D</fixed-case>eep<fixed-case>SEA</fixed-case>: A Multilingual Evaluation Benchmark for <fixed-case>S</fixed-case>outheast <fixed-case>A</fixed-case>sia</title>
      <author id="jiuzhou-han"><first>Jiuzhou</first><last>Han</last></author>
      <doi>10.18653/2026.emnlp-main.1</doi>
    </paper>
  </volume>
</collection>"""
    (p,) = sources.parse_acl(xml, "EMNLP", 2026)
    assert (p.title, p.doi, p.url) == ("DeepSEA: A Multilingual Evaluation Benchmark for Southeast Asia",
                                       "10.18653/2026.emnlp-main.1", "https://aclanthology.org/2026.emnlp-main.1/")


# ---------------------------------------------------------------- the conference site's own event lists

def menu(year, items):
    """A virtual-site page's menu (trimmed from neurips.cc and icml.cc): (path, label) links."""
    links = "".join(f'<li class="dropdown-item  pe-2" ><a class="nav-link p-1"  href="{path}">\n'
                    f'<span >\n {label}\n </span>\n</a></li>' for path, label in items)
    return f'<html><body><nav><ul class="dropdown-menu">{links}</ul></nav></body></html>'


def event_card(eid, kind, title, path="poster"):
    """A card on an event list page, trimmed from neurips.cc/virtual/2026/loc/sydney/events/spotlights-2026."""
    return (f'<div class="event-card touchup-date"\n id="event-{eid}"\n data-event-type="{kind}"\n'
            f' data-event-title="{title.lower()}"\n data-event-id="{eid}">\n'
            f'<div class="card-bookmark">\n</div>\n<span class="event-type-badge">{kind}</span>\n'
            f'<h3 class="event-title">\n <a href="/virtual/2026/{path}/{eid}">{title}</a>\n </h3>\n'
            f'<div class="event-speakers">\n Ann Lee ⋅ Bo Wu\n </div>\n'
            f'<div class="event-abstract"><div class="abstract-text" id="abstract-{eid}">Text</div></div></div>')


def event_page(*cards):
    return f'<div class="grid-displaycards" id="events-container">{"".join(cards)}</div>'


def test_parse_event_list():
    page = event_page(event_card("154572", "Poster", "The End Justifies the Mean"),
                      event_card("169436", "", "Spotlight Talk: Treating the Symptom", "workshop"),
                      event_card("9", "Oral", "An Oral &amp; More"))
    assert sources.parse_event_list(page) == ["The End Justifies the Mean", "An Oral & More"]  # talks left out
    assert sources.parse_event_list("") == []


NEURIPS_2026 = "https://neurips.cc/virtual/2026/"


def neurips_2026_site():
    """neurips.cc for 2026: a landing page for three cities, each with its own lists of spotlights and E&D papers."""
    city = menu(2026, [("/virtual/2026/loc/sydney/events/oral", "Orals"),
                       ("/virtual/2026/loc/sydney/events/spotlights-2026", "Spotlights"),
                       ("/virtual/2026/loc/sydney/events/evaluations-datasets-2026", "Evaluations &amp; Datasets"),
                       ("/virtual/2026/loc/sydney/events/position-papers-2026", "Position Papers")])
    landing = ('<a href="/virtual/2026/loc/sydney/index.html">Sydney</a><a href="/virtual/2026/loc/atlanta/index.html">'
               'Atlanta</a><a href="/virtual/2026/loc/paris/index.html">Paris</a>')
    return {
        NEURIPS_2026 + "index.html": landing, NEURIPS_2026 + "loc/sydney/index.html": city,
        NEURIPS_2026 + "loc/sydney/events/spotlights-2026": event_page(
            event_card("1", "Poster", "Spot A"), event_card("2", "Poster", "Talk"),
            event_card("3", "", "Spotlight Talk: Spot A", "workshop")),
        NEURIPS_2026 + "loc/atlanta/events/spotlights-2026": event_page(event_card("4", "Poster", "Spot B")),
        NEURIPS_2026 + "loc/paris/events/spotlights-2026": "",  # missing: nothing from there
        NEURIPS_2026 + "loc/sydney/events/evaluations-datasets-2026": event_page(
            event_card("5", "Poster", "Bench A"), event_card("6", "Oral", "Talk")),
        NEURIPS_2026 + "loc/atlanta/events/evaluations-datasets-2026": event_page(event_card("7", "Poster", "Bench B")),
        NEURIPS_2026 + "loc/paris/events/evaluations-datasets-2026": "",
        "https://neurips.cc/Conferences/2026/Schedule?type=Oral": card("8", "Oral", "Talk", "A B"),
        "https://neurips.cc/Conferences/2026/Schedule?type=Spotlight": "",
        "https://neurips.cc/Conferences/2026/Schedule?type=Poster": "".join(
            card(str(i), "Poster", t, "C D") for i, t in enumerate(["Talk", "Spot A", "Spot B", "Bench A", "Bench B",
                                                                    "Plain"], 10)),
    }


@pytest.fixture
def site(monkeypatch):
    """Serve pages from a dict (missing ones as 404s: ""), recording what was asked for."""
    monkeypatch.setattr(sources, "_menus", {})
    monkeypatch.setattr(sources, "_pages", {})
    asked = []

    def install(pages):
        def text(url, missing_ok=False, ttl=600):
            asked.append(url)
            return pages.get(url, "")
        monkeypatch.setattr(sources, "_text", text)
        monkeypatch.setattr(sources, "_cached_text", text)
        return asked
    return install


def test_spotlights_from_the_sites_lists(site):
    asked = site(neurips_2026_site())
    got = sources.presentations("NeurIPS", 2026)
    assert got == {"talk": "oral", "spota": "spotlight", "spotb": "spotlight", "bencha": "poster", "benchb": "poster",
                   "plain": "poster"}  # an oral on the spotlight list stays an oral; the talk's title isn't a paper's
    assert sorted(sources.event_lists("NeurIPS", 2026)) == sorted(
        [(label, f"{NEURIPS_2026}loc/{c}/events/{slug}") for label, slug in
         [("Orals", "oral"), ("Spotlights", "spotlights-2026"), ("Evaluations & Datasets", "evaluations-datasets-2026"),
          ("Position Papers", "position-papers-2026")] for c in ("sydney", "atlanta", "paris")])
    assert asked.count(NEURIPS_2026 + "index.html") == 1  # the menu is read once and remembered
    assert not any("evaluations" in u for u in asked)  # presentations() reads only the spotlight lists


def test_tracks_from_the_sites_lists(site, monkeypatch):
    site(neurips_2026_site())
    assert sources.list_tracks("NeurIPS", 2026) == {"bencha": "evaluations and datasets", "talk": "evaluations and datasets",
                                                    "benchb": "evaluations and datasets"}
    monkeypatch.setattr(sources, "neurips", lambda y: [])  # no proceedings yet: the schedule is the listing
    year = date.today().year
    pages = {k.replace("2026", str(year)): v.replace("2026", str(year)) for k, v in neurips_2026_site().items()}
    site(pages)
    papers = {p.title: p.track for p in sources._listing("NeurIPS", year)}
    assert papers == {"Talk": "evaluations and datasets", "Spot A": "main", "Spot B": "main",
                      "Bench A": "evaluations and datasets", "Bench B": "evaluations and datasets", "Plain": "main"}


def test_site_lists_not_read_when_the_schedule_marks_spotlights(site):
    asked = site({"https://icml.cc/Conferences/2025/Schedule?type=Poster": card("1", "Spotlight Poster", "Spot", "A B")
                  + card("2", "Poster", "Plain", "C D")})
    assert sources.presentations("ICML", 2025) == {"spot": "spotlight", "plain": "poster"}
    assert not any("/virtual/" in u for u in asked)


def test_single_city_site_and_no_lists(site):
    # icml.cc 2026 lists "Spotlight Posters" (no cities); iclr.cc 2025 and 2026 list no spotlights at all.
    icml = "https://icml.cc/virtual/2026/"
    site({icml + "index.html": menu(2026, [("/virtual/2026/events/oral", "Orals"),
                                           ("/virtual/2026/events/2026SpotlightPosters", "Spotlight Posters"),
                                           ("/virtual/2026/events/2026-position-papers", "Position Paper Posters")]),
          icml + "events/2026SpotlightPosters": event_page(event_card("1", "Poster", "Spot")),
          "https://icml.cc/Conferences/2026/Schedule?type=Oral": card("2", "Oral", "Talk", "A B"),
          "https://icml.cc/Conferences/2026/Schedule?type=Poster": card("3", "Poster", "Spot", "C D")
          + card("4", "Poster", "Talk", "A B") + card("5", "Poster", "Plain", "E F")})
    assert sources.presentations("ICML", 2026) == {"talk": "oral", "spot": "spotlight", "plain": "poster"}
    assert sources.list_tracks("ICML", 2026) == {}
    site({"https://iclr.cc/virtual/2025/index.html": menu(2025, [("/virtual/2025/events/oral", "Orals"),
                                                                 ("/virtual/2025/events/BlogTrack-2025", "Blog Track")]),
          "https://iclr.cc/Conferences/2025/Schedule?type=Oral": card("2", "Oral", "Talk", "A B"),
          "https://iclr.cc/Conferences/2025/Schedule?type=Poster": card("4", "Poster", "Talk", "A B")
          + card("5", "Poster", "Plain", "E F")})
    assert sources.presentations("ICLR", 2025) == {"talk": "oral", "plain": "poster"}


def test_a_blip_reading_robots_txt_is_retried_once(fake_clock, net):
    site = net({"https://conf.example/robots.txt": [no_route(), (200, b"User-agent: *\nDisallow: /static\n")],
                "https://conf.example/a": (200, b"A")})
    assert sources.http_get("https://conf.example/a").content == b"A"
    assert [u for _, u in site.asked] == ["https://conf.example/robots.txt"] * 2 + ["https://conf.example/a"]
    with pytest.raises(sources.Disallowed):  # read, not taken as "allow everything"
        sources.http_get("https://conf.example/static/x")
