"""`confpapers setup` and `confpapers sync` with no arguments, offline: fake downloads, no terminal."""
import io
import json
from datetime import date

import pytest
import requests

from confpapers import cli, sources, tui
from confpapers.sources import NotAvailable, Paper
from confpapers.store import Store, settings

TODAY = date(2026, 6, 1)
LISTS = {("ICLR", 2024): 2, ("ICML", 2024): 3, ("ICLR", 2025): 1}


@pytest.fixture
def store(tmp_path, monkeypatch):
    def fetch(venue, year):
        if (venue, year) == ("CVPR", 2024):
            raise requests.ConnectionError("no network in tests")
        if (venue, year) not in LISTS:
            raise NotAvailable(f"{venue} {year} has no papers online yet")
        return [Paper(venue, year, f"Diffusion paper {i}", ["Ann Lee"], id=f"{venue}-{year}/{i}")
                for i in range(LISTS[venue, year])]

    monkeypatch.setenv("CONFPAPERS_HOME", str(tmp_path))
    monkeypatch.setenv("NO_COLOR", "1")
    monkeypatch.setattr(sources, "fetch", fetch)
    s = Store(tmp_path / "p.db")
    monkeypatch.setattr(cli, "Store", lambda: s)
    yield s
    s.db.close()


def run(capsys, *args):
    cli.main(list(args))
    return capsys.readouterr()


def fails(capsys, *args) -> str:
    with pytest.raises(SystemExit) as e:
        cli.main(list(args))
    return f"{e.value.code if isinstance(e.value.code, str) else ''}{capsys.readouterr().err}"


# ---------------------------------------------------------------- years

@pytest.mark.parametrize("years, spec", [([2024, 2025, 2026], "2024-"), ([2026], "2026-"), ([2024], "2024"),
                                         ([2019, 2022, 2023, 2024], "2019,2022-2024")])
def test_years_spec(years, spec):
    assert tui.years_spec(years, 2026) == spec
    assert tui.resolve_years(spec, 2026) == years


def test_open_ranges_grow_with_the_latest_year():
    assert tui.resolve_years("2024-", 2027) == [2024, 2025, 2026, 2027]
    assert tui.resolve_years("all", 2026)[0] == 1987
    assert tui.years_label("2024-", 2026) == "2024-2026" and tui.years_label("all", 2026) == "all years"


def test_venue_years_leave_out_years_a_venue_did_not_meet():
    assert tui.venue_years(["ICCV", "ECCV"], [2024, 2025]) == [("ICCV", 2025), ("ECCV", 2024)]


# ---------------------------------------------------------------- picker

class Terminal(io.StringIO):
    encoding = "utf-8"


def pick(store, keys, saved=None):
    out = Terminal()
    return tui.pick(store, saved, keys=keys, out=out, today=TODAY, width=100), out.getvalue()


def test_enter_alone_takes_the_suggested_answers(store):
    got, screen = pick(store, ["enter", "enter", "enter"])
    assert got == (["ICML", "NeurIPS", "ICLR"], "2024-")
    assert "What do you work on?" in screen and "Which years?" in screen and "(Y/n)" in screen
    assert "Download about 4" in screen  # an estimate of the papers, before anything is fetched
    assert screen.endswith("\x1b[?25h")  # the cursor is shown again


def test_choose_conferences(store):
    got, screen = pick(store, ["5", "down", "down", "down", "space", "enter", "down", "enter", "y"])
    assert got == (["ICML", "NeurIPS", "ICLR", "CVPR"], "2022-")
    assert "space to select, enter to continue" in screen


def test_enter_with_nothing_ticked_takes_the_highlighted_conference(store):
    got, _ = pick(store, ["5", "a", "a", "down", "enter", "enter", "enter"])
    assert got == (["NeurIPS"], "2024-")


def test_esc_goes_back_and_n_returns_to_the_years(store):
    got, _ = pick(store, ["enter", "esc", "down", "enter", "enter", "n", "down", "down", "enter", "enter"])
    assert got == (["CVPR", "ICCV", "ECCV"], "2017-")


def test_quit(store):
    assert pick(store, ["esc"])[0] is None
    got, screen = pick(store, ["enter", "q"])
    assert got is None and "Nothing downloaded" in screen


def test_number_keys_pick_directly(store):
    assert pick(store, ["4", "4", "enter"])[0] == (list(sources.VENUES), "all")


def test_an_earlier_choice_is_offered_first(store):
    got, screen = pick(store, ["enter", "enter", "enter"], {"venues": ["EMNLP", "CVPR"], "years": "2019-2021"})
    assert got == (["EMNLP", "CVPR"], "2019-2021") and "As before" in screen
    assert pick(store, ["enter", "enter", "enter"], {"venues": ["CVPR", "ICCV", "ECCV"], "years": "all"})[0] == \
        (["CVPR", "ICCV", "ECCV"], "all")


def test_nothing_to_confirm_when_all_is_stored(store):
    store.ensure(["ICLR"], [2024, 2025])
    got, screen = pick(store, ["enter", "enter"], {"venues": ["ICLR"], "years": "2024-2025"})
    assert got == (["ICLR"], "2024-2025") and "already stored" in screen and "(Y/n)" not in screen


def test_pick_draws_plain_symbols_where_the_terminal_lacks_them(store):
    class Latin1(io.StringIO):
        encoding = "latin-1"
    out = Latin1()
    tui.pick(store, keys=["5", "enter", "enter", "enter"], out=out, today=TODAY)
    out.getvalue().encode("latin-1")  # nothing it can't show


def test_estimates():
    assert tui._estimate([("ICLR", 2024), ("ICML", 2024)]) == 2260 + 2610
    assert tui._estimate([("ICML", 2031)]) == tui.PAPERS["ICML"][2026]  # a newer year: like the latest
    assert tui._about(43250) == "about 43,000" and tui._about(380) == "about 380"


def test_ask_as_numbered_questions(store):
    def answers(*texts):
        it = iter(texts)
        return lambda prompt: next(it)
    out = io.StringIO()
    assert tui.ask(store, read=answers("", "", ""), out=out, today=TODAY) == (["ICML", "NeurIPS", "ICLR"], "2024-")
    assert "1) Machine learning" in out.getvalue()
    assert tui.ask(store, read=answers("5", "iclr cvpr", "2", "n"), out=io.StringIO(), today=TODAY) is None
    out = io.StringIO()
    assert tui.ask(store, read=answers("9", "5", "acl", "iclr", "4", ""), out=out, today=TODAY) == (["ICLR"], "all")
    assert "Type a number from 1 to 5" in out.getvalue() and "unknown venue 'acl'" in out.getvalue()


def test_failures_are_grouped_by_cause():
    errors = [f"CVPR {y}: refused" for y in (2013, 2014, 2015)] + ["ICCV 2025: refused", "ICLR 2017: HTTP 500"]
    assert tui.group_failures(errors) == ["CVPR 2013-2015, ICCV 2025: refused", "ICLR 2017: HTTP 500"]


# ---------------------------------------------------------------- download

def test_download_shows_each_venue_and_a_summary(store):
    out = io.StringIO()
    assert tui.download(store, ["ICML", "ICLR"], [2024, 2025], out=out) == 0
    text = out.getvalue()
    assert "Downloading 4 venue-years" in text and "Stored 6 papers" in text and "not online yet" in text
    assert {(v, y) for v, y in store.synced()} == {("ICML", 2024), ("ICLR", 2024), ("ICLR", 2025)}
    out = io.StringIO()
    assert tui.download(store, ["ICLR"], [2024], out=out) == 0
    assert "already stored" in out.getvalue()


def test_download_reports_failures(store):
    out = io.StringIO()
    assert tui.download(store, ["CVPR", "ICLR"], [2024], out=out, tips=False) == 1
    text = out.getvalue()
    assert "CVPR 2024: no network in tests" in text and "confpapers sync later" in text and "Try" not in text
    assert ("ICLR", 2024) in store.synced()


# ---------------------------------------------------------------- commands

def test_setup_with_flags_downloads_and_saves_the_choice(store, capsys):
    err = run(capsys, "setup", "-v", "iclr", "icml", "-y", "2024").err
    assert "downloading ICLR, ICML, 2024" in err
    assert set(store.synced()) == {("ICLR", 2024), ("ICML", 2024)}
    assert settings()["setup"] == {"venues": ["ICLR", "ICML"], "years": "2024"}
    assert "up to date: ICLR, ICML, 2024" in run(capsys, "sync").err


def test_setup_all_years(store, capsys, monkeypatch):
    monkeypatch.setattr(store, "ensure", lambda *a, **k: None)
    run(capsys, "setup", "-v", "eccv", "-y", "all")
    assert settings()["setup"] == {"venues": ["ECCV"], "years": "all"}


def test_setup_outside_a_terminal_needs_flags(store, capsys):
    assert "outside a terminal, name the conferences and years" in fails(capsys, "setup")
    assert "offline mode: setup needs the network" in fails(capsys, "--offline", "setup", "-v", "iclr")


def test_sync_with_no_arguments_updates_the_setup_choice(store, capsys, monkeypatch):
    assert "run confpapers setup" in fails(capsys, "sync")
    store.ensure(["ICLR"], [2024])
    json.dumps(settings())
    from confpapers.store import save_settings
    save_settings(setup={"venues": ["ICLR"], "years": "2024-"})
    err = run(capsys, "sync").err
    assert "ICLR 2025: 1 papers" in err  # the next year, and the one after it is checked too
    assert ("ICLR", 2025) in store.synced()
    assert "name venues and years" in fails(capsys, "sync", "2024")


def test_search_with_nothing_stored(store, capsys, monkeypatch):
    assert "run confpapers setup to choose" in fails(capsys, "search", "diffusion")
    # in a terminal, it offers setup and then searches
    monkeypatch.setattr(tui, "interactive", lambda stream=None: True)
    monkeypatch.setattr(tui, "pick", lambda store, saved: (["ICLR"], "2024"))
    monkeypatch.setattr(tui, "download", lambda store, venues, years, tips: store.ensure(venues, years) or 0)
    got = run(capsys, "search", "diffusion", "--compact")
    assert "Nothing is downloaded yet" in got.err and "Diffusion paper" in got.out
    assert settings()["setup"] == {"venues": ["ICLR"], "years": "2024"}


def test_download_holds_warnings_until_the_end(store, monkeypatch):
    real = sources.fetch

    def fetch(venue, year):
        import warnings
        warnings.warn(f"{venue} {year}: the proceedings list only 64 papers so far")
        return real(venue, year)
    monkeypatch.setattr(sources, "fetch", fetch)
    out = io.StringIO()
    tui.download(store, ["ICLR"], [2024], out=out)
    text = out.getvalue()
    assert text.index("Stored 2 papers") < text.index("note: ICLR 2024: the proceedings list only 64 papers")


def test_wrapped_lines_are_counted_when_redrawing():
    out = io.StringIO()
    screen = tui._Screen(out, cols=10)
    screen.draw(["x" * 25, "\x1b[1mshort\x1b[0m"])
    assert screen.rows == 4  # 3 rows for the long line, 1 for the styled one
    screen.draw(["y"])
    assert "\x1b[4F" in out.getvalue()
