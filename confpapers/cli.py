"""The `confpapers` command."""
from __future__ import annotations

import argparse
import os
import re
import sys
import time
from pathlib import Path

# Only the standard library is imported up front so that `confpapers --help` is instant; each command imports
# what it needs (requests, the store, citations, the web server) when it runs. These copies are checked against
# the real lists by the tests.
VENUES = ["ICML", "NeurIPS", "ICLR", "CVPR", "ICCV", "ECCV", "EMNLP", "EMNLP-Findings"]  # sources.VENUES
FORMATS = ["text", "json", "jsonl", "csv", "bibtex", "ris", "md", "html"]               # export.FORMATS
SORTS = ["relevance", "year", "oldest", "title"]                                       # store.SORTS
KINDS = ["oral", "spotlight", "poster"]                                                # Paper.presentation
PAGE = 25            # papers printed when no -n is given
ARXIV_DELAY = 15     # seconds between arxiv.org downloads (its robots.txt Crawl-delay)
MAX_COUNTS = 500     # --citations looks up each paper; more than this needs -n
# Paper titles, OpenAlex records and server messages come from third parties. Single pieces of them go through
# display.clean() before they are printed; as a backstop, logs and whole documents (exports, tables) lose control
# characters other than tab and newline, and bidi overrides, so they can't move the cursor or disguise text.
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]")


def Store():  # a lazy stand-in for store.Store; tests replace it
    from .store import Store
    return Store()


def log(msg: str) -> None:
    print(_CONTROL.sub(" ", str(msg)), file=sys.stderr, flush=True)


def _write(text: str, path: str | None) -> None:
    """A document to the file `path`, or to stdout."""
    text = _CONTROL.sub(" ", text)
    if path:
        Path(path).expanduser().write_text(text, encoding="utf-8")
    else:
        sys.stdout.write(text)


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
    """store.ensure, but with -v all the venue-years that don't exist (ICCV in even years ...) are one line."""
    import datetime
    last = datetime.date.today().year + 1
    if future := sorted(y for y in years or () if y > last):
        when = str(future[0]) if len(future) == 1 else f"{future[0]}-{future[-1]}"
        log(f"skipped {when}: no conference has papers online for years after {last}")
        years = [y for y in years if y <= last]
        if not years:
            return
    skipped = []
    try:
        store.ensure(venues, years, (lambda m: skipped.append(m) if m.startswith("skipped:") else log(m))
                     if all_venues else log, refresh=refresh)
    finally:
        if len(skipped) == 1:
            log(skipped[0])
        elif skipped:
            log(f"skipped {len(skipped)} venue-years that don't exist or have no open listing "
                "(ICCV is held in odd years, ECCV in even ones)")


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
    """Filters on stored papers: -a -t --title --exclude -P --sort (after a query and -v/-y)."""
    if author:
        p.add_argument("-a", "--author", default="", help='one person, in any order; initials work ("K. He")')
    p.add_argument("-t", "--track", nargs="+", help='e.g. main, demo, industry, "datasets and benchmarks"')
    p.add_argument("--title", action="store_true", help="match the query against titles only")
    p.add_argument("--exclude", action="append", metavar="WORD",
                   help='leave out papers with this word or "phrase" (repeatable); the same as -WORD in the query')
    p.add_argument("-P", "--presentation", nargs="+", choices=KINDS, metavar="KIND",
                   help="only papers presented as orals/spotlights (where the conference schedule says): "
                        + ", ".join(KINDS))
    if sort:
        p.add_argument("--sort", choices=SORTS, default="relevance",
                       help="order of results (default: relevance; newest first without a query)")


def _output_options(p, limit: str = f"how many papers to show (default: {PAGE}; all with -o or -f)") -> None:
    """-n -f -o and how printed papers look."""
    p.add_argument("-n", "--limit", type=count, metavar="N", help=limit)
    p.add_argument("-f", "--format", choices=FORMATS, metavar="FMT",
                   help=f"{', '.join(FORMATS)} (default: from -o's extension, else text)")
    p.add_argument("-o", "--output", metavar="FILE", help="write to a file; format follows the extension "
                                                          "(.html .md .bib .ris .csv .json .jsonl .txt)")
    g = p.add_mutually_exclusive_group()
    g.add_argument("--compact", dest="style", action="store_const", const="compact", default="cards",
                   help="one line per paper")
    g.add_argument("--full", dest="style", action="store_const", const="full",
                   help="whole abstracts, every link with its URL, and BibTeX keys")
    p.add_argument("--color", choices=["auto", "always", "never"], default="auto",
                   help="colours and clickable links (auto: on a terminal, unless NO_COLOR is set)")


def _openalex_options(p, what: str) -> None:
    """cited-by and references: papers from OpenAlex, cross-referenced with the store."""
    p.add_argument("paper", nargs="+", help="title, DOI, arXiv id/URL, or OpenAlex id (W...)")
    _scope_options(p, f"only {what} from these stored conferences", f"only {what} from these years")
    p.add_argument("-q", "--query", default="", help=f"only {what} whose title or abstract has all these words")
    p.add_argument("--local", action="store_true", help=f"only {what} from any conference stored locally")
    p.add_argument("--sort", choices=["citations", "year"], default="citations", help="default: most cited first")
    _output_options(p)
    p.add_argument("--refresh", action="store_true", help="ignore the cached list (kept 7 days)")
    p.add_argument("--max-requests", type=count, default=100, metavar="N",
                   help="most OpenAlex requests one citation list may take (1 credit each; default 100)")


# ---------------------------------------------------------------- finding and printing

def _scope(store, a) -> tuple[list[str], list[int]]:
    """Venues and years asked for. If both are named, downloads whichever are missing; a download that fails is
    reported and the rest is still searched."""
    venues, years = _venues(a.venue), _years(a)
    if venues and years:
        import requests
        try:
            _ensure(store, venues, years, _all(a.venue))
        except (requests.RequestException, RuntimeError):  # already logged by ensure
            have = store.synced()
            if not any((v, y) in have for v in venues for y in years):
                raise SystemExit(1)
    elif not store.synced():
        raise SystemExit("Nothing downloaded yet. Name a venue and a year, e.g. confpapers search diffusion -v ICLR "
                         "-y 2024, or download ahead with confpapers sync ICLR 2024")
    return venues, years


def _find(store, a, limit: int | None):
    """(papers to use, how many match in all): the best `limit` matches, or all of them with limit=None."""
    venues, years = _scope(store, a)
    args = (" ".join(a.query), venues, years, a.author, a.track, a.title)
    found = store.search(*args, limit, sort=a.sort, presentation=a.presentation)
    total = len(found) if limit is None or len(found) < limit else store.count(*args, presentation=a.presentation)
    if not total and a.presentation and not store.count("", venues, years, presentation=KINDS):
        log("note: no oral/spotlight information is stored for these venues and years. It comes from the "
            "conference schedules, where they mark it (mostly NeurIPS 2013+, ICML 2021+, ICLR 2018+, CVPR and "
            "ECCV 2024+). If a schedule has marked it since you downloaded, `confpapers sync VENUE YEAR "
            "--refresh` picks it up.")
    return found, total


def _flags(a) -> str:
    return (" -v " + " ".join(a.venue) if a.venue else "") + (" -y " + " ".join(a.year) if a.year else "")


def _missing_note(store, a, venues, years) -> None:
    if not a.query or a.title:
        return
    missing, total = store.missing_abstracts(venues, years, a.track)
    if missing:
        log(f"note: {missing:,} of {total:,} papers have no abstract stored yet, so only their titles were searched. "
            f"To fetch them: confpapers abstracts{_flags(a)}")


def _fmt(a) -> str:
    if a.format:
        return a.format
    if not a.output:
        return "text"
    from .export import EXTENSIONS
    fmt = EXTENSIONS.get(Path(a.output).suffix.lower())
    if not fmt:
        raise SystemExit(f"can't tell the format from {a.output!r}; add -f {'/'.join(FORMATS)}")
    return fmt


def _limit(a, default: int | None = PAGE) -> int | None:
    """-n, else a page when printing for reading, else everything (writing a file, or another format)."""
    if a.limit is not None:
        return a.limit
    return default if _fmt(a) == "text" and not a.output else None


def _emit(a, papers, query: str = "", author: str = "") -> None:
    """Write papers to -o, or print them: readable cards (or --compact/--full) on screen, else in -f's format."""
    fmt = _fmt(a)
    if fmt == "text" and not a.output:
        from .display import show
        show(papers, query=query, author=author, style=a.style, color=a.color)
        return
    from .export import format_papers
    _write(format_papers(fmt, papers, query, author), a.output)
    if a.output:
        log(f"wrote {len(papers):,} papers to {a.output}")


def _by_venue(rows) -> str:
    parts = [f"{v} {y} ({n:,})" for v, y, n, _ in rows if n]
    return ", ".join(parts[:8]) + (f", +{len(parts) - 8} more" if len(parts) > 8 else "") if len(parts) > 1 else ""


def _counts(store, papers) -> None:
    if len(papers) > MAX_COUNTS:
        raise SystemExit(f"error: --citations looks each paper up in OpenAlex; ask for at most {MAX_COUNTS} (-n)")
    from .citations import citation_counts
    citation_counts(store, papers, log=log)


# ---------------------------------------------------------------- commands

def cmd_search(store, a) -> None:
    found, total = _find(store, a, _limit(a))
    query = " ".join(a.query)
    venues, years = _venues(a.venue), _years(a)
    _missing_note(store, a, venues, years)
    if a.abstracts:
        _abstracts(store, found)
    if a.citations:
        _counts(store, found)
    _emit(a, found, query, a.author)
    if a.output:
        return
    spread = ""
    if len(found) == total:
        from .display import summary
        spread = summary(found) if len({(p.venue, p.year) for p in found}) > 1 else ""
    elif total <= 5000:  # how all the matches split up: cheap to count below a few thousand
        spread = _by_venue(store.trend(query, venues, years, a.author, a.track, a.title, presentation=a.presentation))
    if spread:
        log(f"by venue: {spread}")
    if len(found) < total:
        log(f"showing {len(found):,} of {total:,} (-n for more, -o papers.html to export)")
    else:
        log(f"{total:,} paper{'s' * (total != 1)}")


def cmd_sync(store, a) -> None:
    import requests

    from .text import parse_years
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


def _abstracts(store, papers) -> None:
    n = sum(not p.abstract or not p.authors for p in papers)
    if not n:
        return
    log(f"fetching {n:,} paper pages for missing abstracts/authors (Ctrl-C is safe; progress is kept) ...")
    t = time.time()
    filled, failed = store.fetch_abstracts(papers, progress=_progress)
    log(f"  got {filled:,} in {time.time() - t:.0f}s" + (f"; {failed:,} had none available" if failed else ""))


def cmd_abstracts(store, a) -> None:
    if not (a.venue or a.query or a.author):
        raise SystemExit("name a venue, a query or an author, e.g. confpapers abstracts -v CVPR -y 2024")
    papers, _ = _find(store, a, a.limit)
    _abstracts(store, papers)


def _pdf_name(folder: Path, p, arxiv: bool = False) -> Path:
    # File names come from web data: keep them to safe characters.
    slug = re.sub(r"[^\w-]+", "_", p.title).strip("_")[:90] or "paper"
    return folder / f"{p.venue}{p.year}_{slug}{'_arXiv' if arxiv else ''}.pdf"


def _download(url: str, dest: Path, told: set) -> bool:
    from urllib.parse import urlsplit

    import requests

    from . import sources
    from .display import clean
    try:
        data = sources.http_get(url).content
    except sources.Refused as e:  # the site is left alone for a while: say so once, not for every paper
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
        raise SystemExit('name a query, an author, a venue or a year, e.g. confpapers pdf "sparse autoencoder*" '
                         "-v icml -y 2024 -d ~/papers")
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
            log(f"downloading {len(todo)} from arXiv, {ARXIV_DELAY} s apart as arxiv.org asks "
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
    """cited-by and references."""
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
            f"; only the {fetched:,} most cited were fetched (the limit without an API key). Narrow with -y, "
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
        " (-n for more, -o file to export)" if len(shown) < len(found) else ""))


def cmd_similar(store, a) -> None:
    venues, years = _scope(store, a)
    text = " ".join(a.paper)
    seed = store.lookup(text)
    if seed:
        from .display import clean
        log(f"papers like: [{clean(seed.venue)} {seed.year}] {clean(seed.title)}")
        if not seed.abstract and seed.page:
            log("  reading its abstract first ...")
    else:
        log("no stored paper has that title or id, so papers are matched to the text itself")
    found = store.similar(seed or text, venues, years, a.track, a.limit if a.limit is not None else 20, fetch=True)
    if seed and not seed.abstract:
        log("  (couldn't get its abstract, so it was matched on its title alone, which is a weak signal)")
    if a.citations:
        _counts(store, found)
    _emit(a, found)
    if not a.output:
        log(f"{len(found)} similar paper{'s' * (len(found) != 1)} (-n for more)")


def cmd_trend(store, a) -> None:
    query = " ".join(a.query)
    if not query and not a.author:
        raise SystemExit("name a topic, e.g. confpapers trend diffusion -v ICLR NeurIPS -y 2020-2025")
    venues, years = _scope(store, a)
    rows = store.trend(query, venues, years, a.author, a.track, a.title, presentation=a.presentation)
    if not rows:
        raise SystemExit("nothing stored for those venues and years")
    from .export import trend_csv, trend_text
    csv = a.format == "csv" or (not a.format and a.output and Path(a.output).suffix.lower() == ".csv")
    _write(trend_csv(rows) if csv else trend_text(rows), a.output)
    if a.output:
        log(f"wrote {len(rows)} venue-years to {a.output}")
    missing, total = store.missing_abstracts(venues, years, a.track) if query and not a.title else (0, 0)
    if missing:
        log(f"note: {missing:,} of {total:,} papers have no abstract stored, so only their titles were matched; "
            "venues with abstracts match more often. For a fair comparison use --title, or fetch them: "
            f"confpapers abstracts{_flags(a)}")
    if a.plot is not None or a.open:
        from . import plot
        try:
            path = plot.save_trend(rows, a.plot or plot.default_name(query or a.author), query or a.author,
                                   metric="count" if a.count else "share", theme=a.theme, title_only=a.title,
                                   note="titles only where abstracts are missing" if missing else "")
        except (RuntimeError, ValueError) as e:  # no browser for a .png, ...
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
    print(f"{'venue':<15}{'year':<6}{'papers':>7}{'abstracts':>11}{'no authors':>12}{'oral/spot':>11}  source")
    for v, y, n, abs_, na, oral, spot, src in rows:
        talks = f"{oral}/{spot}" if oral or spot else "-"
        print(f"{v:<15}{y:<6}{n:>7}{abs_:>11}{na:>12}{talks:>11}  {src}")
    print(f"\n{sum(r[2] for r in rows):,} papers in {store.path}")
    print("coverage: " + ", ".join(f"{v} {FIRST_YEAR[v]}+" for v in VENUES))


def cmd_serve(store, a) -> None:
    from .web import serve  # lazy: keeps CLI startup fast
    try:
        serve(a.host, a.port, store, open_browser=not a.no_browser)
    except OSError as e:  # e.g. "port 8765 is already in use ..."
        raise SystemExit(f"error: {e.strerror or e}")


# ---------------------------------------------------------------- parser

EXAMPLES = """examples:
  confpapers search diffusion -v ICLR -y 2024            downloads ICLR 2024 the first time
  confpapers search -a "Kaiming He" -v all -y 2023-2025 --compact
  confpapers search "in-context learning" -v icml neurips -y 2024 -o icl.bib
  confpapers cited-by "LoRA: Low-Rank Adaptation of Large Language Models" -v iclr -y 2024
  confpapers similar "Denoising Diffusion Probabilistic Models" -v cvpr -y 2024
  confpapers trend "state space model" -v icml neurips iclr -y 2021-2025 --plot
  confpapers serve                                       browse in a local web page

Run `confpapers COMMAND -h` for a command's options."""

QUERY = ('words that must all appear in the title or abstract, stemmed (transformer also finds "transformers"). '
         '"a phrase", OR, NOT, (a OR b) and pre* work; -word or -"a phrase" excludes; =word matches exactly as '
         "written (=agentic doesn't find agent; =agentic* is a prefix; -=agentic excludes)")

QUERY_NOTES = """Quote the whole query when it has phrases or exclusions:
  confpapers search 'diffusion -video -"text to video"' -v iclr -y 2024
A word after a single - is left out of the results (-video). Options written
with their value attached still work when the value can't be a word: -vICML,
-y2024, -n50, -Poral, -fjson, and -a with a capital letter (-aKaiming; but
-attention excludes "attention"). Otherwise put a space after the option.
--exclude WORD always excludes."""


def parser() -> argparse.ArgumentParser:
    raw = argparse.RawDescriptionHelpFormatter
    ap = argparse.ArgumentParser(prog="confpapers", epilog=EXAMPLES, formatter_class=raw,
                                 description="Find, read and cite ICML, NeurIPS, ICLR, CVPR, ICCV, ECCV and EMNLP "
                                             "papers by venue and year.")
    ap.add_argument("--version", action=_Version)
    sub = ap.add_subparsers(dest="cmd", required=True, metavar="COMMAND")

    s = sub.add_parser("search", help="find papers; downloads the venue and year on first use", formatter_class=raw,
                       epilog=QUERY_NOTES,
                       description="Find papers. If both -v and -y are given, venue-years that aren't stored yet are\n"
                                   "downloaded first; otherwise only what is stored is searched.")
    s.add_argument("query", nargs="*", help=QUERY)
    _scope_options(s)
    _filter_options(s)
    _output_options(s)
    s.add_argument("--abstracts", action="store_true", help="fetch missing abstracts for the papers shown")
    s.add_argument("--citations", action="store_true", help="add citation counts from OpenAlex (free; cached 7 days)")
    s.set_defaults(run=cmd_search)

    s = sub.add_parser("cited-by", help="papers that cite a paper (from OpenAlex)",
                       description="Papers citing a paper, from OpenAlex's citation graph. -v/-y keep only citing "
                                   "papers from those conferences, e.g. which ICLR 2024 papers cite LoRA.")
    _openalex_options(s, "citing papers")
    s.set_defaults(run=cmd_citations)

    s = sub.add_parser("references", help="papers a paper cites (from OpenAlex)",
                       description="The reference list of a paper, from OpenAlex. -v/-y keep only references "
                                   "published at those conferences.")
    _openalex_options(s, "references")
    s.set_defaults(run=cmd_citations)

    s = sub.add_parser("similar", help="papers like a given paper or text",
                       description="Papers sharing the most distinctive words with a stored paper (its title "
                                   "counts most), or with any text such as your own abstract.")
    s.add_argument("paper", nargs="+", help="a stored paper's title or id, or any text such as your abstract")
    _scope_options(s)
    s.add_argument("-t", "--track", nargs="+", help='e.g. main, demo, industry, "datasets and benchmarks"')
    _output_options(s, "how many papers (default: 20)")
    s.add_argument("--citations", action="store_true", help="add citation counts from OpenAlex (free; cached 7 days)")
    s.set_defaults(run=cmd_similar)

    s = sub.add_parser("trend", help="how many papers match a topic, per venue and year", formatter_class=raw,
                       epilog=QUERY_NOTES,
                       description="A table of matching papers and their share of each venue-year: how a topic grew.\n"
                                   "Venues without stored abstracts are matched on titles; --title compares like\n"
                                   "with like.")
    s.add_argument("query", nargs="*", help=QUERY)
    _scope_options(s)
    _filter_options(s, sort=False)
    s.add_argument("-f", "--format", choices=["text", "csv"], help="default: from -o's extension, else text")
    s.add_argument("-o", "--output", metavar="FILE", help="write to a file (.csv for a spreadsheet)")
    s.add_argument("--plot", nargs="?", const="", metavar="FILE",
                   help="also save a chart (default: trend-QUERY.svg here): .svg (animated in a browser), .png "
                        "(needs Chrome, Chromium, Edge or Brave) or .html (chart and table)")
    s.add_argument("--theme", choices=["dark", "light"], default="dark", help="chart colours (default: dark)")
    s.add_argument("--count", action="store_true", help="chart paper counts instead of the share of all papers")
    s.add_argument("--open", action="store_true", help="save the chart as --plot does, then open it")
    s.set_defaults(run=cmd_trend)

    s = sub.add_parser("abstracts", help="fetch missing abstracts from the papers' official pages",
                       formatter_class=raw, epilog=QUERY_NOTES,
                       description="Read missing abstracts (and missing authors) of the matching papers from their\n"
                                   "official pages, one request each. Name a venue, a query or an author.\n"
                                   "Progress is saved as it goes, so Ctrl-C and rerunning is fine.")
    s.add_argument("query", nargs="*", help=QUERY)
    _scope_options(s)
    _filter_options(s)
    s.add_argument("-n", "--limit", type=count, metavar="N", help="at most this many papers (default: every match)")
    s.set_defaults(run=cmd_abstracts)

    s = sub.add_parser("pdf", help="download PDFs of matching papers", formatter_class=raw, epilog=QUERY_NOTES,
                       description=f"Download the PDFs of the first {PAGE} matches (-n for more) from the "
                                   "proceedings\nsites. Name a query, an author, a venue or a year. When there is no "
                                   "official\nPDF a script may fetch, the arXiv version is saved as ..._arXiv.pdf "
                                   f"(downloaded\n{ARXIV_DELAY} s apart, as arxiv.org asks). Files already in the "
                                   "folder are skipped.")
    s.add_argument("query", nargs="*", help=QUERY)
    _scope_options(s)
    _filter_options(s)
    s.add_argument("-n", "--limit", type=count, metavar="N", help=f"at most this many papers (default: {PAGE})")
    s.add_argument("-d", "--dir", default="papers", help="folder to save into (default: ./papers)")
    s.add_argument("--no-arxiv", action="store_true",
                   help="don't fall back to arXiv versions when the official PDF can't be downloaded")
    s.set_defaults(run=cmd_pdf)

    s = sub.add_parser("sync", help="download paper lists ahead of time")
    s.add_argument("venues", nargs="+", help=f"{', '.join(VENUES)}, or all")
    s.add_argument("years", help="2024, 2020-2023, or 2019,2022-2024")
    s.add_argument("--refresh", action="store_true",
                   help="download again even if stored (abstracts and authors fetched one by one are kept)")
    s.set_defaults(run=cmd_sync)

    s = sub.add_parser("status", help="show what is stored")
    s.set_defaults(run=cmd_status)

    s = sub.add_parser("serve", help="search and browse your papers in a local web page")
    s.add_argument("-p", "--port", type=int, default=8765, help="default: 8765")
    s.add_argument("--host", default="127.0.0.1", help="address to listen on (default: this computer only)")
    s.add_argument("--no-browser", action="store_true", help="don't open a browser tab")
    s.set_defaults(run=cmd_serve)
    return ap


# `-word`, `-"a phrase"` and `-=word` exclude from a query, but argparse would read `-video` as `-v ideo`. A leading
# space makes such words query text. A short option with its value attached stays an option when the value can't
# be a word: -vICML (a venue or all), -y2024, -n50, -Poral, -fjson, and -a followed by a capital letter (-aKaiming;
# -attention is a word). -n25 and -y2024 don't look like words anyway.
_EXCLUDE = re.compile(r"""-(?:[^\W\d_]{3,}[\w'-]*        # -video, -GANs
                             |\d[\w'-]*[^\W\d_][\w'-]*    # -3D
                             |".*                       # -"a phrase"
                             |=.+                       # -=agentic
                             |[^-].*\s.*)               # '-two words'
                       """, re.VERBOSE)
_QUERY_COMMANDS = {"search", "trend", "abstracts", "pdf", "similar"}
_VENUE_KEYS = {re.sub("[^A-Z]", "", v.upper()) for v in VENUES} | {"NIPS", "FINDINGS", "ALL"}  # + sources._ALIASES
_ATTACHED = {"v": lambda s: all(re.sub("[^A-Z]", "", x.upper()) in _VENUE_KEYS for x in s.split(",")),
             "y": re.compile(r"\d{4}[\d,.:-]*").fullmatch,
             "n": str.isdecimal,
             "P": KINDS.__contains__,
             "f": FORMATS.__contains__,
             "a": lambda s: s[:1].isupper()}


def _excluded(arg: str) -> bool:
    """Whether a command-line word is a query term to leave out (-video), not an option (-vICML)."""
    attached = _ATTACHED.get(arg[1:2])
    return bool(_EXCLUDE.fullmatch(arg)) and not (attached and attached(arg[2:]))


class _Version(argparse.Action):
    """--version, read from the installed package only when asked (keeps startup fast)."""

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
    if argv and argv[0] in _QUERY_COMMANDS:
        argv = argv[:1] + [" " + x if _excluded(x) else x for x in argv[1:]]
    a = parser().parse_args(argv)
    for name in ("query", "paper"):
        if isinstance(getattr(a, name, None), list):
            setattr(a, name, [x.strip() for x in getattr(a, name)])
    for word in filter(None, map(str.strip, getattr(a, "exclude", None) or [])):  # --exclude WORD is -WORD
        a.query.append("-" + (f'"{word}"' if " " in word and word[0] not in '"=' else word))
    import warnings
    warnings.showwarning = lambda m, *_, **__: log(f"warning: {m}")
    try:
        a.run(Store(), a)
    except KeyboardInterrupt:
        raise SystemExit("\nstopped")
    except BrokenPipeError:  # e.g. piped into head: stop quietly
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        raise SystemExit(1)
    except ValueError as e:  # bad venue or year names, OverBudget, ...
        raise SystemExit(f"error: {_CONTROL.sub(' ', str(e))}")
    except OSError as e:  # requests' errors, an -o, --plot or -d path that can't be written, ...
        msg = f"{e.filename}: {e.strerror}" if e.filename and e.strerror else str(e)
        raise SystemExit(f"error: {_CONTROL.sub(' ', msg)}")
    except Exception as e:
        import sqlite3
        if isinstance(e, sqlite3.OperationalError):
            raise SystemExit(f"error: {e}" + (" (check the query syntax)" if "fts5" in str(e) else ""))
        raise


if __name__ == "__main__":
    main()
