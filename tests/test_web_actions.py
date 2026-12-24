"""The web page's actions (confpapers.web): adding papers to Zotero and to wikis, end to end through the HTTP server,
and every refusal. Zotero is test_zotero's fake server, and its autouse guard fails any request to the real Zotero
app (port 23119) or zotero.org."""
import http.client
import json
import socket
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import PurePosixPath, PureWindowsPath
from urllib.parse import quote, unquote, urlencode

import pytest

import test_web
import test_zotero
from confpapers import cli, web, wiki
from confpapers import zotero as Z
from test_web import request
from test_zotero import TARGETS, app
from test_zotero import web as zotero_org

# Fixtures shared with those tests: the sample papers, the fake Zotero, and (autouse) the guard that fails any request
# to the real Zotero app or zotero.org.
store, fake, only_the_fake = test_web.store, test_zotero.fake, test_zotero.only_the_fake

ZOT = {"ids": ["iclr24-diff"]}
WIKI = {"wiki": "w/notes", "ids": ["iclr24-diff"]}


@pytest.fixture(autouse=True)
def no_obsidian(tmp_path, monkeypatch):
    """The list of Obsidian vaults the tests see: none, unless a test writes one (never the user's own)."""
    config = tmp_path / "obsidian.json"
    monkeypatch.setenv("CONFPAPERS_OBSIDIAN_CONFIG", str(config))
    return config


@pytest.fixture
def start(store):
    """start(**make_server options) -> (server, "host:port"), serving the sample papers until the test ends."""
    servers = []

    def run(**kw):
        httpd = web.make_server("127.0.0.1", 0, store, **kw)
        threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
        servers.append(httpd)
        return httpd, f"127.0.0.1:{httpd.server_port}"
    yield run
    for httpd in servers:
        httpd.shutdown()
        httpd.server_close()


def post(base, path, body, headers=None):
    data = body if isinstance(body, str) else json.dumps(body)
    status, _, out = request(base, path, "POST", data, {"Content-Type": "application/json", **(headers or {})})
    return status, json.loads(out)


def get(base, path, headers=None):
    status, _, out = request(base, path, headers=headers)
    return status, json.loads(out)


def saved_titles(fake):
    return [i["title"] for r in fake.sent("POST", "/connector/saveItems") for i in r["json"]["items"]]


def dead_port() -> int:
    with socket.socket() as sock:  # a port nothing listens on
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


# ---------------------------------------------------------------- what the page is told

def test_meta_says_what_the_page_can_add_to(start, tmp_path):
    research, other = tmp_path / "Research" / "confpapers", tmp_path / "Other" / "confpapers"
    _, base = start(wikis=[research, other, research])
    meta = get(base, "/api/meta")[1]
    assert meta["actions"] is True
    assert meta["wikis"] == [["Research/confpapers", str(research.resolve())],
                             ["Other/confpapers", str(other.resolve())]]
    assert (meta["max_zotero"], meta["max_wiki"]) == (cli.MAX_ZOTERO, cli.WIKI_MAX)  # the command line's limits
    assert not (tmp_path / "Research").exists()  # a wiki is made by its first add, not before
    _, base = start()
    assert get(base, "/api/meta")[1]["wikis"] == []


def test_page_has_the_actions(start):
    _, base = start()
    html = request(base, "/")[2].decode()
    for part in ('id="selbar"', 'id="addall"', 'id="tozot"', 'id="towiki"', 'id="pop"', 'id="popfilter"',
                 'role="listbox"', 'id="toast"', 'aria-live="polite"'):
        assert part in html
    assert "`/api/${d.to}`" in web._JS and '"Content-Type": "application/json"' in web._JS
    assert 'link.startsWith("obsidian://open?path=")' in web._JS  # the only kind of link a toast shows


def test_wiki_labels(tmp_path, store):
    a, b = tmp_path / "x" / "Research" / "confpapers", tmp_path / "y" / "Research" / "confpapers"
    vault = tmp_path / "Vault" / "confpapers"
    got = web.wiki_labels([a, vault, b, str(a), tmp_path / "x" / "Research" / "other" / ".." / "confpapers"])
    assert got == {"Research/confpapers": a.resolve(), "Vault/confpapers": vault.resolve(),
                   "Research/confpapers (2)": b.resolve()}
    root = web.Path("/").resolve()  # "/", or "D:\\" on Windows
    assert web.wiki_labels(["/"]) == {str(root): root}
    (tmp_path / "file").write_text("x", encoding="utf-8")
    with pytest.raises(NotADirectoryError, match="is a file, not a folder for a wiki"):  # an OSError: the CLI says it
        web.make_server("127.0.0.1", 0, store, wikis=[tmp_path / "file"])



@pytest.mark.parametrize("path, label", [
    (PurePosixPath("/home/me/Research/confpapers"), "Research/confpapers"),
    (PurePosixPath("/notes"), "notes"),
    (PurePosixPath("/"), "/"),
    (PureWindowsPath(r"C:\Users\me\Research\confpapers"), "Research/confpapers"),
    (PureWindowsPath("D:/notes"), "notes"),
    (PureWindowsPath("D:/"), "D:\\"),
    (PureWindowsPath(r"\\server\share\lab\wiki"), "lab/wiki"),
    (PureWindowsPath(r"\\server\share\wiki"), "wiki"),
    (PureWindowsPath(r"\\server\share"), "\\\\server\\share\\"),
])
def test_a_wikis_label_is_its_last_two_folders_or_its_root(path, label):
    assert web.wiki_label(path) == label

# ---------------------------------------------------------------- the Zotero picker

def test_zotero_picker_lists_the_apps_collections(start, fake):
    app(fake)
    fake.routes["GET /api/"] = (200, {}, "Nothing to see here.")
    _, base = start()
    status, r = get(base, "/api/zotero")
    assert status == 200 and r["default"] == "Inbox" and r["skip"] == ""
    assert r["libraries"] == [
        ["My Library", [["My Library", "Top level", "My Library"], ["My Library/Inbox", "Inbox", "Inbox"],
                        ["My Library/Reading", "Reading", "Reading"],
                        ["My Library/Reading/2024", "Reading / 2024", "Reading / 2024"],
                        ["My Library/Theory", "Theory", "Theory"],
                        ["My Library/Theory/2024", "Theory / 2024", "Theory / 2024"]]],
        ["Lab group", [["Lab group", "Top level", "Lab group"],
                       ["Lab group/Diffusion", "Diffusion", "Lab group / Diffusion"]]]]
    paths = Z._paths(TARGETS["targets"])  # each path is one zotero.save takes, for the collection it's listed as
    assert [Z.find_collection(paths, p) for _, cols in r["libraries"] for p, _, _ in cols] == \
        [t["id"] for t in TARGETS["targets"]]
    assert {(q["method"], q["path"]) for q in fake.requests} == {  # opening the picker only reads
        ("GET", "/connector/ping"), ("POST", "/connector/getSelectedCollection"), ("GET", "/api/")}


def test_zotero_picker_states(start, fake, monkeypatch):
    _, base = start()
    app(fake)
    fake.routes["GET /api/"] = (403, {}, "Local API is not enabled")
    status, r = get(base, "/api/zotero")
    assert status == 200 and r["skip"] == web.SKIP_OFF and "Allow other applications" in r["skip"]
    del fake.routes["GET /api/"]  # Zotero 6
    assert "needs Zotero 7" in get(base, "/api/zotero")[1]["skip"]
    fake.routes.clear()
    status, r = get(base, "/api/zotero")
    assert status == 502 and "something other than Zotero" in r["error"]
    monkeypatch.setattr(Z, "LOCAL", f"http://127.0.0.1:{dead_port()}")
    status, r = get(base, "/api/zotero")
    assert status == 502 and r["error"] == web.ZOTERO_DOWN  # short, for the popover


def test_zotero_picker_and_saving_with_an_api_key(start, fake, monkeypatch):
    """With ZOTERO_API_KEY, zotero.save goes to zotero.org, so the picker lists the collections there."""
    monkeypatch.setenv("ZOTERO_API_KEY", "secret")
    zotero_org(fake, [{"key": "R1", "data": {"key": "R1", "name": "Reading", "parentCollection": False}},
                      {"key": "D2", "data": {"key": "D2", "name": "Diffusion", "parentCollection": "R1"}},
                      {"key": "A3", "data": {"key": "A3", "name": "archive", "parentCollection": False}}])
    _, base = start()
    assert get(base, "/api/zotero") == (200, {"default": None, "skip": "", "libraries": [["zotero.org", [
        ["", "Top level", "your zotero.org library"], ["archive", "archive", "archive"],
        ["Reading", "Reading", "Reading"], ["Reading/Diffusion", "Reading / Diffusion", "Reading / Diffusion"]]]]})
    status, r = post(base, "/api/zotero", {"ids": ["iclr24-diff"], "collection": "Reading/Diffusion"})
    assert status == 200 and r["added"] == 1 and r["where"] == "your zotero.org library, in 'Reading/Diffusion'"
    (w,) = fake.sent("POST", "/web/users/123/items")
    assert w["json"][0]["collections"] == ["D2"] and not fake.sent("POST", "/web/users/123/collections")
    fake.routes["POST /web/users/123/items"] = lambda req: (200, {}, {"failed": {"0": {"code": 413,
                                                                                       "message": "Too long"}}})
    status, r = post(base, "/api/zotero", {"ids": ["nips23-cot"]})
    assert status == 200 and r["added"] == 0 and r["failed"] == [["Chain-of-Thought Prompting Elicits Reasoning",
                                                                  "Too long"]]


# ---------------------------------------------------------------- adding to Zotero

def test_add_picked_papers_to_a_zotero_collection(start, fake):
    app(fake)
    _, base = start()
    status, r = post(base, "/api/zotero", {"ids": ["nips23-cot", "iclr24-diff", "nips23-cot"],
                                           "collection": "My Library/Reading/2024"})
    assert status == 200, r
    assert r == {"added": 2, "skipped": 0, "where": "Zotero, in 'My Library/Reading/2024'", "failed": []}
    assert saved_titles(fake) == ["Chain-of-Thought Prompting Elicits Reasoning",
                                  "Diffusion Models Beat GANs on Image Synthesis"]
    (save,) = fake.sent("POST", "/connector/saveItems")
    (move,) = fake.sent("POST", "/connector/updateSession")
    assert move["json"] == {"sessionID": save["json"]["sessionID"], "target": "C5", "tags": []}
    fake.requests.clear()  # "": the collection selected in Zotero, so nothing to move
    status, r = post(base, "/api/zotero", {"ids": ["iclr23-tta"], "collection": ""})
    assert status == 200 and r["where"] == "Zotero, in 'Inbox'" and not fake.sent("POST", "/connector/updateSession")
    assert saved_titles(fake) == ["Test-Time Adaptation by Entropy Minimization"]


def test_add_every_match_of_a_search(start, fake, store):
    app(fake)
    _, base = start()
    search = urlencode({"q": "diffusion", "v": "ICLR,NeurIPS", "sort": "title"})
    status, r = post(base, "/api/zotero", {"search": search, "collection": "Lab group/Diffusion"})
    assert status == 200 and r["added"] == 2
    assert saved_titles(fake) == [p.title for p in store.search("diffusion", ["ICLR", "NeurIPS"], sort="title")]
    assert fake.sent("POST", "/connector/updateSession")[0]["json"]["target"] == "C9"
    fake.requests.clear()  # the papers like one paper, within the filters
    status, r = post(base, "/api/zotero", {"search": "similar=iclr24-diff&v=CVPR"})
    assert status == 200 and saved_titles(fake) == ["Image Diffusion Without Abstracts"]


def test_more_papers_than_the_cap_need_confirming(start, fake, monkeypatch):
    monkeypatch.setattr(web, "MAX_ZOTERO", 100)
    app(fake)
    _, base = start()
    status, r = post(base, "/api/zotero", {"search": "v=ICML"})  # 130 papers
    assert status == 400 and r["error"] == "that would add 130 papers to Zotero; more than 100 need confirming"
    status, r = post(base, "/api/zotero", {"ids": [f"icml22-{i}" for i in range(101)], "confirm": "yes"})
    assert status == 400 and "confirming" in r["error"]  # only true confirms
    assert not fake.requests  # Zotero wasn't even asked
    status, r = post(base, "/api/zotero", {"search": "v=ICML", "confirm": True})
    assert status == 200 and r["added"] == 130
    assert [len(s["json"]["items"]) for s in fake.sent("POST", "/connector/saveItems")] == [50, 50, 30]
    assert get(base, "/api/meta")[1]["max_zotero"] == 100  # the page asks at the same number


def test_leave_out_papers_the_library_has(start, fake):
    app(fake)
    fake.routes["GET /api/users/0/items/top"] = (200, {}, [{"key": "K1", "data": {
        "key": "K1", "itemType": "conferencePaper", "title": "Diffusion models beat GANs on image synthesis"}}])
    _, base = start()
    status, r = post(base, "/api/zotero", {"ids": ["iclr24-diff", "nips23-cot"], "skip": True})
    assert status == 200 and (r["added"], r["skipped"]) == (1, 1)
    assert saved_titles(fake) == ["Chain-of-Thought Prompting Elicits Reasoning"]
    status, r = post(base, "/api/zotero", {"ids": ["iclr24-diff"], "skip": True})
    assert status == 200 and (r["added"], r["skipped"]) == (0, 1)
    assert len(fake.sent("POST", "/connector/saveItems")) == 1  # nothing new to save: Zotero wasn't asked
    fake.routes["GET /api/users/0/items/top"] = (403, {}, "Local API is not enabled")
    status, r = post(base, "/api/zotero", {"ids": ["nips23-cot"], "skip": True})
    assert status == 502 and "Allow other applications" in r["error"]


def test_zotero_errors_reach_the_page(start, fake, monkeypatch):
    app(fake)
    _, base = start()
    status, r = post(base, "/api/zotero", {"ids": ["iclr24-diff"], "collection": "My Library/Nope"})
    assert status == 502 and "no collection called 'My Library/Nope'" in r["error"]
    assert not fake.sent("POST", "/connector/saveItems")
    monkeypatch.setattr(Z, "LOCAL", f"http://127.0.0.1:{dead_port()}")
    status, r = post(base, "/api/zotero", ZOT)
    assert status == 502 and r["error"].startswith("Zotero isn't running")


# ---------------------------------------------------------------- adding to a wiki

def test_add_to_a_wiki(start, tmp_path):
    folder, other = tmp_path / "Research" / "confpapers", tmp_path / "Vault" / "confpapers"
    _, base = start(wikis=[other, folder])
    status, r = post(base, "/api/wiki", {"wiki": "Research/confpapers", "ids": ["iclr24-diff", "nips23-cot"]})
    assert status == 200, r
    assert (r["wiki"], r["added"], r["already"], r["papers"], r["obsidian"]) == ("Research/confpapers", 2, 0, 2, "")
    notes = list((folder / "papers").glob("*.md"))
    assert {wiki.frontmatter(n.read_text(encoding="utf-8"))["id"] for n in notes} == {"iclr24-diff", "nips23-cot"}
    assert (folder / "refs.bib").is_file() and (folder / "index.md").is_file()
    assert not other.exists()  # only the wiki chosen
    search = urlencode({"q": "diffusion", "v": "ICLR,NeurIPS", "y": "2023-2024"})
    status, r = post(base, "/api/wiki", {"wiki": "Research/confpapers", "search": search})
    assert status == 200 and (r["added"], r["already"], r["papers"]) == (1, 1, 3)
    log = (folder / "log.md").read_text(encoding="utf-8")
    assert "ingest | 2 papers\n" in log and "ingest | diffusion -v ICLR NeurIPS -y 2023-2024\n" in log



def test_a_wiki_in_an_obsidian_vault_gets_a_link_to_open_it(start, tmp_path, no_obsidian):
    vault, outside = tmp_path / "My Vault", tmp_path / "elsewhere" / "notes"
    inside = vault / "Research" / "confpapers"
    vault.mkdir()
    no_obsidian.write_text(json.dumps({"vaults": {"v1": {"path": str(vault), "ts": 1}}}), encoding="utf-8")
    _, base = start(wikis=[inside, outside, vault])
    status, r = post(base, "/api/wiki", {"wiki": "Research/confpapers", "ids": ["iclr24-diff"]})
    assert status == 200 and (r["wiki"], r["added"], r["already"]) == ("Research/confpapers", 1, 0)
    path = r["obsidian"].removeprefix("obsidian://open?path=")
    assert r["obsidian"].startswith("obsidian://open?path=") and " " not in path  # quoted: "My%20Vault"
    assert web.Path(unquote(path)) == inside.resolve() / "index.md"
    status, r = post(base, "/api/wiki", {"wiki": "elsewhere/notes", "ids": ["iclr24-diff"]})
    assert status == 200 and r["added"] == 1 and r["obsidian"] == ""  # Obsidian can't open a folder in no vault
    r = post(base, "/api/wiki", {"wiki": f"{tmp_path.name}/My Vault", "ids": ["iclr24-diff"]})[1]
    assert r["obsidian"] == "obsidian://open?path=" + quote(str(vault.resolve() / "index.md"), safe="/")  # the vault
    no_obsidian.write_text("{not json", encoding="utf-8")
    assert post(base, "/api/wiki", {"wiki": "Research/confpapers", "ids": ["nips23-cot"]})[1]["obsidian"] == ""


def test_wiki_errors_reach_the_page(start, tmp_path, monkeypatch):
    mine = tmp_path / "w" / "notes"
    mine.mkdir(parents=True)
    (mine / "index.md").write_text("# My own index\n", encoding="utf-8")
    _, base = start(wikis=[mine])
    status, r = post(base, "/api/wiki", WIKI)
    assert status == 400 and "wasn't written by confpapers" in r["error"]
    assert (mine / "index.md").read_text(encoding="utf-8") == "# My own index\n"

    def denied(*a, **kw):
        raise PermissionError(13, "Permission denied")
    monkeypatch.setattr(wiki, "build", denied)
    status, r = post(base, "/api/wiki", WIKI)
    assert status == 400 and r["error"] == f"can't write to {mine.resolve()}: Permission denied"


# ---------------------------------------------------------------- refusals

REFUSED = [
    # what a cross-site form, or a fetch() that skips the CORS preflight, can send
    ("/api/zotero", ZOT, {"Content-Type": "text/plain"}, 403),
    ("/api/wiki", WIKI, {"Content-Type": "application/x-www-form-urlencoded"}, 403),
    ("/api/wiki", WIKI, {"Content-Type": "multipart/form-data; boundary=x"}, 403),
    ("/api/zotero", ZOT, {"Content-Type": ""}, 403),
    # requests from another site's page
    ("/api/zotero", ZOT, {"Sec-Fetch-Site": "cross-site"}, 403),
    ("/api/wiki", WIKI, {"Sec-Fetch-Site": "same-site"}, 403),
    ("/api/wiki", WIKI, {"Origin": "https://evil.example"}, 403),
    ("/api/zotero", ZOT, {"Origin": "null"}, 403),
    # DNS rebinding: a foreign Host
    ("/api/zotero", ZOT, {"Host": "evil.example"}, 403),
    ("/api/wiki", WIKI, {"Host": "rebind.attacker.example:8765"}, 403),
    # a wiki is named by its label, only the folders given; never a path
    *[("/api/wiki", {**WIKI, "wiki": name}, {}, 400) for name in
      ("elsewhere", "../notes", "w/../w/notes", "w/notes/..", "/etc", "~", "notes", "W/NOTES", "w\\notes", "", None,
       ["w/notes"], {"path": "/tmp"})],
    # bodies
    ("/api/zotero", "not json", {}, 400),
    ("/api/zotero", [1, 2], {}, 400),
    ("/api/zotero", {"ids": "iclr24-diff"}, {}, 400),
    ("/api/zotero", {"ids": ["iclr24-diff", 3]}, {}, 400),
    ("/api/zotero", {"ids": ["iclr24-diff"], "search": "q=x"}, {}, 400),
    ("/api/zotero", {"search": "q=x" * 1000}, {}, 400),
    ("/api/zotero", {"search": "v=nope"}, {}, 400),
    ("/api/zotero", {"search": "q=nomatchanywhere"}, {}, 400),
    ("/api/zotero", {"ids": []}, {}, 400),
    ("/api/zotero", {"ids": ["not-stored"]}, {}, 400),
    ("/api/zotero", {**ZOT, "collection": ["a"]}, {}, 400),
    ("/api/wiki", {"wiki": "w/notes", "ids": ["not-stored"]}, {}, 400),
]


@pytest.mark.parametrize("path, body, headers, status", REFUSED)
def test_refused(start, fake, tmp_path, path, body, headers, status):
    app(fake)
    _, base = start(wikis=[tmp_path / "w" / "notes"])
    got, r = post(base, path, body, headers)
    assert got == status and r["error"], r
    assert not fake.requests and not (tmp_path / "w").exists()  # Zotero wasn't asked, no folder was made


def test_the_folders_path_is_not_a_name_either(start, fake, tmp_path):
    folder = tmp_path / "w" / "notes"
    folder.mkdir(parents=True)
    _, base = start(wikis=[folder])
    for name in (str(folder), str(folder.resolve()), folder.resolve().as_uri()):
        status, r = post(base, "/api/wiki", {**WIKI, "wiki": name})
        assert status == 400 and r["error"].startswith("no such wiki")
    assert not list(folder.iterdir())


def test_the_picker_is_refused_to_other_sites(start, fake):
    app(fake)
    _, base = start()
    assert request(base, "/api/zotero", headers={"Sec-Fetch-Site": "cross-site"})[0] == 403
    assert request(base, "/api/zotero", headers={"Host": "evil.example"})[0] == 403
    assert not fake.requests


@pytest.mark.parametrize("path, size", [("/api/zotero", (1 << 18) + 1), ("/api/wiki", (1 << 18) + 1),
                                        ("/api/abstracts", 65537)])
def test_oversize_bodies_are_refused_unread(start, path, size, tmp_path):
    _, base = start(wikis=[tmp_path / "w" / "notes"])
    conn = http.client.HTTPConnection(base, timeout=5)
    conn.putrequest("POST", path)
    conn.putheader("Content-Type", "application/json")
    conn.putheader("Content-Length", str(size))
    conn.endheaders()  # and no body: the server answers from the header alone
    assert conn.getresponse().status == 413
    conn.close()


def test_actions_are_off_when_the_page_is_open_to_the_network(start, fake, tmp_path):
    app(fake)
    httpd, base = start(wikis=[tmp_path / "w" / "notes"])
    httpd.loopback = False  # as if started with --host 0.0.0.0
    assert get(base, "/api/meta")[1]["actions"] is False
    for path, body in (("/api/zotero", ZOT), ("/api/wiki", WIKI)):
        assert post(base, path, body) == (403, {"error": web.ACTIONS_OFF})
    assert get(base, "/api/zotero") == (403, {"error": web.ACTIONS_OFF})
    assert not fake.requests and not (tmp_path / "w").exists()
    assert post(base, "/api/abstracts", {"ids": []})[0] == 200  # unchanged
    httpd.remote_actions = True  # make_server(..., remote_actions=True): the user asked for it
    assert get(base, "/api/meta")[1]["actions"] is True
    assert post(base, "/api/zotero", ZOT)[0] == 200 and post(base, "/api/wiki", WIKI)[0] == 200


def test_one_action_of_each_kind_at_a_time(start, fake, tmp_path):
    gate = threading.Event()
    app(fake, save=lambda req: gate.wait(5) and (201, {}, ""))
    _, base = start(wikis=[tmp_path / "w" / "notes"])
    with ThreadPoolExecutor(1) as pool:
        first = pool.submit(post, base, "/api/zotero", ZOT)
        for _ in range(500):  # until Zotero is busy saving
            if fake.sent("POST", "/connector/saveItems"):
                break
            time.sleep(0.01)
        status, r = post(base, "/api/zotero", {"ids": ["nips23-cot"]})
        assert status == 409 and r["error"] == "already adding papers to Zotero; wait for that to finish"
        assert post(base, "/api/wiki", WIKI)[0] == 200  # another kind isn't held up
        gate.set()
        assert first.result()[0] == 200
    assert len(fake.sent("POST", "/connector/saveItems")) == 1
    assert post(base, "/api/zotero", {"ids": ["nips23-cot"]})[0] == 200  # free again


# ---------------------------------------------------------------- serve()

@pytest.mark.parametrize("remote", [False, True])
def test_serve_names_the_wikis_and_what_the_network_can_do(store, tmp_path, monkeypatch, capsys, remote):
    folder, made = tmp_path / "Research" / "confpapers", []
    real = web.make_server

    def make(*a, **kw):
        httpd = real(*a, **kw)
        httpd.loopback = False  # as if listening on 0.0.0.0
        made.append(httpd)

        def stop(*a, **kw):
            raise KeyboardInterrupt
        monkeypatch.setattr(httpd, "serve_forever", stop)
        return httpd
    monkeypatch.setattr(web, "make_server", make)
    web.serve("0.0.0.0", 0, store, open_browser=False, wikis=[folder], remote_actions=remote)
    warning, wikis, browsing = capsys.readouterr().err.splitlines()
    assert wikis == f"Adding to wikis in {folder.resolve()}" and browsing.startswith("Browsing ")
    assert made[0].wikis == {"Research/confpapers": folder.resolve()} and made[0].actions is remote
    assert ("can open this page and add papers to your Zotero and wikis, and press" in warning) is remote


def test_the_lock_is_free_before_the_reply(start, tmp_path, monkeypatch):
    # A reply sent while the action still held its lock let a quick next click get "409 already busy".
    httpd, base = start(wikis=[tmp_path / "w"])
    held = []
    send = web.Handler._send

    def spy(self, status, *a, **k):
        held.append(httpd.locks["/api/wiki"].locked())
        return send(self, status, *a, **k)
    monkeypatch.setattr(web.Handler, "_send", spy)
    ok = post(base, "/api/wiki", {"ids": ["iclr24-diff"], "wiki": f"{tmp_path.name}/w"})
    bad = post(base, "/api/wiki", {"ids": ["iclr24-diff"], "wiki": "no such wiki"})
    assert ok[0] == 200 and bad[0] == 400 and held == [False, False]  # free for a success and an error
