"""Idee daea2459: POST /api/chunk-translation (KI-Übersetzung eines Quellen-Ausschnitts)."""
import json
from datetime import datetime, timezone
from types import SimpleNamespace

import anthropic
import httpx
import pytest

from app import main as main_module  # zuerst: sonst zirkulärer Import
from app import chunk_translation, jsonstore, ratelimit, summarization, usage, vectorstore
from tests.test_api import PFLEGER, anon_client, client, login  # noqa: F401  (Fixtures)

DE_TEXT = "# Selbstorganisation\n\nTeams entscheiden selbst, wie sie arbeiten, und tragen die Verantwortung dafür gemeinsam im Alltag."


class FakeClient:
    """Ersetzt den Anthropic-Client: eine Antwort je Aufruf, Aufrufe werden mitgezählt."""

    def __init__(self, translation="# Self-organization\n\nTeams decide for themselves how they work and share responsibility.",
                 stop_reason="end_turn", error=None, blocks=None):
        self.calls, self.options = [], {}
        self.translation, self.stop_reason, self.error, self.blocks = translation, stop_reason, error, blocks
        self.messages = self

    def with_options(self, **kw):
        self.options = kw
        return self

    def create(self, **kw):
        self.calls.append(kw)
        if self.error:
            raise self.error
        blocks = self.blocks if self.blocks is not None else [
            SimpleNamespace(type="tool_use", input={"translation": self.translation})]
        return SimpleNamespace(content=blocks, stop_reason=self.stop_reason,
                               usage=SimpleNamespace(input_tokens=500, output_tokens=300))


@pytest.fixture
def fake(monkeypatch):
    f = FakeClient()
    monkeypatch.setattr(summarization, "_get_client", lambda: f)
    return f


@pytest.fixture(autouse=True)
def _fresh_limits(monkeypatch):
    monkeypatch.setattr(ratelimit, "_request_log", {})


def add_source(client, text=DE_TEXT, lang="de", **fields):
    sid = client.post("/api/sources", json={"title": "Quelle", "text": text}).json()["id"]
    set_source(sid, text_lang=lang, **fields)
    return sid


def set_source(sid, **fields):
    sources = main_module._load_sources()
    sources[sid].update(fields)
    jsonstore.save(main_module.SOURCES_FILE, sources)


def post(c, chunk_id, text=None, lang=None, **extra):
    """Schickt wie der Client den angezeigten Ausschnitt mit (Standard: der gespeicherte Chunk-Text)."""
    if text is None:
        sid, _, pos = chunk_id.partition("::")
        try:
            text = vectorstore.get_source_chunk_texts(sid)[int(pos)]
        except Exception:
            text = "irgendein Text"
    headers = {"X-Lang": lang} if lang else {}
    return c.post("/api/chunk-translation", json={"chunk_id": chunk_id, "text": text, **extra}, headers=headers)


def stored():
    return jsonstore.load(chunk_translation.FILE, {})


def test_first_call_translates_and_second_comes_from_cache(anon_client, client, fake):
    sid = add_source(client)
    r = post(anon_client, f"{sid}::0")
    assert r.status_code == 200
    body = r.json()
    assert body["translation"].startswith("# Self-organization")
    assert set(body) == {"translation", "highlight"} and body["highlight"] is None  # Idee daea2459 S1: nie der gespeicherte Text zurück
    assert len(fake.calls) == 1
    cost_entries = [e for e in usage.list_entries() if e["channel"] == "translate"]
    assert len(cost_entries) == 1 and cost_entries[0]["email"] is None
    again = post(anon_client, f"{sid}::0")
    assert again.json() == body
    assert len(fake.calls) == 1 and len([e for e in usage.list_entries() if e["channel"] == "translate"]) == 1


def test_call_parameters_and_cost_account_for_logged_in_user(client, fake):
    sid = add_source(client)
    assert post(client, f"{sid}::0").status_code == 200
    call = fake.calls[0]
    assert call["model"] == "claude-haiku-4-5-20251001" and call["max_tokens"] == 3000
    assert call["tool_choice"] == {"type": "tool", "name": "provide_translation"}
    for forbidden in ("thinking", "effort", "temperature"):
        assert forbidden not in call
    assert fake.options == {"timeout": 20, "max_retries": 1}
    assert "<source_text>" in call["messages"][0]["content"]
    assert [e["email"] for e in usage.list_entries() if e["channel"] == "translate"] == [PFLEGER]


def test_changed_chunk_text_old_client_text_gets_409_new_text_is_translated_again(anon_client, client, fake):
    sid = add_source(client)
    post(anon_client, f"{sid}::0")
    vectorstore.delete_source_chunks(sid)
    new_text = DE_TEXT + " Neuer Satz, der die Länge nur wenig verändert und trotzdem anders ist."
    vectorstore.add_chunks([f"{sid}::0"], [new_text], [[1.0, 0.0]],
                           [{"source_id": sid, "position": 0, "title": "Quelle", "authors": ["A"], "date": "", "url": ""}])
    assert post(anon_client, f"{sid}::0", text=DE_TEXT).status_code == 409  # Client zeigt noch den alten Text
    assert len(fake.calls) == 1
    r = post(anon_client, f"{sid}::0", text=new_text)
    assert r.status_code == 200 and len(fake.calls) == 2


@pytest.mark.parametrize("cached", [False, True])
def test_wrong_text_gets_409_without_ai_call_limit_use_or_leak(anon_client, client, fake, cached, monkeypatch):
    sid = add_source(client)
    if cached:
        post(anon_client, f"{sid}::0")
    fake.calls.clear()
    new_before = len([e for e in usage.list_entries() if e["channel"] == "translate"])
    for wrong in (DE_TEXT + " ", DE_TEXT[:-5], "ganz anderer Text"):
        r = post(anon_client, f"{sid}::0", text=wrong, lang="de")
        assert r.status_code == 409
        assert r.json()["detail"] == main_module.i18n.get_message("chunk_translation_changed", "de")
        assert DE_TEXT not in r.text and "Selbstorganisation" not in r.text
    assert post(anon_client, f"{sid}::0", text="x", lang="en").json()["detail"].startswith("This source has changed")
    assert fake.calls == []
    assert len([e for e in usage.list_entries() if e["channel"] == "translate"]) == new_before
    # das Stundenlimit bleibt unberührt: 60 neue Übersetzungen gehen danach noch durch
    monkeypatch.setattr(chunk_translation, "MINUTE_LIMIT", 1000)
    ids = [add_source(client, text=f"Satz {i}: " + DE_TEXT) for i in range(59 if cached else 60)]
    assert {post(anon_client, f"{i}::0").status_code for i in ids} == {200}


def test_text_is_required_and_bounded(anon_client, client, fake):
    sid = add_source(client)
    assert anon_client.post("/api/chunk-translation", json={"chunk_id": f"{sid}::0"}).status_code == 422
    assert post(anon_client, f"{sid}::0", text="").status_code == 422
    assert post(anon_client, f"{sid}::0", text="x" * 20001).status_code == 422
    assert fake.calls == []


def test_404_comes_before_409(anon_client, client, fake):
    sid = add_source(client, lang="en")
    assert post(anon_client, f"{sid}::0", text="falsch").status_code == 404


def test_other_prompt_version_is_translated_again(anon_client, client, fake):
    sid = add_source(client)
    post(anon_client, f"{sid}::0")
    data = stored()
    for entry in data.values():
        entry["v"] = entry["v"] + 1
    jsonstore.save(chunk_translation.FILE, data)
    chunk_translation._mem["key"] = None
    post(anon_client, f"{sid}::0")
    assert len(fake.calls) == 2


def test_deleting_the_source_removes_its_entries(anon_client, client, fake):
    sid = add_source(client)
    other = add_source(client)
    post(anon_client, f"{sid}::0")
    post(anon_client, f"{other}::0")
    assert len(stored()) == 2
    assert client.delete(f"/api/sources/{sid}").status_code == 204
    assert [e["source_id"] for e in stored().values()] == [other]


def test_saving_drops_entries_of_missing_and_restricted_sources(anon_client, client, fake):
    a, b, c = add_source(client), add_source(client), add_source(client)
    for sid in (a, b, c):
        post(anon_client, f"{sid}::0")
    sources = main_module._load_sources()
    sources[b]["restricted"] = True
    del sources[c]
    jsonstore.save(main_module.SOURCES_FILE, sources)
    # Speichern über den normalen Weg: neuer Eintrag löst das Aufräumen aus.
    d = add_source(client)
    post(anon_client, f"{d}::0")
    assert sorted(e["source_id"] for e in stored().values()) == sorted([a, d])


@pytest.mark.parametrize("make", ["deleted", "restricted", "english", "unclassified", "unknown_chunk", "web_chunk"])
def test_unavailable_chunks_return_404_without_ai_call_even_with_cache(anon_client, client, fake, make):
    sid = add_source(client)
    chunk = f"{sid}::0"
    post(anon_client, chunk)  # füllt den Cache
    fake.calls.clear()
    if make == "deleted":
        client.delete(f"/api/sources/{sid}")
    elif make == "restricted":
        set_source(sid, restricted=True)
    elif make == "english":
        set_source(sid, text_lang="en")
    elif make == "unclassified":
        set_source(sid, text_lang=None)
    elif make == "unknown_chunk":
        chunk = f"{sid}::99"
    else:
        chunk = "web:abc123"
    # auch Pfleger:innen bekommen 404
    assert post(anon_client, chunk).status_code == 404
    assert post(client, chunk).status_code == 404
    assert fake.calls == []


def test_extra_body_field_is_rejected(anon_client, client, fake):
    sid = add_source(client)
    assert post(anon_client, f"{sid}::0", target="fr").status_code == 422
    assert anon_client.post("/api/chunk-translation", json={"chunk_id": "x" * 201}).status_code == 422
    assert fake.calls == []


def test_61st_call_per_minute_is_limited_but_cache_hits_count_too(anon_client, client, fake):
    sid = add_source(client)
    assert post(anon_client, f"{sid}::0").status_code == 200
    codes = [post(anon_client, f"{sid}::0").status_code for _ in range(59)]
    assert set(codes) == {200}
    assert post(anon_client, f"{sid}::0").status_code == 429


def test_61st_new_translation_per_hour_is_limited_cache_hits_continue(anon_client, client, fake, monkeypatch):
    monkeypatch.setattr(chunk_translation, "MINUTE_LIMIT", 1000)
    texts = [f"Satz {i}: " + DE_TEXT for i in range(61)]
    ids = [add_source(client, text=t) for t in texts]
    for sid in ids[:60]:
        assert post(anon_client, f"{sid}::0").status_code == 200
    assert len(fake.calls) == 60
    r = post(anon_client, f"{ids[60]}::0")
    assert r.status_code == 429
    assert len(fake.calls) == 60
    assert post(anon_client, f"{ids[0]}::0").status_code == 200  # Cache-Treffer


def test_601st_new_translation_per_day_is_limited_and_counts_from_usage_log(anon_client, client, fake):
    sid = add_source(client)
    now = datetime.now(timezone.utc).isoformat()
    jsonstore.save(usage.USAGE_FILE, [{"ts": now, "channel": "translate"} for _ in range(600)])
    assert post(anon_client, f"{sid}::0").status_code == 429
    assert fake.calls == []
    ratelimit._request_log.clear()  # Speicherzähler leer: das Tageslimit gilt weiter
    assert post(anon_client, f"{sid}::0").status_code == 429


def test_daily_limit_has_its_own_message_hour_limit_keeps_the_general_one(anon_client, client, fake, monkeypatch):
    monkeypatch.setattr(chunk_translation, "HOUR_LIMIT", 30)
    sid = add_source(client)
    now = datetime.now(timezone.utc).isoformat()
    jsonstore.save(usage.USAGE_FILE, [{"ts": now, "channel": "translate"} for _ in range(600)])
    de = post(anon_client, f"{sid}::0", lang="de").json()["detail"]
    en = post(anon_client, f"{sid}::0", lang="en").json()["detail"]
    assert de == "Das Tageslimit für neue Übersetzungen ist erreicht. Bitte morgen wieder versuchen."
    assert en == "The daily limit for new translations has been reached. Please try again tomorrow."
    jsonstore.save(usage.USAGE_FILE, [])
    ids = [add_source(client, text=f"Satz {i}: " + DE_TEXT) for i in range(31)]
    for i in ids[:30]:
        post(anon_client, f"{i}::0")
    assert post(anon_client, f"{ids[30]}::0", lang="en").json()["detail"] == main_module.i18n.get_message("rate_limited", "en")


def test_599_entries_leave_room_for_exactly_one_more(anon_client, client, fake):
    sid = add_source(client)
    now = datetime.now(timezone.utc).isoformat()
    jsonstore.save(usage.USAGE_FILE, [{"ts": now, "channel": "translate"} for _ in range(599)])
    assert post(anon_client, f"{sid}::0").status_code == 200


def test_yesterdays_entries_do_not_count(anon_client, client, fake):
    sid = add_source(client)
    jsonstore.save(usage.USAGE_FILE, [{"ts": "2000-01-01T00:00:00+00:00", "channel": "translate"} for _ in range(600)])
    assert post(anon_client, f"{sid}::0").status_code == 200


def test_blocked_ip_does_not_use_up_the_daily_limit(anon_client, client, fake):
    sid = add_source(client)
    for _ in range(60):
        post(anon_client, f"{sid}::0")  # Minutengrenze erreicht (1 KI-Aufruf, Rest Cache)
    n_before = len([e for e in usage.list_entries() if e["channel"] == "translate"])
    assert post(anon_client, f"{sid}::0").status_code == 429
    assert len([e for e in usage.list_entries() if e["channel"] == "translate"]) == n_before


def test_api_error_gives_502_and_stores_nothing(anon_client, client, fake):
    sid = add_source(client)
    fake.error = anthropic.APIConnectionError(request=httpx.Request("POST", "https://api.anthropic.com"))
    r = post(anon_client, f"{sid}::0")
    assert r.status_code == 502 and "bersetzung" in r.json()["detail"]
    assert stored() == {} and [e for e in usage.list_entries() if e["channel"] == "translate"] == []
    fake.error = None
    assert post(anon_client, f"{sid}::0").status_code == 200


def test_truncated_output_is_never_cached_but_cost_is_booked(anon_client, client, fake):
    sid = add_source(client)
    fake.stop_reason = "max_tokens"
    assert post(anon_client, f"{sid}::0").status_code == 502
    assert stored() == {}
    assert len([e for e in usage.list_entries() if e["channel"] == "translate"]) == 1


@pytest.mark.parametrize("blocks", [[], [SimpleNamespace(type="text", text="Hallo")]])
def test_missing_tool_answer_gives_502_and_next_click_retries(anon_client, client, fake, blocks):
    sid = add_source(client)
    fake.blocks = blocks
    assert post(anon_client, f"{sid}::0").status_code == 502
    fake.blocks = None
    assert post(anon_client, f"{sid}::0").status_code == 200


def test_empty_translation_gives_502(anon_client, client, fake):
    sid = add_source(client)
    fake.translation = "   "
    assert post(anon_client, f"{sid}::0").status_code == 502
    assert stored() == {}


@pytest.mark.parametrize("translation", ["Short.", "x" * 600])
def test_implausible_length_gives_502_and_is_not_stored(anon_client, client, fake, translation):
    text = "Wort " * 60  # 300 Zeichen
    sid = add_source(client, text=text)
    fake.translation = translation
    assert post(anon_client, f"{sid}::0").status_code == 502
    assert stored() == {}


def test_short_original_skips_the_length_check(anon_client, client, fake):
    sid = add_source(client, text="Hallo Welt.")
    fake.translation = "Hello world, this is a much longer rendering than the short original."
    assert post(anon_client, f"{sid}::0").status_code == 200


def test_broken_cache_file_leads_to_new_translation_not_500(anon_client, client, fake):
    sid = add_source(client)
    chunk_translation.FILE.write_text("{kaputt")
    r = post(anon_client, f"{sid}::0")
    assert r.status_code == 200 and len(fake.calls) == 1
    assert list(stored())


def test_cache_entry_shape_and_compact_file(anon_client, client, fake):
    sid = add_source(client)
    post(anon_client, f"{sid}::0")
    (key, entry), = stored().items()
    assert key.startswith(f"{sid}::0|en|")
    assert set(entry) == {"source_id", "hash", "v", "text"} and entry["source_id"] == sid
    assert "\n" not in chunk_translation.FILE.read_text()


def test_early_access_exempts_endpoint_and_module(anon_client, monkeypatch):
    for path in ("/api/chunk-translation", "/source-translation.js"):
        assert path in main_module._EARLY_ACCESS_EXEMPT_PATHS


# ---- Gezeigte Stelle und Zitat (v0.128.2) ----
LONG = "# Kapitel\nErster Satz im Text. Zweiter Satz mit Beleg. Dritter Satz am Ende."
EXCERPT, QUOTE = "Zweiter Satz mit Beleg. Dritter Satz am Ende.", "Zweiter Satz mit Beleg."


def test_only_heading_and_excerpt_are_translated_and_quote_comes_back_as_highlight(anon_client, client, fake):
    sid = add_source(client, text=LONG)
    chunk = f"{sid}::0"
    fake.translation = "# Chapter\n<mark>Second sentence with evidence.</mark> Third sentence at the end."
    r = post(anon_client, chunk, excerpt=EXCERPT, quote=QUOTE)
    assert r.json() == {"translation": "# Chapter\nSecond sentence with evidence. Third sentence at the end.",
                        "highlight": "Second sentence with evidence."}
    sent = fake.calls[0]["messages"][0]["content"]
    assert "# Kapitel\n<mark>Zweiter Satz mit Beleg.</mark> Dritter" in sent and "Erster Satz" not in sent
    assert post(anon_client, chunk, excerpt=EXCERPT, quote=QUOTE).json() == r.json() and len(fake.calls) == 1
    post(anon_client, chunk, excerpt=EXCERPT)  # andere Anfrage: eigener Eintrag, der erste bleibt
    assert len(fake.calls) == 2 and len(stored()) == 2


@pytest.mark.parametrize("extra", [
    {"excerpt": "Steht nicht in der Quelle."},
    {"excerpt": EXCERPT, "quote": "Erster Satz im Text."},  # im Chunk, aber nicht in der Stelle
    {"quote": QUOTE},  # Zitat ohne Stelle
])
def test_foreign_excerpt_or_quote_gets_409_without_ai_call(anon_client, client, fake, extra):
    sid = add_source(client, text=LONG)
    assert post(anon_client, f"{sid}::0", **extra).status_code == 409
    assert fake.calls == []


@pytest.mark.parametrize("raw, highlight", [
    ("Second sentence. Third.", None),
    ("<mark>Second sentence. Third.", None),
    ("</mark>Second sentence.<mark> Third.", None),
    ("<mark>Second</mark> sentence. <mark>Third.</mark>", None),
    ("<mark></mark>Second sentence. Third.", None),
])
def test_unclean_marks_are_removed_and_give_no_highlight(anon_client, client, fake, raw, highlight):
    sid = add_source(client, text=LONG)
    fake.translation = raw
    body = post(anon_client, f"{sid}::0", excerpt=EXCERPT, quote=QUOTE).json()
    assert body == {"translation": "Second sentence. Third.", "highlight": highlight}


def test_changed_chunk_drops_translations_of_the_old_text(anon_client, client, fake):
    sid = add_source(client, text=LONG)
    post(anon_client, f"{sid}::0", excerpt=EXCERPT)
    post(anon_client, f"{sid}::0", excerpt=EXCERPT, quote=QUOTE)
    vectorstore.delete_source_chunks(sid)
    vectorstore.add_chunks([f"{sid}::0"], [LONG + " Neu."], [[1.0, 0.0]],
                           [{"source_id": sid, "position": 0, "title": "Quelle", "authors": ["A"], "date": "", "url": ""}])
    post(anon_client, f"{sid}::0", excerpt=EXCERPT)
    assert len(stored()) == 1
