"""Idee c17c5b0f: Endpunkte /api/costs/variants (JSON) und /api/costs/variants.csv, nur System-Admin."""
import csv
import io
import re
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

from app import main as main_module  # zuerst: sonst zirkulärer Import über routes_ask
from app import auth, question_log, ratelimit, usage, users

ADMIN, PFLEGER = "admin@test.local", "pfl@test.local"
MONTH = datetime.now(timezone.utc).strftime("%Y-%m")
HEADER = ["date", "variant", "model", "status", "cost_eur", "seconds", "avg_rank", "bad_count"]
MODELS = {"claude-haiku-4-5-20251001", "claude-sonnet-5-5", "claude-opus-5-5"}
STATUSES = {"ok", "error", "aborted", "no_topic", "skipped_budget", "skipped_busy", "waiting", "running"}
NUMBER = re.compile(r"^\d+(\.\d+)?$")


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(users, "USERS_FILE", tmp_path / "users.json")
    monkeypatch.setattr(question_log, "QUESTION_LOG_FILE", tmp_path / "question_log.json")
    monkeypatch.setattr(usage, "USAGE_FILE", tmp_path / "usage_log.json")
    monkeypatch.setattr(usage, "FX_FILE", tmp_path / "fx.json")
    monkeypatch.setattr(usage, "_fetch_ecb_rate", lambda: (0.9, "2026-09-23"))
    monkeypatch.setattr(ratelimit, "_request_log", {})
    monkeypatch.setattr(auth, "_consumed_jti", {})
    monkeypatch.setattr(auth, "_JTI_FILE", tmp_path / "jti.json")
    # Ohne .env (CI) ist das Login-Cookie "secure" und geht über http://testserver nicht mit.
    monkeypatch.setattr(main_module, "IS_DEV_ENVIRONMENT", True)

    def login(email, role):
        client = TestClient(main_module.app)
        users.invite_user(email, role, invited_by="test")
        token = auth.create_magic_link_token(email, auth.LOGIN_LINK_MAX_AGE_SECONDS)
        client.get(f"/api/auth/verify?token={token}", follow_redirects=False)
        return client

    return login


def seed_entry():
    """Eine Frage mit Kosten (exakte Tokens 7341/2917), einer vollständigen Bewertung, Prüfer-Mail."""
    entry_id = question_log.log_question("GEHEIMFRAGE zum Kodex")
    meta = {"status": "ok", "model": "claude-sonnet-5-5", "cost_eur": 0.12345, "cost_usd": 0.1372, "seconds": 12.46,
            "incomplete": False, "input_tokens": 7341, "output_tokens": 2917, "web_search_requests": 1,
            "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0}
    question_log.set_variants(
        entry_id, {k: f"GEHEIMTEXT {k}" for k in "abc"},
        meta={"a": {**meta, "model": "claude-haiku-4-5-20251001"}, "b": meta, "c": {**meta, "model": "claude-opus-5-5", "cost_eur": None, "cost_usd": None}},
    )
    entries = question_log._load()
    next(e for e in entries if e["id"] == entry_id)["reviews"] = {
        "pruefer@test.local": {"order": list("bac"), "ranks": {"1": 1, "2": 2}, "bad": [3], "updated_at": "2026-01-01T00:00:00+00:00"}
    }
    question_log._save(entries)
    return entry_id


@pytest.mark.parametrize("path", ["/api/costs/variants", "/api/costs/variants.csv"])
def test_only_system_admin_may_read(env, path):
    assert TestClient(main_module.app).get(path).status_code == 403
    assert env(PFLEGER, users.QUELLEN_PFLEGER).get(path).status_code == 403
    assert env("ua@test.local", users.USER_ADMIN).get(path).status_code == 403
    assert env(ADMIN, users.SYSTEM_ADMIN).get(path).status_code == 200


@pytest.mark.parametrize("path", ["/api/costs/variants", "/api/costs/variants.csv"])
@pytest.mark.parametrize("month", ["2026-12\n", "kaputt", "2026-1", "2026-12-01"])
def test_bad_month_is_400(env, path, month):
    assert env(ADMIN, users.SYSTEM_ADMIN).get(path, params={"month": month}).status_code == 400


def test_json_gives_stats_for_the_month(env):
    seed_entry()
    body = env(ADMIN, users.SYSTEM_ADMIN).get("/api/costs/variants", params={"month": MONTH}).json()
    assert body["month"] == MONTH
    b = body["variants"]["b"]
    assert b["n_cost"] == 1 and b["n_reviews"] == 1 and b["avg_rank"] == 1 and b["win_share"] == 1
    c = body["variants"]["c"]
    assert c["unknown"] == 1 and c["bad_share"] == 1 and c["avg_rank"] == 3
    assert body["variants"]["a"]["avg_rank"] == 2


def test_default_month_is_the_current_month(env):
    seed_entry()
    assert env(ADMIN, users.SYSTEM_ADMIN).get("/api/costs/variants").json()["month"] == MONTH


def test_csv_has_one_row_per_question_and_variant_with_rounded_values(env):
    seed_entry()
    res = env(ADMIN, users.SYSTEM_ADMIN).get("/api/costs/variants.csv", params={"month": MONTH})
    assert res.headers["content-type"].startswith("text/csv")
    rows = list(csv.reader(io.StringIO(res.text)))
    assert rows[0] == HEADER and len(rows) == 4
    by_variant = {r[1]: r for r in rows[1:]}
    assert by_variant["b"][2:] == ["claude-sonnet-5-5", "ok", "0.123", "12", "1", "0"]
    assert by_variant["a"][6:] == ["2", "0"]
    assert by_variant["c"][4] == "" and by_variant["c"][6:] == ["3", "1"]  # Kosten unbekannt: leer, nicht 0


def test_csv_and_json_leak_no_texts_mails_or_ids(env):
    entry_id = seed_entry()
    admin = env(ADMIN, users.SYSTEM_ADMIN)
    for res in (admin.get("/api/costs/variants.csv"), admin.get("/api/costs/variants")):
        for forbidden in ("GEHEIM", "@", entry_id):
            assert forbidden not in res.text, forbidden


def test_csv_has_no_token_numbers_or_unrounded_costs(env):
    seed_entry()  # JSON zeigt Token nur als Monats-Durchschnitt (bei n=1 gleich dem Einzelwert), CSV nie
    text = env(ADMIN, users.SYSTEM_ADMIN).get("/api/costs/variants.csv").text
    for forbidden in ("7341", "2917", "0.1372", "0.12345", "12.46"):
        assert forbidden not in text, forbidden


def test_every_csv_cell_is_a_number_or_from_a_fixed_list(env):
    seed_entry()
    rows = list(csv.reader(io.StringIO(env(ADMIN, users.SYSTEM_ADMIN).get("/api/costs/variants.csv").text)))[1:]
    for date, variant, model, status, cost, seconds, rank, bad in rows:
        assert re.fullmatch(r"\d{4}-\d{2}-\d{2}", date) and variant in "abc" and model in MODELS and status in STATUSES
        for cell in (cost, seconds, rank, bad):
            assert cell == "" or NUMBER.match(cell), cell
