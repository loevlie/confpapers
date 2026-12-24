"""Offline tests for confpapers.refs: resolving titles and ids, reading .bib files, and adding to them.

Most use a small temporary store. The tests marked `real` run against a full store when CONFPAPERS_HOME points
at one (they are skipped otherwise): CONFPAPERS_HOME=/path/to/copy uv run --group dev pytest tests/test_refs.py
"""
import os
import time
from pathlib import Path

import pytest

from confpapers import refs, sources
from confpapers.export import as_bibtex
from confpapers.refs import Entry
from confpapers.sources import Paper
from confpapers.store import Store

NIPS_HASH = "3f5ee243547dee91fbd053c1c4a845aa"


def _listing(venue, year):
    P = Paper
    papers = {
        ("NeurIPS", 2017): [
            P("NeurIPS", 2017, "Attention is All you Need", ["Ashish Vaswani", "Noam Shazeer"], id=NIPS_HASH,
              url=f"https://proceedings.neurips.cc/paper_files/paper/2017/hash/{NIPS_HASH}-Abstract.html",
              pdf=f"https://proceedings.neurips.cc/paper_files/paper/2017/file/{NIPS_HASH}-Paper.pdf"),
        ],
        ("NeurIPS", 2018): [P("NeurIPS", 2018, "Hyperbolic Neural Networks", ["Octavian Ganea"], id="hnn")],
        ("NeurIPS", 2020): [
            P("NeurIPS", 2020, "Denoising Diffusion Probabilistic Models", ["Jonathan Ho", "Ajay Jain"], id="ddpm"),
            P("NeurIPS", 2020, "Improved Denoising Diffusion Probabilistic Models for Things", ["X Y"], id="iddpm"),
        ],
        ("ICLR", 2021): [
            P("ICLR", 2021, "Hyperbolic Neural Networks++", ["Ryohei Shimizu"], id="3337"),
            P("ICLR", 2021, "Revisiting Locally Supervised Learning", ["Yulin Wang"], id="3135",
              url="https://openreview.net/forum?id=fAbkE6ant2", pdf="https://openreview.net/pdf?id=fAbkE6ant2",
              page="https://iclr.cc/virtual/2021/poster/3135"),
        ],
        ("ICLR", 2022): [
            P("ICLR", 2022, "LoRA: Low-Rank Adaptation of Large Language Models", ["Edward J. Hu", "Yelong Shen"],
              id="lora", url="https://openreview.net/forum?id=nZeVKeeFYf9"),
            P("ICLR", 2022, "Stacked Generative Adversarial Networks", ["A B"], id="sgan"),
            P("ICLR", 2022, "Generative Multi-Adversarial Networks", ["C D"], id="gman"),
        ],
        ("ICLR", 2024): [
            P("ICLR", 2024, r"PixArt-$\alpha$: Fast Training of Diffusion Transformer", ["Junsong Chen"], id="pix"),
            P("ICLR", 2024, "LoRA: A Logical Reasoning Augmented Dataset", ["Q R"], id="lora2"),
            P("ICLR", 2024, "Segment Anything", ["Alexander Kirillov"], id="sam"),
            P("ICLR", 2024, "Efficient Learning of Domain-invariant Image Representations", ["J Hoffman"], id="arx",
              pdf="https://arxiv.org/pdf/1301.3224"),
        ],
        ("ICML", 2023): [
            P("ICML", 2023, "Consistency Models", ["Yang Song", "Prafulla Dhariwal"], id="pmlr-v202-song23a",
              url="https://proceedings.mlr.press/v202/song23a.html",
              pdf="https://proceedings.mlr.press/v202/song23a/song23a.pdf"),
        ],
        ("NeurIPS", 2014): [P("NeurIPS", 2014, "Generative Adversarial Nets", ["Ian Goodfellow"], id="gan")],
        ("EMNLP", 2021): [
            P("EMNLP", 2021, "Improving Distantly-Supervised Named Entity Recognition", ["Xinghua Zhang"],
              id="2021.emnlp-main.839", url="https://aclanthology.org/2021.emnlp-main.839/",
              pdf="https://aclanthology.org/2021.emnlp-main.839.pdf", doi="10.18653/v1/2021.emnlp-main.839"),
        ],
        ("EMNLP-Findings", 2021): [
            P("EMNLP-Findings", 2021, "Improving Distantly-Supervised Named Entity Recognition", ["Xinghua Zhang"],
              id="2021.findings-emnlp.131", url="https://aclanthology.org/2021.findings-emnlp.131/"),
        ],
        ("EMNLP", 2014): [P("EMNLP", 2014, "Constructing Information Networks", ["H Ji"], id="D14-1198",
                            url="https://aclanthology.org/D14-1198/", pdf="https://aclanthology.org/D14-1198.pdf")],
        ("ECCV", 2024): [P("ECCV", 2024, "Think before Placement", ["L M"], id="9204_ECCV_2024",
                           url="https://www.ecva.net/papers/eccv_2024/papers_ECCV/html/9204_ECCV_2024_paper.php",
                           doi="10.1007/978-3-031-73464-9_3")],
    }.get((venue, year), [])
    for p in papers:
        p.id = f"{venue}-{year}/{p.id}"
    return papers


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setattr(sources, "fetch", _listing)
    s = Store(tmp_path / "p.db")
    s.ensure(["NeurIPS", "ICLR", "ICML", "EMNLP", "EMNLP-Findings", "ECCV"], [2014, 2017, 2018, 2020, 2021, 2022,
                                                                            2023, 2024])
    return s


def got(matches):
    return [(m.level, m.paper.id if m.paper else None) for m in matches]


# ---------------------------------------------------------------- resolve

def test_exact_titles_ignore_case_and_punctuation(store):
    ms = refs.resolve(store, ["Attention Is All You Need", "attention is all you need.", "  1. “Consistency Models”",
                              r"PixArt-$\alpha$: Fast Training of Diffusion Transformer",
                              "PixArt-α: fast training of diffusion transformer"])
    assert got(ms) == [("exact", "NeurIPS-2017/" + NIPS_HASH)] * 2 + [("exact", "ICML-2023/pmlr-v202-song23a")] + \
        [("exact", "ICLR-2024/pix")] * 2
    assert all(m.score == 1.0 and not m.candidates for m in ms)


def test_plus_and_hash_make_another_title(store):
    ms = refs.resolve(store, ["Hyperbolic Neural Networks", "Hyperbolic Neural Networks++"])
    assert got(ms) == [("exact", "NeurIPS-2018/hnn"), ("exact", "ICLR-2021/3337")]


def test_same_title_twice_takes_the_earliest_and_lists_the_other(store):
    (m,) = refs.resolve(store, ["Improving Distantly-Supervised Named Entity Recognition"])
    assert m.paper.id == "EMNLP-2021/2021.emnlp-main.839"
    assert [c.id for c in m.candidates] == ["EMNLP-Findings-2021/2021.findings-emnlp.131"]


def test_close_matches(store):
    ms = refs.resolve(store, ["Denoising Diffusion Probabilistic Model",   # a plural
                              "Denoising Diffusion Probabilstic Models",   # a typo
                              "Consistency Models: a new family of generative models",  # an extra subtitle
                              "Low-Rank Adaptation of Large Language Models LoRA"])  # not close: no
    assert got(ms)[:3] == [("close", "NeurIPS-2020/ddpm"), ("close", "NeurIPS-2020/ddpm"),
                           ("close", "ICML-2023/pmlr-v202-song23a")]
    assert 0.88 <= ms[0].score < 1 and ms[0].candidates[0].id == "NeurIPS-2020/iddpm"
    assert ms[3].level == "none"
    assert refs._same_words("Fast Avatar Reconstuction with Reconstruction", "Fast Avatar Reconstruction with Reconstruction")


def test_never_a_different_paper(store):
    # Near-identical strings, different papers: one word more or another word is never close.
    ms = refs.resolve(store, ["Generative Adversarial Networks", "LoRA", "Neural Networks",
                              "A Completely Made Up Paper About Quantum Llamas", ""])
    assert [m.level for m in ms] == ["none"] * 5
    assert {c.id for c in ms[0].candidates} <= {"ICLR-2022/sgan", "ICLR-2022/gman", "NeurIPS-2014/gan"}
    assert {c.id for c in ms[1].candidates} == {"ICLR-2022/lora", "ICLR-2024/lora2"}  # two papers start with it


def test_title_without_its_subtitle_when_only_one_fits(store):
    ms = refs.resolve(store, ["PixArt-α", "LoRA"], years=2022)  # with the scope narrowed, one LoRA paper fits
    assert got(ms) == [("none", None), ("close", "ICLR-2022/lora")]
    assert got(refs.resolve(store, ["PixArt-$\\alpha$", "PixArt-α"])) == [("close", "ICLR-2024/pix")] * 2


def test_greek_letters_tell_titles_apart(store):
    """norm_title drops α and \\alpha alike; PixArt-Σ is still another paper than PixArt-α."""
    ms = refs.resolve(store, ["PixArt-Σ: Fast Training of Diffusion Transformer", "PixArt-$\\Sigma$",
                              "PixArt-α: Fast Training of Diffusion Transformer"])
    assert got(ms) == [("none", None), ("none", None), ("exact", "ICLR-2024/pix")]


def test_scope_limits_titles_but_not_ids(store):
    ms = refs.resolve(store, ["Consistency Models", "ICML-2023/pmlr-v202-song23a"], venues=["NeurIPS"], years="2017")
    assert got(ms) == [("none", None), ("exact", "ICML-2023/pmlr-v202-song23a")]


def test_ids_and_entries_in_the_same_list(store):
    ms = refs.resolve(store, [
        "10.18653/v1/2021.emnlp-main.839", "https://openreview.net/pdf?id=fAbkE6ant2", "ICML-2099/nothing",
        Entry("vaswani2017", "Attention is all you need", url="https://arxiv.org/abs/1706.03762"),
        Entry("x", "No such title", doi="10.1007/978-3-031-73464-9_3")])
    assert got(ms) == [("exact", "EMNLP-2021/2021.emnlp-main.839"), ("exact", "ICLR-2021/3135"), ("none", None),
                       ("exact", "NeurIPS-2017/" + NIPS_HASH), ("exact", "ECCV-2024/9204_ECCV_2024")]
    assert ms[3].key == "vaswani2017" and ms[3].query == "Attention is all you need"


def test_bib_entry_authors_allow_a_renamed_paper(store):
    """As citations.match does: a title within a word of a stored one counts if half the authors are the same."""
    title = "Denoising Diffusion Probabilistic Models for Things"  # one word more than "Denoising ... Models"
    plain, with_authors = refs.resolve(store, [
        title, Entry("ho", title, fields={"author": "Ho, Jonathan and Jain, Ajay and Abbeel, Pieter"})])
    assert plain.level == "none" and plain.candidates
    assert (with_authors.level, with_authors.paper.id) == ("close", "NeurIPS-2020/ddpm")


# ---------------------------------------------------------------- get

def test_get_by_id_doi_and_url(store):
    ids = ["ICLR-2021/3135", "iclr-2021/3135", "NIPS-2017/" + NIPS_HASH,
           "10.18653/v1/2021.emnlp-main.839", "doi:10.18653/V1/2021.EMNLP-MAIN.839",
           "https://doi.org/10.1007/978-3-031-73464-9_3", "https://doi.org/10.18653/v1/D14-1198",
           "https://aclanthology.org/D14-1198.pdf", "aclanthology.org/D14-1198",
           f"https://papers.nips.cc/paper/2017/hash/{NIPS_HASH}-Abstract.html",
           f"https://proceedings.neurips.cc/paper_files/paper/2017/file/{NIPS_HASH}-Paper.pdf",
           "http://proceedings.mlr.press/v202/song23a/song23a.pdf", "https://openreview.net/forum?id=fAbkE6ant2&noteId=x",
           "https://iclr.cc/virtual/2021/poster/3135/", "arXiv:1301.3224v2", "https://arxiv.org/abs/1301.3224",
           "2106.09685", "10.9999/nothing", "https://example.com/paper", "Attention is all you need", ""]
    found = [p.id if p else None for p in refs.get(store, ids)]
    assert found == ["ICLR-2021/3135"] * 2 + ["NeurIPS-2017/" + NIPS_HASH] + \
        ["EMNLP-2021/2021.emnlp-main.839"] * 2 + ["ECCV-2024/9204_ECCV_2024"] + ["EMNLP-2014/D14-1198"] * 3 + \
        ["NeurIPS-2017/" + NIPS_HASH] * 2 + ["ICML-2023/pmlr-v202-song23a", "ICLR-2021/3135", "ICLR-2021/3135"] + \
        ["ICLR-2024/arx"] * 2 + [None] * 5


def test_get_by_cite_key_or_raw_id(store):
    """The keys confpapers writes (export.bib_key) find their paper when only one stored paper has the key."""
    ids = ["vaswani2017attention", "song2023consistency", "ganea2018hyperbolic", "hu2022lora", "song2023consistencyb",
           "NeurIPS-2018/hnn", "nobody2017attention", "ICLR-2024/sam"]
    assert [p.id if p else None for p in refs.get(store, ids)] == [
        "NeurIPS-2017/" + NIPS_HASH, "ICML-2023/pmlr-v202-song23a", "NeurIPS-2018/hnn", "ICLR-2022/lora", None,
        "NeurIPS-2018/hnn", None, "ICLR-2024/sam"]
    store._save("ICML", 2023, _listing("ICML", 2023) + [Paper("ICML", 2023, "Consistency Matters", ["Yang Song"],
                                                              id="ICML-2023/other")])
    assert refs.get(store, ["song2023consistency"]) == [None]  # two papers have it now: no guessing
    assert sorted(p.id for p in refs.by_cite_key(store, "song2023consistency")) == [
        "ICML-2023/other", "ICML-2023/pmlr-v202-song23a"]
    assert refs.get(store, ["song2023consistencymodels"])[0].id == "ICML-2023/pmlr-v202-song23a"
    (m,) = refs.resolve(store, ["hu2022lora"])
    assert (m.level, m.paper.id) == ("exact", "ICLR-2022/lora")
    (m,) = refs.resolve(store, ["segment2024"])  # looks like a key, isn't one: matched as a title
    assert m.level == "none"


def test_identify():
    assert refs.identify("arXiv:2106.09685v2") == ("link", "https://arxiv.org/abs/2106.09685")
    assert refs.identify("https://doi.org/10.1145/3065386.") == ("doi", "10.1145/3065386")
    assert refs.identify("nips-2017/abc") == ("id", "NeurIPS-2017/abc")
    assert refs.identify("TCP/IP for Robots") is None and refs.identify("GPT-2024/x y") is None
    assert refs.identify("vaswani2017attention") == ("key", "vaswani2017attention")
    assert refs.identify("Vaswani2017") is None and refs.identify("word2vec") is None
    assert refs.norm_link("https://www.openreview.net/pdf?id=Ab1&noteId=2#x") == "openreview.net/forum?id=ab1"


# ---------------------------------------------------------------- BibTeX files

ZOTERO = """
@inproceedings{vaswani_attention_2017,
	address = {Long Beach, CA, USA},
	series = {{NIPS}'17},
	title = {Attention is all you need},
	isbn = {978-1-5108-6096-4},
	booktitle = {Proceedings of the 31st {International} {Conference} on {Neural} {Information} {Processing} {Systems}},
	publisher = {Curran Associates Inc.},
	author = {Vaswani, Ashish and Shazeer, Noam},
	month = dec,
	year = {2017},
	pages = {6000--6010},
	file = {Full Text PDF:/Users/x/Zotero/storage/ABC/Vaswani - 2017.pdf:application/pdf},
}

@inproceedings{zhang_improving_2021,
	address = {Online and Punta Cana, Dominican Republic},
	title = {Improving {Distantly}-{Supervised} {Named} {Entity} {Recognition} with {Self}-{Collaborative} {Denoising} {Learning}},
	url = {https://aclanthology.org/2021.emnlp-main.839},
	doi = {10.18653/v1/2021.emnlp-main.839},
	abstract = {Distantly supervised named entity recognition (DS-NER) {\\&} more},
	urldate = {2024-05-01},
	booktitle = {Proceedings of the 2021 {Conference} on {Empirical} {Methods} in {Natural} {Language} {Processing}},
	publisher = {Association for Computational Linguistics},
	author = {Zhang, Xinghua and Yu, Bowen},
	month = nov,
	year = {2021},
	pages = {10148--10159},
}
"""

BETTER_BIBTEX = """
@online{huLoRALowRankAdaptation2021,
  title = {{{LoRA}}: {{Low-Rank Adaptation}} of {{Large Language Models}}},
  shorttitle = {{{LoRA}}},
  author = {Hu, Edward J. and Shen, Yelong},
  date = {2021-10-16},
  eprint = {2106.09685},
  eprinttype = {arXiv},
  doi = {10.48550/arXiv.2106.09685},
  url = {http://arxiv.org/abs/2106.09685},
  pubstate = {prepublished},
}

@inproceedings{songConsistencyModels2023,
  title = {Consistency {{Models}}},
  booktitle = {Proceedings of the 40th {{International Conference}} on {{Machine Learning}}},
  author = {Song, Yang and Dhariwal, Prafulla},
  date = {2023-07-03},
  pages = {32211--32252},
  publisher = {PMLR},
  url = {https://proceedings.mlr.press/v202/song23a.html},
  langid = {english}
}
"""

SCHOLAR = """@article{ho2020denoising,
  title={Denoising diffusion probabilistic models},
  author={Ho, Jonathan and Jain, Ajay and Abbeel, Pieter},
  journal={Advances in neural information processing systems},
  volume={33},
  pages={6840--6851},
  year={2020}
}

@article{song2023consistency,
  title={Consistency models},
  author={Song, Yang and Dhariwal, Prafulla and Chen, Mark and Sutskever, Ilya},
  journal={arXiv preprint arXiv:2303.01469},
  year={2023}
}
"""

ODD = r"""% This file was created with JabRef 5.0.
% @misc{commented, title = {Not an entry}}
@string{neurips = {Advances in Neural Information Processing Systems}}
@String(ICLR = "International Conference on Learning Representations")
@comment{jabref-meta: databaseType:bibtex;}
@preamble{"\newcommand{\noopsort}[1]{} " # "\newcommand{\x}{y}"}
@inproceedings( paren ,
  title = "A {"}Quoted{"} Title with {\'e}t{\"u}de " # {and Concat},
  booktitle = neurips # { 2020}, year = 2020, month = jan,
  url = {https://aclanthology.org/2020.emnlp-main.1},
  doi = {https://doi.org/10.18653/V1/2020.EMNLP-MAIN.1},
)
@misc{broken, title = {Unbalanced {brace}
@misc{after_broken,
  title = {Still Read},
  howpublished = {\url{https://openreview.net/forum?id=abc\_123}},
}
@article{ nospace,title={No Spaces},year=2020}
"""


def test_read_zotero_and_better_bibtex(tmp_path):
    path = tmp_path / "refs.bib"
    path.write_bytes(("\ufeff" + ZOTERO + BETTER_BIBTEX).encode())
    es = refs.read_bib(path)
    assert [e.key for e in es] == ["vaswani_attention_2017", "zhang_improving_2021", "huLoRALowRankAdaptation2021",
                                   "songConsistencyModels2023"]
    assert es[1].title == ("Improving Distantly-Supervised Named Entity Recognition with Self-Collaborative Denoising "
                           "Learning")
    assert (es[1].doi, es[1].url) == ("10.18653/v1/2021.emnlp-main.839", "https://aclanthology.org/2021.emnlp-main.839")
    assert es[0].fields["month"] == "December" and es[0].kind == "inproceedings"
    assert es[2].title == "LoRA: Low-Rank Adaptation of Large Language Models" and es[2].kind == "online"
    assert es[2].doi == "10.48550/arxiv.2106.09685" and es[3].title == "Consistency Models"


def test_read_scholar_and_odd_files():
    a, b = refs.parse_bib(SCHOLAR)
    assert (a.key, a.title, a.url) == ("ho2020denoising", "Denoising diffusion probabilistic models", "")
    assert b.url == "https://arxiv.org/abs/2303.01469"  # from journal={arXiv preprint arXiv:...}
    es = refs.parse_bib(ODD.replace("\n", "\r\n"))
    assert [e.key for e in es] == ["paren", "after_broken", "nospace"]
    assert es[0].title == 'A "Quoted" Title with étüde and Concat'
    assert es[0].fields["booktitle"] == "Advances in Neural Information Processing Systems 2020"
    assert es[0].doi == "10.18653/v1/2020.emnlp-main.1" and es[0].fields["month"] == "January"
    assert es[1].url == "https://openreview.net/forum?id=abc_123" and es[2].title == "No Spaces"


def test_reads_its_own_bibtex():
    ps = _listing("ICML", 2023) + _listing("EMNLP", 2021) + _listing("ICLR", 2024)
    es = refs.parse_bib(as_bibtex(ps))
    assert [e.title for e in es] == [refs.delatex(p.title) if "\\" not in p.title else es[2].title for p in ps]
    assert es[1].doi == "10.18653/v1/2021.emnlp-main.839" and not refs.missing(ps, es)


def test_missing_by_doi_title_or_url():
    ps = _listing("EMNLP", 2021) + _listing("ICML", 2023) + _listing("NeurIPS", 2018) + _listing("ICLR", 2021) \
        + _listing("NeurIPS", 2020)
    es = [Entry("a", "Some other title", doi="10.18653/v1/2021.emnlp-main.839"),  # the same DOI
          Entry("b", "", url="http://proceedings.mlr.press/v202/song23a/song23a.pdf"),  # its PDF
          Entry("c", "Hyperbolic neural networks."),  # the title; "++" is another paper
          Entry("d", "Revisiting locally supervised learning", fields={"title": "{Revisiting} locally {supervised}"}),
          Entry("e", "Elsewhere", url="https://aclanthology.org/2021.emnlp-main.839")]
    left = refs.missing(ps, es)
    assert [p.id for p in left] == ["ICLR-2021/3337", "NeurIPS-2020/ddpm", "NeurIPS-2020/iddpm"]
    assert refs.missing(ps, []) == ps and refs.missing([], es) == []
    assert refs.missing(ps + ps[::-1], []) == ps  # each paper once


def test_bibtex_keys_never_clash():
    ps = _listing("NeurIPS", 2020)
    text, keys = refs.bibtex(ps, taken=["HO2020DENOISING", "other"])
    assert keys[0] == "ho2020denoisingb" and len(set(map(str.lower, keys))) == 2
    assert [e.key for e in refs.parse_bib(text)] == keys
    text, keys = refs.bibtex(ps, keys=["myKey", ""])
    assert keys[0] == "myKey" and text.startswith("@inproceedings{myKey,")


def test_append_adds_only_new_papers_under_new_keys(tmp_path):
    path = tmp_path / "refs.bib"
    old = (SCHOLAR.replace("ho2020denoising", "ho2020denoisingb") + "@misc{ho2020improved, title={Unrelated}}\n"
           ).replace("\n", "\r\n").encode()
    path.write_bytes(old)
    ps = _listing("NeurIPS", 2020) + _listing("ICML", 2023)
    added, keys = refs.append_bib(path, ps)
    assert [p.id for p in added] == ["NeurIPS-2020/iddpm"]  # DDPM and Consistency Models are in the file already
    data = path.read_bytes()
    assert data.startswith(old) and b"\n" not in data[len(old):].replace(b"\r\n", b"")  # kept, and CRLF throughout
    es = refs.read_bib(path)
    assert len({e.key.lower() for e in es}) == len(es) == 4 and es[-1].key == keys[0]
    assert refs.append_bib(path, ps) == ([], []) and path.read_bytes() == data  # nothing new: untouched


def test_append_creates_the_file_and_keeps_links(tmp_path):
    real = tmp_path / "synced" / "refs.bib"
    real.parent.mkdir()
    link = tmp_path / "refs.bib"
    link.symlink_to(real)
    added, _ = refs.append_bib(link, _listing("ICML", 2023))
    assert len(added) == 1 and link.is_symlink() and refs.read_bib(real)[0].title == "Consistency Models"
    assert not [f for f in real.parent.iterdir() if f.name != "refs.bib"]  # no temporary file left behind


def test_parse_list():
    text = "# my reading list\n\n1. Attention Is All You Need\n- \"Consistency Models.\"\n10.18653/v1/X\n" \
           "ICLR-2021/3135\n% a comment\n[3] Segment Anything\n"
    assert refs.parse_list(text) == ["Attention Is All You Need", "Consistency Models", "10.18653/v1/X",
                                     "ICLR-2021/3135", "Segment Anything"]
    assert [e.key for e in refs.parse_list("Some notes\n" + SCHOLAR)] == ["ho2020denoising", "song2023consistency"]


# ---------------------------------------------------------------- against a full store

def _real_store():
    home = os.environ.get("CONFPAPERS_HOME")
    path = Path(home).expanduser() / "papers.db" if home else None
    if not path or not path.exists() or path.stat().st_size < 100_000_000:
        pytest.skip("needs CONFPAPERS_HOME pointing at a full store")
    return Store(path)


@pytest.fixture(scope="module")
def real():
    return _real_store()


@pytest.mark.parametrize("title, venue, year", [
    ("Attention Is All You Need", "NeurIPS", 2017), ("Consistency Models", "ICML", 2023),
    ("Generative Adversarial Nets", "NeurIPS", 2014), ("Denoising Diffusion Probabilistic Models", "NeurIPS", 2020),
    ("Deep Residual Learning for Image Recognition", "CVPR", 2016),
    ("Adam: A Method for Stochastic Optimization", "ICLR", 2015)])
def test_real_famous_titles_are_exact(real, title, venue, year):
    (m,) = refs.resolve(real, [title])
    assert (m.level, m.paper.venue, m.paper.year) == ("exact", venue, year)


def test_real_near_misses_and_unknown_titles(real):
    ms = refs.resolve(real, ["Denoising Diffusion Probabilistic Model", "Deep Residual Learning for Image Recognitions",
                             "Score-Based Generative Modeling through Stochastic Differential Equation",
                             "Generative Adversarial Networks", "LoRA", "Hyperbolic Neural Networks",
                             "Scaling Laws for Neural Language Models", "A Completely Made Up Paper About Quantum Llamas"])
    assert [(m.level, m.paper and (m.paper.venue, m.paper.year)) for m in ms] == [
        ("close", ("NeurIPS", 2020)), ("close", ("CVPR", 2016)), ("close", ("ICLR", 2021)),
        ("none", None), ("none", None), ("exact", ("NeurIPS", 2018)), ("none", None), ("none", None)]
    assert any(c.title.startswith("LoRA: Low-Rank") for c in ms[4].candidates)


def test_real_hundreds_of_titles_quickly(real):
    rows = real.db.execute("SELECT id, title FROM papers ORDER BY rid LIMIT 300 OFFSET 50000").fetchall()
    titles = [t.lower() + "." for _, t in rows] + [f"An Unknown Study of Topic {i} in Quantum Llamas" for i in range(100)]
    t = time.perf_counter()
    ms = refs.resolve(real, titles)
    assert time.perf_counter() - t < 5
    assert all(m.paper and m.level == "exact" and refs.norm_title(m.paper.title) == refs.norm_title(t)
               for m, (_, t) in zip(ms, rows))
    assert all(m.level != "exact" for m in ms[300:])
