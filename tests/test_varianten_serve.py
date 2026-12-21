"""Idee 6293338a: B und C als ausgespielte Antwort im Chat (/api/ask). Kein Netz, kein echtes Modell:
der Claude-Client ist ein Skript (Text, Suche, Stopp-Grund), A ist ein Stub."""
import json
import re
import threading
import time
from types import SimpleNamespace

import anthropic
import pytest
from fastapi.testclient import TestClient

from app import main as main_module  # zuerst: sonst zirkulärer Import über routes_ask
from app import (
    auth, conversation_handoff, jsonstore, llm, question_log, ratelimit, routes_ask, routes_varianten, usage, users,
    varianten_rollout as rollout, varianten_stream, web_images,
)
from app.models import ChunkRef, ImageRef

REAL_PICK = True  # conftest: hier selbst losen

REAL = "https://real.example.org/artikel"
OG = "https://cdn.example.org/x.png"
LONG = "Das ist ein langer Satz über Selbstorganisation und Führung. " * 7  # > 300 Zeichen
CID = "11111111-2222-3333-4444-555555555555"
A_TEXT = "Das ist die Chat-Antwort."


def _ref(images=()):
    return ChunkRef(
        chunk_id="c1", source_id="s1", title="Quelle Eins", authors=["A"], position=0, text="Text eins.",
        url="https://quelle.example.org/1", images=[ImageRef(src=s, alt="Bild") for s in images],
    )


def _usage():
    return SimpleNamespace(
        input_tokens=2000, output_tokens=1000, cache_creation_input_tokens=0, cache_read_input_tokens=0,
        server_tool_use=SimpleNamespace(web_search_requests=1),
    )


class ScriptStream:
    """Spielt ein Skript als rohe Stream-Ereignisse ab: ("text", s), ("search",), ("call", fn)."""

    def __init__(self, script, urls=(REAL,), stop="end_turn", raises=None, per_event_sleep=0.0, state=None):
        self.script, self.urls, self.stop, self.raises = script, urls, stop, raises
        self.sleep, self.state = per_event_sleep, state if state is not None else {}
        self.current_message_snapshot = self._final()

    def _final(self):
        content, text = [], ""
        for item in self.script:
            if item[0] == "text":
                text += item[1]
            elif item[0] == "search":
                content += [
                    SimpleNamespace(type="server_tool_use", name="web_search"),
                    SimpleNamespace(type="web_search_tool_result",
                                    content=[SimpleNamespace(url=u, title=f"Titel {u}") for u in self.urls]),
                ]
                text = ""
        if text:
            content.append(SimpleNamespace(type="text", text=text))
        return SimpleNamespace(content=content, stop_reason=self.stop, usage=_usage())

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def __iter__(self):
        for item in self.script:
            if self.sleep:
                time.sleep(self.sleep)
            self.state["yielded"] = self.state.get("yielded", 0) + 1
            if item[0] == "text":
                yield SimpleNamespace(type="content_block_delta", delta=SimpleNamespace(type="text_delta", text=item[1]))
            elif item[0] == "search":
                yield SimpleNamespace(type="content_block_start", content_block=SimpleNamespace(type="server_tool_use"))
            elif item[0] == "call":
                item[1]()
                yield SimpleNamespace(type="ping")
        if self.raises:
            raise self.raises

    def get_final_message(self):
        return self.current_message_snapshot


class FakeClient:
    def __init__(self):
        self.calls, self.next = [], None
        self.messages = SimpleNamespace(stream=self._stream)

    def with_options(self, **kw):
        return self

    def _stream(self, **kw):
        self.calls.append(kw)
        if isinstance(self.next, Exception):
            raise self.next
        return self.next


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(users, "USERS_FILE", tmp_path / "users.json")
    monkeypatch.setattr(question_log, "QUESTION_LOG_FILE", tmp_path / "question_log.json")
    monkeypatch.setattr(ratelimit, "_request_log", {})
    monkeypatch.setattr(auth, "_consumed_jti", {})
    monkeypatch.setattr(auth, "_JTI_FILE", tmp_path / "jti.json")
    monkeypatch.setattr(main_module, "IS_DEV_ENVIRONMENT", False)
    monkeypatch.setenv("ANSWER_VARIANTS_ENABLED", "true")
    monkeypatch.delenv("TURNSTILE_SECRET_KEY", raising=False)
    for name in ("VARIANTEN_EUR_TAG", "VARIANTEN_EUR_MONAT"):
        monkeypatch.delenv(name, raising=False)
    skills = tmp_path / "skills"
    skills.mkdir()
    (skills / "b.md").write_text("SKILL-B", encoding="utf-8")
    (skills / "t.md").write_text("TON", encoding="utf-8")
    monkeypatch.setattr(routes_varianten, "SKILL_B_FILE", skills / "b.md")
    monkeypatch.setattr(routes_varianten, "TONALITAET_FILE", skills / "t.md")
    monkeypatch.setattr(main_module, "_load_sources", lambda: {})
    monkeypatch.setattr(main_module, "_compute_occurrence_highlights", lambda a, docs, q: [[] for _ in docs])
    monkeypatch.setattr(main_module, "_best_local_sentence", lambda *a: "")
    state = SimpleNamespace(images=(), a_calls=[], bg=[], og=[], client=FakeClient(), picked="a")

    def context(question, history, x_lang, top_k=5, usage_email=None, max_per_source=None, rewrite_channel="ask"):
        return [{"title": "Q", "author": "A", "date": "2020", "text": "Text eins.", "source_key": "s1"}], \
            [_ref(state.images)], [], [0.0]

    def a_stream(question, chunks, lang="de", author_bios=None, history=None, usage=None, **kw):
        state.a_calls.append({"usage": usage})
        yield A_TEXT

    monkeypatch.setattr(main_module, "_ask_context", context)
    monkeypatch.setattr(llm, "stream_answer_question", a_stream)
    monkeypatch.setattr(llm, "_get_client", lambda: state.client)
    monkeypatch.setattr(rollout, "pick", lambda cid: state.picked)
    monkeypatch.setattr(rollout, "start", lambda *a: state.bg.append(a))
    monkeypatch.setattr(web_images, "og_images", lambda urls, **kw: state.og.append(list(urls)) or {u: OG for u in urls})
    monkeypatch.setattr(varianten_stream, "_slots", threading.BoundedSemaphore(2))
    state.client_http = TestClient(main_module.app, base_url="https://testserver")
    state.monkeypatch, state.tmp = monkeypatch, tmp_path
    yield state
    for thread in threading.enumerate():  # Läufe, die den Test überlebt haben, nicht ins nächste Log schreiben lassen
        if thread.name.endswith("-chat"):
            thread.join(15)


def serve(env, letter, script=None, **stream_kw):
    env.picked = letter
    if script is not None:
        env.client.next = ScriptStream(script, **stream_kw)


def post(env, referer=None, **extra):
    headers = {"referer": referer} if referer else {}
    r = env.client_http.post(
        "/api/ask",
        json={"question": "Was ist Selbstorganisation?", "is_first_message": True, "conversation_id": CID, **extra},
        headers=headers,
    )
    assert r.status_code == 200, r.text
    return [json.loads(line) for line in r.text.splitlines() if line.strip()], r.text


def types(events):
    return [e["type"] for e in events]


def entry():
    (e,) = question_log.list_entries()
    return e


def gen_args(env, **over):
    refs = [_ref(env.images)]
    args = dict(
        question_text="Was ist Selbstorganisation?", llm_chunks=[{"title": "Q", "author": "A", "date": "2020", "text": "Text eins.", "source_key": "s1"}],
        lang="de", author_bios=None, chunk_refs=refs, chunk_docs=["Text eins."], query_embedding=[0.0], history=[],
        should_log_question_events=True, log_id=question_log.log_question("Frage", CID, variant="B"),
        usage={"channel": "ask", "email": None}, can_view_full_text=True, answer_extra=None,
    )
    args.update(over)
    return args


def wait_for(cond, timeout=10):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.01)
    return False


# --- Streaming ---

def test_first_delta_comes_before_the_run_ends(env):
    gate, finished = threading.Event(), threading.Event()
    serve(env, "b", [("text", LONG), ("call", lambda: (gate.wait(10), finished.set())), ("text", " Ende.")])
    gen = routes_ask._ask_stream("b", **gen_args(env))
    first = json.loads(next(gen))
    assert first["type"] == "delta" and not finished.is_set()
    gate.set()
    rest = [json.loads(line) for line in gen]
    assert types(rest)[-3:] == ["sources", "answer", "done"] or types(rest)[-2:] == ["answer", "done"]


def test_deltas_add_up_to_the_final_answer(env):
    serve(env, "b", [("text", LONG[:150]), ("text", LONG[150:]), ("text", " Schluss [1].")])
    events, _ = post(env)
    text = "".join(e["text"] for e in events if e["type"] == "delta")
    answer = next(e["answer"] for e in events if e["type"] == "answer")
    assert text == answer == (LONG + " Schluss [1].").strip()


def test_announcement_before_a_search_is_in_no_delta(env):
    serve(env, "b", [("text", "Ich recherchiere kurz im Netz."), ("search",), ("text", LONG)])
    events, body = post(env)
    assert "recherchiere" not in "".join(e.get("text", "") for e in events if e["type"] == "delta")
    assert next(e["answer"] for e in events if e["type"] == "answer") == LONG.strip()


def test_search_after_sent_text_stops_deltas_and_answer_is_the_clean_end_text(env):
    serve(env, "b", [("text", LONG), ("search",), ("text", "Sauberer Endtext nach der Suche.")])
    events, _ = post(env)
    sent = "".join(e["text"] for e in events if e["type"] == "delta")
    assert sent.rstrip() == LONG.strip() and "Endtext" not in sent
    assert next(e["answer"] for e in events if e["type"] == "answer") == "Sauberer Endtext nach der Suche."


def test_image_marker_split_over_chunks_is_never_sent_half(env):
    env.images = ("https://img.example.org/a.png",)
    pieces = [LONG[:100], LONG[100:], " Vorher [bi", "ld:1", ".1] danach geht es weiter."]
    serve(env, "b", [("text", p) for p in pieces])
    events, _ = post(env)
    cumulative = ""
    for e in events:
        if e["type"] == "delta":
            cumulative += e["text"]
            assert not re.search(r"\[b[^\]]*\Z", cumulative), cumulative[-20:]
    assert "[bild:1.1]" in next(e["answer"] for e in events if e["type"] == "answer")


def test_markdown_link_is_plain_text_while_streaming_and_a_numbered_card_in_the_answer(env):
    text = LONG + f" Siehe [Der Artikel]({REAL}) und mehr."
    serve(env, "b", [("search",), ("text", LONG[:80]), ("text", LONG[80:]), ("text", f" Siehe [Der Art"), ("text", f"ikel]({REAL[:12]}"),
                     ("text", f"{REAL[12:]}) und mehr.")])
    events, _ = post(env)
    cumulative = ""
    for e in events:
        if e["type"] == "delta":
            cumulative += e["text"]
            assert "](" not in cumulative and not cumulative.endswith("[")
    assert cumulative.endswith("Siehe Der Artikel und mehr.")
    answer = next(e["answer"] for e in events if e["type"] == "answer")
    assert answer.endswith("Siehe Der Artikel [2] und mehr.")  # eine Korpus-Quelle, die Web-Karte ist Nr. 2
    done = next(e for e in events if e["type"] == "done")
    card = done["sources"][1]
    assert card["is_web_fallback"] is True and card["url"] == REAL and card["images"][0]["src"] == OG


def test_link_with_parenthesis_url_is_cut_to_plain_text(env):
    url = "https://de.example.org/wiki/Foo_(Buch)"
    serve(env, "b", [("search",), ("text", LONG), ("text", f" Siehe [Das Buch]({url}) hier.")], urls=(url,))
    events, _ = post(env)
    cumulative = "".join(e["text"] for e in events if e["type"] == "delta")
    assert cumulative.endswith("Siehe Das Buch hier.") and "(" not in cumulative.split("Siehe")[-1]


def test_stream_has_the_same_event_types_and_keys_as_a_and_never_names_the_variant(env):
    serve(env, "a")
    a_events, _ = post(env)
    serve(env, "b", [("search",), ("text", LONG + f" [Q]({REAL}).")])
    env.tmp.joinpath("question_log.json").unlink()
    b_events, body = post(env)
    keys = lambda events: {t: sorted(next(e for e in events if e["type"] == t)) for t in set(types(events))}
    assert keys(b_events) == keys(a_events) and set(keys(b_events)) <= {"sources", "delta", "answer", "done"}
    assert "variant" not in body.lower() and "/api/varianten" not in body


def test_sources_come_once_directly_before_answer_and_done_matches_them(env):
    serve(env, "b", [("search",), ("text", LONG + f" [Q]({REAL}).")])
    events, _ = post(env)
    t = types(events)
    assert t.count("sources") == 1 and t.index("sources") == t.index("answer") - 1 and t[-1] == "done"
    sources, done = events[t.index("sources")]["sources"], events[-1]["sources"]
    assert [s["chunk_id"] for s in sources] == [s["chunk_id"] for s in done] and len(done) == 2


def test_c_sends_only_web_cards_as_sources(env):
    serve(env, "c", [("search",), ("text", LONG + f" [Q]({REAL}).")])
    events, _ = post(env)
    (sources,) = [e["sources"] for e in events if e["type"] == "sources"]
    assert [s["url"] for s in sources] == [REAL] and sources[0]["is_web_fallback"] is True
    assert next(e["answer"] for e in events if e["type"] == "answer").endswith("Q [1].")


def test_answer_comes_before_the_og_image_fetch(env):
    seen = []
    env.monkeypatch.setattr(web_images, "og_images", lambda urls, **kw: seen.append(list(received)) or {u: OG for u in urls})
    serve(env, "b", [("search",), ("text", LONG + f" [Q]({REAL}).")])
    gen = routes_ask._ask_stream("b", **gen_args(env))
    received = []
    for line in gen:
        received.append(json.loads(line)["type"])
    assert "answer" in seen[0] and "done" not in seen[0]


# --- Fallback ---

def test_c_no_topic_split_over_chunks_sends_no_partial_text_and_then_a_streams(env):
    serve(env, "c", [("text", "[[KEIN"), ("text", "_BEZ"), ("text", "UG]]")])
    events, _ = post(env)
    assert "".join(e["text"] for e in events if e["type"] == "delta") == A_TEXT
    e = entry()
    assert e["variant"] == "A" and e["variant_meta"]["c"]["status"] == "no_topic" and e["variant_meta"]["c"]["fallback_from"] == "c"
    assert env.bg[-1][-1] == "b"  # nur der Rest


@pytest.mark.parametrize("stop", ["refusal", "pause_turn", "max_tokens"])
def test_stop_status_before_the_first_delta_falls_back_to_a(env, stop):
    serve(env, "b", [("text", "Kurz.")], stop=stop)
    events, _ = post(env)
    assert [e["answer"] for e in events if e["type"] == "answer"] == [A_TEXT]
    assert entry()["variant"] == "A" and entry()["variant_meta"]["b"]["status"] == stop


def test_no_text_falls_back_to_a(env):
    serve(env, "b", [], stop="end_turn")
    events, _ = post(env)
    assert [e["answer"] for e in events if e["type"] == "answer"] == [A_TEXT]
    assert entry()["variant_meta"]["b"]["status"] == "no_text"


def test_model_error_before_the_first_delta_falls_back_to_a(env):
    env.picked = "b"
    env.client.next = RuntimeError("API weg")
    events, _ = post(env)
    assert [e["answer"] for e in events if e["type"] == "answer"] == [A_TEXT]
    assert entry()["variant_meta"]["b"]["status"] == "error" and entry()["variant"] == "A"


def test_timeout_before_the_first_delta_falls_back_to_a(env):
    env.picked = "b"
    env.client.next = ScriptStream([], raises=anthropic.APITimeoutError(request=None))
    events, _ = post(env)
    assert [e["answer"] for e in events if e["type"] == "answer"] == [A_TEXT]
    assert entry()["variant_meta"]["b"]["status"] == "timeout"


def test_error_after_the_first_delta_is_one_error_event_and_no_a(env):
    serve(env, "b", [("text", LONG)], stop="max_tokens")
    events, _ = post(env)
    t = types(events)
    assert t.count("error") == 1 and t[-1] == "error" and "answer" not in t and "done" not in t
    assert events[-1]["message"] and A_TEXT not in "".join(e.get("text", "") for e in events)
    e = entry()
    assert e["variant"] == "B" and e["variant_meta"]["b"]["status"] == "max_tokens" and env.bg[-1][-1] == "ac"


def test_budget_reached_falls_back_to_a_without_a_model_call(env):
    env.monkeypatch.setenv("VARIANTEN_EUR_TAG", "0.01")
    usage.record(
        {"model": "claude-sonnet-5-5", "input_tokens": 10_000_000, "output_tokens": 1, "cache_creation_input_tokens": 0,
         "cache_read_input_tokens": 0, "web_search_requests": 0},
        channel="varianten_b", web_search=False,
    )
    serve(env, "b", [("text", LONG)])
    events, _ = post(env)
    assert env.client.calls == [] and entry()["variant_meta"]["b"]["status"] == "skipped_budget"


@pytest.mark.parametrize("value,expected", [(None, 10), ("", 10), ("4", 4), ("0", 1), ("viele", 10)])
def test_chat_parallel_has_its_own_setting(monkeypatch, value, expected):
    monkeypatch.setenv("VARIANTEN_MAX_PARALLEL", "2")  # gilt nur für den Hintergrund
    monkeypatch.delenv("VARIANTEN_CHAT_PARALLEL", raising=False)
    if value is not None:
        monkeypatch.setenv("VARIANTEN_CHAT_PARALLEL", value)
    assert varianten_stream._chat_parallel() == expected


def test_all_slots_busy_falls_back_to_a_without_a_model_call(env):
    slots = threading.BoundedSemaphore(1)
    slots.acquire()
    env.monkeypatch.setattr(varianten_stream, "_slots", slots)
    serve(env, "b", [("text", LONG)])
    events, _ = post(env)
    assert env.client.calls == [] and [e["answer"] for e in events if e["type"] == "answer"] == [A_TEXT]
    assert entry()["variant_meta"]["b"]["status"] == "skipped_busy" and entry()["variant"] == "A"


def test_the_bridge_waits_only_until_the_deadline_plus_reserve(env):
    release = threading.Event()
    env.monkeypatch.setattr(routes_varianten, "DEADLINE_BC", 0.2)
    env.monkeypatch.setattr(varianten_stream, "RESERVE_SECONDS", 0.1)
    serve(env, "b", [("call", lambda: release.wait(10)), ("text", LONG)])
    try:
        events, _ = post(env)
    finally:
        release.set()
    assert [e["answer"] for e in events if e["type"] == "answer"] == [A_TEXT]
    assert entry()["variant_meta"]["b"]["status"] == "timeout"


# --- Log und Hintergrund ---

def test_log_holds_markdown_link_text_and_matching_letter_while_the_stream_has_cards(env):
    serve(env, "b", [("search",), ("text", LONG + f" Siehe [Der Artikel]({REAL}).")])
    events, _ = post(env)
    e = entry()
    assert f"[Der Artikel]({REAL})" in e["answer"] and e["variants"]["b"] == e["answer"] and e["variant"] == "B"
    assert "[Der Artikel](" not in next(x["answer"] for x in events if x["type"] == "answer")
    assert e["variant_meta"]["b"]["status"] == "ok" and e["variant_meta"]["a"]["status"] == "waiting"
    assert e["variant_meta"]["c"]["status"] == "waiting" and "b" not in {k for k in e["variant_meta"] if e["variant_meta"][k]["status"] == "waiting"}


@pytest.mark.parametrize("letter, rest", [("a", "bc"), ("b", "ac"), ("c", "ab")])
def test_background_starts_only_after_the_done_event_with_the_rest(env, letter, rest):
    # Idee f3899f2d: die Hintergrund-Varianten nahmen den Markierungen die CPU weg (11 bis 22 s bis "done")
    serve(env, letter, [("text", LONG)])
    if letter == "a":
        env.monkeypatch.setattr(llm, "stream_answer_question", lambda *a, **kw: iter([LONG]))
    seen = []
    for line in routes_ask._ask_stream(letter, **gen_args(env, should_log_question_events=True)):
        seen.append(json.loads(line)["type"])
        assert env.bg == []
    assert seen[-1] == "done" and [b[-1] for b in env.bg] == [rest]


@pytest.mark.parametrize("letter, rest", [("a", "bc"), ("b", "ac"), ("c", "ab")])
def test_client_leaving_before_done_still_starts_the_background(env, letter, rest):
    """Idee f3899f2d, echter Fall auf Produktion: Seite verlassen, während der Server die Markierungen
    rechnet. Starlette lässt den Generator dann liegen, statt ihn zu schließen."""
    import asyncio

    serve(env, letter, [("text", LONG)])
    env.monkeypatch.setattr(llm, "stream_answer_question", lambda *a, **kw: iter([LONG]))
    kept = []  # wie auf dem Server: jemand hält den Generator noch, die Speicherbereinigung hilft nicht
    original = routes_ask._ask_stream
    env.monkeypatch.setattr(routes_ask, "_ask_stream", lambda *a, **kw: kept.append(original(*a, **kw)) or kept[-1])
    body = json.dumps({"question": "Was ist Selbstorganisation?", "is_first_message": True, "conversation_id": CID}).encode()

    async def run():
        gone, sent = asyncio.Event(), []

        async def receive():
            if not sent:
                sent.append(1)
                return {"type": "http.request", "body": body, "more_body": False}
            await gone.wait()
            return {"type": "http.disconnect"}

        async def send(message):
            if b'"type": "answer"' in message.get("body", b""):
                gone.set()
                await asyncio.sleep(0.2)

        scope = {"type": "http", "asgi": {"version": "3.0", "spec_version": "2.3"}, "http_version": "1.1", "method": "POST",
                 "scheme": "http", "path": "/api/ask", "raw_path": b"/api/ask", "query_string": b"", "root_path": "",
                 "headers": [(b"host", b"testserver"), (b"content-type", b"application/json"),
                             (b"content-length", str(len(body)).encode())],
                 "client": ("1.2.3.4", 1), "server": ("testserver", 80)}
        await main_module.app(scope, receive, send)

    asyncio.run(run())
    assert wait_for(lambda: env.bg) and [b[-1] for b in env.bg] == [rest]


def test_served_a_closed_after_the_answer_still_starts_the_background(env):
    serve(env, "a")
    env.monkeypatch.setattr(llm, "stream_answer_question", lambda *a, **kw: iter([LONG]))
    gen = routes_ask._ask_stream("a", **gen_args(env))
    while json.loads(next(gen))["type"] != "answer":
        pass
    gen.close()
    assert [b[-1] for b in env.bg] == ["bc"]


def test_served_a_starts_background_for_b_and_c(env):
    serve(env, "a")
    post(env)
    assert env.bg[-1][-1] == "bc" and entry()["variant"] == "A" and entry()["variants"]["a"] == A_TEXT


def test_generator_closed_early_still_logs_text_letter_and_starts_the_background(env):
    gate = threading.Event()
    serve(env, "b", [("text", LONG), ("call", lambda: gate.wait(10)), ("text", " Ende.")])
    args = gen_args(env)
    gen = routes_ask._ask_stream("b", **args)
    assert json.loads(next(gen))["type"] == "delta"
    gen.close()  # Client weg
    gate.set()
    assert wait_for(lambda: question_log.get_entry(args["log_id"]).get("variants", {}).get("b"))
    e = question_log.get_entry(args["log_id"])
    assert e["variants"]["b"].endswith("Ende.") and e["variant"] == "B" and e["answer"] == e["variants"]["b"]
    assert wait_for(lambda: env.bg) and env.bg[0][-1] == "ac"


def test_closing_before_the_first_event_leaves_no_slot_taken(env):
    serve(env, "b", [("text", LONG)])
    gen = routes_ask._ask_stream("b", **gen_args(env))
    gen.close()  # nie gestartet: die Brücke hat nichts belegt
    assert varianten_stream._slots.acquire(blocking=False)
    varianten_stream._slots.release()


def test_closing_after_the_first_delta_stops_the_model_loop_early(env):
    state = {}
    serve(env, "b", [("text", LONG)] + [("text", "x")] * 400, per_event_sleep=0.01, state=state)
    gen = routes_ask._ask_stream("b", **gen_args(env))
    assert json.loads(next(gen))["type"] == "delta"
    gen.close()
    assert wait_for(lambda: varianten_stream._slots.acquire(blocking=False), 10)
    assert state["yielded"] < 400


def test_b_and_c_run_without_email_while_a_in_the_chat_keeps_it(env):
    users.invite_user("pfl@test.local", users.QUELLEN_PFLEGER, invited_by="test")
    token = auth.create_magic_link_token("pfl@test.local", auth.LOGIN_LINK_MAX_AGE_SECONDS)
    env.client_http.get(f"/api/auth/verify?token={token}", follow_redirects=False)
    serve(env, "b", [("text", LONG)])
    post(env)
    (e,) = [x for x in usage.list_entries() if x["channel"] == "varianten_b"]
    assert e["email"] is None
    serve(env, "a")
    post(env)
    assert env.a_calls[-1]["usage"] == {"channel": "ask", "email": "pfl@test.local"}


# --- Wer bekommt was ---

def test_switch_off_means_a_and_no_model_call(env):
    env.monkeypatch.setenv("ANSWER_VARIANTS_ENABLED", "")
    serve(env, "b", [("text", LONG)])
    events, _ = post(env)
    assert env.client.calls == [] and [e["answer"] for e in events if e["type"] == "answer"] == [A_TEXT]


def test_system_admin_gets_a(env):
    users.invite_user("admin@test.local", users.SYSTEM_ADMIN, invited_by="test")
    token = auth.create_magic_link_token("admin@test.local", auth.LOGIN_LINK_MAX_AGE_SECONDS)
    env.client_http.get(f"/api/auth/verify?token={token}", follow_redirects=False)
    serve(env, "b", [("text", LONG)])
    events, _ = post(env)
    assert env.client.calls == [] and [e["answer"] for e in events if e["type"] == "answer"] == [A_TEXT]


def test_log_question_gets_the_drawn_letter_and_pick_gets_the_conversation_id(env):
    seen = []
    env.monkeypatch.setattr(rollout, "pick", lambda cid: seen.append(cid) or "c")
    env.client.next = ScriptStream([("search",), ("text", LONG)])
    post(env)
    assert seen == [CID] and entry()["variant"] == "C"


@pytest.fixture
def dev(env):
    env.monkeypatch.setattr(main_module, "IS_DEV_ENVIRONMENT", True)
    return env


def test_dev_variante_b_serves_b_even_without_a_log_id(dev):
    serve(dev, "a", [("search",), ("text", LONG)])
    events, _ = post(dev, referer="http://localhost:8731/?variante=b")
    assert "".join(e["text"] for e in events if e["type"] == "delta").strip() == LONG.strip()
    assert question_log.list_entries() == [] and dev.client.calls


@pytest.mark.parametrize("query", ["variante=a", "variante=x", "variante=bc", ""])
def test_dev_other_values_serve_a(dev, query):
    serve(dev, "a", [("text", LONG)])
    events, _ = post(dev, referer=f"http://localhost:8731/?{query}")
    assert dev.client.calls == [] and [e["answer"] for e in events if e["type"] == "answer"] == [A_TEXT]


def test_dev_variante_is_ignored_when_the_switch_is_off(dev):
    dev.monkeypatch.setenv("ANSWER_VARIANTS_ENABLED", "")
    serve(dev, "a", [("text", LONG)])
    post(dev, referer="http://localhost:8731/?variante=b")
    assert dev.client.calls == []


def test_production_ignores_the_variante_parameter(env):
    serve(env, "a", [("text", LONG)])
    post(env, referer="https://x.example.org/?variante=b")
    assert env.client.calls == []


# --- Handoff und visible text ---

def test_handoff_drops_images_of_web_cards_of_b_and_c(env):
    web_card = {
        "chunk_id": "web:abc", "source_id": "web:abc", "title": "T", "url": REAL, "position": 0, "text": "",
        "is_web_fallback": True, "images": [{"src": OG, "alt": "x"}],
    }
    turn = {"question": "F?", "answer": "A [1].", "sources": [web_card]}
    r = env.client_http.post("/api/conversation-handoff", json={"history": [turn]})
    assert r.status_code == 200
    history, _cid = conversation_handoff.pop(r.json()["token"])
    assert history[0]["sources"][0]["images"] == []


@pytest.mark.parametrize("raw,final,expected", [
    ("Siehe [Buch](https://de.example.org/Foo_(Buch)) ok", False, "Siehe Buch ok"),
    ("Text [Der Art", False, "Text "),
    ("Text [Der Artikel](https://x.org/a", False, "Text "),
    ("Text [Der Artikel]", False, "Text "),
    ("Text [1]", False, "Text "),
    ("Text [1] mehr", False, "Text [1] mehr"),
    ("Text [Der Art", True, "Text [Der Art"),
    ("Ende [bild:1.1]  ", False, "Ende "),
    ("Ende [bil", False, "Ende "),
    ("A\x07B", False, "AB"),
    ("  Anfang", False, "Anfang"),
    ("Satz [1].\n\n---QUOTES---\n[1]: \"x\"", False, "Satz [1].\n\n"),
    ("Satz [1].\n\n---QUO", False, "Satz [1].\n\n"),
    ("Satz [1].\n\n--", False, "Satz [1].\n\n"),
    ("Satz [1].\n\n---QUOTES---\n[1]: \"x\"", True, "Satz [1].\n\n"),
])
def test_visible_variant_text(raw, final, expected):
    assert varianten_stream.visible_variant_text(raw, [1], final=final) == expected


# --- Fehler-Check: Abbruch in der Endphase, Marker, Fallback-Fehler, Sprache ---

SHORT = "Eine kurze Antwort unter dreihundert Zeichen."


@pytest.mark.parametrize("lines", [1, 2, 3])  # Rest-delta, sources, answer
def test_closing_in_the_final_phase_still_logs_text_letter_meta_and_starts_the_background(env, lines):
    serve(env, "b", [("text", SHORT)])
    args = gen_args(env)
    gen = routes_ask._ask_stream("b", **args)
    got = [json.loads(next(gen))["type"] for _ in range(lines)]
    assert got == ["delta", "sources", "answer"][:lines]
    gen.close()
    e = question_log.get_entry(args["log_id"])
    assert e["answer"] == SHORT and e["variants"]["b"] == SHORT and e["variant"] == "B"
    assert e["variant_meta"]["b"]["status"] == "ok"
    assert [b[-1] for b in env.bg] == ["ac"]


def test_closing_at_the_error_event_still_logs_and_starts_the_background(env):
    serve(env, "b", [("text", LONG)], stop="max_tokens")
    args = gen_args(env)
    gen = routes_ask._ask_stream("b", **args)
    assert json.loads(next(gen))["type"] == "delta" and json.loads(next(gen))["type"] == "error"
    gen.close()
    e = question_log.get_entry(args["log_id"])
    assert e["variant"] == "B" and e["variant_meta"]["b"]["status"] == "max_tokens"
    assert [b[-1] for b in env.bg] == ["ac"]


def test_no_topic_marker_after_the_first_delta_is_never_sent_and_ends_in_an_error(env):
    serve(env, "c", [("text", LONG), ("text", " [[KEIN"), ("text", "_BEZUG]]")])
    events, body = post(env)
    assert "KEIN_BEZUG" not in body and "[[" not in "".join(e.get("text", "") for e in events)
    assert types(events)[-1] == "error" and "answer" not in types(events)


def test_a_failing_after_a_fallback_still_writes_the_fallback_meta_and_letter_a(env):
    def broken(*a, **kw):
        raise RuntimeError("A kaputt")
        yield

    env.monkeypatch.setattr(llm, "stream_answer_question", broken)
    serve(env, "b", [("text", "Kurz.")], stop="refusal")
    events, _ = post(env)
    assert types(events)[-1] == "error"
    e = entry()
    assert e["variant"] == "A" and e["variant_meta"]["b"]["fallback_from"] == "b"


def test_without_log_id_the_served_letter_is_a(env):
    env.monkeypatch.setattr(question_log, "log_question", lambda *a, **kw: None)
    serve(env, "b", [("text", LONG)])
    events, _ = post(env)
    assert env.client.calls == [] and [e["answer"] for e in events if e["type"] == "answer"] == [A_TEXT]


@pytest.mark.parametrize("letter", ["b", "c"])
def test_sources_event_and_done_agree_in_length_order_and_ids_for_the_client_history(env, letter):
    # question.js hängt done-Daten per Position an die Quellen des sources-Events (Idee 6293338a).
    serve(env, letter, [("search",), ("text", LONG + f" Siehe [Der Artikel]({REAL}) [1].")])
    events, _ = post(env)
    early = next(e["sources"] for e in events if e["type"] == "sources")
    done = next(e["sources"] for e in events if e["type"] == "done")
    assert [s["chunk_id"] for s in early] == [s["chunk_id"] for s in done]
    assert all(s["url"] == d["url"] for s, d in zip(early, done))


# --- Idee 9f755652: Version der Anweisung im Log ---

def test_chat_answer_a_logs_prompt_version_with_variants_on_and_off(env):
    env.monkeypatch.setattr(routes_ask.prompt_tuning, "text", lambda k, state, lang: ("Stimme", 2))
    serve(env, "a")
    post(env)
    assert entry()["prompts"] == {"a": 2}


def test_chat_answer_a_without_stored_version_logs_none_not_a_number(env):
    env.monkeypatch.setenv("ANSWER_VARIANTS_ENABLED", "")
    serve(env, "a")
    post(env)
    assert entry()["prompts"] == {"a": None}


def test_served_b_logs_its_prompt_version(env):
    real = routes_varianten.prompt_tuning.text
    env.monkeypatch.setattr(
        routes_varianten.prompt_tuning, "text", lambda k, state, lang: ("SKILL-B", 4) if k == "b" else real(k, state, lang)
    )
    serve(env, "b", [("text", LONG)])
    post(env)
    assert entry()["prompts"]["b"] == 4


# --- Idee 01a4f0bd: zitierte Quellen im Log ---

def _highlights(env, passages=("Text eins.",)):
    env.monkeypatch.setattr(main_module, "_compute_occurrence_highlights", lambda a, docs, q: [list(passages) for _ in docs])


def _logged(e, key):
    return (e.get("variant_sources") or {}).get(key)


def test_chat_a_logs_its_cited_sources_with_highlights_under_a(env):
    _highlights(env)
    env.monkeypatch.setattr(llm, "stream_answer_question", lambda *a, **kw: iter(["Das stimmt [1]."]))
    serve(env, "a")
    post(env)
    (s,) = _logged(entry(), "a")
    assert s["title"] == "Quelle Eins" and s["text"] == "Text eins." and s["highlighted_texts"] == ["Text eins."]
    assert isinstance(s["images"], list) and set(entry()["variant_sources"]) == {"a"}


def test_chat_a_after_a_fallback_logs_sources_only_under_a(env):
    _highlights(env)
    env.monkeypatch.setattr(llm, "stream_answer_question", lambda *a, **kw: iter(["Das stimmt [1]."]))
    env.picked = "b"
    env.client.next = RuntimeError("API weg")
    post(env)
    assert set(entry()["variant_sources"]) == {"a"} and _logged(entry(), "a")[0]["text"] == "Text eins."


def test_chat_b_logs_corpus_and_web_cards_in_the_number_order_of_the_text(env):
    serve(env, "b", [("search",), ("text", LONG + f" Das [1] und [Der Artikel]({REAL}).")])
    post(env)
    sources = _logged(entry(), "b")
    assert [s["source_id"] == "s1" or s["is_web_fallback"] for s in sources] == [True, True]
    assert sources[0]["chunk_id"] == "c1" and sources[1]["url"] == REAL and sources[1]["text"] == ""


def test_chat_c_logs_only_web_cards_from_number_one(env):
    serve(env, "c", [("search",), ("text", LONG + f" [Q]({REAL}).")])
    post(env)
    (s,) = _logged(entry(), "c")
    assert s["url"] == REAL and s["is_web_fallback"] is True and "a" not in entry()["variant_sources"]


def test_chat_c_shows_numbers_and_logs_the_cited_passage(env):
    stream = ScriptStream([("search",), ("text", LONG + " Belegt.")])
    stream.current_message_snapshot.content[-1].citations = [
        SimpleNamespace(type="web_search_result_location", url=REAL, cited_text="Die zitierte Stelle")]
    serve(env, "c")
    env.client.next = stream
    events, _ = post(env)
    answer = next(e for e in events if e["type"] == "answer")["answer"]
    (card,) = next(e for e in events if e["type"] == "done")["sources"]
    assert answer.endswith("Belegt [1].") and card["highlighted_texts"] == ["Die zitierte Stelle"]
    (s,) = _logged(entry(), "c")
    assert s["text"] == "Die zitierte Stelle" and s["highlighted_texts"] == ["Die zitierte Stelle"]


def test_chat_b_client_gone_after_an_ok_result_still_logs_the_sources(env):
    serve(env, "b", [("text", SHORT + " [1]")])
    args = gen_args(env)
    gen = routes_ask._ask_stream("b", **args)
    assert json.loads(next(gen))["type"] == "delta"
    gen.close()  # Client weg, bevor die Quellen kamen
    e = question_log.get_entry(args["log_id"])
    assert e["variant_meta"]["b"]["status"] == "ok" and e["variant_sources"]["b"][0]["chunk_id"] == "c1"


def test_chat_logs_only_the_excerpt_of_a_restricted_source_even_for_a_curator(env):
    env.monkeypatch.setattr(main_module, "_load_sources", lambda: {"s1": {"restricted": True}})
    _highlights(env, ("Die Stelle.", "Zweite.", "Dritte."))
    env.monkeypatch.setattr(llm, "stream_answer_question", lambda *a, **kw: iter(["Das stimmt [1]."]))
    args = gen_args(env, can_view_full_text=True)
    list(routes_ask._ask_stream("a", **args))
    (s,) = _logged(question_log.get_entry(args["log_id"]), "a")
    assert s["text"] == "Die Stelle. … Zweite." and s["highlighted_texts"] == ["Die Stelle.", "Zweite."]
    assert "Text eins." not in json.dumps(question_log.get_entry(args["log_id"])["variant_sources"])


def test_a_failing_log_sources_never_stops_the_chat_answer(env):
    env.monkeypatch.setattr(routes_varianten, "log_sources", lambda *a, **kw: 1 / 0)
    serve(env, "a")
    events, _ = post(env)
    assert types(events)[-1] == "done" and entry()["variants"]["a"] == A_TEXT
    serve(env, "b", [("text", LONG + " [1]")])
    events, _ = post(env)
    assert types(events)[-1] == "done"


def test_chat_without_variants_or_log_writes_no_sources(env):
    env.monkeypatch.setenv("ANSWER_VARIANTS_ENABLED", "")
    serve(env, "a")
    post(env)
    assert "variant_sources" not in entry()
