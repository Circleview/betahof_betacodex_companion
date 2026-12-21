"""Idee 9d6a8257: Seite Auswertung - i18n-Schluessel in DE und EN, Nav-Eintrag nur
fuer system_admin und im Mehr-Menue, kein innerHTML mit Daten, 403/409-Zustaende."""
import json
import re
from pathlib import Path

from app import source_tracking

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


def test_tracking_tooltip_is_not_clipped_by_scroll_container():
    # Nur die Tabelle scrollt; der Tooltip liegt außerhalb, sonst wird er links abgeschnitten.
    html = (STATIC / "evaluation.html").read_text(encoding="utf-8")
    css = (STATIC / "style.css").read_text(encoding="utf-8")
    assert html.index('id="eval-tracking-tip"') < html.index('class="eval-table-scroll"') < html.index('id="eval-tracking-rows"')
    assert re.search(r"\.eval-table-scroll \{\s*overflow-x: auto", css)
    assert not re.search(r"#eval-tracking \{[^}]*overflow", css)


def test_distributions_explain_mean_and_sigma():
    # Nutzerwunsch 2026-12-09: Bedeutung der Linien; Balken bei Nützlichkeit und Ø Rang mit gleicher Legende
    html = (STATIC / "evaluation.html").read_text(encoding="utf-8")
    for key in ("keyBarSigma", "keyBarMean"):
        assert html.count(f'data-i18n="evaluation.{key}"') == 2, key
    de, en = _i18n("de"), _i18n("en")
    assert "σ" in de["evaluation.keyBarSigma"] and "σ" in en["evaluation.keyBarSigma"]


# Idee ec21da55: Abschnitt "Quellen-Nutzung" (anonyme Zählung), unabhängig vom Varianten-Schalter.
TRACKING_EVENTS = [e for e in source_tracking.COUNTER_EVENTS if e != "conversation"]  # Idee daea2459: jede Zeile braucht Label und Tooltip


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


def test_counter_events_are_the_eighteen_rows_with_google_rows_below_original_rows():
    ev = list(source_tracking.COUNTER_EVENTS)
    assert len(ev) == 18
    assert ev[:4] == ["cite_open", "cite_summary", "cite_reader", "cite_author"]
    for area in ("cite", "used", "list"):
        assert ev.index(f"{area}_translation_link") == ev.index(f"{area}_original") + 1, area
    assert ev.index("cite_summary_original") == ev.index("cite_translation_link") + 1


def test_every_counter_event_has_label_and_tooltip_in_both_languages():
    for lang in ("de", "en"):
        d = _i18n(lang)
        for e in source_tracking.COUNTER_EVENTS:
            label = "evaluation.tracking.conversations" if e == "conversation" else f"evaluation.tracking.event.{e}"
            assert d.get(label), (lang, e, "label")
            assert len(d.get(f"evaluation.tracking.tip.{e}", "")) > 20, (lang, e, "tip")


def test_tracking_tooltip_wording_from_plan():
    de, en = _i18n("de"), _i18n("en")
    assert de["evaluation.tracking.event.cite_translate"] == "KI-Übersetzung in [n] angefordert"
    assert en["evaluation.tracking.event.cite_translate"] == "AI translation requested in [n]"
    assert de["evaluation.tracking.event.cite_translation_link"] == "davon über Google Translate ([n])"
    assert en["evaluation.tracking.event.list_translation_link"] == "of which via Google Translate (source list)"
    assert de["evaluation.tracking.tip.cite_open"] == "Klick auf eine Nummer [n] im Antworttext, der die Quellenkarte öffnet. Schließen zählt nicht."
    assert en["evaluation.tracking.tip.cite_author"] == "Click on an author name in the opened source card."
    assert en["evaluation.tracking.tip.cite_summary"] == "Click on the title in the opened source card that expands the AI summary. Collapsing does not count."
    assert de["evaluation.tracking.tip.conversation"].startswith("Kein Klick:")
    for lang in (de, en):
        for e in ("cite_original", "used_original", "list_original"):
            assert "itel oder" not in lang[f"evaluation.tracking.tip.{e}"] and "title or" not in lang[f"evaluation.tracking.tip.{e}"]
            assert "links are included" in lang[f"evaluation.tracking.tip.{e}"] or "Links zählen mit" in lang[f"evaluation.tracking.tip.{e}"]


def test_tracking_label_is_button_with_tooltip_for_mouse_focus_and_tap():
    html = (STATIC / "evaluation.html").read_text(encoding="utf-8")
    js = (STATIC / "evaluation.js").read_text(encoding="utf-8")
    section = html[html.index('id="eval-tracking"'):]
    assert re.search(r'id="eval-tracking-tip"[^>]*role="tooltip"', section) or re.search(r'role="tooltip"[^>]*id="eval-tracking-tip"', section)
    body = js[js.index("function renderTracking"):js.index("let trackingReq")]
    assert "createElement('button')" in body and "aria-describedby" in body
    assert "evaluation.tracking.tip." in body
    for ev in ("mouseenter", "focus", "click", "mouseleave", "blur"):
        assert f"'{ev}'" in js[js.index("// ---- Quellen-Nutzung"):], ev
    assert "'Escape'" in js and "pointerdown" in js
    assert "textContent" in body and "innerHTML" not in body


def test_mobile_charts_fit_width_and_filters_align():
    """Handy: Diagramme ohne seitliches Scrollen (schmale Zeichenfläche), Filterfelder bündig und gleich breit."""
    js = (STATIC / "evaluation.js").read_text(encoding="utf-8")
    assert "matchMedia('(max-width: 600px)')" in js and "narrow.matches ? 420 : 820" in js
    assert "setWidth();" in js[js.index("function renderCharts"):]
    css = (STATIC / "style.css").read_text(encoding="utf-8")
    mobile = css[css.index("Handy: Filter als Raster"):]
    mobile = mobile[:mobile.index(".eval-table {")]
    assert "grid-template-columns: subgrid" in mobile
    assert re.search(r"\.eval-svg \{\s*min-width: 0;", mobile)
    assert re.search(r"\.eval-filter select \{\s*width: 9\.5rem;", css)
