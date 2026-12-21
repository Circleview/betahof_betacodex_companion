"""Idee bcf23cb8: Rollout der Antwort-Varianten B/C im Hintergrund ins Fragen-Log.
Modellaufrufe sind ersetzt (_run_b/_run_c); kein Netz."""
import threading
import time
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app import main as main_module  # zuerst: sonst zirkulärer Import über routes_ask
from app import auth, jsonstore, llm, question_log, ratelimit, routes_varianten, usage, users
from app import varianten_rollout as rollout

HIST = [{"question": "Was ist Holakratie?", "answer": "Eine Organisationsform."}]
NOW = datetime(2026, 3, 15, 12, 0, tzinfo=timezone.utc)


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(question_log, "QUESTION_LOG_FILE", tmp_path / "question_log.json")
    monkeypatch.setattr(usage, "USAGE_FILE", tmp_path / "usage_log.json")
    monkeypatch.setattr(users, "USERS_FILE", tmp_path / "users.json")
    monkeypatch.setattr(usage, "FX_FILE", tmp_path / "fx.json")
    monkeypatch.setattr(usage, "_fetch_ecb_rate", lambda: (0.9, "2026-09-23"))
    monkeypatch.setenv("ANSWER_VARIANTS_ENABLED", "true")
    for name in ("VARIANTEN_EUR_TAG", "VARIANTEN_EUR_MONAT", "VARIANTEN_MAX_PARALLEL", "TURNSTILE_SECRET_KEY"):
        monkeypatch.delenv(name, raising=False)
    state = SimpleNamespace(
        calls=[], gate=None, gate_c=None, active=0, peak=0, raise_b=None, raise_c=None, c_offer=False, c_status="ok",
        c_text="Text C", lock=threading.Lock(), b_clock=None,
    )

    def run_b(question, lang, email, history=(), web_pics=True, **kw):
        state.b_kw = kw
        with state.lock:
            state.calls.append(("b", question, lang, email, list(history), web_pics))
            state.active += 1
            state.peak = max(state.peak, state.active)
        try:
            if state.gate:
                state.gate.wait(10)
            if state.raise_b:
                raise state.raise_b
            return routes_varianten._result("b", "claude-sonnet-5-5", routes_varianten._now(), answer="Text B", cost_eur=0.2)
        finally:
            with state.lock:
                state.active -= 1

    def run_a(question, lang, email, history=()):
        with state.lock:
            state.calls.append(("a", question, lang, email, list(history)))
        return routes_varianten._result("a", llm.MODEL_NAME, routes_varianten._now(), answer="Text A", cost_eur=0.01)

    def run_c(question, lang, email, offen, history=(), web_pics=True):
        with state.lock:
            state.calls.append(("c", question, lang, email, list(history), web_pics, offen))
        if state.gate_c:
            state.gate_c.wait(10)
        if state.raise_c:
            raise state.raise_c
        return routes_varianten._result(
            "c", "claude-opus-5-5", routes_varianten._now(), answer=state.c_text, cost_eur=0.3,
            offer=state.c_offer, status=state.c_status,
        )

    monkeypatch.setattr(routes_varianten, "_run_b", run_b)
    monkeypatch.setattr(routes_varianten, "_run_c", run_c)
    monkeypatch.setattr(routes_varianten, "_run_a", run_a)
    rollout.STOP.clear()
    yield state
    if state.gate:
        state.gate.set()
    if state.gate_c:
        state.gate_c.set()
    idle()
    rollout.STOP.clear()


def idle(timeout=60):
    """Wartet, bis alle Worker fertig sind, und leert die Schlange."""
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        with rollout._lock:
            if not rollout._workers:
                break
        time.sleep(0.01)
    while not rollout._queue.empty():
        rollout._queue.get_nowait()


def new_entry(text="Frage"):
    return question_log.log_question(text)


def entry(entry_id):
    return question_log.get_entry(entry_id)


def run(entry_id, history=HIST, question="Und wie weiter?", lang="de", todo="bc"):
    rollout.start(entry_id, question, history, lang, todo)
    idle()
    return entry(entry_id)


def wait_for(cond, timeout=10):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.01)
    return False


# --- Schalter, Ergebnis, Verlauf ---

def test_switch_off_means_no_run_and_no_meta(env, monkeypatch):
    monkeypatch.setenv("ANSWER_VARIANTS_ENABLED", "")
    e = run(new_entry())
    assert env.calls == [] and "variant_meta" not in e and "variants" not in e


def test_b_then_c_run_with_history_without_email_and_with_image_search(env):
    run(new_entry())
    (b, c) = env.calls
    assert b == ("b", "Und wie weiter?", "de", None, HIST, True)
    assert c == ("c", "Und wie weiter?", "de", None, HIST, True, False)  # offen=False: Themencheck


def test_results_land_in_variants_and_meta(env):
    e = run(new_entry())
    assert e["variants"] == {"b": "Text B", "c": "Text C"}
    for key, model, cost in (("b", "claude-sonnet-5-5", 0.2), ("c", "claude-opus-5-5", 0.3)):
        m = e["variant_meta"][key]
        assert m["status"] == "ok" and m["model"] == model and m["cost_eur"] == cost
        assert isinstance(m["seconds"], (int, float)) and datetime.fromisoformat(m["started"]).tzinfo


def test_b_raises_then_b_error_c_runs_a_unchanged(env):
    env.raise_b = RuntimeError("boom")
    entry_id = new_entry()
    question_log.set_answer(entry_id, "Antwort A", served="a")
    e = run(entry_id)
    assert e["variant_meta"]["b"]["status"] == "error" and "b" not in e["variants"]
    assert e["variant_meta"]["c"]["status"] == "ok" and e["variants"]["c"] == "Text C"
    assert e["variants"]["a"] == "Antwort A" and e["answer"] == "Antwort A"


def test_a_written_after_b_and_c_still_gives_a_b_c(env):
    entry_id = new_entry()
    run(entry_id)
    question_log.set_answer(entry_id, "Antwort A", served="a", meta={"a": {"status": "ok"}})
    e = entry(entry_id)
    assert e["variants"] == {"b": "Text B", "c": "Text C", "a": "Antwort A"}
    assert question_log._variants_ok(e) is True


# --- Idee 01a4f0bd: Quellen im Log ---

def _src(i=1, **over):
    d = {"source_id": f"s{i}", "title": f"T{i}", "authors": [], "date": None, "url": None, "is_web_fallback": False,
         "images": [], "text": f"Volltext {i}", "chunk_id": f"c{i}", "highlighted_texts": [f"Stelle {i}"],
         "listen_url": None, "url_reachable": None, "text_lang": "de", "title_en": None}
    d.update(over)
    return d


def _with_sources(monkeypatch, env, status="ok"):
    def run_x(key, sources, web=()):
        def f(*a, **kw):
            if key == "b":
                env.calls.append(("b-kw", kw))
            return routes_varianten._result(
                key, "m", routes_varianten._now(), answer=f"Text {key} [1] [2]", sources=sources,
                web_sources=list(web), status=status,
            )
        return f

    monkeypatch.setattr(routes_varianten, "_run_a", run_x("a", [_src(1)]))
    monkeypatch.setattr(routes_varianten, "_run_b", run_x("b", [_src(1), _src(2)], [{"url": "https://w.example/x", "title": "W"}]))
    monkeypatch.setattr(routes_varianten, "_run_c", run_x("c", [], [{"url": "https://w.example/y", "title": "V"}]))


def test_rollout_writes_the_sources_of_a_b_and_c_with_the_variants(env, monkeypatch):
    _with_sources(monkeypatch, env)
    e = run(new_entry(), todo="abc")
    vs = e["variant_sources"]
    assert [s["chunk_id"] for s in vs["a"]] == ["c1"] and vs["a"][0]["text"] == "Volltext 1"
    assert [s["source_id"] for s in vs["b"]][:2] == ["s1", "s2"] and vs["b"][2]["url"] == "https://w.example/x"
    assert vs["b"][2]["is_web_fallback"] is True
    assert [s["url"] for s in vs["c"]] == ["https://w.example/y"]


def test_rollout_b_runs_with_highlights(env, monkeypatch):
    _with_sources(monkeypatch, env)
    run(new_entry())
    assert ("b-kw", {"highlights": True}) in env.calls


def test_rollout_writes_no_sources_when_the_status_is_not_ok(env, monkeypatch):
    _with_sources(monkeypatch, env, status="timeout")
    e = run(new_entry(), todo="abc")
    assert "variant_sources" not in e


def test_rollout_logs_only_the_excerpt_of_a_restricted_source(env, monkeypatch):
    _with_sources(monkeypatch, env)
    monkeypatch.setattr(main_module, "_load_sources", lambda: {"s1": {"restricted": True}})
    e = run(new_entry(), todo="b")
    assert e["variant_sources"]["b"][0]["text"] == "Stelle 1" and "Volltext 1" not in str(e["variant_sources"])


# --- F2: Text nur bei Status ok ---

def test_no_topic_c_has_status_no_topic_and_no_text(env):
    env.c_offer = True
    env.c_text = "Du kannst die Frage im allgemeinen KI-Chat stellen."
    e = run(new_entry())
    assert e["variant_meta"]["c"]["status"] == "no_topic" and "c" not in e["variants"]
    assert e["variants"]["b"] == "Text B"


def test_incomplete_status_keeps_meta_but_no_text(env):
    env.c_status = "timeout"
    e = run(new_entry())
    assert e["variant_meta"]["c"]["status"] == "timeout" and "c" not in e["variants"]


# --- F3: C "running" mit started erst beim echten Start von C ---

def test_c_is_running_with_started_only_after_b_finished(env):
    env.gate_c = threading.Event()
    entry_id = new_entry()
    rollout.start(entry_id, "Frage", [], "de")
    assert wait_for(lambda: entry(entry_id).get("variant_meta", {}).get("c", {}).get("status") == "running")
    meta = entry(entry_id)["variant_meta"]
    assert meta["b"]["status"] == "ok" and meta["c"]["started"] >= meta["b"]["started"]
    env.gate_c.set()
    idle()
    assert entry(entry_id)["variant_meta"]["c"]["status"] == "ok"


# --- Kostenbremse ---

def _usage_entries(*items):
    jsonstore.save(usage.USAGE_FILE, [
        {"ts": ts, "channel": ch, "cost_eur": eur, "cost_usd": eur} for ts, ch, eur in items
    ])


def test_budget_day_limit_reached_is_blocked_just_below_is_ok(env):
    _usage_entries(("2026-03-15T01:00:00+00:00", "varianten_b", 16.0), ("2026-03-15T02:00:00+00:00", "varianten_c", 3.99))
    assert rollout._budget_ok(NOW) is True
    _usage_entries(("2026-03-15T01:00:00+00:00", "varianten_b", 16.0), ("2026-03-15T02:00:00+00:00", "varianten_c", 4.0))
    assert rollout._budget_ok(NOW) is False


def test_budget_month_limit_reached_is_blocked_just_below_is_ok(env):
    _usage_entries(("2026-03-02T01:00:00+00:00", "varianten_b", 100.0), ("2026-03-03T02:00:00+00:00", "varianten_c", 49.99))
    assert rollout._budget_ok(NOW) is True
    _usage_entries(("2026-03-02T01:00:00+00:00", "varianten_b", 100.0), ("2026-03-03T02:00:00+00:00", "varianten_c", 50.0))
    assert rollout._budget_ok(NOW) is False


def test_budget_ignores_other_channels_and_other_months(env):
    _usage_entries(
        ("2026-03-15T01:00:00+00:00", "ask", 500.0), ("2026-03-15T01:00:00+00:00", "creative", 500.0),
        ("2026-02-15T01:00:00+00:00", "varianten_b", 500.0), ("2026-03-14T23:59:00+00:00", "varianten_b", 9.0),
    )
    assert rollout._budget_ok(NOW) is True  # Tag: nur 0 heute; Monat: 9 von 150


def test_budget_limits_come_from_env(env, monkeypatch):
    _usage_entries(("2026-03-15T01:00:00+00:00", "varianten_b", 0.5))
    monkeypatch.setenv("VARIANTEN_EUR_TAG", "0.5")
    assert rollout._budget_ok(NOW) is False
    monkeypatch.setenv("VARIANTEN_EUR_TAG", "10")
    monkeypatch.setenv("VARIANTEN_EUR_MONAT", "0.5")
    assert rollout._budget_ok(NOW) is False


def test_budget_reached_gives_skipped_budget_meta_and_no_model_call(env, monkeypatch):
    monkeypatch.setenv("VARIANTEN_EUR_TAG", "0.01")
    _usage_entries((datetime.now(timezone.utc).isoformat(), "varianten_c", 0.02))
    e = run(new_entry())
    assert env.calls == []
    assert e["variant_meta"]["b"]["status"] == "skipped_budget" and e["variant_meta"]["c"]["status"] == "skipped_budget"
    assert "variants" not in e


# --- Budget-Meldung 50/80/95 % ---

@pytest.fixture
def budget_mails(env, monkeypatch):
    sent = []
    monkeypatch.setenv("SYSTEM_ADMIN_EMAIL", "admin@test.local")
    monkeypatch.setattr(rollout.mail, "send_mail", lambda to, subject, body: sent.append((to, subject, body)))
    return sent


def _spent(eur, now=NOW):
    _usage_entries((now.replace(day=1).isoformat(), "varianten_c", eur))
    rollout._budget_ok(now)
    for t in threading.enumerate():
        if t.name == "variante-budget":
            t.join(10)


def test_budget_mail_once_per_step(budget_mails):
    for eur in (74.99, 75, 76, 119.99, 120, 121, 142.49, 142.5, 149, 151):
        _spent(eur)
    assert [s.split(": ")[1].split(" %")[0] for _, s, _ in budget_mails] == ["50", "80", "95"]
    to, _, body = budget_mails[0]
    assert to == "admin@test.local" and "75.00 € von 150.00 €" in body and "2026-03" in body


def test_budget_mail_jump_sends_only_the_highest_step_and_new_month_or_limit_starts_over(budget_mails, monkeypatch):
    _spent(130)
    assert len(budget_mails) == 1 and "80 %" in budget_mails[0][1]
    _spent(80, NOW.replace(month=4))
    assert len(budget_mails) == 2 and "50 %" in budget_mails[1][1]
    monkeypatch.setenv("VARIANTEN_EUR_MONAT", "100")
    _spent(81, NOW.replace(month=4))
    assert len(budget_mails) == 3 and "80 %" in budget_mails[2][1]


def test_budget_mail_failure_never_blocks_and_is_retried(budget_mails, monkeypatch):
    ok = rollout.mail.send_mail
    monkeypatch.setattr(rollout.mail, "send_mail", lambda *a: (_ for _ in ()).throw(OSError("SMTP weg")))
    _spent(80)
    assert rollout._budget_ok(NOW) is True and budget_mails == []
    monkeypatch.setattr(rollout.mail, "send_mail", ok)
    _spent(80)
    assert len(budget_mails) == 1


def test_no_budget_mail_without_admin_address(budget_mails, monkeypatch):
    monkeypatch.delenv("SYSTEM_ADMIN_EMAIL")
    _spent(149)
    assert budget_mails == []


# --- F1: nie werfen ---

def test_broken_usage_file_never_raises_and_does_not_touch_the_answer(env):
    usage.USAGE_FILE.write_text("{kaputt")
    entry_id = new_entry()
    question_log.set_answer(entry_id, "Antwort A", served="a")
    e = run(entry_id)
    assert e["answer"] == "Antwort A" and env.calls == []
    assert e["variant_meta"]["b"]["status"] == "error" and e["variant_meta"]["c"]["status"] == "error"


def test_start_never_raises_even_if_queueing_fails(env, monkeypatch):
    monkeypatch.setattr(rollout, "_enqueue", lambda job: (_ for _ in ()).throw(RuntimeError("x")))
    rollout.start(new_entry(), "Frage", [], "de")  # darf nicht werfen


# --- F4: Schlange und zwei Worker ---

def test_two_run_in_parallel_third_waits_and_all_finish(env):
    env.gate = threading.Event()
    ids = [new_entry(f"F{i}") for i in range(3)]
    for entry_id in ids:
        rollout.start(entry_id, "Frage", [], "de")
    assert wait_for(lambda: env.peak == 2)
    time.sleep(0.2)
    assert [c[0] for c in env.calls] == ["b", "b"]  # der dritte wartet, ist nicht übersprungen
    assert "variant_meta" not in entry(ids[2])
    env.gate.set()
    idle()
    assert env.peak == 2
    assert all(entry(i)["variant_meta"]["b"]["status"] == "ok" for i in ids)


def test_full_queue_skips_with_skipped_busy_and_runs_the_rest_later(env):
    env.gate = threading.Event()
    first = [new_entry() for _ in range(2)]
    for entry_id in first:
        rollout.start(entry_id, "Frage", [], "de")
    assert wait_for(lambda: env.peak == 2)
    waiting = [new_entry() for _ in range(20)]
    for entry_id in waiting:
        rollout.start(entry_id, "Frage", [], "de")
    overflow = new_entry()
    rollout.start(overflow, "Frage", [], "de")
    meta = entry(overflow)["variant_meta"]
    assert meta["b"]["status"] == "skipped_busy" and meta["c"]["status"] == "skipped_busy"
    env.gate.set()
    idle()
    assert sum(1 for c in env.calls if c[0] == "b") == 22  # 2 laufende + 20 wartende; der 23. fiel weg
    assert all(entry(i)["variant_meta"]["c"]["status"] == "ok" for i in first + waiting)


def test_worker_survives_exceptions_and_takes_the_next_job(env):
    env.raise_b = RuntimeError("b")
    env.raise_c = RuntimeError("c")
    a, b = new_entry(), new_entry()
    rollout.start(a, "F1", [], "de")
    rollout.start(b, "F2", [], "de")
    idle()
    assert entry(b)["variant_meta"]["c"]["status"] == "error"
    env.raise_b = env.raise_c = None
    assert run(new_entry())["variant_meta"]["b"]["status"] == "ok"


def test_queued_jobs_are_dropped_when_the_server_stops(env, monkeypatch):
    rollout.STOP.set()
    entry_id = new_entry()
    question_log.set_variants(entry_id, {}, meta={k: {"status": "waiting"} for k in "bc"})
    e = run(entry_id)
    assert env.calls == []
    assert e["variant_meta"]["b"]["status"] == "aborted" and e["variant_meta"]["c"]["status"] == "aborted"


# --- ask(): Anbindung ---

def _fake_ask_context(question, history, x_lang, top_k=5, usage_email=None, max_per_source=None, rewrite_channel="ask"):
    return [{"title": "Q", "author": "A", "date": "2020", "text": "Text eins.", "source_key": "s1"}], [], [], [0.0]


@pytest.fixture
def web(env, tmp_path, monkeypatch):
    monkeypatch.setattr(main_module, "IS_DEV_ENVIRONMENT", False)
    monkeypatch.setattr(main_module, "_ask_context", _fake_ask_context)
    monkeypatch.setattr(main_module, "_load_sources", lambda: {})
    monkeypatch.setattr(main_module, "_compute_occurrence_highlights", lambda a, docs, q: [[] for _ in docs])
    monkeypatch.setattr(main_module, "_best_local_sentence", lambda *a: "")
    monkeypatch.setattr(ratelimit, "_request_log", {})
    monkeypatch.setattr(auth, "_consumed_jti", {})
    monkeypatch.setattr(auth, "_JTI_FILE", tmp_path / "jti.json")
    monkeypatch.setattr(
        llm, "stream_answer_question",
        lambda question, chunks, lang="de", author_bios=None, history=None, **kw: iter(["Das ist die Chat-Antwort."]),
    )
    return TestClient(main_module.app, base_url="https://testserver")


def ask(web, history=(), **extra):
    r = web.post("/api/ask", json={"question": "Und wie weiter?", "is_first_message": not history, "history": list(history), **extra})
    assert r.status_code == 200
    idle()
    return question_log.list_entries()


def test_ask_stores_a_b_c_and_gives_history_to_b_and_c(web, env):
    entries = ask(web, HIST)
    assert len(entries) == 1
    assert entries[0]["variants"] == {"a": "Das ist die Chat-Antwort.", "b": "Text B", "c": "Text C"}
    assert entries[0]["answer"] == "Das ist die Chat-Antwort."
    assert [c[4] for c in env.calls] == [HIST, HIST]


def test_ask_with_switch_off_has_no_variants_and_no_calls(web, env, monkeypatch):
    monkeypatch.setenv("ANSWER_VARIANTS_ENABLED", "")
    entries = ask(web)
    assert env.calls == [] and "variants" not in entries[0] and "variant_meta" not in entries[0]


def test_ask_in_dev_environment_starts_no_run(web, env, monkeypatch):
    monkeypatch.setattr(main_module, "IS_DEV_ENVIRONMENT", True)
    assert ask(web) == [] and env.calls == []


def test_ask_by_system_admin_starts_no_run(web, env):
    users.invite_user("admin@test.local", users.SYSTEM_ADMIN, invited_by="test")
    token = auth.create_magic_link_token("admin@test.local", auth.LOGIN_LINK_MAX_AGE_SECONDS)
    web.get(f"/api/auth/verify?token={token}", follow_redirects=False)
    assert ask(web) == [] and env.calls == []


def test_ask_answers_normally_when_the_rollout_breaks(web, env, monkeypatch):
    monkeypatch.setattr(rollout, "_enqueue", lambda job: (_ for _ in ()).throw(RuntimeError("x")))
    usage.USAGE_FILE.write_text("{kaputt")
    entries = ask(web)
    assert entries[0]["answer"] == "Das ist die Chat-Antwort." and entries[0]["variants"] == {"a": "Das ist die Chat-Antwort."}


# --- API: Fragen-Log liefert Varianten, "running" nach hartem Abbruch wird "aborted" ---

def _admin(web):
    users.invite_user("admin@test.local", users.SYSTEM_ADMIN, invited_by="test")
    token = auth.create_magic_link_token("admin@test.local", auth.LOGIN_LINK_MAX_AGE_SECONDS)
    web.get(f"/api/auth/verify?token={token}", follow_redirects=False)


def _ago(seconds):
    return (datetime.now(timezone.utc) - timedelta(seconds=seconds)).isoformat()


def _seed_meta(meta, text="Frage"):
    entry_id = new_entry(text)
    question_log.set_variants(entry_id, {"b": "Text B"}, meta=meta)
    return entry_id


def _meta_of(web, entry_id):
    rows = {e["id"]: e for e in web.get("/api/question-log?include_answers=false").json()}
    return rows[entry_id]["variant_meta"]


def test_list_without_answers_drops_variant_texts_but_keeps_meta(web):
    _admin(web)
    entry_id = _seed_meta({"b": {"status": "ok", "model": "m", "cost_eur": 0.1, "seconds": 1.0, "started": _ago(5)}})
    row = next(e for e in web.get("/api/question-log?include_answers=false").json() if e["id"] == entry_id)
    assert row["variants"] is None and row["variant_meta"]["b"]["status"] == "ok"
    row = next(e for e in web.get("/api/question-log").json() if e["id"] == entry_id)
    assert row["variants"] == {"b": "Text B"}


def test_single_entry_returns_variants_and_meta(web):
    _admin(web)
    entry_id = _seed_meta({"b": {"status": "ok"}})
    body = web.get(f"/api/question-log/{entry_id}").json()
    assert body["variants"] == {"b": "Text B"} and body["variant_meta"]["b"]["status"] == "ok"


def test_running_older_than_two_deadlines_plus_two_minutes_is_aborted_younger_is_running(web):
    _admin(web)
    old = _seed_meta({"b": {"status": "ok"}, "c": {"status": "running", "started": _ago(480 + 5)}}, "alt")
    new = _seed_meta({"b": {"status": "ok"}, "c": {"status": "running", "started": _ago(480 - 60)}}, "jung")
    assert _meta_of(web, old)["c"]["status"] == "aborted"
    assert _meta_of(web, new)["c"]["status"] == "running"
    assert question_log.get_entry(old)["variant_meta"]["c"]["status"] == "running"  # Log selbst bleibt unverändert


def test_waiting_is_aborted_only_after_the_longest_possible_queue_wait(web):
    _admin(web)
    old = _seed_meta({"b": {"status": "waiting", "queued": _ago(11 * 480 + 5)}, "c": {"status": "waiting"}}, "alt")
    new = _seed_meta({"b": {"status": "waiting", "queued": _ago(3600)}, "c": {"status": "waiting"}}, "jung")
    assert _meta_of(web, old)["b"]["status"] == "aborted"
    assert _meta_of(web, new)["b"]["status"] == "waiting"


# --- Nachträge aus der Prüfung: Datenschutz-Schalter, Zeitpunkt, Schreibvorgänge, Meta, Stop ---

DE_TEXT, EN_TEXT = "zwei weitere Antwort-Varianten", "two further answer variants"


@pytest.mark.parametrize("variants,present", [("true", True), ("", False)])
def test_privacy_paragraph_follows_the_single_experiment_switch(web, monkeypatch, variants, present):
    # Ein Schalter für das ganze Experiment: ANSWER_RATING_ENABLED wirkt nicht mehr.
    monkeypatch.setenv("ANSWER_VARIANTS_ENABLED", variants)
    monkeypatch.setenv("ANSWER_RATING_ENABLED", "" if variants else "true")
    for page, text, rating in (("/datenschutz.html", DE_TEXT, "Bewertung von Antworten:"), ("/privacy.html", EN_TEXT, "Rating answers:")):
        body = " ".join(web.get(page).text.split())
        assert (text in body) is present and (rating in body) is present
        assert "answer-variants" not in body and "answer-rating" not in body


def test_ask_error_before_the_answer_starts_no_rollout(web, env, monkeypatch):
    def boom(*a, **kw):
        raise main_module.HTTPException(400, "keine Quellen")

    monkeypatch.setattr(main_module, "_ask_context", boom)
    assert web.post("/api/ask", json={"question": "Frage", "is_first_message": True}).status_code == 400
    idle()
    assert env.calls == []


def test_rollout_is_queued_only_after_the_chat_answer_is_stored(web, env, monkeypatch):
    seen = []
    orig = rollout.start

    def spy(log_id, *a):
        seen.append(question_log.get_entry(log_id).get("answer"))
        return orig(log_id, *a)

    monkeypatch.setattr(rollout, "start", spy)
    ask(web)
    assert seen == ["Das ist die Chat-Antwort."]


def test_queued_question_shows_waiting_meta_for_b_and_c(web, env):
    env.gate = threading.Event()
    web.post("/api/ask", json={"question": "Frage", "is_first_message": True})
    meta = question_log.list_entries()[0]["variant_meta"]
    assert meta["b"]["status"] in ("waiting", "running") and meta["c"]["status"] == "waiting"  # B läuft evtl. schon
    assert datetime.fromisoformat(meta["c"]["queued"]).tzinfo
    env.gate.set()
    idle()
    assert question_log.list_entries()[0]["variant_meta"]["c"]["status"] == "ok"


def test_one_question_needs_at_most_six_log_writes(web, env, monkeypatch):
    writes = []
    orig = jsonstore.save

    def counting(path, data, **kw):
        if path == question_log.QUESTION_LOG_FILE:
            writes.append(1)
        return orig(path, data, **kw)

    monkeypatch.setattr(jsonstore, "save", counting)
    ask(web, HIST)
    assert len(writes) <= 6  # Idee 01a4f0bd: +1 für die Quellen von A; +1 für "running" der ersten Variante


def test_stop_flag_set_by_lifespan_end_and_cleared_at_start(monkeypatch):
    import asyncio
    from contextlib import asynccontextmanager

    @asynccontextmanager
    async def fake_run():
        yield

    monkeypatch.setattr(main_module, "_start_background_workers", lambda: None)
    monkeypatch.setattr(main_module, "_wait_for_background_jobs_on_shutdown", lambda: None)
    monkeypatch.setattr(main_module.mcp_server, "session_manager", SimpleNamespace(run=fake_run))
    rollout.STOP.set()

    async def go():
        async with main_module.lifespan(main_module.app):
            started = rollout.STOP.is_set()
        return started

    try:
        assert asyncio.run(go()) is False
        assert rollout.STOP.is_set() is True
    finally:
        rollout.STOP.clear()


# --- Idee c17c5b0f: Kosten je Variante im Fragen-Log (variant_meta) ---

def _usage_of(model, inp=1000, out=500, cache_w=20, cache_r=30, searches=0, incomplete=False):
    return {"model": model, "input_tokens": inp, "output_tokens": out, "cache_creation_input_tokens": cache_w,
            "cache_read_input_tokens": cache_r, "web_search_requests": searches, "incomplete": incomplete}


COST_FIELDS = {"model", "cost_usd", "cost_eur", "input_tokens", "output_tokens", "web_search_requests", "seconds",
               "incomplete", "status"}
A_FIELDS = {"model", "cost_eur", "seconds", "incomplete", "status"}  # A wird mit E-Mail gebucht: nichts Feineres


def test_b_and_c_meta_carry_all_cost_fields(env, monkeypatch):
    def with_usage(variant, model):
        return lambda *a, **kw: routes_varianten._result(
            variant, model, routes_varianten._now(), answer="Text",
            **routes_varianten._with_cost(_usage_of(model, cache_w=0, cache_r=0, searches=2, incomplete=(variant == "c"))),
        )

    monkeypatch.setattr(routes_varianten, "_run_b", with_usage("b", "claude-sonnet-5-5"))
    monkeypatch.setattr(routes_varianten, "_run_c", with_usage("c", "claude-opus-5-5"))
    meta = run(new_entry())["variant_meta"]
    b, c = meta["b"], meta["c"]
    assert COST_FIELDS <= set(b) and COST_FIELDS <= set(c)
    # Von Hand (Sonnet 2/10): (1000*2 + 500*10)/1e6 + 2 Suchen*0,01 = 0,027 USD; Kurs 0,9 (Fixture), Datum 2026-09-23.
    assert b["model"] == "claude-sonnet-5-5" and b["status"] == "ok"
    assert b["cost_usd"] == pytest.approx(0.027) and b["cost_eur"] == pytest.approx(0.0243)
    assert not {"usd_to_eur", "fx_date", "cache_creation_input_tokens", "cache_read_input_tokens"} & set(b)
    assert (b["input_tokens"], b["output_tokens"], b["web_search_requests"]) == (1000, 500, 2)
    assert b["incomplete"] is False and c["incomplete"] is True
    assert c["cost_usd"] == pytest.approx(0.034)  # (1000*4 + 500*20)/1e6 + 0,02


def test_unknown_cost_stays_none_in_meta_never_zero(env, monkeypatch):
    monkeypatch.setattr(routes_varianten, "_run_b", lambda *a, **kw: routes_varianten._result(
        "b", "modell-ohne-preis", routes_varianten._now(), answer="Text B",
        **routes_varianten._with_cost(_usage_of("modell-ohne-preis"))))
    b = run(new_entry())["variant_meta"]["b"]
    assert b["status"] == "ok" and b["cost_usd"] is None and b["cost_eur"] is None and b["input_tokens"] == 1000


def test_failed_run_without_usage_has_cost_none(env):
    env.raise_b = RuntimeError("boom")
    b = run(new_entry())["variant_meta"]["b"]
    assert b["status"] == "error" and b["cost_eur"] is None and b["cost_usd"] is None


def test_a_meta_has_cost_of_the_chat_answer_only(web, env, monkeypatch):
    def stream(question, chunks, lang="de", author_bios=None, history=None, info=None, **kw):
        yield "Das ist die Chat-Antwort."
        info["usage"] = _usage_of("claude-haiku-4-5-20251001", cache_w=0, cache_r=0)

    monkeypatch.setattr(llm, "stream_answer_question", stream)
    a = ask(web)[0]["variant_meta"]["a"]
    assert set(a) == A_FIELDS and a["status"] == "ok" and a["model"] == llm.MODEL_NAME
    # Von Hand: (1000*1 + 500*5)/1e6 = 0,0035 USD; Kurs 0,9 = 0,00315 EUR, auf 0,001 gerundet 0,003.
    assert a["cost_eur"] == 0.003 and a["incomplete"] is False
    assert isinstance(a["seconds"], int) and a["seconds"] >= 0  # auf 1 s gerundet


def test_a_meta_cost_is_none_without_usage_info(web, env):
    a = ask(web)[0]["variant_meta"]["a"]  # Standard-Mock der Fixture füllt info nicht
    assert a["status"] == "ok" and a["cost_eur"] is None


def test_a_meta_only_when_switch_is_on(web, env, monkeypatch):
    monkeypatch.setenv("ANSWER_VARIANTS_ENABLED", "")
    assert "variant_meta" not in ask(web)[0]


def test_a_meta_stores_no_token_numbers_and_no_usd(web, env, monkeypatch):
    def stream(question, chunks, lang="de", author_bios=None, history=None, info=None, **kw):
        yield "Antwort."
        info["usage"] = _usage_of("claude-haiku-4-5-20251001", inp=7341, out=2917)

    monkeypatch.setattr(llm, "stream_answer_question", stream)
    a = ask(web)[0]["variant_meta"]["a"]
    assert not any("token" in k or k in ("cost_usd", "web_search_requests", "usd_to_eur") for k in a)


def test_broken_cost_meta_for_a_never_breaks_chat_and_log(web, env, monkeypatch):
    def stream(question, chunks, lang="de", author_bios=None, history=None, info=None, **kw):
        yield "Das ist die Chat-Antwort."
        info["usage"] = _usage_of("claude-haiku-4-5-20251001")

    def boom():
        raise RuntimeError("Kurs kaputt")

    monkeypatch.setattr(llm, "stream_answer_question", stream)
    monkeypatch.setattr(usage, "current_fx", boom)
    r = web.post("/api/ask", json={"question": "Und wie weiter?", "is_first_message": True, "history": []})
    assert r.status_code == 200 and '"type": "done"' in r.text
    idle()
    e = question_log.list_entries()[0]
    assert e["answer"] == "Das ist die Chat-Antwort." and e["variants"]["a"] == "Das ist die Chat-Antwort."
    assert e["variant_meta"]["a"]["status"] == "ok" and e["variant_meta"]["a"]["cost_eur"] is None
    assert e["variants"]["b"] == "Text B"  # B/C laufen weiter


def test_mark_keeps_the_cost_fields_already_stored(env):
    entry_id = new_entry()
    question_log.set_variants(entry_id, {"b": "Text B"}, meta={"b": {"status": "ok", "model": "m", "cost_eur": 0.2, "input_tokens": 5}})
    rollout._mark(entry_id, "error")
    b = entry(entry_id)["variant_meta"]["b"]
    assert b["status"] == "error" and b["cost_eur"] == 0.2 and b["input_tokens"] == 5


# --- Idee 6293338a: Hintergrund nur für die nicht ausgespielten Varianten ---

def test_waiting_meta_covers_only_the_given_keys():
    meta = rollout.waiting_meta("ac")
    assert set(meta) == {"a", "c"} and all(m["status"] == "waiting" for m in meta.values())


def test_todo_ac_runs_a_with_history_and_no_email_then_c_and_never_b(env):
    e = run(new_entry(), todo="ac")
    assert env.calls[0] == ("a", "Und wie weiter?", "de", None, HIST)
    assert [c[0] for c in env.calls] == ["a", "c"]
    assert e["variants"] == {"a": "Text A", "c": "Text C"}
    assert e["variant_meta"]["a"]["status"] == "ok" and e["variant_meta"]["a"]["model"] == llm.MODEL_NAME
    assert "b" not in e["variant_meta"]


def test_todo_c_only_runs_c_and_marks_nothing_else(env):
    e = run(new_entry(), todo="c")
    assert [c[0] for c in env.calls] == ["c"] and set(e["variant_meta"]) == {"c"}


def test_a_raising_in_the_background_marks_a_error_and_c_still_runs(env, monkeypatch):
    def boom(*a, **kw):
        raise RuntimeError("boom")

    monkeypatch.setattr(routes_varianten, "_run_a", boom)
    e = run(new_entry(), todo="ac")
    assert e["variant_meta"]["a"]["status"] == "error" and e["variants"] == {"c": "Text C"}


def test_budget_counts_the_channel_varianten_a(env, monkeypatch):
    monkeypatch.setenv("VARIANTEN_EUR_TAG", "0.5")
    _usage_entries(("2026-03-15T01:00:00+00:00", "varianten_a", 0.5))
    assert rollout._budget_ok(NOW) is False


# --- Eigener Verlauf je Variante (Nutzerwunsch 2026-12-09: drei vollständige Konversationen) ---

CID = "11111111-2222-4333-8444-555555555555"


def turn(text, variants=None, status="ok", first=True):
    entry_id = question_log.log_question(text, conversation_id=CID, first=first, variant="A")
    question_log.set_answer(entry_id, (variants or {}).get("a", "A zu " + text), served="a",
                            meta={"a": {"status": "ok"}})
    if variants:
        rest = {k: v for k, v in variants.items() if k != "a"}
        question_log.set_variants(entry_id, rest, meta={k: {"status": status} for k in rest})
    return entry_id


def test_each_variant_continues_its_own_conversation_from_the_log(env):
    turn("Erste Frage?", {"a": "A1", "b": "B1", "c": "C1"})
    follow = turn("Folgefrage?", first=False)
    run(follow, history=[{"question": "Erste Frage?", "answer": "A1"}], question="Folgefrage?")
    hist = {call[0]: call[4] for call in env.calls}
    assert hist["b"] == [{"question": "Erste Frage?", "answer": "B1"}]
    assert hist["c"] == [{"question": "Erste Frage?", "answer": "C1"}]


def test_variant_without_its_earlier_answer_gets_no_history_status_and_no_call(env):
    first = turn("Erste Frage?", {"a": "A1", "b": "B1"})
    question_log.set_variants(first, {}, meta={"c": {"status": "error"}})
    follow = turn("Folgefrage?", first=False)
    e = run(follow, question="Folgefrage?")
    assert [c[0] for c in env.calls] == ["b"]
    assert e["variant_meta"]["c"]["status"] == "no_history" and "c" not in e.get("variants", {})


def test_turns_of_one_conversation_run_in_order_with_the_earlier_result(env):
    env.gate = threading.Event()
    first = turn("Erste Frage?")
    follow = turn("Folgefrage?", first=False)
    rollout.start(first, "Erste Frage?", [], "de", "bc")
    assert wait_for(lambda: any(c[0] == "b" for c in env.calls))
    rollout.start(follow, "Folgefrage?", [], "de", "bc")
    time.sleep(0.3)
    assert [c[1] for c in env.calls] == ["Erste Frage?"]  # zweiter Worker wartet auf die erste Runde
    env.gate.set()
    idle()
    b_follow = [c for c in env.calls if c[0] == "b" and c[1] == "Folgefrage?"]
    assert b_follow and b_follow[0][4] == [{"question": "Erste Frage?", "answer": "Text B"}]


def test_entry_without_conversation_keeps_the_passed_history(env):
    run(new_entry())
    assert env.calls[0][4] == HIST


def test_variant_history_uses_the_same_limits_as_a():
    many = [{"question": f"F{i}", "answer": f"A{i}"} for i in range(12)]
    messages = routes_varianten._history_messages(many)
    assert len(messages) == 24 and messages[0]["content"] == "F0"  # nicht mehr nur 3 Runden


# --- Idee 9f755652: Version der Anweisung im Log ---

def test_rollout_logs_prompt_versions_and_keeps_those_of_a(env, monkeypatch):
    def run_b(question, lang, email, history=(), web_pics=True, **kw):
        return routes_varianten._result("b", "m", routes_varianten._now(), answer="Text B", prompt_version=3)

    monkeypatch.setattr(routes_varianten, "_run_b", run_b)  # C liefert None = Repo-Text
    entry_id = new_entry()
    question_log.set_answer(entry_id, "Antwort", served="a", prompts={"a": 1})

    # Live-Wechsel zwischen Chat-Antwort (A v1) und Rollout (B v3): A bleibt v1.
    assert run(entry_id)["prompts"] == {"a": 1, "b": 3, "c": None}


def test_b_failure_in_rollout_logs_repo_for_b_and_keeps_a(env):
    env.raise_b = RuntimeError("kaputt")
    entry_id = new_entry()
    question_log.set_answer(entry_id, "Antwort", served="a", prompts={"a": 2})

    prompts = run(entry_id)["prompts"]

    assert prompts["a"] == 2 and prompts["b"] is None


def test_variant_history_never_contains_image_markers(env):
    cid = "0" * 32
    first = question_log.log_question("Eins", cid, first=True)
    question_log.set_variants(first, {"b": "Text [bild:1.1] Ende"}, meta={"b": {"status": "ok"}})
    second = question_log.log_question("Zwei", cid, first=False)
    assert rollout._variant_history(second, "b", []) == [{"question": "Eins", "answer": "Text Ende"}]


# --- Deploy bricht Varianten ab, schnelle Folgefrage überholt ihre Vorgängerrunde (2026-12-21) ---

def test_drain_waits_for_running_and_queued_variants(env):
    env.gate = threading.Event()
    ids = [new_entry(f"F{i}") for i in range(3)]
    for entry_id in ids:
        rollout.start(entry_id, "Frage", [], "de")
    assert wait_for(lambda: env.peak == 2)
    threading.Timer(0.3, env.gate.set).start()
    rollout.drain(20)
    assert rollout.STOP.is_set()
    assert all(entry(i)["variant_meta"][k]["status"] == "ok" for i in ids for k in "bc")


def test_drain_gives_up_after_the_timeout(env):
    env.gate = threading.Event()
    rollout.start(new_entry(), "Frage", [], "de")
    began = time.monotonic()
    rollout.drain(0.3)
    assert time.monotonic() - began < 5 and rollout.STOP.is_set()


def test_lifespan_waits_for_variants_before_the_process_ends(env, monkeypatch):
    import asyncio
    from contextlib import asynccontextmanager

    @asynccontextmanager
    async def fake_run():
        yield

    monkeypatch.setattr(main_module, "_start_background_workers", lambda: None)
    monkeypatch.setattr(main_module.mcp_server, "session_manager", SimpleNamespace(run=fake_run))
    env.gate = threading.Event()
    entry_id = new_entry()

    async def go():
        async with main_module.lifespan(main_module.app):
            rollout.start(entry_id, "Frage", [], "de")
            threading.Timer(0.3, env.gate.set).start()

    asyncio.run(go())
    assert entry(entry_id)["variant_meta"]["c"]["status"] == "ok"


def test_first_variant_is_running_while_it_runs(env):
    env.gate = threading.Event()
    entry_id = new_entry()
    question_log.set_variants(entry_id, {}, meta=rollout.waiting_meta("bc"))
    rollout.start(entry_id, "Frage", [], "de")
    assert wait_for(lambda: env.active == 1)
    meta = entry(entry_id)["variant_meta"]
    assert meta["b"]["status"] == "running" and meta["c"]["status"] == "waiting"


@pytest.mark.parametrize("answered", [True, False])  # Vorgänger: Nachbereitung läuft / Antwort fehlt noch
def test_fast_follow_up_waits_for_the_earlier_turn(env, answered):
    first = question_log.log_question("Eins?", conversation_id=CID, first=True, variant="A")
    waiting = {**rollout.waiting_meta("bc"), "a": {"status": "ok"}}
    if answered:
        question_log.set_answer(first, "A1", served="a", meta=waiting)
    follow = question_log.log_question("Zwei?", conversation_id=CID, first=False, variant="A")
    question_log.set_answer(follow, "A2", served="a", meta=waiting)
    rollout.start(follow, "Zwei?", [], "de")
    time.sleep(0.3)
    assert env.calls == []
    if not answered:
        question_log.set_answer(first, "A1", served="a", meta=waiting)
    rollout.start(first, "Eins?", [], "de")
    idle()
    assert [c[:2] for c in env.calls] == [("b", "Eins?"), ("c", "Eins?"), ("b", "Zwei?"), ("c", "Zwei?")]
    assert env.calls[2][4] == [{"question": "Eins?", "answer": "Text B"}]


def test_follow_up_does_not_wait_forever_for_a_lost_turn(env, monkeypatch):
    monkeypatch.setattr(rollout, "ORDER_WAIT_SECONDS", 0.2)
    question_log.log_question("Eins?", conversation_id=CID, first=True, variant="A")
    follow = question_log.log_question("Zwei?", conversation_id=CID, first=False, variant="A")
    assert run(follow, question="Zwei?")["variant_meta"]["b"]["status"] == "no_history"


def _aged(entry_id, seconds):
    entries = question_log.list_entries()
    next(e for e in entries if e["id"] == entry_id)["timestamp"] = _ago(seconds)
    jsonstore.save(question_log.QUESTION_LOG_FILE, entries)


@pytest.mark.parametrize("age, runs", [(3600, True), (60, False), (25 * 3600, False)])
def test_resume_orphans_runs_only_open_variants_of_dead_processes(env, monkeypatch, age, runs):
    monkeypatch.setattr(main_module, "IS_DEV_ENVIRONMENT", False)
    entry_id = new_entry("Welche Firmen arbeiten so?")
    question_log.set_answer(entry_id, "C1", served="c", meta={**rollout.waiting_meta("ab"), "c": {"status": "ok"}})
    _aged(entry_id, age)
    rollout.resume_orphans()
    idle()
    assert [c[:3] for c in env.calls] == ([(k, "Welche Firmen arbeiten so?", "de") for k in "ab"] if runs else [])
    assert entry(entry_id)["variants"]["c"] == "C1"
    rollout.resume_orphans()  # erledigt: kein zweiter Lauf
    idle()
    assert len(env.calls) == (2 if runs else 0)


@pytest.mark.parametrize("history_there", [True, False])
def test_resume_orphans_retries_no_history_only_with_a_history(env, monkeypatch, history_there):
    monkeypatch.setattr(main_module, "IS_DEV_ENVIRONMENT", False)
    first = turn("Eins?", {"a": "A1", "b": "B1", "c": "C1"}, status="ok" if history_there else "error")
    lost = [turn(t, first=False) for t in ("Zwei?", "Drei?")]
    for entry_id in lost:
        question_log.set_variants(entry_id, {}, meta={k: {"status": "no_history"} for k in "bc"})
    for entry_id, seconds in zip([first, *lost], (3600, 3500, 3400)):
        _aged(entry_id, seconds)
    rollout.resume_orphans()
    idle()
    if not history_there:
        assert env.calls == [] and entry(lost[0])["variant_meta"]["b"]["status"] == "no_history"
        return
    assert [c[:2] for c in env.calls] == [(k, t) for t in ("Zwei?", "Drei?") for k in "bc"]
    assert env.calls[2][4] == [{"question": "Eins?", "answer": "B1"}, {"question": "Zwei?", "answer": "Text B"}]
