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

def test_log_sources_keeps_images_no_summary_and_at_most_20():
    out = routes_varianten.log_sources([src(1)] * 30, "[1]")
    assert len(out) == 20
    assert all(s["images"] == [{"src": "x"}] and "summary" not in s for s in out)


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

def as_role(http, role, email="x@test.local"):
    users.invite_user(email, role, invited_by="test")
    http.cookies.set(auth.SESSION_COOKIE_NAME, auth.create_session_token(email))


def as_admin(http):
    as_role(http, users.SYSTEM_ADMIN, "admin@test.local")


def detail(http, eid, lang="de"):
    return http.get(f"/api/question-log/{eid}", headers={"X-Lang": lang})


def test_admin_question_log_list_has_no_variant_sources(http):
    as_admin(http)
    seed(sources={k: [src(1)] for k in "abc"})
    body = json.dumps(http.get("/api/question-log").json())
    assert "variant_sources" not in body and "Volltext 1" not in body


def test_admin_detail_returns_sources_per_variant(http):
    as_admin(http)
    eid = seed(sources={"a": [src(1)], "b": [src(1, source_id="s1")], "c": []})
    body = detail(http, eid).json()
    vs = body["variant_sources"]
    assert [s["title"] for s in vs["a"]] == ["Titel 1"] and vs["a"][0]["text"] == "Volltext 1"
    assert vs["a"][0]["summary"] == "Zusammenfassung DE" and vs["c"] == []
    assert "NICHT SPEICHERN" not in json.dumps(body)


def test_detail_summary_follows_the_language_header(http):
    as_admin(http)
    eid = seed(sources={k: [src(1)] for k in "abc"})
    assert detail(http, eid, "en").json()["variant_sources"]["a"][0]["summary"] == "Summary EN"


@pytest.mark.parametrize("role", [users.QUELLEN_PFLEGER, users.ANTWORT_PRUEFER])
def test_detail_forbidden_for_other_roles(http, role):
    eid = seed(sources={k: [src(1)] for k in "abc"})
    as_role(http, role)
    assert detail(http, eid).status_code == 403


def test_detail_forbidden_for_guest(http):
    eid = seed(sources={k: [src(1)] for k in "abc"})
    assert detail(http, eid).status_code in (401, 403)


def test_detail_shows_the_edited_title_and_link_of_the_current_source(http, monkeypatch):
    """Nach dem Bearbeiten aus dem Fragen-Log bleibt der neue Titel auch nach dem Neuladen stehen."""
    monkeypatch.setattr(main_module, "_load_sources", lambda: {"s1": {
        "title": "Neuer Titel", "authors": ["B"], "url": None, "title_en": "New title"}})
    as_admin(http)
    eid = seed(sources={k: [src(1)] for k in "abc"})
    s = detail(http, eid).json()["variant_sources"]["a"][0]
    assert (s["title"], s["authors"], s["url"], s["title_en"]) == ("Neuer Titel", ["B"], None, "New title")
    assert s["date"] == "2020" and s["text"] == "Volltext 1"  # fehlt im Eintrag: Stand im Log


def test_detail_deleted_source_has_no_text_and_is_marked(http):
    as_admin(http)
    eid = seed(sources={k: [src(9, source_id="weg", text="alter Text", highlighted_texts=["GEHEIME-PASSAGE"])] for k in "abc"})
    r = detail(http, eid)
    s = r.json()["variant_sources"]["b"][0]
    assert s["deleted"] is True and s["text"] == "" and s["highlighted_texts"] == []
    assert "GEHEIME-PASSAGE" not in r.text and "alter Text" not in r.text


def test_soft_deleted_source_shows_no_text_in_detail_and_review(http, monkeypatch):
    """Löschen setzt nur deleted_at, der Eintrag bleibt in sources.json stehen."""
    monkeypatch.setattr(main_module, "_load_sources", lambda: {"s1": {**SOURCES["s1"], "deleted_at": "2026-12-20T00:00:00+00:00"}})
    eid = seed(sources={k: [src(1)] for k in "abc"})
    as_admin(http)
    d = detail(http, eid)
    as_reviewer(http)
    n = next_json(http)
    for body, s in ((d.text, d.json()["variant_sources"]["a"][0]), (json.dumps(n), n["turns"][0]["answers"][0]["sources"][0])):
        assert s["deleted"] is True and s["text"] == "" and s["summary"] is None
        assert "Volltext 1" not in body and "Stelle 1" not in body


def test_next_shows_the_current_title_and_ai_flags(http, monkeypatch):
    monkeypatch.setattr(main_module, "_load_sources", lambda: {"s1": {"title": "Neuer Titel", "title_en": "New", "title_en_ai_generated": False}})
    as_reviewer(http)
    seed(sources={k: [src(1)] for k in "abc"})
    s = next_json(http)["turns"][0]["answers"][0]["sources"][0]
    assert s["title"] == "Neuer Titel" and s["title_en"] == "New" and s["title_en_ai_generated"] is False


def test_detail_restricted_source_only_cut(http):
    as_admin(http)
    long = "Wort " * 400
    eid = seed(sources={k: [src(2, text=long, highlighted_texts=["Stelle 2"])] for k in "abc"}, texts=("A [1]",) * 3)
    s = detail(http, eid).json()["variant_sources"]["a"][0]
    assert s["restricted"] is True and long not in s["text"]


def test_detail_broken_source_set_keeps_answer_readable_without_raw_data(http):
    as_admin(http)
    eid = seed(sources={k: [{"title": "T", "text": "ROHDATEN-GEHEIM"}] for k in "abc"}, texts=("Antwort A", "B", "C"))
    r = detail(http, eid)
    assert r.status_code == 200 and r.json()["variants"]["a"] == "Antwort A"
    assert r.json()["variant_sources"]["a"] == [] and "ROHDATEN-GEHEIM" not in r.text


def test_detail_old_entry_without_variant_sources(http):
    as_admin(http)
    eid = question_log.log_question("Alt", None, first=True)
    r = detail(http, eid)
    assert r.status_code == 200 and not r.json().get("variant_sources")


def test_detail_web_link_becomes_number_in_answer_and_variants_alike(http):
    as_admin(http)
    web = src(5, source_id="web:abc", chunk_id="web:abc", url="https://web.example/a", text="", is_web_fallback=True)
    text = "Mehr bei [Der Artikel](https://web.example/a)."
    eid = seed(sources={k: [web] for k in "abc"}, texts=(text,) * 3)
    question_log.set_answer(eid, text, "a")
    body = detail(http, eid).json()
    assert all(v == "Mehr bei Der Artikel [1]." for v in body["variants"].values())
    assert body["answer"] == "Mehr bei Der Artikel [1]."


def test_detail_played_answer_converts_with_sources_of_played_variant(http):
    as_admin(http)
    web = src(5, source_id="web:abc", chunk_id="web:abc", url="https://web.example/a", text="", is_web_fallback=True)
    text = "Mehr bei [Der Artikel](https://web.example/a)."
    eid = seed(sources={"a": [src(1)], "b": [web], "c": [src(1)]}, texts=("x", text, "z"))
    question_log.set_answer(eid, text, "b")
    assert detail(http, eid).json()["answer"] == "Mehr bei Der Artikel [1]."


def test_detail_does_not_change_the_stored_entry(http):
    as_admin(http)
    web = src(5, source_id="web:abc", chunk_id="web:abc", url="https://web.example/a", text="", is_web_fallback=True)
    eid = seed(sources={k: [web, src(9, source_id="weg")] for k in "abc"}, texts=("[L](https://web.example/a)",) * 3)
    before = json.dumps(raw(eid), sort_keys=True)
    detail(http, eid)
    assert json.dumps(raw(eid), sort_keys=True) == before


def test_detail_has_no_reviews_or_reviewer_mails(http):
    as_admin(http)
    eid = seed(sources={k: [src(1)] for k in "abc"})
    r = detail(http, eid)
    assert "reviews" not in r.json() and "pruefer@" not in r.text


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


# --- Bilder wie im Chat (v0.129.3) ---

IMG = {"src": "https://img.example/1.png", "alt": "Schaubild", "page": None}
IMG2 = {**IMG, "src": "https://img.example/2.png"}


def test_images_and_marker_reach_detail_and_review_but_not_the_plain_answer(http):
    text = "Vorher [1]\n\n[bild:1.1]\n\nNachher"
    eid = question_log.log_question("Frage", None, first=True)
    question_log.set_answer(eid, text, served="a")
    question_log.set_variants(eid, {"b": "B [1]", "c": "C [1]"}, sources={k: [src(1, images=[IMG])] for k in "abc"})
    assert raw(eid)["answer"] == "Vorher [1]\n\nNachher"  # Feedback-Abgleich bleibt
    as_admin(http)
    body = detail(http, eid).json()
    assert body["answer"] == body["variants"]["a"] == text
    assert body["variant_sources"]["a"][0]["images"] == [IMG]
    as_reviewer(http)
    answers = next_json(http)["turns"][0]["answers"]
    assert text in [a["text"] for a in answers] and all(a["sources"][0]["images"] == [IMG] for a in answers)


def test_images_of_deleted_sources_are_hidden_and_restricted_ones_limited_to_one(http):
    as_admin(http)
    eid = seed(sources={"a": [src(9, source_id="weg", images=[IMG])], "b": [src(2, images=[IMG, IMG2])], "c": []})
    vs = detail(http, eid).json()["variant_sources"]
    assert vs["a"][0]["images"] == [] and vs["b"][0]["images"] == [IMG]


def _old(**over):
    s = src(1, **over)
    del s["images"]
    return s


def test_old_entries_without_stored_images_take_them_from_the_source(http, monkeypatch):
    item = {"kind": "url", "url": IMG["src"], "alt": "Schaubild"}
    monkeypatch.setattr(routes_varianten.vectorstore, "get_chunk_metadatas",
                        lambda ids: {"c1": {"source_id": "s1", "images_json": json.dumps([item])}})
    as_admin(http)
    eid = seed(sources={k: [_old()] for k in "abc"})
    assert detail(http, eid).json()["variant_sources"]["a"][0]["images"] == [IMG]


def test_failing_image_lookup_keeps_sources_and_text(http, monkeypatch):
    monkeypatch.setattr(routes_varianten.vectorstore, "get_chunk_metadatas", lambda ids: 1 / 0)
    as_admin(http)
    eid = seed(sources={k: [_old()] for k in "abc"})
    s = detail(http, eid).json()["variant_sources"]["a"][0]
    assert s["images"] == [] and s["text"] == "Volltext 1"
