"""One fetcher per proceedings site. Each returns a list[Paper] for a venue and year.

Sources (all official unless noted):
  ICML            proceedings.mlr.press bibliography files        2013+
  NeurIPS         proceedings.neurips.cc                          1987+
  ICLR            iclr.cc archives (2013-2023), proceedings.iclr.cc (2024+)
  CVPR / ICCV     openaccess.thecvf.com                           2013+
  ECCV            ecva.net                                        2018+
  EMNLP           ACL Anthology XML                               2007+
If the proceedings aren't out yet, the conference's own schedule page is used instead.
Semantic Scholar (third party) fills gaps in ICLR 2013-2023.

The conference sites' robots.txt disallows /static, so nothing here reads from it. Every request goes through
http_get, which spaces requests to each host, honours its robots.txt, backs off when a host asks it to and gives up
quickly (Unreachable) on a host it can't reach at all.
"""
from __future__ import annotations

import difflib
import html
import os
import re
import threading
import time
import unicodedata
import warnings
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from datetime import date, datetime
from email.utils import parsedate_to_datetime
from urllib.parse import urljoin, urlsplit
from urllib.robotparser import RobotFileParser

import requests
from lxml import etree
from lxml import html as LH
from urllib3.exceptions import NewConnectionError  # requests' own transport

from .text import bib_names, delatex, norm_title, plain_latex, squash  # noqa: F401 (plain_latex: sources API)
from .text import clean_abstract as _label_and_latex

VENUES = ["ICML", "NeurIPS", "ICLR", "CVPR", "ICCV", "ECCV", "EMNLP", "EMNLP-Findings"]
FIRST_YEAR = {"ICML": 2013, "NeurIPS": 1987, "ICLR": 2013, "CVPR": 2013, "ICCV": 2013,
              "ECCV": 2018, "EMNLP": 2007, "EMNLP-Findings": 2020}
_ALIASES = {"NIPS": "NeurIPS", "FINDINGS": "EMNLP-Findings", "EMNLPFINDINGS": "EMNLP-Findings"}
SCHEDULE_HOST = {"ICML": "icml.cc", "NeurIPS": "neurips.cc", "ICLR": "iclr.cc",
                 "CVPR": "cvpr.thecvf.com", "ICCV": "iccv.thecvf.com", "ECCV": "eccv.ecva.net"}


class NotAvailable(Exception):
    """The venue has no papers online for that year."""


@dataclass
class Paper:
    """One paper's record, as every source returns it and the store keeps it."""
    venue: str
    year: int
    title: str
    authors: list[str] = field(default_factory=list)
    abstract: str = ""
    track: str = "main"
    url: str = ""        # landing page for people
    pdf: str = ""
    page: str = ""       # page the abstract can be read from, if not already included
    source: str = ""     # site the record came from
    id: str = ""
    citations: int | None = None  # times cited, when known (from OpenAlex)
    presentation: str = ""  # "oral", "spotlight" or "poster" when the official schedule says; "" if unknown
    doi: str = ""

    def to_dict(self) -> dict:
        return asdict(self)


def venue_name(v: str) -> str:
    """The canonical name of a venue, in any case or spelling ("nips" -> "NeurIPS"). Raises ValueError."""
    key = re.sub(r"[^A-Z]", "", v.upper())
    if key in _ALIASES:
        return _ALIASES[key]
    for name in VENUES:
        if re.sub(r"[^A-Z]", "", name.upper()) == key:
            return name
    raise ValueError(f"unknown venue {v!r}; choose from {', '.join(VENUES)}")


def check_year(venue: str, year: int) -> None:
    """Raise NotAvailable if venue can have no papers for year (a future year, ICCV in an even year, ...)."""
    last = date.today().year + 1  # next year's conference can have a schedule or accepted list already
    if year > last:
        raise NotAvailable(f"{venue} {year} is in the future; years up to {last} can be listed")
    if venue == "ICCV" and year % 2 == 0:
        raise NotAvailable(f"ICCV is held in odd years, so there is no ICCV {year}")
    if venue == "ECCV" and year % 2 == 1:
        raise NotAvailable(f"ECCV is held in even years, so there is no ECCV {year}")
    if year < FIRST_YEAR[venue]:
        raise NotAvailable(f"{venue} is covered from {FIRST_YEAR[venue]}; {year} has no open listing")


# ---------------------------------------------------------------- http

_local = threading.local()


_RETRY = (requests.ConnectionError, requests.Timeout, requests.exceptions.ChunkedEncodingError)
try:
    from importlib.metadata import version as _version
    VERSION = _version("confpapers")
except Exception:  # running from a source tree that isn't installed
    VERSION = "0"
# Tells sites what is calling and where to read about it.
USER_AGENT = f"confpapers/{VERSION} (+https://github.com/loevlie/confpapers)"

# Requests to one host start at least HOST_INTERVAL seconds apart, whichever thread sends them, or further apart if
# its robots.txt sets a Crawl-delay or Request-rate (arxiv.org: 15 s). Four a second is a light load for a
# proceedings site (one person opening a page there loads dozens of files at once) and keeps the longest job,
# reading the ~4,500 abstract pages of a NeurIPS year, to about 20 minutes.
HOST_INTERVAL = 0.25
# Documented APIs are used under their own published terms instead of robots.txt, which is written for crawlers
# (export.arxiv.org's disallows everything, yet arXiv serves its API there for programs): seconds between requests.
API_INTERVAL = {"export.arxiv.org": 3.0,         # info.arxiv.org/help/api/tou.html
                "api.openalex.org": 0.1,         # docs.openalex.org: at most 10 requests a second
                "api.semanticscholar.org": 1.0}  # api.semanticscholar.org: 1 request a second
MAX_PAUSE = 60     # longest a 429 or 503 makes a host's requests wait; asked for longer, the host is refused that long
REFUSED_FOR = 600  # seconds to leave a site alone after it answers 403 Forbidden
# A host that can't be reached at all (no network, DNS failure, refused, proxy down) gets one more try a second later,
# not the back-off meant for busy servers. After DOWN_AFTER such failures in a row its requests fail at once for
# DOWN_FOR seconds, so a loop over thousands of its pages ends in seconds instead of waiting on each.
QUICK_RETRY = 1.0
DOWN_AFTER = 3
DOWN_FOR = 60

_lock = threading.Lock()        # guards the dicts below
_next: dict[str, float] = {}    # host -> earliest time.monotonic() its next request may start
_paused: dict[str, float] = {}  # host -> time.monotonic() a 429 or 503 asked every request to wait until
_robots: dict[str, tuple[RobotFileParser | None, float]] = {}  # host -> (its robots.txt, seconds between requests)
_pace_locks: dict[str, threading.Lock] = {}
_robot_locks: dict[str, threading.Lock] = {}
# host -> (when it refused, for how many seconds (None: REFUSED_FOR), its response)
_refused: dict[str, tuple[float, float | None, requests.Response]] = {}
_fails: dict[str, int] = {}                 # host -> times in a row it couldn't be reached
_down: dict[str, tuple[float, str]] = {}    # host -> (time.monotonic() its requests fail at once until, message)


class Refused(requests.HTTPError):
    """A site answered 403 Forbidden, or asked for a pause longer than MAX_PAUSE; its pages are skipped for a while
    (REFUSED_FOR seconds after a 403) rather than asked again."""


class Disallowed(requests.RequestException):
    """The site's robots.txt asks programs not to read this URL, so it wasn't fetched."""


class Unreachable(requests.ConnectionError):
    """A host can't be reached at all: no network, a name that doesn't resolve, a refused or timed-out connection, or
    a proxy that doesn't answer. Its message is one line, such as "can't reach api.openalex.org (no network?)"."""


def _no_route(e: Exception) -> bool:
    """Whether a failed request never got to its host (see Unreachable). A dropped connection or a slow answer isn't
    this: those are retried with back-off like server errors."""
    if isinstance(e, (requests.exceptions.ProxyError, requests.exceptions.ConnectTimeout)):
        return True
    return isinstance(getattr(e.args[0], "reason", None) if e.args else None, NewConnectionError)


def _unreachable(host: str, e: Exception) -> Unreachable:
    """The error to raise for host; DOWN_AFTER of them in a row and its requests fail at once for DOWN_FOR seconds."""
    proxy = isinstance(e, requests.exceptions.ProxyError)
    msg = f"can't reach {host}" + (": the proxy isn't answering (no network?)" if proxy else " (no network?)")
    with _lock:
        _fails[host] = n = _fails.get(host, 0) + 1
        if n >= DOWN_AFTER:
            _down[host] = (time.monotonic() + DOWN_FOR, msg)
    return Unreachable(msg)


def _refuse(host: str, r: requests.Response, seconds: float | None) -> Refused:
    _refused[host] = (time.time(), seconds, r)
    return Refused(_refusal(host, r, REFUSED_FOR if seconds is None else seconds), response=r)


def _refusal(host: str, r: requests.Response, seconds: float) -> str:
    minutes = f"{max(1, round(seconds / 60))} minute{'s' * (round(seconds / 60) > 1)}"
    if r.status_code == 403:
        return (f"{host} is refusing requests (HTTP 403 Forbidden). It may be blocking this network or be down; "
                f"it is left alone for {minutes}, so try again later")
    return f"{host} asks clients to wait (HTTP {r.status_code}), so it is left alone for the next {minutes}"


def _retry_after(r: requests.Response, default: float) -> float:
    """The seconds r's Retry-After header asks for (a number or an HTTP date), else default."""
    after = (r.headers.get("Retry-After") or "").strip()
    if after.isdigit():
        return float(after)
    try:
        return max(0.0, parsedate_to_datetime(after).timestamp() - time.time())
    except (TypeError, ValueError, IndexError, OverflowError):
        return default


def _pace(host: str, interval: float) -> None:
    """Wait for host's turn: its requests start at least interval seconds apart, whichever thread sends them, and
    none start while a 429 or 503 has it paused. Threads wait one at a time, so a pause that begins meanwhile counts."""
    with _lock:
        lock = _pace_locks.setdefault(host, threading.Lock())
    with lock:
        while (wait := max(_next.get(host, 0.0), _paused.get(host, 0.0)) - time.monotonic()) > 0:
            time.sleep(wait)
        _next[host] = time.monotonic() + interval


def _interval(url: str, s: requests.Session) -> float:
    """Seconds to leave between requests to url's host. Raises Disallowed if its robots.txt (read once) disallows url."""
    parts = urlsplit(url)
    host = parts.netloc
    if host in API_INTERVAL:
        return API_INTERVAL[host]
    with _lock:
        lock = _robot_locks.setdefault(host, threading.Lock())
    with lock:  # one thread reads it; the others wait for it
        if host not in _robots:
            _robots[host] = _read_robots(parts.scheme, host, s)
    robots, interval = _robots[host]
    if robots is not None and not robots.can_fetch(USER_AGENT, url):
        raise Disallowed(f"{host}'s robots.txt asks programs not to read {parts.path}, so it isn't fetched")
    return interval


def _read_robots(scheme: str, host: str, s: requests.Session) -> tuple[RobotFileParser | None, float]:
    """(host's robots.txt, seconds between requests to it). A missing or unreadable robots.txt allows everything at
    HOST_INTERVAL: a hiccup reading it shouldn't stop a download. A host that can't be reached at all (after one
    quick retry, as in http_get) raises Unreachable instead, so its robots.txt is read when it can be."""
    for quick in (not _fails.get(host), False):
        _pace(host, HOST_INTERVAL)
        try:
            r = s.get(f"{scheme}://{host}/robots.txt", timeout=(10, 30))
            break
        except requests.RequestException as e:
            if not _no_route(e):
                return None, HOST_INTERVAL
            if not quick or isinstance(e, requests.exceptions.ConnectTimeout):
                raise _unreachable(host, e) from e
            time.sleep(QUICK_RETRY)
    if r.status_code != 200:
        return None, HOST_INTERVAL
    robots = RobotFileParser()
    robots.parse(r.content[:500_000].decode("utf-8", "replace").splitlines())
    rate = robots.request_rate(USER_AGENT)
    delay = max(float(robots.crawl_delay(USER_AGENT) or 0), rate.seconds / rate.requests if rate and rate.requests else 0)
    return robots, max(HOST_INTERVAL, delay)


def offline() -> bool:
    """Whether CONFPAPERS_OFFLINE (set by `confpapers --offline`) asks for no network use at all."""
    return os.environ.get("CONFPAPERS_OFFLINE", "").strip().lower() not in ("", "0", "false", "no")


def http_get(url: str, tries: int = 4, wait: float = 3, **kw) -> requests.Response:
    """GET, politely, with back-off on dropped connections, rate limits and server errors.

    Requests to one host are spaced HOST_INTERVAL apart across all threads (more if its robots.txt asks), and a URL
    its robots.txt disallows raises Disallowed without being fetched. Dropped connections and server errors are
    retried after wait, 2*wait, 3*wait ... seconds. A 429 or 503 pauses every request to that host for as long as
    its Retry-After asks (or the back-off); a pause longer than MAX_PAUSE refuses the host for that long instead.
    After a 403 the host is refused for REFUSED_FOR seconds: Refused is raised without asking it. A host that can't
    be reached at all gets one quick retry (QUICK_RETRY), then Unreachable; see DOWN_AFTER. Raises for any other
    failure. In offline mode (CONFPAPERS_OFFLINE) it raises Unreachable without trying.
    """
    host = urlsplit(url).netloc
    if offline():  # every request goes through here: the one place offline mode is enforced
        raise Unreachable(f"offline mode: {host} isn't contacted")
    if host in _refused:
        when, seconds, refusal = _refused[host]
        left = (REFUSED_FOR if seconds is None else seconds) - (time.time() - when)
        if left > 0:
            raise Refused(_refusal(host, refusal, left), response=refusal)
    if host in _down and _down[host][0] > time.monotonic():
        raise Unreachable(_down[host][1])
    if not hasattr(_local, "s"):
        _local.s = requests.Session()
        _local.s.headers["User-Agent"] = USER_AGENT
    s = _local.s
    # A substitute session (a test double) reaches no site: there is no robots.txt to read and no host to pace.
    interval = _interval(url, s) if isinstance(s, requests.Session) else 0.0
    quick = not _fails.get(host)  # a host that just failed doesn't get another quick retry
    n = 0
    while True:
        n += 1
        last = n >= tries
        _pace(host, interval)
        try:
            r = s.get(url, timeout=(15, 120), **kw)
        except _RETRY as e:
            if _no_route(e):
                if quick and not isinstance(e, requests.exceptions.ConnectTimeout):  # that one waited long enough
                    quick, n = False, n - 1
                    time.sleep(QUICK_RETRY)
                    continue
                raise _unreachable(host, e) from e
            if last:
                raise
            time.sleep(wait * n)
            continue
        if host in _fails:
            with _lock:
                _fails.pop(host, None)
                _down.pop(host, None)
        if r.status_code in (429, 503):  # too many requests, or overloaded: the whole host waits, not just this one
            pause = _retry_after(r, wait * n)
            if pause > MAX_PAUSE:
                raise _refuse(host, r, min(pause, REFUSED_FOR))
            with _lock:
                _paused[host] = max(_paused.get(host, 0.0), time.monotonic() + pause)
            if not last:
                continue
        elif r.status_code >= 500 and not last:
            time.sleep(min(_retry_after(r, wait * n), MAX_PAUSE))
            continue
        elif r.status_code == 403:
            raise _refuse(host, r, None)
        r.raise_for_status()
        return r


def _text(url: str, missing_ok: bool = False) -> str:
    try:
        return http_get(url).content.decode("utf-8", "replace")
    except requests.HTTPError as e:
        if missing_ok and e.response.status_code == 404:
            return ""
        raise


_pages: dict[str, tuple[float, str]] = {}
_page_locks: dict[str, threading.Lock] = {}
_pages_lock = threading.Lock()


def _cached_text(url: str, missing_ok: bool = False, ttl: float = 600) -> str:
    """_text, kept for ttl seconds: one big page serves several years (ECVA) or callers (schedules).

    Threads asking for the same page at once share one download. Pages run to 13 MB, so only 4 are kept,
    and those expiring soonest go first."""
    with _pages_lock:
        lock = _page_locks.setdefault(url, threading.Lock())
    with lock:
        hit = _pages.get(url)
        if hit and time.time() < hit[0]:
            return hit[1]
        text = _text(url, missing_ok)
        with _pages_lock:
            _pages[url] = (time.time() + ttl, text)
            for old in sorted(_pages, key=lambda u: _pages[u][0])[:-4] + [u for u, (t, _) in _pages.items()
                                                                           if t <= time.time()]:
                _pages.pop(old, None)
        return text


def _doc(text: str):
    """The parsed page; an empty document if it is blank (some servers answer 200 with nothing)."""
    text = re.sub(r"^\s*<\?xml[^>]*\?>", "", text)
    try:
        return LH.fromstring(text if text and not text.isspace() else "<html></html>")
    except etree.ParserError:  # only comments, say
        return LH.fromstring("<html></html>")


def _txt(el) -> str:
    return squash(el.text_content()) if el is not None else ""


# ---------------------------------------------------------------- clean-up shared by all sources

_ENTITY = re.compile(r"&(?:#\d+|#[xX][0-9a-fA-F]+|[A-Za-z][A-Za-z0-9]*);")
_MATH = re.compile(r"(?<!\\)\$[^$]*(?<!\\)\$")
_NAME_JUNK = re.compile(
    r"\s*\(\W*\)"                  # Long(), Liu(†)
    r"|\s*\[\d*\]"                 # Ravi[2]
    r"|(?<=[^\W\d_])[\d*†‡§¶]+$"   # Stang1, Lee*
    r"|^(?:Dr|Prof)\.\s+(?=\S+\s)"  # Dr. Ann Lee (but not a bare "Prof. Kan")
    r"|,?\s*\(?Ph\.?\s?D\.?\)?$")  # Lee, PhD


def _unent(s: str) -> str:
    """Decode entities a site escaped twice (D&#x27;Oro), which survive HTML parsing as text."""
    return _ENTITY.sub(lambda m: html.unescape(m[0]), s) if "&" in s else s


def _detex(s: str) -> str:
    """LaTeX accents and commands outside $math$ to Unicode (Schr\\"odinger), for sites that paste BibTeX."""
    if "\\" not in _MATH.sub("", s):
        return s
    return delatex(s.replace("\\\\", " ").replace("\\-", ""))


def clean_name(name: str) -> str:
    """An author name without entities, LaTeX accents, footnote marks or titles ("Lee*", "Dr. Ann Lee")."""
    name = squash(_NAME_JUNK.sub("", squash(_detex(_unent(name)))))  # squashed first: junk is found at either end
    if " ." in name or name.startswith("."):
        # A dot standing alone: after an initial it is the initial's ("Leonardo F . R. Ribeiro"); otherwise what is
        # left of a lost initial ("Sercan . Arık") or a one-word name's empty surname ("Mausam .").
        name = squash(re.sub(r"(?<!\S)\.(?!\S)", "", re.sub(r"(?<!\S)([^\W\d_]) \.(?!\S)", r"\1.", name)))
    return name.strip(" ,;")


_SOFT_HYPHEN_CAPS = re.compile(r"(?<=[a-z])\(cid:173\)\s*(?=[A-Z])")


def clean_abstract(text: str) -> str:
    """Tidy an abstract from any site: drop a leading "Abstract:" label, write LaTeX text formatting as plain text
    (plain_latex; math is kept), and drop the (cid:NNN) codes PDF extraction leaves for glyphs it can't map.

    (cid:173) is a soft hyphen where a word was broken across lines: "inaccu(cid:173) rate" is "inaccurate", but
    "Polak(cid:173) Ribiere" keeps its hyphen. Other codes (ligatures, symbols) can't be recovered."""
    text = _label_and_latex(text)
    if "(cid:" not in text:
        return text
    text = re.sub(r"\(cid:173\)\s*", "", _SOFT_HYPHEN_CAPS.sub("-", text))
    return squash(re.sub(r"\(cid:\d+\)", "", text))


def clean_title(title: str) -> str:
    """A title with leftover entities and LaTeX accents decoded."""
    return _detex(_unent(title))


# The formatting tags some abstracts carry, written as tags: lowercase, closed by ">" or followed by attributes.
# "$1<p\leq 2$", "a<b and c>d" and tokens such as <SEG>, <s> or <think> aren't these.
_TAG = re.compile(r"<(/?)(b|br|em|i|p|strong|sub|sup|u)(?:\s+[\w:-]+\s*=\s*(?:\"[^\"]*\"|'[^']*'|[^\s<>\"']+))*\s*/?>")


def strip_tags(text: str) -> str:
    """Drop HTML formatting (<em>, <b>, <sub> ...) from an abstract, keeping its text: "H<sub>2</sub>O" -> "H2O"."""
    if "<" not in text or not _TAG.search(text):
        return text
    return squash(_TAG.sub(lambda m: " " if m[2] in ("br", "p") else "", text))


_SUFFIX = re.compile(r"(?i)(jr|sr|ii|iii|iv)\.?")


def _comma_names(s: str) -> list[str]:
    """'A B, C D, Jr, E F' -> ['A B', 'C D Jr', 'E F']"""
    out: list[str] = []
    for n in (squash(x) for x in s.split(",")):
        if out and _SUFFIX.fullmatch(n):
            out[-1] += f" {n}"
        elif n:
            out.append(n)
    return out


# ---------------------------------------------------------------- ICML

_BIB_FIELD = re.compile(r"^[ \t]*(\w+)[ \t]*=[ \t]*\{(.*?)\}(?:,[ \t]*$(?=\s*^[ \t]*\w+[ \t]*=)|\s*\}?\s*\Z)",
                        re.S | re.M)


def parse_pmlr_bib(bib: str, year: int) -> list[Paper]:
    """ICML papers from a PMLR volume's bibliography.bib."""
    out = []
    for entry in re.split(r"^@InProceedings\{", bib, flags=re.M | re.I)[1:]:
        key, _, body = entry.partition(",")
        # Abstracts can hold HTML tags (<em>), then entities (&lt;), which v70 escapes twice (&amp;gt;).
        f = {m[1].lower(): _unent(_unent(strip_tags(m[2]))) for m in _BIB_FIELD.finditer(body)}
        if f.get("title"):
            out.append(Paper("ICML", year, delatex(f["title"]), bib_names(delatex(f.get("author", ""))),
                             delatex(f.get("abstract", "")), url=f.get("url", ""),
                             pdf=f.get("pdf", "").replace("http://", "https://"),
                             source="proceedings.mlr.press", id=key.strip()))
    return out


def icml(year: int) -> list[Paper]:
    """ICML papers from proceedings.mlr.press, from the volume whose label names the year."""
    base = "https://proceedings.mlr.press/"
    for vol, label in re.findall(r"<b>Volume (\d+)</b></a>\s*([^<]*)", _text(base)):
        if squash(label) in (f"Proceedings of ICML {year}", f"ICML {year} Proceedings"):
            return parse_pmlr_bib(_text(f"{base}v{vol}/assets/bib/bibliography.bib"), year)
    return []


# ---------------------------------------------------------------- NeurIPS and ICLR proceedings

def parse_neurips(text: str, venue: str, year: int, host: str) -> list[Paper]:
    """Papers on a proceedings index page (proceedings.neurips.cc, and proceedings.iclr.cc, which shares its layout)."""
    out = []
    for a in _doc(text).xpath('//a[contains(@href,"/hash/")]'):
        li = next(a.iterancestors("li"), None)
        if li is None:
            continue
        href = urljoin(f"https://{host}/", a.get("href"))
        names = _txt(next(iter(li.xpath('.//*[@class="paper-authors"] | .//i')), None))
        badge = _txt(next(iter(li.xpath('.//*[contains(@class,"paper-track-badge")]')), None))
        track = re.sub(r"\s*Track$", "", badge)
        out.append(Paper(
            venue, year, _txt(a), _comma_names(names),
            track="main" if track in ("", "Conference", "Main Conference") else track.lower(),
            url=href, page=href, source=host,
            pdf=re.sub(r"-Abstract(.*)\.html$", r"-Paper\1.pdf", href.replace("/hash/", "/file/")),
            id=href.rsplit("/", 1)[-1].split("-")[0]))
    return out


def neurips(year: int) -> list[Paper]:
    """NeurIPS papers from proceedings.neurips.cc."""
    host = "proceedings.neurips.cc"
    return parse_neurips(_text(f"https://{host}/paper_files/paper/{year}", True), "NeurIPS", year, host)


# ---------------------------------------------------------------- conference schedule pages

_KINDS = (("top 5%", "oral"), ("top 25%", "spotlight"), ("oral", "oral"), ("spotlight", "spotlight"),
          ("poster", "poster"))  # ICLR 2023 graded papers "top 5%" (orals) and "top 25%" (spotlights)
_RANK = {"": 0, "poster": 1, "spotlight": 2, "oral": 3}


def _kind(label: str) -> str:
    low = label.lower()
    return next((kind for key, kind in _KINDS if key in low), "")


def _cards(text: str):
    """(card, label, title, authors) per schedule card. The label is the event type: 'Poster',
    'Spotlight Poster', 'Oral', 'Findings Poster' ..."""
    for card in _doc(text).xpath('//div[starts-with(@id,"maincard_")]'):
        label = _txt(next(iter(card.xpath('.//*[contains(@class,"maincardType")]')), None))
        title = _txt(next(iter(card.xpath('.//*[contains(@class,"maincardBody")]')), None))
        names = _txt(next(iter(card.xpath('.//*[contains(@class,"maincardFooter")]')), None))
        split = [squash(n) for n in re.split("[·⋅]", names)] if re.search("[·⋅]", names) else _comma_names(names)
        yield card, label, title, [n for n in split if n]


def _misdated(card, year: int) -> bool:
    """True if the card's date ('Sat Apr 26 ...') falls on another weekday in this year.

    iclr.cc overwrote 20 ICLR 2019 cards with a 2025 workshop's talks ('Coffee Break', 'Keynote #1 ...'):
    the authors and OpenReview link are still the paper's, but the title, time and page are not.
    """
    when = next((_txt(h) for h in card.xpath('.//*[contains(@class,"maincardHeader")]')
                 if "maincardType" not in h.get("class", "")), "")
    m = re.match(r"(Mon|Tue|Wed|Thu|Fri|Sat|Sun) (\w{3}) (\d{1,2})\b", when)
    try:
        return bool(m) and datetime.strptime(f"{m[2]} {m[3]} {year}", "%b %d %Y").strftime("%a") != m[1]
    except ValueError:
        return False


def parse_schedule(text: str, venue: str, year: int, host: str) -> list[Paper]:
    """Papers on a schedule page. A paper whose card holds another event's data gets title "" and no page;
    the ICLR fillers find its title from its authors, and fetch() drops it otherwise."""
    out, seen = [], set()
    for card, label, title, names in _cards(text):
        forum = next(iter(card.xpath('.//a[contains(@href,"openreview.net/forum")]/@href')), "")
        eid = card.get("id").split("_")[1]
        if not eid.isdigit():  # CVPR 2026 findings: maincard_None
            eid = card.getparent().get("data-event-id") or eid
        page = f"https://{host}/virtual/{year}/poster/{eid}"
        if _misdated(card, year):
            title = label = page = ""
        # A paper shown in two cities or sessions gets two cards.
        key = (norm_title(title), tuple(names))
        if not (title or names) or key in seen:
            continue
        seen.add(key)
        # 'Findings Poster', 'Blog Track Poster', 'Bridging the Future Poster' name a track.
        m = re.fullmatch(r"(.+?)\s+(?:Track\s+)?Poster", label)
        track = m[1].lower() if m and not _kind(m[1]) and "presentation" not in label.lower() else "main"
        out.append(Paper(venue, year, title, names, track=track, url=forum or page, page=page, source=host,
                         id=eid, pdf=forum.replace("/forum?", "/pdf?"), presentation=_kind(label)))
    return out


def _schedule_url(venue: str, year: int, kind: str) -> str:
    return f"https://{SCHEDULE_HOST[venue]}/Conferences/{year}/Schedule?type={kind}"


def schedule(venue: str, year: int) -> list[Paper]:
    """Papers on the conference's poster schedule; [] for a venue without one (EMNLP)."""
    if venue not in SCHEDULE_HOST:
        return []
    return parse_schedule(_cached_text(_schedule_url(venue, year, "Poster"), True, ttl=120), venue, year,
                          SCHEDULE_HOST[venue])


def parse_presentations(text: str, out: dict[str, str] | None = None) -> dict[str, str]:
    """norm_title -> 'oral', 'spotlight' or 'poster', from the event types on a schedule page.

    Merges into out, if given; a paper listed twice keeps its most prominent slot."""
    out = {} if out is None else out
    for _, label, title, _ in _cards(text):
        key, kind = norm_title(title), _kind(label)
        if title and _RANK[kind] > _RANK[out.get(key, "")]:
            out[key] = kind
    return out


def presentations(venue: str, year: int) -> dict[str, str]:
    """How each paper was presented, from the schedule's Oral and Spotlight pages (2013 on).

    From 2023 spotlights are marked only on the (large) poster page, so that is read too. Where the schedule marks
    none (NeurIPS 2026, ICML 2026), the conference site's own list of spotlights is used (event_lists).
    Empty if neither names any orals or spotlights.
    """
    if venue not in SCHEDULE_HOST or year < 2013:
        return {}
    kinds = ["Oral", "Spotlight"] + ["Poster"] * (year >= 2023)
    with ThreadPoolExecutor(len(kinds)) as pool:
        texts = pool.map(lambda k: _cached_text(_schedule_url(venue, year, k), True, ttl=120) if k == "Poster"
                         else _text(_schedule_url(venue, year, k), True), kinds)  # the poster page serves schedule() too
        out: dict[str, str] = {}
        for text in texts:
            parse_presentations(text, out)
    if year >= 2023 and "spotlight" not in out.values():
        for label, url in event_lists(venue, year):
            if _kind(label) == "spotlight":
                for title in parse_event_list(_text(url, True)):
                    if out.get(key := norm_title(title)) != "oral":
                        out[key] = "spotlight"
    return out if {"oral", "spotlight"} & set(out.values()) else {}


# Lists of a track's papers on a conference site; their label names the track. NeurIPS renamed Datasets & Benchmarks
# to Evaluations & Datasets in 2026.
_TRACK_LIST = re.compile(r"(?i)\bdatasets? (?:&|and) benchmarks?\b|\bevaluations? (?:&|and) datasets?\b")
_menus: dict[tuple[str, int], tuple[float, list[tuple[str, str]]]] = {}


def event_lists(venue: str, year: int) -> list[tuple[str, str]]:
    """(label, URL) of each list of events the menu of the conference's site offers for the year ("Spotlights",
    "Spotlight Posters", "Datasets & Benchmarks" ...), for every city of a conference held in several. Some years'
    schedules mark spotlights or tracks only this way. Read once per ten minutes, so fetch() reads the menu once."""
    with _pages_lock:
        lock = _page_locks.setdefault(f"menu {venue} {year}", threading.Lock())
    with lock:
        hit = _menus.get((venue, year))
        if hit and time.time() < hit[0]:
            return hit[1]
        root = f"https://{SCHEDULE_HOST[venue]}/virtual/{year}/"
        text = _text(root + "index.html", True)
        cities = list(dict.fromkeys(re.findall(rf"/virtual/{year}/loc/([\w-]+)/", text)))
        menu = _menu(text, year)
        if not menu and cities:  # a page that only links to each city's site
            menu = _menu(_text(f"{root}loc/{cities[0]}/index.html", True), year)
        out: dict[tuple[str, str], None] = {}
        for label, path in menu:  # one city's lists stand for every city's
            m = re.fullmatch(rf"/virtual/{year}/loc/[\w-]+/(.+)", path)
            out.update(((label, urljoin(root, p)), None) for p in ([f"loc/{c}/{m[1]}" for c in cities] if m else [path]))
        _menus[venue, year] = (time.time() + 600, list(out))
        return list(out)


def _menu(text: str, year: int) -> list[tuple[str, str]]:
    return [(_txt(a), a.get("href")) for a in _doc(text).xpath(
        f'//a[starts-with(@href,"/virtual/{year}/")][contains(@href,"/events/")]') if _txt(a)]


def parse_event_list(text: str) -> list[str]:
    """Titles of the posters and orals on one of the site's event lists (talks and other events are left out)."""
    out = []
    for card in _doc(text).xpath('//div[contains(concat(" ", normalize-space(@class), " "), " event-card ")]'):
        kind = (card.get("data-event-type") or "").lower()
        title = _txt(next(iter(card.xpath('.//*[contains(@class,"event-title")]')), None))
        if title and ("poster" in kind or "oral" in kind):
            out.append(title)
    return out


def list_tracks(venue: str, year: int) -> dict[str, str]:
    """norm_title -> track ("datasets and benchmarks", "evaluations and datasets") from the site's lists of a track's
    papers, which its schedule doesn't mark (NeurIPS 2025-2026)."""
    out: dict[str, str] = {}
    for label, url in event_lists(venue, year):
        if _TRACK_LIST.search(label):
            for title in parse_event_list(_text(url, True)):
                out.setdefault(norm_title(title), squash(label).lower().replace("&", "and"))
    return out


# ---------------------------------------------------------------- ICLR

_ARCHIVE = "https://iclr.cc/archive/"


def _flat_lines(el) -> list[str]:
    """Visible text split wherever a block element or <br> starts or ends."""
    buf: list[str] = []

    def walk(e):
        block = e.tag in ("p", "div", "br", "li", "td", "h3")
        buf.append("\n" if block else "")
        buf.append(squash_keep(e.text))
        for c in e:
            if isinstance(c.tag, str):
                walk(c)
            buf.append(squash_keep(c.tail))
        buf.append("\n" if block else "")

    def squash_keep(s):
        return re.sub(r"\s+", " ", s or "")

    walk(el)
    return [squash(x) for x in "".join(buf).split("\n") if squash(x)]


def _arxiv(venue_year: int, title: str, authors: list[str], href: str) -> Paper:
    m = re.search(r"arxiv\.org/(?:abs|pdf)/([^\s?#]+?)(?:v\d+)?(?:\.pdf)?$", href)
    return Paper("ICLR", venue_year, title, authors, url=f"https://arxiv.org/abs/{m[1]}" if m else href,
                 pdf=f"https://arxiv.org/pdf/{m[1]}" if m else "", source="iclr.cc", id=m[1] if m else "")


def _split_names(s: str) -> list[str]:
    return [n for n in (squash(x).strip(" .*") for x in re.split(r"[,;]|\band\b", s)) if n]


def parse_iclr_2013(text: str) -> list[Paper]:
    """Papers on the iclr.cc archive's 2013 proceedings page."""
    root = _doc(text).xpath('//table[contains(@class,"sites-layout-name-one-column")]')[0]
    lines = [squash(x) for x in (re.sub(r"\[\w+\]", "", l) for l in _flat_lines(root)[1:]) if squash(x)]
    return [Paper("ICLR", 2013, t, _split_names(a), source="iclr.cc", url=_ARCHIVE + "2013/conference-proceedings.html")
            for t, a in zip(lines[::2], lines[1::2])]


def parse_iclr_2014(text: str) -> list[Paper]:
    """Papers on the iclr.cc archive's 2014 proceedings page, matched to their arXiv links."""
    root = _doc(text).xpath('//table[contains(@class,"sites-layout-name-one-column")]')[0]
    links = [(squash(a.text_content()), a.get("href")) for a in root.xpath('.//a[contains(@href,"arxiv.org")]')]
    body = squash(" ".join(_flat_lines(root)))
    out, pos = [], 0
    spans = []
    for title, href in links:
        i = body.find(title, pos) if title else -1
        if i >= 0:
            spans.append((i, i + len(title), title, href))
            pos = i + len(title)
    for n, (_, end, title, href) in enumerate(spans):
        nxt = spans[n + 1][0] if n + 1 < len(spans) else len(body)
        out.append(_arxiv(2014, title, _split_names(body[end:nxt]), href))
    return out


def parse_iclr_wiki(text: str, year: int) -> list[Paper]:
    """2015 ('Title</a>, A, B, and C') and 2016 ('Title</a><br/> A, B') accepted-paper pages."""
    out = []
    for li in _doc(text).xpath('//li[.//a[contains(@class,"urlextern")]]'):
        heading = (li.xpath("preceding::h3[1]/@id") or [""])[0]
        if "workshop" in heading:
            continue
        a = li.xpath('.//a[contains(@class,"urlextern")]')[0]
        rest = squash("".join(li.itertext())).split(_txt(a), 1)[-1]
        rest = re.sub(r"\[\w+\]", "", rest)
        out.append(_arxiv(year, _txt(a), _split_names(rest), a.get("href")))
        out[-1].presentation = _kind(heading.replace("_", " "))
    return out


def parse_iclr_2017(text: str) -> list[Paper]:
    """Titles on the iclr.cc archive's 2017 poster list (authors come from fill_gaps)."""
    titles = re.findall(r"^\s*(?:<p>)?\s*[A-Z]+\d+: (.*?)\s*(?:<br\s*/?>|</p>|$)", text, re.M)
    return [Paper("ICLR", 2017, squash(html.unescape(re.sub(r"<[^>]+>", "", t))), source="iclr.cc",
                  url=_ARCHIVE + "www/doku.php%3Fid=iclr2017:conference_posters.html") for t in titles]


def iclr(year: int) -> list[Paper]:
    """ICLR papers: proceedings.iclr.cc from 2024, the iclr.cc archive or schedule before, gaps filled by fill_gaps."""
    if year >= 2024:
        host = "proceedings.iclr.cc"
        return parse_neurips(_text(f"https://{host}/paper_files/paper/{year}", True), "ICLR", year, host)
    if year == 2013:
        papers = parse_iclr_2013(_text(_ARCHIVE + "2013/conference-proceedings.html"))
    elif year == 2014:
        papers = parse_iclr_2014(_text(_ARCHIVE + "2014/conference-proceedings/"))
    elif year in (2015, 2016):
        papers = parse_iclr_wiki(_text(f"{_ARCHIVE}www/doku.php%3Fid=iclr{year}:accepted-main.html"), year)
    elif year == 2017:
        papers = parse_iclr_2017(_text(_ARCHIVE + "www/doku.php%3Fid=iclr2017:conference_posters.html"))
    elif year == 2020:
        papers = [Paper("ICLR", 2020, squash(p["content"]["title"]), p["content"]["authors"], id=p["id"],
                        url=f"https://openreview.net/forum?id={p['id']}", pdf=f"https://openreview.net/pdf?id={p['id']}",
                        page=f"https://iclr.cc/virtual_2020/poster_{p['id']}.html", source="iclr.cc")
                  for p in http_get("https://iclr.cc/virtual_2020/papers.json").json()]
    else:
        papers = schedule("ICLR", year)
        if year == 2018:  # iclr.cc credits the 2018 papers to unrelated people
            for p in papers:
                p.authors = []
    if papers:
        fill_gaps(papers, year)
    return papers


def fill_gaps(papers: list[Paper], year: int) -> None:
    """Add missing ICLR authors and abstracts.

    OpenAlex first (one call per 200 papers), then each paper's iclr.cc page for authors still missing, then
    arXiv (a call per 20 papers, 3 s apart), then Semantic Scholar (rate limited) only for what nothing else
    can fill. Abstracts of papers that have their own iclr.cc page are otherwise left for 'confpapers abstracts'.
    """
    problems = []
    fillers = (("OpenAlex", fill_from_openalex), ("iclr.cc", fill_from_pages), ("arXiv", fill_from_arxiv),
               ("Semantic Scholar", fill_from_s2))
    for name, fill in fillers:
        unreachable = sum(not p.abstract and not p.page for p in papers)
        if name == "OpenAlex":
            needed = not all(p.authors and p.abstract for p in papers)
        elif name == "iclr.cc":
            needed = any(not p.authors and p.page for p in papers)
        elif name == "arXiv":
            needed = any(not p.authors or not p.title for p in papers)
        else:
            needed = not all(p.authors for p in papers) or unreachable > len(papers) // 20
        if not needed:
            continue
        try:
            fill(papers, year)
        except requests.RequestException as e:
            code = getattr(e.response, "status_code", None) if isinstance(e, requests.HTTPError) else None
            problems.append(f"{name} {'rate limited' if code == 429 else f'HTTP {code}' if code else e.__class__.__name__}")
    untitled = sum(not p.title for p in papers)
    if untitled:
        warnings.warn(f"ICLR {year}: {untitled} iclr.cc listings show another event's title and couldn't be "
                      "identified; they are left out")
    named = [p for p in papers if p.title]
    no_authors = sum(not p.authors for p in named)
    if problems or no_authors:
        missing = f"{no_authors} paper{'s' * (no_authors != 1)} without authors and " if no_authors else ""
        warnings.warn(f"ICLR {year}: {missing}{sum(not p.abstract for p in named)} without abstracts"
                      f"{' (' + '; '.join(problems) + ')' if problems else ''}. "
                      f"Retry later with: confpapers sync ICLR {year} --refresh")


def fill_from_pages(papers: list[Paper], year: int) -> None:
    """Read authors (and the abstract) from each paper's own page, for papers listed without authors."""
    todo = [p for p in papers if not p.authors and p.page]
    with ThreadPoolExecutor(8) as pool:
        for p, (abstract, authors) in zip(todo, pool.map(lambda p: fetch_details(p.page), todo)):
            p.authors, p.abstract = authors, p.abstract or abstract


# ---------------------------------------------------------------- OpenAlex gap filler

_OPENALEX_ICLR = "S4306419637"


def _openalex_abstract(inv: dict | None) -> str:
    if not inv:
        return ""
    words = sorted((i, w) for w, places in inv.items() for i in places)
    return squash(" ".join(w for _, w in words))


def fill_from_openalex(papers: list[Paper], year: int) -> None:
    """Fill empty authors and abstracts from the works OpenAlex files under ICLR, matching on title."""
    key = os.environ.get("OPENALEX_API_KEY")
    index: dict[str, dict] = {}
    page = 1
    while True:
        params = dict(filter=f"locations.source.id:{_OPENALEX_ICLR},publication_year:{year - 2}-{year + 1}",
                      per_page=200, page=page, select="display_name,authorships,abstract_inverted_index")
        d = http_get("https://api.openalex.org/works", params={**params, **({"api_key": key} if key else {})}).json()
        for w in d["results"]:
            index.setdefault(norm_title(w.get("display_name") or ""), w)
        if not d["results"] or page * 200 >= min(d["meta"]["count"], 10_000):
            break
        page += 1
    by_authors = [([a["author"]["display_name"] for a in w.get("authorships") or [] if a.get("author")], w)
                  for w in index.values()] if any(not p.title for p in papers) else []
    for p in papers:
        w = index.get(norm_title(p.title)) if p.title else _same_authors(p.authors, by_authors)
        if w is None:
            continue
        p.title = p.title or squash(w.get("display_name") or "").rstrip(".")
        if not p.authors:
            names = [a["author"]["display_name"] for a in w.get("authorships") or []]
            p.authors = [bib_names(n)[0] if "," in n else n for n in names if n]
        p.abstract = p.abstract or _openalex_abstract(w.get("abstract_inverted_index"))


def _same_authors(names: list[str], works: list[tuple[list[str], dict]]) -> dict | None:
    """The one work by exactly these people (same surnames, any order), given (authors, work) pairs.

    For a listing that lost its title; a single author, or two works by the same people, give None."""
    def surnames(ns):
        return sorted((_name_words(n) or [""])[-1] for n in ns)
    key = surnames(names)
    hits = [w for authors, w in works if len(names) > 1 and surnames(authors) == key]
    return hits[0] if len(hits) == 1 else None


# ---------------------------------------------------------------- Semantic Scholar gap filler

_S2 = "https://api.semanticscholar.org/graph/v1/paper/search/"
_S2_FIELDS = "title,authors,abstract,externalIds"


def _s2_get(path: str, **params) -> dict:
    key = os.environ.get("S2_API_KEY")
    # Without a key everyone shares one rate limit; wait up to ~30 s, then give up and say so.
    return http_get(_S2 + path, tries=4, wait=5, params=params, headers={"x-api-key": key} if key else None).json()


def fill_from_s2(papers: list[Paper], year: int, venue: str = "International Conference on Learning Representations") -> None:
    """Fill empty authors, abstracts and PDF links, matching on title.

    If Semantic Scholar stops answering partway, what arrived is still used, then the error is raised.
    """
    # Semantic Scholar dates papers by first appearance, usually arXiv, so look around the year.
    index: dict[str, dict] = {}
    token, error = None, None
    try:
        while True:
            q = dict(query="", venue=venue, year=f"{year - (2 if year < 2019 else 1)}-{year + 1}", fields=_S2_FIELDS)
            d = _s2_get("bulk", **q, **({"token": token} if token else {}))
            for hit in d.get("data") or []:
                index.setdefault(norm_title(hit["title"]), hit)
            token = d.get("token")
            if not token:
                break
            time.sleep(1)
    except requests.RequestException as e:
        error = e
    for p in papers:
        if not p.title:
            continue
        key = norm_title(p.title)
        hit = index.get(key)
        if hit is None and (close := difflib.get_close_matches(key, index, 1, 0.92)):
            hit = index[close[0]]
        if hit is None and not p.authors and error is None:
            hit = _s2_title_match(p.title, key)
        if hit is None:
            continue
        p.authors = p.authors or [a["name"] for a in hit.get("authors") or []]
        p.abstract = p.abstract or squash(hit.get("abstract") or "")
        arxiv = (hit.get("externalIds") or {}).get("ArXiv")
        if arxiv and (not p.pdf or "openreview.net" in p.pdf):
            p.pdf = f"https://arxiv.org/pdf/{arxiv}"
    if error is not None:
        raise error


def _s2_title_match(title: str, key: str) -> dict | None:
    try:
        hits = _s2_get("match", query=title, fields=_S2_FIELDS).get("data") or []
    except requests.HTTPError as e:
        if e.response.status_code == 404:  # its way of saying "no match"
            return None
        raise
    if hits and difflib.SequenceMatcher(None, key, norm_title(hits[0]["title"])).ratio() >= 0.9:
        return hits[0]
    return None


# ---------------------------------------------------------------- arXiv fallback

# The official API. Its terms (info.arxiv.org/help/api/tou.html) allow one request every three seconds over a
# single connection; the lock and timestamp hold all threads of this process to that.
_ARXIV_API = "https://export.arxiv.org/api/query"
_ARXIV_GAP = 3.0
_ARXIV_BATCH = 20  # titles ORed into one query
_arxiv_lock = threading.Lock()
_arxiv_last = 0.0
_ATOM = {"a": "http://www.w3.org/2005/Atom"}
_STOP = set("a an and are as at be but by for if in into is it no not of on or such that the their then there "
             "these they this to was will with".split())  # arXiv's search ignores these
_GREEK = ("alpha beta gamma delta epsilon zeta eta theta iota kappa lambda mu nu xi omicron pi rho sigma "
          "tau upsilon phi chi psi omega").split()


def _arxiv_get(params: dict) -> bytes:
    """One API call; never two at once and never within 3 s of the last one, whatever the thread."""
    global _arxiv_last
    with _arxiv_lock:
        time.sleep(max(0.0, _arxiv_last + _ARXIV_GAP - time.monotonic()))
        try:
            return http_get(_ARXIV_API, wait=_ARXIV_GAP, params=params).content
        finally:
            _arxiv_last = time.monotonic()


def _title_key(s: str) -> str:
    """norm_title, reading LaTeX and Greek letters alike: '$\\beta$-VAE', 'β-VAE' and 'beta-VAE' are equal."""
    s = re.sub(r"\\(?:var)?(" + "|".join(_GREEK) + r")(?![a-z])", r"\1", s, flags=re.I)
    s = re.sub(r"\\ell(?![a-z])", "l", s)
    s = re.sub(r"\\[A-Za-z]+", "", s)  # \mathrm, \mathcal, \rm ...
    s = "".join(next((w for w in unicodedata.name(c, "").lower().split() if w in _GREEK), c)
                if "GREEK" in unicodedata.name(c, "") else c for c in unicodedata.normalize("NFC", s))
    return norm_title(s)


def _fold(s: str) -> str:
    """Lowercase, accents removed: 'Krähenbühl' -> 'krahenbuhl'."""
    return "".join(c for c in unicodedata.normalize("NFKD", s) if not unicodedata.combining(c)).lower()


def _name_words(name: str) -> list[str]:
    return [w for w in re.findall(r"[a-z]+", _fold(name)) if w not in ("jr", "sr", "ii", "iii")]


def arxiv_clauses(title: str) -> tuple[str, str]:
    """Two ways to ask arXiv's search for a title: as a phrase, and as its key words ('' if none).

    The phrase is the longest run of plain words (math, LaTeX commands and non-ASCII letters end a run), so it
    is contiguous in arXiv's copy of the title however that writes those parts. The key words are the five
    longest words that aren't stop words (which match nothing on their own) or parts of hyphenated words;
    they also find titles arXiv writes with words joined or split ('Self Play', 'Selfplay'), which the phrase
    misses.
    """
    pieces = re.split(r"\$[^$]*\$|\\[a-z]+|[^\x00-\x7f]", _fold(title.replace("\u2019", "'")))
    run = max((re.findall(r"[a-z0-9]+(?:'[a-z0-9]+)*", p) for p in pieces), key=len)
    words = [w for w in dict.fromkeys(re.findall(r"(?<![\w'-])[a-z]+(?![\w'-])", " ".join(pieces)))
             if w not in _STOP]
    words = sorted(words, key=len, reverse=True)[:5]
    return (f'ti:"{" ".join(run[:12])}"' if run else "",
            "(" + " AND ".join(f"ti:{w}" for w in words) + ")" if len(words) > 1 else "")


def arxiv_query(clauses: list[str], years: tuple[int, int] | None = None) -> str:
    """search_query for several titles at once, optionally only preprints first posted in years (from, to)."""
    q = " OR ".join(dict.fromkeys(c for c in clauses if c))
    if q and years:
        q = f"({q}) AND submittedDate:[{years[0]}01010000 TO {years[1]}12312359]"
    return q


def parse_arxiv(xml: bytes) -> list[dict]:
    """Entries of an API response as {id, title, authors, abstract, pdf, published}.

    An error entry (the API's way of rejecting a query) raises requests.RequestException.
    """
    root = etree.fromstring(xml, etree.XMLParser(resolve_entities=False, no_network=True))
    out = []
    for e in root.iterfind("a:entry", _ATOM):
        url = e.findtext("a:id", "", _ATOM)
        if "/api/errors" in url:
            raise requests.RequestException(f"arXiv API: {squash(e.findtext('a:summary', '', _ATOM))}")
        aid = re.sub(r"v\d+$", "", url.split("/abs/", 1)[-1])
        out.append(dict(id=aid, title=squash(e.findtext("a:title", "", _ATOM)),
                        authors=[squash(n) for n in e.xpath("a:author/a:name/text()", namespaces=_ATOM)],
                        abstract=squash(e.findtext("a:summary", "", _ATOM)),
                        pdf=f"https://arxiv.org/pdf/{aid}", published=e.findtext("a:published", "", _ATOM)[:10]))
    return out


def _window(year: int) -> tuple[int, int]:
    """Years a conference paper's preprint is first posted in: up to three years before, one after."""
    return year - 3, year + 1


def arxiv_match(title: str, authors: list[str], year: int | None, entries: list[dict]) -> dict | None:
    """The entry that is this paper, or None. A miss is better than a wrong paper, so:

    the normalised titles must be equal; if authors are known, the first author's surname must be among the
    entry's authors; with a year, the preprint must have been posted within _window(year). If the entries
    left have different first authors, it's ambiguous and nothing is returned.
    """
    key = _title_key(title)
    surname = (_name_words(authors[0]) or [""])[-1] if authors else ""
    lo, hi = _window(year) if year else (0, 9999)
    hits = [e for e in entries if _title_key(e["title"]) == key
            and (not surname or any(surname in _name_words(a) for a in e["authors"]))
            and lo <= int(e["published"][:4] or lo) <= hi]
    if len({tuple(_name_words(e["authors"][0] if e["authors"] else "")[-1:]) for e in hits}) != 1:
        return None
    return min(hits, key=lambda e: e["published"])


def arxiv_search(items: list[tuple[str, list[str], int | None]], batch: int = _ARXIV_BATCH,
                 found: list | None = None) -> list[dict | None]:
    """For each (title, authors, year), its arXiv entry as {id, title, authors, abstract, pdf, published}, or None.

    authors may be [] and year None when unknown. Titles go `batch` to a query, sorted by year to keep each
    query's date range narrow; those not found as a phrase are tried again by key words. Each query is one
    API call, at least 3 s apart. Pass `found` (a list of len(items) Nones) to keep what arrived before an error.
    """
    found = [None] * len(items) if found is None else found
    for kind in (0, 1):  # phrase, then key words
        todo = sorted((i for i, f in enumerate(found) if f is None), key=lambda i: items[i][2] or 0)
        for start in range(0, len(todo), batch):
            chunk = todo[start:start + batch]
            years = [items[i][2] for i in chunk]
            span = None if None in years else (_window(min(years))[0], _window(max(years))[1])
            q = arxiv_query([arxiv_clauses(items[i][0])[kind] for i in chunk], span)
            if not q:
                continue
            params = dict(search_query=q, start=0, max_results=20 * len(chunk))
            entries = parse_arxiv(_arxiv_get(params))
            if not entries and kind == 0 and len(chunk) >= 3:
                # The API sometimes answers 200 with an empty feed. Several titles all missing is unlikely
                # enough to be worth one more try.
                entries = parse_arxiv(_arxiv_get(params))
            for i in chunk:
                found[i] = arxiv_match(*items[i], entries)
    return found


def fill_from_arxiv(papers: list[Paper], year: int) -> None:
    """Last resort for papers with no authors: authors, abstract and PDF link from their arXiv version.

    If arXiv stops answering partway, what arrived is still used, then the error is raised.
    """
    _arxiv_titles(papers, year)
    todo = [p for p in papers if not p.authors and p.title]
    found: list[dict | None] = [None] * len(todo)
    try:
        arxiv_search([(p.title, [], year) for p in todo], found=found)
    finally:
        for p, hit in zip(todo, found):
            if hit:
                p.authors, p.abstract = hit["authors"], p.abstract or hit["abstract"]
                if not p.pdf or "openreview.net" in p.pdf:
                    p.pdf = hit["pdf"]


def _arxiv_titles(papers: list[Paper], year: int) -> None:
    """Titles for listings that lost theirs (ICLR 2019), from preprints by exactly the same people."""
    lost = [p for p in papers if not p.title and len(p.authors) > 1]
    for i in range(0, len(lost), 10):
        chunk = lost[i:i + 10]
        q = arxiv_query(["(" + " AND ".join(f"au:{(_name_words(n) or [''])[-1]}" for n in (p.authors[0], p.authors[-1]))
                         + ")" for p in chunk], _window(year))
        entries = parse_arxiv(_arxiv_get(dict(search_query=q, start=0, max_results=50 * len(chunk))))
        for p in chunk:
            hit = _same_authors(p.authors, [(e["authors"], e) for e in entries])
            if hit:
                p.title, p.abstract = hit["title"], p.abstract or hit["abstract"]


def arxiv_pdfs(papers: list[Paper]) -> list[str]:
    """An arXiv PDF link for each paper, '' where none is found. It may differ from the published version."""
    return [hit["pdf"] if hit else "" for hit in arxiv_search([(p.title, p.authors, p.year) for p in papers])]


def arxiv_pdf(paper: Paper) -> str:
    """arxiv_pdfs for one paper."""
    return arxiv_pdfs([paper])[0]


# ---------------------------------------------------------------- CVPR, ICCV

_CVF = "https://openaccess.thecvf.com/"


def parse_cvf(text: str, venue: str, year: int) -> list[Paper]:
    """Papers on an openaccess.thecvf.com listing page (CVPR, ICCV)."""
    out = []
    for dt in _doc(text).xpath('//dt[@class="ptitle"]'):
        a = dt.find(".//a")
        dds = []
        for sib in dt.itersiblings():
            if sib.tag == "dt":
                break
            dds.append(sib)
        names = [squash(v) for d in dds for v in d.xpath('.//input[starts-with(@name,"query")]/@value')]
        if not names:
            bib = " ".join(_txt(d) for d in dds)
            m = re.search(r"author\s*=\s*\{(.*?)\}\s*,\s*title", bib)
            names = bib_names(delatex(m[1])) if m else []
        pdf = next((h for d in dds for h in d.xpath('.//a[normalize-space()="pdf"]/@href')), "")
        url = urljoin(_CVF, a.get("href"))
        out.append(Paper(venue, year, _txt(a), names, url=url, page=url, pdf=urljoin(_CVF, pdf) if pdf else "",
                         source="openaccess.thecvf.com", id=re.sub(r"(_paper)?\.html$", "", url.rsplit("/", 1)[-1])))
    return out


def cvf(venue: str, year: int) -> list[Paper]:
    """CVPR or ICCV papers from openaccess.thecvf.com."""
    papers = parse_cvf(_text(f"{_CVF}{venue}{year}?day=all", True), venue, year)
    if not papers:  # 2018-2020 are split by day
        days = re.findall(r'href="([^"]*\?day=\d{4}-[^"]*)"', _text(f"{_CVF}{venue}{year}", True))
        with ThreadPoolExecutor(4) as pool:
            for day in pool.map(lambda d: parse_cvf(_text(urljoin(_CVF, d)), venue, year), dict.fromkeys(days)):
                papers += day
    return papers


# ---------------------------------------------------------------- ECCV

def parse_ecva(text: str, year: int) -> list[Paper]:
    """The year's papers on ecva.net's papers page, which lists every ECCV."""
    base, out = "https://www.ecva.net/", []
    for dt in _doc(text).xpath(f'//dt[@class="ptitle"][.//a[contains(@href,"eccv_{year}/")]]'):
        a = dt.find(".//a")
        dds = []
        for sib in dt.itersiblings():
            if sib.tag == "dt":
                break
            dds.append(sib)
        # A few 2020 entries end in "{ann,bo}@uber.com".
        names = re.sub(r"\{[^}]*\}\s*@\S+|\S+@\S+", "", _txt(dds[0]) if dds else "")
        pdf = next((h for d in dds for h in d.xpath('.//a[normalize-space()="pdf"]/@href')), "")
        doi = next((h for d in dds for h in d.xpath('.//a[contains(@href,"/10.")]/@href')), "")
        url = urljoin(base, a.get("href"))
        out.append(Paper("ECCV", year, _txt(a), bib_names(names) if year == 2018 else _split_names(names),
                         url=url, page=url, pdf=urljoin(base, pdf) if pdf else "", source="ecva.net",
                         id=re.sub(r"(_paper)?\.php$", "", url.rsplit("/", 1)[-1]),
                         doi=re.sub(r"^.*?(?=10\.\d)", "", doi)))
    return out


def eccv(year: int) -> list[Paper]:
    """ECCV papers from ecva.net."""
    papers = parse_ecva(_cached_text("https://www.ecva.net/papers.php"), year)
    try:
        split_run_on_names(papers)
    except requests.RequestException as e:
        warnings.warn(f"ECCV {year}: OpenAlex lookup failed ({e.__class__.__name__}); a few author lists stay unsplit")
    return papers


def split_run_on_names(papers: list[Paper]) -> None:
    """Split author lists printed without separators ('Ann Lee Bo Wu Cy Dee', ECCV 2020).

    OpenAlex's author names (one request, by DOI) show where each name ends; the official spelling is kept.
    """
    todo = {p.doi.lower(): p for p in papers if p.doi and len(p.authors) == 1 and len(p.authors[0].split()) >= 5}
    if not todo:
        return
    key = os.environ.get("OPENALEX_API_KEY")
    params = dict(filter="doi:" + "|".join(todo), per_page=100, select="doi,authorships")
    for w in http_get("https://api.openalex.org/works", params={**params, **({"api_key": key} if key else {})}
                      ).json()["results"]:
        p = todo.get((w.get("doi") or "").lower().removeprefix("https://doi.org/"))
        names = [a["author"]["display_name"] for a in w.get("authorships") or [] if a.get("author")]
        if p is not None and len(names) > 1:
            p.authors = _split_by(p.authors[0], names) or p.authors


def _split_by(run_on: str, names: list[str]) -> list[str]:
    """Cut run_on after each name's last word, in order. [] unless every piece also starts like its name
    ('In So Kweon' / 'In-So Kweon') and no word is left over."""
    words, out = run_on.split(), []
    for n in names:
        first, last = norm_title(n.split()[0]), norm_title(n.split()[-1])
        end = next((i for i, w in enumerate(words) if norm_title(w) == last), None)
        if end is None or not (first.startswith(norm_title(words[0])) or norm_title(words[0]).startswith(first)):
            return []
        out.append(" ".join(words[:end + 1]))
        words = words[end + 1:]
    return out if not words else []


# ---------------------------------------------------------------- EMNLP

_ACL = "https://raw.githubusercontent.com/acl-org/acl-anthology/master/data/xml/"


def parse_acl(xml: bytes, venue: str, year: int) -> list[Paper]:
    """Papers in an ACL Anthology XML file: the conference's volumes, without tutorials and co-located workshops."""
    root = etree.fromstring(xml, etree.XMLParser(resolve_entities=False, no_network=True, huge_tree=True))
    coll, out = root.get("id"), []
    old_style = coll[0].isalpha()
    for vol in root.iter("volume"):
        vid = vol.get("id")
        book = squash("".join(vol.find("meta/booktitle").itertext()))
        if venue == "EMNLP-Findings":
            if vid != "emnlp":
                continue
            track = "findings"
        elif "Tutorial" in book or (old_style and int(vid) >= 20):  # 20+ are co-located workshops
            continue
        else:
            track = "demo" if "Demonstration" in book else "industry" if "Industry" in book else "main"
        for p in vol.iter("paper"):
            title = p.find("title")
            if title is None or p.find("removed") is not None:
                continue
            pid = f"{coll}-{vid}{int(p.get('id')):03d}" if old_style else f"{coll}-{vid}.{p.get('id')}"
            names = [squash(f"{a.findtext('first') or ''} {a.findtext('last') or ''}") for a in p.findall("author")]
            abstract = p.find("abstract")
            out.append(Paper(venue, year, squash("".join(title.itertext())), names,
                             squash("".join(abstract.itertext())) if abstract is not None else "", track,
                             f"https://aclanthology.org/{pid}/", f"https://aclanthology.org/{pid}.pdf",
                             source="aclanthology.org", id=pid, doi=squash(p.findtext("doi") or "")))
    return out


def emnlp(venue: str, year: int) -> list[Paper]:
    """EMNLP or EMNLP Findings papers from the ACL Anthology's data files."""
    name = f"{year}.findings" if venue == "EMNLP-Findings" else f"{year}.emnlp" if year >= 2020 else f"D{year % 100:02d}"
    xml = _text(f"{_ACL}{name}.xml", True)
    return parse_acl(xml.encode(), venue, year) if xml else []


# ---------------------------------------------------------------- entry points

def _dedupe(papers: list[Paper]) -> list[Paper]:
    """Drop repeats: same title, and same authors or none listed (e.g. an oral also listed as a poster)."""
    kept: dict[str, list[Paper]] = {}
    out = []
    for p in papers:
        twins = kept.setdefault(norm_title(p.title), [])
        twin = next((q for q in twins if not p.authors or not q.authors or p.authors == q.authors), None)
        if twin is None:
            twins.append(p)
            out.append(p)
        elif not twin.authors and p.authors:
            out[out.index(twin)] = p
            twins[twins.index(twin)] = p
    return out


def _listing(venue: str, year: int) -> list[Paper]:
    if venue in ("CVPR", "ICCV"):
        try:
            papers = cvf(venue, year)
        except requests.RequestException as e:
            # openaccess.thecvf.com refuses some networks. CVPR's own site lists the papers from 2023 on, without
            # PDF links; ICCV's doesn't.
            try:
                papers = schedule(venue, year) if venue == "CVPR" and year >= 2023 else []
            except requests.RequestException:
                papers = []
            if not papers:
                raise e
            warnings.warn(f"{venue} {year}: openaccess.thecvf.com didn't answer, so the conference schedule is used "
                          f"(titles and authors, no PDF links). Retry later with: confpapers sync {venue} {year} "
                          "--refresh")
    elif venue.startswith("EMNLP"):
        papers = emnlp(venue, year)
    else:
        papers = {"ICML": icml, "NeurIPS": neurips, "ICLR": iclr, "ECCV": eccv}[venue](year)
    if venue in SCHEDULE_HOST and year >= date.today().year - 1 and not (venue == "ICLR" and year < 2024):
        # Proceedings go up a few papers at a time; until they're complete the schedule has more.
        try:
            sched = schedule(venue, year)
        except requests.RequestException as e:
            if not papers:
                raise
            warnings.warn(f"{venue} {year}: conference schedule unavailable ({e.__class__.__name__}); using the "
                          f"proceedings ({len(papers)} papers)")
            sched = []
        if len(sched) > 2 * len(papers):
            if papers:
                warnings.warn(f"{venue} {year}: the proceedings list only {len(papers)} papers so far, so the "
                              f"conference schedule ({len(sched)}) is used. Retry later with: confpapers sync {venue} "
                              f"{year} --refresh")
            papers = sched
            try:  # the schedule files a Datasets & Benchmarks paper as a plain poster; the site's list of them doesn't
                tracks = list_tracks(venue, year)
            except requests.RequestException as e:
                warnings.warn(f"{venue} {year}: track lists unavailable ({e.__class__.__name__}); papers are filed "
                              "under main")
                tracks = {}
            for p in papers:
                if p.track == "main":
                    p.track = tracks.get(norm_title(p.title), "main")
    return papers


def tidy(papers: list[Paper], venue: str) -> None:
    """Undo escaping the sites left in: entities, BibTeX accents, footnote marks on names, and in abstracts HTML
    tags, LaTeX text formatting, an "Abstract:" label and PDF-extraction codes."""
    for p in papers:
        p.authors = [n for n in map(clean_name, p.authors) if n]
        p.abstract = clean_abstract(strip_tags(p.abstract))
        # ACL titles keep raw LaTeX outside <tex-math> that delatex would mangle (\mathrm{a^{b}}).
        p.title = _unent(p.title) if venue.startswith("EMNLP") else clean_title(p.title)


def fetch(venue: str, year: int) -> list[Paper]:
    """Every paper of venue in year from the official sources, tidied, deduplicated and given ids.

    Raises NotAvailable when the venue has no papers online for that year."""
    venue = venue_name(venue)
    check_year(venue, year)
    with ThreadPoolExecutor(1) as pool:  # the schedule's oral/spotlight lists, from another host meanwhile
        kinds = pool.submit(presentations, venue, year)
        papers = _listing(venue, year)
        try:
            kinds = kinds.result()
        except requests.RequestException as e:
            warnings.warn(f"{venue} {year}: no oral/spotlight information ({e.__class__.__name__})")
            kinds = {}
    tidy(papers, venue)
    papers = _dedupe([p for p in papers if p.title])
    if not papers:
        raise NotAvailable(f"{venue} {year} has no papers online yet")
    for p in papers:
        k = kinds.get(norm_title(p.title), "poster" if kinds else "")
        p.presentation = max(k, p.presentation, key=_RANK.get)
    for kind in ("oral", "spotlight"):  # ICML 2018-19 gave every paper a talk: that is the norm, not a distinction
        if sum(p.presentation == kind for p in papers) > len(papers) / 2:
            for p in papers:
                p.presentation = "poster" if p.presentation == kind else p.presentation
    if not {"oral", "spotlight"} & {p.presentation for p in papers}:
        for p in papers:  # all "poster" says nothing
            p.presentation = ""
    seen: dict[str, int] = {}
    for p in papers:
        base = f"{venue}-{year}/{p.id or norm_title(p.title)[:80]}"
        seen[base] = seen.get(base, 0) + 1
        p.id = base if seen[base] == 1 else f"{base}~{seen[base]}"
    return papers


_told: dict[str, float] = {}


def fetch_details(page: str) -> tuple[str, list[str]]:
    """Read (abstract, authors) from a paper's own page. Authors only come from conference-site pages.

    A site that refuses (403), whose robots.txt disallows its pages, or that can't be reached (after a few tries it
    isn't asked again for a while; see DOWN_AFTER) gives ("", []) for each of them, with one warning instead of one
    per page. So does a blank page.
    """
    try:
        doc = _doc(_text(page))
    except (Refused, Disallowed, Unreachable) as e:
        host, now = urlsplit(page).netloc, time.time()
        with _pages_lock:
            first = now - _told.get(host, -REFUSED_FOR) >= REFUSED_FOR
            if first:
                _told[host] = now
        if first:
            warnings.warn(f"{e}; its pages are skipped for now" if isinstance(e, Unreachable) else str(e))
        return "", []
    abstract = ""
    for xp in ('//*[@id="abstract"]', '//*[contains(@class,"paper-abstract")]',
               '//*[contains(@class,"abstract-text-inner")]', '//*[@id="abstractExample"]'):
        for el in doc.xpath(xp):
            # Old NeurIPS pages nest <p> in <p>; the parser then moves the text to the next sibling.
            raw = el.text_content() if _txt(el) or el.getnext() is None else el.getnext().text_content()
            # A heading ("Abstract" on a line of its own, or run into the text) isn't part of it; nor is a label
            # ("Abstract: ...", which clean_abstract drops). "Abstract Meaning Representation ..." is.
            abstract = squash(re.sub(r"^\s*Abstract(?:\s*:?[ \t]*\n|(?=[A-Z][a-z]))", "", raw)).strip('"').strip()
            if abstract:
                break
        if abstract:
            break
    names = _txt(next(iter(doc.xpath('//*[contains(@class,"event-organizers")]')), None))
    return clean_abstract(abstract), [n for n in map(clean_name, re.split("[·⋅]", names)) if n]
