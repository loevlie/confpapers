"""The `confpapers` command and the package-level Python API, offline: a small store, no network."""
import inspect
import json
import pkgutil
import re
import shlex
import subprocess
import sys
import xml.etree.ElementTree as ET

import pytest
import requests

import confpapers as cp
from confpapers import citations, cli, export, sources, web
from confpapers import store as store_mod
from confpapers.sources import Paper
from confpapers.store import Store

PAPERS = {
    ("ICLR", 2024): [
        Paper("ICLR", 2024, "Diffusion Models Beat GANs on Image Synthesis", ["Kaiming He", "Ross Girshick"],
              "We show diffusion models reach better sample quality than GANs. Code: https://github.com/a/b",
              url="https://iclr.cc/a", pdf="https://iclr.cc/a.pdf", presentation="oral", id="iclr24-diff"),
        Paper("ICLR", 2024, "Video Diffusion Without Labels", ["Ann Lee"], "Diffusion for video generation.",
              url="https://iclr.cc/v", pdf="https://openreview.net/pdf?id=v", presentation="poster", id="iclr24-vid"),
        Paper("ICLR", 2024, "Attention Sinks in Language Models", ["Bo Wu"], "Why attention sinks appear.",
              url="https://iclr.cc/s", presentation="spotlight", id="iclr24-sink"),
    ],
    ("NeurIPS", 2023): [
        Paper("NeurIPS", 2023, "A Benchmark for Diffusion Evaluation", ["Kaiming He"], "", track="datasets and benchmarks",
              url="https://neurips.cc/c", page="https://neurips.cc/c", id="nips23-db"),
        Paper("NeurIPS", 2023, "Chain-of-Thought Prompting Elicits Reasoning", ["Jason Wei"],
              "Chain-of-thought prompting improves reasoning.", url="https://neurips.cc/d", id="nips23-cot"),
    ],
    ("CVPR", 2024): [
        Paper("CVPR", 2024, "Image Diffusion for Segmentation", ["Cara Diaz"], "", url="https://openaccess.thecvf.com/e",
              pdf="https://openaccess.thecvf.com/e.pdf", page="https://openaccess.thecvf.com/e.html", id="cvpr24-seg"),
    ],
}
ALL = [p for ps in PAPERS.values() for p in ps]


@pytest.fixture
def store(tmp_path, monkeypatch):
    def fetch(venue, year):
        if (venue, year) not in PAPERS:
            raise requests.ConnectionError(f"no network in tests ({venue} {year})")
        return [Paper(**p.to_dict()) for p in PAPERS[venue, year]]

    monkeypatch.setattr(sources, "fetch", fetch)
    monkeypatch.setattr(sources, "fetch_details", lambda page: pytest.fail(f"unexpected request for {page}"))
    s = Store(tmp_path / "p.db")
    for venue, year in PAPERS:
        s.ensure([venue], [year])
    monkeypatch.setattr(cli, "Store", lambda: s)
    monkeypatch.setenv("NO_COLOR", "1")
    return s


def run(capsys, *args):
    cli.main(list(args))
    return capsys.readouterr()


def fails(capsys, *args) -> str:
    with pytest.raises(SystemExit) as e:
        cli.main(list(args))
    err = capsys.readouterr().err
    return f"{e.value.code if isinstance(e.value.code, str) else ''}{err}"


# ---------------------------------------------------------------- parser

def test_copied_lists_match_the_modules():
    assert cli.VENUES == sources.VENUES
    assert cli.FORMATS == list(export.FORMATS)
    assert cli.SORTS == list(store_mod.SORTS)
    assert set(cli.KINDS) == set(sources._RANK) - {""}


def test_startup_imports_only_the_standard_library():
    code = ("import sys, confpapers.cli as c; c.parser().format_help(); "
            "print(sorted(m for m in sys.modules if m.split('.')[0] in ('requests', 'lxml', 'confpapers')))")
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True).stdout
    assert out.strip() == "['confpapers', 'confpapers.cli']"


@pytest.mark.parametrize("argv, expect", [
    (["search", "diffusion", "-v", "iclr", "-y", "2024", "-P", "oral", "spotlight", "--sort", "year", "--compact"],
     {"query": ["diffusion"], "venue": ["iclr"], "presentation": ["oral", "spotlight"], "sort": "year", "style": "compact"}),
    (["search", "-a", "K. He", "--full", "--color", "never", "--citations", "-n", "5"],
     {"author": "K. He", "style": "full", "color": "never", "citations": True, "limit": 5}),
    (["cited-by", "LoRA", "-v", "iclr", "-y", "2024", "--max-requests", "7", "--local", "--sort", "year"],
     {"paper": ["LoRA"], "max_requests": 7, "local": True, "sort": "year", "style": "cards"}),
    (["references", "2106.09685", "-q", "rank", "-o", "r.bib"], {"query": "rank", "output": "r.bib", "max_requests": 100}),
    (["similar", "my", "abstract", "-t", "main", "-n", "3"], {"paper": ["my", "abstract"], "track": ["main"], "limit": 3}),
    (["trend", "diffusion", "--title", "-P", "oral", "-o", "t.csv"], {"title": True, "presentation": ["oral"]}),
    (["pdf", "x", "-d", "out", "--no-arxiv"], {"dir": "out", "no_arxiv": True, "sort": "relevance"}),
    (["abstracts", "-v", "cvpr", "-y", "2024", "-n", "10"], {"limit": 10}),
    (["sync", "icml", "neurips", "2020-2024", "--refresh"], {"venues": ["icml", "neurips"], "years": "2020-2024"}),
    (["serve", "-p", "9000", "--no-browser"], {"port": 9000, "no_browser": True, "host": "127.0.0.1"}),
    (["status"], {"cmd": "status"}),
])
def test_every_command_parses(argv, expect):
    a = cli.parser().parse_args(argv)
    assert {k: getattr(a, k) for k in expect} == expect


@pytest.mark.parametrize("arg", ["-video", "-graph", "-vision", "-vit", "-GANs", "-3D", '-"text to video"',
                                 "-two words", "-=agentic", "-=agentic*", "-attention", "-adversarial", "-Poster",
                                 "-portal", "-format", "-nets", "-years", "-tmain"])
def test_dash_words_are_exclusions(arg):
    assert cli._excluded(arg)


@pytest.mark.parametrize("arg", ["-vICML", "-viclr", "-vall", "-vALL", "-vNIPS", "-vemnlp-findings", "-vicml,neurips",
                                 "-y2024", "-y2020-2023", "-y2019,2022-2024", "-n50", "-Poral", "-Pspotlight",
                                 "-Pposter", "-fjson", "-fbibtex", "-aKaiming", "-aKaiming He", "-v", "--venue", "-n",
                                 "-ab", "-oout.bib"])
def test_attached_values_stay_options(arg):
    assert not cli._excluded(arg)


def test_attached_venue_keys_match_sources():
    assert cli._VENUE_KEYS == {re.sub("[^A-Z]", "", v.upper()) for v in [*sources.VENUES, *sources._ALIASES]} | {"ALL"}


def test_help_examples_parse():
    examples = [shlex.split(line.strip().split("  ")[0])[1:] for line in
                (cli.EXAMPLES + "\n" + cli.QUERY_NOTES).splitlines() if line.startswith("  confpapers ")]
    assert len(examples) == 8
    for argv in examples:
        cli.parser().parse_args(argv)
    assert "=agentic" in cli.QUERY and "-=agentic" in cli.QUERY and "-aKaiming" in cli.QUERY_NOTES


def test_every_subcommand_help(capsys):
    for cmd in ["search", "cited-by", "references", "similar", "trend", "abstracts", "pdf", "sync", "status", "serve"]:
        with pytest.raises(SystemExit) as e:
            cli.main([cmd, "-h"])
        assert e.value.code == 0
    out = capsys.readouterr().out
    assert "older version" not in out and "Brave" in out and "--exclude WORD" in out


def test_parser_rejects_bad_choices(capsys):
    for argv in (["search", "-P", "keynote"], ["search", "--compact", "--full"], ["search", "--sort", "cites"],
                 ["cited-by", "x", "--sort", "title"], ["serve", "-p", "http"]):
        with pytest.raises(SystemExit) as e:
            cli.parser().parse_args(argv)
        assert e.value.code == 2
    capsys.readouterr()


# ---------------------------------------------------------------- search

def test_search_cards(store, capsys):
    out, err = run(capsys, "search", "GANs", "-v", "iclr", "-y", "2024")
    assert out.startswith("1. [ICLR 2024, oral] Diffusion Models Beat GANs on Image Synthesis\n")
    assert "Kaiming He, Ross Girshick" in out and "https://iclr.cc/a" in out and "Code: https://github.com/a/b" in out
    assert "1 paper\n" in err and "\x1b" not in out


def test_search_styles(store, capsys):
    out, _ = run(capsys, "search", "diffusion", "--compact")
    assert len(out.splitlines()) == 4 and out.splitlines()[0].startswith("1. [")
    out, _ = run(capsys, "search", "GANs", "-v", "iclr", "-y", "2024", "--full")
    assert "Cite key" in out and "PDF" in out and "https://iclr.cc/a.pdf" in out
    out, _ = run(capsys, "search", "diffusion", "-n", "1", "--color", "always")
    assert "\x1b[" in out  # --color always beats NO_COLOR


def test_search_counts_and_spread(store, capsys):
    _, err = run(capsys, "search", "diffusion", "-n", "2")
    assert "showing 2 of 4 (-n for more" in err
    assert "by venue: NeurIPS 2023 (1), ICLR 2024 (2), CVPR 2024 (1)" in err
    assert "note: 2 of 6 papers have no abstract stored yet" in err  # the titles-only caveat
    _, err = run(capsys, "search", "diffusion", "--title", "-n", "2")
    assert "note:" not in err


def test_search_sort_presentation_author_exclude(store, capsys):
    def titles(*args):
        return [line.split("] ", 1)[1].split(" — ")[0] for line in run(capsys, "search", *args, "--compact").out.splitlines()]

    assert titles("-v", "iclr", "--sort", "title") == ["Attention Sinks in Language Models",
                                                       "Diffusion Models Beat GANs on Image Synthesis",
                                                       "Video Diffusion Without Labels"]
    assert titles("diffusion", "--sort", "oldest")[0] == "A Benchmark for Diffusion Evaluation"
    assert titles("-P", "oral", "spotlight", "--sort", "title") == ["Attention Sinks in Language Models",
                                                                    "Diffusion Models Beat GANs on Image Synthesis"]
    assert titles("diffusion", "-P", "poster") == ["Video Diffusion Without Labels"]
    assert titles("-a", "K. He", "--sort", "oldest") == ["A Benchmark for Diffusion Evaluation",
                                                         "Diffusion Models Beat GANs on Image Synthesis"]
    assert titles("diffusion", "-video", "-image", "--sort", "title") == ["A Benchmark for Diffusion Evaluation"]


def test_presentation_note_when_nothing_is_known(store, capsys):
    _, err = run(capsys, "search", "-v", "neurips", "-P", "oral")
    assert "no oral/spotlight information is stored" in err and "--refresh" in err
    assert "older version" not in err and "before confpapers" not in err


def test_attached_options_and_exclusions_end_to_end(store, capsys):
    def titles(*args):
        return [line.split("] ", 1)[1].split(" — ")[0] for line in run(capsys, "search", *args, "--compact").out.splitlines()]

    # The review's case: these were read as excluded words, so every venue matched.
    assert titles("diffusion", "-vICLR", "-y2024", "--sort", "title") == [
        "Diffusion Models Beat GANs on Image Synthesis", "Video Diffusion Without Labels"]
    assert titles("-viclr", "-Poral") == ["Diffusion Models Beat GANs on Image Synthesis"]
    assert titles("-aKaiming He", "--sort", "oldest", "-n1") == ["A Benchmark for Diffusion Evaluation"]
    assert len(json.loads(run(capsys, "search", "-vall", "-y2023", "-fjson").out)) == 2
    # ... and words still exclude.
    assert titles("-viclr", "-attention", "--sort", "title") == ["Diffusion Models Beat GANs on Image Synthesis",
                                                                 "Video Diffusion Without Labels"]
    assert titles("diffusion", "-video", "-graph", "-Poster", "-y2024", "--sort", "title") == [
        "Diffusion Models Beat GANs on Image Synthesis", "Image Diffusion for Segmentation"]
    assert titles("diffusion", "-=video", "-y2024", "--sort", "title") == [
        "Diffusion Models Beat GANs on Image Synthesis", "Image Diffusion for Segmentation"]


def test_exclude_option(store, capsys):
    def titles(*args):
        return [line.split("] ", 1)[1].split(" — ")[0] for line in run(capsys, *args, "--compact").out.splitlines()]

    assert titles("search", "diffusion", "--exclude", "video", "--exclude", "image", "--sort", "title") == [
        "A Benchmark for Diffusion Evaluation"]
    assert "Video Diffusion Without Labels" not in titles("search", "diffusion", "--exclude", "without labels")
    assert titles("search", "--exclude", "=gans", "-v", "iclr", "--sort", "title") == [
        "Attention Sinks in Language Models", "Video Diffusion Without Labels"]
    assert len(titles("search", "diffusion", "--exclude", " ")) == 4  # nothing to exclude
    assert cli.parser().parse_args(["trend", "x", "--exclude", "y"]).exclude == ["y"]


@pytest.mark.parametrize("ext, check", [
    (".html", lambda t: t.lower().startswith("<!doctype html>") and "<mark>Diffusion</mark>" in t),
    (".md", lambda t: "1. **[Diffusion Models Beat GANs" in t or "Diffusion Models Beat GANs" in t),
    (".bib", lambda t: t.count("@inproceedings{") == 3 and "booktitle" in t),
    (".ris", lambda t: t.count("TY  - CPAPER") == 3),
    (".csv", lambda t: t.splitlines()[0].startswith("venue,year,track,title") and "presentation" in t.splitlines()[0]),
    (".json", lambda t: {p["id"] for p in json.loads(t)} == {"iclr24-diff", "iclr24-vid", "cvpr24-seg"}),
    (".jsonl", lambda t: len(t.splitlines()) == 3),
    (".txt", lambda t: "[ICLR 2024, oral] Diffusion Models Beat GANs" in t and "\x1b" not in t),
])
def test_search_exports_every_format(store, capsys, tmp_path, ext, check):
    path = tmp_path / f"out{ext}"
    _, err = run(capsys, "search", "diffusion", "-y", "2024", "-o", str(path))
    assert check(path.read_text(encoding="utf-8")) and f"wrote 3 papers to {path}" in err


def test_search_format_to_stdout_and_bad_extension(store, capsys, tmp_path):
    out, _ = run(capsys, "search", "diffusion", "-f", "json")
    assert len(json.loads(out)) == 4  # every match, not a page
    out, _ = run(capsys, "search", "diffusion", "-f", "bibtex", "-n", "1")
    assert out.count("@") == 1
    assert "can't tell the format" in fails(capsys, "search", "x", "-o", str(tmp_path / "x.docx"))


def test_errors(store, capsys, tmp_path, monkeypatch):
    assert "error: unknown venue 'nope'" in fails(capsys, "search", "-v", "nope")
    assert "error: can't read year '20x4'" in fails(capsys, "search", "-v", "iclr", "-y", "20x4")
    assert "argument -n/--limit: must be 0 or more" in fails(capsys, "search", "-n", "-1")
    assert "must be 0 or more" in fails(capsys, "similar", "x", "-n", "-1")
    assert "check the query syntax" not in fails(capsys, "trend")  # no topic
    monkeypatch.setattr(cli, "Store", lambda: Store(tmp_path / "empty.db"))
    assert "Nothing downloaded yet" in fails(capsys, "search", "diffusion")


def test_failed_download_still_searches_the_rest(store, capsys):
    _, err = run(capsys, "search", "diffusion", "-v", "iclr", "icml", "-y", "2024")
    assert "failed: ICML 2024" in err and "2 papers" in err
    assert "failed: ICML 2025" in fails(capsys, "search", "diffusion", "-v", "icml", "-y", "2025")


def test_search_citations(store, capsys, monkeypatch):
    seen = []

    def counts(st, papers, refresh=False, log=None):
        seen.extend(p.id for p in papers)
        for p in papers:
            p.citations = 7

    monkeypatch.setattr(citations, "citation_counts", counts)
    out, _ = run(capsys, "search", "-v", "iclr", "--sort", "title", "-n", "2", "--citations")
    assert seen == ["iclr24-sink", "iclr24-diff"] and out.count("7 citations") == 2  # only the papers shown
    monkeypatch.setattr(cli, "MAX_COUNTS", 3)
    assert "at most 3" in fails(capsys, "search", "diffusion", "--citations", "-f", "json")


# ---------------------------------------------------------------- cited-by, references

def _work(wid, title, year=2024, cites=0, venue=""):
    return {"id": f"https://openalex.org/{wid}", "display_name": title, "publication_year": year,
            "cited_by_count": cites, "primary_location": {"source": {"display_name": venue}}}


def _fake(fn, result, calls):
    sig = inspect.signature(fn)

    def fake(*args, **kwargs):
        calls.append(sig.bind(*args, **kwargs).arguments)  # fails if the CLI calls it wrongly
        return result
    return fake


def test_cited_by_and_references(store, capsys, monkeypatch, tmp_path):
    calls = []
    target = [_work("W1", "LoRA", 2022, 44000, "ICLR"), _work("W2", "LoRA (preprint)", 2021, 900)]
    citing = [Paper("ICLR", 2024, "Diffusion Models Beat GANs on Image Synthesis", ["Kaiming He"], citations=12),
              Paper("Nature", 2023, "A Journal Paper", ["Al Bo"], url="https://doi.org/10.1/x", source="openalex",
                    citations=3)]
    monkeypatch.setattr(citations, "cited_by", _fake(citations.cited_by, (target, citing, 8322, 8322), calls))
    monkeypatch.setattr(citations, "references", _fake(citations.references, (target, citing[:1], 60, 58), calls))
    out, err = run(capsys, "cited-by", "LoRA:", "Low-Rank", "-v", "iclr", "-y", "2024", "--max-requests", "5")
    assert calls[-1]["target"] == "LoRA: Low-Rank" and calls[-1]["venues"] == ["ICLR"] and calls[-1]["max_requests"] == 5
    assert "paper: LoRA (2022, ICLR, 44,000 citations) [W1]" in err and "citations are combined" in err
    assert "8,322 citing works from 2023-2024 in OpenAlex" in err
    assert "showing 2 of 2 citing papers in your filters" in err
    assert "1. [ICLR 2024] Diffusion Models Beat GANs" in out and "12 citations" in out and "[Nature 2023]" in out
    out, err = run(capsys, "references", "W1", "--compact")
    assert calls[-1]["max_requests"] == 100 and "60 references in OpenAlex; 58 of them have records" in err
    assert len(out.splitlines()) == 1 and "showing 1 of 1 references" in err
    _, err = run(capsys, "references", "W1", "-o", str(tmp_path / "refs.ris"))
    assert (tmp_path / "refs.ris").read_text(encoding="utf-8").startswith("TY  - CPAPER") and "wrote 1 papers" in err


def test_citation_errors(store, capsys, monkeypatch):
    def ambiguous(*a, **k):
        raise citations.Ambiguous("no paper titled 'lora'", [_work("W1", "LoRA", 2022, 44000, "ICLR")])

    monkeypatch.setattr(citations, "cited_by", ambiguous)
    err = fails(capsys, "cited-by", "lora")
    assert "error: no paper titled 'lora'" in err and "  LoRA (2022, ICLR, 44,000 citations) [W1]" in err

    def over(*a, **k):
        raise citations.OverBudget("8,322 citing works: fetching them takes 41 more OpenAlex requests, above the "
                                   "limit of 5. Narrow the years, or raise the limit (--max-requests 41).")
    monkeypatch.setattr(citations, "cited_by", over)
    assert "error: 8,322 citing works" in fails(capsys, "cited-by", "W1", "--max-requests", "5")


def test_max_requests_reaches_openalex_paging(store, capsys, monkeypatch):
    """End to end through citations, with OpenAlex faked: the limit is enforced before the pages are fetched."""
    pages = []

    def get(path, **params):
        if path.startswith("works/"):
            return _work("W1", "LoRA", 2022, 44000, "ICLR")
        if params["filter"].startswith("title.search:"):
            return {"results": [_work("W1", "LoRA", 2022, 44000, "ICLR")]}
        pages.append(params.get("page"))
        return {"results": [_work("W10", "Diffusion Models Beat GANs on Image Synthesis", 2024, 5)],
                "meta": {"count": 1000}}

    monkeypatch.setattr(citations, "_get", get)
    monkeypatch.delenv("OPENALEX_API_KEY", raising=False)
    err = fails(capsys, "cited-by", "W1", "--max-requests", "2")
    assert "error: 1,000 citing works: fetching them takes 4 more OpenAlex requests, above the limit of 2" in err
    assert pages == [1]


# ---------------------------------------------------------------- similar, trend

def test_similar(store, capsys):
    out, err = run(capsys, "similar", "Diffusion Models Beat GANs on Image Synthesis", "--compact")
    assert "papers like: [ICLR 2024] Diffusion Models Beat GANs on Image Synthesis" in err
    assert "Diffusion Models Beat GANs" not in out and "Video Diffusion Without Labels" in out
    out, err = run(capsys, "similar", "chain-of-thought", "prompting", "and", "reasoning", "-n", "1", "--compact")
    assert "matched to the text itself" in err and "Chain-of-Thought Prompting" in out and "1 similar paper" in err


def test_similar_reads_a_missing_abstract_first(store, capsys, monkeypatch):
    pages = []

    def details(page):
        pages.append(page)
        return "We benchmark image diffusion evaluation for segmentation.", []

    monkeypatch.setattr(sources, "fetch_details", details)
    out, err = run(capsys, "similar", "A Benchmark for Diffusion Evaluation", "--compact")
    assert pages == ["https://neurips.cc/c"] and "reading its abstract first" in err
    assert out.splitlines()[0].endswith("— Cara Diaz  https://openaccess.thecvf.com/e") or "Segmentation" in out
    run(capsys, "similar", "A Benchmark for Diffusion Evaluation")
    assert pages == ["https://neurips.cc/c"]  # stored now: no second request


def test_trend(store, capsys, tmp_path):
    out, err = run(capsys, "trend", "diffusion")
    lines = out.splitlines()
    assert lines[0].split() == ["year", "NeurIPS", "ICLR", "CVPR", "all"]
    assert lines[1].split()[:3] == ["2023", "1", "50.0%"] and "2 66.7%" in lines[2]
    assert "only their titles were matched" in err and "--title" in err
    run(capsys, "trend", "diffusion", "-P", "oral", "-o", str(tmp_path / "t.csv"))
    assert (tmp_path / "t.csv").read_text(encoding="utf-8").splitlines()[1] == "ICLR,2024,1,1,1.0000"
    out, _ = run(capsys, "trend", "-a", "Kaiming He", "-f", "csv")
    assert out.splitlines()[0] == "venue,year,papers,total,share"


# ---------------------------------------------------------------- pdf, abstracts, sync, status, serve

class Clock:
    def __init__(self):
        self.now, self.sleeps = 1000.0, []

    def sleep(self, s):
        self.sleeps.append(s)
        self.now += s

    def monotonic(self):
        return self.now

    def time(self):
        return self.now


def test_pdf_official_then_arxiv(store, capsys, monkeypatch, tmp_path):
    got, asked, clock = [], [], Clock()
    monkeypatch.setattr(cli, "time", clock)

    def http_get(url, **kw):
        got.append((url, clock.now))
        if "thecvf" in url:
            raise sources.Refused("openaccess.thecvf.com is refusing requests (HTTP 403 Forbidden)")
        return type("R", (), {"content": b"%PDF-1.5 " + url.encode()})

    def arxiv_pdfs(papers):
        asked.extend(p.id for p in papers)
        return [f"https://arxiv.org/pdf/{i}" for i, _ in enumerate(papers)]

    monkeypatch.setattr(sources, "http_get", http_get)
    monkeypatch.setattr(sources, "arxiv_pdfs", arxiv_pdfs)
    _, err = run(capsys, "pdf", "diffusion", "-y", "2024", "-d", str(tmp_path / "pdfs"))
    assert sorted(asked) == ["cvpr24-seg", "iclr24-vid"]  # OpenReview, and a site that refused
    arxiv = [t for u, t in got if "arxiv.org" in u]
    assert len(arxiv) == 2 and arxiv[1] - arxiv[0] >= cli.ARXIV_DELAY
    assert sorted(f.name for f in (tmp_path / "pdfs").iterdir()) == [
        "CVPR2024_Image_Diffusion_for_Segmentation_arXiv.pdf", "ICLR2024_Diffusion_Models_Beat_GANs_on_Image_Synthesis.pdf",
        "ICLR2024_Video_Diffusion_Without_Labels_arXiv.pdf"]
    assert err.count("refusing requests") == 1 and "(arXiv version; may differ from the camera-ready)" in err
    assert "3 of 3 PDFs" in err
    got.clear()
    _, err = run(capsys, "pdf", "diffusion", "-y", "2024", "-d", str(tmp_path / "pdfs"))
    assert got == [] and "3 of 3 PDFs" in err  # already there


def test_pdf_without_arxiv(store, capsys, monkeypatch, tmp_path):
    monkeypatch.setattr(cli, "time", Clock())
    monkeypatch.setattr(sources, "http_get", lambda url, **kw: type("R", (), {"content": b"<html>"}))
    monkeypatch.setattr(sources, "arxiv_pdfs", lambda papers: pytest.fail("asked arXiv"))
    _, err = run(capsys, "pdf", "-v", "iclr", "-d", str(tmp_path), "--no-arxiv", "-n", "2", "--sort", "title")
    assert "0 of 2 PDFs" in err and "open these in a browser:" in err and "https://iclr.cc/a.pdf" in err


def test_bare_pdf_is_refused(store, capsys, monkeypatch, tmp_path):
    monkeypatch.setattr(sources, "http_get", lambda url, **kw: pytest.fail(f"downloaded {url}"))
    for args in ([], [""], ["-t", "main"], ["-P", "oral"], ["--sort", "title"]):
        assert "name a query, an author, a venue or a year" in fails(capsys, "pdf", *args, "-d", str(tmp_path / "x"))
    assert not (tmp_path / "x").exists()


# ---------------------------------------------------------------- text from third parties, unwritable paths

EVIL = "Evil \x1b[2J Diffusion \u202e Title"


def _raw(text: str) -> bool:
    return "\x1b[2J" in text or "\u202e" in text


def test_third_party_text_cannot_drive_the_terminal(store, capsys, monkeypatch, tmp_path):
    """A title (or OpenAlex record, or server message) carrying escape sequences is printed without them."""
    monkeypatch.setattr(sources, "fetch", lambda v, y: [Paper(
        "ICML", 2024, EVIL, ["Ann \x1b[31mLee"], "Diffusion \x1b[2J abstract, code https://github.com/a/b\x1b[2J.",
        url="https://icml.cc/x\x1b[2J", pdf="https://icml.cc/x.pdf\u202e", id="evil")])
    store.ensure(["ICML"], [2024])
    runs = [["search", "evil"], ["search", "evil", "--compact"], ["search", "evil", "--full", "--color", "always"],
            ["similar", EVIL], *(["search", "evil", "-f", f] for f in cli.FORMATS)]
    for args in runs:
        out, err = run(capsys, *args)
        assert "Evil" in out + err and not _raw(out + err), args
    for ext in (".html", ".md", ".bib", ".ris", ".csv", ".json", ".jsonl", ".txt"):
        run(capsys, "search", "evil", "-o", str(tmp_path / f"x{ext}"))
        assert not _raw((tmp_path / f"x{ext}").read_text(encoding="utf-8")), ext

    # pdf: the list of papers to open in a browser
    monkeypatch.setattr(cli, "time", Clock())
    monkeypatch.setattr(sources, "http_get", lambda url, **kw: type("R", (), {"content": b"<html>"}))
    _, err = run(capsys, "pdf", "evil", "-d", str(tmp_path / "pdfs"), "--no-arxiv")
    assert "open these in a browser:" in err and "Evil" in err and not _raw(err)

    # cited-by: OpenAlex titles and venue names
    target = [_work("W1", EVIL, 2022, 5, "ICLR \x1b[2J"), _work("W2", EVIL + " (preprint)")]
    monkeypatch.setattr(citations, "cited_by", lambda *a, **k: (target, store.search("evil"), 1, 1))
    out, err = run(capsys, "cited-by", "W1")
    assert "paper: Evil" in err and "also lists it as Evil" in err and not _raw(out + err)

    def ambiguous(*a, **k):
        raise citations.Ambiguous(f"no paper titled {EVIL!s}", target)
    monkeypatch.setattr(citations, "cited_by", ambiguous)
    err = fails(capsys, "cited-by", "evil")
    assert err.count("Evil") == 3 and not _raw(err)

    # error messages and logs that quote a server
    def refused(*a, **k):
        raise requests.HTTPError(f"403 {EVIL} for url: https://api.openalex.org/works")
    monkeypatch.setattr(citations, "cited_by", refused)
    err = fails(capsys, "cited-by", "W1")
    assert err.startswith("error: 403 Evil") and not _raw(err)
    monkeypatch.setattr(sources, "fetch", lambda v, y: (_ for _ in ()).throw(requests.ConnectionError(EVIL)))
    err = fails(capsys, "search", "x", "-v", "icml", "-y", "2025")
    assert "failed: ICML 2025: Evil" in err and not _raw(err)


def test_unwritable_paths_are_one_line_errors(store, capsys, tmp_path):
    missing = tmp_path / "missing"
    (tmp_path / "file").write_text("")
    (tmp_path / "folder.bib").mkdir()
    for args in (["search", "diffusion", "-o", str(missing / "x.bib")],
                 ["search", "diffusion", "-o", str(tmp_path / "folder.bib")],
                 ["trend", "diffusion", "-o", str(missing / "t.csv")],
                 ["trend", "diffusion", "--plot", str(missing / "t.svg")],
                 ["pdf", "diffusion", "-d", str(tmp_path / "file" / "sub")]):
        with pytest.raises(SystemExit) as e:
            cli.main(args)
        assert isinstance(e.value.code, str) and e.value.code.startswith("error: "), args  # exit status 1
        assert str(tmp_path) in e.value.code and "Errno" not in e.value.code
    capsys.readouterr()
    assert not missing.exists()


def test_abstracts(store, capsys, monkeypatch):
    monkeypatch.setattr(sources, "fetch_details", lambda page: ("An abstract.", ["Someone"]))
    assert "name a venue, a query or an author" in fails(capsys, "abstracts")
    _, err = run(capsys, "abstracts", "-v", "neurips", "cvpr")
    assert "fetching 2 paper pages" in err and "got 2" in err
    assert store.missing_abstracts() == (0, 6)


def test_sync(store, capsys):
    assert "already stored: ICLR 2024 (3 papers) (--refresh" in run(capsys, "sync", "iclr", "2024").err
    _, err = run(capsys, "sync", "iclr", "2024", "--refresh")
    assert "ICLR 2024: 3 papers" in err and "already" not in err
    err = fails(capsys, "sync", "icml", "iclr", "2024")
    assert "failed: ICML 2024" in err and "already stored: ICLR 2024" in err


def test_status(store, capsys):
    out, _ = run(capsys, "status")
    assert "oral/spot" in out.splitlines()[0]
    assert any(line.startswith("ICLR") and "2024" in line and "1/1" in line for line in out.splitlines())
    assert "6 papers in" in out


def test_serve(store, capsys, monkeypatch):
    calls = []
    monkeypatch.setattr(web, "serve", lambda *a, **k: calls.append((a, k)))
    run(capsys, "serve", "-p", "9001", "--no-browser")
    assert calls == [(("127.0.0.1", 9001, store), {"open_browser": False})]

    def busy(*a, **k):
        raise OSError(48, "port 9001 is already in use (is confpapers serve already running?); choose another port")
    monkeypatch.setattr(web, "serve", busy)
    assert "error: port 9001 is already in use" in fails(capsys, "serve", "-p", "9001")


# ---------------------------------------------------------------- Python API

def test_api(store, monkeypatch):
    ps = cp.papers("ICLR", 2024, "diffusion", store=store)  # positional query
    assert isinstance(ps, cp.Results) and ps.query == "diffusion" and len(ps) == 2
    assert [p.id for p in cp.papers(query="diffusion", presentation="oral", store=store)] == ["iclr24-diff"]
    assert next(p.id for p in cp.papers("ICLR", sort="title", store=store)) == "iclr24-sink"
    assert "Results: 2 papers; ICLR 2024 (2)" in repr(ps) and "<table" in ps._repr_html_()
    assert ("PDF", "https://openreview.net/pdf?id=v") in cp.paper_links(cp.papers(query="video", store=store)[0])
    sim = cp.similar("Diffusion Models Beat GANs on Image Synthesis", store=store, fetch=False)
    assert isinstance(sim, cp.Results) and "iclr24-diff" not in [p.id for p in sim]
    assert ("ICLR", 2024, 2, 3) in cp.trend("diffusion", store=store)
    calls = []
    monkeypatch.setattr(citations, "cited_by", _fake(citations.cited_by, ([{}], ALL[:2], 2, 2), calls))
    monkeypatch.setattr(citations, "references", _fake(citations.references, ([{}], ALL[:1], 1, 1), calls))
    cites = cp.cited_by("W1", venues="ICLR", years=2024, max_requests=None, store=store)
    assert isinstance(cites, cp.Results) and len(cites) == 2 and calls[-1]["max_requests"] is None
    assert len(cp.references("W1", store=store)) == 1 and calls[-1]["max_requests"] == 100
    monkeypatch.setattr(citations, "_count", lambda p: 42)
    assert [p.citations for p in cp.citation_counts(cp.papers("ICLR", store=store)[:1], store=store)] == [42]
    assert issubclass(cp.OverBudget, ValueError) and cp.VENUES == sources.VENUES and cp.Store is Store
    with pytest.raises(AttributeError):
        cp.nothing_here  # noqa: B018


def test_every_module_is_an_attribute():
    names = {m.name for m in pkgutil.iter_modules(cp.__path__) if not m.name.startswith("_")}
    assert names == cp._SUBMODULES
    for name in names:
        assert getattr(cp, name).__name__ == f"confpapers.{name}"
    assert callable(cp.plot.save_trend)


def test_all_venues_in_the_api(store, monkeypatch):
    asked = set()

    def fetch(venue, year):  # nothing else exists offline; a skipped venue-year is fine
        asked.add(venue)
        raise sources.NotAvailable(f"no {venue} {year} in tests")

    monkeypatch.setattr(sources, "fetch", fetch)
    assert len(cp.papers("all", query="diffusion", store=store)) == 4
    assert len(cp.papers(["ALL"], 2024, store=store)) == 4 and asked == set(sources.VENUES) - {"ICLR", "CVPR", "ICCV"}
    assert cp.trend("diffusion", venues="All", store=store) == cp.trend("diffusion", store=store)
    assert [p.id for p in cp.similar("Diffusion Models Beat GANs on Image Synthesis", venues="all", store=store,
                                     fetch=False)] == [p.id for p in cp.similar(
                                         "Diffusion Models Beat GANs on Image Synthesis", store=store, fetch=False)]
    calls = []
    monkeypatch.setattr(citations, "cited_by", _fake(citations.cited_by, ([{}], [], 0, 0), calls))
    cp.cited_by("W1", venues="all", store=store)
    assert calls[-1]["venues"] == sources.VENUES


def test_readme_plot_trend_example(store, monkeypatch, tmp_path):
    """cp.plot_trend("diffusion", "all", "2016-2026", ..., title_only=True), as in the README, offline."""
    monkeypatch.setattr(sources, "fetch", lambda v, y: (_ for _ in ()).throw(sources.NotAvailable(f"{v} {y}")))
    path = cp.plot_trend("diffusion", "all", "2016-2026", title_only=True, path=tmp_path / "diffusion.svg", store=store)
    assert path == tmp_path / "diffusion.svg"
    text = "".join(ET.parse(path).getroot().itertext())
    assert all(v in text for v in ("NeurIPS", "ICLR", "CVPR"))


# ---------------------------------------------------------------- trend charts (confpapers.plot)

def test_trend_plot(store, capsys, tmp_path, monkeypatch):
    import xml.etree.ElementTree as ET
    out, err = run(capsys, "trend", "diffusion", "--plot", str(tmp_path / "t.svg"), "--theme", "light", "--count")
    assert out.splitlines()[0].split()[0] == "year"  # the table still prints
    root = ET.parse(tmp_path / "t.svg").getroot()  # well-formed
    assert root.tag.endswith("svg") and "ICLR" in "".join(root.itertext())
    assert f"saved chart to {tmp_path / 't.svg'}" in err
    monkeypatch.chdir(tmp_path)
    opened = []
    monkeypatch.setattr("webbrowser.open", opened.append)
    _, err = run(capsys, "trend", "-a", "Kaiming He", "--plot", "--open")
    assert (tmp_path / "trend-kaiming-he.svg").exists() and "saved chart to trend-kaiming-he.svg" in err
    assert opened == [(tmp_path / "trend-kaiming-he.svg").resolve().as_uri()]
    from confpapers import plot
    monkeypatch.setattr(plot, "_chrome", lambda: None)  # no browser to take a PNG with
    err = fails(capsys, "trend", "diffusion", "--plot", "t.png")
    assert err.startswith("error: ") and not (tmp_path / "t.png").exists()


def test_plot_trend_api(store, tmp_path):
    path = cp.plot_trend("diffusion", "ICLR", 2024, tmp_path / "x.html", store=store)
    assert path == tmp_path / "x.html" and "<svg" in path.read_text(encoding="utf-8")


def test_all_venues_collapses_skipped_years(capsys):
    class Fake:
        def ensure(self, venues, years, log, refresh=False):
            log("skipped: ICCV is held in odd years, so there is no ICCV 2024")
            log("skipped: ECCV is held in even years, so there is no ECCV 2025")
            log("downloading ...")

    cli._ensure(Fake(), [], [], all_venues=True)
    err = capsys.readouterr().err
    assert err.splitlines() == ["downloading ...", "skipped 2 venue-years that don't exist or have no open listing "
                                "(ICCV is held in odd years, ECCV in even ones)"]
    cli._ensure(Fake(), [], [], all_venues=False)
    assert capsys.readouterr().err.count("skipped:") == 2


def test_future_years_are_one_line_and_never_fetched(capsys):
    import datetime
    from confpapers import cli
    asked = []

    class FakeStore:
        def ensure(self, venues, years, log, refresh=False):
            asked.append(list(years))

    last = datetime.date.today().year + 1
    cli._ensure(FakeStore(), ["ICML"], [last - 1, last, last + 1, last + 177], all_venues=False)
    assert asked == [[last - 1, last]]
    err = capsys.readouterr().err
    assert err.count("skipped") == 1 and f"{last + 1}-{last + 177}" in err
    cli._ensure(FakeStore(), ["ICML"], [last + 5], all_venues=True)
    assert len(asked) == 1  # nothing left to ensure


@pytest.mark.parametrize("doc", ["README.md", "docs/guide.md"])
def test_doc_examples_parse(doc):
    """Every `confpapers ...` command in the docs' sh blocks is accepted by the parser as written."""
    import re
    from pathlib import Path
    text = (Path(__file__).parent.parent / doc).read_text(encoding="utf-8")
    blocks = re.findall(r"```sh\n(.*?)```", text, re.S)
    commands = [shlex.split(line, comments=True)[1:] for b in blocks for line in b.splitlines()
                if line.startswith("confpapers ")]
    assert len(commands) >= 6, doc
    for argv in commands:
        if argv and argv[0] in cli._QUERY_COMMANDS:
            argv = argv[:1] + [" " + x if cli._excluded(x) else x for x in argv[1:]]
        cli.parser().parse_args(argv)
