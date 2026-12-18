"""Idee 01a4f0bd: zitierte Quellen je Antwortvariante im Fragen-Log und in /api/answer-review/next (WP1)."""
import json

import pytest
from fastapi.testclient import TestClient

from app import main as main_module  # zuerst: sonst zirkulärer Import über routes_ask
from app import auth, question_log, ratelimit, retrieval, routes_varianten, users

REVIEWER = "pruefer@test.local"


@pytest.fixture(autouse=True)
def _isolate(tmp_path, monkeypatch):
    monkeypatch.setattr(question_log, "QUESTION_LOG_FILE", tmp_path / "question_log.json")
    monkeypatch.setattr(users, "USERS_FILE", tmp_path / "users.json")
    monkeypatch.setenv("ANSWER_VARIANTS_ENABLED", "true")
    monkeypatch.setattr(ratelimit, "_request_log", {})
    monkeypatch.setattr(question_log, "REVIEW_QUIET", question_log.timedelta.min)
    monkeypatch.setattr(main_module, "_load_sources", lambda: SOURCES)


SOURCES = {
    "s1": {"summary_de": "Zusammenfassung DE", "summary_en": "Summary EN", "summary_ai_generated_de": False},
    "s2": {"restricted": True, "summary_de": "geheim"},
}


def src(i=1, **over):
    d = {"source_id": f"s{i}", "title": f"Titel {i}", "authors": ["A"], "date": "2020", "url": f"https://x.example/{i}",
         "is_web_fallback": False, "images": [{"src": "x"}], "text": f"Volltext {i}", "chunk_id": f"c{i}",
         "highlighted_texts": [f"Stelle {i}"], "listen_url": None, "url_reachable": True, "text_lang": "de",
         "title_en": None, "summary": "NICHT SPEICHERN"}
    d.update(over)
    return d


def seed(sources=None, texts=("Antwort [1] AAA", "Antwort BBB", "Antwort CCC"), conv=None, first=True):
    entry_id = question_log.log_question("Frage", conv, first=first)
    question_log.set_variants(entry_id, dict(zip("abc", texts)), sources=sources)
    return entry_id


def raw(entry_id):
    return next(e for e in question_log.list_entries() if e["id"] == entry_id)


@pytest.fixture
def http():
    return TestClient(main_module.app)


def as_reviewer(http):
    users.invite_user(REVIEWER, users.ANTWORT_PRUEFER, invited_by="test")
    http.cookies.set(auth.SESSION_COOKIE_NAME, auth.create_session_token(REVIEWER))


# --- Speichern ---

def test_set_variants_stores_sources_and_second_key_keeps_the_first():
    eid = seed(sources={"a": [{"title": "T"}]})
    question_log.set_variants(eid, {}, sources={"b": [{"title": "U"}]})
    assert raw(eid)["variant_sources"] == {"a": [{"title": "T"}], "b": [{"title": "U"}]}


# --- log_sources ---

def test_log_sources_has_no_images_no_summary_and_at_most_20():
    out = routes_varianten.log_sources([src(1)] * 30, "[1]")
    assert len(out) == 20
    assert all("images" not in s and "summary" not in s for s in out)


def test_log_sources_cuts_title_and_url():
    (s,) = routes_varianten.log_sources([src(1, title="T" * 500, url="https://x/" + "u" * 3000)], "[1]")
    assert len(s["title"]) == 300 and len(s["url"]) == 2000


def test_log_sources_keeps_long_text_until_6000_so_a_highlight_at_the_chunk_end_stays():
    text = "a" * 4990 + "ENDE-STELLE"
    (s,) = routes_varianten.log_sources([src(1, text=text, highlighted_texts=["ENDE-STELLE"])], "[1]")
    assert s["text"].endswith("ENDE-STELLE") and "ENDE-STELLE" in s["text"]
    (s,) = routes_varianten.log_sources([src(1, text="b" * 7000)], "[1]")
    assert len(s["text"]) == 6000


def test_log_sources_empties_text_of_uncited_sources_but_keeps_the_position():
    out = routes_varianten.log_sources([src(1), src(2, source_id="s3"), src(3, source_id="s4")], "Das [3] und [1]")
    assert [s["text"] for s in out] == ["Volltext 1", "", "Volltext 3"]
    assert [s["chunk_id"] for s in out] == ["c1", "c2", "c3"]


def test_log_sources_restricted_keeps_only_the_excerpt_and_its_passages():
    long = "x" * 400
    (s,) = routes_varianten.log_sources(
        [src(2, text="GEHEIMER VOLLTEXT", highlighted_texts=["eins", "zwei", "drei", long])], "[1]"
    )
    assert s["text"] == retrieval.restricted_excerpt(["eins", "zwei", "drei", long]) == "eins … zwei"
    assert s["highlighted_texts"] == ["eins", "zwei"] and "GEHEIMER" not in json.dumps(s)


def test_restricted_excerpt_cuts_long_passages():
    out = retrieval.restricted_excerpt(["y" * 400])
    assert out == "y" * retrieval.RESTRICTED_EXCERPT_MAX_CHARS + "…"


# --- /next ---

def next_json(http):
    return http.post("/api/answer-review/next").json()


def test_next_gives_sources_per_answer_in_the_slot_order_and_never_the_letters(http):
    as_reviewer(http)
    eid = seed(sources={k: [src(1, title=f"Quelle {k}")] for k in "abc"}, texts=("A [1]", "B [1]", "C [1]"))
    body = next_json(http)
    dumped = json.dumps(body)
    assert "order" not in dumped and "variant" not in dumped and not {"a", "b", "c"} & set(body)
    order = raw(eid)["reviews"][REVIEWER]["order"]
    for answer in body["turns"][0]["answers"]:
        letter = order[answer["slot"] - 1]
        assert set(answer) == {"slot", "text", "sources"}
        assert answer["sources"][0]["title"] == f"Quelle {letter}"


def test_next_old_entry_without_variant_sources_gives_empty_lists_and_stays_reviewable(http):
    as_reviewer(http)
    seed()
    body = next_json(http)
    assert all(a["sources"] == [] for a in body["turns"][0]["answers"])
    assert http.put(f"/api/answer-review/{body['entry_id']}", json={"ranks": {"1": 1}, "bad": []}).status_code == 200


def test_next_every_round_has_its_own_list(http):
    as_reviewer(http)
    seed(sources={k: [src(1, title="Runde1")] for k in "abc"}, conv="c" * 8)
    seed(sources={k: [src(1, title="Runde2")] for k in "abc"}, conv="c" * 8, first=False)
    turns = next_json(http)["turns"]
    assert [t["answers"][0]["sources"][0]["title"] for t in turns] == ["Runde1", "Runde2"]


def test_next_adds_the_current_summary_by_language_equal_for_all_slots(http):
    as_reviewer(http)
    seed(sources={k: [src(1, text="T")] for k in "abc"}, texts=("A [1]", "B [1]", "C [1]"))
    for lang, expected in (("de", "Zusammenfassung DE"), ("en", "Summary EN")):
        body = http.post("/api/answer-review/next", headers={"x-lang": lang}).json()
        got = [(a["sources"][0]["summary"], a["sources"][0]["summary_ai_generated"]) for a in body["turns"][0]["answers"]]
        assert got == [(expected, False if lang == "de" else True)] * 3


def test_next_source_without_entry_gets_no_summary_and_an_empty_text(http):
    as_reviewer(http)
    seed(sources={k: [src(9, source_id="weg", text="alter Text")] for k in "abc"}, texts=("A [1]", "B [1]", "C [1]"))
    (s,) = next_json(http)["turns"][0]["answers"][0]["sources"]
    assert not s["summary"] and s["text"] == ""


def test_next_checks_restricted_against_the_current_state(http, monkeypatch):
    as_reviewer(http)
    stored = src(1, text="VOLLTEXT-WAR-FREI", highlighted_texts=["eins", "zwei", "drei"])
    seed(sources={k: [stored] for k in "abc"}, texts=("A [1]", "B [1]", "C [1]"))
    monkeypatch.setattr(main_module, "_load_sources", lambda: {"s1": {"restricted": True}})
    (s,) = next_json(http)["turns"][0]["answers"][0]["sources"]
    assert s["text"] == "eins … zwei" and s["highlighted_texts"] == ["eins", "zwei"]


def test_next_turns_web_links_into_numbers_after_the_corpus_sources(http):
    as_reviewer(http)
    web = src(5, source_id="web:abc", chunk_id="web:abc", url="https://web.example/a", text="", is_web_fallback=True)
    other = src(6, source_id="uuid-ohne-prefix", chunk_id="k2", is_web_fallback=True)  # Web-Fallback-Chunk im Korpus
    text = "Siehe [Der Artikel](https://web.example/a) und [Fremd](https://fremd.example/)."
    seed(sources={k: [src(1), other, web] for k in "abc"}, texts=(text, text, text))
    answer = next_json(http)["turns"][0]["answers"][0]
    assert answer["text"] == "Siehe Der Artikel [3] und [Fremd](https://fremd.example/)."


def test_next_c_links_start_at_one(http):
    as_reviewer(http)
    web = src(5, source_id="web:abc", chunk_id="web:abc", url="https://web.example/a", text="", is_web_fallback=True)
    seed(sources={k: [web] for k in "abc"}, texts=("Mehr bei [Der Artikel](https://web.example/a).",) * 3)
    assert next_json(http)["turns"][0]["answers"][0]["text"] == "Mehr bei Der Artikel [1]."


def test_next_without_answer_text_or_links_changes_nothing(http):
    as_reviewer(http)
    seed(sources={k: [src(1)] for k in "abc"}, texts=("Nur Text",) * 3)
    assert next_json(http)["turns"][0]["answers"][0]["text"] == "Nur Text"


# --- Admin ---

def test_admin_question_log_routes_do_not_output_variant_sources(http):
    users.invite_user("admin@test.local", users.SYSTEM_ADMIN, invited_by="test")
    http.cookies.set(auth.SESSION_COOKIE_NAME, auth.create_session_token("admin@test.local"))
    eid = seed(sources={k: [src(1)] for k in "abc"})
    for body in (http.get("/api/question-log").json(), [http.get(f"/api/question-log/{eid}").json()]):
        assert "variant_sources" not in json.dumps(body) and "Volltext 1" not in json.dumps(body)


# --- Fehler-Check ---

def test_log_sources_group_marker_cites_every_number():
    out = routes_varianten.log_sources([src(1), src(2, source_id="s3"), src(3, source_id="s4")], "Aussage [1, 2].")
    assert [s["text"] for s in out] == ["Volltext 1", "Volltext 2", ""]


def test_log_sources_uncited_source_has_no_highlights():
    out = routes_varianten.log_sources([src(1), src(2, source_id="s3")], "Nur [1].")
    assert out[0]["highlighted_texts"] == ["Stelle 1"] and out[1]["highlighted_texts"] == []


def test_next_deleted_source_leaks_no_passage_and_is_marked(http):
    as_reviewer(http)
    stored = src(9, source_id="weg", text="alter Text", highlighted_texts=["GEHEIME-PASSAGE"])
    seed(sources={k: [stored] for k in "abc"}, texts=("A [1]", "B [1]", "C [1]"))
    body = next_json(http)
    (s,) = body["turns"][0]["answers"][0]["sources"]
    assert s["deleted"] is True and s["highlighted_texts"] == [] and s["title"] == "Titel 9"
    assert "GEHEIME-PASSAGE" not in json.dumps(body)


def test_next_broken_stored_source_gives_200_and_an_empty_list(http):
    as_reviewer(http)
    seed(sources={k: [{"title": "T"}] for k in "abc"})
    r = http.post("/api/answer-review/next")
    assert r.status_code == 200
    assert all(a["sources"] == [] for a in r.json()["turns"][0]["answers"])


def test_next_sets_restricted_from_the_current_source_entry_not_from_the_log(http, monkeypatch):
    # Idee daea2459: Der Eintrag im Log trägt kein restricted; geschützt gilt, was jetzt in den Quellen steht.
    as_reviewer(http)
    seed(sources={k: [src(1, text="T"), src(2, text="U")] for k in "abc"}, texts=("A [1][2]", "B [1][2]", "C [1][2]"))
    monkeypatch.setattr(main_module, "_load_sources", lambda: {"s1": {"summary_de": "x"}, "s2": {"restricted": True}})
    first, second = next_json(http)["turns"][0]["answers"][0]["sources"]
    assert first["restricted"] is False and second["restricted"] is True


def test_next_deleted_source_is_not_restricted_but_marked_deleted(http):
    as_reviewer(http)
    seed(sources={k: [src(9, source_id="weg", text="alt")] for k in "abc"}, texts=("A [1]", "B [1]", "C [1]"))
    (s,) = next_json(http)["turns"][0]["answers"][0]["sources"]
    assert s["deleted"] is True and s["restricted"] is False
