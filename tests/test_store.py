"""Store, query helpers and exports (offline)."""
import dataclasses
import sqlite3
import threading
import time
from datetime import datetime, timedelta, timezone

import pytest

from confpapers import export, sources, store as store_mod
from confpapers.sources import Paper
from confpapers.store import Store
from confpapers.text import clean_abstract, fts_query, name_matches, name_tokens, plain_letters, split_name, split_query

PAPERS = [  # (title, authors, abstract, track)
    ("Diffusion Models Beat GANs", ["Prafulla Dhariwal", "Alex Nichol"], "Image synthesis with diffusion.", "main"),
    ("Video Diffusion Models", ["Jonathan Ho", "Tim Salimans"], "We extend diffusion to video.", "main"),
    ("Deep Residual Learning", ["Kaiming He", "Xiangyu Zhang"], "Residual networks for image recognition.", "main"),
    ("Masked Autoencoders Are Scalable Vision Learners", ["Kaiming He", "Xinlei Chen"], "", "main"),
    ("Søren's Kernel Methods", ["Søren Hauberg", "Ross B. Girshick"], "Kernels on manifolds.", "demo"),
]


def _fake(venue, year):
    if venue == "ICCV":
        raise sources.NotAvailable("odd years only")
    return [Paper(venue, year, t, list(a), ab, track=tr, id=f"{venue}-{year}/{i}", page=f"https://{venue}.org/{i}")
            for i, (t, a, ab, tr) in enumerate(PAPERS)]


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setattr(sources, "fetch", _fake)
    s = Store(tmp_path / "p.db")
    s.ensure(["ICML", "CVPR"], [2023, 2024])
    return s


# ---------------------------------------------------------------- text helpers

def test_split_query():
    assert split_query('diffusion -video -"image editing" chain-of-thought --') == (
        "diffusion chain-of-thought --", ["video", '"image editing"'])
    assert split_query("") == ("", [])


def test_names():
    assert name_tokens("Jörg  Müller-Lüdenscheidt") == ["jorg", "muller", "ludenscheidt"]
    assert name_matches(["k", "he"], "Kaiming He") and name_matches(["he", "kaiming"], "Kaiming He")
    assert name_matches(["kaiming", "he"], "K. He") and name_matches(["ross", "girshick"], "Ross B. Girshick")
    assert not name_matches(["william"], "Bob Williams") and not name_matches(["k", "k"], "Kaiming He")
    assert split_name("Laurens van der Maaten") == ("Laurens", "van der Maaten", "")
    assert split_name("Ruben Gonzalez Jr.") == ("Ruben", "Gonzalez", "Jr.")
    assert split_name("Plato") == ("", "Plato", "")


# ---------------------------------------------------------------- search

def test_author_matching(store):
    assert len(store.search(author="Kaiming He")) == 8  # 2 papers x 4 venue-years
    assert len(store.search(author="K. He", venues="ICML", years=2024)) == 2
    assert len(store.search(author="he kaiming", venues="ICML", years=2024)) == 2
    assert len(store.search(author="soren hauberg", venues="ICML", years=2024)) == 0  # ø isn't o, as in the index
    assert len(store.search(author="Søren", venues="ICML", years=2024)) == 1
    assert len(store.search(author="Ross Girshick", venues="ICML", years=2024)) == 1  # middle initial skipped
    assert store.search(author="Alex Dhariwal") == []  # the two names belong to different people
    assert store.search(author="Kaiming Zhang") == []


def test_several_authors_means_all_of_them(store):
    q = dict(venues="ICML", years=2024)
    assert [p.title for p in store.search(author=["Kaiming He", "Xiangyu Zhang"], **q)] == ["Deep Residual Learning"]
    assert [p.title for p in store.search(author=["xinlei chen", "K. He"], **q)] == [
        "Masked Autoencoders Are Scalable Vision Learners"]  # each name matched the way a single one is
    assert store.search(author=["Kaiming He", "Alex Nichol"]) == []  # never on the same paper
    assert store.count(author=["Kaiming He", "Xiangyu Zhang"]) == 4  # 1 paper x 4 venue-years
    assert store.trend(author=["Kaiming He", "Xiangyu Zhang"], years=2024) == [("ICML", 2024, 1, 5),
                                                                               ("CVPR", 2024, 1, 5)]
    assert store.count(author=["Kaiming He", "K. He"]) == 8  # two names for one person: that person's papers
    assert store.count(author=["Kaiming He", ""]) == store.count(author="Kaiming He") == 8  # blank names are ignored
    assert store.count(author=[]) == store.count() == 20
    assert len(store_mod.papers(author=("Kaiming He", "Xinlei Chen"), store=store)) == 4


TITLES = {  # (venue, year): [(title, abstract)]. The famous papers have no abstract stored, as in NeurIPS, and many
    # authors; then bm25 alone ranks them below the newer papers that borrow their titles, as it did on the real store.
    ("NeurIPS", 2014): [("Generative Adversarial Nets", "")],
    ("NeurIPS", 2017): [("Attention is All you Need", "")],
    ("NeurIPS", 2020): [("Denoising Diffusion Probabilistic Models", "")],
    ("ICML", 2023): [("Consistency Models", "")],
    ("ICLR", 2026): [
        ("Attention Is All You Need for KV Cache in Diffusion LLMs", "Is attention all you need? Attention is all "
         "you need for the cache, if you need it: attention is all."),
        ("Tensor Product Attention Is All You Need", "Attention is all you need, and all you need is attention."),
        ("Multi-Bridge Denoising Diffusion Probabilistic Models", "Denoising diffusion probabilistic models, or "
         "diffusion models, are probabilistic models for denoising."),
        ("Improved Techniques for Training Consistency Models", "Consistency models are models with consistency."),
        ("Consistency Models Made Easy", "Training consistency models made easy: consistency models, models."),
        ("SCoT: Unifying Consistency Models and Rectified Flows", "Consistency models meet flows."),
        ("Triple Generative Adversarial Nets", "Generative adversarial nets (GANs) are generative nets."),
        ("Dual Discriminator Generative Adversarial Nets", "Adversarial nets, generative adversarial nets."),
    ],
}


@pytest.fixture
def famous(tmp_path, monkeypatch):
    many = [f"Author{i} Person{i}" for i in range(12)]
    monkeypatch.setattr(sources, "fetch", lambda v, y: [
        Paper(v, y, t, ["A. Author"] if ab else many, ab, id=f"{v}-{y}/{i}") for i, (t, ab) in enumerate(TITLES[v, y])])
    s = Store(tmp_path / "f.db")
    for v, y in TITLES:
        s.sync(v, y)
    return s


@pytest.mark.parametrize("title", ["Attention Is All You Need", "Denoising Diffusion Probabilistic Models",
                                   "Consistency Models", "Generative Adversarial Nets"])
def test_exact_title_comes_first(famous, title):
    import confpapers
    for query in (title, f'"{title}"', f'"{title}" -video', title.lower()):
        for title_only in (False, True):
            first = famous.search(query, title_only=title_only)[0]
            assert first.title.lower() == title.lower(), (query, title_only)
        assert confpapers.papers(query=query, store=famous)[0].title.lower() == title.lower()  # the Python API


def test_titles_starting_with_the_phrase_come_next(famous):
    got = [p.title for p in famous.search('"Consistency Models"')]
    assert got[:2] == ["Consistency Models", "Consistency Models Made Easy"] and len(got) == 4
    got = [p.title for p in famous.search('"Attention Is All You Need"', title_only=True)]
    assert got == ["Attention is All you Need", "Attention Is All You Need for KV Cache in Diffusion LLMs",
                   "Tensor Product Attention Is All You Need"]
    # Without that paper in scope, or with another sort, nothing changes.
    assert famous._title_first('"Consistency Models"', ["ICLR"], [], [], []) == ([], [])
    assert famous._title_first("consistency", [], [], [], []) == ([], [])
    years = [p.year for p in famous.search('"Consistency Models"', sort="oldest")]
    assert years == sorted(years)


def test_ligatures_and_math_letters_are_stored_plain(tmp_path, monkeypatch):
    from confpapers import display
    monkeypatch.setattr(sources, "fetch", lambda v, y: [
        Paper(v, y, "InfinityStar: Uniﬁed Spacetime Modeling", ["Geoﬀrey Wolfer"], "Abstract: We study ℓ1-regularized "
              "ﬁne-tuning of 𝑁 models in O(n²) time with TrueSkill™ and ＧＰＵ kernels.", id=f"{v}-{y}/0"),
        Paper(v, y, "Abstractive Summarization", ["B"], "Abstract reasoning helps summaries.", id=f"{v}-{y}/1")])
    s = Store(tmp_path / "p.db")
    s.sync("NeurIPS", 2025)
    q, p = s.search(sort="title")
    assert p.title == "InfinityStar: Unified Spacetime Modeling" and p.authors == ["Geoffrey Wolfer"]
    assert p.abstract == ("We study l1-regularized fine-tuning of N models in O(n²) time with TrueSkill™ and GPU "
                          "kernels.")
    assert q.abstract == "Abstract reasoning helps summaries."  # the word, not a label
    for query in ("unified spacetime", "Uniﬁed", "fine-tuning", "l1", "TrueSkill", "GPU", '"N models"'):
        assert s.search(query) == [p], query
    assert s.search(author="Geoffrey Wolfer") == [p] == s.search(author="Geoﬀrey")
    assert s.search("abstract") == [q]
    hl = display.highlighter("unified")  # highlights fall on the stored text, as shown
    assert [p.title[a:b] for a, b in display._marks(p.title, hl)] == ["Unified"]


def test_plain_letters_and_abstract_labels():
    assert plain_letters("Uniﬁed ﬂow, Geoﬀrey") == "Unified flow, Geoffrey"
    assert plain_letters("ℓ1 and ℓ₂, Best-of-𝑁, ＡＩ, µP, ϵ") == "l1 and l₂, Best-of-N, AI, μP, ε"
    for kept in ("O(n²) xₜ ①", "TrueSkill™ 37℃ ½", "Schrödinger’s café", "", None, "plain"):
        assert plain_letters(kept) == kept
    for text, clean in [("Abstract: We x.", "We x."), ("ABSTRACT. We x.", "We x."), ("Abstract—We x.", "We x."),
                        (" abstract - We x.", "We x."), ("ABSTRACT We x.", "We x."), ("Abstract-- We x.", "We x."),
                        ("Abstract-level reasoning.", "Abstract-level reasoning."),
                        ("Abstractive summaries.", "Abstractive summaries."), ("", ""), (None, None),
                        ("Abstract reasoning.", "Abstract reasoning.")]:
        assert clean_abstract(text) == clean, text


def test_exclude_sort_offset_count(store):
    q = dict(venues="ICML", years=2024)
    assert {p.title for p in store.search("diffusion -video", **q)} == {"Diffusion Models Beat GANs"}
    assert {p.title for p in store.search('diffusion -"video diffusion"', **q)} == {"Diffusion Models Beat GANs"}
    assert len(store.search("-diffusion", **q)) == 3  # only exclusions: everything else
    assert store.count("-diffusion", **q) == 3 and store.count("diffusion") == 8 and store.count() == 20
    assert store.count(author="K He", **q) == 2
    titles = [p.title for p in store.search(sort="title", **q)]
    assert titles == sorted(titles, key=str.lower)
    years = [p.year for p in store.search("diffusion", sort="oldest")]
    assert years == sorted(years)
    assert [p.year for p in store.search("diffusion", sort="year")] == sorted(years, reverse=True)
    everything = store.search()
    assert [p.year for p in everything] == sorted((p.year for p in everything), reverse=True)
    assert store.search(limit=3, offset=2) == everything[2:5]
    assert store.search(author="Kaiming He", limit=2, offset=1) == store.search(author="Kaiming He")[1:3]
    with pytest.raises(ValueError):
        store.search(sort="nope")
    for q in ["NOT", "-", "x NOT -y", '-"', "AND -OR"]:
        store.search(q), store.count(q), store.trend(q)  # must not raise


def titles(ps):
    return sorted(p.title for p in ps)


def test_leading_not_excludes(store):
    q = dict(venues="ICML", years=2024)
    everything = titles(store.search(**q))
    for query, same_as in [("NOT video", "-video"), ('NOT "video diffusion"', '-"video diffusion"'),
                           ("NOT video diffusion", "diffusion -video"), ("NOT (video OR residual)", "-video -residual"),
                           ("NOT video NOT residual", "-video -residual"), ("-kernels NOT video", "-kernels -video"),
                           ("diffusion AND NOT video", "diffusion -video"), ("diffusion NOT video", "diffusion -video")]:
        got = titles(store.search(query, **q))
        assert got == titles(store.search(same_as, **q)) and got != everything, query
        assert store.count(query, **q) == len(got) and sum(r[2] for r in store.trend(query, **q)) == len(got)
    assert not any("diffusion" in (p.title + p.abstract).lower() for p in store.search("NOT diffusion"))
    assert store.count("NOT diffusion") == 12  # 3 of 5 papers in each of 4 venue-years


@pytest.mark.parametrize("query", ["diffusion OR NOT video", "(NOT video) diffusion", "NOT video OR residual",
                                   "diffusion NOT NOT video", "diffusion NOT OR video"])
def test_not_that_cant_keep_its_meaning_is_an_error(store, query):
    for fn in (store.search, store.count, store.trend):
        with pytest.raises(ValueError, match="NOT"):
            fn(query)


def test_harmless_query_slips_are_mended(store):
    q = dict(venues="ICML", years=2024)
    same = lambda a, b: titles(store.search(a, **q)) == titles(store.search(b, **q))
    assert same("(diffusion OR residual", "(diffusion OR residual)")  # a stray "(" is closed
    assert same("diffusion OR residual) deep", "(diffusion OR residual) deep")  # a stray ")" is opened
    assert same("diffusion AND", "diffusion") and same("OR diffusion", "diffusion") and same("diffusion OR", "diffusion")
    assert same("diffusion NOT", "diffusion") and same("diffusion NOT -video", "diffusion -video")
    assert same("diffusion () video", "diffusion video") and same("()", "")
    assert store.search("AND OR", **q) == []  # nothing but operators: looked for as words, which no paper has
    assert len(store.search("NOT", **q)) == 0 and store.count("(") == 20


def test_query_shapes():
    assert fts_query("a AND NOT b") == '"a" NOT "b"'
    assert fts_query("(a OR b") == '( "a" OR "b" )'
    assert fts_query("a OR b) c") == '( "a" OR "b" ) AND "c"'
    assert fts_query("a OR") == '"a"' and fts_query("AND a") == '"a"' and fts_query("a ()") == '"a"'
    assert fts_query("AND OR") == '"AND" AND "OR"' and fts_query("NOT") == '"NOT"'
    assert fts_query("a OR b NOT c d") == '"a" OR "b" NOT "c" AND "d"'
    assert split_query("NOT video diffusion") == ("diffusion", ["video"])
    assert split_query('NOT "a b" x -y') == ("x", ['"a b"', "y"])
    assert split_query("NOT (a OR b) c") == ("c", ["( a OR b )"])
    assert split_query("x NOT y") == ("x NOT y", [])  # left to the index, which counts it faster
    assert split_query("NOT x OR y") == ("NOT x OR y", [])  # (NOT x) OR y: not an exclusion
    assert split_query("(NOT x) y") == ("( NOT x ) y", [])
    assert split_query("NOT (a -b) c") == ("NOT ( a ) c", ["b"])  # not a plain group: fts_query will refuse it


def test_fts_errors_become_value_errors(store):
    def broken(query):
        raise sqlite3.OperationalError("fts5: syntax error near x")
    with pytest.raises(ValueError, match="can't search for 'x'"):
        store._checked(broken, "x")


def test_all_venues(store):
    for v in ("all", "ALL", ["All"]):
        assert len(store.search(venues=v)) == 20 and store.count(venues=v, years=2024) == 10
        assert [r[0] for r in store.trend(venues=v, years=2024)] == ["ICML", "CVPR"]
        assert len(store.by_title(v, 2023)) == 5 and store.missing_abstracts(v, 2024) == (2, 10)
        assert store.similar("Diffusion Models Beat GANs", venues=v, years=2024)
    log = []
    store.ensure("all", 2025, log.append)
    assert sorted(v for v, y in store.synced() if y == 2025) == sorted(set(sources.VENUES) - {"ICCV", "ECCV"})
    assert "skipped: odd years only" in log  # ICCV (from the fake download) ...
    assert "skipped: ECCV is held in even years, so there is no ECCV 2025" in log  # ... and ECCV (no download)
    assert len(store_mod.papers("all", 2025, store=store)) == 30


def test_years_with_no_papers_are_remembered(tmp_path, monkeypatch):
    calls, now = [], datetime.now(timezone.utc).year

    def fetch(venue, year):
        calls.append((venue, year))
        if not ready:
            raise sources.NotAvailable(f"{venue} {year} has no papers online yet")
        return [Paper(venue, year, "Out Now", id=f"{venue}-{year}/1")]

    monkeypatch.setattr(sources, "fetch", fetch)
    s, log, ready = Store(tmp_path / "p.db"), [], False
    s.ensure("NeurIPS", [now, now - 5], log.append)
    assert len(calls) == 2 and log[-1] == f"skipped: NeurIPS {now} has no papers online yet"
    log.clear()
    s.ensure("NeurIPS", [now, now - 5], log.append)  # nothing is fetched again ...
    assert len(calls) == 2 and log == [f"skipped: NeurIPS {y} has no papers online yet (checked just now; "
                                       "sync --refresh checks again)" for y in (now - 5, now)]
    s.ensure("NeurIPS", now, refresh=True)  # ... unless asked to
    assert len(calls) == 3
    with pytest.raises(sources.NotAvailable):  # sync() remembers too
        s.sync("NeurIPS", now - 1)
    assert s.db.execute("SELECT COUNT(*) FROM unavailable").fetchone()[0] == 3

    def checked(days_ago):
        at = (datetime.now(timezone.utc) - timedelta(days=days_ago)).isoformat(timespec="seconds")
        s.db.execute("UPDATE unavailable SET at=?", (at,))
        s.db.commit()

    checked(2)  # a day for recent years, a week for older ones
    log.clear()
    s.ensure("NeurIPS", [now, now - 5], log.append)
    day = datetime.now(timezone.utc) - timedelta(days=2)
    assert calls[-1] == ("NeurIPS", now) and len(calls) == 5
    assert log[0] == f"skipped: NeurIPS {now - 5} has no papers online yet (checked on {day:%Y-%m-%d}; " \
                     "sync --refresh checks again)"
    checked(8)
    ready = True
    s.ensure("NeurIPS", [now, now - 5], log.append)
    assert calls[-2:] == [("NeurIPS", now - 5), ("NeurIPS", now)] and len(s.search()) == 2
    assert s.db.execute("SELECT venue, year FROM unavailable").fetchall() == [("NeurIPS", now - 1)]


def test_trend(store):
    rows = store.trend("diffusion", venues=["ICML", "CVPR"])
    assert rows[0] == ("ICML", 2023, 2, 5) and len(rows) == 4
    assert [r[0] for r in rows] == ["ICML", "ICML", "CVPR", "CVPR"]  # venues in their usual order
    assert store.trend(author="K. He", years=2024) == [("ICML", 2024, 2, 5), ("CVPR", 2024, 2, 5)]
    assert store.trend("residual", title_only=True, venues="ICML", years=2024) == [("ICML", 2024, 1, 5)]
    table = export.trend_text(rows)
    assert table.splitlines()[0].split() == ["year", "ICML", "CVPR", "all"] and "40.0%" in table
    assert export.trend_csv(rows).splitlines()[1] == "ICML,2023,2,5,0.4000"


def test_similar(store):
    sim = store.similar("Diffusion Models Beat GANs", venues="ICML", years=2024)
    assert sim and sim[0].title == "Video Diffusion Models"
    assert all(p.title != "Diffusion Models Beat GANs" for p in sim)  # not the paper itself, in any year
    by_text = store.similar("residual networks recognise images", venues="ICML")
    assert by_text[0].title == "Deep Residual Learning"
    assert store.similar("") == [] and store.similar("the of and") == []
    (resnet,) = store.search("residual", venues="CVPR", years=2023)
    assert store.similar(resnet, limit=1)[0].title != resnet.title  # a Paper works too


def test_by_title(store):
    found = store.by_title(keys={"deepresiduallearning", "nothere"})
    assert list(found) == ["deepresiduallearning"] and found["deepresiduallearning"].year == 2024  # newest wins
    assert len(store.by_title("CVPR", 2023)) == 5 and store.by_title(keys=set()) == {}
    assert [p.id for p in store.by_ids(["CVPR-2023/2", "nope", "ICML-2024/0"])] == ["CVPR-2023/2", "ICML-2024/0"]


# ---------------------------------------------------------------- schema

def _v0_store(path):
    """A database as the first version of confpapers left it."""
    db = sqlite3.connect(path)
    db.executescript(store_mod.SCHEMA)
    db.execute("INSERT INTO papers(id, venue, year, title, authors, abstract) "
               "VALUES ('ICML-2024/x', 'ICML', 2024, 'Old Paper: Kept', '[\"Ann Lee\"]', 'old text')")
    db.execute("INSERT INTO syncs VALUES ('ICML', 2024, 1, 'then')")
    db.commit()
    db.close()


def test_migration_from_first_version(tmp_path):
    _v0_store(tmp_path / "old.db")
    s = Store(tmp_path / "old.db")
    assert s.db.execute("PRAGMA user_version").fetchone()[0] == len(store_mod.MIGRATIONS)
    assert s.db.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    assert list(s.by_title(keys={"oldpaperkept"})) == ["oldpaperkept"]
    assert s.search("old text")[0].authors == ["Ann Lee"]
    # Rows that bypass Store (an older copy of the code, the sqlite3 shell) get their title key on the next open.
    s.db.execute("INSERT INTO papers(id, venue, year, title, authors, abstract) "
                 "VALUES ('ICML-2024/y', 'ICML', 2024, 'Added Later', '[]', '')")
    s.db.commit()
    assert "addedlater" in Store(tmp_path / "old.db").by_title()
    # Updating a column the index doesn't cover leaves the index alone; text updates still reach it.
    s.db.execute("UPDATE papers SET url='u'")
    s.db.execute("UPDATE papers SET abstract='brand new' WHERE id='ICML-2024/x'")
    s.db.commit()
    assert [p.id for p in s.search("brand new")] == ["ICML-2024/x"] and not s.search("old text")
    assert s.db.execute("INSERT INTO fts(fts, rank) VALUES('integrity-check', 1)").fetchall() == []


def test_migration_makes_letters_plain_and_drops_abstract_labels(tmp_path):
    _v0_store(tmp_path / "old.db")
    db = sqlite3.connect(tmp_path / "old.db")
    db.executemany("INSERT INTO papers(id, venue, year, title, authors, abstract) VALUES (?, 'ICLR', 2014, ?, ?, ?)", [
        ("a", "Uniﬁed Models", '["Geoﬀrey Wolfer"]', "Abstract: We unify."),
        ("b", "Abstract Reasoning", '["B"]', "Abstractive models of O(n²)."),
        ("c", "Plain", '["C"]', None)])
    db.commit()
    db.close()
    s = Store(tmp_path / "old.db")
    got = {r[0]: r[1:] for r in s.db.execute("SELECT id, title, authors, abstract FROM papers")}
    assert got["a"] == ("Unified Models", '["Geoffrey Wolfer"]', "We unify.")
    assert got["b"] == ("Abstract Reasoning", '["B"]', "Abstractive models of O(n²).")  # left as it was
    assert got["c"] == ("Plain", '["C"]', None) and got["ICML-2024/x"] == ("Old Paper: Kept", '["Ann Lee"]', "old text")
    assert [p.id for p in s.search("unified")] == ["a"] and [p.id for p in s.search(author="Geoffrey Wolfer")] == ["a"]
    assert [p.id for p in s.search("abstract")] == ["b"]  # the label is out of the index too
    assert s.db.execute("INSERT INTO fts(fts, rank) VALUES('integrity-check', 1)").fetchall() == []


def test_new_paper_fields_get_columns(tmp_path, monkeypatch):
    _v0_store(tmp_path / "old.db")

    @dataclasses.dataclass
    class Paper2(Paper):
        presentation: str = "poster"
        tags: list = dataclasses.field(default_factory=list)

    monkeypatch.setattr(store_mod, "Paper", Paper2)
    monkeypatch.setattr(sources, "fetch", lambda v, y: [Paper2(v, y, "New", ["B"], presentation="oral", tags=["x"],
                                                               id=f"{v}-{y}/n")])
    s = Store(tmp_path / "old.db")
    (old,) = s.search()
    assert (old.presentation, old.tags) == ("poster", [])  # stored before the field existed: its default
    s.sync("ICML", 2023)
    new = s.search(years=2023)[0]
    assert (new.presentation, new.tags) == ("oral", ["x"])
    Store(tmp_path / "old.db")  # reopening with the columns already there is fine


# ---------------------------------------------------------------- downloads

def test_refresh_keeps_fetched_abstracts_and_authors(store, monkeypatch):
    store.db.execute("UPDATE papers SET abstract='fetched', authors='[\"Fetched Person\"]' "
                     "WHERE title='Masked Autoencoders Are Scalable Vision Learners'")
    store.db.commit()
    monkeypatch.setattr(sources, "fetch", lambda v, y: [
        dataclasses.replace(p, authors=[]) if p.title.startswith("Masked") else p for p in _fake(v, y)])
    store.sync("ICML", 2024, refresh=True)
    (p,) = store.search("masked", venues="ICML", years=2024)
    assert (p.abstract, p.authors) == ("fetched", ["Fetched Person"])


def test_refresh_keeps_labels_and_dois_it_did_not_get(store, monkeypatch):
    store.db.execute("UPDATE papers SET presentation='oral', doi='10.1/dm' WHERE title LIKE 'Diffusion Models%'")
    store.db.execute("UPDATE papers SET presentation='poster' WHERE title LIKE 'Video%'")
    store.db.commit()
    store.sync("ICML", 2024, refresh=True)  # the schedule didn't answer: no labels at all this time
    got = {p.title: (p.presentation, p.doi) for p in store.search(venues="ICML", years=2024)}
    assert got["Diffusion Models Beat GANs"] == ("oral", "10.1/dm") and got["Video Diffusion Models"][0] == "poster"
    monkeypatch.setattr(sources, "fetch", lambda v, y: [dataclasses.replace(p, presentation="spotlight", doi="10.2/x")
                                                        for p in _fake(v, y)])
    store.sync("ICML", 2024, refresh=True)  # new values replace the stored ones
    assert {(p.presentation, p.doi) for p in store.search(venues="ICML", years=2024)} == {("spotlight", "10.2/x")}


def test_ensure_downloads_sites_in_parallel(tmp_path, monkeypatch):
    lock, running, peak = threading.Lock(), {}, {}

    def slow(venue, year):
        site = store_mod._SITE.get(venue, venue)
        with lock:
            running[site] = running.get(site, 0) + 1
            peak[site] = max(peak.get(site, 0), running[site])
            peak["all"] = max(peak.get("all", 0), sum(running.values()))
        time.sleep(0.2)
        with lock:
            running[site] -= 1
        if (venue, year) == ("ECCV", 2024):
            raise sources.requests.ConnectionError("down")
        return [Paper(venue, year, "T", id=f"{venue}-{year}/t")]

    monkeypatch.setattr(sources, "fetch", slow)
    s, log = Store(tmp_path / "p.db"), []
    with pytest.raises(sources.requests.ConnectionError):
        s.ensure(["CVPR", "ICCV", "ICML", "ECCV", "EMNLP"], [2023, 2024], log.append)
    assert peak["CVPR"] == 1 and peak["ICML"] == 1 and peak["all"] >= 3  # one at a time per site, sites at once
    assert "skipped: ICCV is held in odd years, so there is no ICCV 2024" in log
    assert "  failed: ECCV 2024: down" in log
    assert sorted(s.synced()) == [("CVPR", 2023), ("CVPR", 2024), ("EMNLP", 2023), ("EMNLP", 2024), ("ICCV", 2023),
                                  ("ICML", 2023), ("ICML", 2024)]  # all but the failure were saved


def test_fetch_abstracts_per_site(store, monkeypatch):
    lock, running, peak = threading.Lock(), {}, {}

    def details(page):
        site = page.split("/")[2]
        with lock:
            running[site] = running.get(site, 0) + 1
            peak[site] = max(peak.get(site, 0), running[site])
        time.sleep(0.02)
        with lock:
            running[site] -= 1
        return f"abstract of {page}", ["New Person"]

    monkeypatch.setattr(sources, "fetch_details", details)
    todo = store.search(venues=["ICML", "CVPR"])
    for p in todo:
        p.abstract = ""
    filled, missing = store.fetch_abstracts(todo, workers=2)
    assert (filled, missing) == (20, 0)
    assert peak == {"ICML.org": 2, "CVPR.org": 2}
    assert store.search("abstract of", venues="CVPR", years=2023)


# ---------------------------------------------------------------- exports

def test_bibtex_keys_and_escaping():
    a = Paper("ICML", 2024, "Learning Things", ["Ann Lee"], url="https://proceedings.mlr.press/v235/lee24a.html",
              id="ICML-2024/b")
    b = Paper("ICML", 2024, "Learning Other Things", ["Ann Lee"], id="ICML-2024/a")
    c = Paper("NeurIPS", 2024, r"Towards {Oddities} $\alpha$ 50% C:\path ~ & under_score \$5", ["Bo Wu Jr."], id="n")
    bib = export.as_bibtex([a, b, c])
    assert "@inproceedings{lee2024learningthings," in bib and "@inproceedings{lee2024learningother," in bib
    assert export._bib_keys([a, b]) == export._bib_keys([b, a])[::-1]  # a paper's key doesn't depend on order
    assert "@inproceedings{wu2024oddities," in bib  # not "jr2024...", and not the filler word "towards"
    assert (r"title = {{Towards {Oddities} $\alpha$ 50\% C:\textbackslash{}path \textasciitilde{} \& under\_score \$5}}"
            in bib)
    assert "booktitle = {Proceedings of the 41st International Conference on Machine Learning}" in bib
    assert "volume = {235}" in bib and "series = {Proceedings of Machine Learning Research}" in bib
    assert "volume = {37}" in bib  # NeurIPS 2024
    assert export.bib_escape("a } b {") == "a  b "  # unbalanced braces would break the file


def test_proceedings_names():
    name = lambda *a, **k: export.proceedings(Paper(*a, **k))["booktitle"]
    assert name("CVPR", 2018, "x") == ("Proceedings of the IEEE Conference on Computer Vision and Pattern "
                                       "Recognition (CVPR)")
    assert name("ICCV", 2023, "x") == "Proceedings of the IEEE/CVF International Conference on Computer Vision (ICCV)"
    assert name("EMNLP", 2024, "x", track="demo") == ("Proceedings of the 2024 Conference on Empirical Methods in "
                                                      "Natural Language Processing: System Demonstrations")
    assert name("EMNLP", 2019, "x").endswith("(EMNLP-IJCNLP)")
    assert name("EMNLP-Findings", 2023, "x") == "Findings of the Association for Computational Linguistics: EMNLP 2023"
    assert name("ICML", 2013, "x") == "Proceedings of the 30th International Conference on Machine Learning"
    assert export.proceedings(Paper("Nature", 2023, "x")) == {}


def test_ris():
    ps = [Paper("ECCV", 2024, "A Title", ["Laurens van der Maaten", "Kaiming He"], "Line one\n line two.",
                url="https://u", pdf="https://u.pdf"),
          Paper("Nature", 2023, "Other", ["Ann Lee"], url="https://n")]
    ris = export.as_ris(ps)
    first, second = ris.split("\n\n")
    assert first.splitlines() == [
        "TY  - CPAPER", "TI  - A Title", "AU  - van der Maaten, Laurens", "AU  - He, Kaiming", "PY  - 2024",
        "T2  - Proceedings of the European Conference on Computer Vision (ECCV)", "AB  - Line one line two.",
        "UR  - https://u", "L1  - https://u.pdf", "ER  - "]
    assert second.startswith("TY  - GEN\n") and "T2  - Nature\n" in second


def test_optional_fields_in_exports():
    plain = Paper("ICML", 2024, "A", ["Ann Lee"], id="x")
    assert export.as_csv([plain]).splitlines()[0] == ",".join(export.FIELDS)
    if not hasattr(plain, "doi"):  # Paper gains presentation and doi in sources.py
        return
    rich = dataclasses.replace(plain, presentation="oral", doi="10.1/x")
    assert export.as_csv([plain, rich]).splitlines()[0].endswith(",presentation,doi")
    assert "doi = {10.1/x}" in export.as_bibtex([rich]) and "DO  - 10.1/x" in export.as_ris([rich])
    assert export.as_text([rich]).startswith("[ICML 2024, oral] A")
    assert export.EXTENSIONS[".ris"] == "ris" and export.FORMATS["ris"] is export.as_ris
