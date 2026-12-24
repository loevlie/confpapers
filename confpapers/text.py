"""Text helpers: title normalisation, LaTeX clean-up, name handling."""
from __future__ import annotations

import html
import functools
import re
import unicodedata

_COMBINING = {
    '"': "\u0308", "'": "\u0301", "`": "\u0300", "^": "\u0302", "~": "\u0303", "=": "\u0304",
    ".": "\u0307", "u": "\u0306", "v": "\u030c", "H": "\u030b", "c": "\u0327", "r": "\u030a",
    "k": "\u0328", "d": "\u0323", "b": "\u0331",
}
_LETTERS = {
    "ss": "ß", "o": "ø", "O": "Ø", "l": "ł", "L": "Ł", "ae": "æ", "AE": "Æ", "oe": "œ",
    "OE": "Œ", "aa": "å", "AA": "Å", "dj": "đ", "DJ": "Đ", "i": "i", "j": "j",
}
# Symbol accents (\'e, \"{o}) may touch the letter; letter accents (\c{c}, \v s) may not,
# otherwise \cite or \url would be read as an accent.
_ACCENT = re.compile(
    r"\\(?:([\"'`^~=.])\s*(?:\{\s*(\\?[A-Za-z])\s*\}|(\\?[A-Za-z]))"
    r"|([uvHcrkdb])(?:\s*\{\s*(\\?[A-Za-z])\s*\}|\s+([A-Za-z])))"
)
_LETTER = re.compile(r"\\(" + "|".join(sorted(_LETTERS, key=len, reverse=True)) + r")(?![A-Za-z])\s?")


def squash(s: str) -> str:
    return re.sub(r"\s+", " ", s or "").strip()


def norm_title(s: str) -> str:
    """Key for comparing titles across sources: lowercase ASCII letters and digits only."""
    s = unicodedata.normalize("NFKD", html.unescape(s)).lower()
    key = re.sub(r"[^a-z0-9]", "", s)
    return key or squash(s)


# Compatibility forms that are the same letters in another shape: ligatures (ﬁ), font variants (ℓ, 𝑁), full and
# half width forms (Ａ) and Arabic positional forms. Superscripts, subscripts and circled digits aren't among them.
_PLAIN_TAGS = {"<compat>", "<font>", "<wide>", "<narrow>", "<initial>", "<medial>", "<final>", "<isolated>"}


@functools.lru_cache(maxsize=4096)
def _plain_char(c: str) -> str:
    plain = unicodedata.normalize("NFKC", c)
    return plain if plain.isalnum() and unicodedata.decomposition(c).split(" ")[0] in _PLAIN_TAGS else c


def plain_letters(s):
    """Letters and digits written as a ligature, in a math font or full width, as the plain ones: 'Uniﬁed' ->
    'Unified', 'ℓ1' -> 'l1', 'Best-of-𝑁' -> 'Best-of-N'. Only letters and digits become letters and digits, so words
    split where they did before; superscripts, subscripts and symbols (n², xₜ, ™) are kept as they are."""
    if not s or s.isascii() or unicodedata.is_normalized("NFKC", s):
        return s
    return re.sub(r"[^\x00-\x7f]", lambda m: _plain_char(m[0]), s)


_ABSTRACT_LABEL = re.compile(r"\s*(?:(?i:abstract)\s*(?:[:.—–]|-+\s)|ABSTRACT\s)\s*")


# Math, which is left as written: $...$, $$...$$, \(...\), \[...\].
_MATH_SPAN = re.compile(r"\$\$.+?\$\$|(?<!\\)\$[^$]+?(?<!\\)\$|\\\(.+?\\\)|\\\[.+?\\\]", re.S)
_STYLED = re.compile(r"\\(?:emph|text(?:it|bf|sc|tt|rm|sf|sl|up|md|normal)|underline|mbox|url)\s*\{([^{}]*)\}")
_FONT = re.compile(r"\{\\(?:em|it|bf|sc|tt|rm|sf|sl)(?![A-Za-z])\s*([^{}]*)\}|\\(?:em|it|bf|sc|tt|rm|sf|sl)(?![A-Za-z])\s*")
_CITE = re.compile(r"\s*\\cite[pt]?\*?\{[^{}]*\}")
_TEX_SYMBOLS = {"textemdash": "—", "textendash": "–", "textquoteleft": "‘", "textquoteright": "’",
                "textquotedblleft": "“", "textquotedblright": "”", "textellipsis": "…", "ldots": "…", "dots": "…",
                "textbullet": "•", "textdegree": "°", "texttimes": "×", "textasciitilde": "~"}
_TEX_SYMBOL = re.compile(r"(\s?)\\(" + "|".join(_TEX_SYMBOLS) + r")(?![A-Za-z])(\{\})?(\s*)")


def _symbol(m: re.Match) -> str:
    # TeX eats the spaces after a command word; keep one if there was one before it ("a \textemdash b": "a — b").
    return m[1] + _TEX_SYMBOLS[m[2]] + (m[4] if m[3] else " " if m[1] and m[4] else "")


def plain_latex(text: str) -> str:
    """LaTeX text formatting outside math as plain text: \\emph{x}, \\textbf{x}, {\\it x}, \\url{x} -> x;
    ``quotes'' -> “quotes”; \\textemdash, \\ldots -> —, …; \\%, \\&, \\_ -> %, &, _; \\cite{...} dropped.
    Math ($x<y$, $\\alpha$) and other commands are left as they are."""
    if "\\" not in text and "``" not in text:
        return text
    maths: list[str] = []
    text = _MATH_SPAN.sub(lambda m: f"\x00{maths.append(m[0]) or len(maths) - 1}\x00", text)
    text = _CITE.sub("", _TEX_SYMBOL.sub(_symbol, text))
    while (styled := _STYLED.sub(r"\1", text)) != text:  # innermost first: \textbf{\emph{x}}
        text = styled
    text = _FONT.sub(lambda m: m[1] or "", text)
    text = re.sub(r"\\+([%&_#])", r"\1", text).replace("\\ ", " ")
    text = re.sub(r"``(.+?)(?:''|\")", r"“\1”", text, flags=re.S)
    return re.sub("\x00(\\d+)\x00", lambda m: maths[int(m[1])], text)


def clean_abstract(s):
    """An abstract without a leading "Abstract:" label (or "Abstract.", "Abstract —", "ABSTRACT ") and with LaTeX text
    formatting written as plain text (plain_latex). Abstracts that start with the word itself ("Abstract reasoning
    ...", "Abstractive summarization ...") keep it."""
    m = _ABSTRACT_LABEL.match(s or "")
    return plain_latex(s[m.end():] if m else s) if s else s


def _accent(m: re.Match) -> str:
    mark = m[1] or m[4]
    letter = (m[2] or m[3] or m[5] or m[6]).lstrip("\\")
    return unicodedata.normalize("NFC", letter + _COMBINING[mark])


def delatex(s: str) -> str:
    """Turn BibTeX-escaped text into Unicode, leaving $math$ untouched."""
    parts = re.split(r"((?<!\\)\$[^$]*(?<!\\)\$)", s)
    for i in range(0, len(parts), 2):
        t = _LETTER.sub(lambda m: _LETTERS[m[1]], _ACCENT.sub(_accent, parts[i]))
        t = re.sub(r"\\([&%$#_])", r"\1", t).replace("``", '"').replace("''", '"')
        t = re.sub(r"\\[A-Za-z]+\s*\{([^{}]*)\}", r"\1", t)  # \textsc{Foo} -> Foo
        parts[i] = re.sub(r"(?<!\\)[{}]", "", t)
    return squash("".join(parts))


def bib_names(s: str) -> list[str]:
    """'Last, First and Last, First' -> ['First Last', ...]"""
    out = []
    for name in re.split(r"\s+and\s+", squash(s)):
        parts = [p.strip() for p in name.split(",") if p.strip()]
        if parts:
            out.append(" ".join(parts[1:] + parts[:1]))
    return out


def parse_years(spec) -> list[int]:
    """'2024', '2020-2023', '2019,2022-2024', an int, or an iterable of those."""
    if spec is None:
        return []
    if isinstance(spec, int):
        return [spec]
    if not isinstance(spec, str):
        return sorted({y for part in spec for y in parse_years(part)})
    years: set[int] = set()
    for part in filter(None, re.split(r"[,\s]+", spec.strip())):
        m = re.fullmatch(r"(\d{4})(?:(?:-|:|\.\.)(\d{4}))?", part)
        if not m:
            raise ValueError(f"can't read year {part!r}; use 2024, 2020-2023 or 2019,2022-2024")
        a, b = int(m[1]), int(m[2] or m[1])
        years.update(range(min(a, b), max(a, b) + 1))
    return sorted(years)


_OPS = ("AND", "OR", "NOT")


def fts_query(q: str, plain: bool = False) -> str:
    """Make free text a valid SQLite FTS5 query that still asks for what it says.

    Words are ANDed. "quoted phrases", OR, AND, NOT, parentheses and trailing * keep working; everything else is
    quoted, so 'chain-of-thought' or 'C++' can't be a syntax error. Harmless slips are mended: an AND or OR with
    nothing to join, or a NOT with nothing after it, is dropped; an unmatched parenthesis gets its partner at the
    start or end; "a AND NOT b" is "a NOT b"; a query of nothing but operators looks for them as words. A NOT with
    nothing before it ("(NOT a)", "a OR NOT b") raises ValueError: no valid query means the same (split_query
    turns a leading NOT into an exclusion before this). plain=True quotes the operators too.
    """
    toks: list[str] = []
    for tok in re.findall(r'"[^"]*"\*?|[()]|[^\s()"]+', q):
        if tok in (*_OPS, "(", ")") and not plain:
            toks.append(tok)
            continue
        word = tok.rstrip("*").strip('"')
        if re.search(r"\w", word):
            toks.append(f'"{word}"' + "*" * tok.endswith("*"))
    if not plain and not any(t[0] == '"' for t in toks):
        return fts_query(q, True)  # nothing but operators: look for them as words
    unopened = depth = 0
    for t in toks:
        if t == "(":
            depth += 1
        elif t == ")":
            depth, unopened = (depth - 1, unopened) if depth else (0, unopened + 1)
    return _fts_parse(["("] * unopened + toks + [")"] * depth)


def _fts_parse(toks: list[str]) -> str:
    """Quoted words, operators and balanced parentheses -> FTS5 syntax, with explicit ANDs."""
    pos = 0

    def peek() -> str | None:
        return toks[pos] if pos < len(toks) else None

    def factor() -> str | None:  # a word, a "phrase" or a (group); None if the next token is neither
        nonlocal pos
        tok = peek()
        if tok is None or tok in (*_OPS, ")"):
            return None
        pos += 1
        if tok != "(":
            return tok
        inner = either()
        pos += 1  # its ")"
        return f"( {inner} )" if inner else ""

    def both() -> str:  # factors joined by AND (written or not) and NOT
        nonlocal pos
        out = ""
        while peek() not in (None, ")", "OR"):
            if peek() not in _OPS:
                if f := factor():
                    out = f"{out} AND {f}" if out else f
                continue
            pos += 1
            if toks[pos - 1] == "AND":
                continue
            if peek() in _OPS:
                raise ValueError(f"NOT must be followed by a word, a \"phrase\" or a (group) to leave out, not {peek()}")
            f = factor()
            if f and not out:
                raise ValueError("NOT needs something before it to leave out from, as in (diffusion NOT video); "
                                 "to leave a word out of any query, write -video")
            out += f" NOT {f}" if f else ""
        return out

    def either() -> str:  # terms joined by OR
        nonlocal pos
        terms = []
        while peek() not in (None, ")"):
            if peek() == "OR":
                pos += 1
            elif t := both():
                terms.append(t)
        return " OR ".join(terms)

    return either()


_QUERY_TOKEN = re.compile(r'-?=?"[^"]*"\*?|[()]|[^\s()"]+')


def _excluded(tok: str) -> bool:
    return len(tok) > 1 and tok[0] == "-" and (tok[1] in '"=' or tok[1].isalnum())


def _operand_end(toks: list[str], i: int) -> int:
    """Index just past the word, "phrase", =exact term or (group) starting at toks[i]; i if there is none."""
    if i >= len(toks) or toks[i] in (*_OPS, ")") or _excluded(toks[i]):
        return i
    if toks[i] != "(":
        return i + 1
    depth = 0
    for j in range(i, len(toks)):
        depth += (toks[j] == "(") - (toks[j] == ")")
        if not depth:
            return j + 1
    return len(toks)


def split_query(q: str) -> tuple[str, list[str]]:
    """Separate excluded terms: 'diffusion -video -"image editing"' -> ('diffusion', ['video', '"image editing"']).

    Where the query is all ANDs (no OR outside parentheses), NOT before a word, "phrase", =exact term or (group)
    excludes it the same way if no other search term comes before it ('NOT video diffusion'), or if it's an =exact
    term, which the index can't leave out by itself. Other NOTs stay in the query for the index.
    """
    toks = _QUERY_TOKEN.findall(q or "")
    depth, top_or = 0, False
    for t in toks:
        depth = max(0, depth + (t == "(") - (t == ")"))
        top_or |= t == "OR" and not depth
    keep, drop, depth, i = [], [], 0, 0
    while i < len(toks):
        tok, i = toks[i], i + 1
        if _excluded(tok):
            drop.append(tok[1:])
            continue
        end = _operand_end(toks, i) if tok == "NOT" and not depth and not top_or else i
        operand = toks[i:end]
        searched = any(t in "()" or (t not in _OPS and t[0] != "=" and re.search(r"\w", t)) for t in keep)
        if operand and (operand[0][0] == "=" or not searched) and \
                not any(_excluded(t) or t[0] == "=" for t in operand[1:]):  # a group of plain words only
            drop.append(" ".join(operand))
            i = end
            continue
        keep.append(tok)
        depth = max(0, depth + (tok == "(") - (tok == ")"))
    return " ".join(keep), drop


def split_exact(q: str) -> tuple[str, list[str]]:
    """Separate exact terms: 'agent =agentic ="tool use"' -> ('agent', ['agentic', 'tool use']).

    The search index stems words ("agentic" and "agents" both become "agent"); an exact term must appear as
    written (case and accents aside), so =agentic finds "agentic" and not "agent". A trailing * makes the last
    word a prefix: =agentic* also finds "agentically" and "AgenticOCR".
    """
    keep, exact = [], []
    for tok in _QUERY_TOKEN.findall(q or ""):
        if len(tok) > 1 and tok[0] == "=":
            star = "*" if tok.endswith("*") else ""
            if term := tok[1:].rstrip("*").strip('"').strip():
                exact.append(term + star)
        else:
            keep.append(tok)
    return " ".join(keep), exact


def _bare(tok: str) -> str:
    return tok.lstrip("=").rstrip("*").strip('"')


def title_keys(query: str) -> list[str]:
    """Title keys (norm_title) a query may be looking up: the whole query, unless it has OR, NOT or parentheses,
    and each "quoted phrase" in it. Excluded terms are left out."""
    toks = _QUERY_TOKEN.findall(split_query(query or "")[0])
    texts = [_bare(t) for t in toks if '"' in t]
    if not any(t in (*_OPS, "(", ")") for t in toks):
        texts.append(" ".join(map(_bare, toks)))
    return list(dict.fromkeys(norm_title(t) for t in texts if re.search(r"\w", t)))


def query_terms(query: str) -> list[str]:
    """What a query searches for, as written, without operators and excluded terms:
    'diffusion -video ("image editing" OR inpaint*) =agentic' -> ['diffusion', '"image editing"', 'inpaint*',
    '=agentic']."""
    toks, out, i = _QUERY_TOKEN.findall(split_query(query or "")[0]), [], 0
    while i < len(toks):
        tok, i = toks[i], i + 1
        if tok == "NOT":  # x NOT y: y is left out
            i = _operand_end(toks, i)
        elif tok not in (*_OPS, "(", ")") and re.search(r"\w", tok) and tok not in out:
            out.append(tok)
    return out


def _fold_run(m: re.Match) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", m[0]) if not unicodedata.combining(c))


def _fold(s: str) -> str:
    """Lower case without accents, the way the index compares text."""
    s = s.lower()
    if s.isascii():
        return s
    # ASCII characters decompose to themselves and stop canonical reordering, so folding only the non-ASCII runs
    # gives the same text as folding the whole string, many times faster.
    return re.sub(r"[^\x00-\x7f]+", _fold_run, s)


@functools.lru_cache(maxsize=256)
def _exact_pattern(term: str) -> re.Pattern | None:
    words = re.findall(r"\w+", _fold(term))
    end = "" if term.rstrip().endswith("*") else r"\b"  # agentic* is a prefix
    # The pattern starts and ends with a word character, so \b means "not next to another one", and is faster
    # than spelling that out with lookarounds.
    return re.compile(r"\b" + r"\W+".join(map(re.escape, words)) + end) if words else None


def has_exact(text: str | None, term: str) -> bool:
    """Whether text contains term's words in order as whole words: has_exact("Agentic AI", "agentic") is True,
    has_exact("Agents", "agentic") and has_exact("Multi-agent", "agentic") are False. With a trailing * the
    last word may run on: has_exact("AgenticOCR", "agentic*") is True."""
    pattern = _exact_pattern(term)
    return bool(pattern and text and pattern.search(_fold(text)))


def name_tokens(s: str) -> list[str]:
    """'Jörg  Müller-Lüdenscheidt' -> ['jorg', 'muller', 'ludenscheidt'], the way the search index splits names."""
    s = unicodedata.normalize("NFKD", (s or "").lower())
    return re.findall(r"\w+", "".join(c for c in s if not unicodedata.combining(c)))


def name_matches(query: list[str], name: str) -> bool:
    """Whether one author's name has every query token, in any order; one-letter tokens act as initials,
    so ['k', 'he'] matches 'Kaiming He' and ['kaiming', 'he'] matches 'K. He'."""
    left = name_tokens(name)
    for q in sorted(query, key=len, reverse=True):  # whole words claim their token before initials do
        hit = next((t for t in left if t == q or (len(q) == 1 and t[0] == q) or (len(t) == 1 and q[0] == t)), None)
        if hit is None:
            return False
        left.remove(hit)
    return True


_PARTICLES = {"van", "von", "der", "den", "de", "del", "della", "di", "da", "du", "dos", "das", "le", "la", "ten",
              "ter", "bin", "al", "el"}
_SUFFIXES = {"jr", "jr.", "sr", "sr.", "ii", "iii", "iv"}


def split_name(name: str) -> tuple[str, str, str]:
    """(first, last, suffix): 'Laurens van der Maaten' -> ('Laurens', 'van der Maaten', ''),
    'Ruben Gonzalez Jr.' -> ('Ruben', 'Gonzalez', 'Jr.')."""
    parts = squash(name).split(" ")
    suffix = parts.pop() if len(parts) > 2 and parts[-1].lower() in _SUFFIXES else ""
    i = len(parts) - 1
    while i > 1 and parts[i - 1] in _PARTICLES:  # lowercase particles belong to the last name
        i -= 1
    return " ".join(parts[:i]), " ".join(parts[i:]), suffix
