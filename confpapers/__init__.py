"""Find, read and cite ICML, NeurIPS, ICLR, CVPR, ICCV, ECCV and EMNLP papers by venue and year.

    import confpapers as cp
    ps = cp.papers("ICLR", 2024, query="diffusion")    # Results: a list of Paper that shows itself nicely
    ps.show(); ps.save("diffusion.html"); ps.to_df()
    cp.cited_by("LoRA: Low-Rank Adaptation of Large Language Models", venues="ICLR", years=2024)

Submodules load on first use, so importing confpapers (and starting the `confpapers` command) stays fast.
"""
from __future__ import annotations

import importlib

TYPE_CHECKING = False
if TYPE_CHECKING:  # the real import happens on first use
    from .display import Results

__all__ = ["papers", "cited_by", "references", "similar", "trend", "plot_trend", "citation_counts", "serve", "to_df",
           "Results", "paper_links", "Store", "Paper", "VENUES", "NotAvailable", "Ambiguous", "OverBudget"]
_LAZY = {"Store": "store", "Paper": "sources", "VENUES": "sources", "NotAvailable": "sources",
         "Ambiguous": "citations", "OverBudget": "citations", "Results": "display", "paper_links": "display"}
_SUBMODULES = {"citations", "cli", "display", "export", "plot", "sources", "store", "text", "web"}


def __getattr__(name: str):
    if name in _SUBMODULES:  # confpapers.store etc. work without importing them first
        return importlib.import_module(f".{name}", __name__)
    if name in _LAZY:
        value = getattr(importlib.import_module(f".{_LAZY[name]}", __name__), name)
        globals()[name] = value
        return value
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))


def _store(store):
    from .store import Store
    return store or Store()


def _venues(venues) -> list:
    """venues as a list; "all" (any case) means every venue."""
    vs = [] if venues is None else [venues] if isinstance(venues, str) else list(venues)
    if any(isinstance(v, str) and v.strip().lower() == "all" for v in vs):
        from .sources import VENUES
        return list(VENUES)
    return vs


def papers(venues=None, years=None, query: str = "", author: str = "", track=None, title_only: bool = False,
           limit: int | None = None, abstracts: bool = False, store=None, sort: str = "relevance",
           presentation=None) -> Results:
    """Papers matching every filter, best match first (newest first without a query). Venue-years named
    explicitly are downloaded on first use.

    venues: a name such as "ICLR" or "nips", a list of them, or "all". years: 2024, "2020-2023", "2019,2022-2024".
    query: words ANDed over title and abstract; "a phrase", OR, NOT, (...), pre*, -excluded and =exact work.
    author: one person, in any order; initials ("K. He") and missing middle names are fine.
    sort: relevance, year (newest first), oldest or title. presentation: "oral", "spotlight", "poster" or a list.
    abstracts=True reads missing abstracts from the papers' official pages (one request each).

    >>> papers("ICLR", "2022-2024", query="diffusion -video")
    >>> papers(["CVPR", "ECCV"], 2024, author="Kaiming He", presentation="oral")
    """
    from .display import Results
    from .store import papers as _papers
    found = _papers(_venues(venues), years, query, author, track, title_only, limit, abstracts, _store(store),
                    sort=sort, presentation=presentation)
    return Results(found, query=query, author=author)


def cited_by(paper, venues=None, years=None, query: str = "", local_only: bool = False, sort: str = "citations",
             refresh: bool = False, store=None, max_requests: int | None = 100) -> Results:
    """Papers citing `paper` (a title, DOI, arXiv id or OpenAlex id), most cited first, from OpenAlex.

    venues/years keep only citing papers from those conferences (downloaded on first use); local_only keeps
    citing papers from any stored conference; query keeps those whose title or abstract has every word.
    Raises Ambiguous (with .candidates) if the paper can't be pinned down, and OverBudget if the list would take
    more than max_requests OpenAlex requests (1 credit each; None for no limit) or more than are left today.

    >>> cited_by("LoRA: Low-Rank Adaptation of Large Language Models", venues="ICLR", years=2024)
    """
    from .citations import cited_by as _cited_by
    from .display import Results
    found = _cited_by(_store(store), paper, _venues(venues), years, query, local_only, sort, refresh,
                      max_requests=max_requests)[1]
    return Results(found, query=query)


def references(paper, venues=None, years=None, query: str = "", local_only: bool = False, sort: str = "citations",
               refresh: bool = False, store=None, max_requests: int | None = 100) -> Results:
    """Papers that `paper` cites, from its reference list in OpenAlex. Same arguments as cited_by."""
    from .citations import references as _references
    from .display import Results
    found = _references(_store(store), paper, _venues(venues), years, query, local_only, sort, refresh,
                        max_requests=max_requests)[1]
    return Results(found, query=query)


def similar(paper, venues=None, years=None, track=None, limit: int = 20, fetch: bool = True, store=None) -> Results:
    """Papers most like `paper`: a Paper, a stored paper's title or id, or any text such as your abstract.

    fetch=True first reads the abstract of a stored paper that has none (one request), which matches far better
    than its title alone.
    """
    from .display import Results
    found = _store(store).similar(paper, _venues(venues), years, track, limit, fetch=fetch)
    return Results(found)


def trend(query: str = "", venues=None, years=None, author: str = "", track=None, title_only: bool = False,
          presentation=None, store=None) -> list[tuple[str, int, int, int]]:
    """(venue, year, matching papers, all papers) per stored venue-year: how a topic grew.

    venues "all" means every venue. Venues without stored abstracts are matched on titles only; title_only=True
    compares like with like. Venue-years named explicitly are downloaded on first use.
    confpapers.export.trend_text(rows) prints them as a table, trend_csv(rows) as CSV, and plot_trend() draws them.
    """
    from .sources import venue_name
    from .text import parse_years
    s = _store(store)
    vs, ys = [venue_name(v) for v in _venues(venues)], parse_years(years)
    if vs and ys:
        s.ensure(vs, ys)
    return s.trend(query, vs, ys, author, track, title_only, presentation=presentation)


def plot_trend(query: str = "", venues=None, years=None, path=None, *, author: str = "", track=None,
               title_only: bool = False, metric: str = "share", theme: str = "dark", store=None):
    """Save a chart of trend(...) and return its Path: .svg (default name trend-<query>.svg in the current
    folder; animated in a browser), .html (chart and table) or .png (needs Chrome, Chromium, Edge or Brave).
    metric "share" (of all papers) or "count"; theme "dark" or "light".

    >>> plot_trend("diffusion", "all", "2016-2026", "diffusion.svg", title_only=True)
    """
    from . import plot
    rows = trend(query, venues, years, author, track, title_only, store=store)
    return plot.save_trend(rows, path or plot.default_name(query or author), query or author, metric=metric,
                           theme=theme, title_only=title_only)


def citation_counts(items, refresh: bool = False, store=None):
    """Set .citations (times cited, per OpenAlex) on each paper and return the papers. Free (OpenAlex's
    autocomplete costs no credits): one or two requests per paper, cached 7 days."""
    from .citations import citation_counts as _counts
    _counts(_store(store), items, refresh)
    return items


def serve(host: str = "127.0.0.1", port: int = 8765, store=None, open_browser: bool = True) -> None:
    """Browse the store in a local web page at http://host:port/ until Ctrl-C."""
    from .web import serve as _serve
    _serve(host, port, store, open_browser)


def to_df(items):
    """List of papers -> pandas DataFrame (needs pandas installed)."""
    import pandas as pd
    return pd.DataFrame([p.to_dict() for p in items])
