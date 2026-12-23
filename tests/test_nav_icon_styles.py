"""Idee dce2e57f: Jedes Kopfzeilen-Icon aus NAV_LINKS braucht die gemeinsame
Kreis-Regel in style.css - fehlte sie (Testbereich-Link), erschien das Icon
blau und ohne Rahmen."""
import json
import re
import subprocess
from pathlib import Path

import pytest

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


# Idee be0d439f: kurzes Wort unter jedem Navigations-Symbol (am Handy gibt es keinen Tooltip).
NAV_WORDS = {
    "conversation-link": ("Chat", "Chat"),
    "creative-link": ("Kreativ", "Create"),
    "explore-link": ("Explore", "Explore"),
    "import-link": ("Quellen", "Sources"),
    "question-log-link": ("Fragen", "Questions"),
    "changelog-link": ("Protokoll", "Changes"),
    "varianten-link": ("Varianten", "Variants"),
    "answer-review-link": ("Bewerten", "Review"),
    "evaluation-link": ("Analyse", "Stats"),
}


def test_every_nav_link_has_a_word_in_both_languages():
    header = (ROOT / "static/header.js").read_text(encoding="utf-8")
    nav = header[header.index("const NAV_LINKS"):]
    keys = dict(re.findall(r"id: '([\w-]+)'.*?wordKey: '([\w.]+)'", nav[:nav.index("];")]))
    assert set(keys) == set(NAV_WORDS)
    for n, lang in enumerate(("de", "en")):
        texts = json.loads((ROOT / f"static/i18n/{lang}.json").read_text(encoding="utf-8"))
        assert {i: texts[k] for i, k in keys.items()} == {i: w[n] for i, w in NAV_WORDS.items()}
        assert texts["nav.more"] == ("Mehr", "More")[n]
    # Der Mehr-Knopf steht nicht in NAV_LINKS: applyNavTexts setzt sein Wort.
    texts_fn = header[header.index("function applyNavTexts"):header.index("function syncMoreMenu")]
    assert "nav.more'" in texts_fn
    # Screenreader lesen aria-label, das sichtbare Wort nicht zusätzlich.
    assert "'aria-hidden', 'true'" in header[header.index("function navWord"):header.index("function buildNavLink")]


def _rule(selector):
    css = re.sub(r"/\*.*?\*/", "", (ROOT / "static/style.css").read_text(encoding="utf-8"), flags=re.S)
    found = [body for sel, body in re.findall(r"([^{}]+)\{([^{}]*)\}", css)
             if selector in [" ".join(s.split()) for s in sel.split(",")]]
    assert found, selector
    return " ".join(found)


def test_nav_word_hangs_below_the_circle_without_taking_width():
    body = _rule(".nav-word")
    # absolut: navFitsInOneRow misst nur die Kreise.
    assert "position: absolute" in body and "top: 100%" in body and "white-space: nowrap" in body
    # eigene Farbe: beim Hover ist die Kreisschrift so hell wie der Seitengrund.
    assert "color: var(--color-text-muted)" in body


def test_nav_word_hides_in_compact_header():
    assert "opacity: 0" in _rule("#site-header.site-header--compact .nav-word")


def test_long_user_name_is_cut_off_with_ellipsis():
    body = _rule(".auth-username-label")
    assert "text-overflow: ellipsis" in body and "overflow: hidden" in body and "max-width:" in body


@pytest.mark.parametrize("lang", ["de", "en"])
def test_accessible_name_contains_the_visible_word(lang):
    """WCAG 2.5.3: wer das sichtbare Wort sagt, trifft den Knopf."""
    header = (ROOT / "static/header.js").read_text(encoding="utf-8")
    nav = header[header.index("const NAV_LINKS"):]
    links = re.findall(r"id: '([\w-]+)'.*?titleKey: '([\w.]+)'.*?wordKey: '([\w.]+)'", nav[:nav.index("];")])
    links.append(("nav-more-button", "nav.moreTitle", "nav.more"))
    start = header.index("function navLabel") if "function navLabel" in header else header.index("function applyNavTexts")
    functions = header[start:header.index("function syncMoreMenu")]
    dictionary = (ROOT / f"static/i18n/{lang}.json").read_text(encoding="utf-8")
    script = f"""
const dict = {dictionary};
const t = (k) => dict[k];
const NAV_LINKS = {json.dumps([{"id": i, "titleKey": k, "wordKey": w} for i, k, w in links[:-1]])};
const els = {{}};
const make = () => {{ const word = {{}}; const attrs = {{}}; return {{ attrs, setAttribute: (k, v) => {{ attrs[k] = v; }}, querySelector: () => word }}; }};
const document = {{ getElementById: (id) => (els[id] ??= make()), querySelector: () => null }};
function syncMoreMenu() {{}}
function syncNavCollapse() {{}}
{functions}
applyNavTexts();
console.log(JSON.stringify(Object.fromEntries(Object.entries(els).map(([id, e]) => [id, [e.title, e.attrs['aria-label']]]))));
"""
    result = subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True)
    got = json.loads(result.stdout)
    texts = json.loads(dictionary)
    for element_id, title_key, word_key in links:
        word, title = texts[word_key], texts[title_key]
        expected = title if word.lower() in title.lower() else f"{word}: {title}"
        assert got[element_id] == [title, expected], element_id
