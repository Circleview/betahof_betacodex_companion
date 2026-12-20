"""Idee bb299e7a: tools/testdaten_server.py startet die echte App mit erfundenen Daten, nie mit data/."""
from pathlib import Path

from fastapi.testclient import TestClient

from app import main  # zuerst: sonst zirkulärer Import über routes_ask
from tools import testdaten_server as ts

REPO_DATA = Path(main.__file__).resolve().parent.parent / "data"


def _setup(tmp_path, monkeypatch):
    monkeypatch.setenv("ANSWER_VARIANTS_ENABLED", "true")
    ts.isolate(tmp_path, monkeypatch.setattr)
    ts.as_admin(monkeypatch.setattr)
    return ts.seed()


def test_isolate_moves_every_data_path_of_the_app_into_the_temp_dir(tmp_path, monkeypatch):
    before = {(m, n) for m, n, _ in ts.data_paths()}
    assert {("app.question_log", "QUESTION_LOG_FILE"), ("app.main", "SOURCES_FILE"), ("app.users", "USERS_FILE"),
            ("app.audit", "AUDIT_LOG_FILE"), ("app.terms", "TERMS_FILE")} <= before
    ts.isolate(tmp_path, monkeypatch.setattr)
    assert ts.data_paths() == []
    assert (tmp_path / "pdfs").is_dir() and main.SOURCES_FILE == tmp_path / "sources.json"


def test_seed_gives_a_log_entry_with_sources_and_a_reviewable_conversation(tmp_path, monkeypatch):
    eid = _setup(tmp_path, monkeypatch)
    http = TestClient(main.app)
    detail = http.get(f"/api/question-log/{eid}").json()
    assert {k: len(v) for k, v in detail["variant_sources"].items()} == {"a": 2, "b": 3, "c": 1}
    deleted = [s for s in detail["variant_sources"]["b"] if s.get("deleted")]
    assert len(deleted) == 1 and deleted[0]["text"] == ""
    review = http.post("/api/answer-review/next").json()
    assert review["entry_id"] == eid and all(a["sources"] for a in review["turns"][0]["answers"])


def test_seed_has_an_old_entry_without_sources(tmp_path, monkeypatch):
    _setup(tmp_path, monkeypatch)
    http = TestClient(main.app)
    entries = http.get("/api/question-log").json()
    entries = entries if isinstance(entries, list) else entries["entries"]
    old = next(e for e in entries if e["text"] == ts.OLD_QUESTION)
    assert not http.get(f"/api/question-log/{old['id']}").json().get("variant_sources")


def test_port_of_the_real_instances_is_refused():
    for port in ("8000", "8001", "8799x"):
        try:
            ts.parse_args(["--port", port])
        except SystemExit:
            continue
        raise AssertionError(port)
    assert ts.parse_args(["--port", "8812"]).port == 8812
