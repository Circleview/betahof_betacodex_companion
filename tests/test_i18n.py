import json
from pathlib import Path

import pytest

from app import i18n

FRONTEND_I18N_DIR = Path(__file__).resolve().parent.parent / "static" / "i18n"


def test_get_message_returns_german_by_default():
    assert i18n.get_message("text_empty") == "Text darf nicht leer sein."


def test_get_message_returns_english():
    assert i18n.get_message("text_empty", "en") == "Text must not be empty."


def test_get_message_falls_back_to_german_for_unknown_lang():
    assert i18n.get_message("text_empty", "fr") == i18n.get_message("text_empty", "de")


def test_get_message_formats_placeholders():
    result = i18n.get_message("role_required", "de", role="quellen_pfleger", user="anon")
    assert result == "Diese Aktion erfordert die Rolle 'quellen_pfleger' (aktuell: 'anon')."


def test_de_and_en_backend_message_keys_match():
    assert set(i18n.MESSAGES["de"].keys()) == set(i18n.MESSAGES["en"].keys())


def test_frontend_locale_files_have_matching_keys():
    de = json.loads((FRONTEND_I18N_DIR / "de.json").read_text())
    en = json.loads((FRONTEND_I18N_DIR / "en.json").read_text())
    assert set(de.keys()) == set(en.keys())


_NO_ANSWER = {
    "de": "Die KI hat gerade keine Antwort geliefert. Versuche es in ein paar Minuten erneut.",
    "en": "The AI didn’t return an answer just now. Try again in a few minutes.",
}


@pytest.mark.parametrize("lang", ["de", "en"])
def test_llm_failure_text_is_the_same_for_chat_and_creative(lang):
    frontend = json.loads((FRONTEND_I18N_DIR / f"{lang}.json").read_text())
    assert i18n.get_message("ask_llm_failed", lang) == _NO_ANSWER[lang]
    assert i18n.get_message("creative_llm_failed", lang) == _NO_ANSWER[lang]
    assert frontend["index.askFailed"] == _NO_ANSWER[lang]
    assert frontend["creative.error"] == _NO_ANSWER[lang]
    # 429 im Chat: Oberfläche setzt die Meldung nach dem Sprachwechsel neu
    assert frontend["index.rateLimited"] == i18n.get_message("rate_limited", lang).replace(" - ", " – ")


@pytest.mark.parametrize(
    "lang, expected",
    [
        ("de", "Noch kein Netzwerk. Es entsteht aus Autor:innen und Schlagworten, sobald Quellen importiert sind."),
        ("en", "No network yet. It builds itself from authors and keywords once you import sources."),
    ],
)
def test_explore_empty_says_how_the_network_appears(lang, expected):
    assert json.loads((FRONTEND_I18N_DIR / f"{lang}.json").read_text())["explore.empty"] == expected


def test_invalid_input_message_is_neutral_in_both_languages():
    """Idee be0d439f: 422 ist kein KI-Ausfall."""
    static = Path(__file__).resolve().parent.parent / "static" / "i18n"
    texts = {lang: json.loads((static / f"{lang}.json").read_text(encoding="utf-8")) for lang in ("de", "en")}
    assert texts["de"]["index.invalidInput"] == "Die Eingabe ist ungültig. Bitte prüfe sie und versuche es erneut."
    assert texts["en"]["index.invalidInput"] == "The input is invalid. Please check it and try again."
