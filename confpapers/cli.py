"""The `confpapers` command."""
from __future__ import annotations

import argparse
import os
import re
import sys
import time
from pathlib import Path

# Only the standard library is imported at module level so `confpapers --help` stays instant; each command imports
# what it needs when it runs. These copies of the real lists are checked against them in the tests.
VENUES = ["ICML", "NeurIPS", "ICLR", "CVPR", "ICCV", "ECCV", "EMNLP", "EMNLP-Findings"]  # sources.VENUES
FORMATS = ["text", "json", "jsonl", "csv", "bibtex", "ris", "md", "html"]               # export.FORMATS
SORTS = ["relevance", "year", "oldest", "title"]                                       # store.SORTS
KINDS = ["oral", "spotlight", "poster"]                                                # Paper.presentation
PAGE = 25            # papers printed when no -n is given
ARXIV_DELAY = 15     # seconds between arxiv.org downloads (its robots.txt Crawl-delay)
MAX_COUNTS = 500     # --citations looks up each paper; more than this needs -n
EXPLAIN_WORDS = 6    # --explain lists this many of the words a term matched
MAX_ZOTERO = 500     # --zotero saves at most this many papers without --yes or -n
WIKI_MAX = 1000      # `wiki` adds at most this many matches unless -n says how many
# Paper titles, OpenAlex records and server messages come from third parties. Single fields go through
# display.clean() before printing; as a backstop, logs and whole documents lose control characters other than tab
# and newline, and bidi overrides, so they can't move the cursor or disguise text.
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]")


def Store():  # lazy stand-in for store.Store, which tests replace
    from .store import Store
    return Store()


def log(msg: str) -> None:
    print(_CONTROL.sub(" ", str(msg)), file=sys.stderr, flush=True)


def _write(text: str, path: str | None) -> None:
    """Write a document to `path`, or to stdout when path is empty or -."""
    text = _CONTROL.sub(" ", text)
    if path and path != "-":
        Path(path).expanduser().write_text(text, encoding="utf-8")
    else:
        sys.stdout.write(text)


def _wrote(a, what: str) -> None:
    if a.output and a.output != "-":
        log(f"wrote {what} to {a.output}")


def _offline(e: Exception) -> str:
    """A failed request in one line (urllib3's own messages run to several hundred characters)."""
    import requests

    from . import sources
    if isinstance(e, getattr(sources, "Unreachable", ())) or \
            not isinstance(e, (requests.ConnectionError, requests.Timeout)):
        return str(e)
    from urllib.parse import urlsplit
    url = getattr(getattr(e, "request", None), "url", None) or ""
    host = urlsplit(url).hostname or (m[1] if (m := re.search(r"host='([^']+)'", str(e))) else "the server")
    if isinstance(e, requests.Timeout):
        return f"{host} didn't answer in time"
    return f"can't reach {host} (no network connection?)"


def _is_offline() -> bool:
    """Whether --offline or CONFPAPERS_OFFLINE is set (sources.http_get then refuses every request)."""
    return os.environ.get("CONFPAPERS_OFFLINE", "").strip().lower() not in ("", "0", "false", "no")


def _needs_network(what: str) -> None:
    if _is_offline():
        raise SystemExit(f"error: offline mode: {what} needs the network")


def _progress(i: int, n: int) -> None:
    if sys.stderr.isatty():
        print(f"\r  {i}/{n}", end="\n" if i == n else "", file=sys.stderr, flush=True)
    elif i == n or i % 250 == 0:
        log(f"  {i}/{n}")


def _venues(values: list[str] | None) -> list[str]:
    from .sources import VENUES, venue_name
    names = [v for part in values or [] for v in part.split(",") if v]
    if any(v.lower() == "all" for v in names):
        return list(VENUES)
    return list(dict.fromkeys(venue_name(v) for v in names))


def count(text: str) -> int:
    n = int(text)
    if n < 0:
        raise argparse.ArgumentTypeError("must be 0 or more")
    return n


def _ensure(store, venues, years, all_venues: bool, refresh: bool = False) -> None:
    """store.ensure, but with -v all the venue-years that don't exist (ICCV in even years) are reported in one
    line."""
    import datetime
    last = datetime.date.today().year + 1
    if future := sorted(y for y in years or () if y > last):
        when = str(future[0]) if len(future) == 1 else f"{future[0]}-{future[-1]}"
        log(f"skipped {when}: no conference has papers online after {last}")
        years = [y for y in years if y <= last]
        if not years:
            return
    skipped = []
    try:
        store.ensure(venues, years, lambda m: skipped.append(m) if m.startswith("skipped:") else log(m),
                     refresh=refresh)
    finally:
        if all_venues and len(skipped) > 1:
            log(f"skipped {len(skipped)} venue-years that don't exist or have no open listing "
                "(ICCV is held in odd years, ECCV in even ones)")
        else:  # a few, not one per year before a venue's coverage starts
            for m in skipped[:3]:
                log(m)
            if len(skipped) > 3:
                log(f"skipped {len(skipped) - 3} more venue-years like these")


def _all(values) -> bool:
    return any(v.lower() == "all" for part in values or [] for v in part.split(","))


def _years(a) -> list[int]:
    from .text import parse_years
    return parse_years(a.year)


# ---------------------------------------------------------------- options shared by several commands

def _scope_options(p, venue_help: str = f"{', '.join(VENUES)}, or all", year_help: str = "2024, 2020-2023, or "
                   "2019,2022-2024") -> None:
    p.add_argument("-v", "--venue", nargs="+", metavar="V", help=venue_help)
    p.add_argument("-y", "--year", nargs="+", metavar="Y", help=year_help)


def _filter_options(p, author: bool = True, sort: bool = True) -> None:
    """Filters on stored papers: -a -t --title --exclude -P --sort."""
    if author:
        p.add_argument("-a", "--author", action="append", metavar="NAME",
                       help='an author, names in any order; initials work ("K. He"); repeat for papers by all of '
                            'them')
    p.add_argument("-t", "--track", nargs="+", help='track, e.g. main, demo, industry, "datasets and benchmarks"')
    p.add_argument("--title", action="store_true", help="match the query against titles only")
    p.add_argument("--exclude", action="append", metavar="WORD",
                   help='leave out papers with this word or "phrase" (repeatable); same as -WORD in the query')
    p.add_argument("-P", "--presentation", nargs="+", choices=KINDS, metavar="KIND",
                   help="only papers presented this way, where the conference schedule says: " + ", ".join(KINDS))
    if sort:
        p.add_argument("--sort", choices=SORTS, default="relevance",
                       help="order of results (default: relevance; newest first without a query)")


def _output_options(p, limit: str = f"how many papers to show (default: {PAGE}; all with -o or -f)",
                    default: str = "text") -> None:
    """-n -f -o and the style of printed papers."""
    p.add_argument("-n", "--limit", type=count, metavar="N", help=limit)
    p.add_argument("-f", "--format", choices=FORMATS, metavar="FMT",
                   help=f"{', '.join(FORMATS)} (default: from -o's extension, else {default})")
    p.add_argument("-o", "--output", metavar="FILE", help="write all matches to a file in the format of its extension "
                                                          "(.html .md .bib .ris .csv .json .jsonl .txt); "
                                                          "-o - writes -f's format to stdout")
    g = p.add_mutually_exclusive_group()
    g.add_argument("--compact", dest="style", action="store_const", const="compact", default="cards",
                   help="one line per paper")
    g.add_argument("--full", dest="style", action="store_const", const="full",
                   help="whole abstracts, every link with its URL, and BibTeX keys")
    p.add_argument("--color", choices=["auto", "always", "never"], default="auto",
                   help="colors and clickable links (auto: on a terminal, unless NO_COLOR is set)")


def _openalex_options(p, what: str) -> None:
    """Options of cited-by and references."""
    p.add_argument("paper", nargs="+", help="title, DOI, arXiv id/URL, or OpenAlex id (W...)")
    _scope_options(p, f"only {what} from these stored conferences", f"only {what} from these years")
    p.add_argument("-q", "--query", default="", help=f"only {what} whose title or abstract has all these words")
    p.add_argument("--local", action="store_true", help=f"only {what} from any conference stored locally")
    p.add_argument("--sort", choices=["citations", "year"], default="citations",
                   help="order of results (default: citations, most cited first)")
    _output_options(p)
    p.add_argument("--refresh", action="store_true", help="ignore the cached list (kept 7 days)")
    p.add_argument("--max-requests", type=count, default=100, metavar="N",
                   help="most OpenAlex requests one citation list may take (1 credit each; default: 100)")


def _refs_options(p) -> None:
    """--append --not-in --zotero --not-in-zotero --yes: what else to do with the papers."""
    p.add_argument("--append", metavar="BIB", help="add the papers a .bib file doesn't have yet, under unused keys; "
                                                   "the rest of the file is kept as is")
    p.add_argument("--not-in", action="append", metavar="BIB",
                   help="leave out papers a .bib file already has (same DOI, title or link); repeatable")
    p.add_argument("--zotero", nargs="?", const="", metavar="COLLECTION",
                   help="save the papers to Zotero (the running app, or zotero.org if ZOTERO_API_KEY is set), into "
                        "COLLECTION (a name or Parent/Child) or else the selected one")
    p.add_argument("--not-in-zotero", action="store_true",
                   help="leave out papers your Zotero library already has (Zotero 7's local API, or ZOTERO_API_KEY)")
    p.add_argument("--yes", action="store_true", help=f"let --zotero save more than {MAX_ZOTERO} papers")


# ---------------------------------------------------------------- finding and printing

def _scope(store, a) -> tuple[list[str], list[int]]:
    """Venues and years asked for. If both are named, downloads whichever are missing; a download that fails is
    reported and the rest is still searched."""
    venues, years = _venues(a.venue), _years(a)
    if venues and years and _is_offline():
        _not_downloaded(store, venues, years)
    elif venues and years:
        import requests
        try:
            _ensure(store, venues, years, _all(a.venue))
        except (requests.RequestException, RuntimeError):  # already logged by ensure
            have = store.synced()
            if not any((v, y) in have for v in venues for y in years):
                raise SystemExit(1)
    elif not store.synced():
        from . import tui
        if not tui.interactive() or _is_offline():
            raise SystemExit("error: nothing downloaded yet; run confpapers setup to choose conferences and years, "
                             "or name them: confpapers search diffusion -v ICLR -y 2024")
        log("Nothing is downloaded yet. Choose what to keep on this computer, then the search runs.")
        a.venue = a.year = None
        if not _setup(store, a, tips=False) or not store.synced():
            raise SystemExit(1)
    return venues, years


def _not_downloaded(store, venues, years) -> None:
    """Offline replacement for downloading: one line naming the venue-years in scope that aren't stored."""
    from .sources import NotAvailable, check_year
    have, missing = store.synced(), []
    for v in venues:
        for y in years:
            try:
                check_year(v, y)
            except NotAvailable:  # ICCV in even years and the like: nothing to download
                continue
            if (v, y) not in have:
                missing.append(f"{v} {y}")
    if missing:
        more = f" and {len(missing) - 4} more" if len(missing) > 4 else ""
        log(f"offline: skipped {', '.join(missing[:4])}{more}, not downloaded")


def _find(store, a, limit: int | None, offset: int = 0):
    """(papers, total matches): the best `limit` matches after the first `offset`, or all with limit=None."""
    venues, years = _scope(store, a)
    args = (" ".join(a.query), venues, years, a.author, a.track, a.title)  # a.author: "", a name or a list
    found = store.search(*args, limit, sort=a.sort, offset=offset, presentation=a.presentation)
    if (limit is None or len(found) < limit) and (found or not offset):  # the last page: no need to count
        total = offset + len(found)
    else:
        total = store.count(*args, presentation=a.presentation)
    if not total and a.presentation and not store.count("", venues, years, presentation=KINDS):
        log("note: no oral/spotlight information is stored for these venues and years. It comes from conference "
            "schedules that mark it (mostly NeurIPS 2013+, ICML 2021+, ICLR 2018+, CVPR and ECCV 2024+); "
            "`confpapers sync VENUE YEAR --refresh` picks up later additions.")
    return found, total


def _flags(a) -> str:
    return (" -v " + " ".join(a.venue) if a.venue else "") + (" -y " + " ".join(a.year) if a.year else "")


def _missing_note(store, a, venues, years) -> None:
    if not a.query or a.title:
        return
    missing, total = store.missing_abstracts(venues, years, a.track)
    if missing:
        log(f"note: {missing:,} of {total:,} papers have no abstract stored yet, so only their titles were searched; "
            f"fetch them with: confpapers abstracts{_flags(a)}")


def _fmt(a) -> str:
    if a.format:
        return a.format
    if not a.output or a.output == "-":
        return "text"
    from .export import EXTENSIONS
    fmt = EXTENSIONS.get(Path(a.output).suffix.lower())
    if not fmt:
        raise SystemExit(f"error: can't tell the format from {a.output!r}; add -f {'/'.join(FORMATS)}")
    return fmt


def _limit(a, default: int | None = PAGE) -> int | None:
    """-n, else one page when printing cards, else everything (writing a file, or another format)."""
    if a.limit is not None:
        return a.limit
    return default if _fmt(a) == "text" and not a.output else None


def _emit(a, papers, query: str = "", author="") -> None:
    """Write papers to -o, or print them: cards (or --compact/--full) for reading, else in -f's format."""
    fmt = _fmt(a)
    if fmt == "text" and not a.output:
        from .display import show
        show(papers, query=query, author=author, style=a.style, color=a.color)
        return
    from .export import format_papers
    _write(format_papers(fmt, papers, query, author), a.output)
    _wrote(a, f"{len(papers):,} papers")


def _zotero(fn, *args, **kw):
    """Call a zotero function, turning its errors into a one-line exit message."""
    from .zotero import ZoteroError
    try:
        return fn(*args, **kw)
    except ZoteroError as e:
        raise SystemExit(f"error: {_CONTROL.sub(' ', str(e))}")


def _filtering(a) -> bool:
    return bool(getattr(a, "not_in", None) or getattr(a, "not_in_zotero", False))


def _drop_known(a, papers: list) -> list:
    """--not-in and --not-in-zotero: the papers neither the .bib files nor the Zotero library have."""
    if not _filtering(a):
        return papers
    from . import refs
    entries = [e for bib in a.not_in or [] for e in refs.read_bib(bib)]  # a missing file is an error even with 0 papers
    n = len(papers)
    if papers and entries:
        papers = refs.missing(papers, entries)
    if papers and a.not_in_zotero:
        from . import zotero
        papers = _zotero(zotero.missing, papers)
    if len(papers) < n:
        where = " or ".join([*(a.not_in or []), *(["your Zotero library"] if a.not_in_zotero else [])])
        log(f"left out {n - len(papers):,} already in {where}")
    return papers


def _zotero_cap(a, papers: list) -> None:
    """Past MAX_ZOTERO papers, --zotero needs --yes or -n, so a stray flag on a big search can't flood the
    library."""
    if getattr(a, "zotero", None) is not None and len(papers) > MAX_ZOTERO and not a.yes and a.limit is None:
        raise SystemExit(f"error: --zotero would save {len(papers):,} papers; add --yes to save them all, or -n N "
                         "to save fewer")


def _save_refs(a, papers: list) -> None:
    """Run --append and --zotero after the papers are printed or written."""
    if getattr(a, "append", None):
        from .refs import append_bib
        added, _ = append_bib(a.append, papers)
        log(f"added {len(added):,} to {a.append} ({len(papers) - len(added):,} already there)")
    if getattr(a, "zotero", None) is not None:
        if not papers:
            return log("nothing to save to Zotero")
        from . import zotero
        from .display import clean
        saved = _zotero(zotero.save, papers, a.zotero or None)
        log(f"saved {saved.count:,} to {clean(saved.where)}")
        for p, why in saved.failed:
            log(f"  not saved: {clean(p.title)}: {clean(why)}")


def _by_venue(rows) -> str:
    parts = [f"{v} {y} ({n:,})" for v, y, n, _ in rows if n]
    return ", ".join(parts[:8]) + (f", +{len(parts) - 8} more" if len(parts) > 8 else "") if len(parts) > 1 else ""


def _counts(store, papers) -> None:
    if len(papers) > MAX_COUNTS:
        raise SystemExit(f"error: --citations looks up each paper in OpenAlex; use -n to ask for at most {MAX_COUNTS}")
    import requests

    from .citations import OverBudget, citation_counts
    try:
        citation_counts(store, papers, log=log)
    except (requests.RequestException, OverBudget) as e:
        log(f"warning: no citation counts: {_offline(e)}")


def _explain(store, a, venues, years) -> None:
    """--explain: log the words each query term matched in scope, with counts."""
    query = " ".join(a.query)
    if not query:
        return log("explain: no query words to explain")
    for term, words in store.explain(query, venues=venues, years=years, title_only=a.title, track=a.track,
                                     presentation=a.presentation, author=a.author or None, limit=None):
        line = ", ".join(f"{w} ({n:,})" for w, n in words[:EXPLAIN_WORDS]) or "no matches in these papers"
        if len(words) > EXPLAIN_WORDS:
            line += f", +{len(words) - EXPLAIN_WORDS} more"
        if len(words) > 1 and term[:1] not in "=-" and not term.endswith("*"):  # suggest =word to match only one
            word = term.strip('"')
            exact = f'="{word}"' if " " in word else f"={word}"
            line += f'; {exact} matches only "{word}"'
        log(f"explain: {term}: {line}")


# ---------------------------------------------------------------- commands

def cmd_search(store, a) -> None:
    limit, offset = _limit(a), a.offset
    if _filtering(a):  # every match, then those not in the .bib or Zotero yet, then the page asked for
        found, _ = _find(store, a, None)
        found = _drop_known(a, found)
        total, found = len(found), found[offset:None if limit is None else offset + limit]
    else:
        found, total = _find(store, a, limit, offset)
    _zotero_cap(a, found)
    query = " ".join(a.query)
    venues, years = _venues(a.venue), _years(a)
    if a.explain:
        _explain(store, a, venues, years)
    _missing_note(store, a, venues, years)
    if a.abstracts:
        _abstracts(store, found)
    if a.citations:
        _counts(store, found)
    _emit(a, found, query, a.author)
    _save_refs(a, found)
    if not a.output:
        spread = ""
        if len(found) == total:
            from .display import summary
            spread = summary(found) if len({(p.venue, p.year) for p in found}) > 1 else ""
        elif total <= 5000 and not _filtering(a):  # the split of all matches; cheap below a few thousand
            spread = _by_venue(store.trend(query, venues, years, a.author, a.track, a.title,
                                           presentation=a.presentation))
        if spread:
            log(f"by venue: {spread}")
        if offset and found:
            log(f"showing {offset + 1:,}-{offset + len(found):,} of {total:,}")
        elif len(found) < total:
            log(f"showing {len(found):,} of {total:,} (-n for more, -o papers.html to export)")
        else:
            log(f"{total:,} paper{'s' * (total != 1)}")
    if not total and not sys.stdout.isatty():
        raise SystemExit(1)  # like grep, so scripts can tell


def cmd_sync(store, a) -> None:
    _needs_network("sync")
    import requests

    from .text import parse_years
    if not a.venues and a.years is None:
        return _update(store, a)
    if not a.venues or a.years is None:
        raise SystemExit("error: name venues and years (confpapers sync ICLR 2024), or nothing at all to update "
                         "what confpapers setup chose")
    venues, years = _venues(a.venues), parse_years(a.years)
    have = {} if a.refresh else store.synced()
    stored = [f"{v} {y} ({have[v, y][0]:,} papers)" for v in venues for y in years if (v, y) in have]
    if stored:
        log(f"already stored: {', '.join(stored) if len(stored) < 6 else f'{len(stored)} venue-years'} "
            "(--refresh to download again)")
    try:
        _ensure(store, venues, years, _all(a.venues), a.refresh)
    except (requests.RequestException, RuntimeError):  # ensure logged it and saved the rest
        raise SystemExit(1)


def _update(store, a) -> None:
    """sync with no arguments: download what setup chose that isn't stored, up to next year's conferences."""
    import requests

    from . import tui
    from .store import settings
    saved = settings().get("setup")
    if not saved:
        raise SystemExit("error: nothing chosen yet; run confpapers setup, or name venues and years: "
                         "confpapers sync ICLR 2024")
    venues, last = saved["venues"], tui.latest_year() + 1  # next year's lists can appear early
    years = tui.resolve_years(saved["years"], last)
    if not store.missing(venues, years, refresh=a.refresh):
        return log(f"up to date: {', '.join(venues)}, {tui.years_label(saved['years'], last - 1)}")
    if tui.interactive() and not a.refresh:
        if tui.download(store, venues, years, tips=False):
            raise SystemExit(1)
        return
    try:
        _ensure(store, venues, years, True, a.refresh)
    except (requests.RequestException, RuntimeError):  # ensure logged it and saved the rest
        raise SystemExit(1)


def _setup_choice(store, a):
    """(venues, saved form of the years) from -v and -y, the picker, or plain questions; None if the user quit."""
    from . import tui
    from .store import settings
    saved, last = settings().get("setup") or {}, tui.latest_year()
    if a.venue or a.year:
        venues = _venues(a.venue) if a.venue else saved.get("venues") or tui.DEFAULT_VENUES
        if not a.year:
            return venues, saved.get("years") or f"{last - 2}-"
        if [y.lower() for y in a.year] == ["all"]:
            return venues, "all"
        return venues, tui.years_spec(_years(a), last)
    if tui.interactive():
        return tui.pick(store, saved)
    if sys.stdin.isatty():
        return tui.ask(store, saved)
    raise SystemExit("error: outside a terminal, name the conferences and years: "
                     "confpapers setup -v icml neurips iclr -y 2024-2026")


def _setup(store, a, tips: bool = True) -> bool:
    """Choose, save the choice, and download. False if the user quit."""
    import requests

    from . import tui
    from .store import save_settings
    choice = _setup_choice(store, a)
    if choice is None:
        return False
    venues, spec = choice
    save_settings(setup={"venues": venues, "years": spec})
    last = tui.latest_year()
    years = tui.resolve_years(spec, last)
    if tui.interactive():
        if tui.download(store, venues, years, tips=tips):
            raise SystemExit(1)
        return True
    log(f"downloading {', '.join(venues)}, {tui.years_label(spec, last)}")
    try:
        _ensure(store, venues, years, True)
    except (requests.RequestException, RuntimeError):  # ensure logged it and saved the rest
        raise SystemExit(1)
    return True


def cmd_setup(store, a) -> None:
    _needs_network("setup")
    _setup(store, a)


def _abstracts(store, papers) -> None:
    n = sum(not p.abstract or not p.authors for p in papers)
    if not n:
        return
    if _is_offline():
        return log(f"offline: {n:,} papers have no abstract or authors stored; not fetched")
    log(f"fetching {n:,} paper pages for missing abstracts and authors (progress is saved; Ctrl-C is safe) ...")
    t = time.time()
    filled, failed = store.fetch_abstracts(papers, progress=_progress)
    log(f"  got {filled:,} in {time.time() - t:.0f}s" + (f"; {failed:,} had none available" if failed else ""))


def cmd_abstracts(store, a) -> None:
    if not (a.venue or a.query or a.author):
        raise SystemExit("error: name a venue, a query or an author, e.g. confpapers abstracts -v CVPR -y 2024")
    _needs_network("fetching abstracts")
    papers, _ = _find(store, a, a.limit)
    _abstracts(store, papers)


def _pdf_name(folder: Path, p, arxiv: bool = False) -> Path:
    # titles come from the web: keep file names to safe characters
    slug = re.sub(r"[^\w-]+", "_", p.title).strip("_")[:90] or "paper"
    return folder / f"{p.venue}{p.year}_{slug}{'_arXiv' if arxiv else ''}.pdf"


def _download(url: str, dest: Path, told: set) -> bool:
    from urllib.parse import urlsplit

    import requests

    from . import sources
    from .display import clean
    try:
        data = sources.http_get(url).content
    except sources.Refused as e:  # the site is paused for a while: say so once, not for every paper
        if urlsplit(url).netloc not in told:
            told.add(urlsplit(url).netloc)
            log(f"  {clean(e)}")
        return False
    except requests.RequestException as e:
        log(f"  failed: {clean(url)}: {clean(e)}")
        return False
    if not data.startswith(b"%PDF"):
        return False
    tmp = dest.with_suffix(".part")
    tmp.write_bytes(data)
    tmp.rename(dest)
    return True


def cmd_pdf(store, a) -> None:
    if not (" ".join(a.query).strip() or a.author or a.venue or a.year):
        raise SystemExit('error: name a query, an author, a venue or a year, e.g. confpapers pdf "sparse autoencoder*" '
                         "-v icml -y 2024 -d ~/papers")
    _needs_network("downloading PDFs")
    from . import sources
    from .display import clean, safe_url
    papers, total = _find(store, a, a.limit if a.limit is not None else PAGE)
    folder = Path(a.dir).expanduser()
    folder.mkdir(parents=True, exist_ok=True)
    if len(papers) < total:
        log(f"downloading the first {len(papers)} of {total:,} (-n for more)")
    ok, retry, told = 0, [], set()
    for p in papers:
        if _pdf_name(folder, p).exists() or _pdf_name(folder, p, True).exists():
            ok += 1
        elif not p.pdf or "openreview.net" in p.pdf:  # OpenReview only serves PDFs to browsers
            retry.append(p)
        elif _download(p.pdf, _pdf_name(folder, p), told):
            ok += 1
            log(f"  {_pdf_name(folder, p).name}")
            time.sleep(0.5)
        else:
            retry.append(p)
    manual = retry
    if retry and not a.no_arxiv:
        import requests
        log(f"looking for arXiv versions of {len(retry)} paper{'s' * (len(retry) != 1)} ...")
        try:
            links = sources.arxiv_pdfs(retry)
        except requests.RequestException as e:
            log(f"  arXiv isn't answering ({clean(e)})")
            links = [""] * len(retry)
        manual = [p for p, url in zip(retry, links) if not url]
        todo = [(p, url) for p, url in zip(retry, links) if url]
        if len(todo) > 1:
            log(f"downloading {len(todo)} from arXiv, {ARXIV_DELAY} s apart as arxiv.org requests "
                f"(about {(len(todo) - 1) * ARXIV_DELAY // 60 + 1} min)")
        last = None
        for p, url in todo:
            if last is not None:
                time.sleep(max(0.0, last + ARXIV_DELAY - time.monotonic()))
            dest = _pdf_name(folder, p, arxiv=True)
            got = _download(url, dest, told)
            last = time.monotonic()
            if got:
                ok += 1
                log(f"  {dest.name}  (arXiv version; may differ from the camera-ready)")
            else:
                manual.append(p)
    log(f"{ok} of {len(papers)} PDFs in {folder}")
    if manual:
        log("open these in a browser:")
        for p in manual:
            log(f"  {clean(safe_url(p.pdf) or safe_url(p.url)) or '(no link)'}  {clean(p.title)}")


def cmd_citations(store, a) -> None:
    """Run cited-by or references."""
    from .citations import Ambiguous, cited_by, describe, references
    from .display import clean
    citing = a.cmd == "cited-by"
    _fmt(a)  # a bad -o fails before any request
    try:
        records, found, total, fetched = (cited_by if citing else references)(
            store, " ".join(a.paper), _venues(a.venue), a.year, a.query, a.local, a.sort, a.refresh, log,
            max_requests=a.max_requests)
    except Ambiguous as e:
        log(f"error: {clean(e)}")
        for w in e.candidates:
            log("  " + clean(describe(w)))
        raise SystemExit(1)
    log("paper: " + clean(describe(records[0])))
    if len(records) > 1:
        log(f"  OpenAlex also lists it as {', '.join(clean(describe(w)) for w in records[1:])}; "
            + ("citations are combined" if citing else "their references are combined"))
    if citing:
        ys = _years(a)
        window = f" from {min(ys) - 1}-{max(ys)}" if ys else ""
        log(f"{total:,} citing works{window} in OpenAlex" + (
            f"; only the {fetched:,} most cited were fetched (the limit without an API key); narrow with -y "
            "or set OPENALEX_API_KEY" if fetched < total else ""))
    else:
        log(f"{total:,} references in OpenAlex" + (f"; {fetched:,} of them have records" if fetched < total else ""))
    limit = _limit(a)
    shown = found[:limit] if limit is not None else found
    _emit(a, shown, a.query)
    if a.output:
        return
    from .display import summary
    if len({(p.venue, p.year) for p in found}) > 1:
        log(f"by venue: {summary(found)}")
    what = ("citing papers" if citing else "references") + (
        " in your filters" if a.venue or a.year or a.local or a.query else "")
    log(f"showing {len(shown):,} of {len(found):,} {what}" + (
        " (-n for more, -o papers.html to export)" if len(shown) < len(found) else ""))


def cmd_similar(store, a) -> None:
    venues, years = _scope(store, a)
    text = " ".join(a.paper)
    seed, online = store.lookup(text), not _is_offline()
    if seed:
        from .display import clean
        log(f"papers like: [{clean(seed.venue)} {seed.year}] {clean(seed.title)}")
        if not seed.abstract and seed.page and online:
            log("  reading its abstract first ...")
    else:
        log("no stored paper has that title or id, so papers are matched to the text itself")
    n = a.limit if a.limit is not None else 20
    found = store.similar(seed or text, venues, years, a.track, n * 5 + 50 if _filtering(a) else n, fetch=online)
    if seed and not seed.abstract:
        why = "couldn't get its abstract" if online else "offline: no abstract"
        log(f"  ({why}, so it was matched on its title alone, which is less reliable)")
    found = _drop_known(a, found)[:n]
    _zotero_cap(a, found)
    if a.citations:
        _counts(store, found)
    _emit(a, found)
    _save_refs(a, found)
    if not a.output:
        log(f"{len(found)} similar paper{'s' * (len(found) != 1)} (-n for more)")


def cmd_trend(store, a) -> None:
    query = " ".join(a.query)
    if not query and not a.author:
        raise SystemExit("error: name a topic, e.g. confpapers trend diffusion -v ICLR NeurIPS -y 2020-2025")
    venues, years = _scope(store, a)
    if a.explain:
        _explain(store, a, venues, years)
    rows = store.trend(query, venues, years, a.author, a.track, a.title, presentation=a.presentation)
    if not rows:
        raise SystemExit("error: nothing stored for these venues and years")
    from .export import trend_csv, trend_json, trend_text
    fmt = a.format or {".csv": "csv", ".json": "json"}.get(Path(a.output or "").suffix.lower(), "text")
    _write({"csv": trend_csv, "json": trend_json}.get(fmt, trend_text)(rows), a.output)
    _wrote(a, f"{len(rows)} venue-years")
    missing, total = store.missing_abstracts(venues, years, a.track) if query and not a.title else (0, 0)
    if missing:
        log(f"note: {missing:,} of {total:,} papers have no abstract stored, so only their titles were matched and "
            "venues with abstracts match more often; use --title to compare like with like, or fetch them with: "
            f"confpapers abstracts{_flags(a)}")
    if a.plot is not None or a.open:
        from . import plot
        label = query or ", ".join([a.author] if isinstance(a.author, str) else a.author)
        try:
            path = plot.save_trend(rows, a.plot or plot.default_name(label), label,
                                   metric="count" if a.count else "share", theme=a.theme, title_only=a.title,
                                   note="titles only where abstracts are missing" if missing else "")
        except (RuntimeError, ValueError) as e:  # e.g. no browser for a .png
            raise SystemExit(f"error: {e}")
        log(f"saved chart to {path}")
        if a.open:
            import webbrowser
            webbrowser.open(path.resolve().as_uri())


def cmd_status(store, a) -> None:
    from .sources import FIRST_YEAR
    rows = store.db.execute("SELECT venue, year, COUNT(*), SUM(abstract<>''), SUM(authors='[]'), "
                            "SUM(presentation='oral'), SUM(presentation='spotlight'), MAX(source) "
                            "FROM papers GROUP BY venue, year ORDER BY venue, year").fetchall()
    if a.format == "json":
        import json
        keys = ("venue", "year", "papers", "abstracts", "no_authors", "orals", "spotlights", "source")
        return _write(json.dumps([dict(zip(keys, r)) for r in rows], indent=2) + "\n", None)
    print(f"{'venue':<15}{'year':<6}{'papers':>7}{'abstracts':>11}{'no authors':>12}{'oral/spot':>11}  source")
    for v, y, n, abs_, na, oral, spot, src in rows:
        talks = f"{oral}/{spot}" if oral or spot else "-"
        print(f"{v:<15}{y:<6}{n:>7}{abs_:>11}{na:>12}{talks:>11}  {src}")
    print(f"\n{sum(r[2] for r in rows):,} papers in {store.path}")
    print("coverage: " + ", ".join(f"{v} {FIRST_YEAR[v]}+" for v in VENUES))


def _read(source: str) -> str:
    """Text of a file, or of stdin for -."""
    if source.strip() == "-":
        if sys.stdin.isatty():
            log("reading from stdin (end with Ctrl-D) ...")
        return sys.stdin.read()
    return Path(source).expanduser().read_text(encoding="utf-8-sig", errors="replace")


def _label(p) -> str:
    from .display import clean
    return f"[{clean(p.venue)} {p.year}] {clean(p.title)}"


def cmd_get(store, a) -> None:
    from . import refs
    from .display import clean
    ids = []
    for x in map(str.strip, a.ids):
        lines = _read("-").splitlines() if x == "-" else [x]
        ids += [s for s in map(str.strip, lines) if s and s[0] not in "#%"]
    if not ids:
        raise SystemExit("error: no ids given")
    papers, seen, unknown = [], set(), 0
    for x, p in zip(ids, refs.get(store, ids)):
        if p is None:
            unknown += 1
            kind, hint = refs.identify(x), ""
            if kind and kind[0] == "key" and len(several := refs.by_cite_key(store, x)) > 1:
                hint = f" ({len(several)} stored papers have this key, such as {_label(several[0])}; use an id or DOI)"
            elif not kind:
                hint = " (to look up titles, use confpapers cite)"
            log(f"not found: {clean(x)}{hint}")
        elif p.id not in seen:
            seen.add(p.id)
            papers.append(p)
    papers = _drop_known(a, papers)[:a.limit]
    _zotero_cap(a, papers)
    if a.abstracts:
        _abstracts(store, papers)
    _emit(a, papers)
    _save_refs(a, papers)
    if unknown:
        raise SystemExit(1)


def _report(m, strict: bool) -> None:
    """Log how a cite item matched, unless it matched exactly one paper."""
    from .display import clean
    q = clean(m.query)[:150] or "(no title)"
    if m.level == "exact":
        if m.candidates:
            log(f"same title in several venues: {q}\n  took [{clean(m.paper.venue)} {m.paper.year}]; also "
                + ", ".join(f"[{clean(p.venue)} {p.year}]" for p in m.candidates))
        return
    if m.level == "close" and not strict:
        log(f"close ({m.score:.0%}): {q}\n  -> {_label(m.paper)}")
        return
    log(f"not found{' (only a close match, left out by --strict)' * (m.level == 'close')}: {q}")
    for p in ([m.paper] if m.paper else []) + m.candidates:
        log(f"  maybe {_label(p)}")


def cmd_cite(store, a) -> None:
    from . import refs
    _fmt(a)  # a bad -o fails before anything else
    items = refs.parse_list(_read(a.source))
    if not items:
        raise SystemExit(f"error: no titles, ids or BibTeX entries in {'stdin' if a.source == '-' else a.source}")
    venues, years = _scope(store, a)
    matches = refs.resolve(store, items, venues=venues or None, years=years or None)
    use = {"exact"} if a.strict else {"exact", "close"}
    papers, keys = [], {}
    for m in matches:
        _report(m, a.strict)
        if m.level in use and m.paper.id not in keys:
            papers.append(m.paper)
            keys[m.paper.id] = m.key  # keep a .bib entry's own key so existing \cite{...} commands still work
    papers = _drop_known(a, papers)[:a.limit]
    _zotero_cap(a, papers)
    if a.format or a.output or not (a.append or a.zotero is not None):  # --append or --zotero alone print nothing
        if a.format or (a.output and a.output != "-"):
            fmt = _fmt(a)
        else:
            fmt = "bibtex"
        if fmt == "bibtex":
            _write(refs.bibtex(papers, [keys[p.id] for p in papers])[0], a.output)
            _wrote(a, f"{len(papers):,} entries")
        else:
            _emit(a, papers)
    _save_refs(a, papers)
    n = {level: sum(m.level == level for m in matches) for level in ("exact", "close", "none")}
    if a.strict:
        left = f" ({n['close']:,} close match{'es' * (n['close'] != 1)} left out by --strict)" if n["close"] else ""
        log(f"{n['exact']:,} exact, {n['close'] + n['none']:,} not found{left}")
    else:
        log(f"{n['exact']:,} exact, {n['close']:,} close, {n['none']:,} not found")
    if n["none"] or (a.strict and n["close"]):
        raise SystemExit(1)


def cmd_zotero(store, a) -> None:
    from . import zotero
    rows = zotero.status()
    for what, ok, details in rows:
        print(_CONTROL.sub(" ", f"{what + ':':<12}{'yes' if ok else 'no':<5}{details}"))
    if not any(ok for what, ok, _ in rows if what != "local API"):
        raise SystemExit(1)


def _home(path) -> str:
    """Path with the home folder written as ~."""
    path, home = Path(path), Path.home()
    return "~/" + path.relative_to(home).as_posix() if home in path.parents else str(path)


def cmd_wiki(store, a) -> None:
    from . import wiki
    if a.set_default and not a.dir and a.vault is None:
        raise SystemExit("error: --set-default saves the wiki named with --dir or --vault")
    if folder := next((w for w in a.query if os.sep in w and Path(w).expanduser().is_dir()), None):
        raise SystemExit(f"error: {folder} is a folder; name the wiki with --dir {folder} (words after `wiki` are a "
                         "search)")
    if a.lint and (a.query or a.ids):
        raise SystemExit("error: --lint checks a whole wiki; it takes no query or --id")
    try:
        root, why = wiki.choose(a.dir, a.vault)
    except wiki.VaultError as e:
        log(f"error: {e}" + (". Your vaults:" if e.vaults else ""))
        for v in e.vaults:
            log(f"  {v.name:<20} {_home(v)}")
        log("use --vault NAME (the wiki goes in its confpapers/ folder; NAME/folder for another) or --dir FOLDER")
        raise SystemExit(2)
    log(f"wiki: {_home(root)}" + (f" ({why})" if why else ""))
    if a.lint:
        problems = wiki.lint(root, store)
        for line in problems:
            print(_CONTROL.sub(" ", line))
        log(f"{len(problems)} problem{'s' * (len(problems) != 1)}" if problems else "no problems")
        _saved(a, root)
        if problems:
            raise SystemExit(1)
        return
    if a.abstracts:
        _needs_network("--abstracts")
    papers = [i for x in a.ids or [] for i in (wiki.ids(_read("-")) if x.strip() == "-" else [x.strip()])]
    query, total = " ".join(a.query), None
    if query or a.author or a.venue or a.year or a.presentation or a.track:
        found, total = _find(store, a, a.limit if a.limit is not None else WIKI_MAX + 1)
        if a.limit is None and total > WIKI_MAX:
            raise SystemExit(f"error: {total:,} papers match; add the best ones with -n N, or narrow the search")
        _missing_note(store, a, _venues(a.venue), _years(a))
        papers += found
    report = wiki.build(store, root, papers, query=(query + _flags(a)).strip() or None, similar_k=a.similar,
                        fetch=a.abstracts)
    log(report)
    _saved(a, root)
    if a.open:
        log(wiki.open_in_obsidian(root))
    if report.skipped or total == 0:  # like search and get: an id not found, or a search with no matches
        raise SystemExit(1)


def _saved(a, root) -> None:
    """Apply --set-default once the wiki has been written or checked."""
    if a.set_default:
        from .wiki import set_default
        log(f"saved {_home(root)} as the default wiki (in {_home(set_default(root))})")


def cmd_skill(store, a) -> None:
    from . import wiki
    if a.install is None and not a.user:
        sys.stdout.write(wiki.skill_text())
        return
    log(f"wrote {wiki.install_skill('~' if a.user else a.install)}")


def cmd_serve(store, a) -> None:
    from .web import serve
    from .wiki import locate
    try:
        # the default wiki (or the one this folder is in) first, then any --wiki, each once
        wikis = list(dict.fromkeys(Path(w).expanduser().resolve() for w in [locate(), *a.wiki]))
        serve(a.host, a.port or 8765, store, open_browser=not a.no_browser, wikis=wikis,
              try_next=0 if a.port else 20)  # a port asked for is the only one tried
    except OSError as e:  # e.g. "port 8765 is already in use ..."
        raise SystemExit(f"error: {e.strerror or e}")


# ---------------------------------------------------------------- parser

EXAMPLES = """examples:
  confpapers setup                                       choose conferences and years to download
  confpapers search diffusion -v ICLR -y 2024            downloads ICLR 2024 on first use
  confpapers search -a "Kaiming He" -v all -y 2023-2025 --compact
  confpapers search "in-context learning" -v icml neurips -y 2024 -o icl.bib
  confpapers cited-by "LoRA: Low-Rank Adaptation of Large Language Models" -v iclr -y 2024
  confpapers similar "Denoising Diffusion Probabilistic Models" -v cvpr -y 2024
  confpapers trend "state space model" -v icml neurips iclr -y 2021-2025 --plot
  confpapers cite reading-list.txt -o refs.bib           titles, ids or a .bib file to BibTeX
  confpapers wiki 'sparse autoencoder*' -v iclr -y 2025  add notes to a research wiki
  confpapers serve                                       browse in a local web page

Run `confpapers COMMAND -h` for a command's options."""

QUERY = ('words that must all appear in the title or abstract, stemmed (transformer also matches transformers); '
         '"a phrase", OR, NOT, (a OR b) and pre* work; -word or -"a phrase" excludes; =word matches exactly as '
         "written (=agentic doesn't match agent; =agentic* is a prefix; -=agentic excludes)")

EXPLAIN = "first list the words each query term matched, with counts (on stderr)"

CITE_NOTES = """examples:
  confpapers cite reading-list.txt -o refs.bib
  confpapers cite old.bib --strict -o clean.bib      keeps each entry's own key
  confpapers cite titles.txt --append paper/refs.bib --zotero Thesis
  confpapers cite - -v neurips -y 2017               reads the list from stdin"""

WIKI_NOTES = """The wiki used is the first of: --dir; --vault; the wiki the current folder is
in (or a parent of it); $CONFPAPERS_WIKI; the default saved with --set-default;
~/confpapers-wiki. Each run prints its path first on stderr.

examples:
  confpapers wiki 'sparse autoencoder*' -v icml neurips iclr -y 2023-2026
  confpapers similar ICLR-2025/42ef3308c230942d223c411adf182c88 -n 10 -f jsonl | confpapers wiki --id -
  confpapers wiki --abstracts          fetch the missing abstracts and refresh the notes
  confpapers wiki --lint               list what to fix; exit status 1 if anything
  confpapers wiki --vault Research --set-default --open    use an Obsidian vault from now on"""

QUERY_NOTES = """Quote the whole query when it has phrases or exclusions:
  confpapers search 'diffusion -video -"text to video"' -v iclr -y 2024
A word after a single - is left out of the results (-video). Options written
with their value attached still work when the value can't be a word: -vICML,
-y2024, -n50, -Poral, -fjson, and -a with a capital letter (-aKaiming; but
-attention excludes "attention"). Otherwise put a space after the option.
--exclude WORD always excludes."""


class _VenuesThenYears(argparse.Action):
    """sync's venues take every word when years is optional; a last word that reads as years goes to years."""

    def __call__(self, parser, namespace, values, option_string=None):
        values = list(values or [])
        if values and re.fullmatch(r"[\d,:.\s-]+", values[-1]):
            namespace.years = values.pop()
        setattr(namespace, self.dest, values)


class _KeepYears(argparse.Action):
    """Years given, or left as _VenuesThenYears found them."""

    def __call__(self, parser, namespace, values, option_string=None):
        if values is not None or getattr(namespace, self.dest, None) is None:
            setattr(namespace, self.dest, values)


def parser() -> argparse.ArgumentParser:
    raw = argparse.RawDescriptionHelpFormatter
    ap = argparse.ArgumentParser(prog="confpapers", epilog=EXAMPLES, formatter_class=raw,
                                 description="Find, read and cite ICML, NeurIPS, ICLR, CVPR, ICCV, ECCV and EMNLP "
                                             "papers by venue and year.")
    ap.add_argument("--version", action=_Version)
    ap.add_argument("--offline", action="store_true",
                    help="use only what is stored and never the network (also CONFPAPERS_OFFLINE=1)")
    sub = ap.add_subparsers(dest="cmd", required=True, metavar="COMMAND")

    s = sub.add_parser("setup", help="choose the conferences and years to keep, and download them",
                       description="Choose the conferences and years to keep on this computer, then download them. "
                                   "In a terminal it shows a picker; elsewhere, name them with -v and -y. The choice "
                                   "is saved, so confpapers sync with no arguments later adds new years.")
    _scope_options(s, year_help="2024, 2020-2026, or all")
    s.set_defaults(run=cmd_setup)

    s = sub.add_parser("search", help="find papers; downloads each venue-year on first use", formatter_class=raw,
                       epilog=QUERY_NOTES,
                       description="Find papers. If both -v and -y are given, venue-years that aren't stored yet are\n"
                                   "downloaded first; otherwise only what is stored is searched. A query of - is\n"
                                   "read from stdin. When nothing matches and the output isn't a terminal, the\n"
                                   "exit status is 1, as with grep.")
    s.add_argument("query", nargs="*", help=QUERY)
    _scope_options(s)
    _filter_options(s)
    _output_options(s)
    s.add_argument("--offset", type=count, default=0, metavar="N", help="skip the first N matches (to page with -n)")
    s.add_argument("--abstracts", action="store_true", help="fetch missing abstracts of the papers shown")
    s.add_argument("--citations", action="store_true", help="add citation counts from OpenAlex (free; cached 7 days)")
    s.add_argument("--explain", action="store_true", help=EXPLAIN)
    _refs_options(s)
    s.set_defaults(run=cmd_search)

    s = sub.add_parser("cited-by", help="list papers that cite a paper (from OpenAlex)",
                       description="Papers citing a paper, from OpenAlex's citation graph. -v/-y keep only citing "
                                   "papers from those conferences, e.g. which ICLR 2024 papers cite LoRA.")
    _openalex_options(s, "citing papers")
    s.set_defaults(run=cmd_citations)

    s = sub.add_parser("references", help="list the papers a paper cites (from OpenAlex)",
                       description="The reference list of a paper, from OpenAlex. -v/-y keep only references "
                                   "published at those conferences.")
    _openalex_options(s, "references")
    s.set_defaults(run=cmd_citations)

    s = sub.add_parser("similar", help="find papers similar to a paper or a text",
                       description="Papers sharing the most distinctive words with a stored paper (its title "
                                   "counts most), or with any text such as your own abstract.")
    s.add_argument("paper", nargs="+", help="a stored paper's title or id, or any text such as your abstract "
                                            "(- reads it from stdin)")
    _scope_options(s)
    s.add_argument("-t", "--track", nargs="+", help='track, e.g. main, demo, industry, "datasets and benchmarks"')
    _output_options(s, "how many papers (default: 20)")
    s.add_argument("--citations", action="store_true", help="add citation counts from OpenAlex (free; cached 7 days)")
    _refs_options(s)
    s.set_defaults(run=cmd_similar)

    s = sub.add_parser("get", help="show stored papers by id, DOI, URL, arXiv id or BibTeX key",
                       description="Stored papers by id (as in -f json), DOI, official paper URL (proceedings page or "
                                   "PDF, ACL Anthology, OpenReview), arXiv id or URL (where the store links it), or "
                                   "a BibTeX key as confpapers writes it (vaswani2017attention) when only one stored "
                                   "paper has it. Only the store is read. Ids not found are listed on stderr and the "
                                   "exit status is 1.")
    s.add_argument("ids", nargs="+", metavar="ID",
                   help="ids, DOIs, URLs or keys (- reads them from stdin, one per line)")
    _output_options(s, "at most this many papers (default: all of them)")
    s.add_argument("--abstracts", action="store_true", help="fetch missing abstracts of these papers")
    _refs_options(s)
    s.set_defaults(run=cmd_get)

    s = sub.add_parser("cite", help="turn a list of titles or ids, or a .bib file, into BibTeX", formatter_class=raw,
                       epilog=CITE_NOTES,
                       description="Match each line of a file (a title, id, DOI, URL or arXiv id) or each entry of a\n"
                                   ".bib file to a stored paper, and print BibTeX with each venue's official details.\n"
                                   "Exact: the same title ignoring case and punctuation, or the same id or link.\n"
                                   "Close: a near-identical title (a typo, a plural, a missing subtitle); used, and\n"
                                   "listed on stderr to check. Unmatched items are listed with likely papers, and\n"
                                   "the exit status is 1. Only the store is read.")
    s.add_argument("source", metavar="FILE", help="a text file with one item per line, a .bib file, or - for stdin")
    _scope_options(s, "only match titles to papers from these venues", "only match titles to papers from these years")
    s.add_argument("--strict", action="store_true", help="use exact matches only; close matches count as not found")
    _output_options(s, "at most this many papers", default="bibtex")
    _refs_options(s)
    s.set_defaults(run=cmd_cite)

    s = sub.add_parser("trend", help="count papers on a topic per venue and year, or chart them", formatter_class=raw,
                       epilog=QUERY_NOTES,
                       description="A table of matching papers and their share of each venue-year: how a topic grew.\n"
                                   "Venues without stored abstracts are matched on titles; --title compares like\n"
                                   "with like.")
    s.add_argument("query", nargs="*", help=QUERY)
    _scope_options(s)
    _filter_options(s, sort=False)
    s.add_argument("-f", "--format", choices=["text", "csv", "json"], help="default: from -o's extension, else text")
    s.add_argument("-o", "--output", metavar="FILE", help="write to a file (.csv for a spreadsheet, .json), or - for "
                                                          "stdout")
    s.add_argument("--explain", action="store_true", help=EXPLAIN)
    s.add_argument("--plot", nargs="?", const="", metavar="FILE",
                   help="also save a chart (default: trend-QUERY.svg here): .svg, .html (chart and table) or .png "
                        "(needs Chrome, Chromium, Edge or Brave)")
    s.add_argument("--theme", choices=["dark", "light"], default="dark", help="chart colors (default: dark)")
    s.add_argument("--count", action="store_true", help="chart paper counts instead of the share of all papers")
    s.add_argument("--open", action="store_true", help="save the chart as --plot does, then open it")
    s.set_defaults(run=cmd_trend)

    s = sub.add_parser("abstracts", help="fetch missing abstracts from the papers' official pages",
                       formatter_class=raw, epilog=QUERY_NOTES.replace(" -fjson,", ""),
                       description="Read missing abstracts (and missing authors) of the matching papers from their\n"
                                   "official pages, one request each. Name a venue, a query or an author.\n"
                                   "Progress is saved as it goes, so it is safe to stop and rerun.")
    s.add_argument("query", nargs="*", help=QUERY)
    _scope_options(s)
    _filter_options(s)
    s.add_argument("-n", "--limit", type=count, metavar="N", help="at most this many papers (default: every match)")
    s.set_defaults(run=cmd_abstracts)

    s = sub.add_parser("pdf", help="download PDFs of matching papers", formatter_class=raw,
                       epilog=QUERY_NOTES.replace(" -fjson,", ""),
                       description=f"Download the PDFs of the first {PAGE} matches (-n for more) from the "
                                   "proceedings\nsites. Name a query, an author, a venue or a year. When there is no "
                                   "official\nPDF a script may fetch, the arXiv version is saved as ..._arXiv.pdf "
                                   f"(downloaded\n{ARXIV_DELAY} s apart, as arxiv.org requests). Files already in the "
                                   "folder are skipped.")
    s.add_argument("query", nargs="*", help=QUERY)
    _scope_options(s)
    _filter_options(s)
    s.add_argument("-n", "--limit", type=count, metavar="N", help=f"at most this many papers (default: {PAGE})")
    s.add_argument("-d", "--dir", default="papers", help="folder to save into (default: ./papers)")
    s.add_argument("--no-arxiv", action="store_true",
                   help="don't fall back to arXiv versions when the official PDF can't be downloaded")
    s.set_defaults(run=cmd_pdf)

    s = sub.add_parser("wiki", help="add papers to a markdown research wiki, or check one",
                       formatter_class=raw, epilog=WIKI_NOTES,
                       description="Add papers to a research wiki of markdown notes: a note per paper in papers/,\n"
                                   "index.md, refs.bib and log.md, plus AGENTS.md and CLAUDE.md (the conventions an\n"
                                   "agent follows) when they're missing. Pages in wiki/ are never touched. Takes a\n"
                                   "query and the filters of search (every match; -n N for the best N), or --id;\n"
                                   "with neither it refreshes the wiki. Notes have Obsidian-style properties, so the\n"
                                   "wiki can live in an Obsidian vault (--vault). Nothing goes online but a first\n"
                                   "download of venue-years named with -v and -y, and --abstracts. The exit status\n"
                                   "is 1 if an id isn't stored or the search matches nothing.")
    s.add_argument("query", nargs="*", help=QUERY)
    g = s.add_mutually_exclusive_group()
    g.add_argument("--dir", metavar="DIR", help="the wiki's folder (created if needed)")
    g.add_argument("--vault", nargs="?", const="", metavar="NAME",
                   help="the confpapers/ folder of the Obsidian vault NAME (NAME/folder for another folder in it; "
                        "no NAME: your only vault). Put it after the query")
    s.add_argument("--set-default", action="store_true",
                   help="remember --dir or --vault as the wiki to use when none is named")
    s.add_argument("--open", action="store_true", help="open the wiki in Obsidian afterwards")
    _scope_options(s)
    _filter_options(s)
    s.add_argument("-n", "--limit", type=count, metavar="N",
                   help=f"add the best N matches (default: every match, at most {WIKI_MAX:,})")
    s.add_argument("--id", nargs="+", dest="ids", metavar="ID",
                   help="add these papers by id; - reads ids, or the JSON or JSON Lines of -f json/jsonl, from stdin")
    s.add_argument("--similar", type=count, default=5, metavar="K",
                   help="how many similar papers each note lists from the wiki, and from the rest of the store "
                        "(default: 5)")
    s.add_argument("--abstracts", action="store_true",
                   help="first fetch the wiki's missing abstracts from the papers' official pages (one request each)")
    s.add_argument("--lint", action="store_true",
                   help="check the wiki instead: broken [[links]], citation keys missing from refs.bib, orphan "
                        "pages, edited or stale notes (exit status 1 if any)")
    s.set_defaults(run=cmd_wiki)

    s = sub.add_parser("skill", help="print or install the Agent Skill for coding agents",
                       description="Print SKILL.md, the Agent Skill that teaches Claude Code (and other agents that "
                                   "read skills) to search, check and cite with confpapers, or install it.")
    g = s.add_mutually_exclusive_group()
    g.add_argument("--install", nargs="?", const=".", metavar="DIR",
                   help="write it to DIR/.claude/skills/confpapers/SKILL.md (default DIR: .)")
    g.add_argument("--user", action="store_true",
                   help="write it to ~/.claude/skills/confpapers/SKILL.md, for all your projects")
    s.set_defaults(run=cmd_skill, uses_store=False)

    s = sub.add_parser("sync", help="download paper lists ahead of time, or update what setup chose",
                       description="Download the paper lists of these venues and years, so later commands can work "
                                   "offline. With no arguments, download what confpapers setup chose that isn't "
                                   "stored yet, such as a new year. Venue-years already stored are skipped unless "
                                   "--refresh is given.")
    s.add_argument("venues", nargs="*", action=_VenuesThenYears, help=f"{', '.join(VENUES)}, or all")
    s.add_argument("years", nargs="?", action=_KeepYears, help="2024, 2020-2023, or 2019,2022-2024")
    s.add_argument("--refresh", action="store_true",
                   help="download again even if stored (abstracts and authors fetched one by one are kept)")
    s.set_defaults(run=cmd_sync)

    s = sub.add_parser("status", help="show what is stored",
                       description="List the stored venue-years with their paper, abstract and oral/spotlight counts.")
    s.add_argument("-f", "--format", choices=["text", "json"], default="text", help="output format (default: text)")
    s.set_defaults(run=cmd_status)

    s = sub.add_parser("zotero", help="check how papers can be saved to Zotero",
                       description="Check, without changing anything, the ways papers reach Zotero: the running "
                                   "Zotero app (for --zotero), its local API (for --not-in-zotero; Zotero 7, "
                                   "Settings > Advanced) and a zotero.org key (ZOTERO_API_KEY).")
    s.set_defaults(run=cmd_zotero, uses_store=False)

    s = sub.add_parser("serve", help="search and browse stored papers in a local web page",
                       description="Search and browse stored papers in a local web page, export the results, and add "
                                   "papers to Zotero or a wiki. Runs until Ctrl-C.")
    s.add_argument("-p", "--port", type=int, help="port (default: 8765, or the next free one)")
    s.add_argument("--host", default="127.0.0.1", help="address to listen on (default: this computer only)")
    s.add_argument("--no-browser", action="store_true", help="don't open a browser tab")
    s.add_argument("--wiki", action="append", default=[], metavar="DIR",
                   help="also let the page add papers to the wiki in DIR (repeatable); your default wiki is always "
                        "offered (see confpapers wiki -h)")
    s.set_defaults(run=cmd_serve)
    return ap


# `-word`, `-"a phrase"` and `-=word` exclude from a query, but argparse would read `-video` as `-v ideo`, so a
# leading space turns such words into query text. A short option with its value attached stays an option when the
# value can't be a word: -vICML (a venue or all), -y2024, -n50, -Poral, -fjson, and -a followed by a capital letter
# (-aKaiming; -attention is a word).
_EXCLUDE = re.compile(r"""-(?:[^\W\d_]{3,}[\w'-]*        # -video, -GANs
                             |\d[\w'-]*[^\W\d_][\w'-]*    # -3D
                             |".*                       # -"a phrase"
                             |=.+                       # -=agentic
                             |[^-].*\s.*)               # '-two words'
                       """, re.VERBOSE)
_QUERY_COMMANDS = {"search", "trend", "abstracts", "pdf", "similar", "wiki"}
_VENUE_KEYS = {re.sub("[^A-Z]", "", v.upper()) for v in VENUES} | {"NIPS", "FINDINGS", "ALL"}  # + sources._ALIASES
_ATTACHED = {"v": lambda s: all(re.sub("[^A-Z]", "", x.upper()) in _VENUE_KEYS for x in s.split(",")),
             "y": re.compile(r"\d{4}[\d,.:-]*").fullmatch,
             "n": str.isdecimal,
             "P": KINDS.__contains__,
             "f": FORMATS.__contains__,
             "a": lambda s: s[:1].isupper()}


def _excluded(arg: str) -> bool:
    """Whether a command-line word is a query exclusion (-video) rather than an option (-vICML)."""
    attached = _ATTACHED.get(arg[1:2])
    return bool(_EXCLUDE.fullmatch(arg)) and not (attached and attached(arg[2:]))


def _stdin() -> str:
    """Text on stdin, for a query or paper given as -."""
    if sys.stdin.isatty():
        log("reading from stdin (end with Ctrl-D) ...")
    text = " ".join(sys.stdin.read().split())
    if not text:
        raise SystemExit("error: - means read from stdin, but stdin was empty")
    return text


class _Version(argparse.Action):
    """--version, read from the package metadata only when asked, to keep startup fast."""

    def __init__(self, option_strings, dest, **kw):
        super().__init__(option_strings, dest, nargs=0, help="show the version and exit")

    def __call__(self, parser, namespace, values, option_string=None):
        from importlib.metadata import PackageNotFoundError, version
        try:
            v = version("confpapers")
        except PackageNotFoundError:
            v = "unknown"
        print(f"confpapers {v}")
        parser.exit()


def main(argv: list[str] | None = None) -> None:
    argv = sys.argv[1:] if argv is None else list(argv)
    offline = "--offline" in argv  # anywhere on the line, not only before the command
    argv = [x for x in argv if x != "--offline"]
    if argv and argv[0] in _QUERY_COMMANDS:
        argv = argv[:1] + [" " + x if _excluded(x) else x for x in argv[1:]]
    a = parser().parse_args(["--offline"] * offline + argv)
    for name in ("query", "paper"):
        if isinstance(getattr(a, name, None), list):
            setattr(a, name, [_stdin() if x.strip() == "-" else x.strip() for x in getattr(a, name)])
    if hasattr(a, "author"):  # "" for none, a name, or a list of names: papers by all of them
        names = list(dict.fromkeys(filter(None, map(str.strip, a.author or []))))
        a.author = names[0] if len(names) == 1 else names or ""
    for word in filter(None, map(str.strip, getattr(a, "exclude", None) or [])):  # --exclude WORD is -WORD
        a.query.append("-" + (f'"{word}"' if " " in word and word[0] not in '"=' else word))
    import warnings
    warnings.showwarning = lambda m, *_, **__: log(f"warning: {m}")
    was = os.environ.get("CONFPAPERS_OFFLINE")
    if a.offline:  # sources.http_get refuses every request while this is set
        os.environ["CONFPAPERS_OFFLINE"] = "1"
    try:
        a.run(Store() if getattr(a, "uses_store", True) else None, a)
    except KeyboardInterrupt:
        raise SystemExit("\nstopped")
    except BrokenPipeError:  # e.g. piped into head: stop quietly
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        raise SystemExit(1)
    except ValueError as e:  # e.g. a bad venue or year, OverBudget
        raise SystemExit(f"error: {_CONTROL.sub(' ', str(e))}")
    except OSError as e:  # requests' errors, or an -o, --plot or -d path that can't be written
        msg = f"{e.filename}: {e.strerror}" if e.filename and e.strerror else _offline(e)
        raise SystemExit(f"error: {_CONTROL.sub(' ', msg)}")
    except Exception as e:
        import sqlite3
        if isinstance(e, sqlite3.OperationalError):
            raise SystemExit(f"error: {e}" + (" (check the query syntax)" if "fts5" in str(e) else ""))
        raise
    finally:
        if a.offline and was is None:
            del os.environ["CONFPAPERS_OFFLINE"]
        elif a.offline:
            os.environ["CONFPAPERS_OFFLINE"] = was


if __name__ == "__main__":
    main()
