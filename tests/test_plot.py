import re
import xml.etree.ElementTree as ET

import pytest

from confpapers import plot

ROWS = [  # (venue, year, matching, all): ICCV only in odd years, ECCV only in even ones
    ("ICLR", 2021, 3, 860), ("ICLR", 2022, 9, 1095), ("ICLR", 2023, 40, 1574), ("ICLR", 2024, 120, 2260),
    ("NeurIPS", 2021, 5, 2334), ("NeurIPS", 2022, 12, 2671), ("NeurIPS", 2023, 80, 3540), ("NeurIPS", 2024, 150, 4494),
    ("ICCV", 2021, 2, 1617), ("ICCV", 2023, 30, 2160), ("ECCV", 2022, 4, 1645), ("ECCV", 2024, 60, 2387),
]


def parse(svg: str) -> ET.Element:
    return ET.fromstring(svg)  # raises if the SVG isn't well-formed XML


def texts(svg: str) -> str:
    return " ".join(t.strip() for t in parse(svg).itertext())


def test_svg_is_valid_and_says_the_right_numbers():
    svg = plot.trend_svg(ROWS, "diffusion")
    root = parse(svg)
    assert root.tag.endswith("svg")
    words = texts(svg)
    # 2024 combined: (120 + 150 + 60) / (2260 + 4494 + 2387) = 3.6%
    assert "3.6%" in words and "of papers in 2024" in words
    for v in ("ICLR", "NeurIPS", "ICCV", "ECCV"):
        assert v in words
    assert "“diffusion”" in words and "🚀" in words
    assert "330 papers" not in words  # the headline is a share, not a count
    assert "2024: 3.6% — 330 of 9,141 papers" in words  # hover tooltip of the hero point


def test_biennial_venues_are_drawn_as_lines_not_dots():
    svg = plot.trend_svg(ROWS, "x")
    # every venue card draws a curve: hero + 4 venues, each a line and an area
    assert svg.count('class="draw"') == 5


def test_untrusted_text_is_escaped_and_control_characters_dropped():
    evil = '<script>alert(1)</script> & "q" \x1b[31m\u202e'
    svg = plot.trend_svg([("Evil<Venue>", 2024, 1, 10), ("ICLR", 2024, 2, 10)], evil)
    parse(svg)  # still well-formed
    assert "<script" not in svg and "\x1b" not in svg and "\u202e" not in svg
    assert "&lt;script&gt;" in svg and "Evil&lt;Venue&gt;" in svg


def test_counts_metric_and_single_venue_and_single_year():
    svg = plot.trend_svg([("ICML", 2024, 42, 2610)], "lora", metric="count")
    words = texts(svg)
    assert "42" in words and "papers in 2024" in words and "BY VENUE" not in words
    parse(svg)


def test_no_matches_still_draws():
    svg = plot.trend_svg([("ICML", 2023, 0, 2000), ("ICML", 2024, 0, 2600)], "nothing here")
    assert "🤷" in texts(svg)
    parse(svg)


def test_falling_topic_gets_a_falling_emoji_and_peak_label():
    rows = [("ICML", 2020, 50, 1000), ("ICML", 2022, 80, 1200), ("ICML", 2024, 20, 2600)]
    words = texts(plot.trend_svg(rows, "gans"))
    assert "📉" in words and "peak" in words


def test_bad_arguments():
    with pytest.raises(ValueError, match="nothing to plot"):
        plot.trend_svg([], "x")
    with pytest.raises(ValueError, match="metric"):
        plot.trend_svg(ROWS, metric="bogus")
    with pytest.raises(ValueError, match="theme"):
        plot.trend_svg(ROWS, theme="neon")


def test_output_is_stable():
    assert plot.trend_svg(ROWS, "a") == plot.trend_svg(ROWS, "a")
    assert plot.trend_svg(ROWS, "a", theme="light") != plot.trend_svg(ROWS, "a")


def test_still_image_has_no_animation():
    assert "@keyframes" in plot.trend_svg(ROWS, "a")
    assert "@keyframes" not in plot.trend_svg(ROWS, "a", animate=False)


def test_smooth_curve_never_overshoots_the_data():
    pts = [(0, 100.0), (10, 100.0), (20, 20.0), (30, 0.0), (40, 0.0), (50, 90.0)]
    ys = [float(y) for y in re.findall(r"[\d.]+,([\d.]+)", plot._smooth(pts))]
    assert min(ys) >= 0.0 and max(ys) <= 100.0


def test_venue_colors_are_fixed_per_venue():
    assert plot.venue_color("ICLR") == plot.venue_color("ICLR")
    assert len({plot.venue_color(v) for v in ("ICML", "NeurIPS", "ICLR", "CVPR", "ICCV", "ECCV", "EMNLP")}) == 7
    assert plot.venue_color("Some Workshop").startswith("#")


def test_save_svg_html_and_names(tmp_path):
    p = plot.save_trend(ROWS, tmp_path / "t.svg", "diffusion")
    parse(p.read_text(encoding="utf-8"))
    h = plot.save_trend(ROWS, tmp_path / "t.html", "diffusion <b>").read_text(encoding="utf-8")
    assert "<svg" in h and "<table>" in h and "<script" not in h and "default-src 'none'" in h
    assert "diffusion &lt;b&gt;" in h
    assert plot.save_trend(ROWS, tmp_path / "noext", "x").suffix == ".svg"
    assert plot.default_name('mamba OR "state space"') == "trend-mamba-or-state-space.svg"
    assert plot.default_name("", ".png") == "trend-papers.png"


def test_png_without_a_browser_says_what_to_do(tmp_path, monkeypatch):
    monkeypatch.setattr(plot, "_chrome", lambda: None)
    with pytest.raises(RuntimeError, match=r"needs Chrome, Chromium, Edge or Brave installed; save as \.svg or \.html"):
        plot.save_trend(ROWS, tmp_path / "t.png", "x")


@pytest.mark.parametrize("name", ["google-chrome", "chromium", "microsoft-edge", "brave-browser"])
def test_png_finds_each_browser_the_message_names(monkeypatch, name):
    monkeypatch.setattr(plot.shutil, "which", lambda n: f"/usr/bin/{n}" if n == name else None)
    assert plot._chrome() == f"/usr/bin/{name}"


def test_sources_have_no_hidden_characters():
    """Bidi controls, zero-width and other invisible characters are written as escapes, never literally."""
    import unicodedata
    from pathlib import Path
    root = Path(__file__).resolve().parent.parent
    for rel in ("confpapers/display.py", "confpapers/plot.py", "confpapers/web.py",
                "tests/test_display.py", "tests/test_plot.py", "tests/test_web.py"):
        text = (root / rel).read_text(encoding="utf-8")
        hidden = {f"U+{ord(c):04X}" for c in text if c not in "\n\t" and unicodedata.category(c) in ("Cc", "Cf", "Zl", "Zp")}
        assert not hidden, (rel, sorted(hidden))


def test_niche_topic_reads_cleanly():
    rows = [("ICML", 2023, 0, 1828), ("ICML", 2024, 1, 2610), ("ICML", 2026, 9, 6552),
            ("NeurIPS", 2023, 0, 3540), ("NeurIPS", 2024, 1, 4493), ("NeurIPS", 2026, 8, 9094)]
    share = texts(plot.trend_svg(rows, "tabular foundation models"))
    assert "first in 2024" in share and "0.0%" not in share
    assert "0.14%" in share and "0.09%" in share  # same precision everywhere
    assert "0.025%" not in share and "0.100%" not in share  # tidy ticks
    count = texts(plot.trend_svg(rows, "tabular foundation models", metric="count"))
    assert "17" in count and "0.14% of 2026 papers" in count and "9 papers in 2026" not in count


def test_headline_and_cards_share_one_precision():
    # combined peaks under 0.1% (3 decimals on its own) while ICML tops 0.1% (2 decimals): use 2 everywhere
    rows = [("ICML", 2025, 3, 3330), ("ICML", 2026, 9, 6552), ("NeurIPS", 2025, 5, 5857), ("NeurIPS", 2026, 8, 9094),
            ("ICLR", 2025, 0, 3703), ("ICLR", 2026, 2, 5351)]
    words = texts(plot.trend_svg(rows, "tfm"))
    assert "0.09%" in words and "0.14%" in words and "0.090%" not in words
