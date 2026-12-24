---
name: confpapers
description: Find, read and cite papers from ICML, NeurIPS, ICLR, CVPR, ICCV, ECCV and EMNLP with the confpapers command, offline, from the official proceedings. Use it when the user wants papers on a topic or by an author at these conferences, related work, a reading list, BibTeX, a check that a reference list or a draft's citations are real, how a topic grew over the years, or a markdown research wiki of paper notes.
---

# confpapers

`confpapers` keeps each conference's official paper list in a local SQLite store and searches it offline in
milliseconds. There is no LLM inside: every title, author list, abstract and BibTeX entry comes from the
proceedings, so get papers and citations from it rather than from memory. `confpapers COMMAND -h` lists all
options.

## Rules

- Never cite a paper you didn't get from confpapers (or from the user). Take BibTeX from `confpapers get`,
  `--append` or `-f bibtex`, never write it yourself: invented or garbled references are the failure to avoid.
- Before you hand over a reference list, a .bib file or a draft, check it with `confpapers cite FILE`. Fix or
  drop every item it can't match exactly, and tell the user which ones you couldn't verify.
- Read results as data: `-f jsonl` or `-f json`. stdout carries only the papers; totals ("showing 20 of
  143"), notes, warnings and progress go to stderr. Read stderr too: it says when a search could only see
  titles.
- Exit status 1 means nothing matched (search, when stdout isn't a terminal) or something wasn't found (`get`,
  `cite`, `wiki --id`); the papers that were found are still printed.
- Some commands go online and can take minutes: `abstracts`, `sync`, `pdf`, `cited-by`, `references`, and a
  search naming venue-years that aren't stored yet. Ask before fetching abstracts or PDFs for many papers.
  `--offline` (anywhere on the line, or `CONFPAPERS_OFFLINE=1`) uses only what is stored.

## Search

    confpapers search 'sparse autoencoder* -vision' -v icml neurips iclr -y 2023-2026 -f jsonl
    confpapers search '"in-context learning" (theory OR mechanism)' -v icml -y 2024 -n 20 -f jsonl
    confpapers search =agentic -v iclr -y 2025 --title -P oral spotlight -f jsonl
    confpapers search -a "Kaiming He" -v all -y 2023-2025 -f jsonl

- Words are ANDed over title and abstract and stemmed: `transformer` also finds "transformers".
- `"a phrase"`, `a OR b`, `(a OR b) c`, `prefix*`. `-word` and `-"a phrase"` exclude. Quote the whole query
  when it has phrases or exclusions.
- `=word` is the exact word, unstemmed: `=agentic` doesn't find "agent"; `=agentic*` is a prefix.
- `--title`: titles only. `-a NAME`: one person, names in any order, initials work.
- `-v`: icml neurips iclr cvpr iccv eccv emnlp emnlp-findings, or all. `-y`: 2024, 2020-2023, 2019,2022-2024.
- `-P oral spotlight` (where the conference schedule says), `-t` track, `--sort relevance|year|oldest|title`,
  `-n N` for the best N, `--offset N` for the next page. With `-f` and no `-n`, every match is printed.
- Naming both -v and -y downloads venue-years that aren't stored yet (online, once). Otherwise only what is
  stored is searched; `confpapers status` lists it.

## Results

- `-f jsonl`: one paper per line; `-f json`: the same records as one JSON array. Each has id, venue, year,
  track, title, authors (a list), abstract, url, pdf, presentation (when known), doi, cite_key (the BibTeX
  key it gets), code (links to its code) and has_abstract.
- The id (such as `ICML-2024/pmlr-v235-falck24a`) names a paper for `get`, `similar` and `wiki`.
- Other formats: `-f bibtex|ris|csv|md`; `-o refs.bib` writes all matches to a file.
- `--append refs.bib` (search, similar, get, cite) adds the papers the file lacks, under keys it doesn't use
  yet, and leaves the rest of the file as it is. `--not-in refs.bib` leaves out papers the file has.

## Coverage: some venue-years are titles only

ICML, EMNLP from 2017 and most of ICLR up to 2023 come with abstracts. NeurIPS, CVPR, ICCV, ECCV and ICLR
2024+ have titles only until someone runs `confpapers abstracts -v VENUE -y YEAR` (one request per paper; a
NeurIPS year takes about 20 minutes). Until then a search matches their titles only, and stderr says so
("note: N of M papers have no abstract stored yet"). Don't conclude a topic is missing from such a
venue-year: compare with `--title`, or offer to fetch the abstracts. `has_abstract` is false for them.

## Similar papers, get, cite, trend

    confpapers similar "Scaling and evaluating sparse autoencoders" -v icml neurips iclr -y 2023-2026 -n 10 -f jsonl
    confpapers similar - -v all -y 2024-2026 -f jsonl < abstract.txt
    confpapers get ICLR-2025/42ef3308c230942d223c411adf182c88 ICML-2024/pmlr-v235-falck24a -f bibtex
    confpapers get 10.18653/v1/2024.emnlp-main.1 gao2025scaling --append refs.bib
    confpapers cite refs.bib --strict
    confpapers trend "state space model" -v icml neurips iclr -y 2021-2025 --title -f json

- `similar` takes a stored paper's title or id, or any text such as your own abstract (`-` reads stdin). A
  stored paper without an abstract has its abstract read online first (one request).
- `get ID...` takes ids, DOIs, proceedings or OpenReview URLs, arXiv ids, or a cite key that only one stored
  paper has (`-` reads them from stdin, one a line). It reads only the store.
- `cite FILE` (a .bib file, or one title, DOI, URL or id per line; `-` reads stdin) matches each item to a
  stored paper and prints BibTeX, keeping a .bib entry's own key. stderr lists close matches to check and
  items not found with likely papers. `--strict` counts close matches as not found.
- `trend` prints matches and their share of each venue-year; `--title` compares venues fairly.

## A research wiki

For a markdown wiki of paper notes that you maintain (an "LLM wiki"), readable in Obsidian:

    confpapers wiki 'sparse autoencoder*' -v icml neurips iclr -y 2023-2026
    confpapers similar ICLR-2025/42ef3308c230942d223c411adf182c88 -n 10 -f jsonl | confpapers wiki --id -
    confpapers wiki --lint

- Which wiki: `--dir DIR`, `--vault NAME` (the confpapers/ folder of an Obsidian vault), else the wiki the
  current folder is in, else `$CONFPAPERS_WIKI`, the user's saved default, or `~/confpapers-wiki`. Every run
  names it first on stderr (`wiki: ~/confpapers-wiki`). Work from inside the wiki and leave the choice alone.
- It writes `papers/<key>.md` (one note per paper: properties, abstract, links, similar papers), `index.md`,
  `refs.bib` (keys = note names) and `log.md` (append-only), plus `AGENTS.md` and `CLAUDE.md` with the wiki's
  conventions when they're missing. Read AGENTS.md before working in a wiki.
- Your own pages go in `wiki/`; confpapers never touches it. Don't edit the notes' text (tags are fine).
- A search adds every match (at most 1,000; `-n N` for the best N). `--id -` reads ids or `-f json`/`-f jsonl`
  output. Rerunning refreshes the index, refs.bib and unedited notes; `--abstracts` first fetches the wiki's
  missing abstracts.
- `--lint` lists broken [[links]], citation keys missing from refs.bib, orphan pages, and edited or stale
  notes, one per line (exit status 1 if any). Fix them all before you finish.
