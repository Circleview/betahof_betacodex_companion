"""Idee 9d6a8257: Admin-Auswertung (Paket P1, Backend)."""

import itertools
import json
import math

import pytest
from fastapi.testclient import TestClient

from app import auth, evaluation, question_log, users
from app import main as main_module


def rev(order, ranks, bad=()):
    return {"order": order, "ranks": {str(k): v for k, v in ranks.items()}, "bad": list(bad), "updated_at": "x"}


_ids = itertools.count()


def entry(rating=None, variant="A", reviews=None, **extra):
    e = {"id": f"SECRET-ID-{next(_ids)}", "text": "Geheimer Fragetext", "event_types": ["first_question"], **extra}
    if rating is not None:
        e["rating"] = rating
    if variant is not None:
        e["variant"] = variant
    if reviews:
        e["reviews"] = reviews
    return e


def test_empty_log():
    out = evaluation.aggregate([])
    assert set(out) == {"a", "b", "c"}
    for v in out.values():
        assert v["bubbles"] == [] and v["n"] == 0 and v["r"] is None
        assert v["mu"] is None and v["mr"] is None
        assert v["usefulness"]["n"] == 0 and v["usefulness"]["mean"] is None
        assert v["rank"]["n"] == 0 and v["rank"]["sd"] is None


def test_single_expert_rank_integer():
    # Slot 1 = Variante c, Slot 2 = a, Slot 3 = b
    e = entry(reviews={"x@example.org": rev("cab", {1: 1, 2: 2, 3: 3})})
    out = evaluation.aggregate([e])
    assert out["c"]["rank"]["mean"] == 1
    assert out["a"]["rank"]["mean"] == 2
    assert out["b"]["rank"]["mean"] == 3


def test_two_experts_average_half_steps():
    e = entry(
        reviews={
            "x@example.org": rev("abc", {1: 1, 2: 2, 3: 3}),
            "y@example.org": rev("abc", {1: 2, 2: 1, 3: 3}),
        }
    )
    out = evaluation.aggregate([e])
    assert out["a"]["rank"]["mean"] == 1.5
    assert out["b"]["rank"]["mean"] == 1.5
    assert out["c"]["rank"]["mean"] == 3


def test_trash_slot_is_rank_4():
    e = entry(reviews={"x@example.org": rev("abc", {1: 1, 2: 2}, bad=[3])})
    out = evaluation.aggregate([e])
    assert out["c"]["rank"]["mean"] == 4
    assert out["a"]["rank"]["mean"] == 1 and out["b"]["rank"]["mean"] == 2
    e2 = entry(
        reviews={
            "x@example.org": rev("abc", {1: 1, 2: 2}, bad=[3]),
            "y@example.org": rev("abc", {2: 1, 3: 2}, bad=[1]),
        }
    )
    assert evaluation.aggregate([e2])["a"]["rank"]["mean"] == 2.5


def test_incomplete_reviews_do_not_count():
    reservation = {"order": list("abc"), "ranks": {"1": 1}, "bad": [], "updated_at": "x"}
    skipped = {"skips": 1, "skipped_at": "x"}
    e = entry(reviews={"x@example.org": reservation, "y@example.org": skipped})
    out = evaluation.aggregate([e])
    assert all(v["rank"]["n"] == 0 for v in out.values())


def test_rating_without_review_and_review_without_rating_make_no_bubble():
    only_rating = entry(rating=4)
    only_review = entry(variant=None, reviews={"x@example.org": rev("abc", {1: 1, 2: 2, 3: 3})})
    out = evaluation.aggregate([only_rating, only_review])
    assert out["a"]["usefulness"]["n"] == 1 and out["a"]["usefulness"]["mean"] == 4
    assert out["a"]["rank"]["n"] == 1
    assert out["a"]["bubbles"] == [] and out["a"]["n"] == 0


def test_rating_belongs_to_variant_a_only():
    e = entry(rating=5, reviews={"x@example.org": rev("abc", {1: 1, 2: 2, 3: 3})})
    out = evaluation.aggregate([e])
    assert out["a"]["bubbles"] == [{"u": 5, "rank": 1, "count": 1}]
    for k in "bc":
        assert out[k]["bubbles"] == [] and out[k]["rank"]["n"] == 1
        assert out[k]["usefulness"]["n"] == 0


def test_rating_without_variant_or_foreign_variant_ignored():
    r = {"x@example.org": rev("abc", {1: 1, 2: 2, 3: 3})}
    out = evaluation.aggregate([entry(rating=3, variant=None, reviews=r), entry(rating=3, variant="<img src=x>", reviews=r)])
    assert all(v["usefulness"]["n"] == 0 for v in out.values())
    assert "<img" not in json.dumps(out)


def test_equal_points_merge_to_one_bubble():
    r = {"x@example.org": rev("abc", {1: 1, 2: 2, 3: 3})}
    out = evaluation.aggregate([entry(rating=4, reviews=r), entry(rating=4, reviews=r)])
    assert out["a"]["bubbles"] == [{"u": 4, "rank": 1, "count": 2}]
    assert out["a"]["n"] == 2


def rated(rating, rank):
    # Slot 1 = a mit gewünschtem Rang (bad-frei: Rang 1..3 über Slots)
    ranks = {1: rank, 2: 1 if rank != 1 else 2, 3: 3 if rank != 3 else 2}
    return entry(rating=rating, reviews={"x@example.org": rev("abc", ranks)})


def test_r_sign_and_minimum_n():
    # nützlicher (hohe Note) bei besserem (kleinerem) Rang -> r > 0
    out = evaluation.aggregate([rated(5, 1), rated(3, 2), rated(1, 3)])
    assert out["a"]["n"] == 3
    assert out["a"]["r"] == pytest.approx(1.0)
    assert out["a"]["mu"] == 3 and out["a"]["mr"] == 2
    # n = 2 -> r null
    assert evaluation.aggregate([rated(5, 1), rated(1, 3)])["a"]["r"] is None
    # Varianz 0 -> null
    assert evaluation.aggregate([rated(5, 1), rated(4, 1), rated(3, 1)])["a"]["r"] is None
    assert evaluation.aggregate([rated(2, 1), rated(2, 2), rated(2, 3)])["a"]["r"] is None


def test_r_zero_is_positive_zero():
    r = evaluation.aggregate([rated(1, 1), rated(2, 2), rated(3, 1)])["a"]["r"]
    assert r == 0 and math.copysign(1, r) == 1


def test_mean_and_sd_over_all_values():
    out = evaluation.aggregate([entry(rating=2), entry(rating=4), entry(rating=3, event_types=["follow_up"])])
    u = out["a"]["usefulness"]
    assert u["n"] == 3 and u["mean"] == 3 and u["sd"] == pytest.approx((2 / 3) ** 0.5)


def test_usefulness_bars_count_conversations_in_half_steps():
    values = [entry(rating=4), entry(rating=2), entry(rating=4), entry(), *_conv(None, [5, 3, 3])]  # Ø 3,67 -> 3,5
    out = evaluation.aggregate(values)
    assert out["a"]["usefulness_bars"] == [{"u": 2, "count": 1}, {"u": 3.5, "count": 1}, {"u": 4, "count": 2}]
    assert sum(b["count"] for b in out["a"]["usefulness_bars"]) == out["a"]["usefulness"]["n"]
    assert out["b"]["usefulness_bars"] == []
    assert [b["u"] for b in evaluation._bars([1.25, 4.75, 3.25])] == [1.5, 3.5, 5]  # Mitte immer aufwärts


def test_rank_bars_include_trash_and_half_ranks():
    two = {"x@example.org": rev("abc", {1: 1, 2: 2, 3: 3}), "y@example.org": rev("abc", {1: 2, 2: 1, 3: 3})}
    out = evaluation.aggregate([rated(4, 1), entry(reviews=two), entry(reviews={"x@example.org": rev("abc", {1: 1, 2: 2}, bad=[3])})])
    assert out["a"]["rank_bars"] == [{"u": 1, "count": 2}, {"u": 1.5, "count": 1}]
    assert {"u": 4, "count": 1} in out["c"]["rank_bars"]
    for k in "abc":
        assert sum(b["count"] for b in out[k]["rank_bars"]) == out[k]["rank"]["n"]


def test_response_has_no_personal_data():
    e = entry(rating=4, reviews={"secret@example.org": rev("abc", {1: 1, 2: 2, 3: 3})})
    text = json.dumps(evaluation.aggregate([e]))
    for needle in ("secret@example.org", "Geheimer Fragetext", "SECRET-ID"):
        assert needle not in text


# --- HTTP ---


@pytest.fixture(autouse=True)
def _isolate(tmp_path, monkeypatch):
    monkeypatch.setattr(question_log, "QUESTION_LOG_FILE", tmp_path / "question_log.json")
    monkeypatch.setattr(users, "USERS_FILE", tmp_path / "users.json")
    monkeypatch.setenv("ANSWER_VARIANTS_ENABLED", "true")


@pytest.fixture
def http():
    return TestClient(main_module.app)


def login(http, email, role):
    users.invite_user(email, role, invited_by="test")
    http.cookies.set(auth.SESSION_COOKIE_NAME, auth.create_session_token(email))


def test_http_roles(http):
    assert http.get("/api/evaluation").status_code == 403
    login(http, "p@example.org", users.QUELLEN_PFLEGER)
    assert http.get("/api/evaluation").status_code == 403


def test_http_admin_ok_only_variants(http, monkeypatch):
    login(http, "admin@example.org", users.SYSTEM_ADMIN)
    body = http.get("/api/evaluation").json()
    assert set(body) == {"variants", "prompt_versions"}
    assert set(body["variants"]) == {"a", "b", "c"}


def test_http_switch_off_409_without_data(http, monkeypatch):
    question_log.log_question("Geheimer Fragetext")
    monkeypatch.setenv("ANSWER_VARIANTS_ENABLED", "")
    # Rolle zuerst: Gast bleibt 403
    assert http.get("/api/evaluation").status_code == 403
    login(http, "p@example.org", users.QUELLEN_PFLEGER)
    assert http.get("/api/evaluation").status_code == 403
    login(http, "admin@example.org", users.SYSTEM_ADMIN)
    r = http.get("/api/evaluation")
    assert r.status_code == 409
    assert "variants" not in r.text and "Geheimer" not in r.text
    assert r.json()["detail"] == "Das Antwort-Experiment ist nicht aktiv (ANSWER_VARIANTS_ENABLED)."
    en = http.get("/api/evaluation", headers={"X-Lang": "en"})
    assert en.status_code == 409 and en.json()["detail"] == "The answer experiment is not active (ANSWER_VARIANTS_ENABLED)."


# --- Idee 6293338a: Fallback-Einträge zählen nicht bei A ---

R3 = {"x@example.org": rev("abc", {1: 1, 2: 2, 3: 3})}


def test_rating_counts_for_the_served_letter():
    out = evaluation.aggregate([entry(rating=4, variant="B", reviews=R3)])
    assert out["b"]["usefulness"]["n"] == 1 and out["a"]["usefulness"]["n"] == 0
    assert out["b"]["bubbles"] == [{"u": 4, "rank": 2, "count": 1}]


@pytest.mark.parametrize("fallback_from", ["b", "c"])
def test_a_entry_after_a_b_or_c_fallback_is_not_counted_for_a(fallback_from):
    meta = {fallback_from: {"status": "error", "fallback_from": fallback_from}}
    out = evaluation.aggregate([entry(rating=5, variant="A", reviews=R3, variant_meta=meta)])
    assert out["a"]["usefulness"]["n"] == 0 and out["a"]["bubbles"] == []
    assert out["a"]["rank"]["n"] == 1  # Experten-Rang bleibt


def test_a_entry_without_fallback_still_counts_for_a():
    meta = {"a": {"status": "ok"}, "b": {"status": "waiting"}}
    out = evaluation.aggregate([entry(rating=5, variant="A", variant_meta=meta)])
    assert out["a"]["usefulness"]["n"] == 1


def test_one_point_per_conversation_with_mean_user_rating_of_all_turns():
    first = entry(rating=5, conversation_id="k", timestamp="1",
                  reviews={"x@example.org": rev("abc", {1: 1, 2: 2, 3: 3})})
    follow = entry(rating=2, variant="A", conversation_id="k", timestamp="2", event_types=["follow_up"])
    unrated = entry(variant="A", conversation_id="k", timestamp="3", event_types=["follow_up"])
    out = evaluation.aggregate([unrated, follow, first])
    assert out["a"]["bubbles"] == [{"u": 3.5, "rank": 1, "count": 1}]
    assert out["a"]["usefulness"]["n"] == 1 and out["a"]["rank"]["n"] == 1


# --- Idee 9f755652: Filter nach Version der Anweisung ---

def _logged(prompts, rating=4, variant="A"):
    e = question_log.log_question("Frage")
    question_log.set_answer(e, "Antwort", served=variant.lower(), prompts=prompts)
    question_log.set_rating(e, rating)


def _usefulness_n(body, key="a"):
    return body["variants"][key]["usefulness"]["n"]


def test_filter_keeps_only_matching_entries_and_drops_entries_without_prompts(http):
    login(http, "admin@example.org", users.SYSTEM_ADMIN)
    _logged({"a": 1})
    _logged({"a": 2})
    _logged({"a": 2})
    _logged(None)  # Altdaten
    assert _usefulness_n(http.get("/api/evaluation").json()) == 4
    assert _usefulness_n(http.get("/api/evaluation?a=2").json()) == 2
    assert _usefulness_n(http.get("/api/evaluation?a=1").json()) == 1


def test_filter_repo_matches_none_and_prompt_versions_are_listed(http):
    login(http, "admin@example.org", users.SYSTEM_ADMIN)
    _logged({"a": None})
    _logged({"a": 3})
    body = http.get("/api/evaluation?a=repo").json()
    assert _usefulness_n(body) == 1
    assert {o["value"] for o in body["prompt_versions"]["a"]} == {"repo", 3}
    assert body["prompt_versions"]["b"] == []


def test_filter_rejects_garbage(http):
    login(http, "admin@example.org", users.SYSTEM_ADMIN)
    assert http.get("/api/evaluation?a=../x").status_code == 422


# --- Idee 31a81645: Note je Konversation ---

R3_RANKS = {"x@example.org": rev("abc", {1: 1, 2: 2, 3: 3})}


def _conv(conv_note, round_notes, variant="A", first_extra=None, **later_extra):
    """Konversation 'k' mit je einer Runde je Eintrag in round_notes; Note am ersten Eintrag."""
    out = []
    for i, note in enumerate(round_notes):
        extra = {"conversation_id": "k", "timestamp": str(i), "event_types": ["first_question" if i == 0 else "follow_up"]}
        if i == 0:
            extra.update(first_extra or {})
            if conv_note is not None:
                extra["conversation_rating"] = conv_note
            extra["reviews"] = R3_RANKS
        else:
            extra.update(later_extra)
        out.append(entry(rating=note, variant=variant, **extra))
    return out


def test_conversation_rating_beats_round_ratings():
    out = evaluation.aggregate(_conv(5, [1, 2]))
    assert out["a"]["usefulness"] == {"n": 1, "mean": 5, "sd": 0.0}
    assert out["a"]["bubbles"] == [{"u": 5, "rank": 1, "count": 1}]


def test_conversation_rating_alone_counts():
    out = evaluation.aggregate(_conv(4, [None, None]))
    assert out["a"]["usefulness"]["n"] == 1 and out["a"]["usefulness"]["mean"] == 4


@pytest.mark.parametrize("where", ["first", "later"])
def test_conversation_rating_counts_despite_fallback_for_the_assigned_variant(where):
    # Zugeteilt war B; A sprang ein. Note zählt für B, nie für A.
    fb = {"variant_meta": {"b": {"fallback_from": "b"}}}
    entries = _conv(5, [None, None, None], first_extra=fb if where == "first" else None, **(fb if where == "later" else {}))
    out = evaluation.aggregate(entries)
    assert out["b"]["usefulness"]["n"] == 1 and out["b"]["usefulness"]["mean"] == 5
    assert out["a"]["usefulness"]["n"] == 0


def _fallback_conversation():
    """Zugeteilt B: Runde 1 fiel auf A zurück (variant "A", fallback_from "b"), Runden 2-3 liefen als B."""
    fb = {"variant_meta": {"b": {"fallback_from": "b", "status": "skipped_budget"}}, "prompts": {"a": 1, "b": 1}}
    entries = _conv(5, [None, None, None], first_extra=fb)
    for e in entries[1:]:
        e["variant"] = "B"
        e["prompts"] = {"a": 1, "b": 2}
    return entries


def test_conversation_rating_after_first_round_fallback_counts_for_assigned_variant():
    out = evaluation.aggregate(_fallback_conversation())
    assert out["b"]["usefulness"]["n"] == 1 and out["a"]["usefulness"]["n"] == 0


def test_conversation_rating_after_first_round_fallback_does_not_depend_on_filter():
    all_entries = _fallback_conversation()
    kept = [e for e in all_entries if e["prompts"]["b"] == 2]  # Runde 1 fällt heraus
    out = evaluation.aggregate(kept, all_entries)
    assert out["b"]["usefulness"]["n"] == 1 and out["b"]["usefulness"]["mean"] == 5
    assert out["a"]["usefulness"]["n"] == 0


def test_without_conversation_rating_fallback_rule_still_applies():
    fb = {"variant_meta": {"b": {"fallback_from": "b"}}}
    out = evaluation.aggregate(_conv(None, [5, 3], **fb))
    assert out["a"]["usefulness"]["mean"] == 5  # Runde 2 (Fallback) zählt nicht


def test_conversation_rating_counts_for_served_variant():
    out = evaluation.aggregate(_conv(2, [None], variant="B"))
    assert out["b"]["usefulness"]["n"] == 1 and out["a"]["usefulness"]["n"] == 0


def test_conversation_rating_survives_filtered_out_first_round():
    all_entries = _conv(5, [None, None])
    kept = all_entries[1:]  # Runde 1 fiel durch den Versionsfilter
    assert evaluation.aggregate(kept)["a"]["usefulness"]["n"] == 0
    out = evaluation.aggregate(kept, all_entries)
    assert out["a"]["usefulness"]["n"] == 1 and out["a"]["usefulness"]["mean"] == 5


def test_http_filter_keeps_conversation_rating_of_dropped_first_round(http):
    login(http, "admin@example.org", users.SYSTEM_ADMIN)
    first = question_log.log_question("F1", conversation_id="k" * 32, variant="A")
    question_log.set_answer(first, "A1", served="a", prompts={"a": 1})
    second = question_log.log_question("F2", conversation_id="k" * 32, first=False, variant="A")
    question_log.set_answer(second, "A2", served="a", prompts={"a": 2})
    question_log.set_conversation_rating(second, 5)
    assert _usefulness_n(http.get("/api/evaluation?a=2").json()) == 1
    assert _usefulness_n(http.get("/api/evaluation?a=1").json()) == 1
