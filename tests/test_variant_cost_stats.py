"""Idee c17c5b0f: Auswertung Kosten x blinde Bewertung je Antwort-Variante (question_log.variant_cost_stats)."""
import threading
from datetime import datetime, timedelta, timezone

import pytest

from app import question_log, usage, users

MONTH = datetime.now(timezone.utc).strftime("%Y-%m")


@pytest.fixture(autouse=True)
def _isolate(tmp_path, monkeypatch):
    monkeypatch.setattr(question_log, "QUESTION_LOG_FILE", tmp_path / "question_log.json")
    monkeypatch.setattr(users, "USERS_FILE", tmp_path / "users.json")
    monkeypatch.setattr(usage, "USAGE_FILE", tmp_path / "usage_log.json")
    monkeypatch.setattr(usage, "FX_FILE", tmp_path / "fx.json")
    monkeypatch.setattr(usage, "_fetch_ecb_rate", lambda: (0.9, "2026-09-23"))


def m(eur=None, status="ok", **kw):
    meta = {"status": status, "model": "claude-sonnet-5-5", "cost_eur": eur,
            "cost_usd": None if eur is None else eur / 0.9, "seconds": 10.0, "incomplete": False,
            "input_tokens": 1000, "output_tokens": 500, "web_search_requests": 2,
            "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0}
    meta.update(kw)
    return meta


def seed(costs, reviews=(), ts=None):
    """costs: {"a": 0.1, ...} oder {"a": meta-Dict}. reviews: (order, ranks, bad) mit Rängen je Slot."""
    entry_id = question_log.log_question("Frage")
    question_log.set_variants(
        entry_id, {k: f"Text {k}" for k in "abc"},
        meta={k: v if isinstance(v, dict) else m(v) for k, v in costs.items()},
    )
    entries = question_log._load()
    entry = next(e for e in entries if e["id"] == entry_id)
    if ts:
        entry["timestamp"] = ts
    entry["reviews"] = {
        f"p{i}@test.local": {"order": list(order), "ranks": {str(s): r for s, r in ranks.items()},
                             "bad": list(bad), "updated_at": "2026-01-01T00:00:00+00:00"}
        for i, (order, ranks, bad) in enumerate(reviews)
    }
    question_log._save(entries)
    return entry_id


def stats(month=MONTH):
    return question_log.variant_cost_stats(month)["variants"]


def test_cost_sums_and_averages_per_variant():
    seed({"a": 0.1, "b": 0.2, "c": 0.4})
    seed({"a": 0.3, "b": 0.4, "c": 0.6})
    b = stats()["b"]
    assert b["n_cost"] == 2 and b["cost_eur_sum"] == pytest.approx(0.6) and b["avg_eur"] == pytest.approx(0.3)
    assert (b["avg_searches"], b["avg_seconds"]) == (2, 10)
    assert "cost_usd_sum" not in b and "avg_usd" not in b and "statuses" not in b


def test_unknown_cost_is_counted_as_unknown_not_as_zero():
    seed({"b": 0.2})
    seed({"b": m(None)})
    b = stats()["b"]
    assert b["unknown"] == 1 and b["n_cost"] == 1
    assert b["cost_eur_sum"] == pytest.approx(0.2) and b["avg_eur"] == pytest.approx(0.2)


def test_incomplete_is_counted_separately():
    seed({"c": m(0.5, incomplete=True)})
    seed({"c": 0.3})
    assert stats()["c"]["incomplete"] == 1


def test_mixed_statuses_sum_by_hand_and_not_ok_is_counted_separately():
    seed({"b": 0.2})                              # ok
    seed({"b": m(0.1, status="timeout")})
    seed({"b": m(0.05, status="max_tokens")})
    seed({"b": m(0.02, status="no_topic")})
    seed({"b": m(0.03, status="error")})
    seed({"b": m(None, status="refusal")})        # nicht ok, Kosten unbekannt: weder Summe noch Zähler
    b = stats()["b"]
    assert b["n_cost"] == 1 and b["avg_eur"] == pytest.approx(0.2) and b["unknown"] == 0
    assert b["cost_eur_sum"] == pytest.approx(0.4)  # 0,2 + 0,1 + 0,05 + 0,02 + 0,03
    assert b["not_ok_with_cost"] == 4


def test_skipped_and_waiting_have_no_cost():
    seed({"b": {"status": "skipped_budget"}})
    seed({"b": {"status": "skipped_busy"}})
    seed({"b": {"status": "waiting", "queued": datetime.now(timezone.utc).isoformat()}})
    b = stats()["b"]
    assert b["n_cost"] == 0 and b["unknown"] == 0 and b["not_ok_with_cost"] == 0
    assert b["cost_eur_sum"] == 0 and b["avg_eur"] is None


def test_old_running_is_read_as_aborted():
    old = (datetime.now(timezone.utc) - timedelta(days=2)).isoformat()
    seed({"b": {"status": "running", "started": old}})
    assert [r["meta"]["status"] for r in question_log.variant_rows(MONTH)] == ["aborted"]


def test_cost_per_win_ignores_non_ok_runs():
    seed({"a": 0.1, "b": m(0.9, status="max_tokens"), "c": 0.4}, [("bac", {1: 1, 2: 2, 3: 3}, [])])
    assert stats()["b"]["cost_per_win_eur"] is None and stats()["b"]["win_share"] == 1


def test_token_averages_only_from_five_questions_on():
    for _ in range(4):
        seed({"b": 0.2})
    b = stats()["b"]
    assert b["n_cost"] == 4 and b["avg_input_tokens"] is None and b["avg_output_tokens"] is None
    seed({"b": 0.2})
    b = stats()["b"]
    assert b["n_cost"] == 5 and b["avg_input_tokens"] == 1000 and b["avg_output_tokens"] == 500


def test_variant_without_review_has_no_rank_and_no_crash():
    seed({"a": 0.1, "b": 0.2, "c": 0.4})
    for v in "abc":
        s = stats()[v]
        assert s["n_reviews"] == 0 and s["avg_rank"] is None and s["win_share"] is None
        assert s["bad_share"] is None and s["cost_per_win_eur"] is None


def test_zero_wins_gives_cost_per_win_none():
    seed({"a": 0.1, "b": 0.2, "c": 0.4}, [("abc", {1: 1, 2: 2, 3: 3}, [])])
    assert stats()["b"]["cost_per_win_eur"] is None and stats()["b"]["n_reviews"] == 1
    assert stats()["a"]["cost_per_win_eur"] == pytest.approx(0.1)


def test_trash_counts_as_rank_three_in_average_and_in_trash_share():
    # Slot 1 = b (Rang 1), Slot 2 = a (Rang 2), Slot 3 = c im Mülleimer.
    seed({"a": 0.1, "b": 0.2, "c": 0.4}, [("bac", {1: 1, 2: 2}, [3])])
    seed({"a": 0.1, "b": 0.2, "c": 0.4}, [("cab", {1: 1, 2: 2, 3: 3}, [])])  # c Rang 1
    c = stats()["c"]
    assert c["n_reviews"] == 2 and c["avg_rank"] == pytest.approx(2.0)  # (3 + 1) / 2
    assert c["bad_share"] == pytest.approx(0.5) and c["win_share"] == pytest.approx(0.5)


def test_cost_per_win_by_hand_with_two_reviews_per_question():
    # Frage 1: a 0,1 / b 0,2 / c 0,4. Frage 2: a 0,3 / b 0,2 / c 0,6.
    # F1 R1: abc -> a=1,b=2,c=3. F1 R2: bac -> b=1,a=2,c=3.
    # F2 R1: cba -> c=1,b=2,a=3. F2 R2: acb -> a=2,c=1,b=3.
    seed({"a": 0.1, "b": 0.2, "c": 0.4}, [("abc", {1: 1, 2: 2, 3: 3}, []), ("bac", {1: 1, 2: 2, 3: 3}, [])])
    seed({"a": 0.3, "b": 0.2, "c": 0.6}, [("cba", {1: 1, 2: 2, 3: 3}, []), ("acb", {1: 2, 2: 1, 3: 3}, [])])
    s = stats()
    assert [s[v]["avg_rank"] for v in "abc"] == [pytest.approx(2.0)] * 3
    assert [s[v]["win_share"] for v in "abc"] == [pytest.approx(0.25), pytest.approx(0.25), pytest.approx(0.5)]
    # Kosten je Bewertung: a 4 x (0,1/0,1/0,3/0,3) = 0,8 / 1 Sieg; b 4 x 0,2 = 0,8 / 1; c 2 x 0,4 + 2 x 0,6 = 2,0 / 2.
    assert s["a"]["cost_per_win_eur"] == pytest.approx(0.8)
    assert s["b"]["cost_per_win_eur"] == pytest.approx(0.8)
    assert s["c"]["cost_per_win_eur"] == pytest.approx(1.0)


def test_incomplete_and_skipped_reviews_do_not_count():
    seed({"a": 0.1, "b": 0.2, "c": 0.4}, [
        ("abc", {1: 1}, []),          # Rang 2 und 3 fehlen: unvollständig
        ("bca", {}, []),              # nur reserviert
        ("", {}, []),                 # zurückgestellt (ohne Reihenfolge)
        ("abc", {1: 1, 2: 2, 3: 3}, []),
    ])
    assert stats()["a"]["n_reviews"] == 1


def test_old_entries_without_variant_meta_or_variants_are_skipped():
    question_log.log_question("Altdaten ohne alles")
    old = question_log.log_question("Altdaten nur Texte")
    question_log.set_variants(old, {k: "Text" for k in "abc"})
    seed({"a": 0.1})
    s = stats()
    assert s["a"]["n_cost"] == 1 and s["b"]["n_cost"] == 0


def test_only_the_requested_month_counts():
    seed({"a": 0.1}, ts="2020-01-15T10:00:00+00:00")
    seed({"a": 0.2})
    assert stats()["a"]["n_cost"] == 1
    assert question_log.variant_cost_stats("2020-01")["variants"]["a"]["cost_eur_sum"] == pytest.approx(0.1)


def test_test_channels_in_usage_log_never_flow_in():
    seed({"b": 0.2})
    for channel in ("varianten_a", "varianten_b", "varianten_c"):
        usage.record({"model": "claude-sonnet-5-5", "input_tokens": 9999, "output_tokens": 9999,
                      "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0, "web_search_requests": 0},
                     channel=channel, web_search=True)
    b = stats()["b"]
    assert b["n_cost"] == 1 and b["cost_eur_sum"] == pytest.approx(0.2)


def test_set_variants_and_save_review_in_parallel_keep_both_changes():
    entry_id = seed({"a": 0.1, "b": {"status": "running"}, "c": 0.4})
    question_log.set_answer(entry_id, "x")
    entries = question_log._load()
    entry = next(e for e in entries if e["id"] == entry_id)
    entry["reviews"] = {"p@test.local": {"order": list("abc"), "ranks": {}, "bad": [], "updated_at": "2026-01-01T00:00:00+00:00"}}
    question_log._save(entries)
    go = threading.Barrier(2)

    def write_meta():
        go.wait()
        question_log.set_variants(entry_id, {}, meta={"b": m(0.2)})

    def write_review():
        go.wait()
        assert question_log.save_review(entry_id, "p@test.local", {1: 1, 2: 2, 3: 3}, set()) == "ok"

    threads = [threading.Thread(target=f) for f in (write_meta, write_review)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    e = question_log.get_entry(entry_id)
    assert e["variant_meta"]["b"]["cost_eur"] == 0.2 and e["reviews"]["p@test.local"]["ranks"] == {"1": 1, "2": 2, "3": 3}


def test_cost_per_win_sums_all_rounds_of_the_conversation():
    first = seed({"a": 0.1, "b": 0.2, "c": 0.4}, [("abc", {1: 1, 2: 2, 3: 3}, []), ("cab", {1: 1, 2: 2, 3: 3}, [])])
    follow = question_log.log_question("Folgefrage", first=False)
    question_log.set_variants(follow, {k: f"Text {k}" for k in "abc"}, meta={"a": m(0.3), "b": m(0.5), "c": m(None)})
    entries = question_log._load()
    for e in entries:
        if e["id"] in (first, follow):
            e["conversation_id"] = "k"
    question_log._save(entries)
    s = stats()
    assert s["a"]["cost_per_win_eur"] == pytest.approx(0.8)  # (0,1 + 0,3) x 2 Bewertungen / 1 Sieg
    assert s["a"]["n_reviews"] == 2  # die Folgefrage bringt keine eigene Bewertung
    assert s["c"]["win_share"] == 0.5 and s["c"]["cost_per_win_eur"] is None  # Sieg, aber Kosten einer Runde unbekannt
