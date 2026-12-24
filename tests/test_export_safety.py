"""Exported files never carry terminal control or bidi characters from paper data."""
import re

import pytest

from confpapers import citations, export
from confpapers.sources import Paper

EVIL = "\x1b[2J\x07\x9b31m\u202e\u2066"
BAD = re.compile("[\x00-\x08\x0b-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]")


def hostile():
    return Paper(venue="ICML", year=2024, title="Evil" + EVIL + "Title", authors=["Ann" + EVIL + "Lee"],
                 abstract="Line one.\nSee https://github.com/a/b" + EVIL, url="https://x.org/a" + EVIL,
                 pdf="https://x.org/a.pdf" + EVIL, doi="10.1/x" + EVIL, track="main" + EVIL, presentation="oral")


@pytest.mark.parametrize("fmt", export.FORMATS)
def test_formats_are_clean(fmt):
    p = hostile()
    out = export.format_papers(fmt, [p], query="evil")
    assert not BAD.search(out), (fmt, BAD.findall(out))
    assert p.title == "Evil" + EVIL + "Title"  # the caller's paper is not changed


def test_plain_papers_pass_through_unchanged():
    p = Paper(venue="ICML", year=2024, title="Café: naïve\tBayes", abstract="a\nb", authors=["Zoë"])
    assert export._safe([p])[0] is p


def test_cited_by_scope_accepts_all():
    class S:
        def ensure(self, *a, **k):
            pass
    vs, ys = citations._scope(S(), "all", "2024", print)
    assert "ICML" in vs and "EMNLP-Findings" in vs and ys == [2024]
