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
    assert "buildSourcesList(cited)" in js
    assert "bindChatState" not in js
    assert "addEventListener('i18n:changed', onLangChange)" in js
    css = (STATIC / "style.css").read_text(encoding="utf-8")
    assert ".review-card-body .citation-card .citation-title-link" in css


# --- Idee f92ffd8c: Feedback je Variante ---
def _js():
    return (STATIC / "answer-review.js").read_text(encoding="utf-8")


def _css():
    return (STATIC / "style.css").read_text(encoding="utf-8")


def test_feedback_i18n_keys_exist_in_both_languages():
    names = "open close edit label placeholder mic micStop recording saving saved failed lost".split()
    for lang in ("de", "en"):
        d = json.loads((STATIC / "i18n" / f"{lang}.json").read_text(encoding="utf-8"))
        assert not [n for n in names if f"answerReview.feedback.{n}" not in d], lang
    js = _js()
    for n in names:
        assert f"answerReview.feedback.{n}" in js, n


def test_autogrow_moved_to_autosize_input_and_shared():
    auto = (STATIC / "autosize-input.js").read_text(encoding="utf-8")
    assert "export function autoGrowTextarea(" in auto
    creative = (STATIC / "creative.js").read_text(encoding="utf-8")
    assert "function autoGrowTextarea(" not in creative
    for src in (creative, _js()):
        # F6: ohne Query, NoCacheStaticFiles setzt no-cache schon
        assert re.search(r"import \{[^}]*\bautoGrowTextarea\b[^}]*\} from '/autosize-input\.js';", src)


def test_feedback_dictation_one_controller_per_card_and_guarded_start():
    js = _js()
    assert "createSpeechController" in js and "from '/speech.js'" in js
    card = js[js.index("function buildFeedback"):]
    assert "createSpeechController({" in card[:card.index("\nfunction ", 10)]  # je Karte, nicht auf Seitenebene
    assert not re.search(r"^const \w+ = createSpeechController", js, flags=re.M)
    assert "startListening()" in js and re.search(r"try \{[^}]*startListening\(\)[^}]*\} catch", js, flags=re.S)
    assert "readOnly" in js and "joinDictation(" in js
    assert "controller.supported" in js  # ohne Spracherkennung kein Mikrofon


def test_feedback_saved_before_leaving_and_on_page_hide():
    js = _js()
    assert "AbortSignal.timeout(10000)" in js
    assert "cardsEl.inert = true" in js and "cardsEl.inert = false" in js
    assert re.search(r"finally \{[^}]*cardsEl\.inert = false", js, flags=re.S)
    assert "addEventListener('pagehide'" in js and "addEventListener('visibilitychange'" in js
    assert "flushNow()" in js and "flush()" in js
    assert "answerReview.feedback.lost" in js
    assert "maxlength" not in js.lower()  # zählt UTF-16, clipFeedback zählt Codepunkte
    assert "detail" not in js[js.index("function putFeedback"):][:600]  # eigene Texte, bei 422 ist detail eine Liste


def test_feedback_layout_css_matches_prototype():
    css = _css()
    assert "@media (max-width: 480px) {\n  .review-cards" not in css  # auf 700 px angehoben
    mobile = css[css.index("@media (max-width: 700px)"):]
    mobile = mobile[:mobile.index("\n}\n")]
    assert ".review-cards" in mobile and "margin-inline: calc(50% - 50vw)" in mobile
    assert ".review-next" in mobile and "width: 100%" in mobile
    desk = css[css.index("@media (min-width: 701px)"):]
    desk = desk[:desk.index("\n}\n")]
    assert ".review-actions" in desk and "justify-content: flex-end" in desk and ".review-bar" in desk
    fb = css[css.index(".review-feedback-text {"):][:400]
    assert "min-height: 96px" in fb
    tog = css[css.index(".review-feedback-toggle {"):][:500]
    assert "min-height: 44px" in tog and "font-size: 0.85rem" in tog
    assert ".review-feedback-toggle svg" in css and "width: 12px" in css[css.index(".review-feedback-toggle svg"):][:120]
