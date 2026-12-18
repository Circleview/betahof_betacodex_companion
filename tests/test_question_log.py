import json
from datetime import datetime, timedelta, timezone

from app import question_log


def _isolate(tmp_path, monkeypatch):
    monkeypatch.setattr(question_log, "QUESTION_LOG_FILE", tmp_path / "question_log.json")


def test_log_question_appends_entry_with_text_and_timestamp(tmp_path, monkeypatch):
    _isolate(tmp_path, monkeypatch)

    question_log.log_question("Was ist Beta-Kodex?")

    entries = question_log.list_entries()
    assert len(entries) == 1
    assert entries[0]["text"] == "Was ist Beta-Kodex?"
    assert entries[0]["timestamp"]


def test_list_entries_returns_newest_first(tmp_path, monkeypatch):
    _isolate(tmp_path, monkeypatch)

    question_log.log_question("Erste Frage")
    question_log.log_question("Zweite Frage")

    entries = question_log.list_entries()

    assert [e["text"] for e in entries] == ["Zweite Frage", "Erste Frage"]


def test_list_entries_is_empty_without_prior_questions(tmp_path, monkeypatch):
    _isolate(tmp_path, monkeypatch)

    assert question_log.list_entries() == []


def test_entries_have_unique_ids(tmp_path, monkeypatch):
    _isolate(tmp_path, monkeypatch)

    question_log.log_question("Erste Frage")
    question_log.log_question("Zweite Frage")

    entries = question_log.list_entries()
    ids = [e["id"] for e in entries]
    assert all(ids)
    assert len(set(ids)) == 2


def test_delete_entry_removes_only_matching_entry(tmp_path, monkeypatch):
    _isolate(tmp_path, monkeypatch)
    question_log.log_question("Erste Frage")
    question_log.log_question("Zweite Frage")
    entries = question_log.list_entries()
    target_id = next(e["id"] for e in entries if e["text"] == "Erste Frage")

    result = question_log.delete_entry(target_id)

    assert result is True
    remaining = question_log.list_entries()
    assert [e["text"] for e in remaining] == ["Zweite Frage"]


def test_delete_entry_returns_false_for_unknown_id(tmp_path, monkeypatch):
    _isolate(tmp_path, monkeypatch)
    question_log.log_question("Erste Frage")

    assert question_log.delete_entry("does-not-exist") is False
    assert len(question_log.list_entries()) == 1


def test_delete_entry_works_for_no_answer_and_feedback_events(tmp_path, monkeypatch):
    _isolate(tmp_path, monkeypatch)
    no_answer_id = question_log.log_question("Frage ohne Antwort")
    question_log.add_event_type(no_answer_id, "no_answer")
    question_log.log_feedback("Frage mit Feedback", "Antwort", "good")
    entries = question_log.list_entries()
    feedback_id = next(e["id"] for e in entries if e["event_types"] == ["feedback"])

    assert question_log.delete_entry(no_answer_id) is True
    assert question_log.delete_entry(feedback_id) is True
    assert question_log.list_entries() == []


def test_add_event_type_merges_into_existing_entry_instead_of_duplicating(tmp_path, monkeypatch):
    """Regressionstest (Bug 2026-09-14, per Screenshot gemeldet): eine
    Frage, die sowohl die erste Frage einer Konversation ist als auch keine
    Antwort fand, tauchte bisher als ZWEI separate Log-Einträge mit
    identischem Text auf."""
    _isolate(tmp_path, monkeypatch)
    entry_id = question_log.log_question("Erste Frage ohne Antwort")

    result = question_log.add_event_type(entry_id, "no_answer")

    entries = question_log.list_entries()
    assert result is True
    assert len(entries) == 1
    assert set(entries[0]["event_types"]) == {"first_question", "no_answer"}


def test_add_event_type_is_idempotent(tmp_path, monkeypatch):
    _isolate(tmp_path, monkeypatch)
    entry_id = question_log.log_question("Frage")

    question_log.add_event_type(entry_id, "no_answer")
    question_log.add_event_type(entry_id, "no_answer")

    entries = question_log.list_entries()
    assert entries[0]["event_types"] == ["first_question", "no_answer"]


def test_add_event_type_returns_false_for_unknown_id(tmp_path, monkeypatch):
    _isolate(tmp_path, monkeypatch)
    assert question_log.add_event_type("does-not-exist", "no_answer") is False


def test_log_feedback_merges_into_matching_existing_entry(tmp_path, monkeypatch):
    """Feedback zu einer Antwort, die bereits (z.B. als erste Frage oder
    als "keine Antwort") geloggt wurde, soll denselben Eintrag ergänzen
    statt einen weiteren mit identischem Text/Antwort anzulegen."""
    _isolate(tmp_path, monkeypatch)
    question_log.log_question("Frage")
    question_log.set_answer(question_log.list_entries()[0]["id"], "Die Antwort.")

    question_log.log_feedback("Frage", "Die Antwort.", "bad")

    entries = question_log.list_entries()
    assert len(entries) == 1
    assert set(entries[0]["event_types"]) == {"first_question", "feedback"}
    assert entries[0]["feedback"] == "bad"


def test_log_feedback_creates_new_entry_without_a_match(tmp_path, monkeypatch):
    _isolate(tmp_path, monkeypatch)

    question_log.log_feedback("Andere Frage", "Andere Antwort", "good")

    entries = question_log.list_entries()
    assert len(entries) == 1
    assert entries[0]["event_types"] == ["feedback"]


def test_list_entries_backfills_missing_id_and_persists_it(tmp_path, monkeypatch):
    """Ältere, vor Einführung der Löschfunktion gespeicherte Einträge haben
    noch keine id - list_entries() muss eine stabile id vergeben und
    persistieren, damit ein zweiter Aufruf dieselbe id liefert (sonst würde
    eine im Frontend angezeigte id beim nächsten Löschversuch nicht mehr
    passen)."""
    _isolate(tmp_path, monkeypatch)
    question_log.QUESTION_LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
    question_log.QUESTION_LOG_FILE.write_text(
        '[{"event_type": "first_question", "text": "Alte Frage", "timestamp": "2026-01-01T00:00:00+00:00"}]'
    )

    first = question_log.list_entries()
    second = question_log.list_entries()

    assert first[0]["id"]
    assert first[0]["id"] == second[0]["id"]


def test_purge_older_than_removes_only_expired_entries(tmp_path, monkeypatch):
    _isolate(tmp_path, monkeypatch)
    now = datetime.now(timezone.utc)

    def at(days_ago):
        return (now - timedelta(days=days_ago)).isoformat()

    question_log._save(
        [
            {"id": "old", "event_types": ["first_question"], "text": "alt", "timestamp": at(731)},
            {"id": "edge", "event_types": ["first_question"], "text": "fast alt", "timestamp": at(729)},
            {"id": "new", "event_types": ["first_question"], "text": "neu", "timestamp": at(1)},
        ]
    )

    assert question_log.purge_older_than(730) == 1
    assert sorted(e["id"] for e in question_log.list_entries()) == ["edge", "new"]
    assert question_log.purge_older_than(730) == 0


def test_log_creative_is_anonymous_marks_sections_and_merges_later_feedback(tmp_path, monkeypatch):
    monkeypatch.setattr(question_log, "QUESTION_LOG_FILE", tmp_path / "question_log.json")

    question_log.log_creative("Schreib über Beta.", "Text über Beta.", section=False)
    question_log.log_creative("Kürze den Abschnitt.", "## B\n\nKurz.", section=True)
    question_log.log_feedback("Schreib über Beta.", "Text über Beta.", "good", mode="creative")

    entries = question_log.list_entries()
    assert len(entries) == 2
    section_entry, draft_entry = entries  # neueste zuerst
    assert section_entry["event_types"] == ["creative"] and section_entry["section"] is True
    assert draft_entry["event_types"] == ["creative", "feedback"] and "section" not in draft_entry
    assert draft_entry["feedback"] == "good" and draft_entry["mode"] == "creative"
    assert not any(k in e for e in entries for k in ("email", "ip"))


CID = "3f2a9c1e-5b7d-4e8a-9c3b-1a2b3c4d5e6f"
CID2 = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"


def test_log_question_marks_first_or_follow_up_and_stores_conversation_id(tmp_path, monkeypatch):
    _isolate(tmp_path, monkeypatch)

    question_log.log_question("Erste", CID)
    question_log.log_question("Folge", CID, first=False)
    question_log.log_question("Ohne ID", None, first=False)

    by_text = {e["text"]: e for e in question_log.list_entries()}
    assert (by_text["Erste"]["event_types"], by_text["Erste"]["conversation_id"]) == (["first_question"], CID)
    assert (by_text["Folge"]["event_types"], by_text["Folge"]["conversation_id"]) == (["follow_up"], CID)
    assert by_text["Ohne ID"]["event_types"] == ["follow_up"] and "conversation_id" not in by_text["Ohne ID"]


def test_log_feedback_with_id_matches_latest_entry_with_same_id_and_question_even_if_answer_differs(tmp_path, monkeypatch):
    _isolate(tmp_path, monkeypatch)
    question_log.log_question("Frage", CID2)
    old_id = question_log.log_question("Frage", CID)
    new_id = question_log.log_question("Frage", CID)
    question_log.set_answer(new_id, "Kurzer Satz.")

    question_log.log_feedback("Frage", "Lange Erklärung.", "bad", conversation_id=CID)

    by_id = {e["id"]: e for e in question_log.list_entries()}
    assert by_id[new_id]["feedback"] == "bad"
    assert "feedback" not in by_id[old_id]
    assert len(by_id) == 3


def test_log_feedback_with_id_never_matches_by_id_alone(tmp_path, monkeypatch):
    _isolate(tmp_path, monkeypatch)
    question_log.log_question("Erste", CID)

    question_log.log_feedback("Andere", "Antwort", "good", conversation_id=CID)

    entries = question_log.list_entries()
    assert len(entries) == 2
    assert next(e for e in entries if e["text"] == "Andere")["conversation_id"] == CID
    assert "feedback" not in next(e for e in entries if e["text"] == "Erste")


def test_delete_conversation_returns_count_and_keeps_other_entries(tmp_path, monkeypatch):
    _isolate(tmp_path, monkeypatch)
    question_log.log_question("A1", CID)
    question_log.log_question("A2", CID, first=False)
    question_log.log_question("B1", CID2)

    assert question_log.delete_conversation(CID) == 2
    assert [e["text"] for e in question_log.list_entries()] == ["B1"]
    assert question_log.delete_conversation(CID) == 0


def test_broken_file_stays_byte_identical_on_every_write_path(tmp_path, monkeypatch):
    _isolate(tmp_path, monkeypatch)
    question_log.QUESTION_LOG_FILE.write_bytes(b"[{kaputt")

    assert question_log.log_question("Frage", CID) is None
    question_log.set_answer("x", "a")
    assert question_log.add_event_type("x", "no_answer") is False
    question_log.log_feedback("F", "A", "good", conversation_id=CID)
    question_log.log_creative("I", "D", section=False)
    question_log.log_mcp("I", "D")
    assert question_log.delete_entry("x") is False
    assert question_log.delete_conversation(CID) == 0
    assert question_log.purge_older_than(1) == 0
    assert question_log.list_entries() == []

    assert question_log.QUESTION_LOG_FILE.read_bytes() == b"[{kaputt"


def test_log_file_is_written_compact(tmp_path, monkeypatch):
    _isolate(tmp_path, monkeypatch)

    question_log.log_question("Frage", CID)

    raw = question_log.QUESTION_LOG_FILE.read_text()
    assert "\n" not in raw and json.loads(raw)[0]["text"] == "Frage"


def test_every_new_entry_stores_the_app_version(tmp_path, monkeypatch):
    # Idee 7a0fe1f7: Antwortqualität über Versionen vergleichen.
    _isolate(tmp_path, monkeypatch)
    monkeypatch.setattr(question_log, "APP_VERSION", "v9.9.9")

    question_log.log_question("Frage", CID)
    question_log.log_creative("Anweisung", "Text", section=False)
    question_log.log_mcp("MCP", "Antwort")
    question_log.log_feedback("Ohne Treffer", "Antwort", "good")

    entries = question_log.list_entries()
    assert len(entries) == 4
    assert [e["version"] for e in entries] == ["v9.9.9"] * 4


def test_feedback_keeps_the_version_of_the_question(tmp_path, monkeypatch):
    _isolate(tmp_path, monkeypatch)
    monkeypatch.setattr(question_log, "APP_VERSION", "v1.0.0")
    entry_id = question_log.log_question("Frage", CID)
    question_log.set_answer(entry_id, "Antwort")

    monkeypatch.setattr(question_log, "APP_VERSION", "v2.0.0")
    question_log.log_feedback("Frage", "Antwort", "bad", conversation_id=CID)

    [entry] = question_log.list_entries()
    assert entry["feedback"] == "bad" and entry["version"] == "v1.0.0"


def test_old_entries_without_version_stay_readable(tmp_path, monkeypatch):
    _isolate(tmp_path, monkeypatch)
    question_log.QUESTION_LOG_FILE.write_text(
        json.dumps([{"id": "alt", "event_types": ["first_question"], "text": "Alt", "timestamp": "2026-01-01T00:00:00+00:00"}])
    )

    [entry] = question_log.list_entries()
    assert "version" not in entry


# Idee 918e687b: Bewertung 1-5 je Antwort (set_rating) und Variante.
def _logged(tmp_path, monkeypatch, first=True):
    _isolate(tmp_path, monkeypatch)
    return question_log.log_question("Frage?", first=first)


def test_set_rating_stores_rating_and_event_type(tmp_path, monkeypatch):
    entry_id = _logged(tmp_path, monkeypatch)

    assert question_log.set_rating(entry_id, 4) is True

    entry = question_log.list_entries()[0]
    assert entry["rating"] == 4
    assert entry["event_types"] == ["first_question", "rating"]


def test_set_rating_works_for_follow_up(tmp_path, monkeypatch):
    entry_id = _logged(tmp_path, monkeypatch, first=False)

    assert question_log.set_rating(entry_id, 1) is True
    assert question_log.list_entries()[0]["rating"] == 1


def test_set_rating_second_rating_changes_nothing(tmp_path, monkeypatch):
    entry_id = _logged(tmp_path, monkeypatch)
    question_log.set_rating(entry_id, 4)

    assert question_log.set_rating(entry_id, 2) is False

    entry = question_log.list_entries()[0]
    assert entry["rating"] == 4
    assert entry["event_types"] == ["first_question", "rating"]


def test_set_rating_rejects_feedback_entry_and_unknown_id(tmp_path, monkeypatch):
    _isolate(tmp_path, monkeypatch)
    question_log.log_feedback("F", "A", "good")
    feedback_id = question_log.list_entries()[0]["id"]

    assert question_log.set_rating(feedback_id, 3) is False
    assert question_log.set_rating("0" * 32, 3) is False
    assert "rating" not in question_log.list_entries()[0]


def test_set_rating_then_set_answer_keeps_both(tmp_path, monkeypatch):
    entry_id = _logged(tmp_path, monkeypatch)

    question_log.set_rating(entry_id, 5)
    question_log.set_answer(entry_id, "Antwort")

    entry = question_log.list_entries()[0]
    assert entry["rating"] == 5 and entry["answer"] == "Antwort"


def test_set_rating_returns_false_when_log_not_writable(tmp_path, monkeypatch):
    entry_id = _logged(tmp_path, monkeypatch)
    question_log.QUESTION_LOG_FILE.write_bytes(b"[{kaputt")

    assert question_log.set_rating(entry_id, 3) is False


def test_log_question_writes_variant_only_when_given(tmp_path, monkeypatch):
    _isolate(tmp_path, monkeypatch)

    question_log.log_question("Ohne")
    question_log.log_question("Mit", variant="A")

    by_text = {e["text"]: e for e in question_log.list_entries()}
    assert "variant" not in by_text["Ohne"]
    assert by_text["Mit"]["variant"] == "A"


# --- Idee bcf23cb8: mehrere Prozesse schreiben dieselbe Datei ---

def _append_many(path, count):
    from app import question_log as ql

    ql.QUESTION_LOG_FILE = __import__("pathlib").Path(path)
    for i in range(count):
        ql.log_question(f"Frage {i}")


def test_two_processes_appending_lose_no_entry(tmp_path):
    import multiprocessing

    path = str(tmp_path / "question_log.json")
    ctx = multiprocessing.get_context("fork")
    procs = [ctx.Process(target=_append_many, args=(path, 50)) for _ in range(2)]
    [p.start() for p in procs]
    [p.join(120) for p in procs]
    assert all(p.exitcode == 0 for p in procs)
    entries = json.loads((tmp_path / "question_log.json").read_text())
    assert len(entries) == 100


# --- Idee bcf23cb8: Varianten ergänzen statt ersetzen, Meta, A beim Antworten ---

def test_set_variants_adds_only_given_keys_and_keeps_others(tmp_path, monkeypatch):
    _isolate(tmp_path, monkeypatch)
    entry_id = question_log.log_question("Frage")

    question_log.set_variants(entry_id, {"b": "Antwort B"})
    question_log.set_variants(entry_id, {"c": "Antwort C"})

    assert question_log.get_entry(entry_id)["variants"] == {"b": "Antwort B", "c": "Antwort C"}


def test_set_variants_stores_meta_per_key_with_text_in_one_write(tmp_path, monkeypatch):
    _isolate(tmp_path, monkeypatch)
    entry_id = question_log.log_question("Frage")
    meta = {"status": "ok", "model": "m", "cost_eur": 0.12, "seconds": 3.4, "started": "2026-12-08T10:00:00+00:00"}

    question_log.set_variants(entry_id, {"b": "Text"}, meta={"b": meta, "c": {"status": "waiting"}})

    entry = question_log.get_entry(entry_id)
    assert entry["variants"] == {"b": "Text"}
    assert entry["variant_meta"] == {"b": meta, "c": {"status": "waiting"}}


def test_set_variants_meta_only_creates_no_variants_key(tmp_path, monkeypatch):
    _isolate(tmp_path, monkeypatch)
    entry_id = question_log.log_question("Frage")

    question_log.set_variants(entry_id, {}, meta={"b": {"status": "running"}})

    entry = question_log.get_entry(entry_id)
    assert "variants" not in entry and entry["variant_meta"]["b"]["status"] == "running"


def test_set_answer_with_served_writes_answer_variant_text_and_letter_together(tmp_path, monkeypatch):
    _isolate(tmp_path, monkeypatch)
    entry_id = question_log.log_question("Frage")
    question_log.set_variants(entry_id, {"a": "A-Text"})

    question_log.set_answer(entry_id, "Antwort B", served="b")

    entry = question_log.get_entry(entry_id)
    assert entry["answer"] == "Antwort B" and entry["variants"] == {"a": "A-Text", "b": "Antwort B"}
    assert entry["variant"] == "B"


def test_set_answer_served_a_overwrites_the_drawn_letter(tmp_path, monkeypatch):
    # Fallback: gelost wurde C, ausgespielt wurde A -> Kennung im Log muss A sein.
    _isolate(tmp_path, monkeypatch)
    entry_id = question_log.log_question("Frage", variant="C")

    question_log.set_answer(entry_id, "Antwort A", served="a")

    assert question_log.get_entry(entry_id)["variant"] == "A"


def test_set_answer_without_served_leaves_variants_and_letter_alone(tmp_path, monkeypatch):
    _isolate(tmp_path, monkeypatch)
    entry_id = question_log.log_question("Frage")

    question_log.set_answer(entry_id, "Antwort A")

    entry = question_log.get_entry(entry_id)
    assert "variants" not in entry and "variant" not in entry


def test_process_lock_fallback_is_warned_once(tmp_path, caplog):
    import logging

    from app import jsonstore

    (tmp_path / "blocker").write_text("x")  # Verzeichnis nicht anlegbar -> Sperrdatei nicht nutzbar
    lock = jsonstore.ProcessLock(lambda: tmp_path / "blocker" / "data.json")
    jsonstore.ProcessLock._warned = False
    with caplog.at_level(logging.WARNING, logger="app.jsonstore"):
        for _ in range(3):
            with lock:
                pass
    assert len([r for r in caplog.records if "Sperrdatei" in r.getMessage()]) == 1


# --- Idee 9f755652: Version der Anweisung je Variante im Log ---

def test_set_answer_and_set_variants_merge_prompts_instead_of_replacing(tmp_path, monkeypatch):
    _isolate(tmp_path, monkeypatch)
    entry_id = question_log.log_question("Frage")

    question_log.set_answer(entry_id, "Antwort", served="a", prompts={"a": 2})
    question_log.set_variants(entry_id, {"b": "Text B"}, prompts={"b": None})  # None = Repo-Text, nie eine Nummer
    question_log.set_variants(entry_id, {"c": "Text C"}, prompts={"c": 1})

    assert question_log.get_entry(entry_id)["prompts"] == {"a": 2, "b": None, "c": 1}


def test_entries_without_prompts_get_no_prompts_key(tmp_path, monkeypatch):
    _isolate(tmp_path, monkeypatch)
    entry_id = question_log.log_question("Frage")

    question_log.set_answer(entry_id, "Antwort", served="a")
    question_log.set_variants(entry_id, {"b": "B"}, meta={"b": {"status": "ok"}})

    assert "prompts" not in question_log.get_entry(entry_id)


def test_log_question_writes_input_mode_only_when_given(tmp_path, monkeypatch):
    # Idee f0284ebb: Eingabeart (Mikrofon/Text) je Frage, Altbestand ohne Feld.
    _isolate(tmp_path, monkeypatch)

    question_log.log_question("Ohne")
    question_log.log_question("Gesprochen", input_mode="voice")
    question_log.log_question("Getippt", input_mode="text")

    by_text = {e["text"]: e for e in question_log.list_entries()}
    assert "input_mode" not in by_text["Ohne"]
    assert by_text["Gesprochen"]["input_mode"] == "voice"
    assert by_text["Getippt"]["input_mode"] == "text"


def test_later_updates_keep_input_mode(tmp_path, monkeypatch):
    _isolate(tmp_path, monkeypatch)
    entry_id = question_log.log_question("Frage", input_mode="voice")

    question_log.set_answer(entry_id, "Antwort")
    question_log.set_rating(entry_id, 4)
    question_log.add_event_type(entry_id, "no_answer")

    entry = question_log.get_entry(entry_id)
    assert entry["answer"] == "Antwort" and entry["rating"] == 4
    assert entry["input_mode"] == "voice"


# Idee 31a81645: Note je Konversation (set_conversation_rating), am ersten Eintrag.
def _conversation(tmp_path, monkeypatch, rounds=3):
    _isolate(tmp_path, monkeypatch)
    return [question_log.log_question(f"Frage {i}", conversation_id="k" * 32, first=i == 0) for i in range(rounds)]


def _by_id():
    return {e["id"]: e for e in question_log.list_entries()}


def test_conversation_rating_lands_on_first_entry_only(tmp_path, monkeypatch):
    ids = _conversation(tmp_path, monkeypatch)

    assert question_log.set_conversation_rating(ids[2], 4) is True

    entries = _by_id()
    assert entries[ids[0]]["conversation_rating"] == 4
    assert "rating" in entries[ids[0]]["event_types"]
    assert all("conversation_rating" not in entries[i] and "rating" not in entries[i] for i in ids[1:])


def test_conversation_rating_without_conversation_id_goes_to_the_entry(tmp_path, monkeypatch):
    entry_id = _logged(tmp_path, monkeypatch)

    assert question_log.set_conversation_rating(entry_id, 5) is True

    assert question_log.list_entries()[0]["conversation_rating"] == 5


def test_conversation_rating_second_try_changes_nothing(tmp_path, monkeypatch):
    ids = _conversation(tmp_path, monkeypatch)
    question_log.set_conversation_rating(ids[1], 4)

    assert question_log.set_conversation_rating(ids[2], 1) is False

    assert _by_id()[ids[0]]["conversation_rating"] == 4


def test_conversation_rating_rejects_feedback_unknown_and_creative(tmp_path, monkeypatch):
    _isolate(tmp_path, monkeypatch)
    question_log.log_feedback("Frage", "Antwort", "up")
    question_log.log_creative("Anweisung", "Text", False)
    question_log.log_mcp("Anweisung", "Text")
    before = question_log.list_entries()

    for entry in before:
        assert question_log.set_conversation_rating(entry["id"], 3) is False
    assert question_log.set_conversation_rating("0" * 32, 3) is False
    assert question_log.list_entries() == before


def test_conversation_rating_returns_false_when_log_not_writable(tmp_path, monkeypatch):
    ids = _conversation(tmp_path, monkeypatch)
    question_log.QUESTION_LOG_FILE.write_bytes(b"[{kaputt")

    assert question_log.set_conversation_rating(ids[0], 3) is False


def test_set_rating_after_conversation_rating_adds_rating_event_type_once(tmp_path, monkeypatch):
    ids = _conversation(tmp_path, monkeypatch)
    question_log.set_conversation_rating(ids[0], 4)

    assert question_log.set_rating(ids[0], 2) is True

    assert _by_id()[ids[0]]["event_types"].count("rating") == 1
