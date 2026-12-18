"""Idee 9d6a8257: Seite Auswertung - i18n-Schluessel in DE und EN, Nav-Eintrag nur
fuer system_admin und im Mehr-Menue, kein innerHTML mit Daten, 403/409-Zustaende."""
import json
import re
from pathlib import Path

STATIC = Path(__file__).resolve().parent.parent / "static"


def _src():
    return (STATIC / "evaluation.js").read_text(encoding="utf-8") + (STATIC / "evaluation.html").read_text(encoding="utf-8")


def _i18n(lang):
    return json.loads((STATIC / "i18n" / f"{lang}.json").read_text(encoding="utf-8"))


def test_used_i18n_keys_exist_in_both_languages():
    src = _src()
    keys = set(re.findall(r"""['"`](evaluation\.[\w.]+)['"`]""", src))
    keys |= set(re.findall(r'data-i18n[\w-]*="([\w.]+)"', src))
    keys.add("index.viewEvaluation")
    assert len(keys) > 8, keys
    for lang in ("de", "en"):
        d = _i18n(lang)
        assert not [k for k in keys if k not in d], lang


def test_fixed_notices_are_bilingual():
    de, en = _i18n("de"), _i18n("en")
    assert "A, B oder C" in de["evaluation.servedNote"] and "onlyANote" not in de
    assert "A, B or C" in en["evaluation.servedNote"] and "onlyANote" not in en
    assert "Konversationsnote" in de["evaluation.servedNote"]
    assert "conversation rating" in en["evaluation.servedNote"]
    assert de["index.viewEvaluation"] == "Auswertung" and en["index.viewEvaluation"] == "Evaluation"
    assert "Beta-Kodex" in de["evaluation.pageTitle"] and "BetaCodex" in en["evaluation.pageTitle"]


def test_nav_link_only_for_system_admin_in_more_menu():
    header = (STATIC / "header.js").read_text(encoding="utf-8")
    assert re.search(
        r"id: 'evaluation-link', href: '/evaluation.html', icon: EVALUATION_ICON, "
        r"titleKey: 'index.viewEvaluation', gated: 'system_admin', more: true", header)
    assert "const EVALUATION_ICON" in header


def test_nav_link_in_both_style_selector_lists():
    css = (STATIC / "style.css").read_text(encoding="utf-8")
    assert css.count("#evaluation-link") >= 2


def test_no_inner_html_with_data():
    js = (STATIC / "evaluation.js").read_text(encoding="utf-8")
    assert "innerHTML" not in js and "insertAdjacentHTML" not in js
    assert "createElementNS" in js


def test_states_403_and_409():
    js = (STATIC / "evaluation.js").read_text(encoding="utf-8")
    assert "res.status === 403" in js and "res.status === 409" in js
    assert "/api/evaluation" in js


def test_correlation_and_curve_need_three_points():
    js = (STATIC / "evaluation.js").read_text(encoding="utf-8")
    assert re.search(r"MIN_N\s*=\s*3", js)


def test_tooltip_is_clamped_to_viewport():
    js = (STATIC / "evaluation.js").read_text(encoding="utf-8")
    assert "window.innerWidth" in js and "Math.max(" in js and re.search(r"Math\.min\(", js)


def test_gauss_charts_explain_mean_and_sigma_lines():
    # Nutzerwunsch 2026-12-09: Bedeutung der gestrichelten Linien in beiden Diagrammen
    html = (STATIC / "evaluation.html").read_text(encoding="utf-8")
    assert html.count('data-i18n="evaluation.keySigma"') == 2 and html.count('data-i18n="evaluation.keyMean"') == 2
    de, en = _i18n("de"), _i18n("en")
    assert "σ" in de["evaluation.keySigma"] and "σ" in en["evaluation.keySigma"]


# Idee ec21da55: Abschnitt "Quellen-Nutzung" (anonyme Zählung), unabhängig vom Varianten-Schalter.
TRACKING_EVENTS = [
    "cite_open", "cite_author", "cite_original", "used_summary", "used_original",
    "used_author", "list_summary", "list_original", "list_author_filter",
]


def test_tracking_section_has_own_fetch_and_sits_outside_variant_content():
    html = (STATIC / "evaluation.html").read_text(encoding="utf-8")
    js = (STATIC / "evaluation.js").read_text(encoding="utf-8")
    assert 'id="eval-tracking"' in html
    assert html.index('id="eval-tracking"') > html.index('id="eval-content"')
    assert "/api/source-tracking" in js


def test_tracking_labels_exist_in_both_languages():
    for lang in ("de", "en"):
        d = _i18n(lang)
        missing = [e for e in TRACKING_EVENTS if f"evaluation.tracking.event.{e}" not in d]
        assert not missing, (lang, missing)
        for key in ("heading", "hint", "colEvent", "colPeriod", "colTotal", "colPer100", "conversations"):
            assert f"evaluation.tracking.{key}" in d, (lang, key)
    assert "ungeprüft" in _i18n("de")["evaluation.tracking.hint"].lower()
    assert "unchecked" in _i18n("en")["evaluation.tracking.hint"].lower()


def test_tracking_per100_skipped_for_list_events_and_hint_says_so():
    js = (STATIC / "evaluation.js").read_text(encoding="utf-8")
    assert "startsWith('list_')" in js
    assert "Quellenseite" in _i18n("de")["evaluation.tracking.hint"]
    assert "source page" in _i18n("en")["evaluation.tracking.hint"]


def test_tracking_period_select_offers_fixed_ranges_and_reloads():
    html = (STATIC / "evaluation.html").read_text(encoding="utf-8")
    js = (STATIC / "evaluation.js").read_text(encoding="utf-8")
    select = re.search(r'<select id="eval-tracking-days"[^>]*>(.*?)</select>', html, re.S)
    assert select, "Auswahl fehlt"
    values = re.findall(r'<option value="(\d+)"', select.group(1))
    assert values == ["7", "30", "90", "365", "730"]
    assert re.search(r'<option value="30"[^>]*selected', select.group(1))
    assert html.index('id="eval-tracking-days"') > html.index('id="eval-tracking"')
    assert "/api/source-tracking?days=" in js
    assert re.search(r"eval-tracking-days'\)\.addEventListener\('change'", js)


def test_tracking_period_labels_exist_in_both_languages():
    for lang in ("de", "en"):
        d = _i18n(lang)
        for key in ("range", "range.7", "range.30", "range.90", "range.365", "range.730"):
            assert f"evaluation.tracking.{key}" in d, (lang, key)
        assert "30" not in d["evaluation.tracking.colPeriod"], lang
        assert "30" not in d["evaluation.tracking.colPer100"], lang


def test_tracking_ignores_outdated_responses_when_range_changes_fast():
    # Regression: 365 → Gesamt schnell gewählt; die spätere 365-Antwort überschrieb „Gesamt“.
    js = (STATIC / "evaluation.js").read_text(encoding="utf-8")
    body = js[js.index("async function loadTracking"):]
    body = body[: body.index("\n}\n")]
    assert re.search(r"const\s+req\s*=\s*\+\+trackingReq", body)
    assert re.search(r"if\s*\(\s*req\s*!==\s*trackingReq\s*\)\s*return", body)
    assert body.index("req !== trackingReq") < body.index("tracking = ")
