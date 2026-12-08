"""Idee dce2e57f: Jedes Kopfzeilen-Icon aus NAV_LINKS braucht die gemeinsame
Kreis-Regel in style.css - fehlte sie (Testbereich-Link), erschien das Icon
blau und ohne Rahmen."""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_every_nav_link_has_circle_style():
    header = (ROOT / "static/header.js").read_text(encoding="utf-8")
    nav = header[header.index("const NAV_LINKS"):]
    nav = nav[:nav.index("];")]
    ids = re.findall(r"id: '([\w-]+)'", nav)
    css = (ROOT / "static/style.css").read_text(encoding="utf-8")
    rule_start = css.index("#conversation-link,")
    selectors = css[rule_start:css.index("{", rule_start)]
    assert ids and all(f"#{i}" in selectors for i in ids), (ids, selectors)
    assert ".nav-more-button" in selectors


def test_more_menu_kicks_in_before_header_wraps():
    """Idee 9d6a8257: Mit allen neun Admin-Symbolen passt der Header erst ab 990 px
    in eine Zeile (gemessen 2026-12-08 per Playwright, 985 px = zwei Zeilen, 990 px = eine). Darunter wechselte er beim Scrollen
    zwischen ein und zwei Zeilen (kompakter Header ohne Markenname) - das
    Flackern. Das Mehr-Menü muss deshalb schon unterhalb dieser Breite greifen."""
    css = (ROOT / "static/style.css").read_text(encoding="utf-8")
    hide = css.index(".nav-more-item {\n    display: none !important;")
    media = css.rindex("@media", 0, hide)
    width = int(re.search(r"max-width:\s*(\d+)px", css[media:hide]).group(1))
    assert width >= 990, width


def test_more_menu_cancels_popover_centering():
    """Fehler-Check 6c29251b: Zwischen 481 und 1019 px erbte das Mehr-Menü
    transform: translateX(-50%) von .popover und lag 130 px zu weit links."""
    css = (ROOT / "static/style.css").read_text(encoding="utf-8")
    start = css.index(".nav-more .nav-more-menu {")
    assert "transform: none" in css[start:css.index("}", start)]
