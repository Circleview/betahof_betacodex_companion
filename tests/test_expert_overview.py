"""Idee be8e40ba: Bewertungsübersicht - Rückstau (Antwortbewertung) und Expertenbewertung im Fragen-Log."""

import json
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from app import auth, question_log, ratelimit, users
from app import main as main_module

T0 = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)
DAY = timedelta(days=1)


@pytest.fixture(autouse=True)
def _isolate(tmp_path, monkeypatch):
    monkeypatch.setattr(question_log, "QUESTION_LOG_FILE", tmp_path / "question_log.json")
    monkeypatch.setattr(users, "USERS_FILE", tmp_path / "users.json")
    monkeypatch.setenv("ANSWER_VARIANTS_ENABLED", "true")
    monkeypatch.setattr(ratelimit, "_request_log", {})
    monkeypatch.setattr(question_log, "REVIEW_QUIET", timedelta.min)
    for email in ("a@x", "b@x", "c@x"):
        users.invite_user(email, users.ANTWORT_PRUEFER, invited_by="t")


@pytest.fixture
def http():
    return TestClient(main_module.app)


def as_user(http, email, role):
    users.invite_user(email, role, invited_by="test")
    http.cookies.set(auth.SESSION_COOKIE_NAME, auth.create_session_token(email))


def seed(text="Frage", **kw):
    entry_id = question_log.log_question(text, **kw)
    question_log.set_variants(entry_id, {"a": "Antwort AAA", "b": "Antwort BBB", "c": "Antwort CCC"})
    return entry_id


def full(email, entry_id, now=T0, ranks=None, bad=()):
    assert question_log.next_for_review(email, now=now)["entry_id"] == entry_id
    ranks = ranks or {1: 1, 2: 2, 3: 3}
    assert question_log.save_review(entry_id, email, ranks, set(bad), now=now) == "ok"


def done_entry(first, second, now=T0):
    entry_id = seed()
    full(first, entry_id, now)
    full(second, entry_id, now)
    return entry_id


def partial_entry(email, now=T0):
    entry_id = seed()
    full(email, entry_id, now)
    return entry_id


# --- Rückstau ---


def test_backlog_counts_waiting_split_pace_and_weeks():
    # 6 fertige Konversationen (12 Bewertungen) + 5 halbe (5) = 17 Bewertungen von 3 Personen in 30 Tagen.
    for first, second in [("a@x", "b@x"), ("a@x", "c@x"), ("b@x", "c@x")] * 2:
        done_entry(first, second)
    for _ in range(5):
        partial_entry("a@x")
    for n in range(9):
        seed(f"offen {n}")
    # Tempo 17 * 7 / 30 = 3,97 je Woche; nötig 2 * 9 + 5 = 23 Bewertungen -> 5,8 -> 6 Wochen.
    assert question_log.review_backlog(now=T0) == {
        "waiting": 14, "none": 9, "partial": 5, "done": 6,
        "active_reviewers": 3, "reviews_per_week": 4.0, "weeks": 6,
    }


def test_empty_log_has_no_backlog_and_zero_weeks():
    assert question_log.review_backlog(now=T0) == {
        "waiting": 0, "none": 0, "partial": 0, "done": 0, "active_reviewers": 0, "reviews_per_week": 0.0, "weeks": 0,
    }


def test_weeks_unknown_without_any_active_reviewer():
    seed("offen")
    assert question_log.review_backlog(now=T0)["weeks"] is None  # keine Division durch 0


def test_weeks_unknown_with_one_active_reviewer():
    partial_entry("a@x")
    seed("offen")
    result = question_log.review_backlog(now=T0)
    assert result["active_reviewers"] == 1 and result["weeks"] is None and result["waiting"] == 2


def test_rate_is_shown_with_one_decimal_but_weeks_use_the_exact_value():
    # 2 Bewertungen von 2 Personen in 30 Tagen: 2 * 7 / 30 = 0,47 -> 0,5 je Woche; 1 offene Konversation = 2 Bewertungen.
    done_entry("a@x", "b@x")
    seed("offen")
    result = question_log.review_backlog(now=T0)
    assert result["reviews_per_week"] == 0.5
    assert result["weeks"] == 5  # ceil(2 / 0,4667) = 5 (mit gerundeten 0,5 wären es 4)


def test_old_review_counts_as_done_but_not_for_the_pace():
    done_entry("a@x", "b@x", now=T0 - 31 * DAY)
    result = question_log.review_backlog(now=T0)
    assert result["done"] == 1 and result["active_reviewers"] == 0
    assert result["reviews_per_week"] == 0.0 and result["waiting"] == 0 and result["weeks"] == 0


def test_review_within_30_days_counts_for_the_pace():
    done_entry("a@x", "b@x", now=T0 - 29 * DAY)
    assert question_log.review_backlog(now=T0)["active_reviewers"] == 2


def test_people_without_reviewer_role_do_not_count_for_the_pace():
    # Entferntes Konto und entzogene Rolle: Die Bewertungen zählen als fertig, aber diese Personen bewerten nicht mehr.
    users.invite_user("quelle@x", users.QUELLEN_PFLEGER, invited_by="t")
    done_entry("weg@x", "quelle@x")
    seed("offen")
    result = question_log.review_backlog(now=T0)
    assert result["done"] == 1 and result["active_reviewers"] == 0
    assert result["reviews_per_week"] == 0.0 and result["weeks"] is None


def test_reserved_incomplete_and_skipped_reviews_do_not_count():
    reserved, skipped = seed("reserviert"), seed("zurückgestellt")
    assert question_log.next_for_review("a@x", now=T0)["entry_id"] == reserved
    question_log.save_review(reserved, "a@x", {1: 1}, set(), now=T0)  # unvollständig
    assert question_log.next_for_review("b@x", now=T0)["entry_id"] == skipped
    question_log.skip_review(skipped, "b@x", now=T0)
    result = question_log.review_backlog(now=T0)
    assert (result["none"], result["partial"], result["done"], result["active_reviewers"]) == (2, 0, 0, 0)


def test_young_or_faulty_conversations_do_not_wait(monkeypatch):
    monkeypatch.setattr(question_log, "REVIEW_QUIET", timedelta(minutes=30))
    seed("jung")
    faulty = seed("fehlerhaft")
    question_log.set_variants(faulty, {}, meta={k: {"status": "timeout" if k == "b" else "ok"} for k in "abc"})
    now = datetime.now(timezone.utc)
    assert question_log.review_backlog(now=now)["waiting"] == 0
    assert question_log.review_backlog(now=now + timedelta(minutes=31))["waiting"] == 1  # nur die junge, fehlerfreie


def test_conversation_continued_after_two_reviews_stays_done():
    first = seed(conversation_id="c" * 32)
    full("a@x", first)
    full("b@x", first)
    question_log.log_question("Folgefrage", conversation_id="c" * 32, first=False)  # nicht mehr bewertbar
    result = question_log.review_backlog(now=T0)
    assert result["done"] == 1 and result["waiting"] == 0


def test_unreadable_log_gives_no_backlog(tmp_path):
    question_log.QUESTION_LOG_FILE.write_text("{kaputt", encoding="utf-8")
    assert question_log.review_backlog(now=T0) is None


# --- Status-Route ---


def test_status_gives_backlog_to_system_admin_only(http):
    seed("offen")
    as_user(http, "rev@test.local", users.ANTWORT_PRUEFER)
    assert http.get("/api/answer-review/status").json() == {"enabled": True}
    as_user(http, "adm@test.local", users.SYSTEM_ADMIN)
    body = http.get("/api/answer-review/status").json()
    assert set(body) == {"enabled", "backlog"}
    assert set(body["backlog"]) == {"waiting", "none", "partial", "done", "active_reviewers", "reviews_per_week", "weeks"}
    assert body["backlog"]["waiting"] == 1 and body["backlog"]["none"] == 1


def test_status_has_no_backlog_when_switch_is_off_or_log_unreadable(http, monkeypatch):
    as_user(http, "adm@test.local", users.SYSTEM_ADMIN)
    question_log.QUESTION_LOG_FILE.write_text("{kaputt", encoding="utf-8")
    assert http.get("/api/answer-review/status").json() == {"enabled": True}
    monkeypatch.setenv("ANSWER_VARIANTS_ENABLED", "")
    assert http.get("/api/answer-review/status").json() == {"enabled": False}


def test_next_keeps_exactly_the_blind_fields(http):
    seed()
    as_user(http, "adm@test.local", users.SYSTEM_ADMIN)
    body = http.post("/api/answer-review/next").json()
    assert set(body) == {"entry_id", "text", "title", "turns", "ranks", "bad", "feedback"}


# --- Expertenbewertung im Fragen-Log ---


def test_question_log_with_ratings_is_forbidden_for_reviewers(http):
    entry_id = partial_entry("a@x")
    as_user(http, "rev@test.local", users.ANTWORT_PRUEFER)
    assert http.get("/api/question-log").status_code == 403
    assert http.get(f"/api/question-log/{entry_id}").status_code == 403


@pytest.fixture
def reversed_order(monkeypatch):
    # Slot 1 = Variante c, Slot 2 = b, Slot 3 = a.
    monkeypatch.setattr(question_log.random, "shuffle", lambda order: order.reverse())


def detail(http, entry_id):
    return http.get(f"/api/question-log/{entry_id}").json()


def test_detail_maps_slots_to_variant_letters_with_name_email_and_feedback(http, reversed_order):
    users.invite_user("erika@x.de", users.ANTWORT_PRUEFER, invited_by="t", name="Erika Beispiel")
    entry_id = seed()
    full("erika@x.de", entry_id, ranks={1: 2, 3: 1}, bad={2})
    question_log.save_feedback(entry_id, "erika@x.de", 1, "Gut gegliedert")  # Slot 1 = Variante c
    as_user(http, "adm@test.local", users.SYSTEM_ADMIN)
    assert detail(http, entry_id)["expert_ratings"] == [{
        "name": "Erika Beispiel", "email": "erika@x.de",
        "variants": {
            "a": {"rank": 1, "feedback": None},
            "b": {"rank": None, "feedback": None},  # Mülleimer
            "c": {"rank": 2, "feedback": "Gut gegliedert"},
        },
    }]


def test_detail_shows_email_without_name_or_account(http):
    users.invite_user("ohne@x.de", users.ANTWORT_PRUEFER, invited_by="t")  # Konto ohne Namen
    entry_id = seed()
    full("ohne@x.de", entry_id)
    full("geloescht@x.de", entry_id)  # kein Konto (mehr)
    as_user(http, "adm@test.local", users.SYSTEM_ADMIN)
    ratings = detail(http, entry_id)["expert_ratings"]
    assert sorted((r["name"], r["email"]) for r in ratings) == [("geloescht@x.de", "geloescht@x.de"), ("ohne@x.de", "ohne@x.de")]


def test_detail_hides_incomplete_reviews_and_their_feedback(http):
    entry_id = seed()
    full("a@x", entry_id)
    question_log.next_for_review("b@x", now=T0)
    question_log.save_review(entry_id, "b@x", {1: 1}, set(), now=T0)  # unvollständig
    question_log.save_feedback(entry_id, "b@x", 1, "GEHEIM-HALBFERTIG")
    as_user(http, "adm@test.local", users.SYSTEM_ADMIN)
    body = detail(http, entry_id)
    assert [r["email"] for r in body["expert_ratings"]] == ["a@x"]
    assert "GEHEIM-HALBFERTIG" not in json.dumps(body) and "b@x" not in json.dumps(body)


def test_detail_of_follow_up_has_no_ratings(http):
    first = seed(conversation_id="d" * 32)
    follow = question_log.log_question("Folge", conversation_id="d" * 32, first=False)
    question_log.set_variants(follow, {"a": "AA", "b": "BB", "c": "CC"})  # sonst wäre die Konversation nicht bewertbar
    full("a@x", first)
    as_user(http, "adm@test.local", users.SYSTEM_ADMIN)
    assert detail(http, follow)["expert_ratings"] == []


def test_list_marks_only_the_first_entry_and_never_leaks_people_or_feedback(http):
    users.invite_user("erika@x.de", users.ANTWORT_PRUEFER, invited_by="t", name="Erika Beispiel")
    done_entry("erika@x.de", "b@x")  # fertig (Text "Frage")
    cid = "e" * 32
    seed("Erste", conversation_id=cid)
    follow = question_log.log_question("Folge", conversation_id=cid, first=False)
    question_log.set_variants(follow, {"a": "AA", "b": "BB", "c": "CC"})
    seed("Zweite", conversation_id="f" * 32)
    question_log.log_question("Ohne Varianten")  # nie bewertbar
    question_log.next_for_review("erika@x.de", now=T0)  # reserviert nur: zählt nicht
    as_user(http, "adm@test.local", users.SYSTEM_ADMIN)
    body = http.get("/api/question-log").json()
    marks = {e["text"]: e["expert_done"] for e in body}
    assert marks == {"Frage": 2, "Erste": 0, "Zweite": 0, "Folge": None, "Ohne Varianten": None}
    dumped = json.dumps(body)
    assert "Erika" not in dumped and "erika@x.de" not in dumped and "expert_ratings" not in dumped


def test_list_marks_unreviewable_conversation_with_a_completed_review(http):
    first = seed(conversation_id="1" * 32)
    full("a@x", first)
    question_log.log_question("Folge", conversation_id="1" * 32, first=False)  # jetzt nicht mehr bewertbar
    as_user(http, "adm@test.local", users.SYSTEM_ADMIN)
    marks = {e["text"]: e["expert_done"] for e in http.get("/api/question-log").json()}
    assert marks["Frage"] == 1


def test_switch_off_hides_marks_and_names(http, monkeypatch):
    users.invite_user("erika@x.de", users.ANTWORT_PRUEFER, invited_by="t", name="Erika Beispiel")
    entry_id = seed()
    full("erika@x.de", entry_id)
    monkeypatch.setenv("ANSWER_VARIANTS_ENABLED", "")
    as_user(http, "adm@test.local", users.SYSTEM_ADMIN)
    assert all(e["expert_done"] is None for e in http.get("/api/question-log").json())
    body = detail(http, entry_id)
    assert body["expert_ratings"] is None
    assert "Erika" not in json.dumps(body) and "erika@x.de" not in json.dumps(body)
