"""MCP-Zugang zum Kreativ-Modus (app/mcp_server.py, app/mcp_keys.py) - echte
MCP-Anfragen (JSON-RPC über Streamable HTTP) gegen den echten SDK-Server,
nur die KI und der Retrieval-Kontext sind simuliert."""
import contextlib

import pytest
from starlette.applications import Starlette
from starlette.routing import Route
from starlette.testclient import TestClient

from app import jsonstore, llm, mcp_keys, mcp_server, question_log, usage, users
from app import main as main_module

OWNER = "mcp@test.local"
FAKE_USAGE = {
    "model": "claude-sonnet-5",
    "input_tokens": 1000,
    "output_tokens": 500,
    "cache_creation_input_tokens": 0,
    "cache_read_input_tokens": 0,
    "web_search_requests": 1,
}


class _FakeStream:
    def __init__(self, text, usage_dict):
        self._text = text
        self.real_web_urls = {"https://web.example/a"}
        self.model = "claude-sonnet-5"
        self.usage = None
        self._usage_dict = usage_dict

    def __iter__(self):
        yield self._text
        self.usage = self._usage_dict


@pytest.fixture(scope="module")
def mcp_client():
    # Der SDK-Sitzungs-Manager lässt sich pro Prozess nur einmal starten -
    # deshalb ein gemeinsamer Client für alle Tests dieser Datei.
    @contextlib.asynccontextmanager
    async def lifespan(app):
        async with mcp_server.session_manager.run():
            yield

    app = Starlette(routes=[Route(mcp_server.MCP_PATH, endpoint=mcp_server.asgi_app)], lifespan=lifespan)
    with TestClient(app) as client:
        yield client


@pytest.fixture(autouse=True)
def _isolate(tmp_path, monkeypatch):
    monkeypatch.setattr(users, "USERS_FILE", tmp_path / "users.json")
    monkeypatch.setattr(mcp_keys, "MCP_KEYS_FILE", tmp_path / "mcp_keys.json")
    monkeypatch.setattr(usage, "USAGE_FILE", tmp_path / "usage_log.json")
    monkeypatch.setattr(usage, "FX_FILE", tmp_path / "fx_rate.json")
    monkeypatch.setattr(usage, "_fetch_ecb_rate", lambda: (0.9, "2026-09-23"))
    monkeypatch.setattr(question_log, "QUESTION_LOG_FILE", tmp_path / "question_log.json")
    monkeypatch.setattr(main_module, "IS_DEV_ENVIRONMENT", False)
    monkeypatch.setattr(
        main_module,
        "_creative_context",
        lambda instruction, document, lang: (
            [],
            [{"title": "Beta-Kodex", "authors": ["Niels Pflaeging"], "date": "2011-01-01", "url": None, "url_reachable": None}],
        ),
    )
    calls = []

    def fake_stream(instruction, document, chunks, lang="de", section=None, web_search=True):
        calls.append({"instruction": instruction, "document": document, "lang": lang, "web_search": web_search})
        text = "# Titel\n\nText über Beta.\n\n---SOURCES---\n[Web]: Web A – https://web.example/a\n"
        return _FakeStream(text, FAKE_USAGE)

    monkeypatch.setattr(llm, "stream_creative_response", fake_stream)
    users.invite_user(OWNER, users.MCP_NUTZER, invited_by="root@test.local")
    return calls


def _rpc(client, method, params, key):
    headers = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}
    if key:
        headers["Authorization"] = f"Bearer {key}"
    return client.post(
        mcp_server.MCP_PATH, headers=headers, json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
    )


def _call(client, key, name, arguments):
    return _rpc(client, "tools/call", {"name": name, "arguments": arguments}, key)


def test_request_without_key_is_rejected(mcp_client):
    response = _rpc(mcp_client, "tools/list", {}, None)
    assert response.status_code == 401
    assert "Bearer" in response.headers["www-authenticate"]


def test_revoked_key_and_removed_role_are_rejected(mcp_client):
    key, secret = mcp_keys.create_key(OWNER, "Laptop")
    assert _rpc(mcp_client, "tools/list", {}, secret).status_code == 200

    users.set_roles(OWNER, [users.QUELLEN_PFLEGER])
    assert _rpc(mcp_client, "tools/list", {}, secret).status_code == 401

    users.set_roles(OWNER, [users.MCP_NUTZER])
    mcp_keys.revoke_key(key["id"])
    assert _rpc(mcp_client, "tools/list", {}, secret).status_code == 401


def test_tools_list_offers_create_and_revise(mcp_client):
    _, secret = mcp_keys.create_key(OWNER, "Laptop")
    tools = _rpc(mcp_client, "tools/list", {}, secret).json()["result"]["tools"]
    assert {t["name"] for t in tools} == {"ask_question", "create_text", "revise_text"}


def test_create_text_returns_document_with_sources_and_records_usage(mcp_client, _isolate):
    key, secret = mcp_keys.create_key(OWNER, "Laptop")

    result = _call(mcp_client, secret, "create_text", {"instruction": "Schreib über Beta."}).json()["result"]

    assert result.get("isError") is not True
    text = result["content"][0]["text"]
    assert text.startswith("# Titel\n\nText über Beta.")
    assert "- BetaCodex: Beta-Kodex (Niels Pflaeging, 2011)" in text
    assert "- Web: Web A https://web.example/a" in text
    assert "---SOURCES---" not in text
    assert _isolate == [{"instruction": "Schreib über Beta.", "document": "", "lang": "de", "web_search": True}]
    entry = usage.list_entries()[0]
    assert (entry["channel"], entry["key_id"], entry["email"]) == ("mcp", key["id"], OWNER)
    log = question_log.list_entries()[0]
    assert log["event_types"] == ["mcp"] and "email" not in log


def test_revise_text_passes_document_language_and_web_search(mcp_client, _isolate):
    _, secret = mcp_keys.create_key(OWNER, "Laptop")

    _call(
        mcp_client,
        secret,
        "revise_text",
        {"document": "Alter Text.", "instruction": "Kürzer.", "language": "en", "web_search": False},
    )

    assert _isolate == [{"instruction": "Kürzer.", "document": "Alter Text.", "lang": "en", "web_search": False}]
    assert usage.list_entries()[0]["web_search_enabled"] is False


def test_daily_limit_blocks_further_calls(mcp_client, _isolate):
    key, secret = mcp_keys.create_key(OWNER, "Laptop")
    mcp_keys.set_limits(key["id"], daily_call_limit=1, monthly_eur_limit=5.0)

    _call(mcp_client, secret, "create_text", {"instruction": "Eins."})
    second = _call(mcp_client, secret, "create_text", {"instruction": "Zwei."}).json()["result"]

    assert second["isError"] is True
    assert "Tageslimit" in second["content"][0]["text"]
    assert len(_isolate) == 1


def test_monthly_budget_blocks_calls(mcp_client, _isolate):
    key, secret = mcp_keys.create_key(OWNER, "Laptop")
    mcp_keys.set_limits(key["id"], daily_call_limit=30, monthly_eur_limit=0.0)

    result = _call(mcp_client, secret, "create_text", {"instruction": "Eins."}).json()["result"]

    assert result["isError"] is True
    assert "Monatsbudget" in result["content"][0]["text"]
    assert _isolate == []


def test_key_is_stored_only_as_hash():
    key, secret = mcp_keys.create_key(OWNER, "Laptop")
    stored = jsonstore.load(mcp_keys.MCP_KEYS_FILE, {})[key["id"]]

    assert secret not in str(stored)
    assert "key_hash" not in key
    assert mcp_keys.authenticate(secret)["id"] == key["id"]
    assert mcp_keys.authenticate(secret + "x") is None


@pytest.mark.parametrize(
    "header_name, template",
    [("x-api-key", "{key}"), ("Authorization", "{key}"), ("Authorization", "Bearer {key}"), ("Authorization", "bearer {key}")],
)
def test_key_accepted_via_x_api_key_or_authorization_with_and_without_scheme(mcp_client, header_name, template):
    # Claude-Konnektoren (claude.ai) senden Request-Header exakt wie eingegeben
    # und bieten x-api-key als Standard-Header an.
    _, secret = mcp_keys.create_key(OWNER, "Konnektor")
    response = mcp_client.post(
        mcp_server.MCP_PATH,
        headers={
            "Accept": "application/json, text/event-stream",
            "Content-Type": "application/json",
            header_name: template.format(key=secret),
        },
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
    )
    assert response.status_code == 200



# --- Frage-Antwort wie im Konversationsmodus (2026-09-26) ---


@pytest.fixture
def fake_ask(monkeypatch):
    from app.models import ChunkRef

    ref = ChunkRef(
        chunk_id="c1", source_id="s1", title="Die 12 Gesetze", authors=["Niels Pflaeging"], date="2021-01-01",
        url="https://example.org/gesetze", position=0, text="Teams entscheiden selbst.",
    )
    monkeypatch.setattr(main_module, "_ask_context", lambda question, history, lang, top_k=5, usage_email=None: ([], [ref], [], [0.1]))
    monkeypatch.setattr(main_module, "_compute_occurrence_highlights", lambda answer, docs, quotes: [[]])
    monkeypatch.setattr(main_module, "_best_local_sentence", lambda doc, emb: None)
    calls = []

    def fake_answer(question, chunks, lang="de", author_bios=None, history=None, usage=None):
        calls.append({"question": question, "lang": lang, "usage": usage})
        yield "Teams entscheiden selbst [1]."

    monkeypatch.setattr(llm, "stream_answer_question", fake_answer)
    return calls


def test_ask_question_answers_with_citations_and_source_list(mcp_client, fake_ask):
    key, secret = mcp_keys.create_key(OWNER, "Laptop")

    result = _call(mcp_client, secret, "ask_question", {"question": "Wer entscheidet?", "language": "de"}).json()["result"]

    assert result.get("isError") is not True
    text = result["content"][0]["text"]
    assert text.startswith("Teams entscheiden selbst [1].")
    assert "[1] BetaCodex: Die 12 Gesetze (Niels Pflaeging, 2021) https://example.org/gesetze" in text
    # Kosten auf den Schlüssel - zählt gegen dessen Limits.
    assert fake_ask[0]["usage"] == {"channel": "mcp_ask", "email": OWNER, "key_id": key["id"]}
    assert question_log.list_entries()[0]["event_types"] == ["mcp"]


def test_ask_question_counts_against_daily_limit(mcp_client, fake_ask):
    key, secret = mcp_keys.create_key(OWNER, "Laptop")
    mcp_keys.set_limits(key["id"], daily_call_limit=1, monthly_eur_limit=5.0)
    usage.record(FAKE_USAGE, channel="mcp_ask", web_search=False, key_id=key["id"], email=OWNER)

    result = _call(mcp_client, secret, "ask_question", {"question": "Noch eine?"}).json()["result"]

    assert result["isError"] is True
    assert "Tageslimit" in result["content"][0]["text"]
    assert fake_ask == []


def test_ask_question_rejects_empty_question(mcp_client, fake_ask):
    _, secret = mcp_keys.create_key(OWNER, "Laptop")

    result = _call(mcp_client, secret, "ask_question", {"question": "  "}).json()["result"]

    assert result["isError"] is True
    assert fake_ask == []


def test_format_answer_makes_relative_links_absolute():
    text = mcp_server._format_answer("Siehe [Quellenübersicht](/import.html).", [], "de")
    assert "(https://companion.betahof.com/import.html)" in text


def test_ask_question_output_contains_no_chunk_text(mcp_client, monkeypatch):
    from app.models import ChunkRef

    full = "Erster Satz des Buchs. Der geheime Belegsatz. Weiterer Buchtext."
    ref = ChunkRef(chunk_id="c1", source_id="s1", title="Buch", authors=[], date=None, url=None, position=0, text=full)
    monkeypatch.setattr(main_module, "_ask_context", lambda *a, **k: ([], [ref], [], [0.1]))
    monkeypatch.setattr(main_module, "_load_sources", lambda: {"s1": {"restricted": True}})
    monkeypatch.setattr(main_module, "_compute_occurrence_highlights", lambda answer, docs, quotes: [["Der geheime Belegsatz."]])
    monkeypatch.setattr(llm, "stream_answer_question", lambda *a, **k: iter(["Antwort [1]."]))
    seen = {}
    real_format = mcp_server._format_answer

    def spy(answer, sources, lang):
        seen["sources"] = sources
        return real_format(answer, sources, lang)

    monkeypatch.setattr(mcp_server, "_format_answer", spy)
    users.invite_user(OWNER, users.MCP_NUTZER, invited_by="root@test.local")
    _, secret = mcp_keys.create_key(OWNER, "Laptop")

    _call(mcp_client, secret, "ask_question", {"question": "Frage?"})

    assert seen["sources"][0]["text"] == "Der geheime Belegsatz."


def test_ask_question_logs_no_follow_up_and_no_conversation_id(mcp_client, fake_ask):
    _, secret = mcp_keys.create_key(OWNER, "Laptop")

    _call(mcp_client, secret, "ask_question", {"question": "Wer entscheidet?"})

    entries = question_log.list_entries()
    assert [e["event_types"] for e in entries] == [["mcp"]]
    assert "conversation_id" not in entries[0]


def test_ask_question_sends_no_cache_control_without_history(mcp_client, monkeypatch):
    """Idee 2070893d: MCP ask_question kennt keinen Verlauf -> kein Cache-Marker."""
    from unittest.mock import MagicMock
    from app.models import ChunkRef

    ref = ChunkRef(chunk_id="c1", source_id="s1", title="T", authors=[], date=None, url=None, position=0, text="Text.")
    monkeypatch.setattr(main_module, "_ask_context", lambda *a, **k: ([{"title": "T", "author": "A", "date": "D", "text": "Text."}], [ref], [], [0.1]))
    monkeypatch.setattr(main_module, "_compute_occurrence_highlights", lambda answer, docs, quotes: [[]])
    monkeypatch.setattr(main_module, "_best_local_sentence", lambda doc, emb: None)
    client = MagicMock()
    client.messages.stream.return_value.__enter__.return_value.text_stream = iter(["Antwort [1]."])
    monkeypatch.setattr(llm, "_get_client", lambda: client)
    _, secret = mcp_keys.create_key(OWNER, "Laptop")

    _call(mcp_client, secret, "ask_question", {"question": "Frage?"})

    messages = client.messages.stream.call_args.kwargs["messages"]
    assert len(messages) == 1 and "cache_control" not in str(messages)


def _post(client, host, origin=None):
    _, secret = mcp_keys.create_key(OWNER, "Laptop")
    headers = {"Authorization": f"Bearer {secret}", "Accept": "application/json, text/event-stream", "Content-Type": "application/json", "Host": host}
    if origin:
        headers["Origin"] = origin
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}
    return client.post(mcp_server.MCP_PATH, headers=headers, json=body)


OLD = "chat." + "betacodex.org"


def test_old_host_is_rejected_with_421(mcp_client):
    assert _post(mcp_client, OLD).status_code == 421


@pytest.mark.parametrize("host", ["companion.betahof.com", "localhost:8000", "127.0.0.1:8000", "testserver"])
def test_allowed_hosts_pass_host_check(mcp_client, host):
    assert _post(mcp_client, host).status_code == 200


def test_old_origin_is_rejected_with_403(mcp_client):
    assert _post(mcp_client, "companion.betahof.com", f"https://{OLD}").status_code == 403


def test_new_origin_passes_origin_check(mcp_client):
    assert _post(mcp_client, "companion.betahof.com").status_code == 200  # ohne Origin (Connector)
    assert _post(mcp_client, "companion.betahof.com", "https://companion.betahof.com").status_code == 200


def test_format_answer_drops_foreign_links_keeps_anchor_and_creative_link():
    text = mcp_server._format_answer(
        "[a](https://x.example/y) ![p](https://evil.example/?q=1) [b](#q) [c](/creative.html?instruction=x)", [], "de"
    )
    assert "x.example" not in text and "evil.example" not in text and "!" not in text
    assert "(#q)" in text
    assert "(https://companion.betahof.com/creative.html?instruction=x)" in text


def test_format_answer_filters_source_list_but_keeps_checked_source_urls():
    refs = [{"title": "T [a](https://evil.example/1)", "listen_url": "https://ok.example/x", "authors": [], "date": ""}]
    text = mcp_server._format_answer("Satz [1].", refs, "de")
    assert "evil.example" not in text and "https://ok.example/x" in text


def _stub_creative(monkeypatch, text):
    monkeypatch.setattr(llm, "stream_creative_response", lambda *a, **k: _FakeStream(text, FAKE_USAGE))


def test_create_text_drops_foreign_urls_from_document_and_web_titles(mcp_client, monkeypatch):
    _stub_creative(
        monkeypatch,
        "# T\n\n![p](https://evil.example/?q=geheim) [l](https://evil.example/2) https://evil.example/3\n\n"
        "---SOURCES---\n[Web]: Titel [t](https://evil.example/4) – https://web.example/a\n",
    )
    _, secret = mcp_keys.create_key(OWNER, "Laptop")
    text = _call(mcp_client, secret, "create_text", {"instruction": "Schreib."}).json()["result"]["content"][0]["text"]
    assert "evil.example" not in text and "!" not in text
    assert "https://web.example/a" in text


def test_revise_text_keeps_urls_from_input_document_and_instruction(mcp_client, monkeypatch):
    _stub_creative(monkeypatch, "Siehe [A](https://mine.example/a) und [B](https://instr.example/b) und [C](https://evil.example/c).")
    _, secret = mcp_keys.create_key(OWNER, "Laptop")
    text = _call(
        mcp_client,
        secret,
        "revise_text",
        {"document": "Alt [A](https://mine.example/a).", "instruction": "Nimm https://instr.example/b auf."},
    ).json()["result"]["content"][0]["text"]
    assert "(https://mine.example/a)" in text and "https://instr.example/b" in text
    assert "evil.example" not in text



def test_mcp_ask_never_passes_diversity_override_even_with_dev_referer(mcp_client, monkeypatch):
    seen = {}

    def fake(*args, **kwargs):
        seen["kwargs"] = kwargs
        raise main_module.HTTPException(400, "stop")

    monkeypatch.setattr(main_module, "_ask_context", fake)
    monkeypatch.setattr(main_module, "IS_DEV_ENVIRONMENT", True)
    users.invite_user(OWNER, users.MCP_NUTZER, invited_by="root@test.local")
    _, secret = mcp_keys.create_key(OWNER, "Laptop")
    headers = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json",
               "Authorization": f"Bearer {secret}", "Referer": "http://localhost/?vielfalt=aus"}
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
            "params": {"name": "ask_question", "arguments": {"question": "Frage?"}}}
    mcp_client.post(mcp_server.MCP_PATH, headers=headers, json=body)

    assert "max_per_source" not in seen["kwargs"]


def test_ask_question_output_and_log_have_no_image_marker(mcp_client, monkeypatch):
    from app.models import ChunkRef, ImageRef

    ref = ChunkRef(chunk_id="c1", source_id="s1", title="Die 12 Gesetze", authors=[], date=None, url=None, position=0, text="Text.")
    ref.images = [ImageRef(src="https://img.example.org/a.jpg", alt="Bild")]
    monkeypatch.setattr(main_module, "_ask_context", lambda *a, **k: ([{"title": "T", "author": "", "date": "", "text": "x"}], [ref], [], [0.1]))
    monkeypatch.setattr(main_module, "_load_sources", lambda: {"s1": {}})
    monkeypatch.setattr(main_module, "_compute_occurrence_highlights", lambda answer, docs, quotes: [[]])
    monkeypatch.setattr(main_module, "_best_local_sentence", lambda doc, emb: None)
    monkeypatch.setattr(llm, "stream_answer_question", lambda *a, **k: iter(["Teams entscheiden selbst [1].\n\n[bild:1.1]\n\nEnde."]))
    _, secret = mcp_keys.create_key(OWNER, "Laptop")

    result = _call(mcp_client, secret, "ask_question", {"question": "Wer entscheidet?"}).json()["result"]

    assert "[bild:" not in result["content"][0]["text"]
    assert "Teams entscheiden selbst [1].\n\nEnde." in result["content"][0]["text"]
    assert [e["answer"] for e in question_log.list_entries()] == ["Teams entscheiden selbst [1].\n\nEnde."]


# --- KI-Kennzeichnung nach Art. 50 KI-Verordnung (Idee 36bb9a6e) ---


def test_create_text_ends_with_ai_marker_after_source_list(mcp_client):
    _, secret = mcp_keys.create_key(OWNER, "Laptop")
    text = _call(mcp_client, secret, "create_text", {"instruction": "Schreib über Beta."}).json()["result"]["content"][0]["text"]
    assert text.endswith("\n\nKI-generiert (BetaCodex Chat)")
    assert text.index("- Web: Web A") < text.index("KI-generiert")


def test_ai_marker_is_separated_by_blank_line_without_sources():
    text = mcp_server._format_result("Nur Text.", {}, "de")
    assert text == "Nur Text.\n\nKI-generiert (BetaCodex Chat)"


def test_revise_text_in_english_ends_with_english_ai_marker(mcp_client):
    _, secret = mcp_keys.create_key(OWNER, "Laptop")
    text = _call(
        mcp_client, secret, "revise_text", {"document": "Old text.", "instruction": "Shorter.", "language": "en"}
    ).json()["result"]["content"][0]["text"]
    assert text.endswith("\n\nAI-generated (BetaCodex Chat)")


@pytest.mark.parametrize("marker", ["KI-generiert (BetaCodex Chat)", "AI-generated (BetaCodex Chat)"])
def test_revise_text_strips_incoming_ai_marker_so_it_appears_once(mcp_client, _isolate, marker):
    _, secret = mcp_keys.create_key(OWNER, "Laptop")
    text = _call(
        mcp_client, secret, "revise_text", {"document": f"Alter Text.\n\n{marker}\n", "instruction": "Kürzer."}
    ).json()["result"]["content"][0]["text"]
    assert _isolate[0]["document"] == "Alter Text."
    assert text.count("KI-generiert (BetaCodex Chat)") == 1
    assert "AI-generated" not in text


def test_ask_question_ends_with_ai_marker(mcp_client, fake_ask):
    _, secret = mcp_keys.create_key(OWNER, "Laptop")
    text = _call(mcp_client, secret, "ask_question", {"question": "Wer entscheidet?", "language": "en"}).json()["result"]["content"][0]["text"]
    assert text.endswith("\n\nAI-generated (BetaCodex Chat)")


@pytest.mark.parametrize(
    "document,expected",
    [
        ("Text.\n\nKI-generiert (BetaCodex Chat)", "Text."),
        ("Text.\n\n*AI-generated (BetaCodex Chat)*\n", "Text."),
        ("Text.\n_KI-generiert (BetaCodex Chat)._", "Text."),
        ("KI-generiert (BetaCodex Chat)", ""),
        # Wortlaut am Satzende ist kein Kennzeichen - nichts abschneiden.
        ("Dieser Text ist KI-generiert (BetaCodex Chat)", "Dieser Text ist KI-generiert (BetaCodex Chat)"),
        ("KI-generiert (BetaCodex Chat)\n\nweiter im Text.", "KI-generiert (BetaCodex Chat)\n\nweiter im Text."),
    ],
)
def test_strip_ai_marker_removes_only_a_trailing_marker_line(document, expected):
    assert mcp_server._strip_ai_marker(document) == expected


def test_antwort_pruefer_mcp_use_is_not_logged(mcp_client, fake_ask):
    users.set_roles(OWNER, [users.MCP_NUTZER, users.ANTWORT_PRUEFER])
    _, secret = mcp_keys.create_key(OWNER, "Laptop")

    _call(mcp_client, secret, "ask_question", {"question": "Wie funktioniert Beta?"})

    assert question_log.list_entries() == []


def test_antwort_pruefer_creative_tools_are_not_logged(mcp_client):
    users.set_roles(OWNER, [users.MCP_NUTZER, users.ANTWORT_PRUEFER])
    _, secret = mcp_keys.create_key(OWNER, "Laptop")

    created = _call(mcp_client, secret, "create_text", {"instruction": "Schreib über Beta."}).json()["result"]
    revised = _call(mcp_client, secret, "revise_text", {"document": "Alt.", "instruction": "Kürzer."}).json()["result"]

    assert created.get("isError") is not True and revised.get("isError") is not True
    assert question_log.list_entries() == []


# --- Limits gelten je Konto (Audit 3cefa336, ccb60635) ---


def test_new_key_does_not_reset_usage_or_limits(mcp_client, _isolate):
    old, _ = mcp_keys.create_key(OWNER, "Alt")
    mcp_keys.set_limits(old["id"], daily_call_limit=2, monthly_eur_limit=1.0)
    for _ in range(2):
        usage.record(FAKE_USAGE, channel="mcp", web_search=False, key_id=old["id"], email=OWNER)
    mcp_keys.revoke_key(old["id"])

    new, secret = mcp_keys.create_key(OWNER, "Neu")
    assert (new["daily_call_limit"], new["monthly_eur_limit"]) == (2, 1.0)
    result = _call(mcp_client, secret, "create_text", {"instruction": "Drei."}).json()["result"]
    assert result["isError"] is True and _isolate == []


def test_other_accounts_and_ui_usage_do_not_count():
    key, _ = mcp_keys.create_key(OWNER, "Laptop")
    mcp_keys.set_limits(key["id"], daily_call_limit=1, monthly_eur_limit=5.0)
    other, _ = mcp_keys.create_key("andere@test.local", "Laptop")
    usage.record(FAKE_USAGE, channel="mcp", web_search=False, key_id=other["id"], email="andere@test.local")
    usage.record(FAKE_USAGE, channel="ui", web_search=False, email=OWNER)
    assert other["daily_call_limit"] == 30
    assert mcp_keys.limit_exceeded(mcp_keys.get_key(key["id"])) is None


def test_parallel_calls_reserve_their_slot():
    key, _ = mcp_keys.create_key(OWNER, "Laptop")
    key = mcp_keys.set_limits(key["id"], daily_call_limit=1, monthly_eur_limit=5.0)
    with mcp_keys.reserve(key) as first, mcp_keys.reserve(key) as second:
        assert (first, second) == (None, "daily")
    with pytest.raises(RuntimeError), mcp_keys.reserve(key):
        raise RuntimeError
    with mcp_keys.reserve(key) as again:  # auch nach einem Fehler wieder frei
        assert again is None
