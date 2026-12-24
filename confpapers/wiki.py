"""A research wiki kept by an agent, with confpapers as its source layer.

confpapers writes the parts that must be exact; the agent writes the prose:

    papers/<key>.md   one note per paper: the official record, abstract, links and similar papers
    index.md          a catalog of the wiki's pages and papers, rewritten on every run
    refs.bib          BibTeX for every note, keyed as the notes are named; entries added any other way are kept
    log.md            append-only; every run adds a dated "ingest" entry
    AGENTS.md         the conventions (CLAUDE.md imports it); each written only if missing
    wiki/             the agent's own pages, never touched

The wiki lives in ~/confpapers-wiki unless locate() finds another (a folder named, the confpapers/ folder of an
Obsidian vault, the wiki the current folder is in, $CONFPAPERS_WIKI or a saved default). Notes are markdown with
YAML properties as Obsidian writes them, so a wiki can sit in a vault.

    root = locate()
    report = build(store, root, store.search('"sparse autoencoders"', "ICML", 2025))
    problems = lint(root, store)

Nothing goes online unless build(fetch=True) is asked to read missing abstracts.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import date
from importlib import resources
from pathlib import Path
from typing import Iterable, NamedTuple
from urllib.parse import quote

from .display import clean, paper_links, safe_url
from .export import as_bibtex
from .sources import VENUES, Paper
from .store import _STOP
from .text import norm_title, squash

SCHEMA = ("AGENTS.md", "CLAUDE.md")
DEFAULT = "~/confpapers-wiki"  # the wiki when none is named, found or saved
IN_VAULT = "confpapers"       # the folder of an Obsidian vault that --vault puts the wiki in
HUB = "wiki/overview.md"  # the wiki's front page: the one page in wiki/ that needs no link to it
RANKED = 300              # a paper's nearest stored papers, among which its similar ones are picked
TERMS = 12                # distinctive words per paper, as Store.similar uses


@dataclass
class Report:
    """What build() did. The lists hold note names (= cite keys), except skipped, which holds ids."""
    root: Path
    added: list[str] = field(default_factory=list)
    refreshed: list[str] = field(default_factory=list)  # unedited notes rewritten with newer data
    edited: list[str] = field(default_factory=list)     # notes changed by hand: left as they are
    stale: list[str] = field(default_factory=list)      # notes whose paper is no longer in the store: left alone
    skipped: list[str] = field(default_factory=list)    # ids asked for that aren't in the store
    created: list[str] = field(default_factory=list)    # AGENTS.md, CLAUDE.md, log.md when written for the first time
    papers: int = 0                                     # paper notes in the wiki now
    seconds: float = 0.0

    def _lines(self, most: int | None = None) -> list[str]:
        n = len(self.added)
        lines = [f"added {n:,} paper note{'s' * (n != 1)}, refreshed {len(self.refreshed):,}; "
                 f"{self.papers:,} paper{'s' * (self.papers != 1)} in the wiki"]
        for names, what in ((self.edited, "edited by hand, so left as they are"),
                            (self.stale, "paper no longer in the store, so left alone"),
                            (self.skipped, "not in the store, so not added")):
            if names:
                more = f" and {len(names) - most:,} more" if most and len(names) > most else ""
                lines.append(f"{what}: {', '.join(names[:most])}{more}")
        return lines

    def __str__(self) -> str:
        lines = self._lines(5)
        lines[0] += f" ({self.seconds:.1f}s)"
        return "\n".join(lines + (["created " + ", ".join(self.created)] if self.created else []))


# ---------------------------------------------------------------- notes

# A note's frontmatter is YAML in the block style Obsidian's Properties editor writes. confpapers owns the keys in
# OURS (and the first alias, the title) and rewrites them on every run; any other key is the user's, kept as written.
# The checksum covers OURS (their values, however the YAML spells them) and the body, so editing properties in
# Obsidian, adding tags or aliases or keys, doesn't stop a note being refreshed; editing the text below does.
OURS = ("id", "title", "authors", "venue", "year", "track", "presentation", "doi", "url", "pdf", "code", "cite_key")
_FRONT = re.compile(r"\A---\n(.*?\n)?---\n", re.S)


class _Note(NamedTuple):
    key: str
    path: Path
    text: str
    meta: dict


def _split(text: str) -> tuple[str, str]:
    """(the frontmatter's lines, the rest of the note)."""
    m = _FRONT.match(text)
    return ((m[1] or ""), text[m.end():]) if m else ("", text)


def _entries(head: str) -> list[tuple[str | None, list[str]]]:
    """The frontmatter's top-level entries in order: (key, [its `key: value` line, then any indented, `- item` or
    blank lines after it]). Lines before the first key come as (None, lines)."""
    out: list[tuple[str | None, list[str]]] = []
    for line in head.splitlines():
        m = None if line[:1] in ("", " ", "\t", "-", "#") else re.match(r"""(['"]?)([^'":]+)\1:(?:[ \t]|$)""", line)
        if m:
            out.append((m[2].strip(), [line]))
        elif out:
            out[-1][1].append(line)
        else:
            out.append((None, [line]))
    return out


def _scalar(s: str):
    """A YAML scalar or flow list: str, int, bool, None or a list."""
    s = s.strip()
    if s[:1] == '"' and s.count('"') > 1:
        inner = s[:s.rindex('"') + 1]
        try:
            return json.loads(inner)
        except ValueError:  # YAML escapes JSON lacks (\x41, \e): the text as it is
            return inner[1:-1].replace('\\"', '"').replace("\\\\", "\\")
    if s[:1] == "'" and s.count("'") > 1:
        return s[1:s.rindex("'")].replace("''", "'")
    if s[:1] == "[":
        inner = s[1:s.rindex("]")] if "]" in s else s[1:]
        items = re.findall(r"""\s*("(?:[^"\\]|\\.)*"|'(?:[^']|'')*'|[^,]*)\s*(?:,|$)""", inner)
        return [_scalar(i) for i in items if i.strip()]
    s = re.split(r"\s#", s, maxsplit=1)[0].rstrip()
    if s in ("", "~") or s.lower() == "null":
        return None
    if s.lower() in ("true", "false"):
        return s.lower() == "true"
    return int(s) if re.fullmatch(r"[-+]?\d+", s) else s


def _value(lines: list[str]):
    """The value of one entry, from its lines (as _entries groups them)."""
    first = lines[0].split(":", 1)[1].strip()
    rest = [line for line in lines[1:] if line.strip() and not line.lstrip().startswith("#")]
    if not rest:
        return _scalar(first)
    if first[:1] in ("|", ">"):  # a block of text
        indent = min(len(line) - len(line.lstrip()) for line in rest)
        text = "\n".join(line[indent:] for line in lines[1:]).strip("\n")
        return text if first[0] == "|" else re.sub(r"(?<!\n)\n(?!\n)", " ", text)
    if not first and rest[0].lstrip()[:1] == "-":  # a block list; an item may run on over several lines
        items: list[str] = []
        for line in rest:
            t = line.strip()
            if t == "-" or t.startswith("- "):
                items.append(t[1:].strip())
            elif items:
                items[-1] += " " + t
        return [_scalar(i) for i in items]
    return _scalar(" ".join([first] + [line.strip() for line in rest]))  # a scalar folded over several lines


def frontmatter(text: str) -> dict:
    """A note's frontmatter as {key: value}: strings, ints, booleans, None and lists of them. Reads the YAML
    confpapers and Obsidian write (plain, quoted and block scalars, block and flow lists); nested maps come back as
    text."""
    out: dict = {}
    for key, lines in _entries(_split(text)[0]):
        if key and key not in out:
            out[key] = _value(lines)
    return out


def _checksum(meta: dict, body: str) -> str:
    """A hash of what confpapers writes in a note: the values of its own keys (OURS), however the YAML spells them,
    and the text after the frontmatter."""
    def canon(v):
        if isinstance(v, list):
            return [canon(x) for x in v] or ""
        return "" if v is None else str(v)
    data = json.dumps([canon(meta.get(k)) for k in OURS] + [body.strip()], ensure_ascii=False)
    return hashlib.sha256(data.encode()).hexdigest()[:16]


def _edited(note: _Note) -> bool:
    """Whether someone changed the note's text or one of confpapers' keys since confpapers wrote it."""
    return str(note.meta.get("checksum")) != _checksum(note.meta, _split(note.text)[1])


def _plain(s) -> str:
    """One line of printable text: no control, bidi, zero-width or line-separator characters."""
    s = clean(s)
    return s if s.isprintable() else squash("".join(c if c.isprintable() else " " for c in s))


_NOT_PLAIN = re.compile(r"[-?:,\[\]{}#&*!|>'\"%@`\s].*"     # starts with a YAML indicator or a space
                        r"|.*(: | #|:$|\s$).*"                 # holds a key or a comment, or ends in a space
                        r"|[-+.\d][\w.:+-]*|true|false|yes|no|on|off|y|n|null|~|=|<<"  # reads as a number, date, ...
                        r"|", re.I)                               # or is empty


def _ystr(s) -> str:
    """A string as a YAML scalar: plain when YAML reads it back as the same string, else double-quoted (as JSON,
    whose escapes YAML shares). Kept to printable characters."""
    s = _plain(s)
    return json.dumps(s, ensure_ascii=False) if _NOT_PLAIN.fullmatch(s) else s


def _yaml(key: str, value) -> list[str]:
    """`key: value` in Obsidian's style: a list as `- item` lines (or `[]`), a string quoted only when it must be."""
    if isinstance(value, list):
        return [f"{key}:"] + [f"  - {_ystr(v)}" for v in value] if value else [f"{key}: []"]
    return [f"{key}: {value}" if isinstance(value, int) else f"{key}: {_ystr(value or '')}"]


def _md(s) -> str:
    """Text for a markdown line that can't open a [[link]] or an HTML tag."""
    return _plain(s).replace("[", r"\[").replace("]", r"\]").replace("<", "&lt;")


def _aliases(meta: dict) -> list[str]:
    v = meta.get("aliases")
    return [str(a) for a in (v if isinstance(v, list) else [v]) if a not in (None, "")]


def _note(p: Paper, key: str, inside: list[tuple[str, Paper]], outside: list[tuple], old: _Note | None) -> str:
    """The note for paper p. From an earlier version (old), the user's own keys, tags and aliases are kept."""
    links = paper_links(p, search=False)
    meta = {"id": p.id, "title": p.title, "authors": p.authors, "venue": p.venue, "year": p.year, "track": p.track,
            "presentation": p.presentation, "doi": p.doi, "url": safe_url(p.url), "pdf": safe_url(p.pdf),
            "code": [url for label, url in links if label == "Code"], "cite_key": key}
    title, before = _plain(p.title), str((old.meta if old else {}).get("title", ""))
    aliases = list(dict.fromkeys([title] + [a for a in _aliases(old.meta if old else {}) if a not in (title, before)]))
    theirs = [lines for k, lines in _entries(_split(old.text)[0]) if k not in (*OURS, "aliases", "checksum")] \
        if old else [["tags: []"]]
    head = _yaml("id", meta["id"]) + _yaml("title", title) + _yaml("aliases", aliases)
    for k in OURS[2:]:
        head += _yaml(k, meta[k])
    head += [line for lines in theirs for line in lines]

    track = _plain(p.track)
    where = [f"{_plain(p.venue)} {p.year}", "" if track.lower() in ("", "main") else track,
             p.presentation if p.presentation in ("oral", "spotlight") else "", f"cite as `{key}`"]
    abstract = _md(p.abstract) or ("(no abstract stored yet; `confpapers wiki --abstracts` reads the missing ones "
                                   "from the official pages)")
    body = [f"# {_md(p.title)}", "", ", ".join(filter(None, map(_md, p.authors))) or "(authors unknown)", "",
            " · ".join(filter(None, where)), "", "## Abstract", "", abstract, ""]
    if links:
        body += ["## Links", ""] + [f"- [{label}]({url.replace('(', '%28').replace(')', '%29')})"
                                    for label, url in links] + [""]
    if inside or outside:
        body += ["## Similar papers", ""] + [f"- [[{k}]] {_md(q.title)} ({q.venue} {q.year})" for k, q in inside]
        body += [f"- {_md(title)} ({venue} {year}), not in this wiki: `{pid}`" for pid, venue, year, title in outside]
        body.append("")
    body.append("_Written by confpapers from the official record; `confpapers wiki` run in this wiki refreshes it. "
                "Don't edit the text: your notes go in wiki/ (properties and tags are yours)._")
    text = "\n" + "\n".join(body) + "\n"
    front = "---\n" + "\n".join(head) + "\n---\n"
    checksum = _checksum(frontmatter(front), text)  # of the values as they read back
    return front[:-4] + "\n".join(_yaml("checksum", checksum)) + "\n---\n" + text


def _notes(root: Path) -> tuple[dict[str, _Note], set[str]]:
    """(paper id -> note, for each note in papers/ that names one; every file name in papers/, lowercase)."""
    notes, names = {}, set()
    for path in sorted((root / "papers").glob("*")):
        names.add(path.stem.lower())
        if path.suffix != ".md" or not path.is_file():
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        meta = frontmatter(text)
        pid = meta.get("id")
        if isinstance(pid, str) and pid and pid not in notes:
            notes[pid] = _Note(path.stem, path, text, meta)
    return notes, names


# ---------------------------------------------------------------- similar papers

def _words(p: Paper) -> Counter:
    """The words Store.similar weighs: the abstract's, plus the title's three times over; no stop words."""
    words = Counter(re.findall(r"\w+", (p.abstract or "").lower()))
    for w in re.findall(r"\w+", p.title.lower()):
        words[w] += 3
    return Counter({w: n for w, n in words.items() if w not in _STOP and not w.isdigit() and len(w) > 1})


def _distinctive(db, docs: list[Counter]) -> list[list[str]]:
    """Store._distinctive for many papers in one pass: each one's TERMS words with the highest weight x rarity in
    the index, one word per stem, leaving out stems too common to say much and those in no other paper."""
    listed = list({w for d in docs for w in d})
    at = {w: i for i, w in enumerate(listed)}
    db.execute("CREATE VIRTUAL TABLE IF NOT EXISTS temp.wiki_words USING fts5(w, "
               "tokenize='porter unicode61 remove_diacritics 2')")
    db.execute("CREATE VIRTUAL TABLE IF NOT EXISTS temp.wiki_stems USING fts5vocab(temp, wiki_words, 'instance')")
    db.execute("CREATE VIRTUAL TABLE IF NOT EXISTS temp.wiki_vocab USING fts5vocab(main, fts, 'row')")
    with db:  # writes only to the temp database
        db.execute("DELETE FROM temp.wiki_words")
        db.executemany("INSERT INTO temp.wiki_words(rowid, w) VALUES (?, ?)", enumerate(listed))
        found = db.execute("SELECT doc, term FROM temp.wiki_stems").fetchall()
        # (how many papers have each stem; IN reads only those stems, where a join would read the whole index)
        dfs = dict(db.execute("SELECT term, doc FROM temp.wiki_vocab WHERE term IN (SELECT term FROM temp.wiki_stems)"))
        db.execute("DELETE FROM temp.wiki_words")
    n = db.execute("SELECT COUNT(*) FROM papers").fetchone()[0]
    stems: dict[int, list[tuple[str, float]]] = {}  # word -> [(stem, rarity)], for stems neither too common nor unique
    for i, stem in found:
        if 2 <= dfs.get(stem, 0) <= max(n // 10, 10):
            stems.setdefault(i, []).append((stem, math.log(n / dfs[stem])))
    out = []
    for words in docs:
        best: dict[str, tuple[float, str]] = {}
        for word, w in words.items():
            for stem, rarity in stems.get(at[word], ()):
                score, rep = best.get(stem, (0.0, word))
                best[stem] = (score + w * rarity, rep if words[rep] >= w else word)
        out.append([w for _, w in sorted(best.values(), reverse=True)[:TERMS]])
    return out


_RANK = "SELECT rowid, bm25(fts, 10, 1, 1) FROM fts WHERE fts MATCH ? ORDER BY 2 LIMIT ?"


def _rank(store, terms: list[list[str]]) -> list[list[tuple[int, float]]]:
    """For each list of words, (rowid, score) of the RANKED stored papers that best match them, best first, as
    Store.similar ranks. Many lists are matched on several read-only connections at once (SQLite runs them in
    parallel)."""
    queries = ["{title abstract} : (" + " OR ".join(f'"{w}"' for w in ts) + ")" if ts else "" for ts in terms]

    def run(db, q):
        return db.execute(_RANK, (q, RANKED)).fetchall() if q else []

    path = Path(store.path)
    if len(queries) < 32 or not path.is_file():
        return [run(store.db, q) for q in queries]
    local, opened = threading.local(), []

    def task(q):
        if not hasattr(local, "db"):
            local.db = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, check_same_thread=False)
            opened.append(local.db)
            local.db.execute("PRAGMA mmap_size=1073741824")  # the threads share the file's pages, not copies
        return run(local.db, q)
    try:
        with ThreadPoolExecutor(min(12, os.cpu_count() or 1)) as pool:
            return list(pool.map(task, queries))
    except sqlite3.Error:  # the file can't be opened a second time: one at a time, then
        return [run(store.db, q) for q in queries]
    finally:
        for db in opened:
            db.close()


def _rows(db, sql: str, values: list) -> list[tuple]:
    out = []
    for i in range(0, len(values), 500):
        chunk = values[i:i + 500]
        out += db.execute(sql.format(",".join("?" * len(chunk))), chunk).fetchall()
    return out


def _similar(store, papers: list[Paper], k: int) -> tuple[list[list[str]], list[list[tuple]]]:
    """For each paper, (the ids of the k most similar papers in the wiki; (id, venue, year, title) of the k most
    similar stored papers that aren't, from the wiki's venues and span of years), in Store.similar's order. Only its
    RANKED nearest papers in the whole store count: a wiki paper further away than that isn't similar."""
    if not k or not papers:
        return [[] for _ in papers], [[] for _ in papers]
    db = store.db
    ranked = _rank(store, _distinctive(db, [_words(p) for p in papers]))
    info = {r: rest for r, *rest in _rows(db, "SELECT rid, id, venue, year, title, tkey FROM papers WHERE rid IN ({})",
                                          list({r for rs in ranked for r, _ in rs}))}
    ids = {p.id for p in papers}
    mine = {r: i[0] for r, i in info.items() if i[0] in ids}
    # equal scores (papers known by their titles only, say) go newest first, as in Store.similar
    ranked = [[r for r, _ in sorted(rs, key=lambda x: (x[1], -info[x[0]][2]))] for rs in ranked]
    venues, titles = {p.venue for p in papers}, {norm_title(p.title) for p in papers}
    first, last = min(p.year for p in papers), max(p.year for p in papers)
    inside, outside = [], []
    for p, rs in zip(papers, ranked):
        inside.append([mine[r] for r in rs if r in mine and mine[r] != p.id][:k])
        outside.append([tuple(info[r][:4]) for r in rs if r not in mine and info[r][1] in venues
                        and first <= info[r][2] <= last and info[r][4] not in titles][:k])
    return inside, outside


# ---------------------------------------------------------------- refs.bib

_BIB_HEADER = ("% BibTeX for the notes in papers/, written by confpapers: a note's name is its key. These entries are "
               "rewritten\n% on every `confpapers wiki` run; entries added any other way are kept as they are.\n")
_KEPT = "% Added by hand or with `confpapers get --append`:\n"
_HEAD = re.compile(r"[ \t]*@[ \t]*(\w+)[ \t]*[{(][ \t]*([^,\s]*)")


def _bib_chunks(text: str) -> tuple[str, list[tuple[str | None, str]]]:
    """(the text before the first entry, [(key, text)] for each entry, running to the next one). @comment,
    @string and @preamble have no key."""
    first, *rest = re.split(r"(?m)^(?=[ \t]*@)", text)
    out = []
    for chunk in rest:
        m = _HEAD.match(chunk)
        out.append((m[2] if m and m[1].lower() not in ("comment", "string", "preamble") else None, chunk))
    return first, out


def _field(chunk: str, name: str) -> str:
    m = re.search(rf"^\s*{name}\s*=\s*[{{\"](.*?)[}}\"]\s*,?\s*$", chunk, re.M | re.I)
    return m[1].replace("{", "").replace("}", "").strip() if m else ""


def _link(url: str) -> str:
    return re.sub(r"^https?://(www\.)?|/$", "", url.strip().lower())


def _same_paper(chunks: list[tuple[str | None, str]], names: set[str]):
    """A function from a paper to the key of an entry in chunks that stands for it (same DOI, link or title),
    if that key can name a note; else None."""
    found = {}
    for key, chunk in chunks:
        if key and re.fullmatch(r"[A-Za-z0-9_-]+", key) and key.lower() not in names:
            for kind, value in (("doi", _field(chunk, "doi").lower()), ("url", _link(_field(chunk, "url"))),
                                ("title", norm_title(_field(chunk, "title")))):
                if value:
                    found.setdefault((kind, value), key)

    def match(p: Paper) -> str | None:
        for kind, value in (("doi", (p.doi or "").lower()), ("url", _link(safe_url(p.url))),
                            ("title", norm_title(p.title))):
            if value and (kind, value) in found:
                return found[kind, value]
        return None
    return match


def _bib_keys(papers: list[Paper]) -> list[str]:
    """The keys export.as_bibtex gives these papers (unique among them)."""
    keys = re.findall(r"^@\w+\{(.*),$", as_bibtex(papers), re.M)
    if len(keys) == len(papers):
        return keys
    return [re.match(r"@\w+\{(.*),$", as_bibtex([p]))[1] for p in papers]


def _new_keys(old: list[Paper], new: list[Paper], used: set[str], same) -> dict[str, str]:
    """id -> key for the new papers: the key export.as_bibtex gives each among all the wiki's papers, or the key of
    an entry someone already added for that paper (same(p)), so citations of it hold. Never a key in used
    (lowercase, as BibTeX compares keys); a clash gets b, c, ... added, as export does."""
    out, adopted = {}, set()
    for p, key in zip(new, _bib_keys(old + new)[len(old):]):
        if (own := same(p)) and own.lower() not in adopted:
            key = own
            adopted.add(own.lower())
        else:
            base, n = key, 0
            while key.lower() in used:
                n += 1
                key = base + (chr(97 + n) if n < 26 else str(n + 1))
        used.add(key.lower())
        out[p.id] = key
    return out


def _entry(p: Paper, key: str) -> str:
    return re.sub(r"\A(@\w+\{).*?,$", lambda m: m[1] + key + ",", as_bibtex([p]), count=1, flags=re.M)


# ---------------------------------------------------------------- build

def _write(path: Path, text: str) -> None:
    """Write through a temporary file, so a crash never leaves half a file. A symlink stays a symlink."""
    path = path.resolve() if path.is_symlink() else path
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
        os.chmod(tmp, path.stat().st_mode & 0o7777 if path.exists() else 0o644)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def _update(path: Path, text: str) -> bool:
    """Write text unless the file already holds exactly that. Whether it wrote."""
    if path.is_file() and path.read_text(encoding="utf-8", errors="replace") == text:
        return False
    _write(path, text)
    return True


def build(store, root, papers: Iterable[Paper | str], *, query: str | None = None, similar_k: int = 5,
          fetch: bool = False) -> Report:
    """Add papers (Paper objects or ids) to the wiki in folder root and bring it up to date.

    Writes a note in papers/ for each new paper that's in the store (others are reported as skipped), rewrites the
    unedited notes whose content changed (their "Similar papers" list grows with the wiki), and rewrites index.md
    and refs.bib. Appends an "ingest" entry naming `query` to log.md. Writes AGENTS.md and CLAUDE.md only when
    they're missing. Never touches wiki/, a note edited by hand, or refs.bib entries other than the notes'.
    A note's name is its BibTeX key, as export.as_bibtex picks it, and keeps it on every later run.
    similar_k: papers listed under "Similar papers" from the wiki, and as many from the rest of the store.
    fetch=True first reads the wiki's missing abstracts from the papers' official pages (one request each).
    """
    start = time.perf_counter()
    root = Path(root).expanduser()
    index = root / "index.md"
    if index.is_file() and not index.read_text(encoding="utf-8", errors="replace").startswith(_INDEX):
        raise ValueError(f"{index} wasn't written by confpapers; move it away or pick another folder for the wiki")
    report = Report(root)
    (root / "papers").mkdir(parents=True, exist_ok=True)
    (root / "wiki").mkdir(exist_ok=True)
    notes, names = _notes(root)
    wanted = list(dict.fromkeys(p.id if isinstance(p, Paper) else str(p).strip() for p in papers))
    records = {p.id: p for p in store.by_ids(list(dict.fromkeys(list(notes) + wanted)))}
    report.skipped = [i for i in wanted if i not in records]
    report.stale = [n.key for i, n in notes.items() if i not in records]
    old = [records[i] for i in notes if i in records]
    new = [records[i] for i in wanted if i in records and i not in notes]
    if fetch:
        store.fetch_abstracts([p for p in old + new if not p.abstract or not p.authors])

    keys = {p.id: notes[p.id].key for p in old}
    bib = root / "refs.bib"
    preamble, chunks = _bib_chunks(bib.read_text(encoding="utf-8-sig", errors="replace") if bib.is_file() else "")
    regenerated = {k.lower() for k in keys.values()}
    others = [(k, c) for k, c in chunks if not (k and k.lower() in regenerated)]  # not a note's entry: kept
    keys.update(_new_keys(old, new, names | {k.lower() for k, _ in others if k}, _same_paper(others, names)))

    wiki = old + new
    by_id = {p.id: p for p in wiki}
    for p, ins, outs in zip(wiki, *_similar(store, wiki, similar_k)):
        key, note = keys[p.id], notes.get(p.id)
        if note and _edited(note):
            report.edited.append(key)
            continue
        text = _note(p, key, [(keys[i], by_id[i]) for i in ins], outs, note)
        if _update(root / "papers" / f"{key}.md", text):
            (report.refreshed if note else report.added).append(key)

    ours = {k.lower() for k in keys.values()}
    kept = [c for k, c in others if not (k and k.lower() in ours)]
    preamble = "".join(line for line in preamble.splitlines(True) if line not in _BIB_HEADER.splitlines(True)).strip()
    text = _BIB_HEADER + (preamble + "\n" if preamble else "") + "\n" + "\n".join(
        _entry(by_id[i], keys[i]) for i in sorted(keys, key=lambda i: keys[i].lower()))
    _update(bib, text + ("\n" + _KEPT + "\n" + "".join(kept).rstrip("\n") + "\n" if kept else ""))

    listed = {keys[p.id]: (p.venue, p.year, p.title, p.presentation) for p in wiki}
    for i, n in notes.items():
        if i not in records:  # stale: listed from what the note says
            m = n.meta
            year = m.get("year") if isinstance(m.get("year"), int) else 0
            listed[n.key] = (str(m.get("venue", "")), year, str(m.get("title", n.key)), str(m.get("presentation", "")))
    _update(index, _index(root, listed))
    report.papers = len(listed)

    for name, text in (("AGENTS.md", AGENTS), ("CLAUDE.md", CLAUDE), ("log.md", LOG)):
        if not (root / name).exists():
            _write(root / name, text)
            report.created.append(name)
    what = _plain(query) if query else f"{len(wanted)} paper{'s' * (len(wanted) != 1)}" if wanted else "refresh"
    with open(root / "log.md", "a", encoding="utf-8", newline="\n") as f:
        f.write(f"\n## [{date.today().isoformat()}] ingest | {what}\n\n" + "".join(f"- {line}\n"
                                                                                for line in report._lines()))
    report.seconds = time.perf_counter() - start
    return report


def _files(root: Path) -> list[Path]:
    """Every file in the wiki, leaving out hidden folders (.obsidian, .git)."""
    out = []
    for folder, dirs, files in os.walk(root):
        dirs[:] = sorted(d for d in dirs if not d.startswith("."))
        out += [Path(folder, f) for f in sorted(files) if not f.startswith(".")]
    return out


def _pages(root: Path) -> list[Path]:
    """The markdown files in the wiki."""
    return [p for p in _files(root) if p.suffix == ".md"] if root.is_dir() else []


_INDEX = "# Index\n\nThe catalog of this wiki, rewritten by every `confpapers wiki` run"


def _index(root: Path, papers: dict[str, tuple]) -> str:
    pages = []
    for path in _pages(root / "wiki"):
        text = path.read_text(encoding="utf-8", errors="replace")
        title = re.search(r"^# (.+)$", text[m.end():] if (m := _FRONT.match(text)) else text, re.M)
        summary = frontmatter(text).get("summary")
        line = f"- [[{path.relative_to(root).with_suffix('').as_posix()}]]"
        line += f" {_md(title[1])}" if title else ""
        pages.append(line + (f": {_md(summary)}" if isinstance(summary, str) and summary.strip() else ""))
    out = [f"{_INDEX}: don't edit it. {len(pages):,} wiki page{'s' * (len(pages) != 1)}, "
           f"{len(papers):,} paper{'s' * (len(papers) != 1)}.", "", "## Wiki pages", ""] + (pages or ["(none yet: write topic pages in wiki/)"]) + ["", "## Papers"]
    order = {v: i for i, v in enumerate(VENUES)}
    groups: dict[tuple, list[tuple[str, str]]] = {}
    for key, (venue, year, title, kind) in papers.items():
        mark = f" · {kind}" if kind in ("oral", "spotlight") else ""
        groups.setdefault((venue, year), []).append((title.casefold(), f"- [[{key}]] {_md(title)}{mark}"))
    for venue, year in sorted(groups, key=lambda g: (-g[1], order.get(g[0], len(order)), g[0])):
        lines = sorted(groups[venue, year])
        out += ["", f"### {_plain(venue)} {year} ({len(lines)})", ""] + [line for _, line in lines]
    return "\n".join(out) + "\n"


# ---------------------------------------------------------------- lint

_CODE = re.compile(r"^(```|~~~).*?^\1[^\n]*$|`[^`\n]+`", re.M | re.S)
_LINK = re.compile(r"(?<!\\)\[\[([^\[\]\n]+)\]\]")  # (an escaped \[ isn't a link or a citation)
_CITE = re.compile(r"\\cite[a-zA-Z]*\*?(?:\[[^\]]*\]){0,2}\{([^}]*)\}")
_PANDOC = re.compile(r"(?<!\\)\[([^\[\]]*@[^\[\]]*)\]")
_PANDOC_KEY = re.compile(r"(?<![\w.@])@(\w(?:[\w:.#$%&+?<>~/-]*\w)?)")


def bib_keys(text: str) -> list[str]:
    """The keys of a .bib file's entries, in order."""
    return [k for k, _ in _bib_chunks(text)[1] if k]


def lint(root, store=None) -> list[str]:
    """What an agent should fix in the wiki at root, one line each ("path:line: problem"): [[links]] to no page
    (a link may name a file by its path, its name or an alias, as in Obsidian),
    citations (\\cite{key}, [@key]) whose key isn't in refs.bib, pages in wiki/ that no other page links to (except
    wiki/overview.md, the front page; links from index.md and log.md don't count), notes edited by hand, and notes
    whose paper isn't in the store (store: Store() if not given) or whose key refs.bib lacks."""
    root = Path(root).expanduser()
    if not root.is_dir():
        return [f"{root}: no such folder"]
    problems, inbound = [], Counter()
    bib = root / "refs.bib"
    keys = bib_keys(bib.read_text(encoding="utf-8-sig", errors="replace")) if bib.is_file() else []
    known = {k.lower() for k in keys}
    if not bib.is_file():
        problems.append("refs.bib: missing; `confpapers wiki` writes it")
    problems += [f"refs.bib: key {k} is used {n} times" for k, n in Counter(map(str.lower, keys)).items() if n > 1]
    files = [p.relative_to(root).as_posix() for p in _files(root)]
    pages = [rel for rel in files if rel.endswith(".md") and rel not in SCHEMA]
    texts = {rel: (root / rel).read_text(encoding="utf-8", errors="replace") for rel in pages}
    paths, names = {}, {}  # what a link may say, lowercase -> the file: its path; its file name or an alias
    for rel in files:
        for name in (rel.lower(), rel.lower().removesuffix(".md")):
            paths.setdefault(name, rel)
            names.setdefault(name.rsplit("/", 1)[-1], rel)
    for rel in pages:
        for alias in _aliases(frontmatter(texts[rel])):
            names.setdefault(alias.lower(), rel)

    def resolve(target: str) -> str | None:
        if target in paths or target in names:
            return paths.get(target) or names[target]
        parts = target.split("/")  # a path from the vault's root (confpapers/wiki/x) or a relative one (../papers/x)
        return next((paths[t] for t in ("/".join(parts[i:]) for i in range(1, len(parts))) if t in paths), None)

    for rel in pages:
        text = _CODE.sub(lambda m: re.sub(r"[^\n]", " ", m[0]), texts[rel])  # code isn't checked; lines keep numbers
        for n, line in enumerate(text.splitlines(), 1):
            for m in _LINK.finditer(line):
                target = re.split(r"[|#]", m[1])[0].strip().lower()
                if not target:
                    continue
                if (to := resolve(target)) is None:
                    problems.append(f"{rel}:{n}: broken link [[{m[1]}]]")
                elif to.startswith("wiki/") and to != rel and rel not in ("index.md", "log.md"):
                    inbound[to] += 1
            if rel.startswith("papers/"):
                continue  # an abstract may quote LaTeX
            cited = [k for m in _CITE.finditer(line) for k in m[1].split(",")]
            cited += [k for m in _PANDOC.finditer(line) for k in _PANDOC_KEY.findall(m[1])]
            for key in dict.fromkeys(k.strip() for k in cited):
                if key and key.lower() not in known:
                    problems.append(f"{rel}:{n}: citation key {key} isn't in refs.bib")
    problems += [f"{rel}: orphan page; link it from another page (or from {HUB})" for rel in pages
                 if rel.startswith("wiki/") and rel != HUB and not inbound[rel]]
    ids: dict[str, str] = {}
    for path in sorted((root / "papers").glob("*.md")):
        rel = f"papers/{path.name}"
        text = texts.get(rel) or path.read_text(encoding="utf-8", errors="replace")
        meta = frontmatter(text)
        pid = meta.get("id")
        if not isinstance(pid, str) or not pid:
            problems.append(f"{rel}: not a confpapers note (no paper id); move it to wiki/")
        elif pid in ids:
            problems.append(f"{rel}: the same paper as {ids[pid]}")
        else:
            ids[pid] = rel
            if _edited(_Note(path.stem, path, text, meta)):
                problems.append(f"{rel}: edited by hand, so confpapers no longer refreshes it; put your text in wiki/")
            if bib.is_file() and path.stem.lower() not in known:
                problems.append(f"{rel}: key {path.stem} isn't in refs.bib; rerun `confpapers wiki`")
    if ids:
        if store is None:
            from .store import Store
            store = Store()
        have = {p.id for p in store.by_ids(list(ids))}
        problems += [f"{rel}: paper {pid} isn't in the store" for pid, rel in ids.items() if pid not in have]
    return problems


# ---------------------------------------------------------------- which wiki: locate, Obsidian vaults

class VaultError(ValueError):
    """--vault names no vault Obsidian knows, or several: .vaults lists the ones to choose from."""

    def __init__(self, message: str, vaults: list[Path]):
        super().__init__(message)
        self.vaults = vaults


def is_wiki(folder) -> bool:
    """Whether folder holds a confpapers wiki: its index.md starts with the line confpapers writes there (the same
    test build() uses before it writes into a folder)."""
    try:
        with open(Path(folder) / "index.md", encoding="utf-8", errors="replace") as f:
            return f.read(len(_INDEX)) == _INDEX
    except OSError:
        return False


def _config_file() -> Path:
    from .store import home
    return home() / "config.json"


def _config() -> dict:
    path = _config_file()
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except ValueError:
        data = None
    if not isinstance(data, dict):
        raise ValueError(f"{path} isn't a JSON object; fix or delete it")
    return data


def set_default(root) -> Path:
    """Save root as the wiki to use when none is named, as {"wiki": path} in <CONFPAPERS_HOME>/config.json (other
    settings there are kept). Returns the file's path."""
    path, data = _config_file(), _config()
    data["wiki"] = os.path.abspath(Path(root).expanduser())
    path.parent.mkdir(parents=True, exist_ok=True)
    _write(path, json.dumps(data, indent=2, ensure_ascii=False) + "\n")
    return path


def choose(dir=None, vault=None, cwd=None) -> tuple[Path, str]:
    """(the wiki's folder, how it was chosen: "" when named). The first of: dir; the folder `vault` names in
    Obsidian (vault_folder); the wiki the current folder is in, or a parent of it, as git finds its repository;
    $CONFPAPERS_WIKI; the default saved with set_default(); ~/confpapers-wiki."""
    if dir:
        return Path(os.path.abspath(Path(dir).expanduser())), ""
    if vault is not None:
        return vault_folder(vault), ""
    here = Path(os.path.abspath(cwd or os.getcwd()))
    for folder in (here, *here.parents):
        if is_wiki(folder):
            return folder, "the wiki this folder is in"
    if env := os.environ.get("CONFPAPERS_WIKI", "").strip():
        return Path(os.path.abspath(Path(env).expanduser())), "from CONFPAPERS_WIKI"
    saved = _config().get("wiki")
    if isinstance(saved, str) and saved.strip():
        return Path(os.path.abspath(Path(saved).expanduser())), f"the default saved in {_config_file()}"
    return Path(DEFAULT).expanduser(), "the default; --dir or --vault names another"


def locate(dir=None, vault=None) -> Path:
    """The wiki's folder, chosen as choose() says."""
    return choose(dir, vault)[0]


def obsidian_config() -> Path | None:
    """Obsidian's list of vaults (obsidian.json), if there is one: $CONFPAPERS_OBSIDIAN_CONFIG, else where Obsidian
    keeps it on this system (on Linux, also its Flatpak and Snap folders)."""
    if env := os.environ.get("CONFPAPERS_OBSIDIAN_CONFIG", "").strip():
        return Path(env).expanduser()
    home = Path.home()
    if sys.platform == "darwin":
        places = [home / "Library" / "Application Support" / "obsidian"]
    elif os.name == "nt":
        places = [Path(os.environ.get("APPDATA") or home / "AppData" / "Roaming") / "obsidian"]
    else:
        places = [Path(os.environ.get("XDG_CONFIG_HOME") or home / ".config") / "obsidian",
                  home / ".var" / "app" / "md.obsidian.Obsidian" / "config" / "obsidian",
                  home / "snap" / "obsidian" / "current" / ".config" / "obsidian"]
    return next((p / "obsidian.json" for p in places if (p / "obsidian.json").is_file()), None)


def vaults() -> list[Path]:
    """The folders of the Obsidian vaults in Obsidian's list that exist, by name. Only obsidian.json is read."""
    path = obsidian_config()
    try:
        data = json.loads(path.read_text(encoding="utf-8")) if path else {}
    except (OSError, ValueError):
        return []
    listed = data.get("vaults") if isinstance(data, dict) else None
    found = {Path(v["path"]) for v in (listed.values() if isinstance(listed, dict) else [])
             if isinstance(v, dict) and isinstance(v.get("path"), str) and v["path"]}
    return sorted((v for v in found if v.is_dir()), key=lambda v: (v.name.lower(), str(v)))


def vault_folder(spec: str | None) -> Path:
    """The wiki's folder for --vault spec: NAME (a vault's folder name, any case) or NAME/sub/folder, or "" for the
    only vault there is. The wiki goes in the vault's confpapers/ folder unless another is named, never in a hidden
    one (Obsidian's own settings are in .obsidian/). Raises VaultError when spec names no single vault."""
    name, _, sub = (spec or "").replace("\\", "/").strip().strip("/").partition("/")
    parts = [x for x in sub.split("/") if x]
    if any(x.startswith(".") for x in parts):
        raise ValueError(f"--vault {spec}: the wiki can't go in a hidden folder or outside the vault")
    known = vaults()
    if not known:
        where = obsidian_config()
        raise VaultError("no Obsidian vaults found " + (f"in {where}" if where else "(is Obsidian installed? Its "
                         "vault list isn't where it usually is)") + ". Make one in Obsidian first, or keep the wiki "
                         "in its own folder and open that as a vault (Obsidian: Open folder as vault)", [])
    match = [v for v in known if v.name.lower() == name.lower()] if name else known
    if len(match) != 1:
        raise VaultError(f'no Obsidian vault is named "{name}"' if not match else
                         f'{len(match)} Obsidian vaults are named "{name}"' if name else
                         f"you have {len(known)} Obsidian vaults; name one", match or known)
    return match[0].joinpath(*(parts or [IN_VAULT]))


def _launch(url: str) -> bool:
    """Open a URL with the system's handler (here, Obsidian for obsidian://). Whether that worked."""
    try:
        if os.name == "nt":
            os.startfile(url)  # type: ignore[attr-defined]
            return True
        opener = "open" if sys.platform == "darwin" else "xdg-open"
        return subprocess.run([opener, url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0
    except OSError:
        return False


def open_in_obsidian(root) -> str:
    """Ask Obsidian to show the wiki's index.md (obsidian://open?path=...). Returns what happened, in a line. A
    folder in no vault Obsidian knows isn't opened (Obsidian can't); the line says how to make it a vault."""
    root = Path(os.path.abspath(Path(root).expanduser()))
    known = vaults()
    if known and not any(v == root or v in root.parents for v in known):
        return (f"{root} isn't in an Obsidian vault yet: in Obsidian, choose \"Open folder as vault\" and pick it "
                "(or use --vault to put the wiki in one of yours); then --open works")
    url = "obsidian://open?path=" + quote(str(root / "index.md"), safe="/")
    if not _launch(url):
        return f"couldn't open {url} (is Obsidian installed?)"
    return "opened in Obsidian" + ("" if known else "; if it says the vault isn't found, choose \"Open folder as "
                                   "vault\" there and pick this folder")


# ---------------------------------------------------------------- reading ids, the skill

def ids(text: str) -> list[str]:
    """Paper ids from text: one id per line (lines starting with # or % are comments), JSON lines with an "id"
    (`-f jsonl`), or a JSON array of them (`-f json`; an object holding the array as "results" works too)."""
    try:
        data = json.loads(text)
    except ValueError:
        data = None
    if isinstance(data, dict):
        data = data.get("results", [data])
    if isinstance(data, list):
        return [str(d["id"]) for d in data if isinstance(d, dict) and d.get("id")]
    out = []
    for line in filter(None, map(str.strip, text.splitlines())):
        if line[0] in "#%":
            continue
        if line.startswith("{"):
            try:
                line = str(json.loads(line).get("id") or "")
            except (ValueError, AttributeError):
                continue
        if line:
            out.append(line)
    return out


def skill_text() -> str:
    """The Agent Skill (SKILL.md) that teaches a coding agent to use confpapers."""
    return resources.files("confpapers").joinpath("agent").joinpath("SKILL.md").read_text(encoding="utf-8")


def install_skill(base=".") -> Path:
    """Write the skill to base/.claude/skills/confpapers/SKILL.md (base "~" for every project). Returns the path."""
    path = Path(base).expanduser() / ".claude" / "skills" / "confpapers" / "SKILL.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    _update(path, skill_text())
    return path


# ---------------------------------------------------------------- the schema files

LOG = "# Log\n\nAppend-only, oldest first. confpapers adds an `ingest` entry on every run; add yours at the end.\n"

CLAUDE = """# CLAUDE.md

@AGENTS.md

This wiki's conventions are in AGENTS.md (imported above), so that Claude Code, Codex and other agents read the
same file. In short: papers/ holds notes written by confpapers, never edit their text; your pages go in wiki/;
cite only keys in refs.bib; run `confpapers wiki --lint` here and fix what it reports before you finish.
"""

AGENTS = """# Research wiki: conventions

You maintain this wiki. confpapers supplies its sources: official records of ICML, NeurIPS, ICLR, CVPR, ICCV,
ECCV and EMNLP papers, offline search, and BibTeX taken from the proceedings. It writes no prose: the pages
in wiki/ are yours. Run `confpapers` from this folder (or one below it): `confpapers wiki` then works on this
wiki, and every run names the wiki it uses first on stderr. `confpapers COMMAND -h` lists a command's options.

## Layout

- `papers/<key>.md`: one note per paper, written by confpapers: properties (id, title, authors, venue, year,
  doi, url, cite_key, ...), then the abstract, links and similar papers. These are the sources: read and link
  them, but don't edit their text. Tags, aliases and properties of your own are fine and are kept; confpapers
  refreshes a note until its text or one of its own properties is edited, then leaves it alone.
- `wiki/`: your pages: topics, concepts, methods, comparisons, open questions. confpapers never writes here.
  Start each page with `# Title`; the property `summary: one line` shows in index.md.
  `wiki/overview.md` is the front page; every other page needs a link from some page.
- `index.md`: the catalog of wiki pages and papers, rewritten on every `confpapers wiki` run. Read it first
  to find things; don't edit it.
- `refs.bib`: BibTeX for every note, under the note's name (papers/lee2024sparse.md is `lee2024sparse`).
  confpapers rewrites the notes' entries on every run, so edits to them are lost. Entries with other keys
  (from `confpapers get --append`, or yours) are kept as written.
- `log.md`: append-only history. Add entries at the end, as `## [YYYY-MM-DD] query | question` or
  `## [YYYY-MM-DD] lint | what you fixed`; never change earlier ones.
- `AGENTS.md` (this file) and `CLAUDE.md`: these conventions. Change them with the user, not on your own.

## Finding papers

    confpapers search 'sparse autoencoder* -vision' -v icml neurips iclr -y 2023-2026 -f jsonl
    confpapers search '"in-context learning"' -v neurips -y 2024 --title -P oral spotlight -f jsonl
    confpapers similar ICLR-2025/42ef3308c230942d223c411adf182c88 -v icml neurips iclr -y 2023-2026 -n 10 -f jsonl

- Words are ANDed and stemmed; "a phrase", OR, (a OR b), prefix*, -word to exclude, =word for the exact word.
- `-f jsonl` prints one paper per line (id, venue, year, title, authors, abstract, url, pdf, doi, cite_key,
  has_abstract, ...); `-f json` the same as one array. Totals, notes and warnings go to stderr. Some
  venue-years have titles only until `confpapers abstracts -v VENUE -y YEAR` runs, and search says so.
- Exit status 1: nothing matched, or an id or reference wasn't found. `--offline` keeps everything local.
- A note's "Similar papers" list ends with papers not in the wiki yet, with their ids: candidates to add.

## Adding papers

    confpapers wiki 'sparse autoencoder*' -v icml -y 2025
    confpapers wiki --id ICLR-2025/42ef3308c230942d223c411adf182c88 ICML-2024/pmlr-v235-falck24a
    confpapers wiki --abstracts

The first adds every match (`-n N`: the best N), the second papers by id (`--id -` reads ids, or the output
of `-f jsonl`, from stdin), the third fetches the wiki's missing abstracts and refreshes the notes. Then
read the new notes, update or write the wiki pages they bear on, and add a log entry.

## Citing

- Cite only keys in refs.bib: `[@lee2024sparse]` in markdown, `\\cite{lee2024sparse}` in LaTeX; link the
  note too: `[[lee2024sparse]]` (or `[[Paper Title]]`: each note has its title as an alias).
- For a paper not in the wiki yet, add it (`confpapers wiki --id ID`) or just its BibTeX
  (`confpapers get ID --append refs.bib`).
- Never cite from memory. Check any reference list against the store with `confpapers cite FILE`.
- confpapers only has these conferences. For a journal or arXiv-only paper, ask the user for the source.

## Lint

Run `confpapers wiki --lint` after every change and fix all it reports:
- every [[link]] resolves to a page, a note or a note's title;
- every citation key is in refs.bib;
- no orphans: every page in wiki/ but overview.md is linked from another page;
- every note's text is unedited and its paper is still in the store.
Also look for claims without a citation, pages that contradict each other, and topics that deserve a page.
"""

__all__ = ["Report", "build", "lint", "frontmatter", "bib_keys", "ids", "skill_text", "install_skill", "locate",
           "choose", "is_wiki", "set_default", "vaults", "vault_folder", "obsidian_config", "open_in_obsidian",
           "VaultError"]
