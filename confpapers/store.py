"""The local paper store: SQLite with a full-text index, filled from the proceedings sites on demand."""
from __future__ import annotations

import dataclasses
import json
import math
import os
import queue
import re
import sqlite3
import tempfile
import threading
import warnings
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Iterable
from urllib.parse import urlsplit

import requests

from . import sources
from .sources import VENUES, NotAvailable, Paper, venue_name
from .text import (_exact_pattern, _fold, clean_abstract, fts_query, has_exact, name_matches, name_tokens,
                   norm_title, parse_years, plain_letters, query_terms, split_exact, split_query, title_keys)

COLS = ["id", "venue", "year", "track", "title", "authors", "abstract", "url", "pdf", "page", "source"]
# The original layout (schema version 0). MIGRATIONS below bring it up to date.
SCHEMA = """
CREATE TABLE IF NOT EXISTS papers(
  rid INTEGER PRIMARY KEY, id TEXT UNIQUE NOT NULL, venue TEXT NOT NULL, year INTEGER NOT NULL,
  track TEXT, title TEXT NOT NULL, authors TEXT, abstract TEXT, url TEXT, pdf TEXT, page TEXT, source TEXT);
CREATE INDEX IF NOT EXISTS papers_vy ON papers(venue, year);
CREATE TABLE IF NOT EXISTS syncs(venue TEXT, year INTEGER, n INTEGER, at TEXT, PRIMARY KEY(venue, year));
CREATE VIRTUAL TABLE IF NOT EXISTS fts USING fts5(title, authors, abstract, content='papers', content_rowid='rid',
  tokenize='porter unicode61 remove_diacritics 2');
CREATE TRIGGER IF NOT EXISTS papers_ai AFTER INSERT ON papers BEGIN
  INSERT INTO fts(rowid, title, authors, abstract) VALUES (new.rid, new.title, new.authors, new.abstract); END;
CREATE TRIGGER IF NOT EXISTS papers_ad AFTER DELETE ON papers BEGIN
  INSERT INTO fts(fts, rowid, title, authors, abstract)
  VALUES ('delete', old.rid, old.title, old.authors, old.abstract); END;
CREATE TRIGGER IF NOT EXISTS papers_au AFTER UPDATE ON papers BEGIN
  INSERT INTO fts(fts, rowid, title, authors, abstract)
  VALUES ('delete', old.rid, old.title, old.authors, old.abstract);
  INSERT INTO fts(rowid, title, authors, abstract) VALUES (new.rid, new.title, new.authors, new.abstract); END;
"""
# MIGRATIONS[i] takes the database from version i to i + 1 (PRAGMA user_version). Append, never edit.
# New Paper fields need no migration: Store adds a column for each one it doesn't find.
MIGRATIONS = [
    [  # 1: title keys for by_title, an index for newest-first listings, and re-indexing only when text changes
        "DROP TRIGGER IF EXISTS papers_au",
        """CREATE TRIGGER papers_au AFTER UPDATE OF title, authors, abstract ON papers BEGIN
  INSERT INTO fts(fts, rowid, title, authors, abstract)
  VALUES ('delete', old.rid, old.title, old.authors, old.abstract);
  INSERT INTO fts(rowid, title, authors, abstract) VALUES (new.rid, new.title, new.authors, new.abstract); END""",
        "ALTER TABLE papers ADD COLUMN tkey TEXT",
        "UPDATE papers SET tkey = norm_title(title)",
        "CREATE INDEX papers_tkey ON papers(tkey)",
        "CREATE INDEX papers_yv ON papers(year DESC, venue)",
    ],
    [  # 2: venue-years whose download found no papers, so searches don't ask the site again every time
        "CREATE TABLE IF NOT EXISTS unavailable(venue TEXT, year INTEGER, reason TEXT, at TEXT, "
        "PRIMARY KEY(venue, year))",
    ],
    [  # 3: ligatures and other letters in another shape stored as plain letters, so "unified" finds "Uniﬁed", and
        # no "Abstract:" label in front of abstracts. Only rows that change are written; the trigger re-indexes them.
        "UPDATE papers SET title = plain_letters(title), authors = plain_letters(authors), "
        "abstract = clean_abstract(plain_letters(abstract)) WHERE title <> plain_letters(title) "
        "OR authors <> plain_letters(authors) OR abstract <> clean_abstract(plain_letters(abstract))",
    ],
]
RUNTIME_FIELDS = {"citations"}  # Paper fields that describe a lookup, not the paper; never stored
SORTS = ("relevance", "year", "oldest", "title")
# Venues served by the same site download one after another; different sites download at the same time.
_SITE = {"ICCV": "CVPR", "EMNLP-Findings": "EMNLP"}
# Words that say nothing about a paper's topic, ignored when looking for similar papers.
_STOP = frozenset("""a about above across after again against all also although among an and any approach are as at
based be been being between both but by can could do does doing done due each either et etc even ever every few for
from further given has have having here how however if in into is it its itself just less made make makes many may
method methods might more most much must new no nor not novel of often on once one only or other our out over own paper
per propose proposed rather same several should show shown shows since so some such than that the their them then there
these they this those though through thus to too towards toward under until up upon us use used uses using very via was
we well were what when where whether which while who whose why will with within without would yet you your""".split())


def home() -> Path:
    """Folder of the store: $CONFPAPERS_HOME, else ~/.confpapers."""
    return Path(os.environ.get("CONFPAPERS_HOME", "~/.confpapers")).expanduser()


def config_file() -> Path:
    return home() / "config.json"


def settings() -> dict:
    """The saved settings in <CONFPAPERS_HOME>/config.json: the default wiki, the setup choice. {} if none."""
    path = config_file()
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except ValueError:
        data = None
    if not isinstance(data, dict):
        raise ValueError(f"{path} isn't a JSON object; fix or delete it")
    return data


def save_settings(**changes) -> Path:
    """Save these settings, keeping the others. Returns the file's path."""
    path, data = config_file(), settings()
    data.update(changes)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".config.json.", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(json.dumps(data, indent=2, ensure_ascii=False) + "\n")
        os.replace(tmp, path)  # a crash never leaves half a file
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    return path


def _as_list(x) -> list:
    return [] if x is None else [x] if isinstance(x, (str, int)) else list(x)


def _venues(venues) -> list[str]:
    """Official venue names for a name or list of names; "all" (any case) means every venue."""
    names = _as_list(venues)
    if any(isinstance(v, str) and v.strip().lower() == "all" for v in names):
        return list(VENUES)
    return list(dict.fromkeys(map(venue_name, names)))


def _tidy(text: str, abstract: bool = False) -> str:
    """Text as it's stored: plain letters for ligatures and the like, and no "Abstract:" label on an abstract."""
    text = plain_letters(text)
    return clean_abstract(text) if abstract else text


def _names(author) -> list[list[str]]:
    """Name tokens for each person in author: a name, or a list of names that must all be among a paper's authors."""
    return [t for a in _as_list(author) if (t := name_tokens(a))]


def _recheck_after(year: int) -> timedelta:
    """How long to trust a download that found no papers: a day for last year onwards, as proceedings can appear
    any day; a week for older years."""
    return timedelta(days=1 if year >= datetime.now(timezone.utc).year - 1 else 7)


def _ago(at: datetime) -> str:
    s = (datetime.now(timezone.utc) - at).total_seconds()
    return ("just now" if s < 60 else f"{s // 60:.0f} min ago" if s < 3600 else f"{s // 3600:.0f} h ago"
            if s < 86400 else f"on {at:%Y-%m-%d}")


def _sql_default(f: dataclasses.Field) -> str:
    d = f.default_factory() if f.default_factory is not dataclasses.MISSING else f.default
    if d is dataclasses.MISSING or d is None:
        return "NULL"
    if isinstance(d, (bool, int, float)):
        return str(int(d) if isinstance(d, bool) else d)
    d = d if isinstance(d, str) else json.dumps(d)
    return "'" + d.replace("'", "''") + "'"


class Store:
    """The paper database at `path` (default: papers.db in home()), created and migrated as needed."""

    def __init__(self, path: str | Path | None = None):
        path = Path(path) if path else home() / "papers.db"
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self.db = sqlite3.connect(path, timeout=30)
        self.db.create_function("norm_title", 1, norm_title, deterministic=True)
        self.db.create_function("has_exact", 2, has_exact, deterministic=True)
        self.db.create_function("plain_letters", 1, plain_letters, deterministic=True)
        self.db.create_function("clean_abstract", 1, clean_abstract, deterministic=True)
        self.db.execute("PRAGMA temp_store=MEMORY")  # big result sets are sorted in memory, not in temp files
        self.db.execute("PRAGMA cache_size=-65536")  # up to 64 MB of pages
        if self.db.execute("PRAGMA journal_mode").fetchone()[0] != "wal":
            try:  # in WAL mode readers don't wait for writers, and commits are cheap
                self.db.execute("PRAGMA journal_mode=WAL")
            except sqlite3.OperationalError:  # another process is writing; try again next time
                pass
        if self.db.execute("PRAGMA journal_mode").fetchone()[0] == "wal":
            self.db.execute("PRAGMA synchronous=NORMAL")  # safe in WAL mode
        self.db.executescript(SCHEMA)
        self._migrate()
        self._columns()
        if self.db.execute("SELECT 1 FROM papers WHERE tkey IS NULL LIMIT 1").fetchone():
            with self.db:  # rows written before the tkey column existed
                self.db.execute("UPDATE papers SET tkey = norm_title(title) WHERE tkey IS NULL")

    def _migrate(self) -> None:
        if self.db.execute("PRAGMA user_version").fetchone()[0] >= len(MIGRATIONS):
            return
        self.db.execute("BEGIN IMMEDIATE")  # one process migrates; any other waits here, then finds it done
        try:
            version = self.db.execute("PRAGMA user_version").fetchone()[0]
            for i, steps in enumerate(MIGRATIONS[version:], version + 1):
                for sql in steps:
                    self.db.execute(sql)
                self.db.execute(f"PRAGMA user_version={i}")
            self.db.commit()
        except BaseException:
            self.db.rollback()
            raise

    def _columns(self) -> None:
        """Map Paper's fields to columns, adding a column for any field the table doesn't have yet."""
        fields = [f for f in dataclasses.fields(Paper) if f.name not in RUNTIME_FIELDS]
        have = {row[1] for row in self.db.execute("PRAGMA table_info(papers)")}
        for f in fields:
            if f.name not in have:
                try:
                    self.db.execute(f'ALTER TABLE papers ADD COLUMN "{f.name}" DEFAULT {_sql_default(f)}')
                except sqlite3.OperationalError as e:  # another process just added it
                    if "duplicate column" not in str(e):
                        raise
        self.cols = [f.name for f in fields]
        # Lists and dicts (such as authors) are stored as JSON.
        self._json = {f.name: f.default_factory for f in fields if f.default_factory is not dataclasses.MISSING}
        self._select = ",".join(f'p."{c}"' for c in self.cols)

    def _papers(self, rows: Iterable[tuple]) -> list[Paper]:
        cols, js, out = self.cols, self._json, []
        for row in rows:
            d = dict(zip(cols, row))
            for c, empty in js.items():
                d[c] = json.loads(d[c]) if d[c] else empty()
            out.append(Paper(**d))
        return out

    # ---- download

    def synced(self) -> dict[tuple[str, int], tuple[int, str]]:
        """{(venue, year): (papers, download time)} for every downloaded venue-year."""
        return {(v, y): (n, at) for v, y, n, at in self.db.execute("SELECT venue, year, n, at FROM syncs")}

    def sync(self, venue: str, year: int, refresh: bool = False) -> int:
        """Download one venue-year unless already stored. Returns the number of papers."""
        venue = venue_name(venue)
        have = self.synced().get((venue, year))
        if have and not refresh:
            return have[0]
        try:
            papers = sources.fetch(venue, year)
        except NotAvailable as e:
            self._unavailable(venue, year, e)
            raise
        return self._save(venue, year, papers)

    def _unavailable(self, venue: str, year: int, e: NotAvailable) -> None:
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO unavailable VALUES (?,?,?,?)",
                            (venue, year, str(e), datetime.now(timezone.utc).isoformat(timespec="seconds")))

    def _save(self, venue: str, year: int, papers: list[Paper]) -> int:
        have = self.synced().get((venue, year))
        if have and len(papers) < have[0] / 2:
            raise RuntimeError(f"{venue} {year}: refresh returned {len(papers)} papers but {have[0]} are stored; "
                               "keeping the stored ones")
        # Keep what this download may lack: abstracts and authors fetched one by one, and oral/spotlight labels and
        # DOIs when the schedule or a page didn't answer this time.
        keep = [c for c in ("abstract", "authors", "presentation", "doi") if c in self.cols]
        old: dict[str, dict] = {}
        for k, *values in self.db.execute(f"SELECT tkey, {','.join(keep)} FROM papers WHERE venue=? AND year=?",
                                          (venue, year)):
            got = old.setdefault(k, {})
            for c, v in zip(keep, values):
                got[c] = got.get(c) or (json.loads(v) if v and c in self._json else v)
        rows = []
        for p in papers:
            key = norm_title(p.title)
            for c, v in old.get(key, {}).items():
                if v and not getattr(p, c):
                    setattr(p, c, v)
            p.title, p.abstract = _tidy(p.title), _tidy(p.abstract or "", True)
            p.authors = list(map(_tidy, p.authors or []))
            rows.append([json.dumps(getattr(p, c), ensure_ascii=False) if c in self._json else getattr(p, c)
                         for c in self.cols] + [key])
        cols = ",".join(f'"{c}"' for c in self.cols + ["tkey"])
        with self.db:
            self.db.execute("DELETE FROM papers WHERE venue=? AND year=?", (venue, year))
            self.db.executemany(f"INSERT INTO papers({cols}) VALUES ({','.join('?' * (len(self.cols) + 1))})", rows)
            self.db.execute("INSERT OR REPLACE INTO syncs VALUES (?,?,?,?)",
                            (venue, year, len(papers), datetime.now(timezone.utc).isoformat(timespec="seconds")))
            self.db.execute("DELETE FROM unavailable WHERE venue=? AND year=?", (venue, year))
        return len(papers)

    def ensure(self, venues, years, log: Callable[[str], None] = lambda s: None, refresh: bool = False,
               done: Callable[[str, int, int | None], None] = lambda v, y, n: None) -> None:
        """Download whichever of these venue-years are missing (all of them with refresh).

        venues may be "all"; years anything parse_years reads. Venue-years that don't exist are logged and
        skipped. Different sites download in parallel. Failures are logged and, once the rest are saved, the
        first is raised. A venue-year that had no papers online is skipped for a day (a week if it is two or more
        years back) unless refresh is set. done(venue, year, papers) is called as each download finishes, with
        papers 0 if none were online and None if it failed.
        """
        todo = self.missing(venues, years, log, refresh)
        if not todo:
            return
        what = ", ".join(f"{v} {y}" for v, y in todo) if len(todo) < 6 else f"{len(todo)} venue-years"
        log(f"downloading {what} ...")
        error = None
        for v, y, result in _download(todo):
            try:
                if isinstance(result, BaseException):
                    raise result
                n = self._save(v, y, result)
                log(f"  {v} {y}: {n} papers")
                done(v, y, n)
            except NotAvailable as e:
                self._unavailable(v, y, e)
                log(f"skipped: {e}")
                done(v, y, 0)
            except Exception as e:
                log(f"  failed: {v} {y}: {e}")
                done(v, y, None)
                error = error or e
        if error:
            raise error

    def missing(self, venues, years, log: Callable[[str], None] = lambda s: None,
                refresh: bool = False) -> list[tuple[str, int]]:
        """The (venue, year) pairs ensure() would download, as it chooses them."""
        have, todo, now = self.synced(), [], datetime.now(timezone.utc)
        empty = {} if refresh else {(v, y): (reason, datetime.fromisoformat(at)) for v, y, reason, at in
                                    self.db.execute("SELECT venue, year, reason, at FROM unavailable")}
        for v in _venues(venues):
            for y in parse_years(years):
                if (v, y) in have and not refresh:
                    continue
                try:
                    sources.check_year(v, y)
                except NotAvailable as e:
                    log(f"skipped: {e}")
                    continue
                reason, at = empty.get((v, y), ("", None))
                if at and now - at < _recheck_after(y):
                    log(f"skipped: {reason} (checked {_ago(at)}; sync --refresh checks again)")
                    continue
                todo.append((v, y))
        return todo

    # ---- query

    def _scope(self, venues, years, track) -> tuple[list[str], list[int], list[str]]:
        return _venues(venues), parse_years(years), _as_list(track)

    def _where(self, query, venues, years, author, track, title_only, presentation=()) -> tuple[str, list, bool, bool]:
        """(SQL condition on papers p, its arguments, whether it needs fts joined, whether bm25 ranks the query)."""
        where, args, match = ["1"], [], []
        cols = "{title}" if title_only else "{title abstract}"
        text = "p.title" if title_only else "(p.title || ' ' || p.abstract)"
        query, exclude = split_query(plain_letters(query))
        query, exact = split_exact(query)
        if exact and re.search(r"(^|\s)(OR|NOT)(\s|$)|[()]", query):
            raise ValueError("=exact terms can't be mixed with OR, parentheses or a NOT after other words; use them "
                             "as plain words next to the rest of the query, and -word to leave a word out")
        if query and (q := fts_query(query)):
            match.append(f"{cols} : ({q})")
        for term in exact:  # the stemmed match finds candidates fast; has_exact() below keeps the exact ones
            star = "*" if term.endswith("*") else ""
            if q := fts_query(f'"{term.rstrip("*")}"{star}', True):
                match.append(f"{cols} : ({q})")
        ranked = bool(match)
        for names in _names(author):  # candidates only; _author_filter then checks that one author has all the names
            match.append("authors : (" + " AND ".join(f'"{t}"' + "*" * (len(t) == 1) for t in names) + ")")
        if match:
            where.append("fts MATCH ?")
            args.append(" AND ".join(f"({m})" for m in match))
        # Excluded words and phrases are taken as written; a (group) after NOT keeps its operators and parentheses.
        stemmed = [fts_query(t, plain=t[0] != "(") for t in exclude if not t.startswith("=")]
        if q := " OR ".join(filter(None, stemmed)):
            where.append("p.rid NOT IN (SELECT rowid FROM fts WHERE fts MATCH ?)")
            args.append(f"{cols} : ({q})")
        for term in exact:
            where.append(f"has_exact({text}, ?)")
            args.append(term)
        for t in exclude:
            if t.startswith("=") and (term := t[1:].rstrip("*").strip('"').strip() + "*" * t.endswith("*")) \
                    and term != "*":
                where.append(f"NOT has_exact({text}, ?)")
                args.append(term)
        for col, vals in (("venue", venues), ("year", years), ("track", track), ("presentation", presentation)):
            if vals:
                where.append(f"p.{col} IN ({','.join('?' * len(vals))})")
                args += vals
        return " AND ".join(where), args, bool(match), ranked

    @staticmethod
    def _author_filter(author) -> Callable[[list[str]], bool] | None:
        """Whether a paper's authors include every person named in author (a name or a list of names)."""
        people = _names(author)
        return (lambda authors: all(any(name_matches(n, a) for a in authors) for n in people)) if people else None

    @staticmethod
    def _checked(fn, query, *args):
        """fn(query, ...), with a query the index rejects raised as ValueError. fts_query already mends what it
        can without changing the meaning, so the query is not retried in another form."""
        try:
            return fn(query, *args)
        except sqlite3.OperationalError as e:
            if "fts5" not in str(e):
                raise
            raise ValueError(f"can't search for {query!r}: {e}") from None

    def search(self, query: str = "", venues=None, years=None, author: str | list[str] = "", track=None,
               title_only: bool = False, limit: int | None = None, *, sort: str = "relevance",
               offset: int = 0, presentation=None) -> list[Paper]:
        """Papers matching every filter: best match first, or newest first when there's no query.

        query: words ANDed over title and abstract; "a phrase", OR, NOT, (...), pre* and -excluded work. A paper
        titled exactly as the query, or as a "phrase" in it, comes first, then titles that start with it.
        author: one person's name, in any order; case, accents and initials ("K. He") are forgiven. A list of
        names keeps papers by all of them.
        sort: relevance, year (newest first), oldest or title. offset skips that many results (for paging).
        presentation: "oral", "spotlight" or "poster", or a list of them (where the conference schedule marks it).
        """
        if sort not in SORTS:
            raise ValueError(f"unknown sort {sort!r}; choose from {', '.join(SORTS)}")
        return self._checked(self._search, query, venues, years, author, track, title_only, limit, sort, offset,
                             _as_list(presentation))

    def _search(self, query, venues, years, author, track, title_only, limit, sort, offset, presentation) -> list[Paper]:
        venues, years, track = self._scope(venues, years, track)
        where, args, join, ranked = self._where(query, venues, years, author, track, title_only, presentation)
        rank = ["bm25(fts, 10, 1, 1)"] if ranked else []
        first, first_args = (self._title_first(query, venues, years, track, presentation)
                             if ranked and sort == "relevance" else ([], []))
        order = {"relevance": first + rank + ["p.year DESC"], "year": ["p.year DESC"] + rank,
                 "oldest": ["p.year"] + rank, "title": ["p.title COLLATE NOCASE", "p.year DESC"]}[sort]
        order += ["p.venue", "p.rid"]
        sql = (f"SELECT {self._select} FROM papers p {'JOIN fts ON fts.rowid = p.rid' if join else ''} "
               f"WHERE {where} ORDER BY {', '.join(order)}")
        keep = self._author_filter(author)
        if keep is None and (limit is not None or offset):
            sql += f" LIMIT {int(limit) if limit is not None else -1} OFFSET {int(offset)}"
        found = self._papers(self.db.execute(sql, args + first_args))
        if keep is not None:
            found = [p for p in found if keep(p.authors)]
            found = found[offset:offset + limit if limit is not None else None]
        return found

    def _title_first(self, query, venues, years, track, presentation) -> tuple[list[str], list]:
        """ORDER BY terms and their arguments that put papers titled exactly as the query (or a "phrase" in it)
        first and titles starting with it next, if such a paper is in scope; otherwise none, and bm25 ranks."""
        keys = title_keys(query)
        if not keys:
            return [], []
        where, args, *_ = self._where("", venues, years, "", track, False, presentation)
        found = [k for (k,) in self.db.execute(f"SELECT DISTINCT p.tkey FROM papers p WHERE p.tkey IN "
                                               f"({','.join('?' * len(keys))}) AND {where}", keys + args)]
        if not found:
            return [], []
        starts = " OR ".join(["instr(p.tkey, ?) = 1"] * len(found))
        return [f"CASE WHEN p.tkey IN ({','.join('?' * len(found))}) THEN 0 WHEN {starts} THEN 1 ELSE 2 END"], found * 2

    def count(self, query: str = "", venues=None, years=None, author: str | list[str] = "", track=None,
              title_only: bool = False, *, presentation=None) -> int:
        """How many papers search() would return, without building them."""
        if self._author_filter(author):
            return len(self.search(query, venues, years, author, track, title_only, presentation=presentation))
        return self._checked(self._count, query, venues, years, track, title_only, _as_list(presentation))

    def _count(self, query, venues, years, track, title_only, presentation) -> int:
        vs, ys, tr = self._scope(venues, years, track)
        where, args, join, _ = self._where(query, vs, ys, "", tr, title_only, presentation)
        if where == "1 AND fts MATCH ?":  # nothing but the query: the index alone can count
            return self.db.execute("SELECT COUNT(*) FROM fts WHERE fts MATCH ?", args).fetchone()[0]
        return self.db.execute(f"SELECT COUNT(*) FROM papers p {'JOIN fts ON fts.rowid = p.rid' if join else ''} "
                               f"WHERE {where}", args).fetchone()[0]

    def trend(self, query: str = "", venues=None, years=None, author: str | list[str] = "", track=None,
              title_only: bool = False, *, presentation=None) -> list[tuple[str, int, int, int]]:
        """(venue, year, matching papers, all papers) for each stored venue-year in scope: how a topic grew.

        Venues whose abstracts aren't stored are matched on titles only; title_only=True compares like with like.
        With presentation, both counts are of those papers only (e.g. the share of orals on a topic).
        """
        vs, ys, tr = self._scope(venues, years, track)
        pr = _as_list(presentation)
        where, args, *_ = self._where("", vs, ys, "", tr, False, presentation=pr)
        totals = {(v, y): n for v, y, n in self.db.execute(
            f"SELECT venue, year, COUNT(*) FROM papers p WHERE {where} GROUP BY 1, 2", args)}
        if self._author_filter(author):
            hits = Counter((p.venue, p.year) for p in self.search(query, vs, ys, author, tr, title_only,
                                                                  presentation=pr))
        else:
            hits = self._checked(self._trend, query, vs, ys, tr, title_only, pr)
        rank = {v: i for i, v in enumerate(VENUES)}
        return sorted(((v, y, hits.get((v, y), 0), n) for (v, y), n in totals.items()),
                      key=lambda r: (rank.get(r[0], len(rank)), r[0], r[1]))

    def _trend(self, query, venues, years, track, title_only, presentation) -> dict[tuple[str, int], int]:
        where, args, join, _ = self._where(query, venues, years, "", track, title_only, presentation)
        return {(v, y): n for v, y, n in self.db.execute(
            f"SELECT p.venue, p.year, COUNT(*) FROM papers p {'JOIN fts ON fts.rowid = p.rid' if join else ''} "
            f"WHERE {where} GROUP BY 1, 2", args)}

    def explain(self, query: str, *, venues=None, years=None, title_only: bool = False, track=None,
                presentation=None, author=None, limit: int | None = 10) -> list[tuple[str, list[tuple[str, int]]]]:
        """The words each query term matched in the matching papers, with how many papers have each, most first.

        The index matches stems, so explain("transformer") gives
        [("transformer", [("transformer", 812), ("transformers", 301), ("transformation", 34)])]. An =exact term
        matches only itself (with a trailing *, the words starting with it); a "phrase" is counted as a whole.
        Words are in lower case without accents. limit: how many words per term (None for all).
        """
        return self._checked(self._explain, query, venues, years, title_only, track, presentation, author, limit)

    def _explain(self, query, venues, years, title_only, track, presentation, author, limit):
        query = plain_letters(query or "")
        terms = {t: re.findall(r"[^\W_]+", _fold(t)) for t in query_terms(query)}  # term -> its words
        if not terms:
            return []
        vs, ys, tr = self._scope(venues, years, track)
        where, args, join, _ = self._where(query, vs, ys, author, tr, title_only, _as_list(presentation))
        text = "p.title" if title_only else "p.title || ' ' || coalesce(p.abstract, '')"
        keep = self._author_filter(author)
        texts = [_fold(t) for t, a in self.db.execute(
            f"SELECT {text}, p.authors FROM papers p {'JOIN fts ON fts.rowid = p.rid' if join else ''} WHERE {where}",
            args) if not keep or keep(json.loads(a or "[]"))]
        # A word in the text matches a query word if their stems are the same (for pre*, if its stem starts with the
        # query word's). Words with a stem start with it, but for its last letter: happy -> happi, hoping -> hope.
        target = self._stems(sorted({w for t, ws in terms.items() if t[0] != "=" for w in ws}))
        heads = {s[:-1] if len(s) > 2 and s[-1] in "ie" else s for s in target.values()}
        seen = [set() for _ in texts]
        if heads:
            find = re.compile(r"(?<![^\W_])(?:" + "|".join(map(re.escape, sorted(heads, key=len, reverse=True)))
                              + r")[^\W_]*")
            seen = [set(find.findall(t)) for t in texts]
        stems = self._stems(sorted(set().union(*seen)))  # of every candidate word
        out = []
        for term, ws in terms.items():
            if term[0] == "=":  # matched as written; has_exact's pattern, with the rest of the last word if pre*
                pattern = _exact_pattern(term[1:].strip('"*') + "*" * term.endswith("*"))
                pattern = re.compile(pattern.pattern + r"\w*" * term.endswith("*"))
                found = Counter(f for t in texts for f in {" ".join(re.findall(r"\w+", m)) for m in pattern.findall(t)})
            else:
                last = len(ws) - 1 if term.endswith("*") else -1
                allowed = [{w for w, s in stems.items() if s == target[q] or (i == last and s.startswith(target[q]))}
                           for i, q in enumerate(ws)]
                found = Counter()
                if len(ws) == 1:
                    found.update(w for s in seen for w in s & allowed[0])
                elif all(allowed):
                    pattern = re.compile(r"(?<![^\W_])" + r"[\W_]+".join(
                        "(" + "|".join(sorted(map(re.escape, a), key=len, reverse=True)) + ")" for a in allowed)
                        + r"(?![^\W_])")
                    found.update(f for t, s in zip(texts, seen) if all(s & a for a in allowed)
                                 for f in {" ".join(g) for g in pattern.findall(t)})
            out.append((term, sorted(found.items(), key=lambda kv: (-kv[1], kv[0]))[:limit]))
        return out

    def lookup(self, text: str) -> Paper | None:
        """The stored paper whose id is `text` or whose title is `text` (ignoring case, accents and punctuation);
        the newest if several share the title. None if there's no such paper."""
        rows = self.db.execute(f"SELECT {self._select} FROM papers p WHERE p.id = ? OR p.tkey = ? "
                               "ORDER BY p.year DESC LIMIT 1", (text, norm_title(text) or None)).fetchall()
        return self._papers(rows)[0] if rows else None

    def similar(self, paper: Paper | str, venues=None, years=None, track=None, limit: int = 20, *,
                fetch: bool = False) -> list[Paper]:
        """Papers most like `paper`: a Paper, a stored paper's id or title, or any text (e.g. your own abstract).

        Ranks by the distinctive words they share with its title (which counts triple) and abstract.
        fetch=True first reads the abstract of a stored paper that has none from its official page (one request,
        saved to the store, and to `paper` itself if it's a Paper); if that fails, its title alone is used.
        Without fetch, nothing leaves this computer.
        """
        if isinstance(paper, str):
            paper = self.lookup(paper) or Paper("", 0, "", abstract=paper)
        if fetch and paper.id and paper.page and not paper.abstract:
            try:
                with warnings.catch_warnings():  # a refusing site or a dropped connection: carry on without it
                    warnings.simplefilter("ignore")
                    self.fetch_abstracts([paper])
            except Exception:  # the abstract only improves the ranking; never fail without it
                pass
        words = Counter(re.findall(r"\w+", (paper.abstract or "").lower()))
        for w in re.findall(r"\w+", paper.title.lower()):
            words[w] += 3
        words = Counter({w: n for w, n in words.items() if w not in _STOP and not w.isdigit() and len(w) > 1})
        key = norm_title(paper.title) if paper.title else None
        stored = bool(key and self.db.execute("SELECT 1 FROM papers WHERE tkey = ?", (key,)).fetchone())
        terms = self._distinctive(words, 12, stored) if words else []
        if not terms:
            return []
        vs, ys, tr = self._scope(venues, years, track)
        where, args, *_ = self._where("", vs, ys, "", tr, False)
        sql = (f"SELECT {self._select} FROM papers p JOIN fts ON fts.rowid = p.rid WHERE fts MATCH ? "
               f"AND p.tkey IS NOT ? AND {where} ORDER BY bm25(fts, 10, 1, 1), p.year DESC LIMIT {int(limit)}")
        match = "{title abstract} : (" + " OR ".join(f'"{w}"' for w in terms) + ")"
        return self._papers(self.db.execute(sql, [match, key] + args))

    def _tokens(self, words: list[str], sql: str) -> list[tuple]:
        """Rows of sql with words tokenized as the index does: temp.mlt_terms holds (term, doc, col, offset) for
        each token, doc being the word's position in words; temp.vocab is the index's (term, doc, cnt)."""
        db = self.db
        db.execute("CREATE VIRTUAL TABLE IF NOT EXISTS temp.mlt USING fts5(w, "
                   "tokenize='porter unicode61 remove_diacritics 2')")
        db.execute("CREATE VIRTUAL TABLE IF NOT EXISTS temp.mlt_terms USING fts5vocab(temp, mlt, 'instance')")
        db.execute("CREATE VIRTUAL TABLE IF NOT EXISTS temp.vocab USING fts5vocab(main, fts, 'row')")
        with db:  # writes only to the temp database, then releases the read lock
            db.execute("DELETE FROM temp.mlt")
            db.executemany("INSERT INTO temp.mlt(rowid, w) VALUES (?, ?)", enumerate(words))
            return db.execute(sql).fetchall()

    def _stems(self, words: list[str]) -> dict[str, str]:
        """Each word's stem, as the index stores it."""
        return {words[i]: s for i, s in self._tokens(words, "SELECT doc, term FROM temp.mlt_terms WHERE offset = 0")}

    def _distinctive(self, words: Counter, k: int, stored: bool) -> list[str]:
        """The k words with the highest weight times rarity in the index, one per stem."""
        listed = list(words)
        # (stem, which word, how many papers have it) for each word found in the index
        found = self._tokens(listed, "SELECT m.term, m.doc, v.doc FROM temp.mlt_terms m "
                                     "JOIN temp.vocab v ON v.term = m.term")
        n = self.db.execute("SELECT COUNT(*) FROM papers").fetchone()[0]
        best: dict[str, tuple[float, str]] = {}
        for stem, i, df in found:
            if df > max(n // 10, 10) or (stored and df < 2):  # too common to say much, or only in this paper
                continue
            score, word = best.get(stem, (0.0, listed[i]))
            w = words[listed[i]]
            best[stem] = (score + w * math.log(n / df), word if words[word] >= w else listed[i])
        return [w for _, w in sorted(best.values(), reverse=True)[:k]]

    def by_ids(self, ids: Iterable[str]) -> list[Paper]:
        """Stored papers with these ids (Paper.id), in the order given; unknown ids are left out."""
        ids, found = list(ids), {}
        for i in range(0, len(ids), 500):
            chunk = ids[i:i + 500]
            rows = self.db.execute(f"SELECT {self._select} FROM papers p WHERE p.id IN ({','.join('?' * len(chunk))})",
                                   chunk)
            found.update((p.id, p) for p in self._papers(rows))
        return [found[i] for i in ids if i in found]

    def by_title(self, venues=None, years=None, keys: set[str] | None = None) -> dict[str, Paper]:
        """Stored papers keyed by normalized title, optionally only those whose key is in keys. Newest wins."""
        vs, ys, _ = self._scope(venues, years, None)
        where, args, *_ = self._where("", vs, ys, "", [], False)
        sql = f"SELECT p.tkey, {self._select} FROM papers p WHERE {where}"
        if keys is None:
            batches = [self.db.execute(sql + " ORDER BY p.year DESC", args)]
        else:
            keys = list(keys)
            batches = (self.db.execute(f"{sql} AND p.tkey IN ({','.join('?' * len(chunk))}) ORDER BY p.year DESC",
                                       args + chunk) for chunk in (keys[i:i + 500] for i in range(0, len(keys), 500)))
        out: dict[str, Paper] = {}
        for rows in batches:
            for row in rows:
                if row[0] not in out:
                    out[row[0]] = self._papers([row[1:]])[0]
        return out

    def missing_abstracts(self, venues=None, years=None, track=None) -> tuple[int, int]:
        """(papers without an abstract, papers) in scope."""
        vs, ys, tr = self._scope(venues, years, track)
        where, args, *_ = self._where("", vs, ys, "", tr, False)
        a, b = self.db.execute(f"SELECT COALESCE(SUM(abstract=''),0), COUNT(*) FROM papers p WHERE {where}",
                               args).fetchone()
        return a, b

    # ---- abstracts

    def fetch_abstracts(self, papers: Iterable[Paper], workers: int = 4,
                        progress: Callable[[int, int], None] = lambda i, n: None) -> tuple[int, int]:
        """Read missing abstracts (and missing authors) from each paper's page, `workers` pages at a time per site.

        Saves as it goes, so it can be stopped and resumed. Returns (abstracts filled, abstracts still missing);
        papers with no page to read from count as missing.
        """
        todo = [p for p in papers if not p.abstract or not p.authors]
        sites: dict[str, list[Paper]] = {}
        for p in todo:
            if p.page:
                sites.setdefault(urlsplit(p.page).netloc, []).append(p)
        pools = [ThreadPoolExecutor(workers) for _ in sites]
        filled, n = 0, sum(map(len, sites.values()))
        try:
            futures = {pool.submit(sources.fetch_details, p.page): p
                       for pool, site in zip(pools, sites.values()) for p in site}
            for i, f in enumerate(as_completed(futures), 1):
                p = futures[f]
                try:
                    abstract, authors = f.result()
                except requests.RequestException as e:
                    warnings.warn(f"{p.page}: {e.__class__.__name__}")
                    abstract, authors = "", []
                abstract, authors = _tidy(abstract, True), list(map(_tidy, authors))
                if (abstract and not p.abstract) or (authors and not p.authors):
                    filled += bool(abstract and not p.abstract)
                    p.abstract, p.authors = p.abstract or abstract, p.authors or authors
                    with self.db:
                        self.db.execute("UPDATE papers SET abstract=?, authors=? WHERE id=?",
                                        (p.abstract, json.dumps(p.authors, ensure_ascii=False), p.id))
                progress(i, n)
        finally:
            for pool in pools:
                pool.shutdown(wait=False, cancel_futures=True)
        return filled, sum(not p.abstract for p in todo)


def _download(todo: list[tuple[str, int]]):
    """Yield (venue, year, papers or the exception raised) as each download finishes.

    One thread per site, so no site sees more requests at once than a single download makes. The threads are
    daemons: Ctrl-C doesn't wait for them, and they never touch the database.
    """
    by_site: dict[str, list[tuple[str, int]]] = {}
    for v, y in todo:
        by_site.setdefault(_SITE.get(v, v), []).append((v, y))
    done: queue.Queue = queue.Queue()

    def work(jobs):
        for v, y in jobs:
            try:
                done.put((v, y, sources.fetch(v, y)))
            except Exception as e:
                done.put((v, y, e))

    for jobs in by_site.values():
        threading.Thread(target=work, args=(jobs,), daemon=True).start()
    for _ in todo:
        yield done.get()


def papers(venues=None, years=None, query: str = "", author: str | list[str] = "", track=None, title_only: bool = False,
           limit: int | None = None, abstracts: bool = False, store: Store | None = None,
           sort: str = "relevance", presentation=None) -> list[Paper]:
    """Papers matching the filters. Venue-years named explicitly are downloaded on first use.

    >>> papers("ICLR", "2022-2024", query="diffusion -video")
    >>> papers(["CVPR", "ECCV"], 2024, author="Kaiming He", abstracts=True)
    """
    store = store or Store()
    vs, ys = _venues(venues), parse_years(years)
    if vs and ys:
        store.ensure(vs, ys)
    found = store.search(query, vs, ys, author, track, title_only, limit, sort=sort, presentation=presentation)
    if abstracts:
        store.fetch_abstracts(found)
    return found


__all__ = ["Store", "papers", "VENUES"]
