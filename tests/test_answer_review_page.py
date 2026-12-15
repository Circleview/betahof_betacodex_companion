"""Idee 6c29251b: Seite Antwortbewertung - jeder verwendete i18n-Schluessel
existiert in DE und EN, der Nav-Eintrag ist nur fuer system_admin sichtbar."""
import json
import re
from pathlib import Path

STATIC = Path(__file__).resolve().parent.parent / "static"


def _used_keys():
    src = (STATIC / "answer-review.js").read_text(encoding="utf-8") + (STATIC / "answer-review.html").read_text(encoding="utf-8")
    keys = set(re.findall(r"""['"`](answerReview\.[\w.${}]+)['"`]""", src))
    keys |= set(re.findall(r'data-i18n[\w-]*="([\w.]+)"', src))
    keys.add("index.viewAnswerReview")
    return {k for k in keys if "${" not in k}


def test_used_i18n_keys_exist_in_both_languages():
    for lang in ("de", "en"):
        d = json.loads((STATIC / "i18n" / f"{lang}.json").read_text(encoding="utf-8"))
        assert not [k for k in _used_keys() if k not in d], lang
    for r in (1, 2, 3):
        for lang in ("de", "en"):
            d = json.loads((STATIC / "i18n" / f"{lang}.json").read_text(encoding="utf-8"))
            assert f"answerReview.medal.{r}" in d and f"answerReview.tip.free.{r}" in d


def test_nav_link_only_for_answer_reviewers():
    header = (STATIC / "header.js").read_text(encoding="utf-8")
    assert re.search(r"id: 'answer-review-link', href: '/answer-review.html'[^\n]*gated: 'antwort_pruefer'", header)


def test_question_below_intro_and_title_only_for_long_questions():
    # Nutzerwunsch 2026-12-09: Frage unter der Erläuterung; lange Frage = Kurzüberschrift + volle Frage schlichter
    html = (STATIC / "answer-review.html").read_text(encoding="utf-8")
    assert html.index("answerReview.intro") < html.index("review-question-title") < html.index('data-testid="review-question"')
    js = (STATIC / "answer-review.js").read_text(encoding="utf-8")
    assert "questionTitleEl.textContent = data.title ? t('answerReview.questionLead'" in js and "review-question--long" in js
    css = (STATIC.parent / "static" / "style.css").read_text(encoding="utf-8")
    assert "font-weight: 400" in css[css.index(".review-question--long {"):][:200]


def test_whole_conversation_per_variant_follow_ups_with_full_question():
    # Nutzerwunsch 2026-12-09: drei vollständige Konversationen; Runde 1 ohne Frage, Folgefragen voll
    js = (STATIC / "answer-review.js").read_text(encoding="utf-8")
    assert "entry.turns.map((turn) => ({ question: turn.question, text: turn.answers[i].text, sources: turn.answers[i].sources }))" in js
    assert "if (i > 0) {" in js and "q.textContent = turn.question;" in js
    de = json.loads((STATIC / "i18n" / "de.json").read_text(encoding="utf-8"))
    assert de["answerReview.answerLabel"] == "Variante {n}"
    assert de["answerReview.questionLead"] == "Die Frage: {q}"
    css = (STATIC / "style.css").read_text(encoding="utf-8")
    assert "margin: 0;" in css[css.index(".review-turn {"):][:120]


def test_sources_per_round_like_chat():
    # Idee 01a4f0bd WP2: Quellen je Runde wie im Chat; Sprachwechsel baut Karten aus entry neu
    js = (STATIC / "answer-review.js").read_text(encoding="utf-8")
    assert re.search(r"import \{[^}]*\bmakeCitationsClickable\b[^}]*\} from '/question-sources.js", js)
    assert re.search(r"import \{[^}]*\bbuildSourcesList\b[^}]*\} from '/question-sources.js", js)
    assert re.search(r"import \{[^}]*\bextractCitedSources\b[^}]*\} from '/question-sources.js", js)
    assert "sources: turn.answers[i].sources" in js
    assert "t('index.usedSourcesHeading')" in js
    assert "makeCitationsClickable(text, sources)" in js
    assert "buildSourcesList(extractCitedSources(text, sources))" in js
    assert "bindChatState" not in js
    assert "addEventListener('i18n:changed', onLangChange)" in js
    css = (STATIC / "style.css").read_text(encoding="utf-8")
    assert ".review-card-body .citation-card .citation-title-link" in css
