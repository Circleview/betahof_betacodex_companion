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
