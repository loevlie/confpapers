"""=exact terms: matched as written, without the index's stemming (offline)."""
import pytest

from confpapers import cli, sources
from confpapers.sources import Paper
from confpapers.store import Store
from confpapers.text import has_exact, split_exact, split_query

PAPERS = [  # (title, abstract)
    ("Automated Design of Agentic Systems", "We search for agentic workflows."),
    ("Multi-Agent Reinforcement Learning at Scale", "Many agents learn to cooperate."),
    ("Agents That Plan", "An agent plans with a world model."),
    ("Tool Use in Language Models", "Models that use tools; agentic behaviour emerges."),
    ("Schrödinger Bridges for Generative Modeling", "Bridges between distributions."),
]


def _fake(venue, year):
    return [Paper(venue, year, t, ["A. Author"], ab, id=f"{venue}-{year}/{i}") for i, (t, ab) in enumerate(PAPERS)]


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setattr(sources, "fetch", _fake)
    s = Store(tmp_path / "p.db")
    s.ensure(["ICML"], [2025])
    return s


def titles(ps):
    return sorted(p.title for p in ps)


def test_has_exact_whole_words_case_and_accents():
    assert has_exact("Automated Design of Agentic Systems", "agentic")
    assert not has_exact("Agents That Plan", "agentic")
    assert not has_exact("Multi-Agent RL", "agentic")
    assert not has_exact("Nonagentic baselines", "agentic")
    assert has_exact("Schrödinger Bridges", "schrodinger") and has_exact("Schrodinger", "Schrödinger")
    assert has_exact("tool-use agents", "tool use")  # words in order, any separator
    assert not has_exact("use of tools", "tool use")
    assert not has_exact(None, "x") and not has_exact("x", "!!")


def test_split_exact_and_excluded_exact():
    assert split_exact('agent =agentic ="tool use"') == ("agent", ["agentic", "tool use"])
    assert split_query('diffusion -=video -"image editing"') == ("diffusion", ["=video", '"image editing"'])
    assert split_query('-="tool use" x') == ("x", ['="tool use"'])


def test_stemmed_vs_exact_search(store):
    # the index stems agentic -> agent, so the plain word matches agent papers too
    assert len(store.search("agentic", title_only=True)) == 3
    assert titles(store.search("=agentic", title_only=True)) == ["Automated Design of Agentic Systems"]
    assert titles(store.search("=agentic")) == ["Automated Design of Agentic Systems", "Tool Use in Language Models"]
    assert store.count("=agentic") == 2 and store.count("=agentic", title_only=True) == 1


def test_exact_phrase_and_combination(store):
    assert titles(store.search('="tool use"')) == ["Tool Use in Language Models"]
    assert titles(store.search('models =agentic')) == ["Tool Use in Language Models"]
    assert store.search("=schrodinger")[0].title.startswith("Schrödinger")


def test_excluding_an_exact_term_keeps_the_stemmed_relatives(store):
    got = titles(store.search("agent -=agentic", title_only=True))
    assert got == ["Agents That Plan", "Multi-Agent Reinforcement Learning at Scale"]


def test_trend_counts_exact_terms(store):
    rows = store.trend("=agentic", title_only=True)
    assert rows == [("ICML", 2025, 1, 5)]


def test_exact_with_operators_is_a_clear_error(store):
    for query in ["=agentic OR planning", "(=agentic tools)", "=agentic tools NOT plans"]:
        with pytest.raises(ValueError, match="=exact"):
            store.search(query)


def test_not_with_exact_terms(store):
    assert titles(store.search("agent NOT =agentic", title_only=True)) == titles(
        store.search("agent -=agentic", title_only=True))
    assert titles(store.search("NOT =agentic")) == ["Agents That Plan", "Multi-Agent Reinforcement Learning at Scale",
                                                    "Schrödinger Bridges for Generative Modeling"]
    assert titles(store.search("=agentic NOT tools")) == ["Automated Design of Agentic Systems"]
    assert titles(store.search('NOT ="tool use" =agentic')) == ["Automated Design of Agentic Systems"]


def test_fold_matches_folding_the_whole_text():
    import unicodedata

    from confpapers.text import _fold

    def whole(s):
        s = s.lower()
        return "".join(c for c in unicodedata.normalize("NFKD", s) if not unicodedata.combining(c))
    for s in ["Schrödinger", "Schrödinger", "ẹ́x", "ΑΣ ΟΔΟΣ", "ﬁne-tuning ½ ℃", "İstanbul ẞ",
              "한국어 모델", "naïve—café", "plain ascii"]:
        assert _fold(s) == whole(s), s


def test_cli_trend_with_exact_term(store, capsys, monkeypatch):
    monkeypatch.setattr(cli, "Store", lambda *a, **k: store, raising=False)
    try:
        cli.main(["trend", "=agentic", "-v", "icml", "-y", "2025", "--title"])
    except SystemExit as e:
        assert not e.code
    out = capsys.readouterr().out
    assert "1" in out and "20.0%" in out  # 1 of 5 titles


def test_exact_prefix():
    assert has_exact("AgenticOCR: parsing", "agentic*") and has_exact("using tools agentically", "agentic*")
    assert not has_exact("AgenticOCR: parsing", "agentic") and not has_exact("Agents", "agentic*")
    assert not has_exact("multiagentic", "agentic*")  # still has to start a word
    assert split_exact("=agentic* x") == ("x", ["agentic*"])
    assert split_exact('="tool use"* x') == ("x", ["tool use*"])


def test_exact_prefix_search(store, monkeypatch):
    monkeypatch.setattr(sources, "fetch", lambda v, y: [Paper(v, y, t, ["A"], "", id=f"{v}-{y}/{i}") for i, t in
                                                        enumerate(["AgenticOCR", "Agentically Done", "Agent Plans"])])
    store.ensure(["NeurIPS"], [2026])
    assert titles(store.search("=agentic*", "NeurIPS", title_only=True)) == ["AgenticOCR", "Agentically Done"]
    assert titles(store.search("=agentic", "NeurIPS", title_only=True)) == []
    assert titles(store.search("agent -=agentic*", "NeurIPS", title_only=True)) == ["Agent Plans"]


# ---------------------------------------------------------------- explain: what each term matched

def test_explain_shows_what_stemming_matched(store):
    assert store.explain("agentic", title_only=True) == [("agentic", [("agent", 1), ("agentic", 1), ("agents", 1)])]
    assert store.explain("=agentic", title_only=True) == [("=agentic", [("agentic", 1)])]
    assert store.explain("=agentic") == [("=agentic", [("agentic", 2)])]  # a title and an abstract
    assert store.explain("agents") == [("agents", [("agent", 2), ("agentic", 2), ("agents", 2)])]


def test_explain_terms_phrases_and_filters(store):
    got = store.explain('"tool use" OR planning OR (agent NOT schrodinger) -multi', limit=None)
    assert [t for t, _ in got] == ['"tool use"', "planning", "agent"]  # excluded terms aren't explained
    assert dict(got)['"tool use"'] == [("tool use", 1)] and dict(got)["planning"] == [("plan", 1), ("plans", 1)]
    assert store.explain("models =agentic* -=agents") == [("models", [("models", 1)]), ("=agentic*", [("agentic", 1)])]
    assert store.explain("schrödinger") == [("schrödinger", [("schrodinger", 1)])]  # shown without accents
    assert store.explain("agent", title_only=True, limit=1) == [("agent", [("agent", 1)])]
    assert store.explain("agent", author="Nobody") == [("agent", [])]
    assert store.explain("agent", venues="NeurIPS") == [("agent", [])]
    assert store.explain("") == [] and store.explain("-agent") == []
    with pytest.raises(ValueError):
        store.explain("=agentic OR x")


def test_explain_prefix_and_word_shapes(store, monkeypatch):
    monkeypatch.setattr(sources, "fetch", lambda v, y: [Paper(v, y, t, ["A"], "", id=f"{v}-{y}/{i}") for i, t in
                                                        enumerate(["Happy Agents", "Happiness and Chain-of-Thought",
                                                                   "Chains of Thought Happen", "AgenticOCR"])])
    store.ensure(["NeurIPS"], [2026])
    q = dict(venues="NeurIPS", title_only=True)
    assert store.explain("happy", **q) == [("happy", [("happiness", 1), ("happy", 1)])]  # happi*, not "happen"
    assert store.explain("happ*", **q) == [("happ*", [("happen", 1), ("happiness", 1), ("happy", 1)])]
    assert store.explain('"chain of thought"', **q) == [('"chain of thought"', [("chain of thought", 1),
                                                                                  ("chains of thought", 1)])]
    assert store.explain("=agentic*", **q) == [("=agentic*", [("agenticocr", 1)])]
