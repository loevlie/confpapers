"""The `confpapers` command and the package-level Python API, offline: a small store, no network."""
import inspect
import io
import json
import urllib.parse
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
    (["search", "-a", "K. He", "--full", "--color", "never", "--citations", "-n", "5", "--explain"],
     {"author": ["K. He"], "style": "full", "color": "never", "citations": True, "limit": 5, "explain": True}),
    (["search", "-a", "Aaron Lou", "-a", "Meihua Dang"], {"author": ["Aaron Lou", "Meihua Dang"]}),
    (["cited-by", "LoRA", "-v", "iclr", "-y", "2024", "--max-requests", "7", "--local", "--sort", "year"],
     {"paper": ["LoRA"], "max_requests": 7, "local": True, "sort": "year", "style": "cards"}),
    (["references", "2106.09685", "-q", "rank", "-o", "r.bib"], {"query": "rank", "output": "r.bib", "max_requests": 100}),
    (["similar", "my", "abstract", "-t", "main", "-n", "3"], {"paper": ["my", "abstract"], "track": ["main"], "limit": 3}),
    (["trend", "diffusion", "--title", "-P", "oral", "-o", "t.csv"], {"title": True, "presentation": ["oral"]}),
    (["trend", "x", "-a", "A B", "-a", "C D", "-f", "json", "--explain"], {"author": ["A B", "C D"], "format": "json"}),
    (["pdf", "-a", "A B", "-a", "C D"], {"author": ["A B", "C D"]}),
    (["abstracts", "-a", "A B", "-a", "C D"], {"author": ["A B", "C D"]}),
    (["pdf", "x", "-d", "out", "--no-arxiv"], {"dir": "out", "no_arxiv": True, "sort": "relevance"}),
    (["abstracts", "-v", "cvpr", "-y", "2024", "-n", "10"], {"limit": 10}),
    (["sync", "icml", "neurips", "2020-2024", "--refresh"], {"venues": ["icml", "neurips"], "years": "2020-2024"}),
    (["serve", "-p", "9000", "--no-browser"], {"port": 9000, "no_browser": True, "host": "127.0.0.1"}),
    (["status"], {"cmd": "status", "format": "text"}),
    (["status", "-f", "json"], {"format": "json"}),
    (["search", "x", "--offset", "50", "-n", "25", "--not-in", "a.bib", "--not-in", "b.bib", "--append", "a.bib"],
     {"offset": 50, "limit": 25, "not_in": ["a.bib", "b.bib"], "append": "a.bib", "zotero": None}),
    (["search", "x", "--zotero"], {"zotero": "", "not_in_zotero": False, "yes": False}),
    (["similar", "x", "--zotero", "Reading/2024", "--not-in-zotero", "--yes"],
     {"zotero": "Reading/2024", "not_in_zotero": True, "yes": True}),
    (["get", "ICLR-2024/1", "10.1/x", "-", "-f", "bibtex", "--abstracts"],
     {"ids": ["ICLR-2024/1", "10.1/x", "-"], "format": "bibtex", "abstracts": True}),
    (["cite", "refs.txt", "--strict", "-v", "iclr", "-y", "2024", "-o", "r.bib", "--append", "x.bib"],
     {"source": "refs.txt", "strict": True, "venue": ["iclr"], "output": "r.bib", "append": "x.bib"}),
    (["--offline", "zotero"], {"cmd": "zotero", "offline": True, "uses_store": False}),
    (["wiki", "sparse", "-v", "iclr", "-y", "2024", "-n", "5", "--similar", "3", "--abstracts"],
     {"dir": None, "vault": None, "query": ["sparse"], "limit": 5, "similar": 3, "abstracts": True, "lint": False,
      "ids": None, "set_default": False, "open": False}),
    (["wiki", "--lint"], {"dir": None, "query": [], "lint": True}),
    (["wiki", "--lint", "--dir", "notes"], {"dir": "notes", "lint": True}),
    (["wiki", "--id", "ICLR-2024/1", "-", "--dir", "~/w"], {"ids": ["ICLR-2024/1", "-"], "query": [], "dir": "~/w"}),
    (["wiki", "sparse", "--vault"], {"vault": "", "query": ["sparse"]}),
    (["wiki", "--vault", "Research/papers", "--set-default", "--open"],
     {"vault": "Research/papers", "set_default": True, "open": True}),
    (["skill"], {"install": None, "user": False, "uses_store": False}),
    (["skill", "--install"], {"install": "."}),
    (["skill", "--install", "proj"], {"install": "proj"}),
    (["skill", "--user"], {"user": True}),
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
    examples = [shlex.split(part)[1:] for line in
                (cli.EXAMPLES + "\n" + cli.QUERY_NOTES + "\n" + cli.CITE_NOTES + "\n" + cli.WIKI_NOTES).splitlines()
                if line.startswith("  confpapers ") for part in line.strip().split("  ")[0].split(" | ")]
    assert len(examples) == 20
    for argv in examples:
        cli.parser().parse_args(argv)
    assert "=agentic" in cli.QUERY and "-=agentic" in cli.QUERY and "-aKaiming" in cli.QUERY_NOTES


def test_every_subcommand_help(capsys):
    for cmd in ["search", "cited-by", "references", "similar", "trend", "abstracts", "pdf", "sync", "status", "serve",
                "get", "cite", "zotero", "wiki", "skill"]:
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
    err = fails(capsys, "search", "-v", "neurips", "-P", "oral")  # nothing matches: exit status 1 off a terminal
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
    assert "error: nothing downloaded yet" in fails(capsys, "search", "diffusion")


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


def test_repeated_author_means_all_of_them(store, capsys, monkeypatch):
    seen = []
    search, trend = store.search, store.trend

    def spy(fn):
        def wrapped(*args, **kw):
            seen.append(args[3] if len(args) > 3 else kw.get("author"))
            return fn(*args, **kw)
        return wrapped

    monkeypatch.setattr(store, "search", spy(search))
    monkeypatch.setattr(store, "trend", spy(trend))
    out, err = run(capsys, "search", "-a", "Kaiming He", "-a", "Ross Girshick", "--compact")
    assert seen[0] == ["Kaiming He", "Ross Girshick"]  # every name reaches the store, not just the last
    assert len(out.splitlines()) == 1 and "Diffusion Models Beat GANs" in out and "1 paper" in err
    assert "Diffusion" not in fails(capsys, "search", "-a", "Kaiming He", "-a", "Jason Wei", "--compact")
    seen.clear()
    run(capsys, "search", "-a", "Kaiming He", "-a", " Kaiming He ", "--compact")  # the same name twice is one
    assert seen[0] == "Kaiming He"
    out, _ = run(capsys, "trend", "-aKaiming He", "-a", "Ross Girshick")
    assert seen[-1] == ["Kaiming He", "Ross Girshick"] and "1 33.3%" in out  # ICLR 2024: 1 of 3
    out, _ = run(capsys, "search", "-a", "Ross Girshick", "-a", "Kaiming He", "-f", "html")
    assert "Ross Girshick</b>" in out  # the first name is shown in bold
    monkeypatch.setattr(sources, "fetch_details", lambda page: ("An abstract.", ["Someone"]))
    run(capsys, "abstracts", "-a", "Kaiming He", "-a", "Ann Lee")
    assert seen[-1] == ["Kaiming He", "Ann Lee"]
    assert len(cp.papers(author=["Kaiming He", "Ross Girshick"], store=store)) == 1
    cp.papers(author=["Kaiming He", "Ross Girshick"], store=store).show()  # bold for the first name


def test_dash_reads_the_query_or_text_from_stdin(store, capsys, monkeypatch):
    import io
    monkeypatch.setattr("sys.stdin", io.StringIO("GANs\n"))
    out, err = run(capsys, "search", "-", "--compact")
    assert len(out.splitlines()) == 1 and "Diffusion Models Beat GANs" in out and "1 paper" in err
    monkeypatch.setattr("sys.stdin", io.StringIO("chain-of-thought prompting\nand reasoning\n"))
    out, err = run(capsys, "similar", "-", "-n", "1", "--compact")
    assert "matched to the text itself" in err and "Chain-of-Thought Prompting" in out
    monkeypatch.setattr("sys.stdin", io.StringIO("  \n"))
    assert "stdin was empty" in fails(capsys, "search", "-")


def test_output_dash_is_stdout(store, capsys, monkeypatch, tmp_path):
    (tmp_path / "here").mkdir()
    monkeypatch.chdir(tmp_path / "here")
    out, err = run(capsys, "search", "diffusion", "-o", "-", "-f", "bibtex")
    assert out.count("@inproceedings{") == 4 and "wrote" not in err  # every match, in -f's format
    out, _ = run(capsys, "search", "diffusion", "-o", "-")  # no -f: plain cards of every match
    assert out.count("[") >= 4 and "\x1b" not in out
    out, _ = run(capsys, "trend", "diffusion", "-o", "-", "-f", "csv")
    assert out.splitlines()[0] == "venue,year,papers,total,share"
    assert list((tmp_path / "here").iterdir()) == []  # no file called "-"


def test_no_matches_exit_status(store, capsys, monkeypatch, tmp_path):
    import io
    with pytest.raises(SystemExit) as e:  # piped: 1, like grep
        cli.main(["search", "nothingmatchesthis", "-f", "json"])
    assert e.value.code == 1 and capsys.readouterr().out == "[]\n"
    with pytest.raises(SystemExit) as e:
        cli.main(["search", "nothingmatchesthis", "-o", str(tmp_path / "x.bib")])
    assert e.value.code == 1

    class TTY(io.StringIO):
        def isatty(self):
            return True
    monkeypatch.setattr("sys.stdout", TTY())
    cli.main(["search", "nothingmatchesthis"])  # on a terminal: 0
    assert "0 papers" in capsys.readouterr().err
    assert "exit status is 1" in cli.parser()._subparsers._group_actions[0].choices["search"].description


def _unreachable():
    """What requests raises with no network (here, a refused proxy)."""
    req = requests.Request("GET", "https://api.openalex.org/autocomplete/works?q=x").prepare()
    return requests.exceptions.ProxyError(
        "HTTPSConnectionPool(host='api.openalex.org', port=443): Max retries exceeded with url: /autocomplete/works"
        "?q=x (Caused by ProxyError('Unable to connect to proxy', NewConnectionError(\"HTTPSConnection(host="
        "'127.0.0.1', port=9): Failed to establish a new connection: [Errno 61] Connection refused\")))", request=req)


def test_citations_offline_still_shows_results(store, capsys, monkeypatch):
    def offline(st, papers, refresh=False, log=None):
        raise _unreachable()

    monkeypatch.setattr(citations, "citation_counts", offline)
    out, err = run(capsys, "search", "GANs", "--citations", "--compact")
    assert "Diffusion Models Beat GANs" in out and "citations" not in out
    warnings = [line for line in err.splitlines() if line.startswith("warning:")]
    assert warnings == ["warning: no citation counts: can't reach api.openalex.org (no network connection?)"]
    out, err = run(capsys, "similar", "Video Diffusion Without Labels", "--citations", "--compact")
    assert out and err.count("warning: no citation counts") == 1

    def over(*a, **k):
        raise citations.OverBudget("today's OpenAlex budget is spent")
    monkeypatch.setattr(citations, "citation_counts", over)
    out, err = run(capsys, "search", "GANs", "--citations")
    assert "Diffusion Models Beat GANs" in out and "warning: no citation counts: today's OpenAlex budget" in err


def test_openalex_offline_is_one_clean_line(store, capsys, monkeypatch):
    def offline(*a, **k):
        raise _unreachable()

    monkeypatch.setattr(citations, "cited_by", offline)
    monkeypatch.setattr(citations, "references", offline)
    for cmd in ("cited-by", "references"):
        with pytest.raises(SystemExit) as e:
            cli.main([cmd, "LoRA"])
        assert e.value.code == "error: can't reach api.openalex.org (no network connection?)"

    def timeout(*a, **k):
        raise requests.ReadTimeout("HTTPSConnectionPool(host='api.openalex.org', port=443): Read timed out.")
    monkeypatch.setattr(citations, "cited_by", timeout)
    assert "error: api.openalex.org didn't answer in time" in fails(capsys, "cited-by", "LoRA")
    unreachable = getattr(sources, "Unreachable", None)
    if unreachable:  # N's exception says it in one line already: kept as it is
        monkeypatch.setattr(citations, "cited_by", lambda *a, **k: (_ for _ in ()).throw(unreachable("no network")))
        assert "no network" in fails(capsys, "cited-by", "LoRA")


def test_explain(store, capsys, monkeypatch):
    out, err = run(capsys, "search", "diffusion", "-y", "2024", "--explain", "-f", "json")
    assert len(json.loads(out)) == 3  # stdout stays data; the explanation is on stderr, before the rest
    assert err.splitlines()[0] == 'explain: diffusion: diffusion (3)'
    _, err = run(capsys, "trend", "model", "-a", "Kaiming He", "--explain")
    assert err.splitlines()[0] == 'explain: model: models (1)'
    calls = []

    def explain(query, *, venues=None, years=None, title_only=False, track=None, presentation=None, author=None,
                limit=10):  # Store.explain, with words chosen to try every kind of line
        calls.append(dict(query=query, venues=venues, years=years, title_only=title_only, author=author))
        return [("model", [("models", 2), ("model", 1)]), ("transformer", [(f"transform{i}", 9 - i) for i in range(8)]),
                ('"state space"', [("state space", 3), ("state spaces", 1)]), ("gan*", [("gans", 1), ("gan", 1)]),
                ("=agentic", [("agentic", 1)]), ("nothing", [])]

    monkeypatch.setattr(store, "explain", explain)
    _, err = run(capsys, "search", "gans", "-y", "2024", "--title", "-a", "Kaiming He", "-a", "Ross Girshick",
                 "--explain")
    assert calls[-1] == dict(query="gans", venues=[], years=[2024], title_only=True,
                             author=["Kaiming He", "Ross Girshick"])
    assert [line for line in err.splitlines() if line.startswith("explain:")] == [
        'explain: model: models (2), model (1); =model matches only "model"',
        ("explain: transformer: transform0 (9), transform1 (8), transform2 (7), transform3 (6), transform4 (5), "
         'transform5 (4), +2 more; =transformer matches only "transformer"'),
        'explain: "state space": state space (3), state spaces (1); ="state space" matches only "state space"',
        "explain: gan*: gans (1), gan (1)",  # a prefix asks for many words
        "explain: =agentic: agentic (1)",
        "explain: nothing: no matches in these papers"]
    _, err = run(capsys, "search", "-a", "Kaiming He", "--explain")
    assert "explain: no query words to explain" in err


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


def test_trend_json_and_tiny_shares(store, capsys, tmp_path):
    rows = json.loads(run(capsys, "trend", "diffusion", "-f", "json").out)
    assert {"venue": "ICLR", "year": 2024, "matches": 2, "papers": 3, "share": 0.666667} in rows
    run(capsys, "trend", "diffusion", "-o", str(tmp_path / "t.json"))
    assert json.loads((tmp_path / "t.json").read_text(encoding="utf-8")) == rows
    assert "-fjson" in cli.parser()._subparsers._group_actions[0].choices["trend"].epilog  # the help's example works
    table = export.trend_text([("ICML", 2024, 16, 40000), ("ICML", 2025, 0, 100)])
    assert "16 <0.1%" in table and "0  0.0%" in table  # never 0.0% for papers that are there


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
    (tmp_path / "file").write_text("", encoding="utf-8")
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
    rows = json.loads(run(capsys, "status", "-f", "json").out)
    assert {"venue": "ICLR", "year": 2024, "papers": 3, "abstracts": 3, "no_authors": 0, "orals": 1, "spotlights": 1,
            "source": None} in rows or any(r["venue"] == "ICLR" and r["orals"] == 1 for r in rows)
    assert sum(r["papers"] for r in rows) == 6 and isinstance(rows, list)


def test_serve(store, capsys, monkeypatch, tmp_path):
    calls = []
    monkeypatch.setattr(web, "serve", lambda *a, **k: calls.append((a, k)))
    monkeypatch.setenv("CONFPAPERS_WIKI", str(tmp_path / "default-wiki"))
    monkeypatch.chdir(tmp_path)  # not inside a wiki, so the default is CONFPAPERS_WIKI
    run(capsys, "serve", "-p", "9001", "--no-browser", "--wiki", str(tmp_path / "other"),
        "--wiki", str(tmp_path / "default-wiki"))  # the default named again is offered once
    assert calls == [(("127.0.0.1", 9001, store), {"open_browser": False, "try_next": 0, "wikis": [
        (tmp_path / "default-wiki").resolve(), (tmp_path / "other").resolve()]})]
    run(capsys, "serve", "--no-browser")  # no port asked for: 8765, or the next free one
    assert calls[-1][0][1] == 8765 and calls[-1][1]["try_next"] == 20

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
    assert names <= cp._SUBMODULES  # (zotero is listed before it is written)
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

    class Early:
        def ensure(self, venues, years, log, refresh=False):
            for y in years:
                log(f"skipped: ICML is covered from 2013; {y} has no open listing")
    cli._ensure(Early(), ["ICML"], range(1995, 2013), all_venues=False)
    assert capsys.readouterr().err.splitlines()[-2:] == ["skipped: ICML is covered from 2013; 1997 has no open listing",
                                                         "skipped 15 more venue-years like these"]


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
    commands = [shlex.split(part, comments=True)[1:] for b in blocks for line in b.splitlines()
                if line.startswith("confpapers ") for part in line.split(" | ")]
    assert len(commands) >= 6, doc
    for argv in commands:
        if argv and argv[0] in cli._QUERY_COMMANDS:
            argv = argv[:1] + [" " + x if cli._excluded(x) else x for x in argv[1:]]
        cli.parser().parse_args(argv)


# ---------------------------------------------------------------- references: cite, get, --append, --not-in

CITE_LIST = """# reading list
Diffusion Models Beat GANs on Image Synthesis
Video Diffusion Without Label
A Totally Unknown Paper About Llamas
https://neurips.cc/d
he2023benchmark
"""


def test_cite_prints_bibtex_and_reports_the_rest(store, capsys, tmp_path):
    path = tmp_path / "list.txt"
    path.write_text(CITE_LIST, encoding="utf-8")
    with pytest.raises(SystemExit) as e:
        cli.main(["cite", str(path)])
    out, err = capsys.readouterr()
    assert e.value.code == 1  # one item not found
    assert [x.key for x in __import__("confpapers.refs").refs.parse_bib(out)] == [
        "he2024diffusion", "lee2024video", "wei2023chainofthought", "he2023benchmark"]
    assert "close (" in err and "Video Diffusion Without Label\n  -> [ICLR 2024] Video Diffusion Without Labels" in err
    assert "not found: A Totally Unknown Paper About Llamas" in err
    assert err.splitlines()[-1] == "3 exact, 1 close, 1 not found"
    err = fails(capsys, "cite", str(path), "--strict", "-o", str(tmp_path / "out.bib"))
    assert "not found (only a close match, left out by --strict): Video Diffusion Without Label" in err
    assert "  maybe [ICLR 2024] Video Diffusion Without Labels" in err
    assert "3 exact, 2 not found (1 close match left out by --strict)" in err
    assert (tmp_path / "out.bib").read_text(encoding="utf-8").count("@") == 3 and "wrote 3 entries" in err


def test_cite_all_found_exits_0_and_keeps_bib_keys(store, capsys, tmp_path, monkeypatch):
    import io
    bib = tmp_path / "mine.bib"
    bib.write_text("@article{myDiff, title={Diffusion models beat {GANs} on image synthesis}, year={2024}}\n"
                   "@misc{cot22, title = {Chain-of-thought prompting elicits reasoning}}\n", encoding="utf-8")
    out, err = run(capsys, "cite", str(bib))
    assert out.startswith("@inproceedings{myDiff,") and "@inproceedings{cot22," in out
    assert "2 exact, 0 close, 0 not found" in err
    monkeypatch.setattr("sys.stdin", io.StringIO("Attention Sinks in Language Models\n"))
    out, err = run(capsys, "cite", "-", "-f", "json")
    assert [r["id"] for r in json.loads(out)] == ["iclr24-sink"]
    monkeypatch.setattr("sys.stdin", io.StringIO("Attention Sinks in Language Models\n"))
    assert "0 exact, 0 close, 1 not found" in fails(capsys, "cite", "-", "-v", "cvpr", "-y", "2024")
    monkeypatch.setattr("sys.stdin", io.StringIO("\n# nothing\n"))
    assert "no titles, ids or BibTeX entries in stdin" in fails(capsys, "cite", "-")


def test_get(store, capsys, monkeypatch):
    import io
    out, err = run(capsys, "get", "iclr24-diff", "https://www.iclr.cc/v", "he2023benchmark", "iclr24-diff",
                   "--compact")
    assert [line.split("] ")[1].split(" —")[0] for line in out.splitlines() if "] " in line] == [
        "Diffusion Models Beat GANs on Image Synthesis", "Video Diffusion Without Labels",
        "A Benchmark for Diffusion Evaluation"]
    with pytest.raises(SystemExit) as e:
        cli.main(["get", "nips23-cot", "Some Title", "10.9999/none", "-f", "jsonl"])
    out, err = capsys.readouterr()
    assert e.value.code == 1 and [json.loads(x)["id"] for x in out.splitlines()] == ["nips23-cot"]
    assert "not found: Some Title (to look up titles, use confpapers cite)" in err and "not found: 10.9999/none" in err
    monkeypatch.setattr("sys.stdin", io.StringIO("# ids\ncvpr24-seg\n\nnips23-db\n"))
    out, _ = run(capsys, "get", "-", "-f", "bibtex")
    assert out.count("@inproceedings{") == 2 and "{diaz2024image," in out


def test_ambiguous_cite_key_is_not_guessed(store, capsys, monkeypatch):
    twin = Paper(**{**PAPERS["ICLR", 2024][0].to_dict(), "title": "Diffusion Again", "id": "iclr24-twin"})
    store._save("ICLR", 2024, [Paper(**p.to_dict()) for p in PAPERS["ICLR", 2024]] + [twin])
    err = fails(capsys, "get", "he2024diffusion")
    assert "not found: he2024diffusion (2 stored papers have this key, such as [ICLR 2024]" in err
    out, _ = run(capsys, "get", "he2024diffusionagain")  # the longer key a clash gives is unique
    assert "Diffusion Again" in out


def test_append_and_not_in(store, capsys, tmp_path):
    bib = tmp_path / "refs.bib"
    bib.write_text("@inproceedings{he2024diffusion,\n  title = {Unrelated},\n}\n"
                   "@misc{mine, title={Video diffusion without labels}}\n", encoding="utf-8")
    old = bib.read_bytes()
    out, err = run(capsys, "search", "diffusion", "-v", "iclr", "-y", "2024", "--append", str(bib), "--compact")
    assert out.count("[ICLR 2024") == 2 and f"added 1 to {bib} (1 already there)" in err
    data = bib.read_bytes()
    assert data.startswith(old) and b"@inproceedings{he2024diffusionb," in data  # the key in use isn't reused
    out, err = run(capsys, "search", "diffusion", "--not-in", str(bib), "--compact")
    assert "Diffusion Models Beat GANs" not in out and "Video Diffusion" not in out and out.count("\n") == 2
    assert f"left out 2 already in {bib}" in err and "2 papers" in err
    _, err = run(capsys, "search", "diffusion", "--append", str(bib), "-f", "json")
    assert bib.read_text(encoding="utf-8").count("@") == 5 and f"added 2 to {bib} (2 already there)" in err
    out, err = run(capsys, "similar", "Video Diffusion Without Labels", "--not-in", str(bib), "--compact")
    assert "left out" in err and "Diffusion" not in out
    assert "No such file" in fails(capsys, "search", "x", "--not-in", str(tmp_path / "missing.bib"))


def test_search_offset_pages(store, capsys):
    out1, _ = run(capsys, "search", "diffusion", "-n", "2", "--compact")
    out2, err = run(capsys, "search", "diffusion", "-n", "2", "--offset", "2", "--compact")
    assert len(out1.splitlines()) == len(out2.splitlines()) == 2 and not set(out1.splitlines()) & set(out2.splitlines())
    assert "showing 3-4 of 4" in err
    out, err = run(capsys, "search", "diffusion", "--offset", "9", "-f", "json")
    assert out == "[]\n"
    ids = [r["id"] for r in json.loads(run(capsys, "search", "diffusion", "-f", "json").out)]
    paged = [r["id"] for n in (0, 1, 2, 3) for r in json.loads(run(capsys, "search", "diffusion", "-n", "1",
                                                                       "--offset", str(n), "-f", "json").out)]
    assert paged == ids


def test_json_records_gain_agent_fields(store, capsys, tmp_path):
    rows = json.loads(run(capsys, "search", "GANs", "-f", "json").out)
    (r,) = rows
    assert list(r)[:9] == ["venue", "year", "track", "title", "authors", "abstract", "url", "pdf", "id"]
    assert r["cite_key"] == "he2024diffusion" and r["code"] == ["https://github.com/a/b"] and r["has_abstract"]
    assert r["doi"] == "" and r["pdf"] == "https://iclr.cc/a.pdf" and r["presentation"] == "oral"
    line = json.loads(run(capsys, "search", "benchmark", "-f", "jsonl").out)
    assert line["has_abstract"] is False and line["code"] == [] and line["cite_key"] == "he2023benchmark"
    ps = cp.papers(query="GANs", store=store)
    assert json.loads(ps.to_json())[0]["cite_key"] == "he2024diffusion"
    assert json.loads(ps.save(tmp_path / "x.jsonl").read_text(encoding="utf-8"))["code"] == ["https://github.com/a/b"]


def test_json_records_are_exports_records(store, capsys):
    """The command's -f json/jsonl, export.as_json/as_jsonl (and so cp.export, Results.to_json and the web
    page's downloads) write the same records."""
    for query in ("GANs", "benchmark"):
        (p,) = store.search(query)
        assert run(capsys, "search", query, "-f", "jsonl").out == export.as_jsonl([p])
        assert run(capsys, "search", query, "-f", "json").out == export.as_json([p])
        assert cp.papers(query=query, store=store).to_json() == export.as_json([p])
    assert json.loads(export.as_jsonl([store.search("GANs")[0]]))["cite_key"] == "he2024diffusion"


# ---------------------------------------------------------------- wiki and skill

@pytest.fixture
def wiki_home(tmp_path, monkeypatch):
    """HOME, CONFPAPERS_HOME and Obsidian's vault list in tmp_path, and the current folder tmp_path/work: no test
    reads or writes the real ones. Nothing is launched."""
    from confpapers import wiki
    for name in ("home", "work", "cphome"):
        (tmp_path / name).mkdir()
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))  # Windows looks here for ~
    monkeypatch.setenv("APPDATA", str(tmp_path / "home" / "AppData"))
    monkeypatch.setenv("CONFPAPERS_HOME", str(tmp_path / "cphome"))
    monkeypatch.setenv("CONFPAPERS_OBSIDIAN_CONFIG", str(tmp_path / "obsidian.json"))
    monkeypatch.delenv("CONFPAPERS_WIKI", raising=False)
    monkeypatch.chdir(tmp_path / "work")
    monkeypatch.setattr(wiki, "_launch", lambda url: pytest.fail(f"launched {url}"))
    return tmp_path


def test_wiki_command_adds_papers_and_lints(store, capsys, monkeypatch, wiki_home):
    from confpapers import wiki
    root = wiki_home / "home" / "confpapers-wiki"
    err = run(capsys, "wiki", "diffusion", "GANs", "-v", "iclr", "-y", "2024", "-n", "1").err
    assert err.startswith("wiki: ~/confpapers-wiki (the default; --dir or --vault names another)\n")
    assert "added 1 paper note" in err
    assert list(wiki._notes(root)[0]) == ["iclr24-diff"]
    assert (root / "AGENTS.md").exists() and (root / "refs.bib").exists() and "@AGENTS.md" in (root / "CLAUDE.md").read_text(encoding="utf-8")
    monkeypatch.chdir(root / "wiki")  # an agent working in the wiki: it's found from any folder in it
    # --id - takes what -f json or -f jsonl print, or plain ids
    for stdin in (run(capsys, "search", "attention", "-f", "json").out,
                  run(capsys, "search", "chain-of-thought", "-f", "jsonl").out, "cvpr24-seg\n\n"):
        monkeypatch.setattr("sys.stdin", io.StringIO(stdin))
        assert run(capsys, "wiki", "--id", "-").err.startswith("wiki: ~/confpapers-wiki (the wiki this folder is in)")
    assert sorted(wiki._notes(root)[0]) == ["cvpr24-seg", "iclr24-diff", "iclr24-sink", "nips23-cot"]
    log = (root / "log.md").read_text(encoding="utf-8")
    assert log.count("## [") == 4 and "diffusion GANs -v iclr -y 2024" in log
    out, err = run(capsys, "wiki", "--lint")
    assert out == "" and "no problems" in err
    (root / "wiki" / "x.md").write_text("See [[nowhere]].\n", encoding="utf-8")
    with pytest.raises(SystemExit) as e:
        cli.main(["wiki", "--lint"])
    out, err = capsys.readouterr()
    assert e.value.code == 1 and "2 problems" in err
    assert "wiki/x.md:1: broken link [[nowhere]]" in out and "orphan" in out
    assert "not in the store, so not added: unknown-id" in fails(capsys, "wiki", "--id", "unknown-id")
    assert "added 0 paper notes" in fails(capsys, "wiki", "nonexistentword")  # exit 1, like search
    assert sorted(wiki._notes(root)[0]) == ["cvpr24-seg", "iclr24-diff", "iclr24-sink", "nips23-cot"]


def test_which_wiki_dir_here_env_saved_default(store, capsys, monkeypatch, wiki_home):
    import json as json_
    first, second = wiki_home / "first", wiki_home / "second"
    assert "--set-default saves the wiki named with --dir or --vault" in fails(capsys, "wiki", "--set-default")
    first.mkdir()
    assert f"{first} is a folder; name the wiki with --dir {first}" in fails(capsys, "wiki", str(first), "sae")
    assert f"name the wiki with --dir {first}" in fails(capsys, "wiki", "--lint", str(first))
    assert "--lint checks a whole wiki; it takes no query" in fails(capsys, "wiki", "--lint", "sae")
    err = run(capsys, "wiki", "--dir", str(first), "--set-default").err
    assert err.startswith(f"wiki: {first}\n") and f"saved {first} as the default wiki" in err
    config = wiki_home / "cphome" / "config.json"
    assert json_.loads(config.read_text(encoding="utf-8")) == {"wiki": str(first)} and (first / "index.md").is_file()
    assert run(capsys, "wiki").err.startswith(f"wiki: {first} (the default saved in {config})")
    monkeypatch.setenv("CONFPAPERS_WIKI", str(second))  # beats the saved default
    assert run(capsys, "wiki").err.startswith(f"wiki: {second} (from CONFPAPERS_WIKI)")
    monkeypatch.chdir(first / "papers")  # the wiki the current folder is in beats both
    assert run(capsys, "wiki", "--lint").err.startswith(f"wiki: {first} (the wiki this folder is in)")
    assert run(capsys, "wiki", "--dir", "../../second").err.startswith(f"wiki: {second}\n")  # --dir beats all
    config.write_text("{oops", encoding="utf-8")
    monkeypatch.delenv("CONFPAPERS_WIKI")
    monkeypatch.chdir(wiki_home / "work")
    assert "config.json isn't a JSON object; fix or delete it" in fails(capsys, "wiki")
    assert config.read_text(encoding="utf-8") == "{oops"  # never overwritten
    assert "isn't a JSON object" in fails(capsys, "wiki", "--dir", str(first), "--set-default")
    assert config.read_text(encoding="utf-8") == "{oops"


def test_wiki_in_an_obsidian_vault(store, capsys, monkeypatch, wiki_home):
    import json as json_
    from confpapers import wiki
    research, notes = wiki_home / "vaults" / "Research", wiki_home / "vaults" / "Notes"
    for v in (research, notes):
        (v / ".obsidian").mkdir(parents=True)
        (v / ".obsidian" / "app.json").write_text("{}", encoding="utf-8")
    (notes / "index.md").write_text("# My notes\n", encoding="utf-8")
    listed = {"vaults": {"a1": {"path": str(research), "ts": 1, "open": True}, "b2": {"path": str(notes), "ts": 2},
                         "c3": {"path": str(wiki_home / "vaults" / "Gone"), "ts": 3}}}
    (wiki_home / "obsidian.json").write_text(json_.dumps(listed), encoding="utf-8")
    before = {p: p.read_bytes() for p in wiki_home.glob("vaults/*/.obsidian/*")}
    err = run(capsys, "wiki", "GANs", "--vault", "research").err  # names match in any case
    root = research / "confpapers"
    assert err.startswith("wiki: " + str(root) + "\n") and list(wiki._notes(root)[0]) == ["iclr24-diff"]
    run(capsys, "wiki", "--vault", "Notes/Reading/sae")
    assert wiki.is_wiki(notes / "Reading" / "sae") and (notes / "index.md").read_text(encoding="utf-8") == "# My notes\n"
    assert {p: p.read_bytes() for p in wiki_home.glob("vaults/*/.obsidian/*")} == before
    assert sorted(p.name for p in research.iterdir()) == [".obsidian", "confpapers"]
    for args, said in ((["--vault"], "you have 2 Obsidian vaults; name one. Your vaults:"),
                       (["--vault", "Nope"], 'no Obsidian vault is named "Nope". Your vaults:')):
        with pytest.raises(SystemExit) as e:
            cli.main(["wiki", *args])
        err = capsys.readouterr().err
        assert e.value.code == 2 and said in err and str(notes) in err and str(research) in err and "Gone" not in err
    assert "can't go in a hidden folder" in fails(capsys, "wiki", "--vault", "Notes/.obsidian")
    assert "can't go in a hidden folder" in fails(capsys, "wiki", "--vault", "Notes/../x")
    opened = []
    monkeypatch.setattr(wiki, "_launch", lambda url: opened.append(url) or True)
    assert "opened in Obsidian" in run(capsys, "wiki", "--vault", "Research", "--open").err
    assert opened == ["obsidian://open?path=" + urllib.parse.quote(str(root / "index.md"), safe="/")]
    err = run(capsys, "wiki", "--dir", str(wiki_home / "loose"), "--open").err
    assert "isn't in an Obsidian vault yet" in err and "Open folder as vault" in err and len(opened) == 1
    listed["vaults"] = {"a1": listed["vaults"]["a1"]}
    (wiki_home / "obsidian.json").write_text(json_.dumps(listed), encoding="utf-8")
    assert run(capsys, "wiki", "--vault").err.startswith(f"wiki: {root}\n")  # the only vault
    (wiki_home / "obsidian.json").unlink()
    with pytest.raises(SystemExit) as e:
        cli.main(["wiki", "--vault", "Research"])
    assert e.value.code == 2 and "no Obsidian vaults found" in capsys.readouterr().err


def test_wiki_command_needs_a_limit_for_big_searches(store, capsys, monkeypatch, wiki_home):
    monkeypatch.setattr(cli, "WIKI_MAX", 2)
    w = str(wiki_home / "w")
    assert "papers match; add the best ones with -n N" in fails(capsys, "wiki", "diffusion", "--dir", w)
    assert not (wiki_home / "w").exists()
    monkeypatch.setenv("CONFPAPERS_OFFLINE", "1")
    assert "offline mode: --abstracts needs the network" in fails(capsys, "wiki", "--dir", w, "--abstracts")


def test_skill_command_prints_or_installs(capsys, monkeypatch, tmp_path):
    from confpapers import wiki
    monkeypatch.setattr(cli, "Store", lambda: pytest.fail("skill doesn't need the store"))
    assert run(capsys, "skill").out == wiki.skill_text()
    monkeypatch.chdir(tmp_path)
    assert "wrote" in run(capsys, "skill", "--install").err
    assert (tmp_path / ".claude/skills/confpapers/SKILL.md").read_text(encoding="utf-8") == wiki.skill_text()
    run(capsys, "skill", "--install", "proj")
    assert (tmp_path / "proj/.claude/skills/confpapers/SKILL.md").exists()
    monkeypatch.setenv("HOME", str(tmp_path / "home"))  # --user writes under ~, here a temporary folder
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))  # Windows looks here for ~
    monkeypatch.setenv("APPDATA", str(tmp_path / "home" / "AppData"))
    run(capsys, "skill", "--user")
    assert (tmp_path / "home/.claude/skills/confpapers/SKILL.md").read_text(encoding="utf-8") == wiki.skill_text()


# ---------------------------------------------------------------- offline

def test_offline_never_touches_the_network(store, capsys, monkeypatch):
    import os
    monkeypatch.delenv("CONFPAPERS_OFFLINE", raising=False)
    monkeypatch.setattr(sources, "fetch", lambda v, y: pytest.fail(f"downloaded {v} {y}"))
    out, err = run(capsys, "search", "diffusion", "-v", "iclr", "icml", "iccv", "-y", "2024", "--offline", "--compact")
    assert "offline: skipped ICML 2024, not downloaded" in err and "ICCV" not in err and out.count("[ICLR") == 2
    assert "CONFPAPERS_OFFLINE" not in os.environ  # restored afterwards
    for argv, what in ((["sync", "icml", "2024"], "sync"), (["pdf", "x"], "downloading PDFs"),
                       (["abstracts", "-v", "cvpr"], "fetching abstracts")):
        assert f"error: offline mode: {what} needs the network" in fails(capsys, "--offline", *argv)
    _, err = run(capsys, "--offline", "search", "segmentation", "--abstracts")
    assert "offline: 1 papers have no abstract or authors stored; not fetched" in err
    monkeypatch.setenv("CONFPAPERS_OFFLINE", "1")
    with pytest.raises(sources.Unreachable, match="offline mode: api.openalex.org isn't contacted"):
        sources.http_get("https://api.openalex.org/works")
    _, err = run(capsys, "search", "GANs", "--citations")  # the citation lookup fails at once, in one line
    assert "warning: no citation counts" in err and "offline mode: api.openalex.org isn't contacted" in err
    assert "error: offline mode: api.openalex.org isn't contacted" in fails(capsys, "cited-by", "W123")
    _, err = run(capsys, "similar", "Image Diffusion for Segmentation", "--compact")
    assert "offline: no abstract, so it was matched on its title alone" in err and "reading" not in err


# ---------------------------------------------------------------- Python API for references

def test_api_cite_and_get(store, tmp_path):
    ms = cp.cite(["Diffusion Models Beat GANs on Image Synthesis", "Video Diffusion Without Label", "Nope Nope",
                  "nips23-db"], store=store)
    assert [(m.level, m.paper and m.paper.id) for m in ms] == [
        ("exact", "iclr24-diff"), ("close", "iclr24-vid"), ("none", None), ("exact", "nips23-db")]
    path = tmp_path / "list.txt"
    path.write_text(CITE_LIST, encoding="utf-8")
    assert [m.level for m in cp.cite(path, store=store)] == ["exact", "close", "none", "exact", "exact"]
    assert [m.level for m in cp.cite(str(path), venues="CVPR", store=store)][:2] == ["none", "none"]
    assert [m.level for m in cp.cite("1. Attention Sinks in Language Models", store=store)] == ["exact"]
    got = cp.get("iclr24-sink", ["he2023benchmark", "https://iclr.cc/a"], store=store)
    assert isinstance(got, cp.Results) and [p.id for p in got] == ["iclr24-sink", "nips23-db", "iclr24-diff"]
    with pytest.raises(KeyError, match="not stored: nothing, 10.1/x"):
        cp.get("iclr24-sink", "nothing", "10.1/x", store=store)
    bib = tmp_path / "r.bib"
    ps = cp.papers(query="diffusion", store=store)
    assert len(ps.append_to(bib)) == 4 and len(ps.append_to(bib)) == 0
    assert len(cp.papers(store=store).not_in(bib)) == 2 and isinstance(ps.not_in(bib), cp.Results)
