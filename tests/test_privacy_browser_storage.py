"""Beide Datenschutzerklärungen nennen, was im Browser-Speicher liegt - unabhängig vom Schalter
ANSWER_VARIANTS_ENABLED. Der Schlüssel-Test schlägt an, sobald static/ etwas Neues ablegt."""
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import main as main_module

STATIC = Path(__file__).resolve().parent.parent / "static"

PAGES = [
    ("/datenschutz.html", "Speicher Ihres Browsers:",
     ["Dauerhaft nur, wenn Sie", "selbst anklicken", "Sprache", "Vorlesetempo", "Chatverlauf", "Kreativ-Modus", "Browser-Tab", "Folgefrage", "fünf Minuten", "löschen"]),
    ("/privacy.html", "Your browser's storage:",
     ["Permanently only if you", "yourself", "language", "reading speed", "chat history", "Creative Mode", "browser tab", "follow-up question", "five minutes", "delete"]),
]


@pytest.mark.parametrize("flag", ["true", None])
@pytest.mark.parametrize("page, marker, phrases", PAGES)
def test_browser_storage_paragraph(monkeypatch, page, marker, phrases, flag):
    if flag:
        monkeypatch.setenv("ANSWER_VARIANTS_ENABLED", flag)
    else:
        monkeypatch.delenv("ANSWER_VARIANTS_ENABLED", raising=False)
    body = " ".join(TestClient(main_module.app).get(page).text.split())
    assert marker in body
    paragraphs = " ".join(body[body.index(marker):].split("<h3>")[0].split())
    for phrase in phrases:
        assert phrase in paragraphs, phrase


def test_storage_keys_are_covered_by_privacy_policy():
    """Neuer Schlüssel? Erst beide Datenschutzerklärungen (Abschnitt 4) ergänzen, dann hier eintragen."""
    keys = set()
    for path in STATIC.glob("*.js"):
        source = path.read_text(encoding="utf-8")
        keys |= set(re.findall(r"(?:local|session)Storage\.setItem\('(\w+)'", source))
        keys |= set(re.findall(r"const \w*(?:STORAGE_KEY|RATING_PROMPT\w*) = '(\w+)'", source))
        keys |= set(re.findall(r"'(ratingPrompt\w+)'", source))
    assert keys == {
        "lang", "langChoice", "speechRate", "conversationHistory", "conversationId",
        "creativeDocument", "creativeSources", "creativeGeneration",
        "ratingPromptShown", "ratingPromptDismissed",
    }
