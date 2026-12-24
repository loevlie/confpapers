"""The optional Rust extension (confpapers-core) must give exactly the pure-Python results.

Skipped unless confpapers_core is installed: `cd core && maturin develop --release`.
"""

import difflib
import random
import sqlite3

import pytest

from confpapers import citations

core = pytest.importorskip("confpapers_core")

WORDS = ("diffusion transformer graph neural network learning model robust efficient sparse attention language "
         "policy reinforcement contrastive self-supervised video 3D point cloud segmentation detection kernel "
         "bayesian causal federated privacy optimization quantization pruning distillation retrieval agent "
         "benchmark fairness uncertainty generative adversarial score-based flow matching scaling laws").split()
ODD = ["PixArt-$\\alpha$: Fast Training", "Café: naïve Bayes for Gödel", "Q&A over tables & text",
       "\\textsc{Mamba} beats \\emph{attention}", "Coffee Break ☕️", "ÉCOLE: élan vital", "", "a an the of",
       "<i>Italic</i> titles &amp; entities", "GPT-4o vs. LLaMA-3: an \\(O(n)\\) study"]


def make_titles(n, rng):
    out = []
    for _ in range(n):
        t = " ".join(rng.choice(WORDS) for _ in range(rng.randint(3, 11)))
        out.append(t.title() if rng.random() < 0.5 else t)
    return out + ODD


def perturb(t, rng):
    w = t.split()
    r = rng.random()
    if len(w) > 3 and r < 0.4:
        w.insert(rng.randrange(len(w)), rng.choice(["Towards", "Efficient", "Deep", "via", "Scalable"]))
    elif len(w) > 3 and r < 0.7:
        w.pop(rng.randrange(len(w)))
    elif r < 0.85:
        return t.upper()
    return " ".join(w)


@pytest.fixture
def pool(monkeypatch):
    rng = random.Random(3)
    db = sqlite3.connect(":memory:")
    db.execute("CREATE TABLE papers (id TEXT, venue TEXT, year INTEGER, title TEXT, url TEXT)")
    titles = make_titles(3000, rng)
    db.executemany("INSERT INTO papers VALUES (?, 'ICML', ?, ?, '')",
                   [(f"p{i}", rng.randint(2018, 2025), t) for i, t in enumerate(titles)])
    works = [{"id": f"W{i}", "year": rng.choice([None, 0] + list(range(2017, 2027))),
              "title": perturb(rng.choice(titles), rng) if rng.random() < 0.8 else rng.choice(titles),
              "url": "", "doi": "", "authors": []} for i in range(4000)]
    works += [{"id": "Wnone", "year": 2020, "title": None, "url": "", "doi": "", "authors": []}]
    return citations._Pool(db, [], []), works


def test_near_matches_pure_python(pool, monkeypatch):
    p, works = pool
    native = p.near(works)
    monkeypatch.setenv("CONFPAPERS_PURE", "1")
    pure = p.near(works)
    assert len(pure) > 1000
    # Only exact ties may differ: two stored titles equally similar, where Python's pick depends on hashing.
    differ = {k for k in set(pure) | set(native) if pure.get(k) != native.get(k)}
    titles = dict((pid, t) for pid, _, t, _ in p.rows)
    by_id = {w["id"]: w for w in works}
    for k in differ:
        key = citations._loose(by_id[k]["title"])
        r = [difflib.SequenceMatcher(None, citations._loose(titles[x]), key, autojunk=False).ratio()
             for x in (pure.get(k), native.get(k)) if x]
        assert len(r) == 2 and r[0] == r[1], k


def test_pure_switch(pool, monkeypatch):
    monkeypatch.setenv("CONFPAPERS_PURE", "1")
    assert citations._native() is None
    monkeypatch.delenv("CONFPAPERS_PURE")
    assert citations._native() is core


def test_ratio_is_difflib():
    rng = random.Random(5)
    alphabet = "abcde fghij0123"
    for _ in range(5000):
        a = "".join(rng.choice(alphabet) for _ in range(rng.randint(0, 30)))
        b = "".join(rng.choice(alphabet) for _ in range(rng.randint(0, 30)))
        assert core.ratio(a, b) == difflib.SequenceMatcher(None, a, b, autojunk=False).ratio(), (a, b)


@pytest.mark.parametrize("title", ODD + ["Attention Is All You Need", "x\\alpha{}y", "  spaced   out  ", "123"])
def test_normalisation(title):
    if title.isascii() and "&" not in title:
        assert core.loose(title) == citations._loose(title)
        assert set(core.words(title)) == citations._words(title)
    else:
        assert core.loose(title) is None and core.words(title) is None  # left to Python
