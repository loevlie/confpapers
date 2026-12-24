# confpapers

Search and cite ICML, NeurIPS, ICLR, CVPR, ICCV, ECCV and EMNLP papers from the terminal, offline.

[![tests](https://github.com/loevlie/confpapers/actions/workflows/tests.yml/badge.svg)](https://github.com/loevlie/confpapers/actions/workflows/tests.yml) ![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue) ![License: Apache-2.0](https://img.shields.io/badge/license-Apache--2.0-green)

<p align="center">
  <img src="https://raw.githubusercontent.com/loevlie/confpapers/main/docs/img/search.png" width="780"
       alt="confpapers search for sparse autoencoders at ICML 2025: papers shown as cards with authors, highlighted abstract snippets and links">
</p>

confpapers downloads each conference's official paper list once and stores it in a local SQLite file, so searches
run offline in a few milliseconds. It also turns reference lists into checked BibTeX, sends papers to Zotero, charts
how topics grow, and gives coding agents a research wiki that cites only real papers.

## Install

```sh
uv tool install confpapers        # or: pipx install confpapers
```

Not on PyPI yet? `uv tool install git+https://github.com/loevlie/confpapers`

Then choose the conferences and years to keep. `setup` downloads them with a progress bar per conference:

```sh
confpapers setup
```

## Usage

```sh
confpapers search "sparse autoencoders"                                # everything you chose
confpapers search "sparse autoencoders" -v icml -y 2025                # downloads ICML 2025 on first use
confpapers search diffusion -v neurips -y 2024 -P oral                 # NeurIPS 2024 orals
confpapers search -a "Kaiming He" -v icml neurips iclr -y 2020-2026    # one author's papers
confpapers cited-by "LoRA: Low-Rank Adaptation of Large Language Models" -v iclr -y 2024
confpapers search "in-context learning" -v neurips -y 2024 -o icl.bib  # also .ris .csv .md .html
confpapers cite references.txt -o refs.bib                             # titles in, BibTeX out
confpapers search "speculative decoding" -v icml -y 2025 --zotero Reading/Inference
confpapers trend diffusion -v icml neurips iclr -y 2016-2026 --title --plot
confpapers serve                                                       # browse in a local web page
```

The `trend --plot` line draws this chart:

<p align="center">
  <img src="https://raw.githubusercontent.com/loevlie/confpapers/main/docs/img/trend-diffusion.png" width="780"
       alt="Chart: diffusion papers rose from 0.3% of ICML, NeurIPS and ICLR papers in 2016 to 6.1% in 2026">
</p>

## Research wiki for coding agents

confpapers can be the source layer of an [LLM Wiki](https://gist.github.com/karpathy/442a6bf555914893e9891c11519de94f)
as Karpathy describes it. Your agent (Claude Code, Codex, ...) writes the pages; confpapers supplies the paper
records, the search and the citation check.

```sh
confpapers wiki "sparse autoencoder*" -v icml neurips iclr -y 2023-2026   # writes to ~/confpapers-wiki
confpapers wiki --vault Research --set-default --open                    # use an Obsidian vault instead
confpapers wiki --lint                                                   # check links and citations
confpapers skill --install                                               # add the Agent Skill to this project
```

The wiki gets a note per paper, an index, `refs.bib` and an `AGENTS.md` with the conventions. Notes are plain
Markdown with Obsidian properties. The agent writes its own pages in `wiki/` and cites only keys from `refs.bib`.
It works through the CLI's JSON output, so no MCP server is needed.

## Features

- 139,135 papers: NeurIPS from 1987, ICML, ICLR, CVPR and ICCV from 2013, EMNLP from 2007, ECCV from 2018.
- Paper lists from the official proceedings sites and the ACL Anthology, fetched within each site's robots.txt
  and rate limits.
- Citing and cited papers from OpenAlex, matched to conference papers.
- BibTeX with each venue's proceedings name and stable keys, written to a file, appended to your `refs.bib` or
  saved to Zotero.
- Plain output when piped, JSON records, and a Python API:

```python
import confpapers as cp

ps = cp.papers("ICLR", 2024, query="diffusion -video")
ps.show()
ps.save("diffusion.bib")
```

See the [guide](https://github.com/loevlie/confpapers/blob/main/docs/guide.md) for query syntax, citations,
PDFs, coverage by venue and year, and the data format.

## License

Apache-2.0
