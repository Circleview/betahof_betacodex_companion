"""Idee 31a81645: Datenschutztext zur Note je Konversation (Popup). Nur bei ANSWER_VARIANTS_ENABLED=true."""
import pytest
from fastapi.testclient import TestClient

from app import main as main_module


@pytest.fixture
def anon_client():
    return TestClient(main_module.app)

PAGES = [
    ("/datenschutz.html", "Bewertung der Konversation:", ["einmal", "ersten Eintrag", "zwei Jahren", "Browser-Tab", "nicht übertragen"]),
    ("/privacy.html", "Rating the conversation:", ["only once", "first entry", "two years", "browser tab", "not transmitted"]),
]


@pytest.mark.parametrize("page, marker, phrases", PAGES)
def test_conversation_rating_paragraph_only_when_flag_set(anon_client, monkeypatch, page, marker, phrases):
    monkeypatch.setenv("ANSWER_VARIANTS_ENABLED", "true")
    body = " ".join(anon_client.get(page).text.split())
    assert marker in body
    paragraph = body[body.index(marker):].split("</p>")[0]
    for phrase in phrases:
        assert phrase in paragraph, phrase
    assert "answer-rating:" not in body

    monkeypatch.delenv("ANSWER_VARIANTS_ENABLED", raising=False)
    off = " ".join(anon_client.get(page).text.split())
    assert marker not in off
    assert "sessionStorage" not in off


@pytest.mark.parametrize("page, marker, phrases", PAGES)
def test_existing_answer_rating_marker_kept(anon_client, monkeypatch, page, marker, phrases):
    # tests/test_api.py sucht diese Wörtlichkeiten.
    monkeypatch.setenv("ANSWER_VARIANTS_ENABLED", "true")
    body = anon_client.get(page).text
    assert ("Bewertung von Antworten:" if "datenschutz" in page else "Rating answers:") in body
