# confpapers guide

Find, read and cite ICML, NeurIPS, ICLR, CVPR, ICCV, ECCV and EMNLP papers by venue and year, from the command
line, a local web page or Python. Paper lists come from each conference's official proceedings and are kept in a
local SQLite file with full-text search, so after the first download a search takes milliseconds.

```sh
confpapers search diffusion -v ICLR -y 2024              # downloads ICLR 2024 the first time
confpapers search '"test-time adaptation"' -v cvpr iccv eccv -y 2023-2025 --compact
confpapers search -a "Saining Xie" -v all -y 2024-2025
confpapers search "in-context learning" -v icml neurips -y 2024 -o icl.bib   # .csv .json .jsonl .md .bib .ris .html
confpapers search -v iclr -y 2024 -P oral --sort title   # ICLR 2024 orals, A to Z
confpapers cited-by "LoRA: Low-Rank Adaptation of Large Language Models" -v iclr -y 2024   # who cited it
confpapers references "Attention Is All You Need" --local   # what it cites, among stored papers
confpapers similar "Denoising Diffusion Probabilistic Models" -v cvpr -y 2024
confpapers trend "state space model" -v icml neurips iclr -y 2021-2025
confpapers pdf "sparse autoencoder*" -v icml -y 2024 -d ~/papers
confpapers cite reading-list.txt -o refs.bib             # titles, ids or a .bib file to official BibTeX
confpapers get 10.18653/v1/2024.emnlp-main.1 vaswani2017attention   # papers by DOI, URL, id or cite key
confpapers search "flow matching" -v iclr -y 2025 -n 10 --append refs.bib --zotero Reading
confpapers wiki 'sparse autoencoder*' -v icml neurips iclr -y 2023-2026   # notes for an agent's wiki, in ~/confpapers-wiki
confpapers skill --install                               # teach Claude Code to use confpapers (an Agent Skill)
confpapers serve                                         # browse everything in a local web page
confpapers sync all 2020-2026                            # download ahead of time
confpapers status                                        # what's stored
```

`confpapers COMMAND -h` lists a command's options.

## Installing

```sh
uv tool install confpapers      # or: pipx install confpapers; puts `confpapers` on your PATH
pip install confpapers          # for the Python API in a project
```

Python 3.10 or newer; the only dependencies are `requests` and `lxml`. From a checkout of this repository:
`uv tool install --editable .`. `confpapers --version` prints the installed version.

## Searching

- Words are ANDed and matched against title and abstract (`--title` for titles only), with stemming:
  `transformer` also finds "transformers".
- `=word` turns stemming off for that word: `=agentic` finds "agentic" but not "agent" or "agents".
  `=agentic*` also finds "agentically" and "AgenticOCR", `="tool use"` is an unstemmed phrase, and `-=word`
  excludes the exact word. Case and accents still don't matter.
- `"exact phrase"`, `OR`, `(a OR b) c` and prefix `token*` work. `-word`, `-"phrase"`, `--exclude WORD` and
  `a NOT b` exclude; a query that starts with `NOT x` means the same as `-x`. `NOT` after `OR` or inside
  parentheses is an error rather than a guess. Anything else, such as `chain-of-thought` or `C++`, is searched
  literally. Quote the whole query when it has phrases or exclusions:
  `confpapers search 'diffusion -video -"text to video"'`.
- A dash word is an exclusion, so `-video` doesn't mean `-v ideo`. Options with their value attached still work
  when the value can't be a word: `-vICML`, `-y2024`, `-n50`, `-Poral`, and `-a` followed by a capital letter
  (`-aKaiming`; `-attention` excludes "attention"). Otherwise put a space after the option.
- `-a` matches one person in any order; initials (`-a "K. He"`) and missing middle names are fine. Case and
  accents don't matter. Repeat it for papers by all of them: `-a "Aaron Lou" -a "Meihua Dang"`.
- `-v` takes venue names (`neurips`, `nips`, `emnlp-findings`, `all`); `-y` takes `2024`, `2020-2023` or
  `2019,2022-2024`, up to next year. `-t` picks a track (`main`, `demo`, `industry`, `"datasets and benchmarks"`).
- `-P oral spotlight` keeps papers presented as orals or spotlights, where the conference schedule says so.
- `--sort relevance|year|oldest|title`. Relevance is the default; without a query, newest first. With
  relevance, a paper titled exactly as the query (or as a `"phrase"` in it) comes first, then titles that start
  with it, so `confpapers search "Segment Anything"` puts that paper on top.
- Results print 25 at a time; `-n` changes that, `--offset N` skips the first N (to page through them), and
  `-o file` exports all matches.
- Ligatures and letters in math or full-width fonts, common in titles extracted from PDFs, are stored as plain
  letters, so `unified` finds "Uniﬁed" and `l1` finds "ℓ1".
- `--explain` first lists, on stderr, the words each query term matched in scope with how many papers have each
  (`transformer: transformer (812), transformers (301), ...`), and how to match only one of them (`=transformer`).
  `trend` takes it too.
- A query of `-` is read from stdin (`similar -` reads the text there), so `pbpaste | confpapers similar -` works.
- When nothing matches and the output isn't a terminal, `search` exits with status 1, as grep does, so scripts
  can tell.
- If you name both venues and years, anything missing is downloaded first. Otherwise only what's already
  stored is searched. If one download fails, the rest is still searched. A venue-year with no papers online
  yet is remembered and not asked for again for a day (a week for years two or more back); `sync --refresh`
  checks again at once.
- When some papers in scope have no abstract stored, only their titles can match, and the tool says so.
  `confpapers abstracts -v CVPR -y 2024` fetches them, or `search ... --abstracts` just for the papers shown.

## Reading results

On a terminal each paper is a card: venue and year (plus oral/spotlight and track), title, authors with the
one you searched for in bold, an abstract snippet around your query words, and links. `--compact` prints one
line per paper (with the URL on a second line where the terminal can't make links clickable); `--full` prints
whole abstracts, every link with its URL, and the BibTeX key.

- Links are the paper's own fields (proceedings page, PDF, OpenReview, arXiv, DOI) plus code, project and data
  URLs the authors put in the abstract. The Google Scholar, Semantic Scholar and arXiv links are title searches.
- Titles and links are clickable in terminals that support it (iTerm2, Ghostty, kitty, WezTerm, VS Code,
  Windows Terminal, VTE-based ones). Cards and `--full` print the paper's URL in plain text too; `--compact`
  makes the title the link, or prints the URL under it.
- Text from the sites is printed and exported without control or bidi characters, so a paper's title or link
  can't move the cursor or disguise a URL.
- Piped output is plain and stable. `--color always|never|auto` overrides; so do `NO_COLOR`, `FORCE_COLOR` and
  `FORCE_HYPERLINK=1/0` (e.g. inside tmux, which drops links unless configured to pass them through).
- `-o list.html` writes a self-contained page (light and dark, a filter box, abstracts, Copy BibTeX);
  `-o list.md` a numbered Markdown reading list; `.bib` BibTeX with each venue's proceedings name; `.ris` for
  Zotero/EndNote; `.csv`, `.json`, `.jsonl` for data; `.txt` plain cards. `-f FORMAT` without `-o` prints that
  format instead, and so does `-o -`: every match, on stdout.
- `-f json` is a plain array and `-f jsonl` one object a line, with `venue`, `year`, `track`, `title`, `authors`,
  `abstract`, `url`, `pdf`, `id` (and `presentation` or `citations` when known), plus `doi`, `cite_key` (the
  BibTeX key the paper gets on its own), `code` (code links from the abstract) and `has_abstract`.
- BibTeX keys look like Google Scholar's: first author's last name, year and first title word of four or more
  letters that isn't filler such as "towards" (`vaswani2017attention`). A key depends only on its own paper.
  When two papers in one file would share a key, both take their next title words, up to three
  (`lee2024learningthings`, `lee2024learningother`); only papers whose first three such words are the same get
  `b`, `c`, ... `confpapers get` accepts these keys back.

## Citations

```sh
confpapers cited-by "Deep Complex Networks"                       # every citing work, most cited first
confpapers cited-by 2106.09685 -v iclr neurips -y 2024            # only citing papers from those conferences
confpapers cited-by 10.1145/3065386 -q "medical" --sort year      # DOI; citing papers mentioning "medical"
confpapers references "LoRA: Low-Rank Adaptation of Large Language Models" -o refs.bib
confpapers search "state space" -v icml -y 2024 --citations       # add times-cited to search results
```

- The paper can be a title, DOI, arXiv id or URL, or an OpenAlex id (`W…`). If the title is vague, the
  closest matches are listed with their ids so you can pick one. If OpenAlex has the preprint and the
  published version as separate records, they are combined.
- Citations and references come from [OpenAlex](https://openalex.org). Papers that are in your local store show
  up under their conference name and official link: `-v/-y` keeps only those, and `--local` keeps papers from
  any stored conference. Everything else (journals, arXiv, other conferences) appears under OpenAlex's venue
  name. Citing papers are matched to stored ones by title, by official link (proceedings page or DOI), or by a
  near-identical title with shared authors.
- `-y 2024` also narrows the download to citing works from 2023–2024 (a preprint can come a year early).
  Example: LoRA has 8,322 citing works from 2023–2024 in OpenAlex; fetching them took 42 requests, and 176 of
  them are ICLR 2024 papers, including all 12 stored ICLR 2024 papers with LoRA in the title.
- Budget: without a key, OpenAlex gives each network 1,000 credits a day, shared with everyone on it. Each 200
  citing works cost one credit, a reference list one credit per 100 references, and looking up the paper
  10 (once; it's cached). Without a key at most 10,000 citing works per query can be fetched (the most cited); the tool says when a
  list was cut short. A list that would take more than `--max-requests` (default 100) is refused up front, with
  the number it needs. A free key (`OPENALEX_API_KEY`) gives 10x the daily budget and lists past 10,000.
- Lists and lookups are cached in the store (compressed, kept 7 days, at most 50 MB; `--refresh` to refetch),
  so trying other filters on the same paper is free.
- `--citations` on `search` and `similar` adds each shown paper's citation count from OpenAlex's autocomplete,
  which costs no credits (one or two requests per paper, cached 7 days). Without a network the papers are still
  shown, with one warning line instead of the counts.
- A host that can't be reached at all (no network, a proxy that doesn't answer) gets one quick retry and is
  then reported in one line, such as `can't reach api.openalex.org (no network connection?)`; after three
  such failures it isn't tried again for a minute.
- Matching a long citing list against a full store takes about a second in Python. The optional `confpapers-core`
  package (`pip install confpapers-core`, prebuilt for Linux, macOS and Windows) does the same matching in Rust
  on every core, 10–20x faster, with identical results; confpapers uses it when it's installed.
  `CONFPAPERS_PURE=1` turns it off.

## Similar papers and trends

`confpapers similar` takes a stored paper's title or id, or any text such as your own abstract, and lists the
papers sharing its most distinctive words (the title counts most). It says which stored paper it matched. If
that paper has no abstract stored, it reads it from the paper's official page first (one request), since a title
alone is a weak signal.

`confpapers trend QUERY` prints a table of matching papers and their share of each venue-year, a column per venue
(`-o trend.csv` for a spreadsheet; `-f json` or `-o trend.json` for venue, year, matches, papers and share). It takes the same filters as `search`. Venues without stored abstracts can
only match on titles, which makes them look smaller; `--title` compares like with like.

```sh
confpapers trend diffusion -v all -y 2016-2026 --title --plot diffusion.png
```

`--plot` saves a chart: the topic's share of all papers per year with a headline number, and a small chart per
venue on the same scale (.svg, .png or .html; `--theme light`, `--count`). With no file name it saves
`trend-<query>.svg` here; `--open` opens it. A .png needs Chrome, Chromium, Edge or Brave installed.

## Browsing in a web page

`confpapers serve` opens a local page for searching what you've downloaded. It has the same query syntax as
`search`, venue/year/author/track filters and sorting, a matches-per-year grid (counts or % of papers), and
per-paper links, abstracts, Copy BibTeX and Similar papers. It exports all matches in any format. The URL
holds the search, so bookmarks work. Keys: `/` search, `j`/`k` move, `o` abstract, `p` PDF, `b` BibTeX,
`s` similar. It works offline and only listens on this computer (`-p` port, default 8765; `--no-browser`;
`--host 0.0.0.0` opens it to your network, with a warning). The one
thing that goes online is the "Fetch missing abstracts" button, which reads the shown papers' official pages like
`confpapers abstracts`. Exports are written as they're read, so even all 139,000 papers of a full store as JSON
took under 80 MB of memory in a test; an HTML export holds at most 10,000 papers.

Tick papers (or press `x`), then **Add to: Zotero** saves them, or every match, to a collection picked from the
app's list. It leaves out papers already in your library when Zotero 7's local API is on, and asks before adding
more than 500. **Add to: Wiki** writes notes for them into your wiki (the one `confpapers wiki` uses, see below)
or into any folder given with `--wiki DIR` (repeatable), and only into those: the page never takes a folder from
the browser. Both work only from this computer: with `--host 0.0.0.0` they're off.

```sh
confpapers serve --wiki ~/notes/diffusion-wiki
```

## PDFs

`confpapers pdf QUERY -v ... -y ... -d DIR` downloads the first 25 matches (`-n` for more) from the proceedings
sites. It needs at least a query, an author, a venue or a year. When there is no official PDF a script may fetch (OpenReview, which hosts ICLR 2017–2023 and
not-yet-published years, only serves browsers) or the site refuses, it looks for the paper on arXiv and saves
that version as `..._arXiv.pdf`, labelled "arXiv version; may differ from the camera-ready". arXiv PDFs are
downloaded 15 s apart, as arxiv.org's robots.txt asks. `--no-arxiv` skips that. Anything still missing is listed
with its link to open in a browser. Files already in the folder are skipped, so rerunning is cheap.

## References and Zotero

```sh
confpapers cite reading-list.txt -o refs.bib            # one title, id, DOI, URL or arXiv id a line
confpapers cite old.bib --strict -o clean.bib           # a .bib file; each entry keeps its key
confpapers cite - -v neurips -y 2017                    # the list on stdin; titles matched in NeurIPS 2017 only
confpapers get ICLR-2024/19281 2106.09685 hu2022lora    # stored id, arXiv id, cite key
confpapers search "flow matching" -v iclr -y 2025 --not-in refs.bib --append refs.bib
confpapers similar "Consistency Models" -v icml -y 2024 --zotero "Reading/Generative"
confpapers search -a "Yang Song" -v all -y 2023-2025 --not-in-zotero --zotero
confpapers zotero                                       # can papers reach Zotero, and how
```

`confpapers cite FILE` matches each line of a text file, or each entry of a .bib file, to a stored paper, and
prints BibTeX with each venue's official details (`-o refs.bib` to write it, `-f json` and the other formats
too). Lines starting with `#` or `%` are skipped, and list markers and quotes are removed.

- **Exact**: the same title ignoring case, accents, punctuation and LaTeX markup (but not `+`, `#` or Greek
  letters: "Hyperbolic Neural Networks" and "...++" are different papers), or the same stored id, DOI, paper
  URL, arXiv id (where the store links it) or cite key. When several stored papers have the title, the earliest
  is used and the others are named on stderr.
- **Close**: a near-identical title (a typo, a plural, a missing or extra subtitle when only one stored paper
  fits, or a .bib entry's title within a word of a paper with half the same authors). Close matches are used
  and listed on stderr with their score, so you can check them; `--strict` leaves them out.
- **Not found**: listed on stderr with the likeliest papers (`maybe [ICLR 2022] LoRA: Low-Rank ...`). A wrong
  paper is never given as exact; "Generative Adversarial Networks" isn't taken for "Generative Adversarial
  Nets" (it is listed as a maybe).
- It ends with a count on stderr, `38 exact, 2 close, 1 not found`, and exits with status 1 if anything wasn't
  found (with `--strict`, close matches count as not found). `-v`/`-y` limit which papers titles can match.
- Entries from a .bib file keep their own keys, so `\cite{...}` in your paper still works. Only the local store
  is read; hundreds of titles take about a second against a full store.

`confpapers get ID...` prints stored papers by id (as in `-f json`), DOI (`10.…`, `doi:…` or a doi.org link),
official paper URL (proceedings page or PDF, ACL Anthology, OpenReview, neurips.cc), arXiv id or URL (where the
store links the paper), or a key confpapers writes (`vaswani2017attention`, when only one stored paper has it).
`-` reads them from stdin, one a line. Ids it can't find are listed on stderr and the exit status is 1.

On `search`, `similar`, `get` and `cite`:

- `--append refs.bib` adds the papers the file doesn't have yet (no entry with the same DOI, title or link) at
  its end, under keys the file doesn't use, and says `added 3 to refs.bib (2 already there)`. The rest of the
  file is kept byte for byte (line endings too); it's written to a temporary file first, and created if
  missing.
- `--not-in refs.bib` leaves out papers the file already has; repeat it for several files.
- `--zotero [COLLECTION]` saves the papers to Zotero, with title, authors, date, proceedings title, publisher,
  DOI, URL, abstract and a link to the PDF. Put it last, or give a collection, since a word after it is taken as
  the collection name.
- `--not-in-zotero` leaves out papers your Zotero library already has (same DOI, title or URL). With `--zotero`,
  only the new ones are saved.
- `--zotero` saves at most 500 papers unless you add `--yes` or limit them with `-n`, so a stray
  `search diffusion -o all.json --zotero` can't flood your library.

These apply to the papers shown or written: the first 25 by default, `-n` of them, or all with `-o`.

**Zotero, two ways.** Without any setup, papers go to the Zotero app running on your computer, the way the
browser connector saves them: into the collection selected in Zotero, or the one you name (`Reading`, or
`Thesis/Chapter 2` for a subcollection; it must exist). With an API key (`ZOTERO_API_KEY`, made at
zotero.org/settings/keys with write access), papers go to your zotero.org library instead, which works without
the app and creates a missing collection. `ZOTERO_LIBRARY_ID` (and `ZOTERO_LIBRARY_TYPE=group`) picks another
library. Requests to zotero.org respect its rate limits and back-off headers and go through your proxy if one is
set; the app on your computer is always asked directly.

`--not-in-zotero` reads the library through Zotero 7's local API, which is off until you turn on Settings →
Advanced → "Allow other applications on this computer to communicate with Zotero", or through zotero.org when
`ZOTERO_API_KEY` is set. `confpapers zotero` checks each way without changing anything and says what to fix.

## Research wiki for agents

confpapers can be the source layer of a markdown wiki that a coding agent keeps (Karpathy's "LLM wiki"): it
supplies the parts that must be exact (official records, offline search, BibTeX) and the agent writes the prose.
The notes are plain markdown with Obsidian-style properties, so the wiki can live in one of your Obsidian vaults.

```sh
confpapers wiki 'sparse autoencoder*' -v icml neurips iclr -y 2023-2026   # every match (-n N: the best N)
confpapers similar ICLR-2025/42ef3308c230942d223c411adf182c88 -n 10 -f jsonl | confpapers wiki --id -
confpapers wiki --abstracts              # fetch the wiki's missing abstracts, refresh its notes
confpapers wiki --lint                   # what to fix, one per line; exit status 1 if anything
confpapers wiki --vault Research --set-default --open   # in an Obsidian vault from now on, and open it
confpapers skill --install               # the Agent Skill, into ./.claude/skills/confpapers/
```

`confpapers wiki` takes a query with the filters of `search` (every match, up to 1,000; `-n N` adds the best N), or
`--id` with ids (`--id -` reads ids, or the output of `-f json` or `-f jsonl`, from stdin). With neither it just
refreshes the wiki.

**Which wiki.** The first of these that applies, named on stderr first thing in every run (`wiki:
~/confpapers-wiki`):

1. `--dir DIR`.
2. `--vault NAME`: the `confpapers/` folder of the Obsidian vault whose folder is called NAME (any case), so the
   wiki never mixes with your own notes; `--vault NAME/some/folder` for another folder in it, `--vault` alone
   when you have one vault. The vaults come from Obsidian's own list (`obsidian.json`); with no match, or
   several, they're listed and the exit status is 2. Nothing in `.obsidian/` is read or written.
3. The wiki the current folder is in, or one of its parents, as git finds a repository: a folder whose
   `index.md` starts with the line confpapers writes there. An agent working inside the wiki needs no option.
4. `$CONFPAPERS_WIKI`.
5. The default saved with `--set-default` (with `--dir` or `--vault`), kept in `~/.confpapers/config.json`
   (under `$CONFPAPERS_HOME` if set).
6. `~/confpapers-wiki`.

`--open` then shows the wiki in Obsidian (`obsidian://open?path=…/index.md`). A folder that isn't in a vault yet
isn't opened; in Obsidian choose "Open folder as vault" and pick it once, or use `--vault`.

It writes:

- `papers/<key>.md`: a note per paper, named by its BibTeX key (as `-o refs.bib` would name it; kept on later
  runs). Properties (id, title, aliases, authors, venue, year, track, presentation, doi, url, pdf, code,
  cite_key, tags), then the abstract, links and "Similar papers": the closest papers in the wiki as `[[links]]`,
  then the closest stored papers not in it yet, with their ids, to add next (`--similar K`, default 5 of each).
  The title is an alias, so `[[Attention Is All You Need]]` links to the note.
- `index.md`: the wiki's pages and its papers by venue and year, orals and spotlights marked.
- `refs.bib`: an entry per note, under the note's name.
- `log.md`: append-only; each run adds a dated `ingest` entry.
- `AGENTS.md` and `CLAUDE.md`, only if missing: the conventions the agent follows (layout, how to find, add and
  cite papers, lint). CLAUDE.md imports AGENTS.md, so Claude Code and Codex read the same rules.

What it leaves alone: `wiki/`, where the agent's own pages go, is never written. A note whose text (or one of
confpapers' own properties) was edited is never rewritten; properties, tags and aliases you add, in Obsidian or
by hand, don't count as edits and are kept when the note is refreshed. `AGENTS.md`, `CLAUDE.md` and earlier log
entries are never changed. In `refs.bib`, entries with other keys (added by hand or with `get --append`) are kept
as written, but the notes' own entries are rewritten from the store on every run, so edits to them are lost.
A folder whose `index.md` confpapers didn't write is refused. Rerunning refreshes the unedited notes (their
"Similar papers" lists grow with the wiki), `index.md` and `refs.bib`. An id that isn't stored, or a search that
matches nothing, makes the exit status 1.

`--lint` checks that every `[[link]]` resolves (to a path, a file name or an alias, as Obsidian resolves them),
every `\cite{key}` and `[@key]` outside papers/ is in refs.bib, every page in wiki/ but `wiki/overview.md` is
linked from another page, and every note is unedited and its paper still stored, and prints `path:line: problem`
lines. Nothing goes online but first downloads of venue-years and `--abstracts`; 500 papers take about a second.
In Python: `cp.wiki.locate()` gives the wiki's folder as above, `cp.wiki.build(cp.Store(), folder, ids)` returns
what it did and `cp.wiki.lint(folder)` the problems.

`confpapers skill` prints SKILL.md, an Agent Skill that teaches Claude Code (and other agents that read skills)
the commands, the JSON records, the title-only caveat and the rule to cite only what confpapers returned.
`--install [DIR]` writes it to `DIR/.claude/skills/confpapers/SKILL.md` (DIR defaults to the current folder),
`--user` to `~/.claude/skills/confpapers/SKILL.md` for every project.

## Working offline

`confpapers --offline COMMAND` (or `CONFPAPERS_OFFLINE=1`) never uses the network: everything works from the
store. Venue-years that aren't downloaded are skipped with one line (`offline: skipped ICML 2026, not
downloaded`), `--citations` and `--abstracts` say they were skipped, `cited-by` and `references` use their
7-day cache or say they can't, and `sync`, `pdf` and `abstracts` stop with an error. `--zotero` still reaches
the Zotero app on your computer, but not zotero.org.

```sh
confpapers --offline search diffusion -v iclr neurips -y 2024 -n 5
```

## Python

```python
import confpapers as cp

ps = cp.papers("ICLR", "2022-2024", query="diffusion -video")      # Results: a list of Paper
ps = cp.papers(["CVPR", "ECCV"], 2024, author="Kaiming He", presentation="oral", abstracts=True)
ps.show()                         # cards in the terminal; in Jupyter, ps on its own renders a table
ps.save("diffusion.html")         # or .bib .ris .csv .json .jsonl .md .txt
df = ps.to_df()                   # pandas, if installed
p = ps[0]; p.title, p.authors, p.abstract, p.url, p.pdf, p.track, p.presentation, p.doi
cp.paper_links(p)                 # [(label, url)]: paper, PDF, OpenReview, arXiv, DOI, code, title searches

cites = cp.cited_by("2106.09685", venues=["ICML", "NeurIPS"], years=2024)  # p.citations = times cited
refs = cp.references("Attention Is All You Need", local_only=True)
cp.similar("Denoising Diffusion Probabilistic Models", venues="CVPR", years=2024)
cp.citation_counts(ps[:20])       # sets p.citations
ms = cp.cite("reading-list.txt")  # or a list of titles/ids, or a .bib path: [Match(.paper, .level, .score, .candidates)]
cp.get("10.18653/v1/2024.emnlp-main.1", "vaswani2017attention")   # Results; KeyError for ids not stored
ps.not_in("refs.bib").append_to("refs.bib")                        # only the new papers, under new keys
ps.to_zotero("Reading")           # the Zotero app, or zotero.org with ZOTERO_API_KEY; ps.not_in_zotero()
rows = cp.trend("diffusion", venues=["ICLR", "NeurIPS"])           # [(venue, year, matches, papers)]
cp.plot_trend("diffusion", "all", "2016-2026", "diffusion.svg", title_only=True)   # or .html, .png
# venues can be a name, a list, or "all"; cp.plot has the chart functions (trend_svg, save_trend)
cp.serve()                        # the web page
```

`papers`, `cited_by`, `references`, `similar` and `get` return `Results`, a list with `show()`, `save()`,
`to_df()`, `to_bibtex()`, `to_json()`, `to_markdown()`, `to_html()`, `links()`, `summary()`, `not_in(bib)`,
`append_to(bib)`, `to_zotero(collection)` and `not_in_zotero()`. `cp.refs` has the pieces behind `cite`
(`resolve`, `get`, `read_bib`, `missing`, `append_bib`) and `cp.zotero` the Zotero ones (`save`, `missing`,
`status`); both read only the store or Zotero, never the conference sites. `cited_by` and `references` raise
`cp.Ambiguous` (with `.candidates`) for a vague title and `cp.OverBudget` when a list would take more than
`max_requests` (default 100; `None` for no limit) or more credits than are left today. `cp.Store()` gives the
lower-level store (`search`, `count`, `trend`, `explain`, `similar`, `by_ids`, `fetch_abstracts`);
`Store().explain("transformer")` gives the words each query term matched, with counts, as `--explain` prints.

## Coverage and sources

| Venue | Years | Source | Abstracts |
|---|---|---|---|
| ICML | 2013+ | proceedings.mlr.press (BibTeX) | included |
| NeurIPS | 1987+ | proceedings.neurips.cc | `confpapers abstracts` |
| ICLR | 2013+ | iclr.cc archives and schedules (2013–2023), proceedings.iclr.cc (2024+) | most to 2023 (see below); 2024+ `confpapers abstracts` |
| CVPR, ICCV | 2013+ | openaccess.thecvf.com | `confpapers abstracts` |
| ECCV | 2018+ | ecva.net | `confpapers abstracts` |
| EMNLP | 2007+ | ACL Anthology | included from 2017; earlier years have none |
| EMNLP-Findings | 2020+ | ACL Anthology | included |

- **Tracks.** Main-conference papers only, no workshops. NeurIPS keeps its Datasets & Benchmarks track
  (`-t "datasets and benchmarks"`; renamed Evaluations & Datasets in 2026, `-t "evaluations and datasets"`; for
  2025 and 2026 it comes from the conference site's own track lists, as the schedule doesn't mark it) and EMNLP
  its demo and industry tracks; `-t` filters on them. Findings of EMNLP is a separate venue.
- **Oral/spotlight** comes from each conference's schedule pages, where they mark it: NeurIPS 2013+ (not
  2022), ICML 2021+, ICLR 2018+ (not 2020, which was virtual; 2025 and 2026 marked none), CVPR 2024+ and ECCV
  2024+. NeurIPS and ICML 2026 spotlights come from the conference site's own list of spotlights, since their
  schedules don't mark them. `confpapers status` shows the counts per venue-year. If a schedule marks papers after you downloaded the venue-year,
  `confpapers sync ICLR 2024 --refresh` picks the marks up (abstracts you fetched are kept, and so are marks if
  the schedule can't be read).
- **Years without proceedings yet** (e.g. a conference that just happened) come from the conference's own
  schedule page. When the proceedings appear, run `confpapers sync NeurIPS 2025 --refresh`. `status` shows
  which source each year came from.
- **ICLR 2013–2023** has no official bulk metadata that scripts may use, so the tool reads iclr.cc's
  archive and schedule pages. Missing authors and abstracts are then filled from
  [OpenAlex](https://openalex.org), arXiv and, failing those, [Semantic Scholar](https://www.semanticscholar.org),
  matching on title. Without an API key Semantic Scholar is often rate-limited; when it is, `sync` says what's
  missing and how to retry. Set `S2_API_KEY` (free) to avoid that.
  - iclr.cc's 2018 schedule credits papers to the wrong people, so 2018 authors come from OpenAlex and
    each paper's own iclr.cc page, which is correct.
  - ICLR 2017 has no per-paper pages, so authors and abstracts that OpenAlex lacks depend on Semantic
    Scholar: `confpapers sync ICLR 2017 --refresh` when it isn't rate-limiting.
  - Some ICLR 2019 schedule cards on iclr.cc show another event's data (titles such as "Coffee Break"). Their
    titles are recovered from arXiv by matching the authors; the few that can't be are left out.
- **Abstract fetching** reads one official page per paper, at most 4 requests a second per site (a full
  NeurIPS year takes about 20 minutes), and also fills in missing authors. It saves as it goes, so Ctrl-C and
  rerunning is fine.
  PDF-extraction codes such as `(cid:173)` are removed from abstracts, and so are a leading "Abstract:" label
  and LaTeX text formatting that some sources leave in (`\emph{...}`, `\textbf{...}`, `\%`; `\cite{...}` is
  dropped). Math such as `$O(n \log n)$` is kept.
- **DOIs** are stored as the publishers give them: ECCV (Springer) and EMNLP (ACL Anthology; 2026 DOIs have no
  `v1/`, as the Anthology now assigns them).
- **Downloads.** Different sites download at the same time; each site gets at most 4 requests a second, or
  less if its `robots.txt` sets a Crawl-delay (arxiv.org asks for 15 s). Pages a site's `robots.txt` disallows
  are never requested. The documented APIs are paced by their own terms instead: arXiv's API one call every
  3 s, OpenAlex 10 a second, Semantic Scholar 1 a second.
- Not covered: ECCV before 2018 (Springer only), ICML before 2013 (not on PMLR), EMNLP before 2007.
- The conference sites' `robots.txt` disallows `/static`, where their bulk JSON lives, so this tool never
  reads from it (robots.txt rules are checked before every request). OpenReview and DBLP require bot checks, so they aren't used either.
- Thank you to arXiv for use of its open access interoperability.

## Caveats

- **A site can refuse requests.** openaccess.thecvf.com (CVPR, ICCV) sometimes answers every request with
  HTTP 403. The tool then leaves that site alone for 10 minutes and says so once. A "slow down" answer (429
  or 503) pauses every request to that site for as long as it asks (up to a minute; longer, and the site is
  left alone for that long, at most 10 minutes). While a site refuses, its listings and abstracts
  can't be downloaded until it answers again (what's stored keeps working), and `pdf` tries arXiv instead.
- Searches over venue-years without stored abstracts (NeurIPS, CVPR, ICCV, ECCV and ICLR 2024+ until you
  fetch them, EMNLP before 2017) only see titles.
- `cited-by` and `references` only know what OpenAlex knows; its citation counts lag a little and can differ
  from Google Scholar's.
- arXiv PDFs are preprints and may differ from the published paper.

## Data

Everything lives in `~/.confpapers/papers.db` (set `CONFPAPERS_HOME` to move it). It's plain SQLite: table
`papers` (`authors` is a JSON list, `tkey` a normalised title for matching), full-text index `fts`, `syncs`
(what was downloaded when), `unavailable` (venue-years with no papers online yet, and when that was checked),
and `citing`, the cache of OpenAlex lists and lookups. The schema version (3) is in
`PRAGMA user_version`, and newer versions upgrade older files in place: version 3 rewrote stored titles,
authors and abstracts with plain letters for ligatures and the abstract cleanup above, re-indexing only the rows
that changed. It runs in WAL mode, so
`papers.db-wal` and `papers.db-shm` files appear while it's open.

```sh
sqlite3 ~/.confpapers/papers.db "SELECT venue, year, COUNT(*) FROM papers GROUP BY 1, 2"
```

## License

Apache-2.0; see `LICENSE` and `NOTICE`. Paper metadata belongs to its publishers and is downloaded from their
sites to your computer; this repository contains no paper data.

## Development

```sh
uv run --group dev pytest      # offline tests; parsers run on trimmed copies of the real pages
```

Each venue is one function in `confpapers/sources.py` that returns `list[Paper]`. The command line is
`confpapers/cli.py`; it imports only the standard library up front so it starts instantly.

`core/` is the optional Rust extension (PyO3 and rayon; one abi3 wheel per platform covers Python 3.10+). To
build and test it: `cd core && maturin develop --release && cd .. && pytest tests/test_core.py`, which checks it
against the pure-Python matcher. Tagging `core-vX.Y.Z` builds the wheels and publishes them
(`.github/workflows/core.yml`).

To release confpapers itself, set the new version in `pyproject.toml`, commit, and push a tag with that version:
`git tag v0.2.0 && git push origin v0.2.0`. `.github/workflows/publish.yml` checks that the tag and the version
agree, runs the tests, builds, installs the wheel on its own to try it, uploads it to PyPI through trusted
publishing (no token) and makes a GitHub release with the files. A PyPI version can't be uploaded twice, so a
fix after a release needs a new version.
