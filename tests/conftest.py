import pytest

from app import extraction, image_review, llm, prompt_tuning, source_discovery, source_tracking, summarization, usage, vectorstore


# 2026-09-26: Kostenmessung läuft an allen Claude-/TTS-/Transkriptions-
# Aufrufen - in Tests nie in die echte data/usage_log.json schreiben und
# nie den Wechselkurs aus dem Netz holen.
@pytest.fixture(autouse=True)
def _isolate_usage_log(tmp_path, monkeypatch):
    monkeypatch.setattr(usage, "USAGE_FILE", tmp_path / "usage_log.json")
    monkeypatch.setattr(usage, "FX_FILE", tmp_path / "fx_rate.json")
    monkeypatch.setattr(usage, "_fetch_ecb_rate", lambda: (0.9, "2026-01-01"))


# Idee ec21da55: Quellen-Zähler nie in die echte data/ schreiben.
@pytest.fixture(autouse=True)
def _isolate_source_tracking(tmp_path, monkeypatch):
    monkeypatch.setattr(source_tracking, "FILE", tmp_path / "source_tracking.json")


@pytest.fixture(scope="session", autouse=True)
def _shared_vectorstore_client(tmp_path_factory):
    """Fix (2026-08-25, siehe ausführlicher Kommentar in app/vectorstore.py:
    _get_client()): DB_PATH einmal für die gesamte Session auf ein festes
    Verzeichnis setzen, damit vectorstore._client (ein nativer
    chromadb.PersistentClient) über alle Tests hinweg EIN EINZIGES Mal
    erzeugt und wiederverwendet wird, statt pro Test neu (das kostete
    zuletzt tausende nie freigegebene Betriebssystem-Threads). Isolation
    zwischen Tests kommt seitdem nicht mehr über einen eigenen DB_PATH pro
    Test, sondern über einen eigenen Collection-Namen (siehe client-Fixture
    unten)."""
    vectorstore.DB_PATH = tmp_path_factory.mktemp("shared_chroma")


# 2026-11-19: die KI-Bildprüfung läuft nach jedem Import mit Bildern - in
# Tests nie Anthropic aufrufen (None = "später erneut versuchen").
@pytest.fixture(autouse=True)
def _no_image_review_api(monkeypatch):
    monkeypatch.setattr(image_review, "review_image", lambda *args, **kwargs: None)


# Idee dce2e57f: nie die echte Anthropic-API aus Tests erreichen. Tests, die
# einen Client brauchen, ersetzen den Getter selbst (patch/monkeypatch).
def _no_real_client(*args, **kwargs):
    raise RuntimeError("Test ruft die echte API auf - Client im Test ersetzen")


@pytest.fixture(autouse=True)
def _no_real_anthropic_client(monkeypatch):
    for module, name in (
        (llm, "_get_client"),
        (source_discovery, "_get_client"),
        (summarization, "_get_client"),
        (image_review, "_get_client"),
        (extraction, "_get_anthropic_client"),
    ):
        monkeypatch.setattr(module, name, _no_real_client)


# Idee 6293338a: das Experiment lost die ausgespielte Variante je Konversation. Bestehende
# Tests erwarten A; wer die Ausspielung prüft, setzt REAL_PICK = True im Modul und lost selbst.
@pytest.fixture(autouse=True)
def _variante_a_by_default(request, monkeypatch):
    if getattr(request.module, "REAL_PICK", False):
        return
    from app import main  # noqa: F401  (zuerst: sonst zirkulärer Import über routes_ask)
    from app import varianten_rollout

    monkeypatch.setattr(varianten_rollout, "pick", lambda conversation_id: "a", raising=False)


# Idee 9f755652: Prompt-Versionen/-Feedback nie aus der echten data/ lesen oder dorthin schreiben.
@pytest.fixture(autouse=True)
def _isolate_prompt_tuning(tmp_path, monkeypatch):
    monkeypatch.setattr(prompt_tuning, "VERSIONS_FILE", tmp_path / "prompt_versions.json")
    monkeypatch.setattr(prompt_tuning, "FEEDBACK_FILE", tmp_path / "prompt_feedback.json")


# Idee daea2459: Übersetzungs-Cache nie in die echte data/ schreiben (Import nach main: sonst zirkulär).
@pytest.fixture(autouse=True)
def _isolate_chunk_translation(tmp_path, monkeypatch):
    from app import main  # noqa: F401
    from app import chunk_translation

    monkeypatch.setattr(chunk_translation, "FILE", tmp_path / "chunk_translations.json")
    monkeypatch.setattr(chunk_translation, "_mem", {"key": None, "data": {}})


# Budget-Meldung: in Tests nie eine Mail auslösen und nie in die echte data/ schreiben.
@pytest.fixture(autouse=True)
def _isolate_budget_alerts(tmp_path, monkeypatch):
    from app import main  # noqa: F401
    from app import varianten_rollout

    monkeypatch.setattr(varianten_rollout, "BUDGET_ALERTS_FILE", tmp_path / "variant_budget_alerts.json")
    monkeypatch.delenv("SYSTEM_ADMIN_EMAIL", raising=False)


# Idee 3b23b0e1 (DNS-Rebinding-Pinning): Verbindungen laufen seit dem Fix über
# extraction._connect. Standard in Tests: sofort verweigern, damit kein Test
# das echte Netz erreicht. Tests mit lokalem Testserver überschreiben das.
@pytest.fixture(autouse=True)
def _no_real_network_connect(monkeypatch):
    def refuse(*args, **kwargs):
        raise ConnectionRefusedError("Test-Sperre: keine echten Netzverbindungen")

    monkeypatch.setattr(extraction, "_connect", refuse, raising=False)
