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


def test_more_menu_follows_measured_fit_not_fixed_width():
    """Idee a31f86f0: Das Mehr-Menü greift, wenn die Leiste nicht in eine Zeile
    passt (gemessen in header.js), nicht ab fester Breite."""
    css = (ROOT / "static/style.css").read_text(encoding="utf-8")
    hide = css.index(".nav-more-item {\n  display: none")
    rule_start = css.rindex("}", 0, hide) + 1
    assert "@media" not in css[rule_start:hide], css[rule_start:hide]
    assert "site-header--nav-collapsed" in css[rule_start:hide]
    js = (ROOT / "static/header.js").read_text(encoding="utf-8")
    assert "ResizeObserver" in js and "navFitsInOneRow" in js


def test_more_menu_cancels_popover_centering():
    """Fehler-Check 6c29251b: Zwischen 481 und 1019 px erbte das Mehr-Menü
    transform: translateX(-50%) von .popover und lag 130 px zu weit links."""
    css = (ROOT / "static/style.css").read_text(encoding="utf-8")
    start = css.index(".nav-more .nav-more-menu {")
    assert "transform: none" in css[start:css.index("}", start)]


def test_nav_circles_are_44px_on_touch_screens():
    """Idee be0d439f: Tippflächen am Handy."""
    css = (ROOT / "static/style.css").read_text(encoding="utf-8")
    header = (ROOT / "static/header.js").read_text(encoding="utf-8")
    nav = header[header.index("const NAV_LINKS"):]
    ids = re.findall(r"id: '([\w-]+)'", nav[:nav.index("];")])
    coarse = css[css.index("@media (pointer: coarse) {"):]
    rules = re.findall(r"([^{}]+)\{([^{}]*)\}", coarse)
    selectors = ",".join(s for s, body in rules if "min-width: 44px" in body and "min-height: 44px" in body)
    found = {s.strip() for s in selectors.split(",")}
    assert {f"#{i}" for i in ids} | {".nav-more-button"} <= found
