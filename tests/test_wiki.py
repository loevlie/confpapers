"""The research wiki (confpapers.wiki) and the agent skill, offline: a small store, no network."""
import json
import os
import re
import shlex
import shutil
import subprocess
import zipfile
from pathlib import Path

import pytest
from urllib.parse import quote
import requests

from confpapers import cli, export, sources, wiki
from confpapers.sources import Paper
from confpapers.store import Store

UV_HOME = os.environ.get("HOME", "")  # for uv's cache in test_skill_ships_in_the_wheel (tests get a HOME of their own)
QUOTES = 'Quotes "Inside": A Study of \\Backslashes, #Hashes & [Brackets]\u2028Søren\x1b[31m'
PAPERS = {
    ("ICLR", 2024): [
        Paper("ICLR", 2024, "Sparse Autoencoders Find Interpretable Features in Language Models", ["Ann Lee", "Bo Wu"],
              "We train sparse autoencoders on language model activations and find interpretable dictionary features.",
              url="https://iclr.cc/a", pdf="https://iclr.cc/a.pdf", presentation="oral", id="iclr24-sae"),
        Paper("ICLR", 2024, "Scaling Sparse Autoencoders: Dictionary Learning at Scale", ["Ann Lee"],
              "Dictionary learning with sparse autoencoders scales to large language models.",
              url="https://iclr.cc/b", id="iclr24-scale"),
        Paper("ICLR", 2024, "Sparse Probing of Language Models", ["Ann Lee"],
              "Probing language model features with sparse linear probes.", url="https://iclr.cc/c", id="iclr24-probe"),
        Paper("ICLR", 2024, QUOTES, ["Zoë O'Neil", 'Al "Bo" Cy'], "Interpretable features, quoted.",
              url="https://iclr.cc/q", id="iclr24-quotes"),
    ],
    ("NeurIPS", 2023): [
        Paper("NeurIPS", 2023, "Towards Monosemanticity: Decomposing Language Models With Dictionary Learning",
              ["Chris Olah"], "", url="https://neurips.cc/m", presentation="spotlight", id="nips23-mono"),
        Paper("NeurIPS", 2023, "Diffusion Models Beat GANs", ["Prafulla Dhariwal"], "Image synthesis with diffusion.",
              url="https://neurips.cc/d", id="nips23-diff"),
    ],
    ("ICML", 2024): [
        Paper("ICML", 2024, "Sparse Feature Circuits in Language Models", ["Sam Marks"],
              "Sparse autoencoders reveal feature circuits. Code: https://github.com/saprmarks/feature-circuits",
              url="https://icml.cc/f", id="icml24-circ"),
    ],
    ("CVPR", 2024): [
        Paper("CVPR", 2024, "Sparse Autoencoders for Vision Models", ["Ann Lee"], "Sparse autoencoders on vision "
              "model features.", url="https://cvpr.cc/v", id="cvpr24-vis"),
    ],
}
A, B, C, Q, D = "iclr24-sae", "iclr24-scale", "iclr24-probe", "iclr24-quotes", "nips23-mono"


@pytest.fixture(autouse=True)
def nothing_real(tmp_path, monkeypatch):
    """HOME, CONFPAPERS_HOME and Obsidian's vault list in tmp_path: no test reads or writes the real ones, or
    launches anything."""
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))  # Windows looks here for ~
    monkeypatch.setenv("APPDATA", str(tmp_path / "home" / "AppData"))
    monkeypatch.setenv("CONFPAPERS_HOME", str(tmp_path / "cphome"))
    monkeypatch.setenv("CONFPAPERS_OBSIDIAN_CONFIG", str(tmp_path / "obsidian.json"))
    monkeypatch.delenv("CONFPAPERS_WIKI", raising=False)
    monkeypatch.setattr(wiki, "_launch", lambda url: pytest.fail(f"launched {url}"))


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
    return s


def key(root: Path, pid: str) -> str:
    return next(p.stem for p in (root / "papers").glob("*.md") if wiki.frontmatter(p.read_text(encoding="utf-8"))["id"] == pid)


def yaml_subset(text: str) -> tuple[dict, str]:
    """A note's frontmatter, checked to be in the block style Obsidian writes: `key: value` lines, or `key:` and
    `  - item` lines, all printable; values quoted only when they must be. Read with wiki.frontmatter."""
    assert text.startswith("---\n")
    head, sep, body = text[4:].partition("\n---\n")
    assert sep
    for line in head.split("\n"):
        assert line.isprintable() and re.fullmatch(r"[a-z_]+:( .+)?|  - .+", line), line
        value = line.split(": ", 1)[-1] if ": " in line else line[4:] if line.startswith("  - ") else None
        if value and value.startswith('"'):
            assert wiki._ystr(json.loads(value)) == value  # quoted because it had to be
    return wiki.frontmatter(text), body


def snapshot(root: Path, names) -> dict:
    return {p: ((root / p).read_bytes(), (root / p).stat().st_mtime_ns) for p in names}


# ---------------------------------------------------------------- build

def test_build_writes_notes_index_bib_log_and_schema(store, tmp_path):
    root = tmp_path / "w"
    r = wiki.build(store, root, [A, B, Q, D], query="sparse autoencoders -v iclr neurips")
    papers = store.by_ids([A, B, Q, D])
    keys = re.findall(r"^@\w+\{(.*),$", export.as_bibtex(papers), re.M)  # the cite key rule export uses
    assert sorted(r.added) == sorted(keys) and r.papers == 4 and not (r.refreshed or r.edited or r.skipped)
    assert sorted(p.stem for p in (root / "papers").glob("*.md")) == sorted(keys)
    assert sorted(wiki.bib_keys((root / "refs.bib").read_text(encoding="utf-8"))) == sorted(keys)
    assert r.created == ["AGENTS.md", "CLAUDE.md", "log.md"] and (root / "wiki").is_dir()
    for p in papers:
        meta, body = yaml_subset((root / "papers" / f"{key(root, p.id)}.md").read_text(encoding="utf-8"))
        assert meta["cite_key"] == key(root, p.id) and meta["id"] == p.id and meta["tags"] == []
        assert isinstance(meta["year"], int) and isinstance(meta["authors"], list) and meta["venue"] == p.venue
        assert set(meta) == {"id", "title", "aliases", "authors", "venue", "year", "track", "presentation", "doi", "url",
                             "pdf", "code", "cite_key", "tags", "checksum"}
        assert meta["aliases"] == [wiki._plain(p.title)]
    meta, body = yaml_subset((root / "papers" / f"{key(root, Q)}.md").read_text(encoding="utf-8"))
    assert meta["title"] == 'Quotes "Inside": A Study of \\Backslashes, #Hashes & [Brackets] Søren [31m'
    assert meta["authors"] == ["Zoë O'Neil", 'Al "Bo" Cy']
    assert "# Quotes \"Inside\": A Study of \\Backslashes, #Hashes & \\[Brackets\\]" in body
    assert "ingest | sparse autoencoders -v iclr neurips" in (root / "log.md").read_text(encoding="utf-8")
    assert "@AGENTS.md" in (root / "CLAUDE.md").read_text(encoding="utf-8")
    assert len((root / "AGENTS.md").read_text(encoding="utf-8").splitlines()) <= 80
    assert "added 4 paper notes" in str(r) and "created AGENTS.md, CLAUDE.md, log.md" in str(r)


def test_note_body_and_similar_papers(store, tmp_path):
    root = tmp_path / "w"
    wiki.build(store, root, [A, B, D])
    a = (root / "papers" / f"{key(root, A)}.md").read_text(encoding="utf-8")
    assert "\n# Sparse Autoencoders Find Interpretable Features in Language Models\n\nAnn Lee, Bo Wu\n\n" \
           "ICLR 2024 · oral · cite as `lee2024sparse`\n" in a
    assert "## Abstract\n\nWe train sparse autoencoders" in a and "- [Paper](https://iclr.cc/a)" in a
    similar = a.split("## Similar papers\n\n")[1].split("\n\n")[0].splitlines()
    inside = [line for line in similar if line.startswith("- [[")]
    assert "- [[lee2024scaling]] Scaling Sparse Autoencoders: Dictionary Learning at Scale (ICLR 2024)" in inside
    assert {re.match(r"- \[\[(\w+)\]\]", line)[1] for line in inside} == {"lee2024scaling", "olah2023monosemanticity"}
    outside = [line for line in similar if "not in this wiki" in line]
    assert outside and similar == inside + outside  # papers in the wiki come first
    assert any(line.endswith("`iclr24-probe`") for line in outside)
    assert "icml24-circ" not in a and "cvpr24-vis" not in a  # not the wiki's venues: ICLR, NeurIPS
    d = (root / "papers" / "olah2023monosemanticity.md").read_text(encoding="utf-8")
    assert "NeurIPS 2023 · spotlight" in d and "(no abstract stored yet;" in d
    index = (root / "index.md").read_text(encoding="utf-8")
    assert index.index("### ICLR 2024 (2)") < index.index("### NeurIPS 2023 (1)")
    assert "- [[lee2024sparse]] Sparse Autoencoders Find Interpretable Features in Language Models · oral" in index
    assert "- [[olah2023monosemanticity]] Towards Monosemanticity" in index and "0 wiki pages, 3 papers" in index


def test_code_links_and_no_similar(store, tmp_path):
    root = tmp_path / "w"
    wiki.build(store, root, ["icml24-circ"], similar_k=0)
    text = (root / "papers" / "marks2024sparse.md").read_text(encoding="utf-8")
    assert yaml_subset(text)[0]["code"] == ["https://github.com/saprmarks/feature-circuits"]
    assert "## Similar papers" not in text


def test_rerun_adds_papers_and_never_touches_wiki_or_schema(store, tmp_path):
    root = tmp_path / "w"
    wiki.build(store, root, [A, B, D], query="first")
    (root / "wiki" / "overview.md").write_text("# Overview\n\nSee [[wiki/sae]].\n", encoding="utf-8")
    (root / "wiki" / "sae.md").write_text("---\nsummary: what SAEs find\n---\n# SAEs\n\n[@lee2024sparse]\n", encoding="utf-8")
    with open(root / "AGENTS.md", "a") as f:
        f.write("- our own rule\n")
    (root / "CLAUDE.md").write_text("mine\n", encoding="utf-8")
    mine = ["wiki/overview.md", "wiki/sae.md", "AGENTS.md", "CLAUDE.md"]
    before = snapshot(root, mine)
    r = wiki.build(store, root, [B, C], query="second")
    assert r.added == ["lee2024sparseprobing"] and r.created == [] and r.papers == 4
    assert snapshot(root, mine) == before
    index = (root / "index.md").read_text(encoding="utf-8")
    assert "- [[lee2024sparseprobing]] Sparse Probing of Language Models" in index
    assert "- [[wiki/overview]] Overview" in index and "- [[wiki/sae]] SAEs: what SAEs find" in index
    assert "lee2024sparseprobing" in wiki.bib_keys((root / "refs.bib").read_text(encoding="utf-8"))
    notes = sorted(p.relative_to(root).as_posix() for p in (root / "papers").glob("*.md"))
    settled = snapshot(root, notes + ["index.md", "refs.bib"])
    r = wiki.build(store, root, [A], query="third")
    assert (r.added, r.refreshed, r.edited) == ([], [], []) and snapshot(root, notes + ["index.md", "refs.bib"]) == settled
    assert snapshot(root, mine) == before
    log = (root / "log.md").read_text(encoding="utf-8")
    assert [m[1] for m in re.finditer(r"^## \[\d{4}-\d\d-\d\d\] ingest \| (.*)$", log, re.M)] == ["first", "second",
                                                                                                 "third"]
    assert "- added 1 paper note, refreshed" in log


def test_keys_never_change_when_a_clashing_paper_arrives(store, tmp_path):
    root = tmp_path / "w"
    wiki.build(store, root, [A])
    assert key(root, A) == "lee2024sparse"
    wiki.build(store, root, [C, "cvpr24-vis"])  # both would be lee2024sparse...
    assert key(root, A) == "lee2024sparse"  # ...but A keeps its key, so citations of it hold
    assert key(root, C) == "lee2024sparseprobing"  # as export names it among all three
    assert key(root, "cvpr24-vis") == "lee2024sparseautoencodersvision"
    assert sorted(wiki.bib_keys((root / "refs.bib").read_text(encoding="utf-8"))) == sorted(
        ["lee2024sparse", "lee2024sparseprobing", "lee2024sparseautoencodersvision"])


def test_an_edited_note_is_kept_and_tags_are_the_agents(store, tmp_path):
    root = tmp_path / "w"
    wiki.build(store, root, [A, B])
    a, b = root / "papers" / "lee2024sparse.md", root / "papers" / "lee2024scaling.md"
    a.write_text(a.read_text(encoding="utf-8") + "\nMy own thoughts.\n", encoding="utf-8")
    b.write_text(b.read_text(encoding="utf-8").replace("tags: []", "tags: [sae, scaling]"), encoding="utf-8")
    edited = a.read_bytes()
    r = wiki.build(store, root, [C])
    assert r.edited == ["lee2024sparse"] and a.read_bytes() == edited
    assert "lee2024scaling" in r.refreshed  # C is now in the wiki and similar to B
    assert "tags: [sae, scaling]" in b.read_text(encoding="utf-8") and "[[lee2024sparseprobing]]" in b.read_text(encoding="utf-8")
    assert "lee2024sparse" in wiki.bib_keys((root / "refs.bib").read_text(encoding="utf-8"))
    assert [p for p in wiki.lint(root, store) if "edited" in p] == [
        "papers/lee2024sparse.md: edited by hand, so confpapers no longer refreshes it; put your text in wiki/"]


def test_notes_edited_in_obsidian_keep_the_users_properties(store, tmp_path):
    """Obsidian rewrites the frontmatter when properties are edited (its own quoting and order); keys, tags and
    aliases the user adds are kept, confpapers' own keys and the body still refreshed."""
    root = tmp_path / "w"
    wiki.build(store, root, [A, B])
    b = root / "papers" / "lee2024scaling.md"
    head, body = b.read_text(encoding="utf-8")[4:].split("\n---\n", 1)
    entries = dict(wiki._entries(head + "\n"))
    title = "Scaling Sparse Autoencoders: Dictionary Learning at Scale"
    redone = ["status: read", f"title: '{title}'", "authors: [Ann Lee]", "aliases:", f"- {json.dumps(title)}",
              "- SAE scaling", "tags:", "  - sae", "  - to-read", "rating: 4"]
    redone += [line for k, lines in entries.items() if k not in ("title", "authors", "aliases", "tags")
               for line in lines]
    b.write_text("---\n" + "\n".join(redone) + "\n---\n" + body, encoding="utf-8")
    assert not wiki._edited(wiki._notes(root)[0][B])
    r = wiki.build(store, root, [C])  # C is similar to B: B's list of similar papers grows
    text = b.read_text(encoding="utf-8")
    assert "lee2024scaling" in r.refreshed and not r.edited and "[[lee2024sparseprobing]]" in text
    meta = wiki.frontmatter(text)
    assert meta["status"] == "read" and meta["rating"] == 4 and meta["tags"] == ["sae", "to-read"]
    assert meta["aliases"] == [title, "SAE scaling"] and meta["title"] == title and meta["authors"] == ["Ann Lee"]
    assert text.startswith(f"---\nid: {B}\ntitle: \"{title}\"\naliases:\n  - \"{title}\"\n  - SAE scaling\n")
    assert "\nstatus: read\n" in text and "\nrating: 4\n" in text
    assert wiki.build(store, root, []).refreshed == [] and b.read_text(encoding="utf-8") == text  # settled
    b.write_text(text.replace("title: ", "title: My "), encoding="utf-8")  # one of confpapers' own keys: that's an edit
    assert wiki.build(store, root, []).edited == ["lee2024scaling"]
    b.write_text(text.replace("## Abstract", "## Abstract\n\nMy summary."), encoding="utf-8")  # and so is the text
    assert wiki.build(store, root, []).edited == ["lee2024scaling"]


def test_frontmatter_reads_the_yaml_obsidian_writes():
    text = ("---\ntitle: \"A: B\"\nplain: just text # a comment\nquoted: 'it''s'\nyear: 2024\nempty:\nnone: null\n"
            "flow: [a, \"b, c\", 'd']\nblock:\n  - x\n  - \"y: z\"\n-   w\nlong: \"folded over\n  two lines\"\n"
            "text: |\n  line one\n  line two\nyes: true\nnested:\n  a: 1\n---\nbody\n")
    assert wiki.frontmatter(text) == {"title": "A: B", "plain": "just text", "quoted": "it's", "year": 2024,
                                      "empty": None, "none": None, "flow": ["a", "b, c", "d"],
                                      "block": ["x", "y: z", "w"], "long": "folded over two lines",
                                      "text": "line one\nline two", "yes": True, "nested": "a: 1"}
    assert wiki.frontmatter("no frontmatter\n") == {} and wiki.frontmatter("---\n---\nbody") == {}


def test_notes_are_valid_yaml(store, tmp_path):
    yaml = pytest.importorskip("yaml")
    root = tmp_path / "w"
    wiki.build(store, root, [A, B, C, Q, D, "icml24-circ"])
    for path in (root / "papers").glob("*.md"):
        text = path.read_text(encoding="utf-8")
        assert yaml.safe_load(text[4:].split("\n---\n")[0]) == wiki.frontmatter(text), path.name


def test_which_wiki(store, tmp_path, monkeypatch):
    home = tmp_path / "home"
    assert wiki.choose(cwd=tmp_path) == (home / "confpapers-wiki", "the default; --dir or --vault names another")
    wiki.build(store, tmp_path / "w", [A])
    deep = tmp_path / "w" / "wiki" / "topics"
    deep.mkdir()
    assert wiki.choose(cwd=deep) == (tmp_path / "w", "the wiki this folder is in")
    assert wiki.choose(dir="~/x", cwd=deep)[0] == home / "x"
    monkeypatch.setenv("CONFPAPERS_WIKI", "~/env")
    assert wiki.choose(cwd=tmp_path)[0] == home / "env"
    assert wiki.locate("rel/../there") == Path.cwd() / "there"
    (tmp_path / "plain").mkdir()
    (tmp_path / "plain" / "index.md").write_text("# My index\n", encoding="utf-8")
    assert not wiki.is_wiki(tmp_path / "plain") and wiki.is_wiki(tmp_path / "w")


def test_vault_folder(tmp_path):
    vaults = {"x": {"path": str(tmp_path / "My Vault")}, "y": {"path": str(tmp_path / "a" / "my vault")},
              "z": {"path": str(tmp_path / "Other")}, "w": "junk"}
    for v in vaults.values():
        if isinstance(v, dict):
            Path(v["path"]).mkdir(parents=True)
    (tmp_path / "obsidian.json").write_text(json.dumps({"vaults": vaults}), encoding="utf-8")
    assert wiki.vaults() == [tmp_path / "My Vault", tmp_path / "a" / "my vault", tmp_path / "Other"]  # by name
    assert wiki.vault_folder("other") == tmp_path / "Other" / "confpapers"
    assert wiki.vault_folder("OTHER/research/wiki/") == tmp_path / "Other" / "research" / "wiki"
    with pytest.raises(wiki.VaultError, match='2 Obsidian vaults are named "my vault"') as e:
        wiki.vault_folder("my vault")
    assert len(e.value.vaults) == 2
    with pytest.raises(wiki.VaultError, match="you have 3 Obsidian vaults"):
        wiki.vault_folder("")
    with pytest.raises(ValueError, match="hidden folder"):
        wiki.vault_folder("Other/.obsidian/x")
    (tmp_path / "obsidian.json").write_text("not json", encoding="utf-8")
    assert wiki.vaults() == []


def test_open_in_obsidian(store, tmp_path, monkeypatch):
    opened = []
    monkeypatch.setattr(wiki, "_launch", lambda url: opened.append(url) or True)
    vault = tmp_path / "My Vault"
    wiki.build(store, vault / "confpapers", [A])
    assert "couldn't find" not in wiki.open_in_obsidian(vault / "confpapers")  # no vault list: tried anyway
    (tmp_path / "obsidian.json").write_text(json.dumps({"vaults": {"x": {"path": str(vault)}}}), encoding="utf-8")
    assert wiki.open_in_obsidian(vault / "confpapers") == "opened in Obsidian"
    assert opened[-1] == "obsidian://open?path=" + quote(str(vault / "confpapers" / "index.md"), safe="/")  # C%3A%5C...
    assert "%20" in opened[-1] and " " not in opened[-1]
    assert "Open folder as vault" in wiki.open_in_obsidian(tmp_path / "elsewhere") and len(opened) == 2
    monkeypatch.setattr(wiki, "_launch", lambda url: False)
    assert "couldn't open" in wiki.open_in_obsidian(vault)


def test_refs_bib_keeps_other_entries_and_their_keys(store, tmp_path):
    root = tmp_path / "w"
    wiki.build(store, root, [A])
    bib = root / "refs.bib"
    probe = export.as_bibtex(store.by_ids([C])).replace("{lee2024sparseprobing,", "{leeprobing,").replace(
        "{lee2024sparse,", "{leeprobing,")
    other = "@misc{smith2020foo,\n  title = {Foo},\n  year = {2020}\n}\n"
    bib.write_text(bib.read_text(encoding="utf-8") + "\n" + other + "\n" + probe, encoding="utf-8")  # as `confpapers get --append` would add them
    wiki.build(store, root, [C])
    text = bib.read_text(encoding="utf-8")
    assert key(root, C) == "leeprobing" and text.count("Sparse Probing of Language Models") == 1
    assert other in text and sorted(wiki.bib_keys(text)) == ["lee2024sparse", "leeprobing", "smith2020foo"]
    wiki.build(store, root, [])
    assert bib.read_text(encoding="utf-8") == text


def test_unknown_ids_and_stale_notes(store, tmp_path):
    root = tmp_path / "w"
    r = wiki.build(store, root, [store.by_ids([A])[0], Paper("arXiv", 2024, "Elsewhere", id="W123"), "nope/1"])
    assert r.added == ["lee2024sparse"] and r.skipped == ["W123", "nope/1"]
    wiki.build(store, root, [B])
    note = (root / "papers" / "lee2024scaling.md").read_bytes()
    with store.db:
        store.db.execute("DELETE FROM papers WHERE id = ?", (B,))
    r = wiki.build(store, root, [])
    assert r.stale == ["lee2024scaling"] and r.papers == 2
    assert (root / "papers" / "lee2024scaling.md").read_bytes() == note
    assert "lee2024scaling" in wiki.bib_keys((root / "refs.bib").read_text(encoding="utf-8"))
    assert "[[lee2024scaling]]" in (root / "index.md").read_text(encoding="utf-8")
    assert "ingest | refresh" in (root / "log.md").read_text(encoding="utf-8")


def test_a_folder_with_its_own_index_is_refused(store, tmp_path):
    (tmp_path / "index.md").write_text("# My vault\n", encoding="utf-8")
    with pytest.raises(ValueError, match="wasn't written by confpapers"):
        wiki.build(store, tmp_path, [A])
    assert (tmp_path / "index.md").read_text(encoding="utf-8") == "# My vault\n" and not (tmp_path / "papers").exists()


def test_symlinked_refs_bib_stays_a_link(store, tmp_path):
    root, elsewhere = tmp_path / "w", tmp_path / "synced.bib"
    root.mkdir()
    elsewhere.write_text("@misc{mine,\n  title = {Mine}\n}\n", encoding="utf-8")
    (root / "refs.bib").symlink_to(elsewhere)
    wiki.build(store, root, [A])
    assert (root / "refs.bib").is_symlink() and wiki.bib_keys(elsewhere.read_text(encoding="utf-8")) == ["lee2024sparse", "mine"]


def test_threaded_ranking_matches_one_at_a_time(store, monkeypatch):
    papers = store.by_ids([A, B, C, D])
    terms = wiki._distinctive(store.db, [wiki._words(p) for p in papers])
    one = wiki._rank(store, terms)
    opened = []
    connect = wiki.sqlite3.connect
    monkeypatch.setattr(wiki.sqlite3, "connect", lambda *a, **k: opened.append(a) or connect(*a, **k))
    assert wiki._rank(store, terms * 10) == one * 10 and opened  # 40 lists: matched on several connections
    assert all(rs for rs in one)


# ---------------------------------------------------------------- lint

def test_lint_passes_a_clean_wiki(store, tmp_path):
    root = tmp_path / "w"
    wiki.build(store, root, [A, B, D])
    (root / "wiki" / "overview.md").write_text("# Overview\n\n[[wiki/sae]] [[sae|SAEs]] [[lee2024sparse#Abstract]]\n"
                                               "[[Sparse Autoencoders Find Interpretable Features in Language Models]] "
                                               "[[confpapers/wiki/more]] [[../papers/lee2024scaling|scaling]]\n", encoding="utf-8")
    (root / "wiki" / "more.md").write_text("---\naliases: [More SAEs]\n---\n# More\n\n[[More SAEs]]\n", encoding="utf-8")
    (root / "wiki" / "sae.md").write_text("# SAEs\n\nThey work [@lee2024sparse; @lee2024scaling, p. 3] "
                                          "\\citep[see][]{olah2023monosemanticity}.\n", encoding="utf-8")
    assert wiki.lint(root, store) == []


def test_lint_finds_each_problem(store, tmp_path):
    root = tmp_path / "w"
    wiki.build(store, root, [A, B, D])
    (root / "wiki" / "overview.md").write_text(
        "# Overview\n\n[[wiki/topic]] and [[nosuchpage]]. See `[[in code]]`.\n```\n[[fenced]] \\cite{fenced}\n```\n", encoding="utf-8")
    (root / "wiki" / "topic.md").write_text(
        "# Topic\n\nSAEs [@lee2024sparse; @ghost2020] and \\citep{lee2024scaling,nokey}. Mail a@b.com [x@y.org].\n"
        "\\[@escaped\\] [[lee2024sparse]] [[wiki/orphan]]\n", encoding="utf-8")
    (root / "wiki" / "orphan.md").write_text("# Orphan\n\n[[wiki/orphan]]\n", encoding="utf-8")  # a link to itself doesn't count
    (root / "papers" / "notes.md").write_text("just text\n", encoding="utf-8")
    d = root / "papers" / "olah2023monosemanticity.md"
    d.write_text(d.read_text(encoding="utf-8").replace("Chris Olah\n", "Chris Olah and friends\n"), encoding="utf-8")
    with open(root / "refs.bib", "a") as f:
        f.write("\n@misc{LEE2024SPARSE,\n  title = {Again}\n}\n")
    with store.db:
        store.db.execute("DELETE FROM papers WHERE id = ?", (B,))
    (root / "wiki" / "topic.md").write_text((root / "wiki" / "topic.md").read_text(encoding="utf-8").replace(" [[wiki/orphan]]", ""), encoding="utf-8")
    assert sorted(wiki.lint(root, store)) == sorted([
        "refs.bib: key lee2024sparse is used 2 times",
        "wiki/overview.md:3: broken link [[nosuchpage]]",
        "wiki/topic.md:3: citation key ghost2020 isn't in refs.bib",
        "wiki/topic.md:3: citation key nokey isn't in refs.bib",
        "wiki/orphan.md: orphan page; link it from another page (or from wiki/overview.md)",
        "papers/notes.md: not a confpapers note (no paper id); move it to wiki/",
        "papers/olah2023monosemanticity.md: edited by hand, so confpapers no longer refreshes it; put your text in "
        "wiki/",
        "papers/lee2024scaling.md: paper iclr24-scale isn't in the store",
    ])
    (root / "refs.bib").unlink()
    problems = wiki.lint(root, store)
    assert "refs.bib: missing; `confpapers wiki` writes it" in problems
    assert "wiki/topic.md:3: citation key lee2024sparse isn't in refs.bib" in problems
    assert wiki.lint(tmp_path / "nothing", store) == [f"{tmp_path / 'nothing'}: no such folder"]


def test_ids_from_text():
    assert wiki.ids("ICLR-2024/a\n\n  NeurIPS-2023/b \n") == ["ICLR-2024/a", "NeurIPS-2023/b"]
    assert wiki.ids('{"id": "x/1", "title": "T"}\n{"id": "x/2"}\nnot json {\n') == ["x/1", "x/2", "not json {"]
    assert wiki.ids('[{"id": "x/1"}, {"title": "no id"}]') == ["x/1"]
    assert wiki.ids('{"total": 2, "results": [{"id": "x/1"}, {"id": "x/2"}], "warnings": []}') == ["x/1", "x/2"]
    assert wiki.ids("") == []


# ---------------------------------------------------------------- the skill

def _commands(text: str) -> list[list[str]]:
    """The example command lines in a document (indented `confpapers ...`), as arguments, without pipes and
    redirections."""
    out = []
    for line in re.findall(r"^ {4}(confpapers .*)$", text, re.M):
        line = re.split(r"\s+#\s", line)[0]
        for part in re.split(r"\s\|\s", line):
            args = shlex.split(re.split(r"\s<\s", part)[0])
            if args and args[0] == "confpapers":
                out.append(args[1:])
    return out


@pytest.mark.parametrize("name", ["SKILL.md", "AGENTS.md"])
def test_example_commands_parse(name):
    commands = _commands(wiki.skill_text() if name == "SKILL.md" else wiki.AGENTS)
    assert len(commands) >= 5
    for args in commands:
        cli.parser().parse_args(args)  # exits (fails the test) on a command or option the CLI doesn't have


def test_skill_frontmatter():
    text = wiki.skill_text()
    m = re.match(r"---\nname: (.*)\ndescription: (.*)\n---\n", text)
    assert m and m[1] == "confpapers" and re.fullmatch(r"[a-z0-9-]{1,64}", m[1])
    assert 100 < len(m[2]) <= 1024 and "<" not in m[2] and "Use it when" in m[2]
    assert len(text.splitlines()) <= 120
    for needed in ("-f jsonl", "stderr", "confpapers abstracts", "confpapers cite", "--append refs.bib",
                   "wiki --lint", "--offline", "Exit status 1", "confpapers get", "cite_key"):
        assert needed in text
    for doc in (text, wiki.AGENTS):  # -f json is a plain array; totals and warnings are on stderr
        assert '"total"' not in doc and '"results"' not in doc and "warnings\"" not in doc


def test_install_skill(tmp_path):
    path = wiki.install_skill(tmp_path)
    assert path == tmp_path / ".claude" / "skills" / "confpapers" / "SKILL.md"
    assert path.read_text(encoding="utf-8") == wiki.skill_text()


def test_skill_ships_in_the_wheel(tmp_path):
    if not shutil.which("uv"):
        pytest.skip("uv isn't installed")
    root = Path(__file__).resolve().parents[1]
    done = subprocess.run(["uv", "build", "--wheel", "--offline", "-o", str(tmp_path)], cwd=root,
                          capture_output=True, text=True, env={**os.environ, "HOME": UV_HOME})
    if done.returncode:
        pytest.skip(f"can't build a wheel offline here: {done.stderr.strip()[-200:]}")
    names = zipfile.ZipFile(next(tmp_path.glob("*.whl"))).namelist()
    assert "confpapers/agent/SKILL.md" in names and "confpapers/wiki.py" in names
