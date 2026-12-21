"""Idee be8e40ba: Bewertungsübersicht - Seiten, Texte, Farben und Datenschutz (statische Prüfung)."""
import json
import re
from pathlib import Path

STATIC = Path(__file__).resolve().parent.parent / "static"
CSS = (STATIC / "style.css").read_text(encoding="utf-8")


def _de_en():
    return [json.loads((STATIC / "i18n" / f"{lang}.json").read_text(encoding="utf-8")) for lang in ("de", "en")]


def test_new_texts_exist_in_both_languages():
    for catalog in _de_en():
        for key in (
            "questionLog.expertFilterLabel", "questionLog.expertFilterAria", "questionLog.expertFilter.all",
            "questionLog.expertFilter.done", "questionLog.expertFilter.partial", "questionLog.expertFilter.open",
            "questionLog.expertMark", "questionLog.expertMarkTitle", "questionLog.showExpert",
            "questionLog.expertVariant", "questionLog.expertRank", "questionLog.expertTrash",
            "questionLog.expertLoadFailed", "questionLog.emptyFilter",
            "answerReview.backlog.title", "answerReview.backlog.adminOnly", "answerReview.backlog.waiting",
            "answerReview.backlog.waitingOne", "answerReview.backlog.none", "answerReview.backlog.partial",
            "answerReview.backlog.done", "answerReview.backlog.legend0", "answerReview.backlog.legend1",
            "answerReview.backlog.legend2", "answerReview.backlog.barAria", "answerReview.backlog.people",
            "answerReview.backlog.rate", "answerReview.backlog.forecast", "answerReview.backlog.forecastEnd",
            "answerReview.backlog.forecastTip", "answerReview.backlog.weeks", "answerReview.backlog.weeksOne",
            "answerReview.backlog.noBacklog", "answerReview.backlog.unknown", "answerReview.feedback.adminHint",
        ):
            assert catalog.get(key), key


def test_texts_are_the_approved_wording():
    de, en = _de_en()
    assert de["questionLog.expertFilterLabel"] == "Expertenbewertung"
    assert [de[f"questionLog.expertFilter.{k}"] for k in ("all", "done", "partial", "open")] == [
        "Alle", "Fertig bewertet", "Teilweise", "Noch offen"]
    assert de["questionLog.emptyFilter"] == "Keine Konversation passt zum Filter."
    assert de["answerReview.backlog.title"] == "Bewertungs-Rückstau"
    assert de["answerReview.feedback.adminHint"] == "System-Admins sehen dein Feedback mit deinem Namen."
    assert en["answerReview.feedback.adminHint"] == "System admins see your feedback together with your name."
    assert de["answerReview.backlog.unknown"] == (
        "Keine Hochrechnung: Dafür braucht es mindestens 2 aktive Prüfer:innen in den letzten 30 Tagen.")


def test_question_log_html_has_labelled_hidden_expert_filter_group():
    html = (STATIC / "question-log.html").read_text(encoding="utf-8")
    row = re.search(r'<div[^>]*id="question-log-expert-row"[^>]*>', html).group(0)
    assert "hidden" in row
    group = re.search(r'<div[^>]*role="group"[^>]*data-i18n-aria-label="questionLog.expertFilterAria"[^>]*>', html)
    assert group
    buttons = re.findall(r'<button[^>]*data-expert-filter="(\w+)"[^>]*>', html)
    assert buttons == ["all", "2", "1", "0"]
    pressed = re.findall(r'<button[^>]*aria-pressed="(\w+)"[^>]*data-expert-filter="(\w+)"', html)
    assert pressed == [("true", "all"), ("false", "2"), ("false", "1"), ("false", "0")]
    assert html.count("question-log-filter-btn") == 11  # 7 Ereignistypen + 4 Expertenfilter
    # nicht in der sticky Kopfzeile: die Zeile steht danach
    assert html.index('id="question-log-header-row"') < html.index('id="question-log-expert-row"')
    header_end = html.index("</div>\n  </div>", html.index('id="question-log-header-row"'))
    assert html.index('id="question-log-expert-row"') > header_end


def test_answer_review_html_has_hidden_backlog_between_band_and_status():
    html = (STATIC / "answer-review.html").read_text(encoding="utf-8")
    box = re.search(r'<section[^>]*id="review-backlog"[^>]*>', html).group(0)
    assert "hidden" in box
    assert html.index('class="page-band') < html.index('id="review-backlog"') < html.index('id="review-status"')


def test_blocks_import_is_cache_busted():
    js = (STATIC / "question-log.js").read_text(encoding="utf-8")
    assert "question-log-blocks.js?v=be8e40ba" in js


def test_rank_colors_are_shared_and_not_redefined():
    assert re.search(r"\.review-page,\s*\.question-log-expert\s*\{[^}]*--review-gold: #c9a227", CSS)
    assert CSS.count("--review-gold:") == 1


def test_new_rules_use_tokens_and_zero_margin():
    block = CSS[CSS.index(".review-backlog {"):]
    block = block[: block.index("}")]
    assert "margin: 0;" in block
    for name in (".question-log-rating-mark--0", ".question-log-rating-mark--1", ".question-log-rating-mark--2"):
        rule = CSS[CSS.index(name):]
        rule = rule[: rule.index("}")]
        assert "var(--color-" in rule and "--color-accent" not in rule
    new = CSS[CSS.index(".review-backlog {"):]
    assert "--color-accent" not in new[: new.index("/* /be8e40ba */")]


def test_expert_filter_row_is_not_sticky_and_touch_sized_on_mobile():
    row = CSS[CSS.index(".question-log-expert-row {"):]
    assert "position" not in row[: row.index("}")]
    mobile = CSS[CSS.index("@media (max-width: 480px) {", CSS.index("#question-log-list .question-log-entry {")):]
    assert re.search(r"\.question-log-filter-btn \{[^}]*min-height: 44px", mobile[:3000])


def test_privacy_sentence_in_both_policies_inside_the_answer_rating_block():
    for name, needle in (
        ("datenschutz.html", "Namen der prüfenden Person"),
        ("privacy.html", "reviewer's name"),
    ):
        html = (STATIC / name).read_text(encoding="utf-8")
        assert html.count(needle) == 1, name
        at = html.index(needle)
        start = html.rfind("<!-- answer-rating:on -->", 0, at)
        end = html.index("<!-- /answer-rating:on -->", at)
        assert start != -1 and "<!-- /answer-rating:on -->" not in html[start:at], name
        assert "E-Mail-Adresse" in html[at:end] or "email address" in html[at:end]
