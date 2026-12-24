# confpapers guide

confpapers stores the official paper lists of ICML, NeurIPS, ICLR, CVPR, ICCV, ECCV and EMNLP in a local SQLite
file with a full-text index. You choose which conferences and years to keep; after they are downloaded, searches
run offline in milliseconds. It works from the command line, a local web page and Python.

**Contents:** [Install](#install) · [Setup](#setup) · [Searching](#searching) · [Output](#output) · [Citations](#citations) ·
[Similar papers and trends](#similar-papers-and-trends) · [PDFs](#pdfs) · [Reference lists](#reference-lists) ·
[Zotero](#zotero) · [Web page](#web-page) · [Research wiki](#research-wiki) · [Offline use](#offline-use) ·
[Python](#python) · [Coverage and sources](#coverage-and-sources) · [Caveats](#caveats) · [Data](#data) ·
[Development](#development)

## Install

```sh
uv tool install confpapers            # or: pipx install confpapers
brew install loevlie/tap/confpapers   # Homebrew, built from the PyPI release
uv tool install "confpapers[fast]"    # with the optional Rust extension for citation matching
pip install confpapers                # for the Python API in a project
```

Requires Python 3.10 or newer; the only dependencies are `requests` and `lxml`. From a checkout:
`uv tool install --editable .`

`confpapers -h` lists the commands and `confpapers COMMAND -h` a command's options.

## Setup

```sh
confpapers setup
```

`setup` asks three questions: what you work on (machine learning, computer vision, language, everything, or a
list of conferences you pick), which years (the last 3, 5 or 10, or all), and whether to download, with an estimate
of the papers. Enter takes the highlighted answer and Esc goes back. The sites download in parallel with a progress
bar per conference; the last 3 years of ICML, NeurIPS and ICLR (about 43,000 papers) take under a minute. Progress
is saved per venue-year, so Ctrl-C is safe.

The choice is saved. Run `setup` again to add or remove conferences, and `confpapers sync` with no arguments to
download what is new since, such as next year's conferences once they are online. A search in a terminal with
nothing stored starts `setup` first.

Outside a terminal (scripts, CI, coding agents), name the choice:

```sh
confpapers setup -v icml neurips iclr -y 2024-2026
confpapers setup -v all -y all
```

## Searching

```sh
confpapers search diffusion -v iclr -y 2024
confpapers search '"test-time adaptation" -video' -v cvpr iccv eccv -y 2023-2025 --compact
confpapers search -a "Saining Xie" -v all -y 2024-2025 -P oral --sort title
```

### Query syntax

| Query | Matches |
|---|---|
| `sparse autoencoder` | Both words in the title or abstract, stemmed: `autoencoder` also finds "autoencoders" |
| `"exact phrase"` | The phrase |
| `a OR b`, `(a OR b) c` | Either word; grouping |
| `token*` | Words starting with `token` |
| `-word`, `-"a phrase"`, `a NOT b` | Leaves out papers with the word or phrase (also `--exclude WORD`) |
| `=word` | The word unstemmed: `=agentic` finds "agentic" but not "agents" |
| `=word*`, `="a phrase"`, `-=word` | Unstemmed prefix, phrase and exclusion |

- Case and accents never matter. Other punctuation, as in `chain-of-thought` or `C++`, is matched literally.
- `--title` matches titles only.
- Quote the whole query when it has phrases or exclusions: `confpapers search 'diffusion -video -"text to video"'`.
- A word starting with `-` is an exclusion, so `-video` isn't read as `-v ideo`. Attached option values still work
  when they can't be a word: `-vICML`, `-y2024`, `-n50`, and `-a` before a capital letter (`-aKaiming`, while
  `-attention` excludes "attention"). Otherwise put a space after the option.
- `--explain` lists on stderr the words each term matched, with paper counts:
  `transformer: transformer (812), transformers (301), ...`.
- A query of `-` is read from stdin.

### Filters and order

- `-v` takes venue names in any case (`neurips`, `nips`, `emnlp-findings`) or `all`.
- `-y` takes `2024`, `2020-2023` or `2019,2022-2024`.
- `-a NAME` matches one person with the names in any order; initials (`-a "K. He"`) work. Repeat `-a` for papers
  by all of them.
- `-t` selects tracks: `main`, `demo`, `industry`, `"datasets and benchmarks"`.
- `-P oral spotlight` keeps orals and spotlights, where the conference schedule marks them.
- `--sort relevance|year|oldest|title`. Relevance is the default (newest first without a query); a title equal to
  the query ranks first.
- 25 papers print by default. `-n` changes the number, `--offset N` skips the first N, and `-o FILE` writes every
  match.
- When nothing matches and output isn't a terminal, `search` exits with status 1, like grep.

### Downloads and abstracts

With both `-v` and `-y`, venue-years that aren't stored are downloaded first; otherwise only stored papers are
searched. A venue-year with no papers online yet isn't requested again for at least a day; `sync --refresh`
checks at once.

Papers without a stored abstract match only on their titles, and the tool says when that applies.
`confpapers abstracts -v cvpr -y 2024` fetches a venue-year's abstracts; `--abstracts` on `search` fetches them for
the papers shown. [Coverage](#coverage-and-sources) lists which venues include abstracts.

```sh
confpapers sync all 2020-2026     # download these ahead of time
confpapers sync                   # download what setup chose that is new
confpapers status                 # what is stored, per venue-year
```

## Output

On a terminal each paper prints as a card with venue and year, title, authors, an abstract snippet around the
query words, and links. `--compact` prints one line per paper; `--full` prints whole abstracts, every link with its
URL, and the BibTeX key. Links are clickable in terminals that support hyperlinks. The Google Scholar, Semantic
Scholar and arXiv links are title searches.

Piped output is plain. `--color always|never|auto`, `NO_COLOR`, `FORCE_COLOR` and `FORCE_HYPERLINK=1|0` override
the detection; tmux drops links unless configured to pass them through.

### Formats

`-o FILE` writes every match in the format its extension names. `-f FORMAT` prints that format to stdout instead,
as does `-o -`.

| `-o` | `-f` | Contents |
|---|---|---|
| `.html` | `html` | Self-contained page with a filter box, abstracts and Copy BibTeX |
| `.md` | `md` | Numbered Markdown reading list |
| `.bib` | `bibtex` | BibTeX with each venue's proceedings name |
| `.ris` | `ris` | RIS, for Zotero and EndNote |
| `.csv` | `csv` | One row per paper |
| `.json`, `.jsonl` | `json`, `jsonl` | Records, below |
| `.txt` | `text` | Plain cards |

`-f json` prints a plain array and `-f jsonl` one object per line. Each record has `venue`, `year`, `track`,
`title`, `authors` (a list), `abstract`, `url`, `pdf`, `id`, `doi`, `cite_key`, `code` (code links from the
abstract) and `has_abstract`, plus `presentation` and `citations` when known. Counts, notes and warnings go to
stderr.

BibTeX keys follow Google Scholar's pattern: first author's last name, year and first significant title word
(`vaswani2017attention`). A key depends only on its own paper. When two papers in one file would share a key, both
take more title words (`lee2024learningthings`, `lee2024learningother`). `confpapers get` accepts these keys.

## Citations

```sh
confpapers cited-by "Deep Complex Networks"                       # every citing work, most cited first
confpapers cited-by 2106.09685 -v iclr neurips -y 2024            # only citing papers from these conferences
confpapers references "Attention Is All You Need" --local         # its references among stored papers
confpapers search "state space" -v icml -y 2024 --citations       # add citation counts
```

- The paper can be a title, DOI, arXiv id or URL, or an OpenAlex id (`W…`). For a vague title the closest matches
  are listed with their ids.
- Data comes from [OpenAlex](https://openalex.org). Stored papers appear under their conference name and official
  link, others under OpenAlex's venue name. `-v` and `-y` keep only stored papers from those conferences and years;
  `--local` keeps papers from any stored conference; `-q` filters by words.
- Without a key, OpenAlex allows each network 1,000 credits a day (one per 200 citing works, one per 100
  references, 10 per paper lookup) and fetches at most the 10,000 most cited citing works. A free
  `OPENALEX_API_KEY` gives 10 times the credits and lists past 10,000. A list that needs more than
  `--max-requests` requests (default 100) is refused up front.
- `-y 2024` also limits the download to citing works from 2023–2024, since a preprint can appear a year early.
- Lists are cached for 7 days, so trying other filters on the same paper is free. `--refresh` fetches again.
- `--citations` on `search` and `similar` adds citation counts at no credit cost.
- The optional `confpapers-core` package (`pip install "confpapers[fast]"`) matches citing papers to stored ones in
  Rust, 10–20x faster, with identical results. confpapers uses it when installed; `CONFPAPERS_PURE=1` turns it off.

## Similar papers and trends

```sh
confpapers similar "Denoising Diffusion Probabilistic Models" -v cvpr -y 2024
pbpaste | confpapers similar - -v all -y 2024-2026
confpapers trend diffusion -v all -y 2016-2026 --title --plot diffusion.png
```

`similar` takes a stored paper's title or id, or any text such as your own abstract (`-` reads stdin), and ranks
papers by their most distinctive shared words. If the matched paper has no stored abstract, it reads one from the
official page first.

`trend` prints the number of matching papers and their share of each venue-year, one column per venue, and takes
the filters of `search`. `-o trend.csv` writes a spreadsheet; `-f json` gives venue, year, matches, papers and
share. Venues without abstracts match only on titles, which understates them; `--title` compares like with like.

`--plot [FILE]` also saves a chart of the topic's share per year, overall and per venue. The default is
`trend-<query>.svg`; .png (needs Chrome, Chromium, Edge or Brave) and .html also work. `--theme light`, `--count`
(paper counts instead of shares) and `--open` adjust it.

## PDFs

```sh
confpapers pdf "sparse autoencoder*" -v icml -y 2024 -d ~/papers
```

`pdf` downloads the first 25 matches (`-n` for more) into `-d DIR` (default `./papers`), skipping files already
there. It needs a query, an author, a venue or a year. When the official PDF can't be fetched, as on OpenReview,
it saves the arXiv version as `..._arXiv.pdf`, 15 seconds apart as arxiv.org asks; `--no-arxiv` skips this. Papers
still missing are listed with their links.

## Reference lists

```sh
confpapers cite reading-list.txt -o refs.bib            # one title, id, DOI, URL or arXiv id a line
confpapers cite old.bib --strict -o clean.bib           # a .bib file; entries keep their keys
confpapers get ICLR-2024/19281 2106.09685 hu2022lora    # stored id, arXiv id, cite key
confpapers search "flow matching" -v iclr -y 2025 --not-in refs.bib --append refs.bib
```

`cite FILE` matches each line of a text file, or each entry of a .bib file, to a stored paper and prints BibTeX
with the venue's official details. `-` reads stdin, and `-v` and `-y` restrict which papers a title can match.
Lines starting with `#` or `%` are skipped. Each item is one of:

- **Exact:** the same title ignoring case, accents, punctuation and LaTeX markup, or the same id, DOI, URL, arXiv
  id or cite key.
- **Close:** a near-identical title, such as a typo, a plural or a missing subtitle. Close matches are used and
  listed on stderr with a score, so you can check them. `--strict` leaves them out.
- **Not found:** listed on stderr with the likeliest papers.

`cite` ends with a summary on stderr (`38 exact, 2 close, 1 not found`) and exits with status 1 if anything wasn't
found. Entries from a .bib file keep their keys, so `\cite{...}` in your paper still works. Only the local store is
read.

`get ID...` prints stored papers by id, DOI, official URL, arXiv id or URL, or a BibTeX key that only one stored
paper has. `-` reads ids from stdin. Ids not found are listed on stderr and the exit status is 1.

On `search`, `similar`, `get` and `cite`:

- `--append refs.bib` adds the papers the file doesn't have (matched by DOI, title or link) under unused keys and
  reports `added 3 to refs.bib (2 already there)`. The rest of the file is kept byte for byte.
- `--not-in refs.bib` leaves out papers the file already has. Repeat it for several files.

## Zotero

```sh
confpapers similar "Consistency Models" -v icml -y 2024 --zotero "Reading/Generative"
confpapers search -a "Yang Song" -v all -y 2023-2025 --not-in-zotero --zotero
confpapers zotero                                       # check the connection
```

- `--zotero [COLLECTION]` saves the papers with full metadata and a PDF link. Put it last or give a collection,
  since the next word is taken as the collection name.
- `--not-in-zotero` leaves out papers your library already has.
- `--zotero` saves at most 500 papers unless you add `--yes`.

Without setup, papers go to the running Zotero app: into the collection selected there, or the one you name
(`Thesis/Chapter 2` for a subcollection), which must exist.

With an API key in `ZOTERO_API_KEY` (create one with write access at zotero.org/settings/keys), papers go to your
zotero.org library instead. This works without the app and creates missing collections. `ZOTERO_LIBRARY_ID`, with
`ZOTERO_LIBRARY_TYPE=group` for a group, selects another library.

`--not-in-zotero` reads the library through zotero.org when `ZOTERO_API_KEY` is set, and otherwise through Zotero
7's local API. Turn that on under Settings → Advanced → "Allow other applications on this computer to communicate
with Zotero". `confpapers zotero` checks each route and says what to fix.

## Web page

```sh
confpapers serve --wiki ~/notes/diffusion-wiki
```

`serve` opens a local page for searching stored papers, with the query syntax and filters of `search`, a
matches-per-year grid, abstracts, Copy BibTeX and Similar papers. It exports all matches in any format (HTML up to
10,000 papers), and the URL holds the search, so bookmarks work. Keys: `/` search, `j`/`k` move, `o` abstract,
`p` PDF, `b` copy BibTeX, `s` similar, `x` select.

Selected papers can be added to a Zotero collection or written as notes to your wiki, or to a folder given with
`--wiki DIR`. The page works offline except for fetching missing abstracts. It listens only on this computer
(`-p` sets the port, default 8765). `--host 0.0.0.0` opens it to your network and disables the Zotero and wiki
actions.

## Research wiki

confpapers can be the source layer of a Markdown wiki that a coding agent maintains, in the style of Karpathy's
[LLM Wiki](https://gist.github.com/karpathy/442a6bf555914893e9891c11519de94f). confpapers supplies the parts that
must be exact (paper records, search, BibTeX) and the agent writes the prose. Notes are plain Markdown with
Obsidian properties, so the wiki can live in an Obsidian vault.

```sh
confpapers wiki 'sparse autoencoder*' -v icml neurips iclr -y 2023-2026   # every match; -n N for the best N
confpapers similar ICLR-2025/42ef3308c230942d223c411adf182c88 -n 10 -f jsonl | confpapers wiki --id -
confpapers wiki --abstracts              # fetch missing abstracts and refresh the notes
confpapers wiki --lint                   # list problems; exit status 1 if any
confpapers wiki --vault Research --set-default --open
```

`wiki` takes a query with the filters of `search` (up to 1,000 matches), or `--id` with ids; `--id -` reads ids or
`-f json`/`-f jsonl` output from stdin. With neither it refreshes the wiki. An id that isn't stored, or a search
with no matches, gives exit status 1.

### Location

Every run names the wiki on stderr (`wiki: ~/confpapers-wiki`). The first of these that applies is used:

1. `--dir DIR`.
2. `--vault NAME`: the `confpapers/` folder of the Obsidian vault named NAME, or `--vault NAME/folder`. `--vault`
   alone works when you have one vault. Nothing in `.obsidian/` is read or written.
3. The wiki containing the current folder, so an agent working inside it needs no option.
4. `$CONFPAPERS_WIKI`.
5. The default saved with `--set-default`, in `~/.confpapers/config.json`.
6. `~/confpapers-wiki`.

`--open` opens the wiki in Obsidian. A folder that isn't in a vault yet must be added once with "Open folder as
vault".

### Layout

| Path | Contents |
|---|---|
| `papers/<key>.md` | A note per paper, named by its BibTeX key: properties, abstract, links and similar papers |
| `index.md` | The wiki's pages, and its papers by venue and year |
| `refs.bib` | An entry per note, under the note's name |
| `log.md` | Append-only log of runs |
| `AGENTS.md`, `CLAUDE.md` | The conventions the agent follows, written only if missing |
| `wiki/` | The agent's own pages; confpapers never writes here |

A note's title is an alias, so `[[Attention Is All You Need]]` links to it. Its similar papers are the closest
papers in the wiki, as links, and the closest stored papers not yet in it, with ids to add next (`--similar K`,
default 5 of each).

Rerunning refreshes `index.md`, `refs.bib` and every unedited note. A note whose text was edited is never
rewritten; properties and tags you add don't count as edits. Entries you add to `refs.bib` under other keys are
kept, but the notes' own entries are rewritten on every run.

`--lint` prints a `path:line: problem` line for each broken `[[link]]`, each citation key (`\cite{key}` or
`[@key]`) missing from `refs.bib`, each page in `wiki/` that no page links to (except `wiki/overview.md`), and each
edited or stale note.

### Agent Skill

```sh
confpapers skill --install               # into ./.claude/skills/confpapers/SKILL.md
```

`confpapers skill` prints SKILL.md, an Agent Skill that teaches Claude Code and other agents the commands, the JSON
records and the rule to cite only what confpapers returned. `--install [DIR]` writes it under DIR (default: the
current folder), and `--user` to `~/.claude/skills/confpapers/` for every project.

## Offline use

`confpapers --offline COMMAND`, or `CONFPAPERS_OFFLINE=1`, never uses the network. Venue-years that aren't stored
are skipped with a one-line note, `cited-by` and `references` use their cache, `sync`, `pdf` and `abstracts` stop
with an error, and `--zotero` still reaches the Zotero app but not zotero.org.

```sh
confpapers --offline search diffusion -v iclr neurips -y 2024 -n 5
```

## Python

```python
import confpapers as cp

ps = cp.papers("ICLR", "2022-2024", query="diffusion -video")      # Results: a list of Paper
ps = cp.papers(["CVPR", "ECCV"], 2024, author="Kaiming He", presentation="oral", abstracts=True)
ps.show()                         # cards in the terminal; in Jupyter, ps renders as a table
ps.save("diffusion.html")         # or .bib .ris .csv .json .jsonl .md .txt
df = ps.to_df()                   # needs pandas: pip install "confpapers[pandas]"
p = ps[0]; p.title, p.authors, p.abstract, p.url, p.pdf, p.track, p.presentation, p.doi

cites = cp.cited_by("2106.09685", venues=["ICML", "NeurIPS"], years=2024)
refs = cp.references("Attention Is All You Need", local_only=True)
cp.similar("Denoising Diffusion Probabilistic Models", venues="CVPR", years=2024)
cp.citation_counts(ps[:20])       # sets p.citations
ms = cp.cite("reading-list.txt")  # [Match(.paper, .level, .score, .candidates)]
cp.get("10.18653/v1/2024.emnlp-main.1", "vaswani2017attention")   # KeyError for ids not stored
ps.not_in("refs.bib").append_to("refs.bib")
ps.to_zotero("Reading")
rows = cp.trend("diffusion", venues=["ICLR", "NeurIPS"])           # [(venue, year, matches, papers)]
cp.plot_trend("diffusion", "all", "2016-2026", "diffusion.svg", title_only=True)
cp.serve()
```

- Venues can be a name, a list, or `"all"`.
- `Results` also has `to_bibtex()`, `to_json()`, `to_markdown()`, `to_html()`, `links()`, `summary()` and
  `not_in_zotero()`.
- `cited_by` and `references` raise `cp.Ambiguous` (with `.candidates`) for a vague title and `cp.OverBudget` when
  a list would exceed `max_requests` (default 100; `None` for no limit) or today's credits.
- `cp.Store()` is the lower-level store, and `cp.refs`, `cp.zotero`, `cp.plot` and `cp.wiki` hold the functions
  behind each command, such as `cp.wiki.build(cp.Store(), folder, ids)` and `cp.wiki.lint(folder)`.

## Coverage and sources

| Venue | Years | Source | Abstracts |
|---|---|---|---|
| ICML | 2013+ | proceedings.mlr.press | Included |
| NeurIPS | 1987+ | proceedings.neurips.cc | `confpapers abstracts` |
| ICLR | 2013+ | iclr.cc (2013–2023), proceedings.iclr.cc (2024+) | Mostly included to 2023; 2024+ `confpapers abstracts` |
| CVPR, ICCV | 2013+ | openaccess.thecvf.com | `confpapers abstracts` |
| ECCV | 2018+ | ecva.net | `confpapers abstracts` |
| EMNLP | 2007+ | ACL Anthology | Included from 2017; none before |
| EMNLP-Findings | 2020+ | ACL Anthology | Included |

- **Tracks.** Main conference only, no workshops. NeurIPS includes its Datasets & Benchmarks track
  (`-t "datasets and benchmarks"`), called Evaluations & Datasets from 2026. EMNLP includes its demo and industry
  tracks.
- **Orals and spotlights** come from the conference schedules: NeurIPS 2013+ (not 2022), ICML 2021+, ICLR 2018+
  (not 2020; no spotlights in 2025 and 2026), CVPR 2024+ and ECCV 2024+. `confpapers status` shows the counts. If a
  schedule marks papers after you downloaded, `confpapers sync ICLR 2024 --refresh` picks the marks up and keeps
  fetched abstracts.
- **Years without proceedings** come from the conference's schedule page. When the proceedings appear, run
  `confpapers sync NeurIPS 2025 --refresh`.
- **ICLR 2013–2023** has no official bulk metadata that scripts may use, so confpapers reads iclr.cc's archive and
  schedule pages and fills in authors and abstracts from OpenAlex, arXiv and Semantic Scholar. Semantic Scholar is
  often rate-limited without a key; a free `S2_API_KEY` avoids this. ICLR 2017 depends on it most; rerun
  `confpapers sync ICLR 2017 --refresh` if it was rate-limited. A few ICLR 2019 papers whose schedule entries are
  broken are left out.
- **Abstracts** are fetched one official page per paper; a full NeurIPS year takes about 20 minutes. Progress is
  saved, so Ctrl-C and rerunning is safe.
- **DOIs** are stored for ECCV and EMNLP, where the publisher assigns them.
- **Rate limits.** Each site gets at most 4 requests a second, or less if its `robots.txt` sets a Crawl-delay.
  Paths a `robots.txt` disallows are never requested. arXiv's API is called once every 3 seconds, OpenAlex up to
  10 times a second and Semantic Scholar once a second. OpenReview and DBLP require bot checks, so they aren't used.

Thank you to arXiv for use of its open access interoperability.

## Caveats

- openaccess.thecvf.com (CVPR, ICCV) sometimes refuses every request with HTTP 403. confpapers then leaves the
  site alone for 10 minutes and says so; stored papers stay searchable and `pdf` tries arXiv instead.
- `cited-by` and `references` know only what OpenAlex knows. Its citation counts lag and can differ from Google
  Scholar's.
- arXiv PDFs are preprints and may differ from the published paper.

## Data

Everything lives in `~/.confpapers/papers.db`; set `CONFPAPERS_HOME` to move it. It's plain SQLite:

| Table | Contents |
|---|---|
| `papers` | One row per paper; `authors` is a JSON list |
| `fts` | The full-text index |
| `syncs` | What was downloaded, and when |
| `unavailable` | Venue-years with no papers online yet |
| `citing` | Cached OpenAlex lists and lookups |

The schema version is in `PRAGMA user_version`; newer releases upgrade older files in place.

```sh
sqlite3 ~/.confpapers/papers.db "SELECT venue, year, COUNT(*) FROM papers GROUP BY 1, 2"
```

## Development

```sh
uv run --group dev pytest      # offline; parsers run on trimmed copies of the real pages
```

Each venue is one function in `confpapers/sources.py` that returns `list[Paper]`. The CLI is `confpapers/cli.py`;
it imports only the standard library at startup so it starts fast.

`core/` is the optional Rust extension (PyO3 and rayon; one abi3 wheel per platform). Build it and check it
against the pure-Python matcher:

```sh
cd core && maturin develop --release && cd .. && pytest tests/test_core.py
```

Pushing a `core-vX.Y.Z` tag builds and publishes its wheels (`.github/workflows/core.yml`).

### Releasing

1. Set the new version in `pyproject.toml` and commit.
2. Push a tag with that version: `git tag v0.2.0 && git push origin v0.2.0`.

`.github/workflows/publish.yml` checks that the tag matches the version, runs the tests, builds and smoke-tests the
wheel, uploads it to PyPI through trusted publishing and creates a GitHub release. A PyPI version can't be uploaded
twice, so a fix after a release needs a new version.

## License

Apache-2.0; see `LICENSE` and `NOTICE`. Paper metadata belongs to its publishers and is downloaded from their sites
to your computer; this repository contains no paper data.
