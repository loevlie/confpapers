"""Presentation (confpapers.display and the text/Markdown/HTML exports): links, terminal output, HTML, Results."""
import base64
import dataclasses
import hashlib
import io
import pickle
import re
import time
from urllib.parse import parse_qs, urlsplit

import pytest

from confpapers import display, export
from confpapers.display import Results, paper_links, render, show
from confpapers.sources import Paper

ESC = "\x1b"
XSS_TITLE = '<script>alert(1)</script> & "quotes" Diffusion'


def make(**kw) -> Paper:
    base = dict(venue="ICLR", year=2024, title="Diffusion Models Beat GANs", authors=["Ann Lee", "Bo Wu"],
                abstract="We show that diffusion models beat GANs. Code: https://github.com/ann/dmb.",
                url="https://proceedings.iclr.cc/paper/x-Abstract.html", pdf="https://proceedings.iclr.cc/x.pdf",
                id="ICLR-2024/x")
    base.update(kw)
    return Paper(**base)


def strip_ansi(s: str) -> str:
    return re.sub(r"\x1b\[[\d;]*m|\x1b\]8;;[^\x1b]*\x1b\\", "", s)


class FakeTTY(io.StringIO):
    def isatty(self):
        return True


# ---------------------------------------------------------------- links

def labels(p, **kw):
    return [label for label, _ in paper_links(p, **kw)]


def test_links_from_fields():
    p = make()
    assert paper_links(p, search=False) == [("Paper", p.url), ("PDF", p.pdf), ("Code", "https://github.com/ann/dmb")]
    assert labels(p)[-3:] == ["Google Scholar", "Semantic Scholar", "arXiv search"]


def test_openreview_and_conference_page():
    p = make(url="https://openreview.net/forum?id=Ab-1_x", pdf="https://openreview.net/pdf?id=Ab-1_x",
             page="https://iclr.cc/virtual/2023/poster/1", abstract="")
    assert paper_links(p, search=False) == [("OpenReview", "https://openreview.net/forum?id=Ab-1_x"),
                                            ("PDF", "https://openreview.net/pdf?id=Ab-1_x"),
                                            ("Conference page", "https://iclr.cc/virtual/2023/poster/1")]
    only_pdf = make(url="https://iclr.cc/virtual/2020/poster/1", pdf="https://openreview.net/pdf?id=XYZ", abstract="")
    assert ("OpenReview", "https://openreview.net/forum?id=XYZ") in paper_links(only_pdf)


def test_arxiv_links():
    p = make(url="https://iclr.cc/archive/2017.html", pdf="https://arxiv.org/pdf/1704.06611v2.pdf", abstract="")
    assert ("arXiv", "https://arxiv.org/abs/1704.06611v2") in paper_links(p)
    assert "arXiv search" not in labels(p)  # no need to search when the paper is known
    old = make(url="http://arxiv.org/abs/cs/0112017", pdf="", abstract="")
    assert paper_links(old, search=False) == [("arXiv", "http://arxiv.org/abs/cs/0112017")]  # http and https are one
    via_doi = make(url="https://openalex.org/W1", pdf="", abstract="", doi="10.48550/arXiv.2106.09685")
    assert ("arXiv", "https://arxiv.org/abs/2106.09685") in paper_links(via_doi)


def test_doi_and_openalex_links():
    p = make(doi="10.18653/v1/2023.emnlp-main.1", abstract="")
    assert ("DOI", "https://doi.org/10.18653/v1/2023.emnlp-main.1") in paper_links(p)
    url_form = make(doi="https://doi.org/10.1145/3065386", abstract="")
    assert ("DOI", "https://doi.org/10.1145/3065386") in paper_links(url_form)
    odd = make(doi="10.1002/(SICI)1097-0258<1>3.0.CO;2-#", abstract="")
    assert ("DOI", "https://doi.org/10.1002/(SICI)1097-0258%3C1%3E3.0.CO;2-%23") in paper_links(odd)
    citing = Paper("Nature", 2023, "X", source="openalex", id="W123", url="https://doi.org/10.1/x", citations=3)
    assert paper_links(citing, search=False) == [("DOI", "https://doi.org/10.1/x"), ("OpenAlex", "https://openalex.org/W123")]
    assert ("OpenAlex", "https://openalex.org/W9") not in paper_links(make(id="W9"))  # only for OpenAlex records


def test_no_unsafe_links():
    p = make(url="javascript:alert(3)", pdf="data:text/html,hi", page='https://a.org/"onmouseover="x',
             abstract="see javascript:alert(1) and ftp://files.org/x")
    links = paper_links(p)
    assert labels(p) == ["Google Scholar", "Semantic Scholar", "arXiv search"]
    assert all(u.startswith("https://") for _, u in links)


@pytest.mark.parametrize("text, expected", [
    ("Code is at https://github.com/a/b.", [("Code", "https://github.com/a/b")]),
    ("(code: https://github.com/a/b)", [("Code", "https://github.com/a/b")]),
    ("released at \\url{https://github.com/a/b/}.", [("Code", "https://github.com/a/b/")]),
    ("available at github.com/a/b, see", [("Code", "https://github.com/a/b")]),
    ("athttps://github.com/a/b", [("Code", "https://github.com/a/b")]),
    ("page: https://a.github.io/p/https://huggingface.co/spaces/x/y",
     [("Project page", "https://a.github.io/p/"), ("Demo", "https://huggingface.co/spaces/x/y")]),
    ("data https://huggingface.co/datasets/x/y; model https://huggingface.co/x/y",
     [("Dataset", "https://huggingface.co/datasets/x/y"), ("Hugging Face", "https://huggingface.co/x/y")]),
    ("see https://en.wikipedia.org/wiki/Foo_(bar).", [("Link", "https://en.wikipedia.org/wiki/Foo_(bar)")]),
    ("video https://youtu.be/abc!", [("Video", "https://youtu.be/abc")]),
    ("anonymised: https://anonymous.4open.science/r/x-1.", [("Code", "https://anonymous.4open.science/r/x-1")]),
    ("broken https://github. com/a/b and https://github.com/ and me@github.com/x", []),
    ("twice https://github.com/a/b and https://github.com/a/b/", [("Code", "https://github.com/a/b")]),
])
def test_links_in_abstracts(text, expected):
    p = make(url="", pdf="", abstract=text)
    assert paper_links(p, search=False) == expected


def test_search_links_are_encoded():
    p = make(title="Q&A? #1: $\\alpha$-Nets & 100% {fun}", url="", pdf="", abstract="")
    links = dict(paper_links(p))
    for label in ("Google Scholar", "Semantic Scholar", "arXiv search"):
        url = links[label]
        assert " " not in url and "#" not in url and "{" not in url
        query = parse_qs(urlsplit(url).query)
        assert query["q" if label != "arXiv search" else "query"] == ["Q&A? #1: alpha -Nets & 100% fun"]


# ---------------------------------------------------------------- highlighting and snippets

def test_highlighter():
    hl = display.highlighter('diffusion -video "image editing" NOT gan transform*')
    text = "Diffusions for images edited by transformers, not GAN or video"
    assert [m.group(0) for m in hl.finditer(text)] == ["Diffusions", "images edited", "transformers"]
    assert display.highlighter("AND OR ( )") is None and display.highlighter("") is None
    short = display.highlighter("gan")
    assert [m.group(0) for m in short.finditer("GANs and a gang")] == ["GANs"]


def test_snippet():
    hl = display.highlighter("tokenizer")
    assert display.snippet("Short text.", hl) == "Short text."
    long = "Filler sentence number one is here. " * 20 + "We study the tokenizer in depth. " + "More filler. " * 20
    s = display.snippet(long, hl, 200)
    assert s.startswith("… We study the tokenizer") and s.endswith(" …") and len(s) <= 204
    start = display.snippet(long, None, 200)
    assert start.startswith("Filler") and start.endswith(" …") and len(start) <= 202


# ---------------------------------------------------------------- terminal

def many_authors(n=12):
    return [f"Author{i} Name" for i in range(n)]


def test_plain_cards():
    p = make(presentation="oral", citations=1234, authors=many_authors(), track="main")
    out = render([p, make(venue="NeurIPS", track="datasets and benchmarks", abstract="", citations=1)], query="diffusion")
    assert ESC not in out
    lines = out.splitlines()
    assert lines[0] == "1. [ICLR 2024, oral] Diffusion Models Beat GANs"
    assert lines[1] == "   Author0 Name, Author1 Name, Author2 Name, … Author11 Name (12 authors) · 1,234 citations"
    assert lines[2].startswith("   We show that diffusion models")
    assert lines[3:5] == ["   " + p.url, "   Code: https://github.com/ann/dmb"]
    assert "2. [NeurIPS 2024, datasets and benchmarks] Diffusion Models Beat GANs" in lines
    assert "   Ann Lee, Bo Wu · 1 citation" in lines
    assert out == render([p, make(venue="NeurIPS", track="datasets and benchmarks", abstract="", citations=1)],
                         query="diffusion")  # stable


def test_as_text_is_unnumbered_plain_text():
    rich = make(presentation="oral", authors=["Ann Lee"], abstract="")
    assert export.as_text([rich]).startswith("[ICLR 2024, oral] Diffusion Models Beat GANs\n    Ann Lee\n")
    assert export.as_text([make(authors=[], url="", pdf="https://x.org/a.pdf", abstract="")]).splitlines()[1:] == [
        "    (authors unknown)", "    PDF: https://x.org/a.pdf"]


def test_author_query_is_kept_and_bold():
    p = make(authors=many_authors(12))
    out = render([p], author="author7 name", color=True)
    assert "\x1b[1mAuthor7 Name\x1b[0m" in out
    assert strip_ansi(out).splitlines()[1].strip().startswith("Author0 Name, Author1 Name, Author2 Name, … Author7 Name,"
                                                              " … Author11 Name (12 authors)")


def test_control_characters_never_reach_the_terminal():
    evil = make(title="Evil\x1b[2J\x1b]8;;http://x\x07Title\u202eTxet", authors=["A\x1b[31mB"],
                abstract="Ab\rstract\x9b2J", venue="Bad\x1bVenue")
    for color in (False, True):
        out = render([evil], color=color, hyperlinks=color, width=80)
        rest = re.sub(r"\x1b\[[\d;]*m|\x1b\]8;;https?://[^\x1b\x07]*\x1b\\|\x1b\]8;;\x1b\\", "", out)
        assert ESC not in rest and "\x07" not in rest and "\x9b" not in rest and "\u202e" not in rest
        assert "Evil [2J ]8;;http://x Title Txet" in strip_ansi(out)


# Every character a terminal or a bidi algorithm acts on: C0, DEL, C1 and the bidi embeddings, overrides and isolates.
UNSAFE = ([chr(c) for c in range(0x20)] + ["\x7f"] + [chr(c) for c in range(0x80, 0xa0)]
          + [chr(c) for c in range(0x202a, 0x202f)] + [chr(c) for c in range(0x2066, 0x206a)])
OUR_ESCAPES = re.compile(r"\x1b\[[\d;]*m|\x1b\]8;;[\x21-\x7e]*\x1b\\")  # SGR colors and OSC 8 links with ASCII targets


def hostile(**kw):
    bad = "\x1b[2J\x1b]8;;http://evil\x07\x9b31m\u202e\u2066"
    return make(title=f"Title{bad}End", authors=[f"Ann{bad}Lee", f"Bo{bad}"], venue=f"ICLR{bad}",
                track=f"demo{bad}", presentation=f"oral{bad}", doi=f"10.1/x{bad}",
                abstract=f"Abstract{bad} with code https://github.com/a/b{bad}tail and https://x.org/\u200bzw.",
                url=f"https://iclr.cc/a{bad}", pdf="https://iclr.cc/p\x07.pdf", page="https://iclr.cc/\u202epage",
                citations=3, **kw)


@pytest.mark.parametrize("style", ["cards", "compact", "full"])
@pytest.mark.parametrize("color, hyperlinks", [(False, False), (True, False), (True, True)])
@pytest.mark.parametrize("width", [None, 60, 100])
def test_hostile_text_and_urls_in_every_style(style, color, hyperlinks, width):
    out = render([hostile(), make()], style=style, color=color, hyperlinks=hyperlinks, width=width, query="title")
    rest = OUR_ESCAPES.sub("", out)
    leaked = sorted({f"U+{ord(c):04X}" for c in rest if c in UNSAFE and c != "\n"})
    assert not leaked, leaked
    targets = re.findall(r"\x1b\]8;;([^\x1b]*)\x1b\\", out)
    assert all(re.fullmatch(r"https?://[\x21-\x7e]+", t) for t in targets if t), targets
    plain = " ".join(strip_ansi(out).split())
    assert "https://iclr.cc/" not in out and "doi.org" not in out  # URLs and DOIs with such characters are dropped whole
    assert "Title [2J ]8;;http://evil 31m End" in plain or style == "compact"
    if style != "compact":
        assert "https://github.com/a/b" in out  # a link in the abstract ends where the escape begins


def test_safe_url_refuses_unprintable_characters():
    for c in UNSAFE + ["\u200b", "\ufeff", "\u2028", "\ud800"]:
        assert display.safe_url(f"https://example.org/a{c}b") == "", repr(c)
    assert display.safe_url("https://de.wikipedia.org/wiki/\u00c4pfel") == "https://de.wikipedia.org/wiki/\u00c4pfel"
    assert display.safe_url(" https://a.org/x?q=1&r=2#f ") == "https://a.org/x?q=1&r=2#f"
    for bad in ("javascript:alert(1)", "data:text/html,x", "https://", "ftp://a.org", "https://a.org/<x>"):
        assert display.safe_url(bad) == ""


def test_clean_removes_every_unsafe_character():
    for c in UNSAFE + ["\ud800"]:
        assert display.clean(f"a{c}b") in ("a b", "ab"), repr(c)
    assert display.clean("  \u00dcn\u00efcode \u2014 fine  ") == "\u00dcn\u00efcode \u2014 fine"
    assert display.clean(None) == "" and display.clean(2024) == "2024"


def test_link_targets_are_ascii():
    out = render([make(url="https://de.wikipedia.org/wiki/\u00c4pfel")], color=True, hyperlinks=True)
    assert "\x1b]8;;https://de.wikipedia.org/wiki/%C3%84pfel\x1b\\" in out
    assert "https://de.wikipedia.org/wiki/\u00c4pfel" in strip_ansi(out)  # the printed URL stays readable
    link = display._Ansi(True, True).link("x", "https://a.org/\x1b]8;;\x07")  # even if a caller skips safe_url
    assert ESC not in link.split("\x1b\\")[0][2:] and "\x07" not in link


def test_wrapping_respects_width():
    p = make(title="A Very Long Title " * 8, authors=many_authors(30), abstract="word " * 300,
             presentation="spotlight", citations=5)
    for width in (40, 60, 100):
        for color in (False, True):
            out = render([p] * 3, width=width, color=color, hyperlinks=color)
            for line in strip_ansi(out).splitlines():
                assert len(line) <= width or line.strip().startswith("http"), (width, line)
    for hyperlinks in (False, True):
        compact = render([p] * 3, style="compact", width=60, color=True, hyperlinks=hyperlinks)
        assert all(len(line) <= 60 or line.strip().startswith("http") for line in strip_ansi(compact).splitlines())


def test_colour_and_hyperlinks():
    p = make(citations=3)
    out = render([p], color=True, hyperlinks=True, width=100)
    assert f"\x1b]8;;{p.pdf}\x1b\\" in out and "PDF" in strip_ansi(out)  # a clickable label ...
    assert p.url in strip_ansi(out)  # ... and the page's URL in plain text
    assert "\x1b[1;38;5;231;48;5;30m ICLR 2024 \x1b[0m" in out  # ICLR's badge colour
    no_links = render([p], color=True, hyperlinks=False, width=100)
    assert "\x1b]8" not in no_links and "Code: https://github.com/ann/dmb" in strip_ansi(no_links)


def test_venue_colors_are_stable():
    assert display.venue_color("ICML") == 25 and display.venue_color("NeurIPS") == 91
    import zlib
    assert display.venue_color("Nature") == display._OTHER_COLORS[zlib.crc32(b"nature") % 8]


def test_show_honours_tty_no_color_and_overrides(monkeypatch):
    for var in ("NO_COLOR", "FORCE_COLOR", "FORCE_HYPERLINK", "TMUX"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("TERM_PROGRAM", "iTerm.app")
    monkeypatch.setenv("TERM", "xterm-256color")
    ps = [make(), make(venue="CVPR")]

    pipe = io.StringIO()
    show(ps, file=pipe)
    assert pipe.getvalue() == render(ps)  # not a terminal: plain, unwrapped, the same every time

    tty = FakeTTY()
    show(ps, file=tty)
    assert "\x1b[" in tty.getvalue() and "\x1b]8;;" in tty.getvalue()

    monkeypatch.setenv("NO_COLOR", "1")
    tty = FakeTTY()
    show(ps, file=tty)
    assert ESC not in tty.getvalue()
    tty = FakeTTY()
    show(ps, file=tty, color="always")  # an explicit flag beats NO_COLOR
    assert "\x1b[" in tty.getvalue()
    pipe = io.StringIO()
    show(ps, file=pipe, color="never")
    assert ESC not in pipe.getvalue()
    monkeypatch.delenv("NO_COLOR")
    monkeypatch.setenv("FORCE_COLOR", "1")
    pipe = io.StringIO()
    show(ps, file=pipe)
    assert "\x1b[" in pipe.getvalue()
    with pytest.raises(ValueError):
        display.use_color("sometimes")


@pytest.mark.parametrize("env, expected", [
    ({"TERM_PROGRAM": "iTerm.app"}, True), ({"TERM_PROGRAM": "vscode"}, True), ({"TERM": "xterm-kitty"}, True),
    ({"TERM_PROGRAM": "ghostty"}, True), ({"WT_SESSION": "x"}, True), ({"VTE_VERSION": "7200"}, True),
    ({"TERM_PROGRAM": "Apple_Terminal"}, False), ({"VTE_VERSION": "4600"}, False), ({}, False),
    ({"TERM_PROGRAM": "iTerm.app", "TMUX": "/tmp/tmux"}, False),
    ({"TERM_PROGRAM": "Apple_Terminal", "FORCE_HYPERLINK": "1"}, True),
    ({"TERM_PROGRAM": "iTerm.app", "FORCE_HYPERLINK": "0"}, False),
])
def test_supports_hyperlinks(env, expected):
    assert display.supports_hyperlinks(FakeTTY(), env) is expected
    assert display.supports_hyperlinks(io.StringIO(), env) is (env.get("FORCE_HYPERLINK") == "1")


def test_compact_and_full():
    ps = [make(presentation="oral", citations=7), make(title="Other", authors=["Solo"], abstract="")]
    compact = render(ps, style="compact").splitlines()
    assert compact == [f"1. [ICLR 2024, oral] Diffusion Models Beat GANs — Ann Lee and Bo Wu · 7 citations  {ps[0].url}",
                       f"2. [ICLR 2024] Other — Solo  {ps[1].url}"]
    narrow = render(ps, style="compact", width=50).splitlines()[0]
    assert len(narrow) <= 50 and narrow.endswith("· 7 citations") and "…" in narrow


def test_compact_always_offers_the_url():
    ps = [make(), make(url="", pdf="https://x.org/only.pdf"), make(url="", pdf="", abstract="")]
    # a terminal whose links aren't clickable (Apple Terminal): the URL on a line of its own, under the title
    lines = strip_ansi(render(ps, style="compact", width=80, color=True)).splitlines()
    assert lines[1] == "   " + ps[0].url and lines[3] == "   https://x.org/only.pdf"  # no page: the most direct link
    assert len(lines) == 5 and lines[4].startswith("3.  ICLR 2024  Diffusion")  # nothing to link to: one line
    # clickable titles: one line per paper, each title a link
    linked = render(ps, style="compact", width=80, color=True, hyperlinks=True)
    assert len(linked.splitlines()) == 3 and f"\x1b]8;;{ps[0].url}\x1b\\" in linked
    assert "\x1b]8;;https://x.org/only.pdf\x1b\\" in linked
    # plain text: the URL ends the line
    assert render(ps[1:2], style="compact").rstrip().endswith("  https://x.org/only.pdf")
    full = render(ps, style="full")
    assert "Cite key          lee2024diffusion" in full and "Google Scholar    https://scholar.google.com/" in full
    assert "We show that diffusion models beat GANs. Code: https://github.com/ann/dmb." in full
    assert "(no abstract stored)" in full
    with pytest.raises(ValueError):
        render(ps, style="fancy")


def test_numbering_continues_from_start():
    out = render([make()] * 3, start=9)
    assert [line[:4] for line in out.splitlines() if re.match(r" ?\d+\. ", line)] == [" 9. ", "10. ", "11. "]
    assert out.splitlines()[1].startswith("    Ann Lee")  # indented under the widest number


def test_summary():
    ps = [make(venue="NeurIPS"), make(), make(year=2023), make(), make(venue="Nature", year=2020),
          make(venue="arXiv (Cornell University)"), make(venue="arXiv (Cornell University)")]
    assert display.summary(ps) == "NeurIPS 2024 (1), ICLR 2023 (1), ICLR 2024 (2), arXiv 2024 (2), Nature 2020 (1)"


def test_rendering_is_fast():
    ps = [make(abstract="word diffusion " * 150, authors=many_authors(20))] * 25
    t = time.perf_counter()
    for _ in range(10):
        render(ps, query="diffusion model", color=True, hyperlinks=True, width=100)
    assert (time.perf_counter() - t) / 10 < 0.05  # well under a frame per page of results


# ---------------------------------------------------------------- HTML

def xss_paper(**kw):
    return make(title=XSS_TITLE, authors=['<img src=x onerror="alert(2)">'], abstract="<b>bold</b> diffusion",
                url="javascript:alert(3)", pdf="data:text/html,hi", page='https://a.org/"><script>x</script>', **kw)


def test_html_escapes_everything():
    out = display.as_html([xss_paper(citations=2), make()], query="diffusion")
    assert out.count("<script") == 1  # only the page's own script
    assert "<img" not in out and "<b>bold" not in out and "javascript:" not in out and "data:text" not in out
    assert "&lt;script&gt;alert(1)&lt;/script&gt; &amp; &quot;quotes&quot; <mark>Diffusion</mark>" in out
    assert 'onerror="' not in out and "&lt;img src=x onerror=&quot;alert(2)&quot;&gt;" in out
    assert "&lt;b&gt;bold&lt;/b&gt; <mark>diffusion</mark>" in out
    assert display.as_html([xss_paper()], title='</title><script>') .count("<script") == 1


def test_html_csp_allows_only_its_own_script():
    out = display.as_html([make()])
    script = re.search(r"<script>(.*?)</script>", out, re.S)[1]
    digest = base64.b64encode(hashlib.sha256(script.encode()).digest()).decode()
    csp = re.search(r'http-equiv="Content-Security-Policy" content="([^"]+)"', out)[1]
    assert f"script-src 'sha256-{digest}'" in csp and "default-src 'none'" in csp


def test_html_content():
    ps = [make(presentation="oral", citations=12), make(venue="CVPR", year=2023, abstract="", authors=[])]
    out = display.as_html(ps, query="diffusion")
    assert out.startswith("<!DOCTYPE html>") and out == display.as_html(ps, query="diffusion")  # deterministic
    assert "<title>Papers matching “diffusion”</title>" in out
    assert '<span class="cp-badge" style="background:#008787">ICLR 2024</span>' in out
    assert '<span class="cp-tag cp-oral">oral</span>' in out and "12 citations" in out
    assert f'<a href="{ps[0].pdf}" target="_blank" rel="noopener noreferrer">PDF</a>' in out
    assert '<a href="https://github.com/ann/dmb"' in out and "@inproceedings{lee2024diffusion," in out
    assert "prefers-color-scheme:dark" in out and "ICLR 2024 (1)" in out and "authors unknown" in out
    assert "0</span> of 0 papers" in display.as_html([])


def test_html_registered_as_export_format():
    assert export.FORMATS["html"] is export.as_html and export.EXTENSIONS[".html"] == "html"
    assert {fmt: ext for ext, fmt in export.EXTENSIONS.items()}["html"] == ".html"  # what downloads are named
    assert {fmt: ext for ext, fmt in export.EXTENSIONS.items()}["md"] == ".md"
    assert export.as_html([make()]) == display.as_html([make()])


def test_format_papers_passes_the_query_to_readable_formats():
    ps = [make()]
    assert export.format_papers("html", ps, "diffusion") == display.as_html(ps, query="diffusion")
    assert export.format_papers("text", ps, "diffusion") == export.as_text(ps, query="diffusion")
    for fmt in ("bibtex", "csv", "json", "jsonl", "md", "ris"):
        assert export.format_papers(fmt, ps, "diffusion") == export.FORMATS[fmt](ps)


def test_bibtex_unchanged_by_the_split():
    ps = [make(), make(), make(venue="Nature", authors=["Ann Lee"])]
    assert export.as_bibtex(ps) == "\n".join(export._bib_entries(ps))
    bib = export.as_bibtex(ps)
    assert bib.count("@inproceedings{lee2024diffusion,") == 1 and "@inproceedings{lee2024diffusionb," in bib
    assert "javascript" not in export.as_bibtex([xss_paper()]) + export.as_ris([xss_paper()])


def test_bib_keys_skip_filler_words():
    key = lambda title, authors=("Binchi Zhang",): export.bib_key(make(title=title, authors=list(authors)))
    assert key("Towards Certified Unlearning for Deep Neural Networks") == "zhang2024certified"
    assert key("On the Difficulty of Training") == "zhang2024difficulty" and key("A Simple Framework") == "zhang2024simple"
    assert key("With Limited Data: Learning") == "zhang2024limited" and key("Attention Is All You Need") == "zhang2024attention"
    assert key("X & Y") == "zhang2024paper" and key("Diffusion", ["Bo Wu Jr."]) == "wu2024diffusion"
    assert export.bib_key(make(title="Certified Unlearning for Deep Networks"), 2) == "lee2024certifiedunlearning"


def test_bib_key_is_the_same_in_every_export():
    """The user's case: alone, "Towards Certified Unlearning ..." was zhang2024towards; among other Zhang 2024
    "Towards ..." papers it became zhang2024towardsf. A key must not depend on what else is exported."""
    me = make(title="Towards Certified Unlearning for Deep Neural Networks", authors=["Binchi Zhang"], id="icml/me")
    others = [make(title=f"Towards {w} Learning", authors=["Wei Zhang"], id=f"icml/{w}")
              for w in ("Robust", "Fair", "Efficient", "Private", "Stable")]
    assert export._bib_keys([me]) == ["zhang2024certified"]
    assert export._bib_keys(others + [me])[-1] == "zhang2024certified"
    # Papers that do share a key each add their own next word, so a third or fourth one changes nothing
    a = make(title="Certified Unlearning for Deep Networks", authors=["Bo Zhang"], id="z/9")
    b = make(title="Certified Robustness of Transformers", authors=["Al Zhang"], id="z/1")
    c = make(title="Certified Training at Scale", authors=["Cy Zhang"], id="z/0")
    assert export._bib_keys([a, b]) == ["zhang2024certifiedunlearning", "zhang2024certifiedrobustness"]
    assert export._bib_keys([c, b, a] + others) [:3] == ["zhang2024certifiedtraining", "zhang2024certifiedrobustness",
                                                         "zhang2024certifiedunlearning"]


def test_bib_keys_are_unique_and_independent_of_order():
    import random
    words = ["Learning", "Learning Fast", "Learning Fast Models", "Learning Fast Models Today", "Learningfast Models",
             "Deep", "Deep Nets", "X"]
    ps = [make(title=t, authors=[a], year=y, id=f"{i}") for i, (t, a, y) in enumerate(
        (t, a, y) for t in words for a in ("Ann Lee", "Bo Lee") for y in (2023, 2024) for _ in range(2))]
    keys = export._bib_keys(ps)
    assert len(set(keys)) == len(ps)
    mine = dict(zip(map(id, ps), keys))
    for seed in range(5):
        shuffled = ps[:]
        random.Random(seed).shuffle(shuffled)
        assert dict(zip(map(id, shuffled), export._bib_keys(shuffled))) == mine
    assert max(map(len, keys)) <= len("lee2024learningfastmodels") + 1  # at most three title words, then b, c ...
    bib = export.as_bibtex(ps)
    assert bib.count("@inproceedings{") == len(ps) and export.as_ris(ps).count("ER  - ") == len(ps)


# ---------------------------------------------------------------- Markdown

def test_markdown():
    p = make(title="A [bracketed] *title*", url="https://x.org/a_(b)", presentation="spotlight", citations=3,
             abstract="Uses <script>x</script> & tricks with $x_i < y$. Code: https://github.com/ann/dmb.")
    md = export.as_md([p, xss_paper()])
    first, second = md.split("\n## 2. ")
    assert first.startswith("## 1. [A \\[bracketed\\] \\*title\\*](https://x.org/a_%28b%29)\n\n")
    assert "\n\nICLR 2024 · spotlight · 3 citations · Ann Lee, Bo Wu\n\n" in first
    assert "\n[PDF](https://proceedings.iclr.cc/x.pdf) · [Code](https://github.com/ann/dmb) · [Google Scholar](" in first
    # the abstract is a quote: no HTML gets through, math stays as written, no "Abstract" label or <details>
    assert "\n> Uses &lt;script>x&lt;/script> & tricks with $x_i < y$." in first
    assert "<details>" not in md and "Abstract" not in md and " \\\n" not in md
    assert second.startswith("\\<script\\>alert(1)\\</script\\> & \"quotes\" Diffusion\n")  # no link: unsafe URL
    assert "javascript:" not in md and not re.search(r"(?<![\\&])<(img|b>|script)", md)
    assert "\n> " not in export.as_md([p], abstracts=False)
    assert export.as_md([p, p], start=7).count("\n## 8. ") == 1 and export.as_md([p], start=7).startswith("## 7. ")
    many = export.as_md([make(authors=many_authors(14), abstract="")])
    assert "Author5 Name, Author6 Name, … Author13 Name (14 authors)" in many


# ---------------------------------------------------------------- Results

def test_results_behaves_like_a_list(tmp_path):
    ps = [make(), make(venue="CVPR", year=2023, title="Second"), make(title="Third", citations=4)]
    r = Results(ps, query="diffusion")
    assert isinstance(r, list) and r == ps and len(r) == 3 and r[1].title == "Second"
    head = r[:2]
    assert isinstance(head, Results) and head.query == "diffusion" and head == ps[:2]
    assert isinstance(r + ps, Results) and len(r + ps) == 6
    assert [p.title for p in r if p.year == 2023] == ["Second"]
    again = pickle.loads(pickle.dumps(r))
    assert again == r and again.query == "diffusion"
    assert repr(r).startswith("<Results: 3 papers; ICLR 2024 (2), CVPR 2023 (1)>\n1. [ICLR 2024] ")
    assert repr(Results()) == "<Results: 0 papers>"
    assert r.to_bibtex() == export.as_bibtex(ps) and r.to_markdown() == export.as_md(ps)


def test_results_html_and_save(tmp_path):
    r = Results([xss_paper(citations=1), make()] + [make(title=f"P{i}") for i in range(60)], query="diffusion")
    table = r._repr_html_()
    assert table.count("<tr>") == 51 and "Showing 50 of 62" in table and "<script" not in table
    assert "javascript:" not in table and "<mark>Diffusion</mark>" in table
    for name in ("x.bib", "x.html", "x.md", "x.csv", "x.json", "x.ris", "x.txt"):
        path = r.save(tmp_path / name)
        assert path.exists() and path.stat().st_size > 0
    page = (tmp_path / "x.html").read_text(encoding="utf-8")
    assert page.count("<article") == 62 and "<title>Papers matching “diffusion”</title>" in page
    assert r.save(tmp_path / "plain.out", fmt="bibtex").read_text(encoding="utf-8").startswith("@")
    with pytest.raises(ValueError):
        r.save(tmp_path / "x.docx")


def test_results_show_and_links(capsys):
    r = Results([make()], query="diffusion")
    r.show(style="compact")
    assert capsys.readouterr().out.startswith("1. [ICLR 2024] Diffusion Models Beat GANs")
    assert r.links() == [paper_links(r[0], search=False)]


def test_results_to_df():
    pd = pytest.importorskip("pandas")
    df = Results([make(), make(title="B")]).to_df()
    assert isinstance(df, pd.DataFrame) and list(df["title"]) == ["Diffusion Models Beat GANs", "B"]


def test_works_without_optional_fields():
    @dataclasses.dataclass
    class OldPaper:  # a Paper from before presentation/doi/citations existed
        venue: str
        year: int
        title: str
        authors: list
        abstract: str = ""
        track: str = "main"
        url: str = ""
        pdf: str = ""
        id: str = ""

        def to_dict(self):
            return dataclasses.asdict(self)

    old = OldPaper("ICML", 2020, "Old", ["A B"], url="https://proceedings.mlr.press/v119/a.html")
    assert render([old]).startswith("1. [ICML 2020] Old\n")
    assert "Old" in display.as_html([old]) and paper_links(old, search=False)[0][0] == "Paper"
    assert Results([old])._repr_html_().count("<tr>") == 2  # header and paper
