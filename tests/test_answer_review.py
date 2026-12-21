"""Idee 6c29251b: blinde Antwortbewertung (Paket P1, Backend)."""

import json
import threading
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
    # Ruhezeit aus: die meisten Tests rechnen mit festem T0 vor dem echten Zeitstempel der Einträge.
    monkeypatch.setattr(question_log, "REVIEW_QUIET", timedelta.min)


def seed(text="Frage", variants=("Antwort AAA", "Antwort BBB", "Antwort CCC"), event_types=None, first=True):
    entry_id = question_log.log_question(text, first=first)
    if variants:
        question_log.set_variants(entry_id, dict(zip("abc", variants)))
    for event_type in event_types or []:
        question_log.add_event_type(entry_id, event_type)
    return entry_id


def raw(entry_id):
    return next(e for e in question_log.list_entries() if e["id"] == entry_id)


def nxt(email, now=T0):
    return question_log.next_for_review(email, now=now)


def full(email, entry_id, now=T0):
    return question_log.save_review(entry_id, email, {1: 1, 2: 2, 3: 3}, set(), now=now)


@pytest.fixture
def http(tmp_path):
    return TestClient(main_module.app)


def as_user(http, email, role):
    users.invite_user(email, role, invited_by="test")
    http.cookies.set(auth.SESSION_COOKIE_NAME, auth.create_session_token(email))


def admin(http, email="admin@test.local"):
    as_user(http, email, users.SYSTEM_ADMIN)


# --- Format / Kürzung ---


def test_set_variants_truncates_like_answer_and_keeps_image_markers():
    entry_id = seed(variants=None)
    question_log.set_variants(entry_id, {"a": "x" * 30000, "b": "Text [bild:1.1] Ende", "c": "c"})
    variants = raw(entry_id)["variants"]
    assert len(variants["a"]) == 20000 and variants["a"].endswith("…")
    assert variants["b"] == "Text [bild:1.1] Ende"


def test_later_writes_keep_variants_and_reviews():
    entry_id = seed(event_types=[])
    nxt("a@x")
    question_log.set_answer(entry_id, "Antwort")
    question_log.add_event_type(entry_id, "no_answer")
    question_log.log_feedback("Frage", "Antwort", "up")
    entry = raw(entry_id)
    assert set(entry["variants"]) == {"a", "b", "c"} and "a@x" in entry["reviews"]


# --- Zuteilung ---


def test_nothing_open_returns_none():
    assert nxt("a@x") is None


def test_ineligible_entries_are_never_assigned():
    seed(variants=None)
    seed(variants=("a", "", "c"))
    seed(first=False)
    assert nxt("a@x") is None


def test_entry_with_no_answer_event_is_reviewable():
    # Idee 6293338a: Absagen von A zählen in der Bewertung mit.
    entry_id = seed(event_types=["no_answer"])
    assert nxt("a@x")["entry_id"] == entry_id


def _meta(**statuses):
    return {k: {"status": v} for k, v in statuses.items()}


def test_entry_with_a_non_ok_variant_status_is_not_reviewable():
    # Teiltext nach Client-Abbruch hat Meta "timeout": nie in die Expertenbewertung.
    entry_id = seed()
    question_log.set_variants(entry_id, {}, meta=_meta(a="ok", b="timeout", c="ok"))
    assert nxt("a@x") is None


def test_entry_with_all_ok_meta_or_without_meta_is_reviewable():
    with_meta, old = seed(), seed()
    question_log.set_variants(with_meta, {}, meta=_meta(a="ok", b="ok", c="ok"))
    assert {nxt("a@x")["entry_id"], nxt("b@x")["entry_id"]} == {with_meta, old}


def test_entry_with_meta_missing_one_letter_is_not_reviewable():
    entry_id = seed()
    question_log.set_variants(entry_id, {}, meta=_meta(b="ok", c="ok"))
    assert nxt("a@x") is None


def test_next_hides_variant_identity():
    seed()
    result = nxt("a@x")
    assert result["text"] == "Frage"
    dumped = json.dumps(result)
    assert "order" not in dumped and "variant" not in dumped
    assert not {"a", "b", "c"} & set(result) and "a@x" not in dumped
    assert sorted(a["slot"] for a in result["turns"][0]["answers"]) == [1, 2, 3]
    assert {a["text"] for a in result["turns"][0]["answers"]} == {"Antwort AAA", "Antwort BBB", "Antwort CCC"}
    assert all(set(a) == {"slot", "text", "sources"} for a in result["turns"][0]["answers"])


def test_order_is_shuffled_across_entries():
    orders = set()
    for i in range(30):
        entry_id = seed(f"F{i}")
        nxt("a@x")
        orders.add(tuple(raw(entry_id)["reviews"]["a@x"]["order"]))
        full("a@x", entry_id)
    assert len(orders) > 1
    assert all(sorted(o) == ["a", "b", "c"] for o in orders)


def test_own_incomplete_review_comes_back_first():
    first = seed("Alt")
    seed("Neu")
    one = nxt("a@x")
    assert one["entry_id"] == first
    question_log.save_review(first, "a@x", {2: 1}, set(), now=T0)
    again = nxt("a@x")
    assert again["entry_id"] == first and again["ranks"] == {"2": 1} and again["bad"] == []
    assert [a["text"] for a in again["turns"][0]["answers"]] == [a["text"] for a in one["turns"][0]["answers"]]


def test_entries_without_reviews_first_then_oldest_first():
    old_one = seed("alt1")
    old_two = seed("alt2")
    new = seed("neu")
    assert nxt("a@x")["entry_id"] == old_one
    full("a@x", old_one)
    assert nxt("b@x")["entry_id"] == old_two  # 0 Bewertungen vor 1
    question_log.save_review(old_two, "b@x", {}, set(), now=T0)
    assert nxt("c@x")["entry_id"] == new
    # c hat new reserviert; d: new hat 1 Reservierung, old_one 1 vollständige, old_two 1 Reservierung -> älteste zuerst
    assert nxt("d@x")["entry_id"] == old_one


def test_reviewer_never_gets_own_completed_entry_again():
    entry_id = seed()
    nxt("a@x")
    full("a@x", entry_id)
    assert nxt("a@x") is None


def test_third_reviewer_does_not_get_entry_with_two_complete_reviews():
    entry_id = seed()
    for email in ("a@x", "b@x"):
        nxt(email)
        full(email, entry_id)
    assert nxt("c@x") is None


def test_old_reservation_does_not_count_after_seven_days():
    entry_id = seed()
    nxt("a@x", now=T0)
    nxt("b@x", now=T0)
    assert nxt("c@x", now=T0) is None  # zwei frische Reservierungen
    assert nxt("c@x", now=T0 + 8 * DAY)["entry_id"] == entry_id


def test_reservation_just_inside_seven_days_still_counts():
    seed()
    nxt("a@x", now=T0)
    nxt("b@x", now=T0)
    assert nxt("c@x", now=T0 + 6 * DAY) is None


def test_email_is_normalized():
    entry_id = seed()
    nxt(" A@X ")
    assert full("A@X", entry_id) == "ok"
    assert nxt("A@x") is None
    assert list(raw(entry_id)["reviews"]) == ["a@x"]


# --- Speichern ---


@pytest.mark.parametrize(
    "ranks,bad",
    [
        ({1: 1, 2: 1}, set()),  # Rang doppelt
        ({1: 1, 2: 4}, set()),  # Rang > n
        ({1: 1, 2: 2}, {2}),  # Rang auf bad-Slot
        ({}, {1, 2, 3}),  # alle bad
        ({4: 1}, set()),  # Slot 4
        ({1: 3}, {2}),  # Rang 3 bei n=2
    ],
)
def test_invalid_rankings_raise(ranks, bad):
    entry_id = seed()
    nxt("a@x")
    with pytest.raises(ValueError):
        question_log.save_review(entry_id, "a@x", ranks, bad, now=T0)


def test_partial_ranks_ok_and_overwrite_and_mapping_via_order():
    entry_id = seed()
    shown = nxt("a@x")
    assert question_log.save_review(entry_id, "a@x", {2: 1}, set(), now=T0) == "ok"
    assert question_log.save_review(entry_id, "a@x", {3: 1, 1: 2}, {2}, now=T0) == "ok"
    review = raw(entry_id)["reviews"]["a@x"]
    texts = {a["slot"]: a["text"] for a in shown["turns"][0]["answers"]}
    order = review["order"]
    by_letter = {"a": "Antwort AAA", "b": "Antwort BBB", "c": "Antwort CCC"}
    assert by_letter[order[0]] == texts[1] and by_letter[order[2]] == texts[3]
    assert review["ranks"] == {"3": 1, "1": 2} and review["bad"] == [2]


def test_save_without_reservation_or_unknown_entry_is_not_found():
    entry_id = seed()
    assert full("a@x", entry_id) == "not_found"
    assert full("a@x", "nope") == "not_found"


def test_race_two_others_completed_gives_conflict():
    entry_id = seed()
    nxt("c@x", now=T0)
    later = T0 + 8 * DAY  # Reservierung von c ist veraltet
    for email in ("a@x", "b@x"):
        nxt(email, now=later)
        full(email, entry_id, now=later)
    assert full("c@x", entry_id, now=later) == "conflict"


def test_deleted_entry_takes_reviews_along_and_save_is_not_found():
    entry_id = seed()
    nxt("a@x")
    question_log.delete_entry(entry_id)
    assert full("a@x", entry_id) == "not_found"
    assert nxt("a@x") is None


def test_unreadable_log_is_unavailable_not_not_found():
    entry_id = seed()
    nxt("a@x")
    question_log.QUESTION_LOG_FILE.write_bytes(b"[{kaputt")
    assert full("a@x", entry_id) == "unavailable"
    assert question_log.skip_review(entry_id, "a@x", now=T0) == "unavailable"
    assert nxt("a@x") == "unavailable"


# --- Zurückstellen ---


def test_skip_once_frees_entry_for_others_and_for_self_after_three_days():
    entry_id = seed()
    nxt("a@x")
    nxt("b@x")
    assert question_log.skip_review(entry_id, "a@x", now=T0) == "ok"
    review = raw(entry_id)["reviews"]["a@x"]
    assert review["skips"] == 1 and review["ranks"] == {} and review["bad"] == []
    assert nxt("a@x", now=T0 + 2 * DAY) is None  # Pause läuft, a zählt nicht mehr
    again = nxt("a@x", now=T0 + 3 * DAY + timedelta(seconds=1))
    assert again["entry_id"] == entry_id
    assert nxt("c@x", now=T0 + 3 * DAY + timedelta(seconds=1)) is None  # b + a = 2


def test_skip_twice_never_again_for_self_but_others_continue():
    entry_id = seed()
    nxt("a@x")
    question_log.skip_review(entry_id, "a@x", now=T0)
    assert nxt("a@x", now=T0 + 4 * DAY)["entry_id"] == entry_id
    question_log.skip_review(entry_id, "a@x", now=T0 + 4 * DAY)
    assert raw(entry_id)["reviews"]["a@x"]["skips"] == 2
    assert nxt("a@x", now=T0 + 400 * DAY) is None
    assert nxt("b@x", now=T0 + 400 * DAY)["entry_id"] == entry_id


def test_skip_requires_reservation():
    entry_id = seed()
    assert question_log.skip_review(entry_id, "a@x", now=T0) == "not_found"


# --- HTTP ---

ROUTES = [
    ("get", "/api/answer-review/status", None),
    ("post", "/api/answer-review/next", None),
    ("put", "/api/answer-review/x", {"ranks": {}, "bad": []}),
    ("post", "/api/answer-review/x/skip", None),
]


def call(http, method, path, body=None):
    return getattr(http, method)(path, **({"json": body} if body is not None else {}))


@pytest.mark.parametrize("method,path,body", ROUTES)
def test_routes_forbidden_without_login_and_for_other_roles(http, method, path, body):
    assert call(http, method, path, body).status_code == 403
    for role in (users.QUELLEN_PFLEGER, users.USER_ADMIN, users.MCP_NUTZER):
        as_user(http, f"{role}@test.local", role)
        assert call(http, method, path, body).status_code == 403


def test_status_and_disabled_switch(http, monkeypatch):
    admin(http)
    # Idee be8e40ba: System-Admins bekommen zusätzlich den Rückstau (leeres Log = alles 0).
    assert http.get("/api/answer-review/status").json() == {"enabled": True, "backlog": {
        "waiting": 0, "none": 0, "partial": 0, "done": 0, "active_reviewers": 0, "reviews_per_week": 0.0, "weeks": 0}}
    monkeypatch.setenv("ANSWER_VARIANTS_ENABLED", "")
    assert http.get("/api/answer-review/status").json() == {"enabled": False}
    for method, path, body in ROUTES[1:]:
        assert call(http, method, path, body).status_code == 409


def test_next_http_hides_variants_and_returns_null_when_empty(http):
    admin(http)
    assert http.post("/api/answer-review/next").json() == {"entry": None}
    seed()
    body = http.post("/api/answer-review/next").json()
    assert "order" not in json.dumps(body) and "variant" not in json.dumps(body)
    assert body["text"] == "Frage"


def test_put_http_validation(http):
    admin(http)
    entry_id = seed()
    http.post("/api/answer-review/next")
    url = f"/api/answer-review/{entry_id}"
    bad_bodies = [
        {"ranks": {"1": 1, "2": 1}, "bad": []},  # doppelt
        {"ranks": {"1": 1, "2": 2}, "bad": [3, 3]},  # Duplikat bad
        {"ranks": {"1": 1}, "bad": [1]},  # Rang auf bad
        {"ranks": {}, "bad": [1, 2, 3]},  # alle bad
        {"ranks": {"4": 1}, "bad": []},  # Slot 4
        {"ranks": {"1": 4}, "bad": []},  # Rang 4
        {"ranks": {"1": True}, "bad": []},  # bool
        {"ranks": {"1": 1}, "bad": [], "extra": 1},  # Zusatzschlüssel
        {"ranks": {"1": 1, "2": 2}, "bad": [True]},
        {"ranks": {"1": 3}, "bad": [2]},  # Rang 3 bei n=2
    ]
    for body in bad_bodies:
        assert http.put(url, json=body).status_code == 422, body
    assert http.put(url, json={"ranks": {"2": 1}, "bad": []}).status_code == 200
    assert http.put(url, json={"ranks": {"2": 2, "1": 1, "3": 3}, "bad": []}).status_code == 200


def test_put_http_not_found_conflict_and_unavailable(http):
    admin(http)
    foreign = seed()
    nxt("other@x")
    url = f"/api/answer-review/{foreign}"
    assert http.put(url, json={"ranks": {}, "bad": []}).status_code == 404
    entry_id = seed("zwei")
    for email in ("m@x", "n@x"):
        nxt(email)
        full(email, entry_id)
    http.post("/api/answer-review/next")  # admin reserviert foreign/zwei? zwei hat 2 vollständige
    assert http.put(f"/api/answer-review/{entry_id}", json={"ranks": {}, "bad": []}).status_code == 404
    question_log.QUESTION_LOG_FILE.write_bytes(b"[{kaputt")
    assert http.post("/api/answer-review/next").status_code == 503
    assert http.put(url, json={"ranks": {}, "bad": []}).status_code == 503


def test_skip_http(http):
    admin(http)
    entry_id = seed()
    body = http.post("/api/answer-review/next").json()
    assert body["entry_id"] == entry_id
    assert http.post(f"/api/answer-review/{entry_id}/skip").status_code == 200
    assert http.post(f"/api/answer-review/{entry_id}/skip").status_code == 404
    assert http.post("/api/answer-review/next").json() == {"entry": None}


def test_deleted_during_review_is_404_and_next_loads_following(http):
    admin(http)
    first = seed("eins")
    second = seed("zwei")
    assert http.post("/api/answer-review/next").json()["entry_id"] == first
    question_log.delete_entry(first)
    assert http.put(f"/api/answer-review/{first}", json={"ranks": {"1": 1}, "bad": []}).status_code == 404
    assert http.post("/api/answer-review/next").json()["entry_id"] == second


def test_switch_off_during_review_gives_409(http, monkeypatch):
    admin(http)
    entry_id = seed()
    http.post("/api/answer-review/next")
    monkeypatch.setenv("ANSWER_VARIANTS_ENABLED", "")
    assert http.put(f"/api/answer-review/{entry_id}", json={"ranks": {"1": 1}, "bad": []}).status_code == 409


def test_admin_question_log_routes_hide_reviews(http):
    # Idee bcf23cb8: Variantentexte zeigt das Fragen-Log jetzt (Plan §9); Bewertungen nie.
    admin(http)
    entry_id = seed()
    nxt("a@x")
    for body in (
        http.get("/api/question-log").json(),
        [http.get(f"/api/question-log/{entry_id}").json()],
    ):
        dumped = json.dumps(body)
        assert "reviews" not in dumped and "a@x" not in dumped


def test_three_reviewers_in_parallel_get_distinct_limits():
    ids = [seed(f"F{i}") for i in range(3)]
    results = []

    def work(email):
        results.append(nxt(email)["entry_id"])

    threads = [threading.Thread(target=work, args=(f"{n}@x",)) for n in "abcdef"]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert len(results) == 6
    assert all(results.count(i) == 2 for i in ids)


def test_skipped_entry_goes_immediately_to_another_reviewer():
    entry_id = seed()
    nxt("a@x")
    nxt("b@x")
    question_log.skip_review(entry_id, "a@x", now=T0)
    assert nxt("c@x", now=T0)["entry_id"] == entry_id


# --- Idee 621f83fa: Rolle Antwort-Qualitätsprüfer ---

REVIEWER = "pruefer@test.local"


def reviewer(http):
    as_user(http, REVIEWER, users.ANTWORT_PRUEFER)


def test_reviewer_can_use_all_review_routes(http):
    reviewer(http)
    assert http.get("/api/answer-review/status").status_code == 200
    entry_id = seed()
    assert http.post("/api/answer-review/next").json()["entry_id"] == entry_id
    assert http.put(f"/api/answer-review/{entry_id}", json={"ranks": {"1": 1}, "bad": []}).status_code == 200
    assert http.post(f"/api/answer-review/{entry_id}/skip").status_code == 200


def test_reviewer_gets_conflict_when_switch_off(http, monkeypatch):
    reviewer(http)
    monkeypatch.setenv("ANSWER_VARIANTS_ENABLED", "")
    assert http.get("/api/answer-review/status").json() == {"enabled": False}
    for method, path, body in ROUTES[1:]:
        assert call(http, method, path, body).status_code == 409


def test_reviewer_next_has_exactly_the_blind_fields(http):
    reviewer(http)
    seed()
    body = http.post("/api/answer-review/next").json()
    assert set(body) == {"entry_id", "text", "title", "turns", "ranks", "bad", "feedback"}
    dumped = json.dumps(body)
    assert "@" not in dumped and "conversation_id" not in dumped


def test_reviewer_is_locked_out_of_admin_routes(http):
    reviewer(http)
    entry_id = seed()
    checks = [
        ("get", "/api/question-log", None),
        ("get", f"/api/question-log/{entry_id}", None),
        ("delete", f"/api/question-log/{entry_id}", None),
        ("get", "/api/audit-log", None),
        ("get", "/api/auth/users", None),
        ("put", "/api/auth/users/x@test.local/roles", {"roles": []}),
        ("post", "/api/auth/invite", {"email": "n@test.local", "role": users.QUELLEN_PFLEGER}),
        ("get", "/varianten", None),
    ]
    for method, path, body in checks:
        assert call(http, method, path, body).status_code == 403, path


def test_review_next_and_skip_are_rate_limited_per_account(http):
    reviewer(http)
    seed()
    codes = [http.post("/api/answer-review/next").status_code for _ in range(60)]
    assert set(codes) == {200}
    assert http.post("/api/answer-review/next").status_code == 429
    assert http.post("/api/answer-review/x/skip").status_code == 429
    admin(http, "other-admin@test.local")  # anderes Konto bleibt frei
    assert http.post("/api/answer-review/next").status_code == 200


def test_review_limit_counts_next_and_skip_together(http):
    reviewer(http)
    seed()
    for _ in range(30):
        assert http.post("/api/answer-review/next").status_code == 200
    for _ in range(30):
        assert http.post("/api/answer-review/x/skip").status_code == 404  # zählt trotzdem
    assert http.post("/api/answer-review/next").status_code == 429


# --- Kurzüberschrift langer Fragen (Nutzerwunsch 2026-12-09) ---


def test_long_question_gets_short_title_once_and_keeps_it(http, monkeypatch):
    from app import routes_varianten

    calls = []
    monkeypatch.setattr(routes_varianten, "short_title", lambda q, lang, channel, email: calls.append((lang, channel)) or "Kurzer Titel")
    long_text = "Wie gehe ich in einem großen Konzern mit festen Jahreszielen um, " * 4
    entry_id = seed(text=long_text)
    admin(http)
    first = http.post("/api/answer-review/next").json()
    assert first["title"] == "Kurzer Titel" and first["text"] == long_text
    assert calls == [("de", "antwortbewertung_titel")]
    assert raw(entry_id)["review_title"] == "Kurzer Titel"
    again = http.post("/api/answer-review/next").json()  # eigene offene Reservierung: kein zweiter Modellaufruf
    assert again["title"] == "Kurzer Titel" and len(calls) == 1


def test_short_question_and_failed_title_stay_without_title(http, monkeypatch):
    from app import routes_varianten

    monkeypatch.setattr(routes_varianten, "short_title", lambda *a: None)
    seed(text="x" * 200)
    admin(http)
    assert http.post("/api/answer-review/next").json()["title"] is None  # Fehler: ohne Titel, Seite zeigt nur die Frage


def test_short_question_never_calls_the_model(http, monkeypatch):
    from app import routes_varianten

    monkeypatch.setattr(routes_varianten, "short_title", lambda *a: pytest.fail("kurze Frage braucht keinen Titel"))
    seed(text="Kurze Frage?")
    admin(http)
    assert http.post("/api/answer-review/next").json()["title"] is None


def test_clean_title_keeps_first_line_without_markdown():
    from app.routes_varianten import clean_title

    assert clean_title("Umstellung auf Beta im Konzern\n\n**Wo anfangen:** 1. **P") == "Umstellung auf Beta im Konzern"
    assert clean_title('**„Beta im Konzern“**') == "Beta im Konzern"
    assert clean_title("  \n") is None


def test_clean_title_drops_placeholder_and_tags():
    # Idee f5b1b3f3: Haiku echot bei kurzen Fragen den Eingabe-Tag oder ein Platzhalterwort.
    from app.routes_varianten import clean_title

    for junk in ("<frage>", "<FRAGE>", "Frage", "Question:", "<frage></frage>", "Titel"):
        assert clean_title(junk) is None, junk
    assert clean_title("<frage>Was ist Beta?</frage>") == "Was ist Beta?"


# --- Ganze Konversationen (drei vollständige Gespräche vergleichen) ---


def seed_conversation(cid="k1", rounds=2, ok=True):
    ids = []
    for i in range(rounds):
        entry_id = question_log.log_question(f"Frage {i + 1}", conversation_id=cid, first=i == 0)
        question_log.set_variants(
            entry_id, {k: f"Runde {i + 1} {k.upper() * 3}" for k in "abc"},
            meta={k: {"status": "ok" if ok or i == 0 else "no_history"} for k in "abc"},
        )
        ids.append(entry_id)
    return ids


def test_conversation_is_one_review_with_all_turns_in_the_same_slot_order():
    first, follow = seed_conversation()
    view = nxt("a@x")
    assert view["entry_id"] == first and view["text"] == "Frage 1"
    assert [t["question"] for t in view["turns"]] == ["Frage 1", "Frage 2"]
    for slot in range(3):
        letter = view["turns"][0]["answers"][slot]["text"][-3:]
        assert view["turns"][1]["answers"][slot]["text"] == f"Runde 2 {letter}"
    order = raw(first)["reviews"]["a@x"]["order"]
    assert view["turns"][0]["answers"][0]["text"].endswith(order[0].upper() * 3)
    assert "reviews" not in raw(follow)
    assert nxt("b@x")["entry_id"] == first  # Folgefrage ist nie eine eigene Bewertung


def test_conversation_with_a_failed_turn_is_not_reviewable():
    seed_conversation(ok=False)
    assert nxt("a@x") is None


def test_conversation_waits_30_minutes_after_the_last_question(monkeypatch):
    monkeypatch.setattr(question_log, "REVIEW_QUIET", timedelta(minutes=30))
    seed_conversation()
    last = datetime.fromisoformat(question_log.list_entries()[0]["timestamp"])
    assert nxt("a@x", now=last + timedelta(minutes=29)) is None
    assert nxt("a@x", now=last + timedelta(minutes=30))["entry_id"]


# --- Idee f92ffd8c: Feedback je Variante ---


def fb(entry_id, email, slot, text):
    return question_log.save_feedback(entry_id, email, slot, text)


def fb_put(http, entry_id, slot, text):
    return http.put(f"/api/answer-review/{entry_id}/feedback", json={"slot": slot, "text": text})


def test_feedback_is_stored_by_letter_and_shown_at_same_slot():
    entry_id = seed()
    view = nxt("a@x")
    assert view["feedback"] == {}
    order = raw(entry_id)["reviews"]["a@x"]["order"]
    assert fb(entry_id, "a@x", 2, "  gut  ") == "ok"
    assert raw(entry_id)["reviews"]["a@x"]["feedback"] == {order[1]: "gut"}
    assert nxt("a@x")["feedback"] == {"2": "gut"}


def test_feedback_empty_text_deletes_key_and_unchanged_text_does_not_write(monkeypatch):
    entry_id = seed()
    nxt("a@x")
    fb(entry_id, "a@x", 1, "x")
    fb(entry_id, "a@x", 3, "z")
    saves = []
    real = question_log._save
    monkeypatch.setattr(question_log, "_save", lambda e: (saves.append(1), real(e)))
    assert fb(entry_id, "a@x", 1, " x ") == "ok"
    assert saves == []
    assert fb(entry_id, "a@x", 1, "   ") == "ok"
    assert nxt("a@x")["feedback"] == {"3": "z"}
    assert fb(entry_id, "a@x", 3, "") == "ok"
    assert "feedback" not in raw(entry_id)["reviews"]["a@x"] or raw(entry_id)["reviews"]["a@x"]["feedback"] == {}


def test_feedback_and_ranks_do_not_overwrite_each_other():
    entry_id = seed()
    nxt("a@x")
    fb(entry_id, "a@x", 1, "eins")
    assert question_log.save_review(entry_id, "a@x", {1: 1}, set(), now=T0) == "ok"
    fb(entry_id, "a@x", 2, "zwei")
    review = raw(entry_id)["reviews"]["a@x"]
    assert review["ranks"] == {"1": 1}
    assert nxt("a@x")["feedback"] == {"1": "eins", "2": "zwei"}


def test_parallel_feedback_on_three_slots_keeps_all():
    entry_id = seed()
    nxt("a@x")
    threads = [threading.Thread(target=fb, args=(entry_id, "a@x", s, f"t{s}")) for s in (1, 2, 3)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert nxt("a@x")["feedback"] == {"1": "t1", "2": "t2", "3": "t3"}


def test_feedback_does_not_touch_updated_counts_or_completeness():
    entry_id = seed()
    nxt("a@x")
    before = raw(entry_id)["reviews"]["a@x"]["updated_at"]
    fb(entry_id, "a@x", 1, "x")
    review = raw(entry_id)["reviews"]["a@x"]
    assert review["updated_at"] == before
    assert not question_log._complete(review)
    nxt("b@x")
    # Reservierung läuft trotz Feedback nach 7 Tagen ab
    assert question_log._counts(review, T0 + 8 * DAY) is False


def test_feedback_survives_skip_and_follows_variant_after_new_shuffle():
    entry_id = seed()
    nxt("a@x")
    order = raw(entry_id)["reviews"]["a@x"]["order"]
    fb(entry_id, "a@x", 3, "dritte")
    letter = order[2]
    assert question_log.skip_review(entry_id, "a@x", now=T0) == "ok"
    assert raw(entry_id)["reviews"]["a@x"]["feedback"] == {letter: "dritte"}
    assert fb(entry_id, "a@x", 1, "x") == "not_found"
    view = nxt("a@x", now=T0 + 4 * DAY)
    new_order = raw(entry_id)["reviews"]["a@x"]["order"]
    assert view["feedback"] == {str(new_order.index(letter) + 1): "dritte"}
    # zweites Zurückstellen behält es ebenfalls
    question_log.skip_review(entry_id, "a@x", now=T0 + 4 * DAY)
    assert raw(entry_id)["reviews"]["a@x"]["feedback"] == {letter: "dritte"}


def test_feedback_not_found_without_reservation_and_unavailable_on_broken_log():
    entry_id = seed()
    assert fb(entry_id, "a@x", 1, "x") == "not_found"
    nxt("b@x")
    assert fb(entry_id, "a@x", 1, "x") == "not_found"
    question_log.QUESTION_LOG_FILE.write_bytes(b"[{kaputt")
    assert fb(entry_id, "b@x", 1, "x") == "unavailable"


def test_feedback_allowed_when_two_others_complete_and_on_own_complete_review():
    entry_id = seed()
    nxt("a@x")
    late = T0 + 8 * DAY  # Reservierung von a ist abgelaufen, b und m bekommen den Eintrag
    nxt("b@x", now=late)
    nxt("m@x", now=late)
    full("m@x", entry_id, now=late)
    full("b@x", entry_id, now=late)
    # a hat noch eine offene Reservierung, zwei andere sind fertig: Rang = 409, Feedback = ok
    assert full("a@x", entry_id, now=late) == "conflict"
    assert fb(entry_id, "a@x", 1, "trotzdem") == "ok"
    assert fb(entry_id, "m@x", 2, "nach fertig") == "ok"
    assert not question_log._complete(raw(entry_id)["reviews"]["a@x"])


def test_next_mine_branch_returns_feedback_for_own_incomplete_review():
    entry_id = seed()
    nxt("a@x")
    fb(entry_id, "a@x", 2, "zwei")
    seed("andere")
    assert nxt("a@x")["entry_id"] == entry_id
    assert nxt("a@x")["feedback"] == {"2": "zwei"}


def test_feedback_http_happy_path_and_blindness(http):
    reviewer(http)
    entry_id = seed()
    http.post("/api/answer-review/next")
    r = fb_put(http, entry_id, 2, "Text 😀")
    assert r.status_code == 200 and r.json() == {"ok": True}
    body = http.post("/api/answer-review/next").json()
    assert body["feedback"] == {"2": "Text 😀"}
    assert "order" not in json.dumps(body)
    assert set(body) == {"entry_id", "text", "title", "turns", "ranks", "bad", "feedback"}


def test_feedback_hidden_from_second_reviewer_and_question_log(http):
    entry_id = seed()
    nxt("a@x")
    fb(entry_id, "a@x", 1, "GEHEIM-FEEDBACK")
    reviewer(http)
    body = http.post("/api/answer-review/next").json()
    assert body["feedback"] == {}
    admin(http, "adm@test.local")
    for resp in (http.get("/api/question-log").json(), http.get(f"/api/question-log/{entry_id}").json()):
        assert "GEHEIM-FEEDBACK" not in json.dumps(resp)


def test_feedback_http_limits(http):
    reviewer(http)
    entry_id = seed()
    http.post("/api/answer-review/next")
    assert fb_put(http, entry_id, 1, "😀" * 2000).status_code == 200
    assert fb_put(http, entry_id, 1, "a" * 2001).status_code == 422
    assert fb_put(http, entry_id, 1, "😀" * 2001).status_code == 422
    assert fb_put(http, entry_id, 4, "x").status_code == 422
    assert fb_put(http, entry_id, 0, "x").status_code == 422
    assert fb_put(http, entry_id, True, "x").status_code == 422
    url = f"/api/answer-review/{entry_id}/feedback"
    assert http.put(url, json={"slot": 1, "text": "x", "extra": 1}).status_code == 422
    assert http.put(url, json={"slot": 1}).status_code == 422
    assert fb_put(http, entry_id, 1, "").status_code == 200


def test_feedback_lone_surrogate_is_422_not_500(http):
    # Ein einzelnes Surrogat im JSON liess die 422-Antwort an der Kodierung scheitern (500).
    reviewer(http)
    entry_id = seed()
    http.post("/api/answer-review/next")
    r = http.put(f"/api/answer-review/{entry_id}/feedback", content=b'{"slot": 1, "text": "\\ud83d"}', headers={"Content-Type": "application/json"})
    assert r.status_code == 422


def test_feedback_http_access_switch_and_errors(http, monkeypatch):
    assert fb_put(http, "x", 1, "t").status_code == 403
    as_user(http, "q@test.local", users.QUELLEN_PFLEGER)
    assert fb_put(http, "x", 1, "t").status_code == 403
    reviewer(http)
    entry_id = seed()
    assert fb_put(http, entry_id, 1, "t").status_code == 404  # keine eigene Reservierung
    http.post("/api/answer-review/next")
    monkeypatch.setenv("ANSWER_VARIANTS_ENABLED", "")
    assert fb_put(http, entry_id, 1, "t").status_code == 409
    monkeypatch.setenv("ANSWER_VARIANTS_ENABLED", "true")
    question_log.QUESTION_LOG_FILE.write_bytes(b"[{kaputt")
    assert fb_put(http, entry_id, 1, "t").status_code == 503


def test_feedback_has_own_rate_limit_of_120_per_minute(http):
    reviewer(http)
    entry_id = seed()
    http.post("/api/answer-review/next")
    codes = [fb_put(http, entry_id, 1, "t").status_code for _ in range(120)]
    assert set(codes) == {200}
    assert fb_put(http, entry_id, 1, "t").status_code == 429
    assert http.post("/api/answer-review/next").status_code == 200  # next/skip bleiben frei
    assert http.post(f"/api/answer-review/{entry_id}/skip").status_code == 200


def test_next_and_skip_limit_does_not_block_feedback(http):
    reviewer(http)
    entry_id = seed()
    for _ in range(60):
        http.post("/api/answer-review/next")
    assert http.post("/api/answer-review/next").status_code == 429
    assert fb_put(http, entry_id, 1, "t").status_code == 200


def test_old_data_without_feedback_field_loads():
    entry_id = seed()
    nxt("a@x")
    review = raw(entry_id)["reviews"]["a@x"]
    assert "feedback" not in review
    assert nxt("a@x")["feedback"] == {}
