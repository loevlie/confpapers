# confpapers

**Search ICML, NeurIPS, ICLR, CVPR, ICCV, ECCV and EMNLP papers from your terminal. Offline, in milliseconds.**

[![tests](https://github.com/loevlie/confpapers/actions/workflows/tests.yml/badge.svg)](https://github.com/loevlie/confpapers/actions/workflows/tests.yml) ![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue) ![License: Apache-2.0](https://img.shields.io/badge/license-Apache--2.0-green)

<p align="center">
  <img src="https://raw.githubusercontent.com/loevlie/confpapers/main/docs/img/search.png" width="780"
       alt="confpapers search for sparse autoencoders at ICML 2025: papers shown as cards with authors, highlighted abstract snippets and links">
</p>

confpapers downloads each conference's official paper list once and keeps it in a local SQLite file. After that, searching is instant and works offline. It also finds who cited a paper, charts where a topic is going, and writes your BibTeX.

## Try it

```sh
uv tool install confpapers        # or: pipx install confpapers
confpapers search "sparse autoencoders" -v icml -y 2025
```

## What you can do

```sh
confpapers search diffusion -v neurips -y 2024 -P oral                 # NeurIPS 2024 orals on diffusion
confpapers search -a "Kaiming He" -v icml neurips iclr -y 2020-2026    # one person's papers
confpapers cited-by "LoRA: Low-Rank Adaptation of Large Language Models" -v iclr -y 2024
confpapers search "in-context learning" -v neurips -y 2024 -o icl.bib  # or .ris .csv .md .html
confpapers trend diffusion -v icml neurips iclr -y 2016-2026 --title --plot
confpapers serve                                                       # all of it in a local web page
```

That `trend --plot` line makes this:

<p align="center">
  <img src="https://raw.githubusercontent.com/loevlie/confpapers/main/docs/img/trend-diffusion.png" width="780"
       alt="Chart: diffusion papers rose from 0.3% of ICML, NeurIPS and ICLR papers in 2016 to 6.1% in 2026">
</p>

- **Instant.** Full-text search over 139,000 papers takes a few milliseconds.
- **Official sources.** Proceedings sites and the ACL Anthology, fetched politely (robots.txt, rate limits).
- **Citations.** Who cited a paper and what it cites, via OpenAlex, matched to conference papers.
- **Ready to cite.** BibTeX with each venue's proceedings name, RIS for Zotero, Markdown reading lists.
- **Scriptable.** Plain output when piped, and the same features in Python:

```python
import confpapers as cp

ps = cp.papers("ICLR", 2024, query="diffusion -video")
ps.show()
ps.save("diffusion.bib")
```

**[Read the full guide](https://github.com/loevlie/confpapers/blob/main/docs/guide.md)** for query syntax, citations, PDFs, coverage by venue and year, and the data format.

Apache-2.0 licensed. Not on PyPI yet? `uv tool install git+https://github.com/loevlie/confpapers`
