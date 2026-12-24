---
name: confpapers
description: Search, read and cite ICML, NeurIPS, ICLR, CVPR, ICCV, ECCV and EMNLP papers offline, from the official proceedings, with the confpapers command. Use it when the user wants papers on a topic or by an author at these conferences, related work, a reading list, BibTeX, a check that a reference list or a draft's citations are real, how a topic grew over the years, or a markdown research wiki of paper notes.
---

# confpapers

`confpapers` keeps each conference's official paper list in a local SQLite store and searches it offline. It has
no language model inside: every title, author list, abstract and BibTeX entry comes from the proceedings. Get
papers and citations from it, not from memory. `confpapers COMMAND -h` lists a command's options.

## Rules

- Cite only papers you got from confpapers or from the user. Take BibTeX from `confpapers get`, `--append` or
  `-f bibtex`; never write it yourself.
- Before you hand over a reference list, .bib file or draft, run `confpapers cite FILE` on it. Fix or drop every
  item without an exact match, and tell the user which ones you couldn't verify.
- Parse `-f jsonl` or `-f json`. stdout carries only papers; counts, notes, warnings and progress go to stderr.
  Read stderr too: it says when a search could see only titles.
- Exit status 1 means nothing matched (`search`, when stdout isn't a terminal) or something wasn't found (`get`,
  `cite`, `wiki --id`). Papers that were found are still printed.
- These go online and can take minutes: `abstracts`, `sync`, `setup`, `pdf`, `cited-by`, `references`, and a
  search that names venue-years not yet stored. `setup` without `-v` and `-y` is an interactive picker for the
  user; don't run it yourself. Ask before fetching abstracts or PDFs for many papers. `--offline` (anywhere
  on the line) or `CONFPAPERS_OFFLINE=1` uses only what is stored.

## Search

    confpapers search 'sparse autoencoder* -vision' -v icml neurips iclr -y 2023-2026 -f jsonl
    confpapers search '"in-context learning" (theory OR mechanism)' -v icml -y 2024 -n 20 -f jsonl
    confpapers search =agentic -v iclr -y 2025 --title -P oral spotlight -f jsonl
    confpapers search -a "Kaiming He" -v all -y 2023-2025 -f jsonl

- Words are ANDed over title and abstract, with stemming: `transformer` also finds "transformers".
- `"a phrase"`, `a OR b`, `(a OR b) c`, `prefix*`. `-word` and `-"a phrase"` exclude. Quote the whole query when
  it has phrases or exclusions.
- `=word` is the exact word, unstemmed: `=agentic` doesn't find "agent". `=agentic*` is an unstemmed prefix.
- `--title` searches titles only. `-a NAME` matches one person, names in any order; initials work.
- `-v`: icml neurips iclr cvpr iccv eccv emnlp emnlp-findings, or all. `-y`: 2024, 2020-2023, 2019,2022-2024.
- `-P oral spotlight` (where the schedule marks them), `-t TRACK`, `--sort relevance|year|oldest|title`, `-n N`
  for the best N, `--offset N` for the next page. With `-f` and no `-n`, every match is printed.
- With both `-v` and `-y`, venue-years that aren't stored are downloaded first (online, once). Otherwise only
  stored papers are searched; `confpapers status` lists them.

## Output

- `-f jsonl` prints one paper per line; `-f json` prints the same records as one array. Fields: id, venue, year,
  track, title, authors (a list), abstract, url, pdf, presentation (when known), doi, cite_key (the paper's BibTeX
  key), code (links to its code) and has_abstract.
- The id (such as `ICML-2024/pmlr-v235-falck24a`) names a paper for `get`, `similar` and `wiki`.
- Other formats: `-f bibtex|ris|csv|md`. `-o refs.bib` writes every match to a file.
- `--append refs.bib` (on search, similar, get, cite) adds the papers the file lacks under unused keys and leaves
  the rest of the file unchanged. `--not-in refs.bib` leaves out papers the file has.

## Title-only venue-years

ICML, EMNLP from 2017 and most of ICLR up to 2023 include abstracts. NeurIPS, CVPR, ICCV, ECCV and ICLR 2024+
have titles only until someone runs `confpapers abstracts -v VENUE -y YEAR` (one request per paper; about 20
minutes for a NeurIPS year). Until then a search matches only their titles, `has_abstract` is false, and stderr
says so ("note: N of M papers have no abstract stored yet"). Don't conclude a topic is absent from such a
venue-year: compare with `--title`, or offer to fetch the abstracts.

## Similar, get, cite, trend

    confpapers similar "Scaling and evaluating sparse autoencoders" -v icml neurips iclr -y 2023-2026 -n 10 -f jsonl
    confpapers similar - -v all -y 2024-2026 -f jsonl < abstract.txt
    confpapers get ICLR-2025/42ef3308c230942d223c411adf182c88 ICML-2024/pmlr-v235-falck24a -f bibtex
    confpapers get 10.18653/v1/2024.emnlp-main.1 gao2025scaling --append refs.bib
    confpapers cite refs.bib --strict
    confpapers trend "state space model" -v icml neurips iclr -y 2021-2025 --title -f json

- `similar` takes a stored paper's title or id, or any text such as an abstract (`-` reads stdin). For a stored
  paper without an abstract, it reads the abstract online first (one request).
- `get ID...` takes ids, DOIs, proceedings or OpenReview URLs, arXiv ids, or a cite key that only one stored paper
  has (`-` reads stdin, one per line). It reads only the store.
- `cite FILE` takes a .bib file, or one title, DOI, URL or id per line (`-` reads stdin), and prints BibTeX for
  each match, keeping a .bib entry's own key. stderr lists close matches to check and unmatched items with likely
  papers. `--strict` counts close matches as not found.
- `trend` prints matches and their share of each venue-year. Use `--title` to compare venues fairly.

## Research wiki

A markdown wiki of paper notes that you maintain, readable in Obsidian:

    confpapers wiki 'sparse autoencoder*' -v icml neurips iclr -y 2023-2026
    confpapers similar ICLR-2025/42ef3308c230942d223c411adf182c88 -n 10 -f jsonl | confpapers wiki --id -
    confpapers wiki --lint

- Location: `--dir DIR`, `--vault NAME` (the confpapers/ folder of an Obsidian vault), else the wiki containing
  the current folder, else `$CONFPAPERS_WIKI`, the saved default, or `~/confpapers-wiki`. Every run names it first
  on stderr. Work from inside the wiki and don't pass a location.
- It writes `papers/<key>.md` (one note per paper), `index.md`, `refs.bib` (keys are the note names), `log.md`
  (append-only), and `AGENTS.md` and `CLAUDE.md` when missing. Read AGENTS.md before working in a wiki.
- Put your own pages in `wiki/`; confpapers never touches it. Don't edit the notes' text; adding tags is fine.
- A search adds every match (at most 1,000; `-n N` for the best N). `--id -` reads ids or `-f json`/`-f jsonl`
  output. Rerunning refreshes the index, refs.bib and unedited notes. `--abstracts` first fetches the wiki's
  missing abstracts.
- `--lint` lists broken [[links]], citation keys missing from refs.bib, orphan pages, and edited or stale notes,
  one per line, with exit status 1 if any. Fix them all before you finish.
