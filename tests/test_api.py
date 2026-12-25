import concurrent.futures
import json
import re
import threading
import time
import types
import uuid
from pathlib import Path

import anthropic
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from app import (
    audit,
    auth,
    author_photos,
    author_profiles,
    authors,
    captcha,
    chunking,
    conversation_handoff,
    embeddings,
    extraction,
    llm,
    mail,
    mcp_keys,
    monitoring,
    question_log,
    ratelimit,
    source_discovery,
    source_suggestions,
    source_tracking,
    summarization,
    terms,
    transcription_hints,
    tts,
    usage,
    users,
    varianten_rollout,
    vectorstore,
    web_allowlist,
    web_candidates,
    web_crawler,
    web_index,
)
from app import main as main_module

PFLEGER = "lena.pflegerin@test.local"


def login(test_client, email, role=None):
    """Loggt einen TestClient über den echten Magic-Link-Verify-Pfad ein -
    dessen Cookie-Jar merkt sich das gesetzte Session-Cookie für alle
    folgenden Requests, genau wie ein echter Browser."""
    if role:
        users.invite_user(email, role, invited_by="test-bootstrap")
    token = auth.create_magic_link_token(email, auth.LOGIN_LINK_MAX_AGE_SECONDS)
    test_client.get(f"/api/auth/verify?token={token}", follow_redirects=False)


def wait_until(predicate, timeout=5.0, interval=0.02):
    """Pollt predicate() bis True statt eine feste Wartezeit zu verstreichen
    zu lassen (Bug, 2026-08-20: ein fixes time.sleep(0.5) nach einem
    absichtlich verzögerten Hintergrund-Thread (time.sleep(0.3)) reichte auf
    einem ausgelasteten CI-Runner nicht - der eigentlich fertige Thread war
    zum Zeitpunkt der Prüfung noch nicht durchgelaufen, der Test schlug
    dadurch scheinbar zufällig fehl, obwohl das Feature selbst funktioniert.
    Reagiert auf einen schnell fertigen Thread sofort, statt immer die volle
    Wartezeit auszusitzen, und toleriert einen langsamen Runner bis zum
    timeout - die letzte, fehlschlagende Auswertung liefert dann den echten
    AssertionError samt Kontext."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return
        time.sleep(interval)
    assert predicate()


def ask_result(response):
    """Testhilfe (Backlog 2026-07-29, Streaming-Antworten): /api/ask liefert
    seitdem NDJSON (eine JSON-Zeile pro Event) statt einer einzelnen JSON-
    Antwort. Liest den kompletten Stream und baut daraus dieselbe Form nach,
    die früher response.json() lieferte ({"answer": ..., "sources": ...}),
    damit der Großteil der bestehenden Tests unverändert lesbar bleibt.
    streamed_text sammelt zusätzlich alle delta-Fragmente in Sende-
    Reihenfolge - für Tests, die gezielt das Streaming-Verhalten selbst
    prüfen (z.B. dass der ---QUOTES---Block nie an den Client geht). Der
    fertige Antworttext kommt seit Backlog 2026-07-31 in einem eigenen,
    FRÜHEREN "answer"-Event statt im "done"-Event - das trägt seitdem nur
    noch die (u.U. langsamer berechneten) Quellen/Highlights, damit z.B. der
    Vorlesen-Button auf die nicht warten muss."""
    lines = [line for line in response.text.split("\n") if line.strip()]
    events = [json.loads(line) for line in lines]
    answer_event = next(e for e in events if e["type"] == "answer")
    done = next(e for e in events if e["type"] == "done")
    streamed_text = "".join(e["text"] for e in events if e["type"] == "delta")
    return {
        "answer": answer_event["answer"],
        "sources": done["sources"],
        "streamed_text": streamed_text,
        "events": events,
    }


def creative_result(response):
    """Wie ask_result, für /api/creative (siehe dort): sammelt "delta"-
    Fragmente, liest das frühe "document"-Event und die nach
    Vertrauensstufe getrennte Quellenliste aus dem "done"-Event."""
    lines = [line for line in response.text.split("\n") if line.strip()]
    events = [json.loads(line) for line in lines]
    document_event = next(e for e in events if e["type"] == "document")
    done = next(e for e in events if e["type"] == "done")
    streamed_text = "".join(e["text"] for e in events if e["type"] == "delta")
    return {
        "document": document_event["document"],
        "sources": done["sources"],
        "streamed_text": streamed_text,
        "events": events,
    }


class _FakeCreativeStream:
    """Testhilfe: mimt app/llm.py:CreativeStream (iterierbarer Text-Delta-
    Generator + .real_web_urls + .model), ohne einen echten Anthropic-Call
    auszuführen - Standard-Mock in der client-Fixture unten."""

    def __init__(self, chunks, real_web_urls=frozenset(), model="claude-haiku-4-5-20251001", usage=None):
        self._chunks = chunks
        self.real_web_urls = real_web_urls
        self.model = model
        self.usage = usage

    def __iter__(self):
        return iter(self._chunks)


@pytest.fixture
def client(tmp_path, monkeypatch):
    # Fix (2026-08-25, Suite brauchte zuletzt ~20min statt ~1min): jede
    # TestClient(main_module.app)-Instanziierung durchläuft das echte
    # ASGI-Lifespan (siehe app/main.py:lifespan) und startet darüber
    # _start_background_workers() - 5 EWIGE "while True"-Threads (URL-
    # Gesundheits-Check, Vorschlags-Vorrat, Zusammenfassungs-Nachzug,
    # Foto-Cache, Web-Allowlist-Crawl), die nie von selbst enden. Das
    # bestehende Thread-Tracking unten (started_threads/tracking_start)
    # joint sie zwar mit Timeout, KANN sie aber nicht wirklich beenden - sie
    # laufen als Daemon-Threads einfach weiter. Bei ~350 Tests in dieser
    # Datei sammelten sich dadurch >1500 gleichzeitig laufende Threads an
    # (mit "ps -M"/"top -stats th" bestätigt), die sich gegenseitig beim
    # Zugriff auf die (pro Test frische) Chroma-Vectorstore-Instanz
    # blockierten, bis die Suite praktisch stehen blieb. Jede einzelne
    # Funktion, die _start_background_workers() aufruft, hat bereits eigene,
    # direkte Tests (_run_source_suggestion_discovery_once, _recover_
    # interrupted_*, users.ensure_bootstrap_admin in test_users.py) - der
    # Aufruf von _start_background_workers() SELBST wird nirgends geprüft,
    # kann also gefahrlos stillgelegt werden.
    monkeypatch.setattr(main_module, "_start_background_workers", lambda: None)
    monkeypatch.setattr(main_module, "DATA_DIR", tmp_path)
    monkeypatch.setattr(main_module, "SOURCES_FILE", tmp_path / "sources.json")
    monkeypatch.setattr(main_module, "PDF_DIR", tmp_path / "pdfs")
    monkeypatch.setattr(main_module, "PDF_UPLOAD_STAGING_DIR", tmp_path / "pdf_uploads")
    monkeypatch.setattr(main_module, "AUDIO_DIR", tmp_path / "audio")
    monkeypatch.setattr(main_module, "AUDIO_UPLOAD_STAGING_DIR", tmp_path / "audio_uploads")
    monkeypatch.setattr(main_module, "SOURCE_IMAGES_DIR", tmp_path / "source_images")
    monkeypatch.setattr(main_module, "IMAGE_STAGING_DIR", tmp_path / "image_staging")

    # Fix (2026-08-25): Isolation zwischen Tests jetzt über einen pro Test
    # eindeutigen Collection-Namen statt über einen eigenen DB_PATH/Client
    # (siehe _shared_vectorstore_client in conftest.py + app/vectorstore.py:
    # _get_client()) - vectorstore._client bleibt für die gesamte Session
    # bestehen, nur _collection/_web_collection werden zurückgesetzt, damit
    # get_or_create_collection() für DIESEN Test eine frische, leere
    # Collection auf dem gemeinsamen Client öffnet.
    unique_suffix = uuid.uuid4().hex
    monkeypatch.setattr(vectorstore, "COLLECTION_NAME", f"test_{unique_suffix}")
    monkeypatch.setattr(vectorstore, "WEB_FALLBACK_COLLECTION_NAME", f"test_web_{unique_suffix}")
    monkeypatch.setattr(vectorstore, "_collection", None)
    monkeypatch.setattr(vectorstore, "_web_collection", None)
    monkeypatch.setattr(web_allowlist, "WEB_ALLOWLIST_FILE", tmp_path / "web_allowlist.json")
    monkeypatch.setattr(web_index, "WEB_INDEX_FILE", tmp_path / "web_index.json")
    monkeypatch.setattr(web_candidates, "WEB_CANDIDATES_FILE", tmp_path / "web_candidates.json")
    monkeypatch.setattr(
        source_suggestions, "SOURCE_SUGGESTIONS_FILE", tmp_path / "source_suggestions.json"
    )
    monkeypatch.setattr(
        source_suggestions,
        "SOURCE_SUGGESTION_WEIGHTS_FILE",
        tmp_path / "source_suggestion_weights.json",
    )
    # POST /api/web-allowlist stößt seit dem Sofort-Crawl-Fix einen echten
    # Hintergrund-Thread an (_index_new_web_allowlist_entry in app/main.py).
    # Der eigentliche Crawl läuft seit dem Unterprozess-Fix (manche Websites
    # hängen sonst unbegrenzt in einem Python-Thread, siehe app/web_crawler.py-
    # Kommentar) nicht mehr in-process, sondern über
    # main_module._run_web_crawl_subprocess() - genau DAS wird hier gemockt,
    # nicht mehr web_crawler.index_entry direkt (das läuft ja jetzt im
    # Kindprozess, den ein Mock von index_entry im Testprozess gar nicht mehr
    # erreichen würde). Ohne dieses Mock würde JEDER Test, der einen
    # Allowlist-Eintrag über die API anlegt, einen echten Unterprozess mit
    # echter Netzwerkanfrage auslösen - langsam, flaky und im Extremfall ein
    # Risiko für echte Produktionsdaten, genau wie beim Audio-Transkriptions-
    # Vorfall vom 2026-07-28 (siehe Kommentar weiter unten). Tests, die den
    # Sofort-Crawl selbst gezielt prüfen, überschreiben dieses Mock lokal.
    monkeypatch.setattr(main_module, "_run_web_crawl_subprocess", lambda entry_id, url_prefix, max_pages: 0)

    # Der tägliche Vorschlags-Vorrat-Worker (_run_source_suggestion_discovery_once
    # via _run_periodic) läuft seit seiner Einführung sofort einmal beim Start jedes echten
    # ASGI-Prozesses (_start_background_workers), also auch bei JEDER
    # TestClient(main_module.app)-Instanziierung hier. _run_source_suggestion_
    # discovery_once() bricht nur ab, wenn der Vorrat schon SOURCE_SUGGESTION_
    # QUEUE_TARGET (100) erreicht hat - bei einem frischen tmp_path ist der
    # Vorrat aber immer leer, ruft also bei praktisch jedem einzelnen Test
    # echte, kostenpflichtige Anthropic-Websuche-Aufrufe auf (discover_by_topic
    # läuft sogar unabhängig von vorhandenen Autor:innen). Das machte die
    # gesamte Suite real netzwerkabhängig und massiv langsam. Tests, die
    # dieses Verhalten selbst gezielt prüfen, überschreiben diese Mocks lokal.
    monkeypatch.setattr(source_discovery, "discover_by_author", lambda author, known, excluded: [])
    monkeypatch.setattr(source_discovery, "discover_by_topic", lambda seed, known, excluded: [])

    # Sicherheitsnetz (Vorfall 2026-08-23: der Vorschlags-Worker oben hat
    # unbemerkt bei praktisch jedem Test eine echte, kostenpflichtige
    # Anthropic-Anfrage ausgelöst, weil ein einzelner Aufrufpfad ungemockt
    # blieb). Statt darauf zu vertrauen, dass jede Funktion, die intern einen
    # Anthropic-Client braucht (app/extraction.py, app/summarization.py,
    # app/llm.py, app/source_discovery.py - alle über ein lazygecachtes
    # `_client = anthropic.Anthropic()`), einzeln gemockt wird, blockiert
    # dies den echten Client-Konstruktor selbst: ein fehlender Mock führt
    # dadurch zu einem sofortigen, lauten Testfehler statt einer stillen,
    # echten (langsamen/teuren) Netzwerkanfrage. Tests, die eine dieser
    # Funktionen gezielt prüfen, mocken ohnehin schon den jeweiligen
    # `_get_client`/`_get_anthropic_client` und rufen den echten Konstruktor
    # dadurch nie auf - für sie ändert dieses Sicherheitsnetz nichts.
    def _fail_on_real_anthropic_client(*args, **kwargs):
        raise RuntimeError(
            "Echter anthropic.Anthropic()-Client in einem Test angefordert - "
            "fehlt ein Mock für die aufrufende Funktion? (siehe Kommentar in "
            "der client-Fixture, Vorfall 2026-08-23)"
        )

    monkeypatch.setattr(anthropic, "Anthropic", _fail_on_real_anthropic_client)

    # Dasselbe Sicherheitsnetz für OpenAI (app/extraction.py: Audio-
    # Transkription/PDF-Vision) - ein fehlender Mock würde hier sonst nicht
    # nur eine echte Anfrage auslösen, sondern zusätzlich in
    # _transcribe_chunk_with_retries auf einen (bei fehlendem/ungültigem
    # API-Key wahrscheinlichen) Fehler mit bis zu 30+90 Sekunden echtem
    # time.sleep() zwischen den Wiederholungen laufen - genau das hat die
    # Suite bei mehreren betroffenen Tests spürbar über Minuten verlangsamt.
    # extraction.py bindet die Klasse per "from openai import OpenAI" lokal
    # (nicht per "import openai" + spätem Attributzugriff wie beim
    # Anthropic-Fall oben) - gepatcht werden muss deshalb der lokale Name
    # extraction.OpenAI, nicht openai.OpenAI.
    def _fail_on_real_openai_client(*args, **kwargs):
        raise RuntimeError(
            "Echter openai.OpenAI()-Client in einem Test angefordert - fehlt "
            "ein Mock für die aufrufende Funktion? (siehe Kommentar in der "
            "client-Fixture, Vorfall 2026-08-23)"
        )

    monkeypatch.setattr(extraction, "OpenAI", _fail_on_real_openai_client)

    monkeypatch.setattr(authors, "AUTHORS_FILE", tmp_path / "authors.json")
    monkeypatch.setattr(author_profiles, "AUTHOR_PROFILES_FILE", tmp_path / "author_profiles.json")
    monkeypatch.setattr(author_photos, "AUTHOR_PHOTOS_DIR", tmp_path / "author_photos")
    monkeypatch.setattr(author_photos, "MANIFEST_FILE", tmp_path / "author_photos" / "_manifest.json")
    # PUT /api/authors/{name} stößt seit dem Foto-Cache-Fix (2026-08-23) bei
    # geänderter photo_url einen echten Hintergrund-Thread an (siehe
    # update_author_profile in app/main.py), der die URL herunterlädt - ohne
    # dieses Mock würde JEDER Test, der eine photo_url setzt, eine echte
    # Netzwerkanfrage auslösen (langsam/flaky). Tests, die das Caching selbst
    # gezielt prüfen, überschreiben dieses Mock lokal.
    monkeypatch.setattr(author_photos, "cache_photo", lambda name, url: False)
    # PUT /api/sources/{id} stößt seit dem Auto-Übersetzungs-Fix (2026-08-23)
    # bei jeder gesetzten summary einen echten Hintergrund-Übersetzungs-
    # Aufruf an (_translate_summary_background in app/main.py) - ohne dieses
    # Mock würde JEDER Test, der eine Quelle mit summary speichert, eine
    # echte Anthropic-Anfrage auslösen. Tests, die die Übersetzung selbst
    # gezielt prüfen, überschreiben dieses Mock lokal.
    monkeypatch.setattr(summarization, "translate_summary", lambda text, target_lang="de": "")
    # SSRF-Schutz (2026-09-23, app/extraction.py: _assert_safe_url) löst seit
    # dem Security-Fix jeden Hostnamen per echtem DNS auf, bevor eine URL
    # abgerufen wird (looks_like_pdf/download_pdf_bytes/looks_like_audio/
    # download_audio_bytes, ausgelöst z.B. bei JEDEM add_source() mit einer
    # url - siehe _sync_pdf_file_from_url/_sync_audio_file_from_url oben in
    # app/main.py). Ohne dieses Mock würde ein Grossteil der Tests hier
    # (die eine fiktive "https://example.org"-URL verwenden, ohne
    # looks_like_pdf/looks_like_audio selbst zu mocken) eine echte
    # Netzwerkanfrage auslösen. Liefert eine öffentliche Test-IP für JEDEN
    # Hostnamen; Tests, die das SSRF-Schutzverhalten selbst prüfen,
    # überschreiben dieses Mock lokal mit einer privaten/internen IP.
    # WICHTIG: patcht extraction._getaddrinfo (eigene, separat mockbare
    # Referenz), NICHT extraction.socket.getaddrinfo direkt - Letzteres wäre
    # dasselbe geteilte socket-Modul, das auch urllib.request.urlopen()
    # intern für die ECHTE Verbindung nutzt, und würde dadurch jede in
    # diesen Tests verwendete (teils frei erfundene, real nicht existierende)
    # Domain plötzlich auf eine echte IP auflösen und einen echten, an dieser
    # IP scheiternden/hängenden Verbindungsversuch auslösen (siehe
    # ausführlicher Kommentar bei _getaddrinfo in app/extraction.py).
    monkeypatch.setattr(
        extraction,
        "_getaddrinfo",
        lambda host, *args, **kwargs: [(2, 1, 6, "", ("93.184.216.34", 0))],
    )
    monkeypatch.setattr(users, "USERS_FILE", tmp_path / "users.json")
    monkeypatch.setattr(terms, "TERMS_FILE", tmp_path / "terms.json")
    monkeypatch.setattr(audit, "AUDIT_LOG_FILE", tmp_path / "audit_log.json")
    monkeypatch.setattr(question_log, "QUESTION_LOG_FILE", tmp_path / "question_log.json")
    monkeypatch.setattr(usage, "USAGE_FILE", tmp_path / "usage_log.json")
    monkeypatch.setattr(usage, "FX_FILE", tmp_path / "fx_rate.json")
    monkeypatch.setattr(usage, "_fetch_ecb_rate", lambda: (0.9, "2026-09-23"))
    monkeypatch.setattr(mcp_keys, "MCP_KEYS_FILE", tmp_path / "mcp_keys.json")

    monkeypatch.setattr(embeddings, "embed_passages", lambda texts: [[1.0, 0.0] for _ in texts])
    monkeypatch.setattr(embeddings, "embed_query", lambda text: [1.0, 0.0])
    # Performance-Fix (Backlog 2026-07-31): Satz-Embeddings für lokales
    # Highlighting werden serverweit über einen Text-Hash gecacht (siehe
    # _CHUNK_SENTENCE_EMBEDDING_CACHE in app/main.py) - der Cache lebt
    # modulweit und würde sonst über Tests hinweg bestehen bleiben.
    monkeypatch.setattr(main_module, "_CHUNK_SENTENCE_EMBEDDING_CACHE", {})
    # /api/ask ruft seit dem Streaming-Umbau (Backlog 2026-07-29)
    # stream_answer_question statt answer_question auf - der Mock muss ein
    # Iterable liefern (wie der echte Generator), kein fertiges String.
    monkeypatch.setattr(
        llm,
        "stream_answer_question",
        lambda question, chunks, lang="de", author_bios=None, history=None, **kwargs: iter(["Testantwort [1]."]),
    )
    # /api/creative (Kreativ-Modus, 2026-08-26) - Standard-Mock analog zu
    # stream_answer_question oben, liefert ein CreativeStream-förmiges
    # Objekt (siehe _FakeCreativeStream) statt eines echten Anthropic-Calls.
    monkeypatch.setattr(
        llm,
        "stream_creative_response",
        lambda instruction, document, chunks, lang="de", section=None, **kwargs: _FakeCreativeStream(["Testdokument."]),
    )
    monkeypatch.setattr(
        summarization,
        "generate_bilingual_summary",
        lambda text, *_known_terms: {
            "de": {"summary": "", "key_terms": []},
            "en": {"summary": "", "key_terms": []},
        },
    )
    # Das Standard-Mock oben liefert absichtlich ein leeres Ergebnis - das
    # loest seit dem Retry-Fix (2026-08-03, siehe _generate_summary_with_
    # retries in app/main.py) mehrere Versuche mit echtem time.sleep()
    # dazwischen aus. Ohne dies wuerde JEDER Test, der eine Quelle anlegt,
    # durch die Test-Suite hindurch spuerbar langsamer werden.
    monkeypatch.setattr(main_module, "SUMMARY_RETRY_DELAY_SECONDS", 0)
    # Idee 134c868a: Sprach-/Titelerkennung läuft nach jeder Zusammenfassung und
    # im täglichen Nachzug - Standard-Mock ohne KI-Aufruf. Tests dazu
    # überschreiben ihn lokal.
    monkeypatch.setattr(
        summarization, "detect_source_language", lambda title, text, known_lang=None: {"text_lang": None, "title_en": None}
    )
    # Ohne dieses Mock würde jede neue Person beim Import einen echten
    # API-Call für die automatische Vita auslösen (Backlog: "jede:r Autor:in
    # soll von Anfang an eine Vita haben"). Tests, die dieses Verhalten
    # gezielt prüfen, überschreiben das Mock lokal.
    monkeypatch.setattr(summarization, "generate_author_bio", lambda name, texts, lang="de": "")

    # /api/ask ist durch Rate-Limiting + Captcha-Prüfung abgesichert - für die
    # meisten Tests hier standardmäßig deaktiviert, damit sie sich weiterhin
    # nur um ihr jeweiliges Verhalten kümmern müssen. Eigene Tests für das
    # Schutzverhalten selbst überschreiben diese Mocks gezielt.
    monkeypatch.setattr(captcha, "verify_turnstile_token", lambda token, remote_ip=None: True)
    monkeypatch.setattr(ratelimit, "_request_log", {})
    monkeypatch.setattr(ratelimit, "_char_log", {})
    monkeypatch.setattr(conversation_handoff, "_store", {})
    monkeypatch.setattr(auth, "_consumed_jti", {})
    monkeypatch.setattr(auth, "_JTI_FILE", tmp_path / "consumed_jti.json")
    # TestClient spricht "http://testserver" - ein "Secure"-Cookie würde vom
    # Cookie-Jar sonst nie zurückgeschickt, der Login-Test-Client bliebe
    # scheinbar ausgeloggt.
    monkeypatch.setattr(main_module, "IS_DEV_ENVIRONMENT", True)

    # add_source() startet für "langsame" Importe (siehe SLOW_IMPORT_TIMEOUT_SECONDS)
    # einen ECHTEN Hintergrund-Thread (_finish_synchronous_import), der nach
    # done_event.set() noch die Zusammenfassung anstößt. Ohne das folgende
    # Tracking+Join könnte so ein Thread noch laufen, wenn monkeypatch am
    # Testende SOURCES_FILE/DATA_DIR/... wieder auf die ECHTEN Produktionspfade
    # zurücksetzt - der Thread würde dann versehentlich in die echten
    # Nutzerdaten schreiben. Genau das ist bei der Entwicklung eines
    # Concurrency-Tests real passiert (2026-07-28, sources.json verlor dabei
    # den Großteil seines Inhalts). Deshalb: JEDEN in diesem Test gestarteten
    # Thread einsammeln und vor dem restlichen Teardown fertig werden lassen.
    started_threads: list[threading.Thread] = []
    original_thread_start = threading.Thread.start

    def tracking_start(self):
        started_threads.append(self)
        return original_thread_start(self)

    monkeypatch.setattr(threading.Thread, "start", tracking_start)

    # Root-Cause der (bis hierhin nur teilweise behobenen) CI-Flakiness
    # (2026-09-23): done_event.set() in _finish_synchronous_import feuert
    # BEWUSST, BEVOR die (potenziell mehrere Sekunden dauernde)
    # Zusammenfassung/Schlagwort-Registrierung läuft (siehe dortiger
    # Kommentar - in Produktion soll die add_source-Antwort darauf nicht
    # warten). add_source() kehrt also zurück, WÄHREND der Hintergrund-
    # Thread noch bis zu _generate_summary_background()/_register_all_terms()
    # weiterläuft. Tests, die direkt danach sources.json/terms.json lesen
    # oder überschreiben, rasten dadurch mit genau diesem Thread - das
    # Tracking+Join unten griff bisher nur beim TEARDOWN, also erst NACH dem
    # eigentlichen Testkörper, und konnte diese Race INNERHALB eines
    # einzelnen Tests nicht verhindern. Jeder HTTP-Aufruf über den
    # Test-Client wartet deshalb jetzt zusätzlich direkt danach auf alle
    # WÄHREND dieses einen Aufrufs neu gestarteten Threads, bevor die
    # Kontrolle an den Testkörper zurückgeht - macht jeden Test
    # deterministisch, ohne die Produktionslogik (die bewusst NICHT wartet)
    # anzufassen.
    def _wrap_client_with_thread_wait(test_client: TestClient) -> None:
        original_request = test_client.request
        # Opt-out für die wenigen Tests, die GENAU dieses asynchrone
        # Verhalten selbst gezielt prüfen (z.B. "Antwort kommt zurück,
        # während die Zusammenfassung noch läuft") - für die wäre das
        # automatische Warten unten kontraproduktiv, es würde exakt den
        # Zwischenzustand verstecken, den der Test sehen will. Per Test
        # lokal auf False setzen (siehe test_add_source_stays_in_progress_
        # until_summary_generated & Co.), sonst bleibt es aktiv.
        test_client.wait_for_background_threads = True

        def waiting_request(*args, **kwargs):
            if not test_client.wait_for_background_threads:
                return original_request(*args, **kwargs)
            before = len(started_threads)
            response = original_request(*args, **kwargs)
            for t in started_threads[before:]:
                t.join(timeout=15)
                if t.is_alive():
                    raise AssertionError(
                        f"Hintergrund-Thread '{t.name}' (target={getattr(t, '_target', None)!r}) "
                        "lief nach einem Test-Client-Aufruf noch - fehlt ein Mock für eine "
                        "externe/langsame Operation?"
                    )
            return response

        test_client.request = waiting_request

    # Standard-Testrolle: Quellen-Pfleger:in, damit bestehende Tests nicht jeden
    # Request einzeln einloggen müssen.
    test_client = TestClient(main_module.app)
    login(test_client, PFLEGER, users.QUELLEN_PFLEGER)
    _wrap_client_with_thread_wait(test_client)
    yield test_client

    # Fix (2026-09-23, Root-Cause der CI-Flakiness bei terms.json/sources.json-
    # Tests): ein join(timeout=10) OHNE Prüfung des Ergebnisses ließ einen zu
    # langsamen Daemon-Thread einfach weiterlaufen - main_module.SOURCES_FILE/
    # terms.TERMS_FILE werden aber dynamisch beim tatsächlichen Dateizugriff
    # gelesen, nicht beim Thread-Start eingefroren. Ist ein Thread beim
    # Timeout noch nicht fertig, hat pytest beim nächsten Test die Pfade
    # längst per monkeypatch auf einen NEUEN tmp_path umgebogen - der stille
    # Straggler schreibt dann in die Dateien eines völlig anderen,
    # nachfolgenden Tests. Genau das erklärte die zufälligen, nur in CI
    # auftretenden Fehlschläge rund um die geteilte Registry.
    # Fix: statt zu hoffen, dass 10s reichen, wird hier hart geprüft - jeder
    # Thread bekommt grosszügige 15s (mehr als genug für die in dieser
    # Fixture durchgängig gemockten, eigentlich instantanen Operationen),
    # danach schlägt der Test LAUT fehl statt den Straggler unbemerkt in
    # künftige Tests durchsickern zu lassen. Bewusst kein Join ohne Timeout
    # (t.join() ohne Argument) - das würde die Suite bei einem echten Bug
    # (z.B. fehlender Mock, der eine Endlosschleife/einen hängenden
    # Netzwerkaufruf auslöst) für immer blockieren, statt sichtbar zu
    # scheitern.
    straggler_names = []
    for t in started_threads:
        t.join(timeout=15)
        if t.is_alive():
            straggler_names.append(f"{t.name} (target={getattr(t, '_target', None)!r})")
    if straggler_names:
        raise AssertionError(
            "Hintergrund-Thread(s) liefen nach Testende noch: "
            + ", ".join(straggler_names)
            + " - fehlt ein Mock für eine externe/langsame Operation? Ohne diesen "
            "Fehlschlag würde der Daemon-Thread unbemerkt weiterlaufen und in einem "
            "SPÄTEREN Test (nach dessen monkeypatch auf einen neuen tmp_path) dessen "
            "Dateien überschreiben."
        )


@pytest.fixture
def anon_client(client):
    # Teilt sich die von `client` bereits vorgenommenen Monkeypatches (gleiche
    # tmp_path/Module), hat aber keinen Session-Cookie - simuliert einen
    # Besuch ganz ohne Login.
    return TestClient(main_module.app)


@pytest.fixture
def admin_client(anon_client):
    # Fragen-Log-API: nur System-Admin (Idee 56580b6e) - der Admin selbst wird
    # nie geloggt, die Einträge legen die Tests direkt über question_log an.
    login(anon_client, "admin@test.local", users.SYSTEM_ADMIN)
    return anon_client


def test_gate_removed_pages_stay_open_even_with_old_password_env(anon_client, monkeypatch):
    # Die Early-Access-Sperre ist ausgebaut: eine alte Variable in der .env
    # bleibt wirkungslos.
    monkeypatch.setenv("EARLY_ACCESS_PASSWORD", "geheim123")

    response = anon_client.get("/")
    assert response.status_code == 200
    assert "early-access-form" not in response.text

    sources = anon_client.get("/api/sources")
    assert sources.status_code == 200
    assert isinstance(sources.json(), (list, dict))


@pytest.mark.parametrize("password_env", [None, "geheim123"])
def test_gate_removed_login_endpoint_is_gone(anon_client, monkeypatch, password_env):
    if password_env:
        monkeypatch.setenv("EARLY_ACCESS_PASSWORD", password_env)

    response = anon_client.post("/api/early-access", json={"password": "geheim123"})

    assert response.status_code in (404, 405)
    assert "early_access" not in response.headers.get("set-cookie", "")


@pytest.mark.parametrize("path", ["/early-access.html", "/early-access.js"])
def test_gate_removed_static_files_are_404(anon_client, path):
    assert anon_client.get(path).status_code == 404


def test_gate_removed_old_cookie_is_ignored(anon_client, monkeypatch):
    monkeypatch.setenv("EARLY_ACCESS_PASSWORD", "geheim123")
    anon_client.cookies.set("early_access", "xyz")

    response = anon_client.get("/")

    assert response.status_code == 200
    assert "early-access-form" not in response.text


def test_add_source_creates_chunks(client):
    response = client.post(
        "/api/sources",
        json={
            "title": "Testquelle",
            "authors": ["Autor X"],
            "date": "2024-01-01",
            "url": "https://example.org",
            "text": "Ein kurzer Beispieltext für den Test.",
        },
    )
    assert response.status_code == 200
    data = response.json()
    assert data["title"] == "Testquelle"
    assert data["chunk_count"] == 1


def test_add_source_rejects_empty_text(client):
    response = client.post("/api/sources", json={"title": "Leer", "text": "   "})
    assert response.status_code == 400


# Backlog (2026-08-03): serverseitiger Duplikat-Schutz - das Frontend prüft
# schon vor dem Absenden gegen den zuletzt geladenen Quellenstand, aber nur
# ein Backend-Check schützt auch vor gleichzeitigen Imports oder direkten
# API-Aufrufen ohne UI.


def test_add_source_rejects_duplicate_url(client):
    first = client.post(
        "/api/sources",
        json={"title": "Original", "url": "https://example.org/artikel", "text": "Erster Text."},
    )
    assert first.status_code == 200

    duplicate = client.post(
        "/api/sources",
        json={"title": "Duplikat", "url": "https://example.org/artikel", "text": "Zweiter Text."},
    )
    assert duplicate.status_code == 400
    assert "Original" in duplicate.json()["detail"]


def test_add_source_rejects_duplicate_url_ignoring_trailing_slash_and_case(client):
    first = client.post(
        "/api/sources",
        json={"title": "Original", "url": "https://Example.org/Artikel/", "text": "Erster Text."},
    )
    assert first.status_code == 200

    duplicate = client.post(
        "/api/sources",
        json={"title": "Duplikat", "url": "https://example.org/artikel", "text": "Zweiter Text."},
    )
    assert duplicate.status_code == 400


def test_add_source_rejects_duplicate_youtube_url_in_different_formats(client):
    first = client.post(
        "/api/sources",
        json={
            "title": "Original",
            "url": "https://www.youtube.com/watch?v=abc123XYZ_",
            "text": "Erster Text.",
        },
    )
    assert first.status_code == 200

    duplicate = client.post(
        "/api/sources",
        json={"title": "Duplikat", "url": "https://youtu.be/abc123XYZ_", "text": "Zweiter Text."},
    )
    assert duplicate.status_code == 400


def test_add_source_rejects_duplicate_url_ignoring_tracking_params(client):
    first = client.post(
        "/api/sources",
        json={"title": "Original", "url": "https://example.org/artikel-3", "text": "Erster Text."},
    )
    assert first.status_code == 200

    duplicate = client.post(
        "/api/sources",
        json={
            "title": "Duplikat",
            "url": "https://example.org/artikel-3?utm_source=twitter&utm_medium=social&fbclid=abc123",
            "text": "Zweiter Text.",
        },
    )
    assert duplicate.status_code == 400


def test_add_source_strips_tracking_params_from_stored_url(client):
    response = client.post(
        "/api/sources",
        json={
            "title": "Quelle mit Tracking-Anhang",
            "url": "https://example.org/artikel-4?utm_source=newsletter&gclid=xyz789",
            "text": "Text.",
        },
    )
    assert response.status_code == 200
    assert response.json()["url"] == "https://example.org/artikel-4"


def test_add_source_allows_same_url_after_original_was_deleted(client):
    first = client.post(
        "/api/sources",
        json={"title": "Original", "url": "https://example.org/artikel-2", "text": "Erster Text."},
    )
    assert first.status_code == 200
    source_id = first.json()["id"]

    delete_response = client.delete(f"/api/sources/{source_id}")
    assert delete_response.status_code == 204

    recreated = client.post(
        "/api/sources",
        json={"title": "Neu", "url": "https://example.org/artikel-2", "text": "Neuer Text."},
    )
    assert recreated.status_code == 200


def test_add_source_returns_pending_when_embedding_is_slow(client, monkeypatch):
    # Fix: sehr große Dateien (viele Chunks -> langes lokales Embedding)
    # blockierten bisher den kompletten Request. Timeout künstlich sehr klein
    # setzen und embed_passages künstlich verzögern, um den "Datei zu groß"-
    # Fall ohne echtes Warten zu simulieren.
    monkeypatch.setattr(main_module, "SLOW_IMPORT_TIMEOUT_SECONDS", 0.05)

    def slow_embed(chunks):
        time.sleep(0.3)
        return [[0.0, 0.0, 0.0] for _ in chunks]

    monkeypatch.setattr(embeddings, "embed_passages", slow_embed)

    response = client.post(
        "/api/sources", json={"title": "Große Quelle", "text": "Ein langer Beispieltext."}
    )

    assert response.status_code == 200
    data = response.json()
    # "pending" (noch nicht dran) oder "running" (Hintergrund-Thread hat
    # gerade erst zu laufen begonnen) - beides zählt als "noch in Arbeit",
    # welcher der beiden Werte es exakt ist, ist ein reiner Timing-Zufall.
    assert data["processing_status"] in ("pending", "running")
    assert data["text"] == ""
    assert data["chunk_count"] == 0

    def entry():
        return next(s for s in client.get("/api/sources").json() if s["id"] == data["id"])

    wait_until(lambda: entry()["processing_status"] is None)
    result = entry()
    assert result["chunk_count"] > 0
    assert result["text"] == "Ein langer Beispieltext."


def test_add_source_slow_import_still_generates_summary(client, monkeypatch):
    monkeypatch.setattr(main_module, "SLOW_IMPORT_TIMEOUT_SECONDS", 0.05)
    monkeypatch.setattr(
        embeddings,
        "embed_passages",
        lambda chunks: (time.sleep(0.3), [[0.0, 0.0, 0.0] for _ in chunks])[1],
    )
    monkeypatch.setattr(
        summarization,
        "generate_bilingual_summary",
        lambda text, *_known_terms: {
            "de": {"summary": "Zusammenfassung nach langsamem Import.", "key_terms": ["X"]},
            "en": {"summary": "Summary after slow import.", "key_terms": ["X"]},
        },
    )

    response = client.post("/api/sources", json={"title": "Quelle", "text": "Text."})
    source_id = response.json()["id"]

    def entry():
        return next(s for s in client.get("/api/sources").json() if s["id"] == source_id)

    wait_until(lambda: entry()["summary"] == "Zusammenfassung nach langsamem Import.")


def test_add_source_marks_error_when_slow_embedding_fails(client, monkeypatch):
    monkeypatch.setattr(main_module, "SLOW_IMPORT_TIMEOUT_SECONDS", 0.05)

    def slow_failing_embed(chunks):
        time.sleep(0.3)
        raise RuntimeError("boom")

    monkeypatch.setattr(embeddings, "embed_passages", slow_failing_embed)

    response = client.post("/api/sources", json={"title": "Quelle", "text": "Text."})
    source_id = response.json()["id"]
    # "pending" (noch nicht dran) oder "running" (Hintergrund-Thread hat
    # gerade erst zu laufen begonnen) - beides zählt als "noch in Arbeit",
    # welcher der beiden Werte es exakt ist, ist ein reiner Timing-Zufall.
    assert response.json()["processing_status"] in ("pending", "running")

    def entry():
        return next(s for s in client.get("/api/sources").json() if s["id"] == source_id)

    wait_until(lambda: entry()["processing_status"] == "error")
    assert entry()["processing_error"]


def test_add_source_slow_import_appears_in_import_jobs(client, monkeypatch):
    monkeypatch.setattr(main_module, "SLOW_IMPORT_TIMEOUT_SECONDS", 0.05)
    monkeypatch.setattr(
        embeddings,
        "embed_passages",
        lambda chunks: (time.sleep(1), [[0.0, 0.0, 0.0] for _ in chunks])[1],
    )

    # Dieser Test prüft GENAU den Zwischenzustand während des (hier absichtlich
    # verlangsamten) Embeddings - siehe Kommentar bei wait_for_background_threads
    # in der client-Fixture.
    client.wait_for_background_threads = False
    response = client.post("/api/sources", json={"title": "Große Quelle", "text": "Text."})
    client.wait_for_background_threads = True
    source_id = response.json()["id"]

    jobs = client.get("/api/import-jobs").json()
    assert source_id in {job["id"] for job in jobs}
    time.sleep(1.2)


def test_add_source_fast_embedding_failure_still_raises_immediately(client, monkeypatch):
    # Läuft die Einbettung SCHNELL, aber fehlerhaft, soll add_source weiterhin
    # sofort mit einem Fehler antworten statt ihn stillschweigend in die
    # Warteschlange zu schieben (nur echte Zeitüberschreitung führt zum
    # asynchronen Pfad, siehe test_add_source_marks_error_when_slow_embedding_fails).
    monkeypatch.setattr(
        embeddings, "embed_passages", lambda chunks: (_ for _ in ()).throw(RuntimeError("boom"))
    )

    with pytest.raises(RuntimeError):
        client.post("/api/sources", json={"title": "Quelle", "text": "Text."})


def test_concurrent_add_source_calls_do_not_lose_data(client):
    # Regressionstest für ein reales Datenverlust-Vorkommnis (2026-07-28):
    # sources.json fiel von 127 auf 3 Quellen, nachdem mehrere gleichzeitige
    # Hintergrund-Threads (siehe _create_pending_source/_finish_synchronous_import)
    # ohne Synchronisierung read-modify-write auf dieselbe Datei ausgeführt
    # hatten - der jeweils zuletzt schreibende Thread überschrieb die
    # Änderungen der anderen (Lost Update), zusätzlich verschärft durch einen
    # gemeinsam genutzten Temp-Dateinamen in _save_sources() (siehe dort).
    # Legt hier absichtlich viele Quellen ECHT PARALLEL an (ThreadPoolExecutor,
    # kein Mock) und prüft, dass am Ende wirklich ALLE angekommen sind.
    count = 20

    def create_one(i):
        return client.post("/api/sources", json={"title": f"Quelle {i}", "text": f"Text der Quelle {i}."})

    # Das automatische Warten der client-Fixture (siehe wait_for_background_
    # threads dort) geht davon aus, dass jeweils nur EIN Aufruf gleichzeitig
    # läuft (before/after-Schnappschuss auf der geteilten started_threads-
    # Liste) - bei echter Parallelität hier wäre das racy, und es würde
    # zusätzlich versehentlich auch die eigenen ThreadPoolExecutor-Worker-
    # Threads selbst einzusammeln versuchen (die als Pool bestehen bleiben,
    # nie "fertig" im Sinne des Joins).
    client.wait_for_background_threads = False
    with concurrent.futures.ThreadPoolExecutor(max_workers=count) as executor:
        responses = list(executor.map(create_one, range(count)))
    client.wait_for_background_threads = True

    assert all(r.status_code == 200 for r in responses)
    titles = {s["title"] for s in client.get("/api/sources").json()}
    expected_titles = {f"Quelle {i}" for i in range(count)}
    assert expected_titles <= titles


def _create_deferred_audio_source(
    client, monkeypatch, title="Podcast-Folge", url="https://cdn.example.org/episode.mp3", authors=None
):
    """Legt eine Audio-URL-Quelle mit leerem Text an, OHNE dass der
    eingeplante Hintergrund-Job dabei wirklich läuft. Wichtig: seit Backlog
    #113 landet der Job nicht mehr über BackgroundTasks (die der TestClient
    synchron VOR der Rückkehr von client.post() ausführen würde), sondern in
    main_module._audio_transcription_queue, die ein einziger, dauerhaft
    laufender Worker-Thread abarbeitet - ohne den .join() unten könnte der
    Worker den Eintrag ERST NACH dem Zurücksetzen des No-Op-Stubs abholen und
    dabei einen echten, unbeabsichtigten Aufruf von extraction.transcribe_audio
    auslösen."""
    monkeypatch.setattr(extraction, "looks_like_audio", lambda u: True)
    monkeypatch.setattr(extraction, "download_audio_bytes", lambda u: b"fake-mp3-bytes")

    # Nur WÄHREND dieses einen Requests (inkl. des anschließenden .join())
    # stubben, danach sofort wieder auf die echte Funktion zurücksetzen -
    # sonst würde auch ein späterer Reprocess-Aufruf im selben Test lautlos
    # den No-Op statt der echten Verarbeitung einplanen.
    real_process = main_module._process_audio_transcription
    monkeypatch.setattr(main_module, "_process_audio_transcription", lambda *a, **kw: None)
    response = client.post(
        "/api/sources", json={"title": title, "text": "", "url": url, "authors": authors or []}
    )
    main_module._audio_transcription_queue.join()
    monkeypatch.setattr(main_module, "_process_audio_transcription", real_process)
    return response


def test_add_source_defers_audio_url_with_missing_text(client, monkeypatch):
    response = _create_deferred_audio_source(client, monkeypatch)

    assert response.status_code == 200
    data = response.json()
    assert data["text"] == ""
    assert data["chunk_count"] == 0
    assert data["processing_status"] == "pending"


def test_process_audio_transcription_fills_text_and_indexes(client, monkeypatch):
    create_res = _create_deferred_audio_source(client, monkeypatch)
    source_id = create_res.json()["id"]

    monkeypatch.setattr(extraction, "transcribe_audio", lambda path, **kw: ("Nachträglich transkribierter Text.", None))
    main_module._process_audio_transcription(source_id)

    sources = client.get("/api/sources").json()
    entry = next(s for s in sources if s["id"] == source_id)
    assert entry["text"] == "Nachträglich transkribierter Text."
    assert entry["chunk_count"] > 0
    assert entry["processing_status"] is None

    answer = client.post("/api/ask", json={"question": "Was steht in der Folge?"})
    assert answer.status_code == 200


def test_process_audio_transcription_passes_known_authors_as_transcription_prompt(client, monkeypatch):
    """Regressionstest (Nutzerfeedback 2026-08-23): die für die Quelle
    bereits eingetragenen Autor:innen sollen als Vokabular-Hinweis an die
    Transkription weitergereicht werden, damit deren Namen mit größerer
    Wahrscheinlichkeit richtig geschrieben erkannt werden."""
    monkeypatch.setattr(transcription_hints, "get_hints", lambda lang: ["Beta-Kodex"])
    create_res = _create_deferred_audio_source(client, monkeypatch, authors=["Niels Pflaeging", "Silke Hermann"])
    source_id = create_res.json()["id"]
    calls = []
    monkeypatch.setattr(
        extraction, "transcribe_audio", lambda path, **kw: calls.append(kw.get("known_names")) or ("Text.", None)
    )

    main_module._process_audio_transcription(source_id)

    assert calls == [["Niels Pflaeging", "Silke Hermann", "Beta-Kodex"]]


def test_process_audio_transcription_adds_english_vocabulary_hint_for_english_lang(client, monkeypatch):
    """Nutzerwunsch (2026-08-24): feste Begriffe des BetaCodex-Vokabulars
    (Schreibweise je nach Sprache unterschiedlich, siehe app/
    transcription_hints.json) sollen zusätzlich zu den Autor:innen-Namen als
    Vokabular-Hinweis mitgegeben werden."""
    monkeypatch.setattr(transcription_hints, "get_hints", lambda lang: {"en": ["BetaCodex"]}.get(lang, []))
    create_res = _create_deferred_audio_source(client, monkeypatch, authors=["Niels Pflaeging"])
    source_id = create_res.json()["id"]
    calls = []
    monkeypatch.setattr(
        extraction, "transcribe_audio", lambda path, **kw: calls.append(kw.get("known_names")) or ("Text.", None)
    )

    main_module._process_audio_transcription(source_id, lang="en")

    assert calls == [["Niels Pflaeging", "BetaCodex"]]


def test_process_audio_transcription_adds_vocabulary_hint_without_authors(client, monkeypatch):
    monkeypatch.setattr(transcription_hints, "get_hints", lambda lang: ["Beta-Kodex"])
    create_res = _create_deferred_audio_source(client, monkeypatch)
    source_id = create_res.json()["id"]
    calls = []
    monkeypatch.setattr(
        extraction, "transcribe_audio", lambda path, **kw: calls.append(kw.get("known_names")) or ("Text.", None)
    )

    main_module._process_audio_transcription(source_id)

    assert calls == [["Beta-Kodex"]]


def test_process_audio_transcription_deduplicates_names_in_transcription_prompt(client, monkeypatch):
    """Wenn eine Autorin/ein Autor sowohl für diese Quelle eingetragen als
    auch bereits in transcription_hints.json gelistet ist, soll der Name
    nicht doppelt im Prompt landen."""
    monkeypatch.setattr(transcription_hints, "get_hints", lambda lang: ["Niels Pflaeging", "Beta-Kodex"])
    create_res = _create_deferred_audio_source(client, monkeypatch, authors=["Niels Pflaeging"])
    source_id = create_res.json()["id"]
    calls = []
    monkeypatch.setattr(
        extraction, "transcribe_audio", lambda path, **kw: calls.append(kw.get("known_names")) or ("Text.", None)
    )

    main_module._process_audio_transcription(source_id)

    assert calls == [["Niels Pflaeging", "Beta-Kodex"]]


def test_process_audio_transcription_triggers_summary_generation(client, monkeypatch):
    create_res = _create_deferred_audio_source(client, monkeypatch)
    source_id = create_res.json()["id"]

    monkeypatch.setattr(extraction, "transcribe_audio", lambda path, **kw: ("Nachträglich transkribierter Text.", None))
    monkeypatch.setattr(
        summarization,
        "generate_bilingual_summary",
        lambda text, *_known_terms: {
            "de": {"summary": "Zusammenfassung nach Transkription.", "key_terms": ["Podcast"]},
            "en": {"summary": "Summary after transcription.", "key_terms": ["Podcast"]},
        },
    )
    main_module._process_audio_transcription(source_id)

    entry = next(s for s in client.get("/api/sources").json() if s["id"] == source_id)
    assert entry["summary"] == "Zusammenfassung nach Transkription."


def test_process_audio_transcription_marks_error_when_transcription_fails(client, monkeypatch):
    create_res = _create_deferred_audio_source(client, monkeypatch)
    source_id = create_res.json()["id"]

    monkeypatch.setattr(extraction, "transcribe_audio", lambda path, **kw: ("", "Abschnitt 1/1: RuntimeError: boom"))
    main_module._process_audio_transcription(source_id)

    sources = client.get("/api/sources").json()
    entry = next(s for s in sources if s["id"] == source_id)
    assert entry["processing_status"] == "error"
    assert "Abschnitt 1/1" in entry["processing_error"]


def test_process_audio_transcription_keeps_successful_segments_for_next_attempt(client, monkeypatch):
    # Kostenschutz (2026-07-29): scheitert die Transkription, müssen bereits
    # erfolgreiche Abschnitte (processing_segments) erhalten bleiben, damit
    # ein erneuter Versuch sie nicht nochmal bezahlt.
    create_res = _create_deferred_audio_source(client, monkeypatch)
    source_id = create_res.json()["id"]

    def fake_transcribe(path, known_segments=None, on_segment_success=None, known_names=None):
        on_segment_success(0, 2, "Abschnitt 1 (erfolgreich)")
        return "", "Abschnitt 2/2: RateLimitError: zu viele Anfragen"

    monkeypatch.setattr(extraction, "transcribe_audio", fake_transcribe)
    main_module._process_audio_transcription(source_id)

    raw = main_module._load_sources()[source_id]
    assert raw["processing_status"] == "error"
    assert raw["processing_segments"] == {"0": "Abschnitt 1 (erfolgreich)"}

    def fake_transcribe_retry(path, known_segments=None, on_segment_success=None, known_names=None):
        assert known_segments == {0: "Abschnitt 1 (erfolgreich)"}
        return "--- Teil 1 ---\n\nAbschnitt 1 (erfolgreich)\n\n--- Teil 2 ---\n\nAbschnitt 2 (jetzt auch)", None

    monkeypatch.setattr(extraction, "transcribe_audio", fake_transcribe_retry)
    main_module._process_audio_transcription(source_id)

    entry = next(s for s in client.get("/api/sources").json() if s["id"] == source_id)
    assert entry["processing_status"] is None
    assert "Abschnitt 2 (jetzt auch)" in entry["text"]


def test_import_jobs_lists_pending_and_error_but_not_done(client, monkeypatch):
    pending_res = _create_deferred_audio_source(
        client, monkeypatch, title="Läuft noch", url="https://cdn.example.org/a.mp3"
    )
    pending_id = pending_res.json()["id"]

    done_res = _create_deferred_audio_source(
        client, monkeypatch, title="Fertig", url="https://cdn.example.org/b.mp3"
    )
    done_id = done_res.json()["id"]
    monkeypatch.setattr(extraction, "transcribe_audio", lambda path, **kw: ("Text.", None))
    main_module._process_audio_transcription(done_id)

    jobs = client.get("/api/import-jobs").json()
    job_ids = {job["id"] for job in jobs}
    assert pending_id in job_ids
    assert done_id not in job_ids


def test_import_jobs_excludes_soft_deleted_sources(client, monkeypatch):
    """Regressionstest (Bug 2026-08-23, per Nutzerfeedback): delete_source()
    setzt beim weichen Löschen nur deleted_at, lässt einen zuvor
    fehlgeschlagenen processing_status aber unverändert stehen - eine
    gelöschte, fehlgeschlagene Quelle blieb dadurch für immer in der
    Fehler-Warteschlange/dem Jobs-Badge sichtbar."""
    create_res = _create_deferred_audio_source(client, monkeypatch)
    source_id = create_res.json()["id"]
    monkeypatch.setattr(extraction, "transcribe_audio", lambda path, **kw: ("", "boom"))
    main_module._process_audio_transcription(source_id)
    assert source_id in {job["id"] for job in client.get("/api/import-jobs").json()}

    client.delete(f"/api/sources/{source_id}")

    assert source_id not in {job["id"] for job in client.get("/api/import-jobs").json()}


def test_reprocess_source_retries_and_can_then_succeed(client, monkeypatch):
    create_res = _create_deferred_audio_source(client, monkeypatch)
    source_id = create_res.json()["id"]

    monkeypatch.setattr(extraction, "transcribe_audio", lambda path, **kw: ("", "Abschnitt 1/1: RuntimeError: boom"))
    main_module._process_audio_transcription(source_id)
    assert client.get("/api/sources").json()[0]["processing_status"] == "error"

    # Reprocess reiht den Job in _audio_transcription_queue ein (Backlog
    # #113) statt ihn über BackgroundTasks synchron mitlaufen zu lassen -
    # VORHER auf ein erfolgreiches Transkript umstellen und danach per
    # .join() auf den Worker-Thread warten, um den vollen Erfolgspfad
    # deterministisch zu prüfen.
    monkeypatch.setattr(extraction, "transcribe_audio", lambda path, **kw: ("Beim zweiten Versuch erfolgreich.", None))
    response = client.post(f"/api/sources/{source_id}/reprocess")
    assert response.status_code == 200
    main_module._audio_transcription_queue.join()

    sources = client.get("/api/sources").json()
    entry = next(s for s in sources if s["id"] == source_id)
    assert entry["processing_status"] is None
    assert entry["processing_error"] is None
    assert entry["text"] == "Beim zweiten Versuch erfolgreich."


def test_audio_transcriptions_are_processed_with_bounded_concurrency(client, monkeypatch):
    """Backlog #113 (Nachtrag): mehrere gleichzeitig importierte Audios
    dürfen zwar parallel transkribiert werden (Gesamtkosten ändern sich
    dadurch nicht, siehe Kommentar bei _audio_transcription_queue), aber NIE
    mehr als AUDIO_TRANSCRIPTION_WORKER_COUNT gleichzeitig - der reale
    Vorfall am 2026-07-28 (23 parallel gestartete Transkriptionen, Budget
    aufgebraucht bevor auch nur eine Datei fertig war) darf sich nicht in
    abgeschwächter Form wiederholen."""
    monkeypatch.setattr(extraction, "looks_like_audio", lambda u: True)
    monkeypatch.setattr(extraction, "download_audio_bytes", lambda u: b"fake-mp3-bytes")

    active = []
    max_concurrent = []
    lock = threading.Lock()

    def fake_transcribe(path, **kw):
        with lock:
            active.append(1)
            max_concurrent.append(len(active))
        time.sleep(0.05)
        with lock:
            active.pop()
        return "Transkribierter Text.", None

    monkeypatch.setattr(extraction, "transcribe_audio", fake_transcribe)

    source_ids = [
        client.post(
            "/api/sources",
            json={"title": f"Folge {i}", "text": "", "url": f"https://cdn.example.org/{i}.mp3"},
        ).json()["id"]
        for i in range(8)
    ]
    main_module._audio_transcription_queue.join()

    assert max(max_concurrent) <= main_module.AUDIO_TRANSCRIPTION_WORKER_COUNT
    for source_id in source_ids:
        entry = next(s for s in client.get("/api/sources").json() if s["id"] == source_id)
        assert entry["text"] == "Transkribierter Text."
        assert entry["processing_status"] is None


def test_recover_interrupted_processing_jobs_marks_running_as_error(client):
    source_id = client.post("/api/sources", json={"title": "Quelle", "text": "Text."}).json()["id"]
    sources = main_module._load_sources()
    sources[source_id]["processing_status"] = "running"
    sources[source_id]["processing_step"] = "transcribe"
    main_module._save_sources(sources)

    main_module._recover_interrupted_processing_jobs()

    entry = next(s for s in client.get("/api/sources").json() if s["id"] == source_id)
    assert entry["processing_status"] == "error"
    assert entry["processing_error"]


def test_recover_interrupted_processing_jobs_requeues_pending_audio(client, monkeypatch):
    """Backlog #113 (Ergänzung): die In-Memory-Warteschlange überlebt einen
    Serverneustart nicht - eine noch nicht begonnene ("pending") Audio-
    Transkription muss beim (hier simulierten) Neustart automatisch neu
    eingereiht werden, statt für immer unbemerkt auf "pending" stehen zu
    bleiben."""
    create_res = _create_deferred_audio_source(client, monkeypatch)
    source_id = create_res.json()["id"]
    assert client.get("/api/sources").json()[0]["processing_status"] == "pending"

    monkeypatch.setattr(extraction, "transcribe_audio", lambda path, **kw: ("Nach Neustart erfolgreich transkribiert.", None))
    main_module._recover_interrupted_processing_jobs()
    main_module._audio_transcription_queue.join()

    entry = next(s for s in client.get("/api/sources").json() if s["id"] == source_id)
    assert entry["text"] == "Nach Neustart erfolgreich transkribiert."
    assert entry["processing_status"] is None


def test_recover_interrupted_processing_jobs_ignores_pending_pdf(client, monkeypatch):
    """Abgrenzung zum Audio-Fall oben: eine pending PDF-Quelle wird NICHT
    automatisch neu eingereiht (Backlog #113 betrifft ausschließlich Audio-
    Transkriptionen, siehe Kommentar bei _audio_transcription_queue)."""
    create_res = _create_deferred_pdf_source(client, monkeypatch)
    source_id = create_res.json()["id"]

    main_module._recover_interrupted_processing_jobs()

    entry = next(s for s in client.get("/api/sources").json() if s["id"] == source_id)
    assert entry["processing_status"] == "pending"


def test_recover_interrupted_processing_jobs_resumes_audio_interrupted_by_deploy(client, monkeypatch):
    """Nutzerwunsch (2026-08-03): eine Audio-Transkription, die der
    Shutdown-Hook als "interrupted_by_deploy" markiert hat (Wartezeit
    reichte nicht), muss automatisch neu eingereiht werden statt in einem
    dauerhaften Fehlerzustand zu landen."""
    create_res = _create_deferred_audio_source(client, monkeypatch)
    source_id = create_res.json()["id"]
    sources = main_module._load_sources()
    sources[source_id]["processing_status"] = "running"
    sources[source_id]["interrupted_by_deploy"] = True
    main_module._save_sources(sources)

    monkeypatch.setattr(extraction, "transcribe_audio", lambda path, **kw: ("Nach Deploy erfolgreich transkribiert.", None))
    main_module._recover_interrupted_processing_jobs()
    main_module._audio_transcription_queue.join()

    entry = next(s for s in client.get("/api/sources").json() if s["id"] == source_id)
    assert entry["text"] == "Nach Deploy erfolgreich transkribiert."
    assert entry["processing_status"] is None


def test_recover_interrupted_processing_jobs_resumes_pdf_interrupted_by_deploy(client, monkeypatch):
    create_res = _create_deferred_pdf_source(client, monkeypatch)
    source_id = create_res.json()["id"]
    sources = main_module._load_sources()
    sources[source_id]["processing_status"] = "running"
    sources[source_id]["interrupted_by_deploy"] = True
    main_module._save_sources(sources)

    monkeypatch.setattr(extraction, "ocr_pdf_with_ai", lambda data: "Nach Deploy erkannter Text.")
    main_module._recover_interrupted_processing_jobs()

    entry = None
    for _ in range(20):
        entry = next(s for s in client.get("/api/sources").json() if s["id"] == source_id)
        if entry["processing_status"] is None:
            break
        time.sleep(0.1)
    assert entry["text"] == "Nach Deploy erkannter Text."


def test_recover_interrupted_processing_jobs_still_errors_running_audio_without_deploy_flag(client, monkeypatch):
    """Abgrenzung: eine vorhandene Audiodatei allein reicht nicht fuers
    Auto-Resume - fehlt das interrupted_by_deploy-Merkmal (z.B. echter
    Absturz statt Deploy), bleibt es beim bisherigen manuellen
    Fehler-Verhalten."""
    create_res = _create_deferred_audio_source(client, monkeypatch)
    source_id = create_res.json()["id"]
    sources = main_module._load_sources()
    sources[source_id]["processing_status"] = "running"
    main_module._save_sources(sources)

    main_module._recover_interrupted_processing_jobs()

    entry = next(s for s in client.get("/api/sources").json() if s["id"] == source_id)
    assert entry["processing_status"] == "error"
    assert entry["processing_error"]


def test_reprocess_source_without_audio_file_returns_400(client):
    create_res = client.post("/api/sources", json={"title": "Quelle", "text": "Text."})
    source_id = create_res.json()["id"]

    response = client.post(f"/api/sources/{source_id}/reprocess")
    assert response.status_code == 400


def _create_deferred_pdf_source(client, monkeypatch, title="Gescanntes PDF", url="https://cdn.example.org/scan.pdf"):
    """Legt eine PDF-URL-Quelle mit leerem Text an (gescannte PDF ohne
    Text-Ebene, siehe extraction.extract_pdf), OHNE dass der eingeplante
    Hintergrund-Job dabei wirklich läuft - gleiches Muster wie
    _create_deferred_audio_source."""
    monkeypatch.setattr(extraction, "looks_like_audio", lambda u: False)
    monkeypatch.setattr(extraction, "looks_like_pdf", lambda u: True)
    monkeypatch.setattr(extraction, "download_pdf_bytes", lambda u: b"fake-pdf-bytes")

    real_process = main_module._process_pdf_ocr
    monkeypatch.setattr(main_module, "_process_pdf_ocr", lambda *a, **kw: None)
    response = client.post("/api/sources", json={"title": title, "text": "", "url": url})
    monkeypatch.setattr(main_module, "_process_pdf_ocr", real_process)
    return response


def test_add_source_defers_scanned_pdf_url_with_missing_text(client, monkeypatch):
    response = _create_deferred_pdf_source(client, monkeypatch)

    assert response.status_code == 200
    data = response.json()
    assert data["text"] == ""
    assert data["chunk_count"] == 0
    assert data["processing_status"] == "pending"


def test_process_pdf_ocr_fills_text_and_indexes(client, monkeypatch):
    create_res = _create_deferred_pdf_source(client, monkeypatch)
    source_id = create_res.json()["id"]

    monkeypatch.setattr(extraction, "ocr_pdf_with_ai", lambda data: "Per KI erkannter Seitentext.")
    main_module._process_pdf_ocr(source_id)

    sources = client.get("/api/sources").json()
    entry = next(s for s in sources if s["id"] == source_id)
    assert entry["text"] == "Per KI erkannter Seitentext."
    assert entry["chunk_count"] > 0
    assert entry["processing_status"] is None

    answer = client.post("/api/ask", json={"question": "Was steht im Scan?"})
    assert answer.status_code == 200


def test_process_pdf_ocr_triggers_summary_generation(client, monkeypatch):
    # Fix: die Zusammenfassung wurde bisher nur bei normalem Text-Import und
    # nach Audio-Transkription automatisch angestoßen, nicht nach PDF-OCR -
    # beide Hintergrund-Jobs laufen über denselben _run_deferred_text_extraction-
    # Ablauf, der _generate_summary_background am Ende aufruft.
    create_res = _create_deferred_pdf_source(client, monkeypatch)
    source_id = create_res.json()["id"]

    monkeypatch.setattr(extraction, "ocr_pdf_with_ai", lambda data: "Per KI erkannter Seitentext.")
    monkeypatch.setattr(
        summarization,
        "generate_bilingual_summary",
        lambda text, *_known_terms: {
            "de": {"summary": "Zusammenfassung nach Texterkennung.", "key_terms": ["Scan"]},
            "en": {"summary": "Summary after text recognition.", "key_terms": ["Scan"]},
        },
    )
    main_module._process_pdf_ocr(source_id)

    entry = next(s for s in client.get("/api/sources").json() if s["id"] == source_id)
    assert entry["summary"] == "Zusammenfassung nach Texterkennung."


def test_process_pdf_ocr_marks_error_when_ocr_fails(client, monkeypatch):
    create_res = _create_deferred_pdf_source(client, monkeypatch)
    source_id = create_res.json()["id"]

    monkeypatch.setattr(extraction, "ocr_pdf_with_ai", lambda data: "")
    main_module._process_pdf_ocr(source_id)

    sources = client.get("/api/sources").json()
    entry = next(s for s in sources if s["id"] == source_id)
    assert entry["processing_status"] == "error"
    assert entry["processing_error"]


def test_reprocess_source_picks_pdf_job_when_no_audio_file(client, monkeypatch):
    create_res = _create_deferred_pdf_source(client, monkeypatch)
    source_id = create_res.json()["id"]

    monkeypatch.setattr(extraction, "ocr_pdf_with_ai", lambda data: "")
    main_module._process_pdf_ocr(source_id)
    assert client.get("/api/sources").json()[0]["processing_status"] == "error"

    monkeypatch.setattr(extraction, "ocr_pdf_with_ai", lambda data: "Beim zweiten Versuch erfolgreich.")
    response = client.post(f"/api/sources/{source_id}/reprocess")
    assert response.status_code == 200

    sources = client.get("/api/sources").json()
    entry = next(s for s in sources if s["id"] == source_id)
    assert entry["processing_status"] is None
    assert entry["processing_error"] is None
    assert entry["text"] == "Beim zweiten Versuch erfolgreich."


def test_list_sources_returns_imported_sources(client):
    client.post("/api/sources", json={"title": "Quelle A", "text": "Text A"})
    response = client.get("/api/sources")
    assert response.status_code == 200
    titles = [s["title"] for s in response.json()]
    assert "Quelle A" in titles


def test_ask_without_sources_returns_400(client):
    response = client.post("/api/ask", json={"question": "Was ist der BetaCodex?"})
    assert response.status_code == 400


def test_speech_returns_audio_without_login(anon_client, monkeypatch):
    monkeypatch.setattr(
        tts, "synthesize_speech", lambda text, lang="de", speaking_rate=1.0: b"fake-mp3-bytes"
    )

    response = anon_client.post("/api/speech", json={"text": "Hallo Welt"})

    assert response.status_code == 200
    assert response.headers["content-type"] == "audio/mpeg"
    assert response.content == b"fake-mp3-bytes"


def test_speech_passes_current_language_to_synthesize(anon_client, monkeypatch):
    captured = {}

    def fake_synthesize(text, lang="de", speaking_rate=1.0):
        captured["text"] = text
        captured["lang"] = lang
        captured["speaking_rate"] = speaking_rate
        return b"audio"

    monkeypatch.setattr(tts, "synthesize_speech", fake_synthesize)

    response = anon_client.post(
        "/api/speech", json={"text": "Hello"}, headers={"X-Lang": "en"}
    )

    assert response.status_code == 200
    assert captured == {"text": "Hello", "lang": "en", "speaking_rate": 1.0}


def test_speech_passes_requested_rate_to_synthesize(anon_client, monkeypatch):
    # Regression-Test (2026-07-31): das Vorlesetempo muss an Google TTS selbst
    # weitergereicht werden (Synthese in Zielgeschwindigkeit), statt es erst
    # nachträglich im Client zu resampeln oder per <audio>-Element-Wechsel
    # abzuspielen - beides verursachte eigene Nebenwirkungen (Tonhöhen-
    # verzerrung bzw. Knacken zwischen Sätzen, siehe Git-Historie).
    captured = {}

    def fake_synthesize(text, lang="de", speaking_rate=1.0):
        captured["speaking_rate"] = speaking_rate
        return b"audio"

    monkeypatch.setattr(tts, "synthesize_speech", fake_synthesize)

    response = anon_client.post("/api/speech", json={"text": "Hallo", "rate": 1.75})

    assert response.status_code == 200
    assert captured["speaking_rate"] == 1.75


def test_speech_rejects_empty_text(anon_client):
    response = anon_client.post("/api/speech", json={"text": "   "})
    assert response.status_code == 400


def _speech_mock(monkeypatch):
    calls = []

    def fake(text, lang="de", speaking_rate=1.0):
        calls.append(text)
        return b"mp3"

    monkeypatch.setattr(tts, "synthesize_speech", fake)
    return calls


def test_speech_rejects_text_over_1000_chars_without_tts_call(anon_client, monkeypatch):
    calls = _speech_mock(monkeypatch)
    assert anon_client.post("/api/speech", json={"text": "a" * 1001}).status_code == 422
    assert calls == []
    assert anon_client.post("/api/speech", json={"text": "a" * 1000}).status_code == 200


def test_speech_budget_60000_chars_per_ip_and_hour(anon_client, monkeypatch):
    calls = _speech_mock(monkeypatch)
    for _ in range(60):
        assert anon_client.post("/api/speech", json={"text": "a" * 1000}).status_code == 200
    assert len(calls) == 60
    response = anon_client.post("/api/speech", json={"text": "b"})
    assert response.status_code == 429
    assert len(calls) == 60


def test_speech_budget_counts_only_stripped_text_and_keeps_empty_400(anon_client, monkeypatch):
    calls = _speech_mock(monkeypatch)
    assert anon_client.post("/api/speech", json={"text": "   "}).status_code == 400
    assert calls == []


def test_speech_budget_counts_stripped_length(anon_client, monkeypatch):
    calls = _speech_mock(monkeypatch)
    for _ in range(59):
        assert anon_client.post("/api/speech", json={"text": "a" * 1000}).status_code == 200
    # 10 Leerzeichen + 990 Zeichen: nur 990 zählen -> 59.990 verbraucht.
    assert anon_client.post("/api/speech", json={"text": " " * 10 + "a" * 990}).status_code == 200
    assert anon_client.post("/api/speech", json={"text": "b" * 10}).status_code == 200
    assert anon_client.post("/api/speech", json={"text": "b"}).status_code == 429


@pytest.mark.parametrize(
    "make_token",
    [
        lambda: auth.create_magic_link_token("x@example.com", auth.INVITE_LINK_MAX_AGE_SECONDS),
        lambda: auth.create_magic_link_token("x@example.com", 900),
    ],
)
def test_one_time_link_token_is_not_accepted_as_session_cookie(anon_client, make_token):
    anon_client.cookies.set(auth.SESSION_COOKIE_NAME, make_token())
    response = anon_client.post("/api/sources", json={"title": "T", "text": "Text"})
    assert response.status_code in (401, 403)


def test_speech_returns_502_when_synthesis_fails(anon_client, monkeypatch):
    def raise_error(text, lang="de", speaking_rate=1.0):
        raise tts.SpeechSynthesisError("boom")

    monkeypatch.setattr(tts, "synthesize_speech", raise_error)

    response = anon_client.post("/api/speech", json={"text": "Hallo"})

    assert response.status_code == 502


def test_ask_rejects_when_captcha_verification_fails(client, monkeypatch):
    client.post("/api/sources", json={"title": "Quelle", "text": "Ein Text."})
    monkeypatch.setattr(captcha, "verify_turnstile_token", lambda token, remote_ip=None: False)

    response = client.post("/api/ask", json={"question": "Frage?"})

    assert response.status_code == 400


def test_ask_rejects_after_rate_limit_exceeded(client):
    client.post("/api/sources", json={"title": "Quelle", "text": "Ein Text."})

    for _ in range(ratelimit.MAX_REQUESTS):
        response = client.post("/api/ask", json={"question": "Frage?"})
        assert response.status_code == 200

    response = client.post("/api/ask", json={"question": "Frage?"})

    assert response.status_code == 429


# --- Kreativ-Modus (2026-08-26) ---


def test_creative_rejects_when_captcha_verification_fails(client, monkeypatch):
    monkeypatch.setattr(captcha, "verify_turnstile_token", lambda token, remote_ip=None: False)

    response = client.post("/api/creative", json={"document": "", "instruction": "Schreibe etwas."})

    assert response.status_code == 400


def test_creative_rejects_after_rate_limit_exceeded(client):
    for _ in range(main_module.CREATIVE_RATE_LIMIT_MAX_REQUESTS):
        response = client.post("/api/creative", json={"document": "", "instruction": "Schreibe etwas."})
        assert response.status_code == 200

    response = client.post("/api/creative", json={"document": "", "instruction": "Schreibe etwas."})

    assert response.status_code == 429
    # Countdown in der Oberfläche (static/creative.js) - knapp unter dem Fenster.
    retry_after = int(response.headers["retry-after"])
    assert 0 < retry_after <= main_module.CREATIVE_RATE_LIMIT_WINDOW_SECONDS


def test_creative_rejects_empty_instruction(client):
    response = client.post("/api/creative", json={"document": "", "instruction": "   "})
    assert response.status_code == 400


def test_creative_rejects_section_over_document_limit(client):
    too_long = "x" * (main_module.CREATIVE_MAX_DOCUMENT_CHARS + 1)
    body = {"document": "", "instruction": "Kürzer.", "section": too_long}
    assert client.post("/api/creative", json=body).status_code == 400
    assert client.post("/api/creative", json={**body, "section": too_long[1:]}).status_code == 200


def test_creative_rejects_instruction_over_length_limit(client):
    too_long = "x" * (main_module.CREATIVE_MAX_INSTRUCTION_CHARS + 1)
    response = client.post("/api/creative", json={"document": "", "instruction": too_long})
    assert response.status_code == 400


def test_creative_rejects_document_over_length_limit(client):
    too_long = "x" * (main_module.CREATIVE_MAX_DOCUMENT_CHARS + 1)
    response = client.post("/api/creative", json={"document": too_long, "instruction": "Kürze das."})
    assert response.status_code == 400


def test_creative_works_without_any_curated_sources(client):
    """Bewusste Abweichung von /api/ask: der Kreativ-Modus soll auch ohne
    kuratierte Quellen funktionieren (z.B. reine Workshop-Methodik, gestützt
    auf Websuche/allgemeines Wissen statt der kuratierten Sammlung)."""
    response = client.post(
        "/api/creative", json={"document": "", "instruction": "Schlage drei Icebreaker vor."}
    )
    assert response.status_code == 200


def test_creative_streams_delta_and_document_events_without_leaking_sources_marker(client, monkeypatch):
    raw = "Erster Teil. ---SOURCES---\n[Web]: Titel — https://example.org/a\n"
    monkeypatch.setattr(
        llm, "stream_creative_response", lambda *a, **k: _FakeCreativeStream(list(raw))
    )

    response = client.post("/api/creative", json={"document": "", "instruction": "Schreibe etwas."})

    result = creative_result(response)
    assert result["document"] == "Erster Teil."
    assert "---SOURCES---" not in result["streamed_text"]
    assert all("---SOURCES---" not in json.dumps(e) for e in result["events"])


def test_creative_uses_document_argument_correctly_for_first_draft_and_revision(client, monkeypatch):
    calls = []

    def fake_stream(instruction, document, chunks, lang="de", section=None, **kwargs):
        calls.append(document)
        return _FakeCreativeStream(["Text."])

    monkeypatch.setattr(llm, "stream_creative_response", fake_stream)

    client.post("/api/creative", json={"document": "", "instruction": "Erster Entwurf."})
    client.post("/api/creative", json={"document": "Bestehender Text.", "instruction": "Kürze das."})

    assert calls == ["", "Bestehender Text."]


def test_creative_passes_section_through_to_stream_creative_response(client, monkeypatch):
    # Nutzerwunsch (2026-08-30): abschnittsweises Überarbeiten - ist im
    # Request-Body ein section-Feld gesetzt, muss es unverändert bei
    # llm.stream_creative_response ankommen (dort entscheidet es über den
    # CREATIVE_SECTION_SYSTEM_PROMPTS-Pfad, siehe app/llm.py). Ohne section
    # bleibt es None (Rückwärtskompatibilität zum Ganzdokument-Pfad).
    calls = []

    def fake_stream(instruction, document, chunks, lang="de", section=None, **kwargs):
        calls.append(section)
        return _FakeCreativeStream(["Text."])

    monkeypatch.setattr(llm, "stream_creative_response", fake_stream)

    client.post(
        "/api/creative",
        json={
            "document": "# Erster Abschnitt\n\nAlter Text.\n\n# Zweiter Abschnitt\n\nWeiterer Text.",
            "instruction": "Kürze das.",
            "section": "# Erster Abschnitt\n\nAlter Text.\n\n",
        },
    )
    client.post("/api/creative", json={"document": "", "instruction": "Erster Entwurf."})

    assert calls == ["# Erster Abschnitt\n\nAlter Text.\n\n", None]


def test_creative_betacodex_sources_come_from_retrieved_curated_chunks(client, monkeypatch):
    client.post(
        "/api/sources",
        json={"title": "Zellstrukturdesign", "text": "Ein Text über Zentrumszellen.", "authors": ["Autor X"]},
    )
    monkeypatch.setattr(
        llm,
        "stream_creative_response",
        lambda instruction, document, chunks, lang="de", section=None, **kwargs: _FakeCreativeStream(
            ["Ein völlig anderer Text, der die Quelle gar nicht erwähnt."]
        ),
    )

    response = client.post(
        "/api/creative", json={"document": "", "instruction": "Schreibe über Zellstrukturdesign."}
    )

    result = creative_result(response)
    assert any(s["title"] == "Zellstrukturdesign" for s in result["sources"]["betacodex"])


def test_creative_betacodex_sources_include_url_reachable_flag(client, monkeypatch):
    """Nutzerwunsch (2026-09-23): eine Quelle mit erkanntem defektem Link
    soll auch im Kreativ-Modus nicht mehr verlinkt werden - das Frontend
    braucht dafür url_reachable in den betacodex_sources."""
    create_res = client.post(
        "/api/sources",
        json={
            "title": "Zellstrukturdesign",
            "url": "https://example.org/kaputt",
            "text": "Ein Text über Zentrumszellen.",
            "authors": ["Autor X"],
        },
    )
    source_id = create_res.json()["id"]
    raw = json.loads(main_module.SOURCES_FILE.read_text())
    raw[source_id]["url_reachable"] = False
    main_module.SOURCES_FILE.write_text(json.dumps(raw))
    monkeypatch.setattr(
        llm,
        "stream_creative_response",
        lambda instruction, document, chunks, lang="de", section=None, **kwargs: _FakeCreativeStream(
            ["Ein völlig anderer Text, der die Quelle gar nicht erwähnt."]
        ),
    )

    response = client.post(
        "/api/creative", json={"document": "", "instruction": "Schreibe über Zellstrukturdesign."}
    )

    result = creative_result(response)
    source = next(s for s in result["sources"]["betacodex"] if s["title"] == "Zellstrukturdesign")
    assert source["url_reachable"] is False


def test_creative_betacodex_sources_deduplicate_multiple_chunks_of_same_source(client, monkeypatch):
    # Lang genug (CHUNK_SIZE = 900 Tokens, siehe app/chunking.py), damit der
    # Import in mehrere Chunks zerlegt wird - bei CREATIVE_TOP_K=6 landen bei
    # nur dieser einen Quelle im Store mehrere ihrer eigenen Chunks unter den
    # Top-Treffern, was die Quellenliste ohne Deduplizierung mehrfach
    # anzeigen würde (genau das vom Nutzer gemeldete Verhalten).
    long_text = "Zentrumszellen tragen Wertschöpfung im Zellstrukturdesign. " * 250
    client.post(
        "/api/sources",
        json={"title": "Zellstrukturdesign", "text": long_text, "authors": ["Autor X"]},
    )
    monkeypatch.setattr(
        llm,
        "stream_creative_response",
        lambda instruction, document, chunks, lang="de", section=None, **kwargs: _FakeCreativeStream(
            ["Text ohne Erwähnung der Quelle."]
        ),
    )

    response = client.post(
        "/api/creative",
        json={"document": "", "instruction": "Schreibe über Zentrumszellen und Zellstrukturdesign."},
    )

    result = creative_result(response)
    betacodex = result["sources"]["betacodex"]
    assert len(betacodex) >= 1
    assert sum(1 for s in betacodex if s["title"] == "Zellstrukturdesign") == 1


def test_creative_betacodex_sources_merge_same_work_and_prefer_the_entry_with_url(client, monkeypatch):
    # Reales Vorkommen: dasselbe Buch liegt als zwei Quellen-Datensätze vor
    # (einer ohne URL) - die Liste zeigte es doppelt, einmal ohne Link.
    for url in (None, "https://example.org/zellstrukturdesign"):
        payload = {"title": "Zellstrukturdesign", "text": "Zentrumszellen tragen Wertschöpfung.", "authors": ["Autor X"]}
        if url:
            payload["url"] = url
        client.post("/api/sources", json=payload)
    monkeypatch.setattr(
        llm,
        "stream_creative_response",
        lambda instruction, document, chunks, lang="de", section=None, **kwargs: _FakeCreativeStream(["Text."]),
    )

    response = client.post(
        "/api/creative", json={"document": "", "instruction": "Schreibe über Zentrumszellen und Zellstrukturdesign."}
    )

    betacodex = creative_result(response)["sources"]["betacodex"]
    assert [(s["title"], s["url"]) for s in betacodex] == [("Zellstrukturdesign", "https://example.org/zellstrukturdesign")]


def test_creative_web_sources_are_filtered_to_real_search_results(client, monkeypatch):
    raw = (
        "Der Text.\n\n---SOURCES---\n"
        "[Web]: Erfunden — https://fake.example/nie-gefunden\n"
        "[Web]: Echt — https://real.example/gefunden\n"
    )
    monkeypatch.setattr(
        llm,
        "stream_creative_response",
        lambda instruction, document, chunks, lang="de", section=None, **kwargs: _FakeCreativeStream(
            [raw], real_web_urls={"https://real.example/gefunden"}
        ),
    )

    response = client.post("/api/creative", json={"document": "", "instruction": "Schreibe etwas."})

    result = creative_result(response)
    assert result["sources"]["web"] == [{"title": "Echt", "url": "https://real.example/gefunden"}]


# --- Konversations-Handoff (2026-08-30) ---
# Nutzerwunsch: "Vollständig öffnen"-Icon im Embed-Widget sowie der
# bestehende "Quelle ansehen/bearbeiten"-Link sollen eine laufende
# Konversation in einen neu geöffneten Tab mitnehmen können (sessionStorage
# ist pro Tab und zusätzlich pro Top-Level-Browsing-Context partitioniert,
# siehe app/conversation_handoff.py) - kurzlebiges, einmal abrufbares
# Server-Handoff statt dessen.

_HANDOFF_TURN = {
    "question": "Was ist der Beta-Kodex?",
    "answer": "Ein Betriebssystem für Organisationen.",
    "sources": [],
}


def test_conversation_handoff_get_returns_posted_history(client):
    post_response = client.post("/api/conversation-handoff", json={"history": [_HANDOFF_TURN]})
    assert post_response.status_code == 200
    token = post_response.json()["token"]

    get_response = client.get(f"/api/conversation-handoff/{token}")

    assert get_response.status_code == 200
    assert get_response.json()["history"][0]["question"] == _HANDOFF_TURN["question"]
    assert get_response.json()["history"][0]["answer"] == _HANDOFF_TURN["answer"]


def test_conversation_handoff_token_is_single_use(client):
    token = client.post("/api/conversation-handoff", json={"history": [_HANDOFF_TURN]}).json()["token"]

    client.get(f"/api/conversation-handoff/{token}")
    second_response = client.get(f"/api/conversation-handoff/{token}")

    assert second_response.status_code == 404


def test_conversation_handoff_rejects_unknown_token(client):
    response = client.get("/api/conversation-handoff/does-not-exist")
    assert response.status_code == 404


def test_conversation_handoff_rejects_empty_history(client):
    response = client.post("/api/conversation-handoff", json={"history": []})
    assert response.status_code == 400


def test_conversation_handoff_rejects_too_many_turns(client):
    too_many = [_HANDOFF_TURN] * (main_module.CONVERSATION_HANDOFF_MAX_TURNS + 1)
    response = client.post("/api/conversation-handoff", json={"history": too_many})
    assert response.status_code == 400


def _realistic_turn(i, text_chars=2000):
    source = {
        "chunk_id": f"c{i}", "source_id": f"s{i}", "title": "Titel " * 5, "authors": ["A B", "C D"],
        "date": "2021-01-01", "url": "https://example.org/x", "listen_url": "https://example.org/y",
        "position": i, "text": "t" * text_chars, "summary": "s" * 300, "summary_ai_generated": True,
        "highlighted_texts": ["h" * 200], "is_web_fallback": False, "allowlist_entry_id": None,
    }
    return {"question": "F" * 500, "answer": "A" * 3500, "sources": [source] * 5}


def test_conversation_handoff_accepts_about_500kb_payload(client):
    history = [_realistic_turn(i) for i in range(30)]
    size = len(json.dumps(history).encode())
    assert 400_000 < size < 650_000
    response = client.post("/api/conversation-handoff", json={"history": history})
    assert response.status_code == 200
    assert response.json()["token"]


def test_conversation_handoff_accepts_payload_just_below_frontend_limit(client):
    # Frontend kürzt auf < 800_000 Bytes; der Server (900_000) lässt Marge für Default-Felder.
    history = [_realistic_turn(i, text_chars=3000) for i in range(100)]
    while len(json.dumps({"history": history}).encode()) >= 800_000:
        history = history[1:]
    assert len(json.dumps({"history": history}).encode()) > 600_000
    response = client.post("/api/conversation-handoff", json={"history": history})
    assert response.status_code == 200


def test_conversation_handoff_rejects_over_max_bytes(client):
    turn = {"question": "F", "answer": "a" * 480_000, "sources": []}
    response = client.post("/api/conversation-handoff", json={"history": [turn, turn]})
    assert main_module.CONVERSATION_HANDOFF_MAX_BYTES == 900_000
    assert response.status_code == 400


def test_conversation_handoff_limit_counts_utf8_bytes(client):
    # 460_000 x "ä" = 920_000 Bytes (> 900_000), aber nur ca. 460_000 Zeichen.
    body = json.dumps({"history": [{"question": "F", "answer": "ä" * 460_000, "sources": []}]}, ensure_ascii=False)
    response = client.post(
        "/api/conversation-handoff", content=body.encode("utf-8"), headers={"Content-Type": "application/json"}
    )
    assert response.status_code == 400


def test_conversation_handoff_rejects_max_turns_plus_one_but_accepts_max_turns(client):
    ok = [_HANDOFF_TURN] * main_module.CONVERSATION_HANDOFF_MAX_TURNS
    assert client.post("/api/conversation-handoff", json={"history": ok}).status_code == 200
    response = client.post("/api/conversation-handoff", json={"history": ok + [_HANDOFF_TURN]})
    assert response.status_code == 400


def test_conversation_handoff_store_rejects_when_global_byte_cap_reached(client, monkeypatch):
    body = {"history": [_HANDOFF_TURN]}
    one = len(main_module.ConversationHandoffIn(**body).model_dump_json().encode())
    monkeypatch.setattr(conversation_handoff, "MAX_TOTAL_BYTES", one * 2 + 10)
    assert client.post("/api/conversation-handoff", json=body).status_code == 200
    assert client.post("/api/conversation-handoff", json=body).status_code == 200
    response = client.post("/api/conversation-handoff", json=body)
    assert response.status_code == 503
    assert response.json()["detail"] == main_module.i18n.get_message("conversation_handoff_store_full", "de")
    en = client.post("/api/conversation-handoff", json=body, headers={"X-Lang": "en"})
    assert en.json()["detail"] == main_module.i18n.get_message("conversation_handoff_store_full", "en")
    assert en.json()["detail"] != response.json()["detail"]


def test_conversation_handoff_store_frees_space_on_pop_and_expiry(client, monkeypatch):
    fake_now = [0.0]
    monkeypatch.setattr(conversation_handoff, "_now", lambda: fake_now[0])
    body = {"history": [_HANDOFF_TURN]}
    one = len(main_module.ConversationHandoffIn(**body).model_dump_json().encode())
    monkeypatch.setattr(conversation_handoff, "MAX_TOTAL_BYTES", one + 10)
    token = client.post("/api/conversation-handoff", json=body).json()["token"]
    assert client.post("/api/conversation-handoff", json=body).status_code == 503
    client.get(f"/api/conversation-handoff/{token}")  # Einmal-Abruf gibt Platz frei
    assert client.post("/api/conversation-handoff", json=body).status_code == 200
    fake_now[0] = conversation_handoff.TTL_SECONDS + 1  # abgelaufen -> Platz frei
    assert client.post("/api/conversation-handoff", json=body).status_code == 200


def test_conversation_handoff_create_requires_size_and_owner():
    with pytest.raises(TypeError):
        conversation_handoff.create([_HANDOFF_TURN], None)


def test_conversation_handoff_owner_share_rejects_third_post_from_same_ip(client, monkeypatch):
    body = {"history": [_HANDOFF_TURN]}
    one = len(main_module.ConversationHandoffIn(**body).model_dump_json().encode())
    monkeypatch.setattr(conversation_handoff, "MAX_BYTES_PER_OWNER", one * 2 + 10)
    assert client.post("/api/conversation-handoff", json=body).status_code == 200
    assert client.post("/api/conversation-handoff", json=body).status_code == 200
    response = client.post("/api/conversation-handoff", json=body)
    assert response.status_code == 503
    assert response.json()["detail"] == main_module.i18n.get_message("conversation_handoff_store_full", "de")
    # F2: andere IP bleibt frei, solange die erste voll ist
    other = TestClient(main_module.app, client=("203.0.113.9", 50000))
    assert other.post("/api/conversation-handoff", json=body).status_code == 200


def test_conversation_handoff_owner_share_is_per_ipv6_prefix(client, monkeypatch):
    body = {"history": [_HANDOFF_TURN]}
    one = len(main_module.ConversationHandoffIn(**body).model_dump_json().encode())
    monkeypatch.setattr(conversation_handoff, "MAX_BYTES_PER_OWNER", one + 10)
    a = TestClient(main_module.app, client=("2001:db8:1:2::1", 50000))
    b = TestClient(main_module.app, client=("2001:db8:1:2:ffff::9", 50000))
    c = TestClient(main_module.app, client=("2001:db8:1:3::1", 50000))
    assert a.post("/api/conversation-handoff", json=body).status_code == 200
    assert b.post("/api/conversation-handoff", json=body).status_code == 503
    assert c.post("/api/conversation-handoff", json=body).status_code == 200


def test_conversation_handoff_rate_limit_is_per_ipv6_prefix(client):
    a = TestClient(main_module.app, client=("2001:db8:5:6::1", 50000))
    b = TestClient(main_module.app, client=("2001:db8:5:6:ffff::9", 50000))
    for _ in range(20):
        assert a.post("/api/conversation-handoff", json={"history": [_HANDOFF_TURN]}).status_code == 200
    assert b.post("/api/conversation-handoff", json={"history": [_HANDOFF_TURN]}).status_code == 429


def test_conversation_handoff_get_rate_limit_is_per_ipv6_prefix(client):
    a = TestClient(main_module.app, client=("2001:db8:7:8::1", 50000))
    b = TestClient(main_module.app, client=("2001:db8:7:8:ffff::9", 50000))
    for _ in range(20):
        assert a.get("/api/conversation-handoff/unbekannt").status_code == 404
    assert b.get("/api/conversation-handoff/unbekannt").status_code == 429


def test_conversation_handoff_owner_share_fits_one_max_handoff_twice():
    from app import routes_ask

    assert conversation_handoff.MAX_BYTES_PER_OWNER >= 2 * routes_ask.CONVERSATION_HANDOFF_MAX_BYTES


def test_conversation_handoff_owner_share_does_not_block_other_owner(monkeypatch):
    monkeypatch.setattr(conversation_handoff, "_store", {})
    monkeypatch.setattr(conversation_handoff, "MAX_BYTES_PER_OWNER", 100)
    conversation_handoff.create([_HANDOFF_TURN], None, 100, "a")
    with pytest.raises(conversation_handoff.StoreFull):
        conversation_handoff.create([_HANDOFF_TURN], None, 1, "a")
    assert conversation_handoff.create([_HANDOFF_TURN], None, 100, "b")


def test_conversation_handoff_owner_share_freed_by_pop_and_expiry(monkeypatch):
    monkeypatch.setattr(conversation_handoff, "_store", {})
    fake_now = [0.0]
    monkeypatch.setattr(conversation_handoff, "_now", lambda: fake_now[0])
    monkeypatch.setattr(conversation_handoff, "MAX_BYTES_PER_OWNER", 100)
    token = conversation_handoff.create([_HANDOFF_TURN], None, 100, "a")
    with pytest.raises(conversation_handoff.StoreFull):
        conversation_handoff.create([_HANDOFF_TURN], None, 1, "a")
    conversation_handoff.pop(token)
    conversation_handoff.create([_HANDOFF_TURN], None, 100, "a")
    fake_now[0] = conversation_handoff.TTL_SECONDS + 1
    assert conversation_handoff.create([_HANDOFF_TURN], None, 100, "a")


def test_conversation_handoff_owner_share_limit_is_exact(monkeypatch):
    monkeypatch.setattr(conversation_handoff, "_store", {})
    monkeypatch.setattr(conversation_handoff, "MAX_BYTES_PER_OWNER", 100)
    conversation_handoff.create([_HANDOFF_TURN], None, 60, "a")
    conversation_handoff.create([_HANDOFF_TURN], None, 40, "a")  # genau 100: erlaubt
    monkeypatch.setattr(conversation_handoff, "_store", {})
    conversation_handoff.create([_HANDOFF_TURN], None, 60, "a")
    with pytest.raises(conversation_handoff.StoreFull):
        conversation_handoff.create([_HANDOFF_TURN], None, 41, "a")  # 101: abgelehnt


def test_conversation_handoff_rejects_when_images_push_size_over_limit(client, monkeypatch):
    from app import routes_ask
    from app.models import ImageRef

    turn = {**_HANDOFF_TURN, "sources": [{"chunk_id": "c", "source_id": "s", "title": "T", "position": 0, "text": "t"}]}
    big = [ImageRef(src="https://i.example.org/a.jpg", alt="x" * 300) for _ in range(3000)]
    monkeypatch.setattr(routes_ask, "_limit_restricted_images", lambda flat, sources: [big for _ in flat])
    response = client.post("/api/conversation-handoff", json={"history": [turn]})
    assert response.status_code == 400
    assert response.json()["detail"] == main_module.i18n.get_message("conversation_handoff_too_large", "de")


def test_conversation_handoff_rejects_after_rate_limit_exceeded(client):
    for _ in range(main_module.CONVERSATION_HANDOFF_RATE_LIMIT_MAX_REQUESTS):
        response = client.post("/api/conversation-handoff", json={"history": [_HANDOFF_TURN]})
        assert response.status_code == 200

    response = client.post("/api/conversation-handoff", json={"history": [_HANDOFF_TURN]})

    assert response.status_code == 429


def test_conversation_handoff_returns_conversation_id(client):
    token = client.post(
        "/api/conversation-handoff", json={"history": [_HANDOFF_TURN], "conversation_id": CID}
    ).json()["token"]

    assert client.get(f"/api/conversation-handoff/{token}").json()["conversation_id"] == CID


def test_conversation_handoff_conversation_id_is_null_when_missing_or_invalid(client):
    for body in ({"history": [_HANDOFF_TURN]}, {"history": [_HANDOFF_TURN], "conversation_id": "kein-uuid"}):
        token = client.post("/api/conversation-handoff", json=body).json()["token"]
        assert client.get(f"/api/conversation-handoff/{token}").json()["conversation_id"] is None


def test_conversation_handoff_expires_after_ttl(client, monkeypatch):
    fake_now = [0.0]
    monkeypatch.setattr(conversation_handoff, "_now", lambda: fake_now[0])

    token = client.post("/api/conversation-handoff", json={"history": [_HANDOFF_TURN]}).json()["token"]
    fake_now[0] = conversation_handoff.TTL_SECONDS + 1

    response = client.get(f"/api/conversation-handoff/{token}")

    assert response.status_code == 404


# Backlog #97: anonymisiertes Log der ersten Frage einer Konversation. Wird
# bewusst VOR der RAG-Suche geloggt (siehe app/main.py ask()) - ein 400 wegen
# fehlender Quellen ist für diese Tests deshalb unerheblich, kein Setup mit
# echten Quellen/Embeddings nötig.


def test_ask_does_not_log_by_default_even_with_is_first_message(client):
    # Der client-Fixture setzt IS_DEV_ENVIRONMENT bewusst auf True (siehe
    # dortigen Kommentar) - deckt sich mit Dev/Stabil, wo NIE geloggt werden
    # soll. Das gilt implizit für ALLE anderen Tests in dieser Datei.
    client.post("/api/ask", json={"question": "Was ist der BetaCodex?", "is_first_message": True})

    assert question_log.list_entries() == []


def test_ask_logs_first_message_outside_dev_environment(client, monkeypatch):
    monkeypatch.setattr(main_module, "IS_DEV_ENVIRONMENT", False)

    client.post("/api/ask", json={"question": "Was ist der BetaCodex?", "is_first_message": True})

    entries = question_log.list_entries()
    assert len(entries) == 1
    assert entries[0]["text"] == "Was ist der BetaCodex?"
    assert entries[0]["timestamp"]


CID = "3f2a9c1e-5b7d-4e8a-9c3b-1a2b3c4d5e6f"
CID2 = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"


def test_ask_logs_follow_up_with_conversation_id(client, monkeypatch):
    monkeypatch.setattr(main_module, "IS_DEV_ENVIRONMENT", False)

    client.post("/api/ask", json={"question": "Folgefrage", "is_first_message": False, "conversation_id": CID})

    entries = question_log.list_entries()
    assert len(entries) == 1
    assert entries[0]["event_types"] == ["follow_up"]
    assert entries[0]["conversation_id"] == CID
    assert entries[0]["text"] == "Folgefrage"


def test_ask_logs_first_question_with_conversation_id(client, monkeypatch):
    monkeypatch.setattr(main_module, "IS_DEV_ENVIRONMENT", False)

    client.post("/api/ask", json={"question": "Erste", "is_first_message": True, "conversation_id": CID})

    entry = question_log.list_entries()[0]
    assert entry["event_types"] == ["first_question"]
    assert entry["conversation_id"] == CID


@pytest.mark.parametrize("bad_id", [None, "kein-uuid", "3F2A9C1E-5B7D-4E8A-9C3B-1A2B3C4D5E6F", "../etc/passwd", ""])
def test_ask_logs_without_conversation_id_field_for_missing_or_invalid_id(client, monkeypatch, bad_id):
    monkeypatch.setattr(main_module, "IS_DEV_ENVIRONMENT", False)
    client.post("/api/sources", json={"title": "Q", "text": "Text."})
    body = {"question": "Frage", "is_first_message": True}
    if bad_id is not None:
        body["conversation_id"] = bad_id

    res = client.post("/api/ask", json=body)

    assert res.status_code == 200
    entries = question_log.list_entries()
    assert len(entries) == 1
    assert "conversation_id" not in entries[0]


def test_ask_rejects_conversation_id_over_64_chars(client, monkeypatch):
    monkeypatch.setattr(main_module, "IS_DEV_ENVIRONMENT", False)

    res = client.post("/api/ask", json={"question": "Frage", "conversation_id": "a" * 65})

    assert res.status_code == 422
    assert question_log.list_entries() == []


def test_ask_does_not_log_in_dev_environment_even_for_follow_ups(client):
    client.post("/api/ask", json={"question": "Folgefrage", "conversation_id": CID})

    assert question_log.list_entries() == []


def test_ask_truncates_logged_question_text(client, monkeypatch):
    monkeypatch.setattr(main_module, "IS_DEV_ENVIRONMENT", False)
    limit = main_module.ANSWER_FEEDBACK_MAX_QUESTION_CHARS

    client.post("/api/ask", json={"question": "q" * (limit + 50), "conversation_id": CID})

    text = question_log.list_entries()[0]["text"]
    assert text == "q" * (limit - 1) + "…"


def test_ask_attaches_answers_to_the_right_entry_with_interleaved_conversations(client, monkeypatch):
    monkeypatch.setattr(main_module, "IS_DEV_ENVIRONMENT", False)
    monkeypatch.setattr(llm, "stream_answer_question", lambda question, *a, **k: iter([f"Zu {question} gilt Folgendes."]))
    client.post("/api/sources", json={"title": "Q", "text": "Text."})

    for cid, q, first in [(CID, "A1", True), (CID2, "B1", True), (CID, "A2", False), (CID2, "B2", False)]:
        client.post("/api/ask", json={"question": q, "is_first_message": first, "conversation_id": cid})

    by_text = {e["text"]: e for e in question_log.list_entries()}
    assert {t: (e["conversation_id"], e["answer"]) for t, e in by_text.items()} == {
        "A1": (CID, "Zu A1 gilt Folgendes."),
        "A2": (CID, "Zu A2 gilt Folgendes."),
        "B1": (CID2, "Zu B1 gilt Folgendes."),
        "B2": (CID2, "Zu B2 gilt Folgendes."),
    }


def test_ask_logs_no_answer_on_follow_up_as_one_entry_with_two_labels(client, monkeypatch):
    monkeypatch.setattr(main_module, "IS_DEV_ENVIRONMENT", False)
    monkeypatch.setattr(
        llm, "stream_answer_question", lambda *a, **k: iter(["Die vorliegende Quellenlage gibt darauf keine Antwort."])
    )
    client.post("/api/sources", json={"title": "Q", "text": "Text."})

    client.post("/api/ask", json={"question": "Folge ohne Antwort", "is_first_message": False, "conversation_id": CID})

    entries = question_log.list_entries()
    assert len(entries) == 1
    assert entries[0]["event_types"] == ["follow_up", "no_answer"]


def test_feedback_on_no_answer_with_same_id_and_question_lands_in_that_entry(client, monkeypatch):
    # Der Log-Eintrag trägt den kurzen Absage-Satz, das Frontend schickt die
    # lange Erklärung als answer - der Abgleich läuft deshalb über ID + Frage.
    monkeypatch.setattr(main_module, "IS_DEV_ENVIRONMENT", False)
    monkeypatch.setattr(
        llm, "stream_answer_question", lambda *a, **k: iter(["Die vorliegende Quellenlage gibt darauf keine Antwort."])
    )
    client.post("/api/sources", json={"title": "Q", "text": "Text."})
    client.post("/api/ask", json={"question": "Absage?", "is_first_message": True, "conversation_id": CID})

    client.post(
        "/api/answer-feedback",
        json={
            "question": "Absage?",
            "answer": main_module.NO_ANSWER_EXPLANATIONS["de"],
            "feedback": "bad",
            "conversation_id": CID,
        },
    )

    entries = question_log.list_entries()
    assert len(entries) == 1
    assert entries[0]["feedback"] == "bad"
    assert "feedback" in entries[0]["event_types"] and "no_answer" in entries[0]["event_types"]


def test_feedback_with_same_id_but_other_question_creates_new_entry_with_id(client, monkeypatch):
    monkeypatch.setattr(main_module, "IS_DEV_ENVIRONMENT", False)
    question_log.log_question("Erste Frage", CID)

    client.post(
        "/api/answer-feedback",
        json={"question": "Ganz andere Frage", "answer": "Antwort.", "feedback": "good", "conversation_id": CID},
    )

    entries = {e["text"]: e for e in question_log.list_entries()}
    assert "feedback" not in entries["Erste Frage"]
    assert entries["Ganz andere Frage"]["conversation_id"] == CID
    assert entries["Ganz andere Frage"]["feedback"] == "good"


def test_feedback_without_id_keeps_old_text_and_answer_matching(client, monkeypatch):
    monkeypatch.setattr(main_module, "IS_DEV_ENVIRONMENT", False)
    entry_id = question_log.log_question("Frage", CID)
    question_log.set_answer(entry_id, "Die Antwort.")

    client.post("/api/answer-feedback", json={"question": "Frage", "answer": "Die Antwort.", "feedback": "good"})

    entries = question_log.list_entries()
    assert len(entries) == 1 and entries[0]["feedback"] == "good"


def test_answer_feedback_rejects_conversation_id_over_64_chars(client):
    res = client.post(
        "/api/answer-feedback",
        json={"question": "F", "answer": "A", "feedback": "good", "conversation_id": "a" * 65},
    )
    assert res.status_code == 422


def test_ask_still_answers_and_keeps_a_broken_log_file_untouched(client, monkeypatch):
    monkeypatch.setattr(main_module, "IS_DEV_ENVIRONMENT", False)
    question_log.QUESTION_LOG_FILE.write_bytes(b"[{kaputt")
    client.post("/api/sources", json={"title": "Q", "text": "Text."})

    res = client.post("/api/ask", json={"question": "Frage", "is_first_message": True, "conversation_id": CID})

    events = [json.loads(line) for line in res.text.splitlines()]
    assert res.status_code == 200 and events[-1]["type"] == "done"
    assert question_log.QUESTION_LOG_FILE.read_bytes() == b"[{kaputt"


def test_ask_does_not_log_system_admins_own_questions(anon_client, monkeypatch):
    # Reihenfolge wichtig: login() setzt das Session-Cookie mit
    # secure=not IS_DEV_ENVIRONMENT - würde IS_DEV_ENVIRONMENT VORHER auf
    # False gepatcht, wäre es ein "Secure"-Cookie, das der TestClient über
    # das ungesicherte "http://testserver" nie zurückschickt (siehe Kommentar
    # beim client-Fixture) - der Admin bliebe dann scheinbar ausgeloggt.
    login(anon_client, "admin@test.local", users.SYSTEM_ADMIN)
    monkeypatch.setattr(main_module, "IS_DEV_ENVIRONMENT", False)

    anon_client.post("/api/ask", json={"question": "Testfrage des Admins", "is_first_message": True})

    assert question_log.list_entries() == []


def test_ask_still_logs_quellen_pfleger_questions(client, monkeypatch):
    # Abgrenzung zum Admin-Ausschluss: die eigene Nutzung von Quellen-
    # Pfleger:innen bleibt ein sinnvolles Signal (vom Nutzer explizit
    # bestätigt) - der client-Fixture ist bereits als PFLEGER eingeloggt.
    monkeypatch.setattr(main_module, "IS_DEV_ENVIRONMENT", False)

    client.post("/api/ask", json={"question": "Frage einer Pflegerin", "is_first_message": True})

    entries = question_log.list_entries()
    assert len(entries) == 1
    assert entries[0]["text"] == "Frage einer Pflegerin"


# Backlog #115: X-Robots-Tag darf die echte Produktivinstanz nicht an der
# Suchmaschinen-Indexierung hindern - nur Dev/Stabil (IS_DEV_ENVIRONMENT)
# sollen ihn setzen.


def test_x_robots_tag_present_in_dev_environment(client):
    # client-Fixture setzt IS_DEV_ENVIRONMENT bewusst auf True.
    response = client.get("/api/version")

    assert response.headers["x-robots-tag"] == "noindex, nofollow, noarchive"


def test_x_robots_tag_absent_outside_dev_environment(client, monkeypatch):
    monkeypatch.setattr(main_module, "IS_DEV_ENVIRONMENT", False)

    response = client.get("/api/version")

    assert "x-robots-tag" not in response.headers


def test_get_question_log_requires_login(anon_client):
    response = anon_client.get("/api/question-log")
    assert response.status_code == 403


def test_question_log_endpoints_reject_quellen_pfleger(client):
    # Idee 56580b6e: das Log enthält jetzt jede Frage - nur System-Admin.
    assert client.get("/api/question-log").status_code == 403
    assert client.get("/api/question-log/some-id").status_code == 403
    assert client.delete("/api/question-log/some-id").status_code == 403
    assert client.delete(f"/api/question-log/conversation/{CID}").status_code == 403


def test_get_question_log_returns_entries_for_admin_with_conversation_id(admin_client):
    question_log.log_question("Frage mit Chat", CID)
    question_log.log_question("Altbestand-artig")

    response = admin_client.get("/api/question-log")

    assert response.status_code == 200
    by_text = {e["text"]: e for e in response.json()}
    assert by_text["Frage mit Chat"]["conversation_id"] == CID
    assert by_text["Altbestand-artig"]["conversation_id"] is None


def test_ask_logs_the_app_version(client, monkeypatch):
    # Idee 7a0fe1f7
    monkeypatch.setattr(main_module, "IS_DEV_ENVIRONMENT", False)
    monkeypatch.setattr(question_log, "APP_VERSION", "v9.9.9")

    client.post("/api/ask", json={"question": "Mit Version", "is_first_message": True})

    assert question_log.list_entries()[0]["version"] == "v9.9.9"


def test_get_question_log_returns_version_and_null_for_old_entries(admin_client, monkeypatch):
    monkeypatch.setattr(question_log, "APP_VERSION", "v9.9.9")
    question_log.log_question("Neu", CID)
    entries = question_log.list_entries()
    question_log._save(entries + [{"id": "alt", "event_types": ["first_question"], "text": "Alt", "timestamp": "2026-01-01T00:00:00+00:00"}])

    by_text = {e["text"]: e for e in admin_client.get("/api/question-log?include_answers=false").json()}
    assert by_text["Neu"]["version"] == "v9.9.9"
    assert by_text["Alt"]["version"] is None
    assert admin_client.get(f"/api/question-log/{entries[0]['id']}").json()["version"] == "v9.9.9"


def test_get_question_log_can_omit_answers_and_flag_which_entries_have_one(admin_client):
    entry_id = question_log.log_question("Mit Antwort?", CID)
    question_log.set_answer(entry_id, "Ja, hier.")
    question_log.log_question("Ohne Antwort", CID)

    lean = {e["text"]: e for e in admin_client.get("/api/question-log?include_answers=false").json()}
    full = {e["text"]: e for e in admin_client.get("/api/question-log").json()}

    assert lean["Mit Antwort?"]["answer"] is None and lean["Mit Antwort?"]["has_answer"] is True
    assert lean["Mit Antwort?"]["conversation_id"] == CID
    assert lean["Ohne Antwort"]["has_answer"] is False
    assert full["Mit Antwort?"]["answer"] == "Ja, hier."


def test_get_single_question_log_entry_returns_answer_or_404(admin_client):
    entry_id = question_log.log_question("Frage?")
    question_log.set_answer(entry_id, "Volle Antwort.")

    ok = admin_client.get(f"/api/question-log/{entry_id}")
    missing = admin_client.get("/api/question-log/does-not-exist")

    assert ok.status_code == 200 and ok.json()["answer"] == "Volle Antwort."
    assert missing.status_code == 404


def test_get_single_question_log_entry_requires_login(anon_client):
    assert anon_client.get("/api/question-log/some-id").status_code == 403


def test_delete_question_log_entry_requires_login(anon_client):
    response = anon_client.delete("/api/question-log/some-id")
    assert response.status_code == 403


def test_delete_question_log_entry_returns_404_for_unknown_id(admin_client):
    response = admin_client.delete("/api/question-log/does-not-exist")
    assert response.status_code == 404


def test_delete_question_log_entry_removes_it(admin_client):
    entry_id = question_log.log_question("Frage einer Pflegerin")

    response = admin_client.delete(f"/api/question-log/{entry_id}")

    assert response.status_code == 200
    assert question_log.list_entries() == []


def test_delete_conversation_removes_only_entries_of_that_id(admin_client):
    question_log.log_question("A1", CID)
    question_log.log_question("A2", CID, first=False)
    question_log.log_question("B1", CID2)
    question_log.log_question("Alt")

    response = admin_client.delete(f"/api/question-log/conversation/{CID}")

    assert response.status_code == 200 and response.json()["detail"]
    assert sorted(e["text"] for e in question_log.list_entries()) == ["Alt", "B1"]


def test_delete_conversation_returns_404_for_unknown_id(admin_client):
    question_log.log_question("A1", CID)

    response = admin_client.delete(f"/api/question-log/conversation/{CID2}")

    assert response.status_code == 404
    assert len(question_log.list_entries()) == 1


def test_delete_conversation_requires_login(anon_client):
    assert anon_client.delete(f"/api/question-log/conversation/{CID}").status_code == 403


def test_question_log_entries_have_first_question_event_type(client, monkeypatch):
    monkeypatch.setattr(main_module, "IS_DEV_ENVIRONMENT", False)
    client.post("/api/ask", json={"question": "Frage einer Pflegerin", "is_first_message": True})

    entries = question_log.list_entries()

    assert entries[0]["event_types"] == ["first_question"]
    assert entries[0].get("feedback") is None


def test_first_question_log_entry_gets_answer_attached(client, monkeypatch):
    # Nutzerwunsch (Livegang-Vorbereitung, 2026-09-10): log_question() läuft
    # bewusst VOR der RAG-Suche/Antwort-Erzeugung (siehe app/main.py: ask()),
    # die Antwort wird deshalb erst nachträglich per question_log.set_answer
    # ergänzt, sobald _ask_event_stream sie fertig hat.
    monkeypatch.setattr(main_module, "IS_DEV_ENVIRONMENT", False)
    client.post("/api/sources", json={"title": "Q", "text": "Text."})

    res = client.post("/api/ask", json={"question": "Frage einer Pflegerin", "is_first_message": True})
    assert res.status_code == 200

    entries = question_log.list_entries()

    assert entries[0]["event_types"] == ["first_question"]
    assert entries[0]["answer"] == "Testantwort [1]."


def test_question_log_normalizes_legacy_entries_without_event_type(client, monkeypatch):
    # Rückwärtskompatibilität: vor der Einführung mehrerer Ereignistypen
    # gespeicherte Einträge haben noch kein event_type-Feld.
    monkeypatch.setattr(
        question_log,
        "_load",
        lambda: [{"text": "Alte Frage", "timestamp": "2026-01-01T00:00:00+00:00"}],
    )

    entries = question_log.list_entries()

    assert entries[0]["event_types"] == ["first_question"]


def test_ask_logs_no_answer_event_when_model_says_it_cannot_answer(client, monkeypatch):
    # Nutzerwunsch (2026-09-01, realer Fall "Andreas Schlegel und
    # Zeitorientierung"): die Systemanweisung gibt dem Modell diesen Satz
    # WÖRTLICH vor (siehe app/llm.py SYSTEM_PROMPTS) - ein Substring-Check
    # auf genau diesen Satz reicht deshalb, um den Fall zu erkennen.
    monkeypatch.setattr(main_module, "IS_DEV_ENVIRONMENT", False)
    monkeypatch.setattr(
        llm,
        "stream_answer_question",
        lambda *a, **k: iter(["Die vorliegende Quellenlage gibt darauf keine Antwort."]),
    )
    client.post("/api/sources", json={"title": "Q", "text": "Text zu einem anderen Thema."})

    client.post("/api/ask", json={"question": "Was ist Andreas Schlegels Sicht auf Zeitorientierung?"})

    entries = question_log.list_entries()
    no_answer_entries = [e for e in entries if "no_answer" in e["event_types"]]
    assert len(no_answer_entries) == 1
    assert no_answer_entries[0]["event_types"] == ["follow_up", "no_answer"]
    assert no_answer_entries[0]["text"] == "Was ist Andreas Schlegels Sicht auf Zeitorientierung?"
    assert no_answer_entries[0]["answer"] == "Die vorliegende Quellenlage gibt darauf keine Antwort."


def test_ask_shows_friendly_explanation_instead_of_bare_no_answer_phrase(client, monkeypatch):
    """Nutzerwunsch (2026-09-25): statt des knappen Absage-Satzes sehen
    Nutzer:innen eine freundliche, erklärende Antwort - auch im Stream. Das
    Fragen-Log bekommt weiter den kurzen Satz (Lückenanalyse)."""
    monkeypatch.setattr(main_module, "IS_DEV_ENVIRONMENT", False)
    raw = "Die vorliegende Quellenlage gibt darauf keine Antwort."
    monkeypatch.setattr(llm, "stream_answer_question", lambda *a, **k: iter(raw[i : i + 5] for i in range(0, len(raw), 5)))
    client.post("/api/sources", json={"title": "Q", "text": "Text zu einem anderen Thema."})

    res = client.post("/api/ask", json={"question": "Frage ohne Antwort?", "is_first_message": True})

    events = [json.loads(line) for line in res.text.splitlines()]
    streamed = "".join(e["text"] for e in events if e["type"] == "delta")
    answer = [e["answer"] for e in events if e["type"] == "answer"][-1]
    assert answer == main_module.NO_ANSWER_EXPLANATIONS["de"]
    assert streamed == answer
    assert "Quellenlage" not in streamed
    entries = question_log.list_entries()
    assert entries[0]["answer"] == raw
    assert "no_answer" in entries[0]["event_types"]


def test_ask_shows_english_explanation_for_english_no_answer_phrase(client, monkeypatch):
    monkeypatch.setattr(llm, "stream_answer_question", lambda *a, **k: iter(["The available sources do not answer this."]))
    client.post("/api/sources", json={"title": "Q", "text": "Text."})

    res = client.post("/api/ask", json={"question": "Unanswerable?"}, headers={"X-Lang": "en"})

    answer = [json.loads(line)["answer"] for line in res.text.splitlines() if json.loads(line)["type"] == "answer"][-1]
    assert answer == main_module.NO_ANSWER_EXPLANATIONS["en"]


def test_ask_drops_no_answer_lead_when_content_follows(client, monkeypatch):
    """Nutzerwunsch (2026-09-24): der Absage-Satz vor einer echten
    Teilantwort fällt weg - auch im Stream (in kleinen Stücken geliefert)
    taucht er nie auf. Für die Lückenanalyse bleibt das no_answer-Ereignis."""
    monkeypatch.setattr(main_module, "IS_DEV_ENVIRONMENT", False)
    raw = (
        "Die vorliegende Quellenlage gibt darauf keine Antwort.\n\n"
        "Handelsbanken hat knapp 12.000 Mitarbeitende weltweit [1]. Eine Zahl für Deutschland nennen die Quellen nicht."
    )
    monkeypatch.setattr(llm, "stream_answer_question", lambda *a, **k: iter(raw[i : i + 7] for i in range(0, len(raw), 7)))
    client.post("/api/sources", json={"title": "Q", "text": "Handelsbanken hat knapp 12.000 Mitarbeitende weltweit."})

    res = client.post("/api/ask", json={"question": "Mitarbeitende Handelsbanken Deutschland?"})

    events = [json.loads(line) for line in res.text.splitlines()]
    streamed = "".join(e["text"] for e in events if e["type"] == "delta")
    answer = [e["answer"] for e in events if e["type"] == "answer"][-1]
    assert streamed == answer
    assert answer.startswith("Handelsbanken hat knapp 12.000")
    assert "Quellenlage" not in streamed
    no_answer_entries = [e for e in question_log.list_entries() if "no_answer" in e["event_types"]]
    assert [e["answer"] for e in no_answer_entries] == [answer]


def test_ask_merges_no_answer_into_existing_first_question_entry(client, monkeypatch):
    """Regressionstest (Bug 2026-09-14, per Screenshot gemeldet): eine
    Frage, die sowohl die erste Frage einer Konversation ist als auch keine
    Antwort fand, darf nur EINEN Log-Eintrag mit beiden Labels erzeugen,
    nicht zwei separate mit identischem Text."""
    monkeypatch.setattr(main_module, "IS_DEV_ENVIRONMENT", False)
    monkeypatch.setattr(
        llm,
        "stream_answer_question",
        lambda *a, **k: iter(["Die vorliegende Quellenlage gibt darauf keine Antwort."]),
    )
    client.post("/api/sources", json={"title": "Q", "text": "Text zu einem anderen Thema."})

    client.post(
        "/api/ask",
        json={"question": "Frage ohne Antwort", "is_first_message": True},
    )

    entries = question_log.list_entries()
    assert len(entries) == 1
    assert set(entries[0]["event_types"]) == {"first_question", "no_answer"}


def test_ask_does_not_log_no_answer_event_for_a_real_answer(client, monkeypatch):
    monkeypatch.setattr(main_module, "IS_DEV_ENVIRONMENT", False)
    client.post("/api/sources", json={"title": "Q", "text": "Der BetaCodex beschreibt zwölf Prinzipien."})

    client.post("/api/ask", json={"question": "Was ist der BetaCodex?"})

    entries = question_log.list_entries()
    assert [e for e in entries if "no_answer" in e["event_types"]] == []


def test_ask_does_not_log_no_answer_event_in_dev_environment(client, monkeypatch):
    # client-Fixture setzt IS_DEV_ENVIRONMENT bewusst auf True.
    monkeypatch.setattr(
        llm,
        "stream_answer_question",
        lambda *a, **k: iter(["Die vorliegende Quellenlage gibt darauf keine Antwort."]),
    )
    client.post("/api/sources", json={"title": "Q", "text": "Text."})

    client.post("/api/ask", json={"question": "Frage ohne Antwort?"})

    assert question_log.list_entries() == []


def test_answer_feedback_logs_entry_with_question_answer_and_value(client, monkeypatch):
    monkeypatch.setattr(main_module, "IS_DEV_ENVIRONMENT", False)
    monkeypatch.setattr(question_log, "APP_VERSION", "v9.9.9")

    response = client.post(
        "/api/answer-feedback",
        json={"question": "Was ist der BetaCodex?", "answer": "Antworttext [1].", "feedback": "good"},
    )

    assert response.status_code == 200
    entries = question_log.list_entries()
    assert len(entries) == 1
    assert entries[0] == {
        "id": entries[0]["id"],
        "event_types": ["feedback"],
        "text": "Was ist der BetaCodex?",
        "answer": "Antworttext [1].",
        "feedback": "good",
        "timestamp": entries[0]["timestamp"],
        "version": "v9.9.9",
    }


def test_answer_feedback_from_creative_mode_is_logged_with_mode_marker(client, monkeypatch):
    monkeypatch.setattr(main_module, "IS_DEV_ENVIRONMENT", False)

    response = client.post(
        "/api/answer-feedback",
        json={"question": "Schreibe einen Blogpost.", "answer": "# Titel\n\nText.", "feedback": "bad", "mode": "creative"},
    )

    assert response.status_code == 200
    entry = question_log.list_entries()[0]
    assert entry["event_types"] == ["feedback"]
    assert (entry["text"], entry["answer"], entry["feedback"], entry["mode"]) == (
        "Schreibe einen Blogpost.",
        "# Titel\n\nText.",
        "bad",
        "creative",
    )


def test_answer_feedback_rejects_unknown_mode(client, monkeypatch):
    monkeypatch.setattr(main_module, "IS_DEV_ENVIRONMENT", False)

    response = client.post(
        "/api/answer-feedback",
        json={"question": "Frage?", "answer": "Antwort.", "feedback": "good", "mode": "quatsch"},
    )

    assert response.status_code == 400
    assert question_log.list_entries() == []


def test_answer_feedback_truncates_too_long_question_and_answer_instead_of_rejecting(client, monkeypatch):
    monkeypatch.setattr(main_module, "IS_DEV_ENVIRONMENT", False)
    max_q = main_module.ANSWER_FEEDBACK_MAX_QUESTION_CHARS
    max_a = main_module.ANSWER_FEEDBACK_MAX_ANSWER_CHARS

    response = client.post(
        "/api/answer-feedback",
        json={"question": "q" * (max_q + 500), "answer": "a" * (max_a + 500), "feedback": "good"},
    )

    assert response.status_code == 200
    entry = question_log.list_entries()[0]
    assert entry["feedback"] == "good"
    assert entry["text"] == "q" * (max_q - 1) + "…" and len(entry["text"]) == max_q
    assert entry["answer"] == "a" * (max_a - 1) + "…" and len(entry["answer"]) == max_a


def test_answer_feedback_keeps_texts_exactly_at_the_limit_unchanged(client, monkeypatch):
    monkeypatch.setattr(main_module, "IS_DEV_ENVIRONMENT", False)
    max_q = main_module.ANSWER_FEEDBACK_MAX_QUESTION_CHARS
    max_a = main_module.ANSWER_FEEDBACK_MAX_ANSWER_CHARS

    client.post("/api/answer-feedback", json={"question": "x" * max_q, "answer": "y" * max_a, "feedback": "bad"})

    entry = question_log.list_entries()[0]
    assert (entry["text"], entry["answer"]) == ("x" * max_q, "y" * max_a)


def test_answer_feedback_rejects_invalid_value(client, monkeypatch):
    monkeypatch.setattr(main_module, "IS_DEV_ENVIRONMENT", False)

    response = client.post(
        "/api/answer-feedback",
        json={"question": "Frage?", "answer": "Antwort.", "feedback": "meh"},
    )

    assert response.status_code == 400
    assert question_log.list_entries() == []


def test_answer_feedback_does_not_require_captcha(client, monkeypatch):
    # Bewusst analog zu /api/speak: nur nach einer bereits erfolgreich
    # beantworteten /api/ask-Anfrage erreichbar, siehe AnswerFeedbackIn.
    monkeypatch.setattr(captcha, "verify_turnstile_token", lambda token, remote_ip=None: False)
    monkeypatch.setattr(main_module, "IS_DEV_ENVIRONMENT", False)

    response = client.post(
        "/api/answer-feedback",
        json={"question": "Frage?", "answer": "Antwort.", "feedback": "bad"},
    )

    assert response.status_code == 200


def test_answer_feedback_not_logged_in_dev_environment(client):
    # client-Fixture setzt IS_DEV_ENVIRONMENT bewusst auf True.
    response = client.post(
        "/api/answer-feedback",
        json={"question": "Frage?", "answer": "Antwort.", "feedback": "good"},
    )

    assert response.status_code == 200
    assert question_log.list_entries() == []


def test_answer_feedback_rejects_after_rate_limit_exceeded(client, monkeypatch):
    monkeypatch.setattr(main_module, "IS_DEV_ENVIRONMENT", False)
    for _ in range(30):
        response = client.post(
            "/api/answer-feedback",
            json={"question": "Frage?", "answer": "Antwort.", "feedback": "good"},
        )
        assert response.status_code == 200

    response = client.post(
        "/api/answer-feedback",
        json={"question": "Frage?", "answer": "Antwort.", "feedback": "good"},
    )

    assert response.status_code == 429


def test_feedback_sends_mail_to_admin_and_returns_confirmation(client, monkeypatch):
    monkeypatch.setenv("SYSTEM_ADMIN_EMAIL", "admin@test.local")
    calls = []
    monkeypatch.setattr(mail, "send_mail", lambda to, subject, body: calls.append((to, subject, body)))

    response = client.post(
        "/api/feedback", json={"message": "Tolles Tool!", "email": "nutzer@test.local"}
    )

    assert response.status_code == 200
    assert len(calls) == 1
    to, subject, body = calls[0]
    assert to == "admin@test.local"
    assert "Tolles Tool!" in body
    assert "nutzer@test.local" in body


def test_feedback_uses_placeholder_when_email_omitted(client, monkeypatch):
    monkeypatch.setenv("SYSTEM_ADMIN_EMAIL", "admin@test.local")
    calls = []
    monkeypatch.setattr(mail, "send_mail", lambda to, subject, body: calls.append((to, subject, body)))

    client.post("/api/feedback", json={"message": "Anonymes Feedback."})

    body = calls[0][2]
    assert "(keine Angabe)" in body


def test_feedback_rejects_empty_message(client, monkeypatch):
    calls = []
    monkeypatch.setattr(mail, "send_mail", lambda to, subject, body: calls.append((to, subject, body)))

    response = client.post("/api/feedback", json={"message": "   "})

    assert response.status_code == 400
    assert calls == []


def test_feedback_rejects_when_captcha_verification_fails(client, monkeypatch):
    monkeypatch.setattr(captcha, "verify_turnstile_token", lambda token, remote_ip=None: False)

    response = client.post("/api/feedback", json={"message": "Feedback."})

    assert response.status_code == 400


def test_feedback_rejects_after_rate_limit_exceeded(client):
    for _ in range(3):
        response = client.post("/api/feedback", json={"message": "Feedback."})
        assert response.status_code == 200

    response = client.post("/api/feedback", json={"message": "Feedback."})

    assert response.status_code == 429


def test_ask_returns_answer_with_sources(client):
    client.post(
        "/api/sources",
        json={
            "title": "BetaCodex Quelle",
            "authors": ["Autor Y"],
            "date": "2023-05-01",
            "url": "https://example.org/quelle",
            "text": "Der BetaCodex beschreibt Prinzipien dezentraler Organisation.",
        },
    )

    response = client.post("/api/ask", json={"question": "Was beschreibt der BetaCodex?"})

    assert response.status_code == 200
    data = ask_result(response)
    assert data["answer"] == "Testantwort [1]."
    assert len(data["sources"]) == 1
    assert data["sources"][0]["title"] == "BetaCodex Quelle"
    assert data["sources"][0]["authors"] == ["Autor Y"]


def test_ask_marks_source_url_reachable_false_when_link_check_failed(client):
    """Nutzerwunsch (2026-09-23): eine Quelle mit erkanntem defektem Link
    soll auch im Konversationsmodus nicht mehr verlinkt werden - das
    Frontend braucht dafür url_reachable in den /api/ask-Quellen."""
    create_res = client.post(
        "/api/sources",
        json={
            "title": "Quelle mit defektem Link",
            "url": "https://example.org/kaputt",
            "text": "Der BetaCodex beschreibt Prinzipien dezentraler Organisation.",
        },
    )
    source_id = create_res.json()["id"]
    raw = json.loads(main_module.SOURCES_FILE.read_text())
    raw[source_id]["url_reachable"] = False
    main_module.SOURCES_FILE.write_text(json.dumps(raw))

    response = client.post("/api/ask", json={"question": "Was beschreibt der BetaCodex?"})

    data = ask_result(response)
    assert data["sources"][0]["url_reachable"] is False


def test_ask_marks_source_url_reachable_none_by_default(client):
    client.post(
        "/api/sources",
        json={
            "title": "BetaCodex Quelle",
            "url": "https://example.org/quelle",
            "text": "Der BetaCodex beschreibt Prinzipien dezentraler Organisation.",
        },
    )

    response = client.post("/api/ask", json={"question": "Was beschreibt der BetaCodex?"})

    data = ask_result(response)
    assert data["sources"][0]["url_reachable"] is None


def test_ask_reranks_by_relevance_score_among_similar_matches(client, monkeypatch):
    """Backlog #51: der Relevanzscore einer Quelle muss das Ranking der
    Top-k-Treffer beeinflussen - eine embedding-mäßig etwas weiter
    entfernte, aber hoch bewertete Quelle soll eine näher liegende, aber
    niedrig bewertete Quelle bei top_k=1 verdrängen können."""
    embedding_by_text = {
        "Näher am Anfrageembedding, aber niedrig bewertete Quelle.": [1.0, 0.0],
        "Etwas weiter entfernt, aber hoch bewertete Quelle.": [0.0, 1.0954],
    }
    monkeypatch.setattr(embeddings, "embed_passages", lambda texts: [embedding_by_text[t] for t in texts])
    monkeypatch.setattr(embeddings, "embed_query", lambda text: [0.0, 0.0])

    client.post(
        "/api/sources",
        json={
            "title": "Niedrig bewertet, aber näher",
            "authors": ["Autor Nah"],
            "text": "Näher am Anfrageembedding, aber niedrig bewertete Quelle.",
            "relevance_score": 1,
        },
    )
    client.post(
        "/api/sources",
        json={
            "title": "Hoch bewertet, aber weiter entfernt",
            "authors": ["Autor Fern"],
            "text": "Etwas weiter entfernt, aber hoch bewertete Quelle.",
            "relevance_score": 10,
        },
    )

    response = client.post("/api/ask", json={"question": "Frage?", "top_k": 1})

    data = ask_result(response)
    assert len(data["sources"]) == 1
    assert data["sources"][0]["title"] == "Hoch bewertet, aber weiter entfernt"


def test_ask_finds_mentioned_authors_source_even_when_embedding_is_farther(client, monkeypatch):
    # Nutzerwunsch (2026-08-31, realer Fall): "Erzähle mir etwas über die
    # Arbeiten von X" ist thematisch zu unspezifisch, um gegen den Rest des
    # Korpus per reiner Vektor-Ähnlichkeit zuverlässig zu gewinnen - wird die
    # Autorin/der Autor wörtlich in der Frage genannt, muss ihre/seine
    # eigene Quelle trotzdem einen Platz bekommen, auch wenn eine andere,
    # unbeteiligte Quelle embedding-mäßig näher am Anfrageembedding liegt.
    embedding_by_text = {
        "Näher am Anfrageembedding, aber von unbeteiligter Autor:in.": [1.0, 0.0],
        "Weiter entfernt, aber tatsächlich von der gefragten Autorin.": [0.0, 1.0954],
    }
    monkeypatch.setattr(embeddings, "embed_passages", lambda texts: [embedding_by_text[t] for t in texts])
    monkeypatch.setattr(embeddings, "embed_query", lambda text: [0.0, 0.0])

    client.post(
        "/api/sources",
        json={
            "title": "Unbeteiligte Quelle",
            "authors": ["Autor Unbeteiligt"],
            "text": "Näher am Anfrageembedding, aber von unbeteiligter Autor:in.",
        },
    )
    client.post(
        "/api/sources",
        json={
            "title": "Quelle der gefragten Autorin",
            "authors": ["Merrelyn Testperson"],
            "text": "Weiter entfernt, aber tatsächlich von der gefragten Autorin.",
        },
    )

    response = client.post(
        "/api/ask",
        json={"question": "Erzähle mir etwas über die Arbeiten von Merrelyn Testperson.", "top_k": 1},
    )

    data = ask_result(response)
    assert len(data["sources"]) == 1
    assert data["sources"][0]["title"] == "Quelle der gefragten Autorin"


def test_ask_does_not_duplicate_authors_source_already_in_generic_results(client, monkeypatch):
    monkeypatch.setattr(embeddings, "embed_passages", lambda texts: [[1.0, 0.0] for _ in texts])
    monkeypatch.setattr(embeddings, "embed_query", lambda text: [1.0, 0.0])

    client.post(
        "/api/sources",
        json={
            "title": "Einzige Quelle der Autorin",
            "authors": ["Merrelyn Testperson"],
            "text": "Diese Quelle ist sowohl generisch als auch autor:innen-gefiltert der Top-Treffer.",
        },
    )

    response = client.post(
        "/api/ask",
        json={"question": "Erzähle mir etwas über die Arbeiten von Merrelyn Testperson.", "top_k": 3},
    )

    data = ask_result(response)
    assert len(data["sources"]) == 1


def test_ask_source_keyword_match_beats_closer_but_off_topic_same_author_source(client, monkeypatch):
    """Realer Fall (2026-09-01): "Erzähle mir etwas über Andreas Schlegel
    und Zeitorientierung" fand trotz erkannter Autor:in keine Antwort - die
    tatsächlich einschlägige Quelle lag rein embedding-mäßig WEITER vom
    Anfrageembedding entfernt als eine andere, thematisch unpassende Quelle
    derselben Person (ein reiner Distanz-Rabatt ändert daran nichts, er
    verschiebt beide Quellen nur gleichmäßig, ohne ihre Reihenfolge
    untereinander zu drehen). Ein kuratiertes Schlagwort (key_terms_de/en),
    das wörtlich in der Frage vorkommt, muss diesen Fall trotzdem lösen."""
    embedding_by_text = {
        "Näher am Anfrageembedding, aber falsches Thema.": [1.0, 0.0],
        "Weiter entfernt, aber zum gefragten Thema passend.": [0.0, 1.3],
    }
    monkeypatch.setattr(embeddings, "embed_passages", lambda texts: [embedding_by_text[t] for t in texts])
    monkeypatch.setattr(embeddings, "embed_query", lambda text: [0.0, 0.0])

    client.post(
        "/api/sources",
        json={
            "title": "Falsches Thema",
            "authors": ["Vielschreiber Testautor"],
            "text": "Näher am Anfrageembedding, aber falsches Thema.",
        },
    )
    passende_id = client.post(
        "/api/sources",
        json={
            "title": "Passendes Thema",
            "authors": ["Vielschreiber Testautor"],
            "text": "Weiter entfernt, aber zum gefragten Thema passend.",
        },
    ).json()["id"]

    sources = main_module._load_sources()
    sources[passende_id]["key_terms_de"] = ["Zeitorientierung"]
    main_module._save_sources(sources)

    response = client.post(
        "/api/ask",
        json={
            "question": "Erzähle mir etwas über Vielschreiber Testautor und Zeitorientierung.",
            "top_k": 1,
        },
    )

    data = ask_result(response)
    assert len(data["sources"]) == 1
    assert data["sources"][0]["title"] == "Passendes Thema"


def test_source_matches_question_keywords_checks_both_languages_case_insensitively():
    source = {"key_terms_de": ["Zeitorientierung"], "key_terms_en": ["Time Orientation"]}

    assert main_module._source_matches_question_keywords(
        source, "Was denkst du über zeitorientierung?"
    )
    assert main_module._source_matches_question_keywords(
        source, "What do you think about TIME ORIENTATION?"
    )
    assert not main_module._source_matches_question_keywords(
        source, "Was denkst du über Selbstorganisation?"
    )


def test_ask_keeps_pure_distance_order_when_relevance_scores_are_equal(client, monkeypatch):
    """Gegenprobe zu obigem Test: bei gleichem (Default-)Relevanzscore
    ändert sich am reinen Distanz-Ranking nichts - die näher liegende
    Quelle gewinnt weiterhin."""
    embedding_by_text = {
        "Näher am Anfrageembedding, gleich bewertete Quelle A.": [1.0, 0.0],
        "Weiter entfernt, gleich bewertete Quelle B.": [0.0, 1.0954],
    }
    monkeypatch.setattr(embeddings, "embed_passages", lambda texts: [embedding_by_text[t] for t in texts])
    monkeypatch.setattr(embeddings, "embed_query", lambda text: [0.0, 0.0])

    client.post(
        "/api/sources",
        json={
            "title": "Näher, Quelle A",
            "authors": ["Autor A"],
            "text": "Näher am Anfrageembedding, gleich bewertete Quelle A.",
        },
    )
    client.post(
        "/api/sources",
        json={
            "title": "Weiter, Quelle B",
            "authors": ["Autor B"],
            "text": "Weiter entfernt, gleich bewertete Quelle B.",
        },
    )

    response = client.post("/api/ask", json={"question": "Frage?", "top_k": 1})

    data = ask_result(response)
    assert len(data["sources"]) == 1
    assert data["sources"][0]["title"] == "Näher, Quelle A"


def test_ask_stream_emits_delta_events_in_order_before_done_event(client, monkeypatch):
    monkeypatch.setattr(
        llm, "stream_answer_question", lambda *a, **k: iter(["Erster Teil ", "zweiter Teil [1]."])
    )
    client.post("/api/sources", json={"title": "Q", "text": "Text."})

    response = client.post("/api/ask", json={"question": "Frage?"})
    result = ask_result(response)

    assert result["events"][-1]["type"] == "done"
    assert result["events"][-2]["type"] == "answer"
    assert result["events"][0]["type"] == "sources"
    assert all(e["type"] == "delta" for e in result["events"][1:-2])
    assert result["streamed_text"] == result["answer"]


def test_ask_stream_emits_early_sources_event_with_empty_highlights(client):
    """Nutzerwunsch (2026-08-03): Titel/Autor:in/Link jeder Quelle stehen
    schon vor dem LLM-Aufruf fest - ein frühes "sources"-Event soll das
    sofort mitschicken (mit noch leeren highlighted_texts), statt bis zum
    "done"-Event zu warten, damit "[n]"-Verweise im Frontend sofort
    klickbar werden."""
    client.post("/api/sources", json={"title": "Näher, Quelle A", "text": "Text."})

    response = client.post("/api/ask", json={"question": "Frage?"})
    events = ask_result(response)["events"]

    sources_index = next(i for i, e in enumerate(events) if e["type"] == "sources")
    answer_index = next(i for i, e in enumerate(events) if e["type"] == "answer")
    assert sources_index == 0
    assert sources_index < answer_index
    early_source = events[sources_index]["sources"][0]
    assert early_source["title"] == "Näher, Quelle A"
    assert early_source["highlighted_texts"] == []


def test_ask_stream_emits_exactly_one_answer_event_when_quotes_marker_present(client, monkeypatch):
    """Nutzerwunsch (2026-08-03): das "answer"-Event feuert jetzt schon,
    sobald der ---QUOTES---Marker im Puffer auftaucht (siehe answer_sent-
    Flag in _ask_event_stream), statt erst am Streamende - es darf dabei
    trotzdem nur genau EIN "answer"-Event pro Antwort geben, kein
    zusaetzliches am Ende."""
    raw = 'Aussage mit Beleg [1].\n\n---QUOTES---\n[1]: "Ein Zitat."\n'
    monkeypatch.setattr(llm, "stream_answer_question", lambda *a, **k: iter(list(raw)))
    client.post("/api/sources", json={"title": "Q", "text": "Text."})

    response = client.post("/api/ask", json={"question": "Frage?"})
    events = ask_result(response)["events"]

    answer_events = [e for e in events if e["type"] == "answer"]
    assert len(answer_events) == 1
    assert answer_events[0]["answer"] == "Aussage mit Beleg [1]."


def test_ask_answer_event_precedes_done_event_and_done_carries_no_answer(client):
    """Backlog (2026-07-31): der fertige Antworttext kommt in einem eigenen,
    FRÜHEREN "answer"-Event - das "done"-Event trägt seitdem nur noch die
    Quellen/Highlights, deren Berechnung spürbar länger dauern kann (siehe
    _compute_occurrence_highlights/_best_local_sentence), damit z.B. der
    Vorlesen-Button im Frontend nicht darauf warten muss."""
    client.post("/api/sources", json={"title": "Q", "text": "Text."})

    response = client.post("/api/ask", json={"question": "Frage?"})
    events = ask_result(response)["events"]

    answer_index = next(i for i, e in enumerate(events) if e["type"] == "answer")
    done_index = next(i for i, e in enumerate(events) if e["type"] == "done")
    assert answer_index < done_index
    assert "answer" not in events[done_index]


def test_ask_stream_never_leaks_quotes_marker_even_when_split_across_chunks(client, monkeypatch):
    # Der ---QUOTES---Block ist rein interne Beleg-Information fuer die
    # Hervorhebungen und darf nie an die Nutzer:in gestreamt werden - auch
    # nicht, wenn der Marker (oder der Zitat-Inhalt dahinter) ungluecklich
    # ueber mehrere Chunks der Anthropic-Antwort verteilt ankommt. Zeichen-
    # weises Yielden erzwingt genau diesen Fall.
    raw = 'Aussage mit Beleg [1].\n\n---QUOTES---\n[1]: "Niemals sichtbares Zitat."\n'
    monkeypatch.setattr(llm, "stream_answer_question", lambda *a, **k: iter(list(raw)))
    client.post("/api/sources", json={"title": "Q", "text": "Text."})

    response = client.post("/api/ask", json={"question": "Frage?"})
    result = ask_result(response)

    assert "---QUOTES---" not in result["streamed_text"]
    assert "Niemals sichtbares Zitat" not in result["streamed_text"]
    assert result["answer"] == "Aussage mit Beleg [1]."


def test_ask_replaces_creative_link_placeholder_with_encoded_instruction_url(client, monkeypatch):
    # Nutzerwunsch (2026-08-28): erkennt das Modell eine Generierungsanfrage
    # statt einer Faktenfrage (siehe Regel in llm.SYSTEM_PROMPTS), verweist
    # es per {{CREATIVE_LINK}}-Platzhalter auf den Kreativ-Modus - die echte,
    # korrekt URL-kodierte Ziel-URL (inkl. der Original-Frage als
    # vorausgefüllte Anweisung) wird deterministisch server-seitig
    # eingesetzt, nicht vom Modell selbst kodiert.
    from urllib.parse import quote

    raw = f"Das lässt sich im Kreativ-Modus umsetzen: [Kreativ-Modus]({llm.CREATIVE_LINK_PLACEHOLDER})"
    monkeypatch.setattr(llm, "stream_answer_question", lambda *a, **k: iter([raw]))
    client.post("/api/sources", json={"title": "Q", "text": "Text."})

    question = "Schreibe einen Blogartikel über Teamautonomie"
    response = client.post("/api/ask", json={"question": question})
    result = ask_result(response)

    expected_url = f"/creative.html?instruction={quote(question)}"
    assert llm.CREATIVE_LINK_PLACEHOLDER not in result["streamed_text"]
    assert f"[Kreativ-Modus]({expected_url})" in result["answer"]


def test_ask_replaces_creative_link_placeholder_even_when_split_across_chunks(client, monkeypatch):
    # Wie test_ask_stream_never_leaks_quotes_marker_even_when_split_across_
    # chunks oben, nur für den neuen Platzhalter - zeichenweises Yielden
    # erzwingt, dass er über viele einzelne Streaming-Chunks verteilt
    # ankommt, ohne dass ein unvollständiges Fragment sichtbar wird.
    from urllib.parse import quote

    raw = f"Nutze den [Kreativ-Modus]({llm.CREATIVE_LINK_PLACEHOLDER}) dafür."
    monkeypatch.setattr(llm, "stream_answer_question", lambda *a, **k: iter(list(raw)))
    client.post("/api/sources", json={"title": "Q", "text": "Text."})

    question = "Entwirf ein Workshop-Konzept zu Selbstorganisation"
    response = client.post("/api/ask", json={"question": question})
    result = ask_result(response)

    expected_url = f"/creative.html?instruction={quote(question)}"
    assert "{{" not in result["streamed_text"]
    assert "CREATIVE_LINK" not in result["streamed_text"]
    assert expected_url in result["streamed_text"]


def test_ask_stream_strips_answer_label_atomically_without_leaking_partial_prefix(client, monkeypatch):
    # Das "Antwort:"-Label darf nicht zeichenweise an die Nutzer:in
    # durchgereicht werden, bevor feststeht, ob es entfernt werden muss -
    # sonst wuerde kurz "A", "An", "Ant", ... aufblitzen. Zeichenweises
    # Yielden prueft, dass das erste gesendete Delta das Label bereits
    # vollstaendig entfernt hat.
    raw = "Antwort: Der BetaCodex ist ein Organisationsmodell fuer Unternehmen [1]."
    monkeypatch.setattr(llm, "stream_answer_question", lambda *a, **k: iter(list(raw)))
    client.post("/api/sources", json={"title": "Q", "text": "Text."})

    response = client.post("/api/ask", json={"question": "Frage?"})
    result = ask_result(response)

    delta_texts = [e["text"] for e in result["events"] if e["type"] == "delta"]
    assert delta_texts
    assert not delta_texts[0].lower().startswith("ant")
    assert "Antwort:" not in "".join(delta_texts)
    assert result["answer"] == "Der BetaCodex ist ein Organisationsmodell fuer Unternehmen [1]."


def test_ask_passes_author_bio_when_question_mentions_registered_author(client, monkeypatch):
    # Bug vom 2026-07-29: "Wer ist X?"-Fragen fanden nie die gepflegte
    # Autor:innen-Vita, da die Suche rein auf Chunk-Inhalten basiert und
    # Autor:innen-Namen dort nie als durchsuchbarer Text vorkommen.
    client.post(
        "/api/sources",
        json={
            "title": "BetaCodex Quelle",
            "authors": ["Peter Pröll"],
            "text": "Der BetaCodex beschreibt Prinzipien dezentraler Organisation.",
        },
    )
    author_profiles.set_profile("Peter Pröll", bio_de="Berater und Autor zum Beta-Kodex.")

    captured = {}

    def fake_answer(question, chunks, lang="de", author_bios=None, history=None, **kwargs):
        captured["author_bios"] = author_bios
        return iter(["Testantwort [1]."])

    monkeypatch.setattr(llm, "stream_answer_question", fake_answer)

    client.post("/api/ask", json={"question": "Wer ist Peter Pröll?"})

    assert captured["author_bios"] == [
        {"name": "Peter Pröll", "bio": "Berater und Autor zum Beta-Kodex."}
    ]


def test_ask_passes_no_author_bio_when_question_does_not_mention_author(client, monkeypatch):
    client.post(
        "/api/sources",
        json={
            "title": "BetaCodex Quelle",
            "authors": ["Peter Pröll"],
            "text": "Der BetaCodex beschreibt Prinzipien dezentraler Organisation.",
        },
    )
    author_profiles.set_profile("Peter Pröll", bio_de="Berater und Autor zum Beta-Kodex.")

    captured = {}

    def fake_answer(question, chunks, lang="de", author_bios=None, history=None, **kwargs):
        captured["author_bios"] = author_bios
        return iter(["Testantwort [1]."])

    monkeypatch.setattr(llm, "stream_answer_question", fake_answer)

    client.post("/api/ask", json={"question": "Was beschreibt der BetaCodex?"})

    assert captured["author_bios"] is None


# Backlog (2026-08-03): der Chatbot wiederholte sich im Konversationsmodus,
# weil jede Frage isoliert ohne Kenntnis vorheriger Turns beantwortet wurde.


def test_ask_passes_history_to_llm(client, monkeypatch):
    client.post(
        "/api/sources",
        json={"title": "Q", "text": "Der BetaCodex beschreibt Prinzipien dezentraler Organisation."},
    )
    captured = {}

    def fake_answer(question, chunks, lang="de", author_bios=None, history=None, **kwargs):
        captured["history"] = history
        return iter(["Testantwort [1]."])

    monkeypatch.setattr(llm, "stream_answer_question", fake_answer)

    client.post(
        "/api/ask",
        json={
            "question": "Und wie sieht es mit Vertrauen aus?",
            "history": [
                {"question": "Was ist der BetaCodex?", "answer": "Ein Prinzipien-Set [1]."}
            ],
        },
    )

    assert captured["history"] == [
        {"question": "Was ist der BetaCodex?", "answer": "Ein Prinzipien-Set [1]."}
    ]


def _ask_with_history(client, monkeypatch, history):
    """Hilfe für die Verlaufs-Tests: liefert, was Antwort- und Umformulierungs-Call bekommen."""
    client.post(
        "/api/sources",
        json={"title": "Q", "text": "Der BetaCodex beschreibt Prinzipien dezentraler Organisation."},
    )
    captured = {"answer": None, "rewrite": None}

    def fake_answer(question, chunks, lang="de", author_bios=None, history=None, **kwargs):
        captured["answer"] = history
        return iter(["Testantwort [1]."])

    def fake_rewrite(question, history, lang, **kwargs):
        captured["rewrite"] = history
        return "umformuliert"

    monkeypatch.setattr(llm, "stream_answer_question", fake_answer)
    monkeypatch.setattr(llm, "rewrite_followup_query", fake_rewrite)
    response = client.post("/api/ask", json={"question": "Weiter?", "history": history})
    return response, captured


def _turns(n, size=10):
    return [{"question": f"F{i:03d}" + "q" * size, "answer": f"A{i:03d}" + "a" * size} for i in range(n)]


def _bytes(turns):
    return sum(len(t["question"].encode()) + len(t["answer"].encode()) for t in turns)


def _sized_turns(n, per_turn_bytes):
    """n Turns mit exakt per_turn_bytes (ASCII) je Turn, Kennung vorn."""
    half = per_turn_bytes // 2
    return [
        {"question": f"F{i:03d}".ljust(half, "q"), "answer": f"A{i:03d}".ljust(per_turn_bytes - half, "a")}
        for i in range(n)
    ]


def test_ask_history_keeps_twelve_turns_completely_in_order(client, monkeypatch):
    turns = _turns(12)
    _, captured = _ask_with_history(client, monkeypatch, turns)
    assert captured["answer"] == turns


def test_ask_history_keeps_fifty_turns_in_order(client, monkeypatch):
    turns = _turns(50)
    _, captured = _ask_with_history(client, monkeypatch, turns)
    assert captured["answer"] == turns


def test_ask_history_budget_exactly_reached_keeps_all(client, monkeypatch):
    turns = _sized_turns(50, 4000)  # genau 200_000 Bytes
    assert _bytes(turns) == 200_000
    _, captured = _ask_with_history(client, monkeypatch, turns)
    assert captured["answer"] == turns


def test_ask_history_one_byte_over_budget_drops_oldest_block(client, monkeypatch):
    turns = _sized_turns(50, 4000)
    turns[-1]["answer"] += "x"  # 200_001 Bytes
    _, captured = _ask_with_history(client, monkeypatch, turns)
    # Block-Kürzung (F1): nicht ein Turn, sondern ein Vielfaches von 10.
    assert captured["answer"] == turns[10:]


def test_ask_history_budget_counts_utf8_bytes_not_characters(client, monkeypatch):
    # 2000 Zeichen "ä" = 4000 Bytes je Feld -> 8000 Bytes je Turn; 25 Turns = 200_000 Bytes
    turns = [{"question": "ä" * 2000, "answer": "ä" * 2000} for _ in range(25)]
    assert _bytes(turns) == 200_000
    _, captured = _ask_with_history(client, monkeypatch, turns)
    assert len(captured["answer"]) == 25
    turns.append({"question": "ä" * 2000, "answer": "ä" * 2000})  # 208_000 Bytes, aber nur 104_000 Zeichen
    _, captured = _ask_with_history(client, monkeypatch, turns)
    assert captured["answer"] == turns[10:]


def test_ask_history_single_giant_turn_is_kept(client, monkeypatch):
    turns = [{"question": "ä" * 8000, "answer": "ä" * 8000}]  # 32_000 Bytes
    _, captured = _ask_with_history(client, monkeypatch, turns)
    assert captured["answer"] == turns


def test_ask_rewrite_gets_only_last_three_turns_with_fifty(client, monkeypatch):
    turns = _turns(50)
    _, captured = _ask_with_history(client, monkeypatch, turns)
    assert captured["rewrite"] == turns[-3:]


def test_trim_history_block_cut_keeps_start_stable_for_51_to_60_turns():
    firsts = {main_module._trim_history(_turns(n))[0]["question"] for n in range(51, 61)}
    assert len(firsts) == 1  # gleiches erstes Element -> stabiler Cache-Prefix
    assert main_module._trim_history(_turns(51))[0] == _turns(51)[10]
    assert len(main_module._trim_history(_turns(51))) == 41


def test_trim_history_block_cut_jumps_by_ten_at_61_turns():
    turns = _turns(61)
    assert main_module._trim_history(turns)[0] == turns[20]
    assert main_module._trim_history(_turns(60))[0] == _turns(60)[10]


def test_trim_history_budget_cut_moves_in_blocks_of_ten_and_starts_after_turn_cut():
    turns = _sized_turns(55, 4000)  # 220_000 Bytes; Turn-Grenze: start 10 -> 180_000, passt
    assert main_module._trim_history(turns) == turns[10:]
    turns = _sized_turns(60, 4000)  # start 10 -> 200_000 passt genau
    assert main_module._trim_history(turns) == turns[10:]
    turns[-1]["answer"] += "x"  # 200_001 -> start 20
    assert main_module._trim_history(turns) == turns[20:]


def test_trim_history_budget_cut_never_goes_past_last_turn(monkeypatch):
    turns = [{"question": "q" * 100, "answer": "a" * 100}] * 3
    monkeypatch.setattr(main_module, "ASK_HISTORY_MAX_BYTES", 250)
    assert main_module._trim_history(turns) == turns[-1:]
    monkeypatch.setattr(main_module, "ASK_HISTORY_MAX_BYTES", 150)
    assert main_module._trim_history(turns) == []


def test_ask_history_drops_oversize_blocks_via_http_with_fewer_turns(client, monkeypatch):
    monkeypatch.setattr(main_module, "ASK_HISTORY_MAX_BYTES", 10_000)
    turns = _sized_turns(12, 1000)  # 12_000 > 10_000 -> start 10 -> 2 Turns
    _, captured = _ask_with_history(client, monkeypatch, turns)
    assert captured["answer"] == turns[10:]


def test_ask_rejects_question_over_8000_chars_without_llm_call(client, monkeypatch):
    client.post("/api/sources", json={"title": "Q", "text": "Der BetaCodex beschreibt Prinzipien."})
    called = []
    monkeypatch.setattr(llm, "stream_answer_question", lambda *a, **k: called.append(1) or iter(["x"]))
    monkeypatch.setattr(llm, "rewrite_followup_query", lambda *a, **k: called.append(1))
    ok = client.post("/api/ask", json={"question": "x" * 8000})
    assert ok.status_code == 200
    called.clear()
    response = client.post("/api/ask", json={"question": "x" * 8001})
    assert response.status_code == 422
    assert called == []


@pytest.mark.parametrize("path, payload, stream", [
    ("/api/ask", {"question": "Geheime Frage nach Zellen?"}, "stream_answer_question"),
    ("/api/creative", {"document": "", "instruction": "Geheime Frage nach Zellen?"}, "stream_creative_response"),
])
def test_llm_failure_logs_type_and_status_but_never_the_question(client, monkeypatch, caplog, path, payload, stream):
    client.post("/api/sources", json={"title": "Q", "text": "Der BetaCodex beschreibt Prinzipien."})

    class OverloadedError(Exception):
        status_code = 529

    def fail(*args, **kwargs):
        raise OverloadedError("kann nicht antworten auf: Geheime Frage nach Zellen?")

    monkeypatch.setattr(llm, stream, fail if stream == "stream_answer_question" else lambda *a, **k: (fail() for _ in [1]))
    response = client.post(path, json=payload)

    assert '"type": "error"' in response.text
    assert "OverloadedError" in caplog.text and "529" in caplog.text
    assert "Geheime Frage" not in caplog.text


def test_ask_top_k_must_be_between_1_and_10(client, monkeypatch):
    client.post("/api/sources", json={"title": "Q", "text": "Der BetaCodex beschreibt Prinzipien."})
    called = []
    monkeypatch.setattr(llm, "stream_answer_question", lambda *a, **k: called.append(1) or iter(["x"]))
    for bad in (0, 11):
        assert client.post("/api/ask", json={"question": "Frage?", "top_k": bad}).status_code == 422
    assert called == []
    for good in (1, 10):
        assert client.post("/api/ask", json={"question": "Frage?", "top_k": good}).status_code == 200


def test_ask_history_rejects_oversized_field_without_llm_call(client, monkeypatch):
    for field in ("question", "answer"):
        turn = {"question": "F?", "answer": "A."}
        turn[field] = "x" * 8001
        response, captured = _ask_with_history(client, monkeypatch, [turn])
        assert response.status_code == 422
        assert captured["answer"] is None and captured["rewrite"] is None


def test_ask_history_rejects_more_than_fifty_turns_without_llm_call(client, monkeypatch):
    response, captured = _ask_with_history(client, monkeypatch, _turns(51))
    assert response.status_code == 422
    assert captured["answer"] is None and captured["rewrite"] is None


def test_ask_history_drops_turn_with_blank_question(client, monkeypatch):
    turns = [
        {"question": " \n", "answer": "A1."},
        {"question": "F2?", "answer": "A2."},
    ]
    _, captured = _ask_with_history(client, monkeypatch, turns)
    assert captured["answer"] == [turns[1]]


def test_ask_history_drops_turn_with_blank_answer(client, monkeypatch):
    turns = [
        {"question": "F1?", "answer": "A1."},
        {"question": "F2?", "answer": "   "},
        {"question": "F3?", "answer": "A3."},
    ]
    _, captured = _ask_with_history(client, monkeypatch, turns)
    assert captured["answer"] == [turns[0], turns[2]]


def test_ask_rewrite_gets_last_three_turns_answer_gets_all(client, monkeypatch):
    turns = _turns(10)
    _, captured = _ask_with_history(client, monkeypatch, turns)
    assert captured["rewrite"] == turns[-3:]
    assert captured["answer"] == turns


def test_ask_empty_history_skips_rewrite(client, monkeypatch):
    _, captured = _ask_with_history(client, monkeypatch, [])
    assert captured["rewrite"] is None


def test_history_limits_match_between_frontend_and_backend():
    import re
    from app import models
    from pathlib import Path

    js = (Path(main_module.__file__).parent.parent / "static" / "question.js").read_text()
    turns = int(re.search(r"const ASK_HISTORY_MAX_TURNS = (\d+);", js).group(1))
    field = int(re.search(r"const ASK_HISTORY_MAX_FIELD_CHARS = (\d+);", js).group(1))
    max_bytes = int(re.search(r"const ASK_HISTORY_MAX_BYTES = ([\d_]+);", js).group(1).replace("_", ""))
    assert turns == main_module.ASK_HISTORY_MAX_TURNS == 50
    assert max_bytes == main_module.ASK_HISTORY_MAX_BYTES == 200_000
    assert models.QuestionIn.model_fields["history"].metadata[0].max_length == turns
    # Invariante: ein Turn mit 2 x Feldgrenze x 4 Bytes (UTF-8) bleibt unter dem Budget
    assert 2 * models.HistoryTurnIn.model_fields["question"].metadata[0].max_length * 4 < max_bytes
    assert field == models.HistoryTurnIn.model_fields["question"].metadata[0].max_length


def test_ask_uses_rewritten_query_for_history_follow_up(client, monkeypatch):
    client.post(
        "/api/sources",
        json={"title": "Q", "text": "Der BetaCodex beschreibt Prinzipien dezentraler Organisation."},
    )
    captured = {}
    monkeypatch.setattr(
        embeddings,
        "embed_query",
        lambda text: captured.setdefault("query_text", text) and [1.0, 0.0] or [1.0, 0.0],
    )
    monkeypatch.setattr(
        llm, "rewrite_followup_query", lambda question, history, lang, **kwargs: "BetaCodex und Vertrauen"
    )

    client.post(
        "/api/ask",
        json={
            "question": "Und wie sieht es mit Vertrauen aus?",
            "history": [{"question": "Was ist der BetaCodex?", "answer": "Ein Prinzipien-Set [1]."}],
        },
    )

    assert captured["query_text"] == "BetaCodex und Vertrauen"


def test_ask_falls_back_to_concatenation_when_rewrite_fails(client, monkeypatch):
    """Fix (2026-08-20): schlägt der Rewrite-Call fehl (z.B. Anthropic-
    Störung), darf die Anfrage nicht komplett blockiert werden - stattdessen
    greift die einfache Verkettung aus letzter Frage + aktueller Frage."""
    client.post(
        "/api/sources",
        json={"title": "Q", "text": "Der BetaCodex beschreibt Prinzipien dezentraler Organisation."},
    )
    captured = {}
    monkeypatch.setattr(
        embeddings,
        "embed_query",
        lambda text: captured.setdefault("query_text", text) and [1.0, 0.0] or [1.0, 0.0],
    )
    monkeypatch.setattr(llm, "rewrite_followup_query", lambda question, history, lang, **kwargs: None)

    client.post(
        "/api/ask",
        json={
            "question": "Und wie sieht es mit Vertrauen aus?",
            "history": [{"question": "Was ist der BetaCodex?", "answer": "Ein Prinzipien-Set [1]."}],
        },
    )

    assert captured["query_text"] == "Was ist der BetaCodex? Und wie sieht es mit Vertrauen aus?"


def test_ask_without_history_uses_plain_question_for_embedding_query(client, monkeypatch):
    client.post(
        "/api/sources",
        json={"title": "Q", "text": "Der BetaCodex beschreibt Prinzipien dezentraler Organisation."},
    )
    captured = {}
    monkeypatch.setattr(
        embeddings,
        "embed_query",
        lambda text: captured.setdefault("query_text", text) and [1.0, 0.0] or [1.0, 0.0],
    )

    client.post("/api/ask", json={"question": "Was ist der BetaCodex?"})

    assert captured["query_text"] == "Was ist der BetaCodex?"


def test_ask_includes_source_summary(client):
    create_res = client.post(
        "/api/sources",
        json={
            "title": "BetaCodex Quelle",
            "authors": ["Autor Y"],
            "text": "Der BetaCodex beschreibt Prinzipien dezentraler Organisation.",
        },
    )
    source_id = create_res.json()["id"]
    # add_source() generiert die Zusammenfassung selbst im Hintergrund - hier
    # stattdessen direkt über das Bearbeiten-Endpoint setzen, ohne auf den
    # (in Tests gemockten) KI-Hintergrundlauf angewiesen zu sein.
    client.put(
        f"/api/sources/{source_id}",
        json={
            "title": "BetaCodex Quelle",
            "authors": ["Autor Y"],
            "text": "Der BetaCodex beschreibt Prinzipien dezentraler Organisation.",
            "summary": "Kurzfassung der Quelle.",
        },
    )

    response = client.post("/api/ask", json={"question": "Was beschreibt der BetaCodex?"})

    assert response.status_code == 200
    assert ask_result(response)["sources"][0]["summary"] == "Kurzfassung der Quelle."


def test_ask_reports_null_summary_when_source_has_none(client):
    client.post(
        "/api/sources",
        json={
            "title": "BetaCodex Quelle ohne Zusammenfassung",
            "authors": ["Autor Y"],
            "text": "Der BetaCodex beschreibt Prinzipien dezentraler Organisation.",
        },
    )

    response = client.post("/api/ask", json={"question": "Was beschreibt der BetaCodex?"})

    assert response.status_code == 200
    assert ask_result(response)["sources"][0]["summary"] is None


def test_ask_sets_highlighted_texts_from_local_fallback_without_quote_block(client):
    client.post(
        "/api/sources",
        json={
            "title": "BetaCodex Quelle",
            "authors": ["Autor Y"],
            "text": "Der BetaCodex beschreibt Prinzipien dezentraler Organisation.",
        },
    )

    response = client.post("/api/ask", json={"question": "Was beschreibt der BetaCodex?"})

    assert response.status_code == 200
    assert ask_result(response)["sources"][0]["highlighted_texts"] == [
        "Der BetaCodex beschreibt Prinzipien dezentraler Organisation."
    ]


def test_ask_uses_llm_quote_when_it_matches_the_chunk(client, monkeypatch):
    client.post(
        "/api/sources",
        json={
            "title": "BetaCodex Quelle",
            "authors": ["Autor Y"],
            "text": (
                "Erster Satz zur Einordnung. Der BetaCodex beschreibt Prinzipien "
                "dezentraler Organisation. Ein dritter Satz als Abschluss."
            ),
        },
    )
    monkeypatch.setattr(
        llm,
        "stream_answer_question",
        lambda question, chunks, lang="de", author_bios=None, history=None, **kwargs: iter([
            "Aussage [1].\n\n---QUOTES---\n"
            '[1]: "Der BetaCodex beschreibt Prinzipien dezentraler Organisation."\n'
        ]),
    )

    response = client.post("/api/ask", json={"question": "Was beschreibt der BetaCodex?"})

    assert response.status_code == 200
    data = ask_result(response)
    assert data["answer"] == "Aussage [1]."
    assert data["sources"][0]["highlighted_texts"] == [
        "Der BetaCodex beschreibt Prinzipien dezentraler Organisation."
    ]


def test_ask_falls_back_to_local_highlight_when_llm_quote_not_found_in_chunk(client, monkeypatch):
    client.post(
        "/api/sources",
        json={
            "title": "BetaCodex Quelle",
            "authors": ["Autor Y"],
            "text": "Der BetaCodex beschreibt Prinzipien dezentraler Organisation.",
        },
    )
    monkeypatch.setattr(
        llm,
        "stream_answer_question",
        lambda question, chunks, lang="de", author_bios=None, history=None, **kwargs: iter([
            "Antwort [1].\n\n---QUOTES---\n"
            '[1]: "Dieser Satz kommt in der Quelle so gar nicht vor."\n'
        ]),
    )

    response = client.post("/api/ask", json={"question": "Was beschreibt der BetaCodex?"})

    assert response.status_code == 200
    # Fällt auf das lokale Highlight zurück, statt das halluzinierte Zitat
    # zu übernehmen (Verifikation gegen den echten Chunk-Text greift).
    assert ask_result(response)["sources"][0]["highlighted_texts"] == [
        "Der BetaCodex beschreibt Prinzipien dezentraler Organisation."
    ]


def test_ask_uses_original_chunk_whitespace_not_llm_quote_for_highlight(client, monkeypatch):
    """Regressionstest (Bug 2026-08-20, per Screenshot gemeldet): das
    "wörtliche" LLM-Zitat normalisiert Formatierungs-Eigenheiten des
    Originals leicht (hier: ein geschütztes Leerzeichen \xa0 - typisch bei
    aus Websites gecrawltem Text - wird zu einem normalen Leerzeichen).
    Der exakte String-Vergleich im Frontend (findHighlightRange) fand das
    LLM-Zitat dadurch nicht mehr im Chunk-Text. highlighted_texts muss die
    TATSÄCHLICHE Textspanne aus dem Chunk liefern (inkl. \xa0), nicht die
    vom Modell leicht geglättete Fassung."""
    client.post(
        "/api/sources",
        json={
            "title": "BetaCodex Quelle",
            "authors": ["Autor Y"],
            "text": "Jede Liste besitzt einen\xa0List-Owner. Diese Rolle endet mit der Liste.",
        },
    )
    monkeypatch.setattr(
        llm,
        "stream_answer_question",
        lambda question, chunks, lang="de", author_bios=None, history=None, **kwargs: iter([
            "Antwort [1].\n\n---QUOTES---\n"
            # Das Modell gibt ein normales statt des geschützten Leerzeichens
            # wieder - genau der real beobachtete Fall.
            '[1]: "Jede Liste besitzt einen List-Owner."\n'
        ]),
    )

    response = client.post("/api/ask", json={"question": "Was ist ein List-Owner?"})

    assert response.status_code == 200
    highlight = ask_result(response)["sources"][0]["highlighted_texts"][0]
    assert highlight == "Jede Liste besitzt einen\xa0List-Owner."
    assert "\xa0" in highlight


def test_ask_matches_llm_quote_despite_typographic_quote_mismatch(client, monkeypatch):
    """Regressionstest (Bug 2026-09-14, per Screenshot gemeldet, realer Fall
    Russell-Ackoff-Interview): der Quelltext (gecrawlt/PDF) enthält oft
    typografische Apostrophe/Anführungszeichen (hier ’), das Modell zitiert
    im ---QUOTES---Block aber mit geraden ('). _find_quote_span() fand die
    Textstelle dadurch nicht - das Highlighting fiel auf die semantisch
    nächstliegende (aber ggf. falsche) Satz-Vermutung zurück, was bei einer
    mehrfach zitierten Quelle zu vertauschten Highlights führen konnte."""
    client.post(
        "/api/sources",
        json={
            "title": "Ackoff Interview",
            "authors": ["Russell Ackoff"],
            "text": (
                "Most managers currently manage the actions of their "
                "organizations’ parts taken separately. That is a false premise."
            ),
        },
    )
    monkeypatch.setattr(
        llm,
        "stream_answer_question",
        lambda question, chunks, lang="de", author_bios=None, history=None, **kwargs: iter([
            "Antwort [1].\n\n---QUOTES---\n"
            # Modell nutzt gerades Apostroph, Quelle typografisches (’).
            '[1]: "Most managers currently manage the actions of their organizations\' parts taken separately."\n'
        ]),
    )

    response = client.post("/api/ask", json={"question": "Was sagt Ackoff über Führung?"})

    assert response.status_code == 200
    highlight = ask_result(response)["sources"][0]["highlighted_texts"][0]
    assert highlight == (
        "Most managers currently manage the actions of their "
        "organizations’ parts taken separately."
    )


def test_ask_skips_eager_local_highlight_computation_for_cited_chunks(client, monkeypatch):
    """Performance-Regression: _best_local_sentence wurde bislang EAGER für
    JEDEN zurückgegebenen Chunk aufgerufen (mehrere Sekunden zusätzliches
    lokales Modell-Inference pro Anfrage, gemessen ~2s bei 5 Chunks) - auch
    wenn der Chunk ohnehin per [n] zitiert und damit schon anderweitig
    (per KI-Zitat oder dem eigenen Lazy-Fallback von
    _compute_occurrence_highlights) gehighlightet wurde. Jetzt darf der
    Aufruf nur noch für tatsächlich UNZITIERTE Chunks passieren - hier gibt
    es nur einen einzigen, zitierten Chunk, also darf er gar nicht fallen."""
    call_count = {"n": 0}
    original = main_module._best_local_sentence

    def counting(*args, **kwargs):
        call_count["n"] += 1
        return original(*args, **kwargs)

    monkeypatch.setattr(main_module, "_best_local_sentence", counting)

    client.post(
        "/api/sources",
        json={
            "title": "BetaCodex Quelle",
            "authors": ["Autor Y"],
            "text": "Der BetaCodex beschreibt Prinzipien dezentraler Organisation.",
        },
    )

    response = client.post("/api/ask", json={"question": "Was beschreibt der BetaCodex?"})

    assert response.status_code == 200
    assert call_count["n"] == 0


def test_local_highlight_sentence_embeddings_are_cached_across_requests(client, monkeypatch):
    """Performance-Fix (Backlog 2026-07-31): Satz-Embeddings eines Chunks
    hängen nur von dessen TEXT ab, nicht von der gestellten Frage - werden
    deshalb über einen Hash des Texts gecacht (_get_chunk_sentence_embeddings
    in app/main.py) statt bei jeder Frage erneut vom lokalen Modell berechnet
    zu werden. Zwei verschiedene Fragen, die denselben mehrsätzigen,
    unzitierten Chunk lazy highlighten (siehe
    test_ask_gives_uncited_chunk_a_lazy_local_highlight_fallback), dürfen
    embed_passages für dessen Sätze deshalb nur beim ERSTEN Mal aufrufen."""
    client.post(
        "/api/sources",
        json={"title": "Quelle A", "authors": ["Autor A"], "text": "Erster Satz über den BetaCodex."},
    )
    client.post(
        "/api/sources",
        json={
            "title": "Quelle B",
            "authors": ["Autor B"],
            "text": "Zweiter Satz über Organisation. Dritter Satz über Struktur.",
        },
    )
    monkeypatch.setattr(
        llm,
        "stream_answer_question",
        lambda question, chunks, lang="de", author_bios=None, history=None, **kwargs: iter(["Antwort [1]."]),
    )

    # Erst NACH dem Anlegen der Quellen mitzählen - deren eigene Indizierung
    # ruft embed_passages ebenfalls auf, das soll hier nicht mitgezählt werden.
    call_count = {"n": 0}
    original = embeddings.embed_passages

    def counting(texts):
        call_count["n"] += 1
        return original(texts)

    monkeypatch.setattr(embeddings, "embed_passages", counting)

    client.post("/api/ask", json={"question": "Erste Frage?"})
    assert call_count["n"] == 1

    client.post("/api/ask", json={"question": "Zweite, ganz andere Frage?"})
    assert call_count["n"] == 1


def test_local_highlight_cache_ignores_stale_entry_after_source_edit(client, monkeypatch):
    """Absicherung gegen einen naheliegenden Cache-Bug: die chunk_id bleibt
    beim Bearbeiten einer Quelle unverändert (f"{source_id}::{i}", siehe
    _store_chunks), obwohl sich der Text ändert - ein über die chunk_id statt
    über den Text geschlüsselter Cache würde nach einer Bearbeitung veraltete
    Satz-Embeddings für den NEUEN Text ausliefern. Hier geprüft, indem
    dieselbe (unzitierte) Quelle vor und nach einer Bearbeitung jeweils ihr
    zum AKTUELLEN Text passendes Highlight liefert. Quelle A bleibt bewusst
    UNZITIERT (Zitat zeigt auf [2] = Quelle B), damit ihr Highlight über den
    zu prüfenden Lazy-Fallback (_best_local_sentence) berechnet wird."""
    create_res = client.post(
        "/api/sources",
        json={"title": "Quelle A", "authors": ["Autor A"], "text": "Alter erster Satz. Alter zweiter Satz."},
    )
    source_id = create_res.json()["id"]
    client.post(
        "/api/sources",
        json={"title": "Quelle B", "authors": ["Autor B"], "text": "Zitierter Satz."},
    )
    monkeypatch.setattr(
        llm,
        "stream_answer_question",
        lambda question, chunks, lang="de", author_bios=None, history=None, **kwargs: iter(["Antwort [2]."]),
    )

    first = ask_result(client.post("/api/ask", json={"question": "Frage eins?"}))
    uncited_before = next(s for s in first["sources"] if s["title"] == "Quelle A")
    assert uncited_before["highlighted_texts"] == ["Alter erster Satz."]

    client.put(
        f"/api/sources/{source_id}",
        json={
            "title": "Quelle A",
            "authors": ["Autor A"],
            "text": "Neuer erster Satz. Neuer zweiter Satz.",
        },
    )

    second = ask_result(client.post("/api/ask", json={"question": "Frage zwei?"}))
    uncited_after = next(s for s in second["sources"] if s["title"] == "Quelle A")
    assert uncited_after["highlighted_texts"] == ["Neuer erster Satz."]


def test_ask_gives_uncited_chunk_a_lazy_local_highlight_fallback(client, monkeypatch):
    """Letzter Ausweg: eine zurückgegebene, aber im Antworttext gar nicht
    per [n] referenzierte Quelle bekommt trotzdem ein Highlight statt gar
    keins - jetzt lazy NACH dem Streaming berechnet statt vorab für jeden
    Chunk (siehe test_ask_skips_eager_local_highlight_computation..., das
    genau diese Verschiebung als Performance-Fix prüft)."""
    client.post(
        "/api/sources",
        json={"title": "Quelle A", "authors": ["Autor A"], "text": "Erster Satz über den BetaCodex."},
    )
    client.post(
        "/api/sources",
        json={"title": "Quelle B", "authors": ["Autor B"], "text": "Zweiter Satz über Selbstorganisation."},
    )
    monkeypatch.setattr(
        llm,
        "stream_answer_question",
        lambda question, chunks, lang="de", author_bios=None, history=None, **kwargs: iter(["Antwort [1]."]),
    )

    response = client.post("/api/ask", json={"question": "Frage?"})

    assert response.status_code == 200
    sources = ask_result(response)["sources"]
    assert len(sources) == 2
    cited, uncited = sources[0], sources[1]
    assert cited["highlighted_texts"]
    assert uncited["highlighted_texts"] == [uncited["text"]]


def test_ask_uses_different_highlight_per_occurrence_of_the_same_source(client, monkeypatch):
    client.post(
        "/api/sources",
        json={
            "title": "BetaCodex Quelle",
            "authors": ["Autor Y"],
            "text": (
                "Der BetaCodex beschreibt Prinzipien dezentraler Organisation. "
                "Teams organisieren sich in Zellen ohne zentrale Weisung."
            ),
        },
    )
    monkeypatch.setattr(
        llm,
        "stream_answer_question",
        lambda question, chunks, lang="de", author_bios=None, history=None, **kwargs: iter([
            "Aussage A [1]. Aussage B [1].\n\n---QUOTES---\n"
            '[1]: "Der BetaCodex beschreibt Prinzipien dezentraler Organisation."\n'
            '[1]: "Teams organisieren sich in Zellen ohne zentrale Weisung."\n'
        ]),
    )

    response = client.post("/api/ask", json={"question": "Was beschreibt der BetaCodex?"})

    assert response.status_code == 200
    assert ask_result(response)["sources"][0]["highlighted_texts"] == [
        "Der BetaCodex beschreibt Prinzipien dezentraler Organisation.",
        "Teams organisieren sich in Zellen ohne zentrale Weisung.",
    ]


def test_reindex_sources_requires_pfleger_role(anon_client):
    response = anon_client.post("/api/admin/reindex-sources")
    assert response.status_code == 403


def test_reindex_sources_replaces_chunks_with_new_chunking(client, monkeypatch):
    client.post(
        "/api/sources",
        json={
            "title": "BetaCodex Quelle",
            "authors": ["Autor Y"],
            "text": "Der BetaCodex beschreibt Prinzipien dezentraler Organisation.",
        },
    )

    # Simuliert eine geänderte Chunking-Logik (z.B. das Satzgrenzen-Snapping) -
    # nach der Neu-Indizierung müssen die NEUEN Chunk-Inhalte im Vektorspeicher
    # landen, nicht mehr die beim ursprünglichen Import erzeugten.
    monkeypatch.setattr(chunking, "chunk_text", lambda text, **kwargs: ["Neu gechunkter Inhalt."])

    response = client.post("/api/admin/reindex-sources")
    assert response.status_code == 200

    ask_response = client.post("/api/ask", json={"question": "Was beschreibt der BetaCodex?"})
    assert ask_result(ask_response)["sources"][0]["text"] == "Neu gechunkter Inhalt."


def test_reindex_sources_skips_broken_records_without_aborting(client, monkeypatch):
    client.post(
        "/api/sources",
        json={
            "title": "Gute Quelle",
            "authors": ["Autor Y"],
            "text": "Der BetaCodex beschreibt Prinzipien dezentraler Organisation.",
        },
    )

    def _broken_chunk_text(text, **kwargs):
        raise ValueError("kaputter Datensatz")

    monkeypatch.setattr(chunking, "chunk_text", _broken_chunk_text)

    response = client.post("/api/admin/reindex-sources")

    assert response.status_code == 200


def test_extract_url_endpoint_returns_extracted_fields(client, monkeypatch):
    monkeypatch.setattr(
        extraction,
        "extract_from_url",
        lambda url: {
            "title": "Extrahierter Titel",
            "authors": ["Autor Z"],
            "date": "2024-02-02",
            "text": "Extrahierter Text.",
            "extracted": True,
        },
    )
    monkeypatch.setattr(extraction, "looks_like_audio", lambda url: False)

    response = client.post("/api/extract-url", json={"url": "https://example.org/blogpost"})

    assert response.status_code == 200
    data = response.json()
    assert data["title"] == "Extrahierter Titel"
    assert data["date"] == "2024-02-02"
    assert data["extracted"] is True
    assert data["is_audio"] is False


def test_extract_url_endpoint_reports_failed_extraction(client, monkeypatch):
    monkeypatch.setattr(
        extraction,
        "extract_from_url",
        lambda url: {"title": "", "authors": [], "date": "", "text": "", "extracted": False},
    )
    monkeypatch.setattr(extraction, "looks_like_audio", lambda url: False)

    response = client.post("/api/extract-url", json={"url": "https://example.org/nicht-lesbar"})

    assert response.status_code == 200
    assert response.json()["extracted"] is False


def test_extract_url_endpoint_reports_is_audio_true_for_audio_url(client, monkeypatch):
    monkeypatch.setattr(
        extraction,
        "extract_from_url",
        lambda url: {"title": "Folge 1", "authors": [], "date": "", "text": "", "extracted": False},
    )
    monkeypatch.setattr(extraction, "looks_like_audio", lambda url: True)

    response = client.post("/api/extract-url", json={"url": "https://cdn.example.org/episode.mp3"})

    assert response.status_code == 200
    assert response.json()["is_audio"] is True


def test_extract_url_endpoint_reports_is_pdf_true_for_pdf_url(client, monkeypatch):
    monkeypatch.setattr(
        extraction,
        "extract_from_url",
        lambda url: {"title": "Scan", "authors": [], "date": "", "text": "", "extracted": False},
    )
    monkeypatch.setattr(extraction, "looks_like_audio", lambda url: False)
    monkeypatch.setattr(extraction, "looks_like_pdf", lambda url: True)

    response = client.post("/api/extract-url", json={"url": "https://cdn.example.org/scan.pdf"})

    assert response.status_code == 200
    assert response.json()["is_pdf"] is True


def test_add_source_registers_author(client):
    client.post(
        "/api/sources",
        json={"title": "Quelle 1", "authors": ["Jane Doe"], "text": "Erster Text."},
    )
    client.post(
        "/api/sources",
        json={"title": "Quelle 2", "authors": ["jane   doe"], "text": "Zweiter Text."},
    )

    response = client.get("/api/authors")

    assert response.status_code == 200
    data = response.json()
    assert len(data) == 1
    assert data[0]["name"] == "Jane Doe"
    assert data[0]["source_count"] == 2


def test_add_source_with_multiple_authors_registers_all(client):
    create_res = client.post(
        "/api/sources",
        json={
            "title": "Gemeinsame Quelle",
            "authors": ["Jane Doe", "John Roe"],
            "text": "Gemeinsamer Text.",
        },
    )

    assert create_res.json()["authors"] == ["Jane Doe", "John Roe"]

    author_names = {a["name"] for a in client.get("/api/authors").json()}
    assert author_names == {"Jane Doe", "John Roe"}

    response = client.post("/api/ask", json={"question": "Worum geht es?"})
    assert ask_result(response)["sources"][0]["authors"] == ["Jane Doe", "John Roe"]


def test_add_source_without_author_does_not_appear_in_directory(client):
    client.post("/api/sources", json={"title": "Ohne Autor", "text": "Text ohne Autor."})

    response = client.get("/api/authors")

    assert response.status_code == 200
    assert response.json() == []


def test_update_source_changes_metadata_and_rechunks(client):
    create_res = client.post(
        "/api/sources",
        json={
            "title": "Alter Titel",
            "authors": ["Alt Autor"],
            "date": "2020-01-01",
            "text": "Alter Text.",
        },
    )
    source_id = create_res.json()["id"]

    update_res = client.put(
        f"/api/sources/{source_id}",
        json={
            "title": "Neuer Titel",
            "authors": ["Neu Autor"],
            "date": "2021-01-01",
            "url": "https://example.org",
            "text": "Neuer Text mit anderem Inhalt.",
        },
    )

    assert update_res.status_code == 200
    data = update_res.json()
    assert data["title"] == "Neuer Titel"
    assert data["authors"] == ["Neu Autor"]
    assert data["text"] == "Neuer Text mit anderem Inhalt."

    list_res = client.get("/api/sources")
    assert list_res.json()[0]["title"] == "Neuer Titel"


def test_update_source_clears_error_state_on_successful_edit(client):
    """Nutzerwunsch (2026-08-03): ein manueller Edit ist die Reparatur fuer
    eine Quelle, deren automatischer Import fehlgeschlagen ist - danach darf
    sie nicht mehr als "error" markiert bleiben."""
    create_res = client.post("/api/sources", json={"title": "Quelle", "text": "Text."})
    source_id = create_res.json()["id"]
    sources = main_module._load_sources()
    sources[source_id]["processing_status"] = "error"
    sources[source_id]["processing_step"] = None
    sources[source_id]["processing_error"] = "Verarbeitung durch Server-Neustart unterbrochen."
    main_module._save_sources(sources)

    update_res = client.put(
        f"/api/sources/{source_id}",
        json={"title": "Quelle", "text": "Von Hand nachgetragener Text."},
    )

    assert update_res.status_code == 200
    entry = next(s for s in client.get("/api/sources").json() if s["id"] == source_id)
    assert entry["processing_status"] is None


def test_update_source_returns_404_for_unknown_id(client):
    response = client.put("/api/sources/does-not-exist", json={"title": "X", "text": "Text"})
    assert response.status_code == 404


def test_update_source_rejects_empty_text_without_touching_existing_data(client):
    create_res = client.post(
        "/api/sources",
        json={"title": "Titel", "authors": ["Autor"], "text": "Ursprünglicher Text."},
    )
    source_id = create_res.json()["id"]

    response = client.put(
        f"/api/sources/{source_id}",
        json={"title": "Titel", "authors": ["Autor"], "text": "   "},
    )

    assert response.status_code == 400

    list_res = client.get("/api/sources")
    source = list_res.json()[0]
    assert source["text"] == "Ursprünglicher Text."
    assert source["chunk_count"] == 1

    result = vectorstore.query([1.0, 0.0], top_k=5)
    assert result["metadatas"][0][0]["source_id"] == source_id


def test_update_source_moves_author_registration(client):
    create_res = client.post(
        "/api/sources", json={"title": "Titel", "authors": ["Alter Autor"], "text": "Text."}
    )
    source_id = create_res.json()["id"]

    client.put(
        f"/api/sources/{source_id}",
        json={"title": "Titel", "authors": ["Neuer Autor"], "text": "Text."},
    )

    author_names = {a["name"] for a in client.get("/api/authors").json()}
    assert author_names == {"Neuer Autor"}


def test_add_source_without_role_is_forbidden(anon_client):
    response = anon_client.post(
        "/api/sources",
        json={"title": "Quelle", "text": "Text."},
    )
    assert response.status_code == 403


def test_add_source_with_unrelated_role_is_forbidden(anon_client):
    login(anon_client, "uwe.admin@test.local", users.USER_ADMIN)
    response = anon_client.post(
        "/api/sources",
        json={"title": "Quelle", "text": "Text."},
    )
    assert response.status_code == 403


def test_add_source_as_system_admin_is_allowed(anon_client):
    login(anon_client, "root@test.local", users.SYSTEM_ADMIN)
    response = anon_client.post(
        "/api/sources",
        json={"title": "Quelle", "text": "Text."},
    )
    assert response.status_code == 200


def test_update_source_without_role_is_forbidden(client, anon_client):
    create_res = client.post("/api/sources", json={"title": "Titel", "text": "Text."})
    source_id = create_res.json()["id"]

    response = anon_client.put(
        f"/api/sources/{source_id}",
        json={"title": "Neu", "text": "Neuer Text."},
    )
    assert response.status_code == 403


def test_extract_url_without_role_is_forbidden(anon_client, monkeypatch):
    monkeypatch.setattr(
        extraction,
        "extract_from_url",
        lambda url: {"title": "T", "authors": [], "date": "", "text": "Text", "extracted": True},
    )
    response = anon_client.post(
        "/api/extract-url",
        json={"url": "https://example.org"},
    )
    assert response.status_code == 403


def test_ask_and_list_sources_work_without_any_role(client, anon_client):
    client.post("/api/sources", json={"title": "Quelle", "text": "Text zum Fragen."})

    assert anon_client.get("/api/sources").status_code == 200
    assert anon_client.post("/api/ask", json={"question": "Frage?"}).status_code == 200


def test_add_source_rejects_empty_text_in_english(client):
    response = client.post(
        "/api/sources",
        json={"title": "Empty", "text": "   "},
        headers={"X-Lang": "en"},
    )
    assert response.status_code == 400
    assert response.json()["detail"] == "Text must not be empty."


def test_role_required_message_in_english(anon_client):
    response = anon_client.post(
        "/api/sources",
        json={"title": "X", "text": "Text"},
        headers={"X-Lang": "en"},
    )
    assert response.status_code == 403
    assert "requires the role" in response.json()["detail"]


def test_ask_uses_requested_language(client, monkeypatch):
    captured = {}

    def fake_answer(question, chunks, lang="de", author_bios=None, history=None, **kwargs):
        captured["lang"] = lang
        return iter(["Answer"])

    monkeypatch.setattr(llm, "stream_answer_question", fake_answer)
    client.post("/api/sources", json={"title": "Q", "text": "Text for asking."})

    response = client.post("/api/ask", json={"question": "Q?"}, headers={"X-Lang": "en"})

    assert response.status_code == 200
    assert captured["lang"] == "en"


def test_whoami_reports_anonymous_by_default(anon_client):
    response = anon_client.get("/api/auth/whoami")
    assert response.status_code == 200
    assert response.json() == {"email": None, "roles": [], "name": None}


def test_whoami_reports_logged_in_user(client):
    response = client.get("/api/auth/whoami")
    assert response.status_code == 200
    data = response.json()
    assert data["email"] == PFLEGER
    assert data["roles"] == [users.QUELLEN_PFLEGER]
    assert data["name"] is None


def test_whoami_reports_name_when_set(client):
    users.set_name(PFLEGER, "Lena Pflegerin")
    response = client.get("/api/auth/whoami")
    assert response.status_code == 200
    assert response.json()["name"] == "Lena Pflegerin"


def test_whoami_tolerates_legacy_user_entry_without_name_key(client):
    # Reale Produktions-Daten (Stable, vor #98) enthalten Einträge ganz ohne
    # "name"-Schlüssel, nicht nur mit name=None - direktes user["name"] hätte
    # dort einen KeyError geworfen (2026-07-29 auf Stable aufgetreten).
    raw = json.loads(users.USERS_FILE.read_text())
    del raw[PFLEGER]["name"]
    users.USERS_FILE.write_text(json.dumps(raw))

    response = client.get("/api/auth/whoami")
    assert response.status_code == 200
    assert response.json()["name"] is None


def test_request_link_returns_generic_message_for_unknown_email(anon_client):
    response = anon_client.post("/api/auth/request-link", json={"email": "ghost@test.local"})
    assert response.status_code == 200
    assert response.json()["detail"]


def test_request_link_is_rate_limited(anon_client):
    for _ in range(5):
        anon_client.post("/api/auth/request-link", json={"email": "ghost@test.local"})
    response = anon_client.post("/api/auth/request-link", json={"email": "ghost@test.local"})
    assert response.status_code == 429


def test_verify_with_valid_token_grants_access(anon_client):
    users.invite_user("tester@test.local", users.QUELLEN_PFLEGER, invited_by="root@test.local")
    token = auth.create_magic_link_token("tester@test.local", auth.LOGIN_LINK_MAX_AGE_SECONDS)

    verify_res = anon_client.get(f"/api/auth/verify?token={token}", follow_redirects=False)
    assert verify_res.status_code in (302, 307)

    whoami_res = anon_client.get("/api/auth/whoami")
    assert whoami_res.json()["email"] == "tester@test.local"


def test_verify_with_invalid_token_redirects_without_cookie(anon_client):
    response = anon_client.get("/api/auth/verify?token=not-a-real-token", follow_redirects=False)
    assert response.status_code in (302, 307)
    assert "auth=expired" in response.headers["location"]
    assert anon_client.get("/api/auth/whoami").json()["email"] is None


def test_verify_token_cannot_be_reused(anon_client):
    users.invite_user("tester@test.local", users.QUELLEN_PFLEGER, invited_by="root@test.local")
    token = auth.create_magic_link_token("tester@test.local", auth.LOGIN_LINK_MAX_AGE_SECONDS)
    anon_client.get(f"/api/auth/verify?token={token}", follow_redirects=False)

    second_attempt = anon_client.get(f"/api/auth/verify?token={token}", follow_redirects=False)
    assert "auth=expired" in second_attempt.headers["location"]


def test_logout_clears_session(client):
    assert client.get("/api/auth/whoami").json()["email"] == PFLEGER
    client.post("/api/auth/logout")
    assert client.get("/api/auth/whoami").json()["email"] is None
    assert client.post("/api/sources", json={"title": "X", "text": "Y"}).status_code == 403


def test_invite_by_user_admin_creates_invited_user(anon_client):
    login(anon_client, "admin@test.local", users.USER_ADMIN)

    response = anon_client.post(
        "/api/auth/invite", json={"email": "new@test.local", "role": users.QUELLEN_PFLEGER}
    )

    assert response.status_code == 201
    data = response.json()
    assert data["email"] == "new@test.local"
    assert data["roles"] == [users.QUELLEN_PFLEGER]
    assert data["status"] == "invited"


def test_invite_forbids_user_admin_from_granting_system_admin(anon_client):
    login(anon_client, "admin@test.local", users.USER_ADMIN)

    response = anon_client.post(
        "/api/auth/invite", json={"email": "new@test.local", "role": users.SYSTEM_ADMIN}
    )

    assert response.status_code == 403


def test_invite_allows_system_admin_to_grant_any_role(anon_client):
    login(anon_client, "root@test.local", users.SYSTEM_ADMIN)

    response = anon_client.post(
        "/api/auth/invite", json={"email": "new@test.local", "role": users.USER_ADMIN}
    )

    assert response.status_code == 201


def test_invite_rejects_unknown_role(anon_client):
    login(anon_client, "admin@test.local", users.USER_ADMIN)

    response = anon_client.post(
        "/api/auth/invite", json={"email": "new@test.local", "role": "not-a-role"}
    )

    assert response.status_code == 400


def test_list_invited_users_requires_user_admin(anon_client):
    login(anon_client, "someone@test.local", users.QUELLEN_PFLEGER)
    response = anon_client.get("/api/auth/users")
    assert response.status_code == 403


def test_list_invited_users_returns_entries_for_admin(anon_client):
    login(anon_client, "admin@test.local", users.USER_ADMIN)
    anon_client.post(
        "/api/auth/invite", json={"email": "new@test.local", "role": users.QUELLEN_PFLEGER}
    )

    response = anon_client.get("/api/auth/users")

    assert response.status_code == 200
    emails = {u["email"] for u in response.json()}
    assert "new@test.local" in emails


def test_invite_stores_optional_name(anon_client):
    login(anon_client, "admin@test.local", users.USER_ADMIN)

    response = anon_client.post(
        "/api/auth/invite",
        json={"email": "new@test.local", "role": users.QUELLEN_PFLEGER, "name": "Nora Neu"},
    )

    assert response.status_code == 201
    assert response.json()["name"] == "Nora Neu"


def test_set_user_name_updates_existing_user(anon_client):
    login(anon_client, "admin@test.local", users.USER_ADMIN)
    anon_client.post("/api/auth/invite", json={"email": "new@test.local", "role": users.QUELLEN_PFLEGER})

    response = anon_client.put("/api/auth/users/new@test.local/name", json={"name": "Nora Neu"})

    assert response.status_code == 200
    assert response.json()["name"] == "Nora Neu"
    emails = {u["email"]: u["name"] for u in anon_client.get("/api/auth/users").json()}
    assert emails["new@test.local"] == "Nora Neu"


def test_set_user_name_requires_user_admin(anon_client):
    login(anon_client, "someone@test.local", users.QUELLEN_PFLEGER)

    response = anon_client.put("/api/auth/users/someone@test.local/name", json={"name": "X"})

    assert response.status_code == 403


def test_set_user_name_returns_404_for_unknown_user(anon_client):
    login(anon_client, "admin@test.local", users.USER_ADMIN)

    response = anon_client.put("/api/auth/users/nope@test.local/name", json={"name": "X"})

    assert response.status_code == 404


def test_audit_log_records_source_created(client):
    client.post("/api/sources", json={"title": "Auditierte Quelle", "text": "Text."})

    response = client.get("/api/audit-log")

    assert response.status_code == 200
    entries = response.json()
    assert any(
        e["action"] == "source_created" and e["target_label"] == "Auditierte Quelle" and e["actor_email"] == PFLEGER
        for e in entries
    )


def test_audit_log_records_source_update_and_delete(client):
    create_res = client.post("/api/sources", json={"title": "Zu ändern", "text": "Text."})
    source_id = create_res.json()["id"]

    client.put(f"/api/sources/{source_id}", json={"title": "Geändert", "text": "Neuer Text."})
    client.delete(f"/api/sources/{source_id}")

    actions = [e["action"] for e in client.get("/api/audit-log").json()]
    assert "source_updated" in actions
    assert "source_deleted" in actions


def test_audit_log_requires_quellen_pfleger(anon_client):
    login(anon_client, "someone@test.local")

    response = anon_client.get("/api/audit-log")

    assert response.status_code == 403


def test_delete_source_removes_it(client):
    create_res = client.post("/api/sources", json={"title": "Löschmich", "text": "Text."})
    source_id = create_res.json()["id"]

    response = client.delete(f"/api/sources/{source_id}")

    assert response.status_code == 204
    titles = [s["title"] for s in client.get("/api/sources").json()]
    assert "Löschmich" not in titles


def test_delete_source_cleans_up_chunks_and_author(client):
    create_res = client.post(
        "/api/sources", json={"title": "Löschmich", "authors": ["Jane Doe"], "text": "Text."}
    )
    source_id = create_res.json()["id"]

    client.delete(f"/api/sources/{source_id}")

    assert client.get("/api/authors").json() == []
    result = vectorstore.query([1.0, 0.0], top_k=5)
    assert result["ids"][0] == []


def test_delete_source_returns_404_for_unknown_id(client):
    response = client.delete("/api/sources/does-not-exist")
    assert response.status_code == 404


def test_delete_source_without_role_is_forbidden(client, anon_client):
    create_res = client.post("/api/sources", json={"title": "Bleibt", "text": "Text."})
    source_id = create_res.json()["id"]

    response = anon_client.delete(f"/api/sources/{source_id}")

    assert response.status_code == 403
    titles = [s["title"] for s in client.get("/api/sources").json()]
    assert "Bleibt" in titles


def test_restricted_source_hides_text_from_anon(client, anon_client):
    client.post(
        "/api/sources",
        json={"title": "Geschützt", "text": "Urheberrechtlich geschützter Inhalt.", "restricted": True},
    )

    sources = anon_client.get("/api/sources").json()

    assert sources[0]["restricted"] is True
    assert sources[0]["text"] == ""


def test_restricted_source_shows_full_text_to_pfleger(client):
    client.post(
        "/api/sources",
        json={"title": "Geschützt", "text": "Urheberrechtlich geschützter Inhalt.", "restricted": True},
    )

    sources = client.get("/api/sources").json()

    assert sources[0]["restricted"] is True
    assert sources[0]["text"] == "Urheberrechtlich geschützter Inhalt."


def test_list_sources_with_include_text_false_omits_text(client):
    client.post("/api/sources", json={"title": "Quelle", "text": "Ein längerer Volltext."})

    sources = client.get("/api/sources?include_text=false").json()

    assert sources[0]["title"] == "Quelle"
    assert sources[0]["text"] == ""


def test_list_sources_include_text_false_still_hides_restricted_relevance_fields(client, anon_client):
    client.post(
        "/api/sources",
        json={"title": "Geschützt", "text": "Geheim.", "restricted": True, "relevance_score": 8},
    )

    sources = anon_client.get("/api/sources?include_text=false").json()

    assert sources[0]["text"] == ""
    assert sources[0]["relevance_score"] is None


def test_list_sources_defaults_to_include_text_true(client):
    client.post("/api/sources", json={"title": "Quelle", "text": "Ein längerer Volltext."})

    sources = client.get("/api/sources").json()

    assert sources[0]["text"] == "Ein längerer Volltext."


def test_restricted_source_still_used_for_answers(client):
    client.post(
        "/api/sources",
        json={"title": "Geschützt", "text": "Urheberrechtlich geschützter Inhalt.", "restricted": True},
    )

    response = client.post("/api/ask", json={"question": "Frage?"})

    assert response.status_code == 200
    assert ask_result(response)["sources"][0]["text"] == "Urheberrechtlich geschützter Inhalt."


def test_update_restricted_source_with_empty_text_keeps_stored_text(client):
    create_res = client.post(
        "/api/sources",
        json={"title": "Alt", "text": "Geheimer Originaltext.", "restricted": True},
    )
    source_id = create_res.json()["id"]

    update_res = client.put(
        f"/api/sources/{source_id}",
        json={"title": "Neu", "text": "", "restricted": True},
    )

    assert update_res.status_code == 200
    assert update_res.json()["title"] == "Neu"
    assert update_res.json()["text"] == "Geheimer Originaltext."

    result = vectorstore.query([1.0, 0.0], top_k=5)
    assert result["documents"][0][0] == "Geheimer Originaltext."


def test_update_restricted_source_with_new_text_replaces_it(client):
    create_res = client.post(
        "/api/sources",
        json={"title": "Alt", "text": "Alter Text.", "restricted": True},
    )
    source_id = create_res.json()["id"]

    client.put(
        f"/api/sources/{source_id}",
        json={"title": "Alt", "text": "Ersetzter Text.", "restricted": True},
    )

    result = vectorstore.query([1.0, 0.0], top_k=5)
    assert result["documents"][0][0] == "Ersetzter Text."


def test_generate_source_summary_returns_ai_result(client, monkeypatch):
    create_res = client.post(
        "/api/sources",
        json={"title": "Ohne Zusammenfassung", "text": "Ein längerer Quelltext."},
    )
    source_id = create_res.json()["id"]

    monkeypatch.setattr(
        summarization,
        "generate_bilingual_summary",
        lambda text, *_known_terms: {
            "de": {"summary": "KI-Zusammenfassung.", "key_terms": ["Begriff A", "Begriff B"]},
            "en": {"summary": "AI summary.", "key_terms": ["Term A", "Term B"]},
        },
    )

    response = client.post(f"/api/sources/{source_id}/generate-summary")

    assert response.status_code == 200
    data = response.json()
    assert data["summary"] == "KI-Zusammenfassung."
    assert data["key_terms"] == ["Begriff A", "Begriff B"]

    response_en = client.post(
        f"/api/sources/{source_id}/generate-summary", headers={"X-Lang": "en"}
    )
    assert response_en.json()["summary"] == "AI summary."
    assert response_en.json()["key_terms"] == ["Term A", "Term B"]


def test_generate_source_summary_requires_pfleger_role(client, anon_client):
    create_res = client.post(
        "/api/sources",
        json={"title": "Quelle", "text": "Text."},
    )
    source_id = create_res.json()["id"]

    response = anon_client.post(f"/api/sources/{source_id}/generate-summary")

    assert response.status_code == 403


def test_generate_source_summary_unknown_source_returns_404(client):
    response = client.post("/api/sources/does-not-exist/generate-summary")
    assert response.status_code == 404


def test_update_source_summary_edit_marks_language_as_not_ai_generated(client):
    create_res = client.post("/api/sources", json={"title": "Quelle", "text": "Text."})
    source_id = create_res.json()["id"]

    client.put(
        f"/api/sources/{source_id}",
        json={"title": "Quelle", "text": "Text.", "summary": "Von Hand überarbeitet."},
    )

    stored = next(s for s in client.get("/api/sources").json() if s["id"] == source_id)
    assert stored["summary"] == "Von Hand überarbeitet."
    assert stored["summary_ai_generated"] is False


def test_update_source_summary_edit_triggers_background_translation(client, monkeypatch):
    create_res = client.post("/api/sources", json={"title": "Quelle", "text": "Text."})
    source_id = create_res.json()["id"]
    calls = []
    monkeypatch.setattr(
        summarization, "translate_summary", lambda text, target_lang="de": calls.append((text, target_lang)) or "Translated."
    )

    client.put(
        f"/api/sources/{source_id}",
        json={"title": "Quelle", "text": "Text.", "summary": "Von Hand überarbeitet."},
    )

    assert calls == [("Von Hand überarbeitet.", "en")]
    stored_en = client.get("/api/sources", headers={"X-Lang": "en"}).json()
    stored_en = next(s for s in stored_en if s["id"] == source_id)
    assert stored_en["summary"] == "Translated."
    assert stored_en["summary_ai_generated"] is False


def test_update_source_summary_edit_does_not_translate_when_summary_unset(client, monkeypatch):
    create_res = client.post("/api/sources", json={"title": "Quelle", "text": "Text."})
    source_id = create_res.json()["id"]
    calls = []
    monkeypatch.setattr(summarization, "translate_summary", lambda text, target_lang="de": calls.append(text))

    client.put(f"/api/sources/{source_id}", json={"title": "Neuer Titel", "text": "Text."})

    assert calls == []


def test_update_source_summary_edit_skips_translation_when_result_empty(client, monkeypatch):
    create_res = client.post("/api/sources", json={"title": "Quelle", "text": "Text."})
    source_id = create_res.json()["id"]
    monkeypatch.setattr(summarization, "translate_summary", lambda text, target_lang="de": "")

    client.put(
        f"/api/sources/{source_id}",
        json={"title": "Quelle", "text": "Text.", "summary": "Von Hand überarbeitet."},
    )

    stored_en = next(
        s for s in client.get("/api/sources", headers={"X-Lang": "en"}).json() if s["id"] == source_id
    )
    assert stored_en["summary"] == ""
    assert stored_en["summary_ai_generated"] is True


def test_translate_summary_background_does_not_overwrite_newer_manual_edit(client, monkeypatch):
    """Race-Schutz: läuft die Übersetzung noch, während die Zielsprache
    inzwischen selbst von Hand überarbeitet wurde, darf die Übersetzung die
    frische manuelle Fassung nicht kommentarlos überschreiben."""
    create_res = client.post("/api/sources", json={"title": "Quelle", "text": "Text."})
    source_id = create_res.json()["id"]

    main_module._translate_summary_background(source_id, "Alte Übersetzungsgrundlage.", "en")
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(summarization, "translate_summary", lambda text, target_lang="de": "Verspätete Übersetzung.")
        # Zielsprache "en" wurde inzwischen (simuliert) von Hand überarbeitet.
        client.put(
            f"/api/sources/{source_id}",
            json={"title": "Quelle", "text": "Text.", "summary": "Frisch von Hand auf Englisch."},
            headers={"X-Lang": "en"},
        )
        main_module._translate_summary_background(source_id, "Alte Übersetzungsgrundlage.", "en")

    stored_en = next(
        s for s in client.get("/api/sources", headers={"X-Lang": "en"}).json() if s["id"] == source_id
    )
    assert stored_en["summary"] == "Frisch von Hand auf Englisch."
    assert stored_en["summary_ai_generated"] is False


def test_generate_source_summary_skips_manually_edited_language(client, monkeypatch):
    create_res = client.post("/api/sources", json={"title": "Quelle", "text": "Text."})
    source_id = create_res.json()["id"]
    client.put(
        f"/api/sources/{source_id}",
        json={"title": "Quelle", "text": "Text.", "summary": "Von Hand überarbeitet (Deutsch)."},
    )
    monkeypatch.setattr(
        summarization,
        "generate_bilingual_summary",
        lambda text, *_known_terms: {
            "de": {"summary": "Neue KI-Zusammenfassung.", "key_terms": ["Neu"]},
            "en": {"summary": "New AI summary.", "key_terms": ["New"]},
        },
    )

    response_de = client.post(f"/api/sources/{source_id}/generate-summary")
    response_en = client.post(f"/api/sources/{source_id}/generate-summary", headers={"X-Lang": "en"})

    assert response_de.json()["summary"] == "Von Hand überarbeitet (Deutsch)."
    assert response_en.json()["summary"] == "New AI summary."
    stored = client.get("/api/sources").json()
    stored = next(s for s in stored if s["id"] == source_id)
    assert stored["summary_ai_generated"] is False


def test_generate_source_summary_skips_api_call_when_both_languages_protected(client, monkeypatch):
    create_res = client.post("/api/sources", json={"title": "Quelle", "text": "Text."})
    source_id = create_res.json()["id"]
    client.put(
        f"/api/sources/{source_id}",
        json={"title": "Quelle", "text": "Text.", "summary": "Deutsch von Hand."},
    )
    client.put(
        f"/api/sources/{source_id}",
        json={"title": "Quelle", "text": "Text.", "summary": "English by hand."},
        headers={"X-Lang": "en"},
    )

    def fail_if_called(text):
        raise AssertionError("generate_bilingual_summary hätte nicht aufgerufen werden dürfen")

    monkeypatch.setattr(summarization, "generate_bilingual_summary", fail_if_called)

    response = client.post(f"/api/sources/{source_id}/generate-summary")

    assert response.status_code == 200
    assert response.json()["summary"] == "Deutsch von Hand."


def test_list_authors_includes_empty_profile_fields_by_default(client):
    client.post("/api/sources", json={"title": "Quelle", "authors": ["Jane Doe"], "text": "Text."})

    response = client.get("/api/authors")

    assert response.status_code == 200
    entry = next(a for a in response.json() if a["name"] == "Jane Doe")
    assert entry["bio"] == ""
    assert entry["photo_url"] == ""
    assert entry["website"] == ""
    assert entry["social_links"] == []


def test_update_author_profile_requires_pfleger_role(client, anon_client):
    client.post("/api/sources", json={"title": "Quelle", "authors": ["Jane Doe"], "text": "Text."})

    response = anon_client.put("/api/authors/Jane Doe", json={"bio": "Vita."})

    assert response.status_code == 403


def test_update_author_profile_unknown_author_returns_404(client):
    response = client.put("/api/authors/Does Not Exist", json={"bio": "Vita."})
    assert response.status_code == 404


def test_update_author_profile_updates_bio_and_links(client):
    client.post("/api/sources", json={"title": "Quelle", "authors": ["Jane Doe"], "text": "Text."})

    response = client.put(
        "/api/authors/Jane Doe",
        json={
            "bio": "Kurze Vita.",
            "photo_url": "https://example.org/foto.jpg",
            "website": "https://example.org",
            "social_links": [{"platform": "LinkedIn", "url": "https://linkedin.com/in/jane"}],
        },
    )

    assert response.status_code == 200
    data = response.json()
    assert data["bio"] == "Kurze Vita."
    assert data["photo_url"] == "https://example.org/foto.jpg"
    assert data["website"] == "https://example.org"
    assert data["social_links"] == [{"platform": "LinkedIn", "url": "https://linkedin.com/in/jane"}]

    listed = next(a for a in client.get("/api/authors").json() if a["name"] == "Jane Doe")
    assert listed["bio"] == "Kurze Vita."


def test_update_author_profile_partial_update_preserves_other_fields(client):
    client.post("/api/sources", json={"title": "Quelle", "authors": ["Jane Doe"], "text": "Text."})
    client.put("/api/authors/Jane Doe", json={"bio": "Erste Vita.", "website": "https://jane.example"})

    response = client.put("/api/authors/Jane Doe", json={"bio": "Aktualisierte Vita."})

    assert response.status_code == 200
    data = response.json()
    assert data["bio"] == "Aktualisierte Vita."
    assert data["website"] == "https://jane.example"


def test_rename_author_updates_sources_and_registry(client):
    client.post("/api/sources", json={"title": "Quelle", "authors": ["Jane Doe"], "text": "Text."})
    client.put("/api/authors/Jane Doe", json={"bio": "Vita von Jane."})

    response = client.post("/api/authors/Jane Doe/rename", json={"new_name": "Jane Smith"})

    assert response.status_code == 200
    data = response.json()
    assert data["name"] == "Jane Smith"
    assert data["bio"] == "Vita von Jane."

    names = {a["name"] for a in client.get("/api/authors").json()}
    assert "Jane Smith" in names
    assert "Jane Doe" not in names

    source = client.get("/api/sources").json()[0]
    assert source["authors"] == ["Jane Smith"]


def test_rename_author_preserves_coauthors(client):
    client.post(
        "/api/sources",
        json={"title": "Quelle", "authors": ["Jane Doe", "John Roe"], "text": "Text."},
    )

    client.post("/api/authors/Jane Doe/rename", json={"new_name": "Jane Smith"})

    source = client.get("/api/sources").json()[0]
    assert set(source["authors"]) == {"Jane Smith", "John Roe"}


def test_rename_author_deduplicates_when_merging_into_existing_coauthor(client):
    client.post(
        "/api/sources",
        json={"title": "Quelle", "authors": ["Jane Doe", "Jane Smith"], "text": "Text."},
    )

    client.post("/api/authors/Jane Doe/rename", json={"new_name": "Jane Smith"})

    source = client.get("/api/sources").json()[0]
    assert source["authors"] == ["Jane Smith"]


def test_rename_author_requires_pfleger_role(client, anon_client):
    client.post("/api/sources", json={"title": "Quelle", "authors": ["Jane Doe"], "text": "Text."})

    response = anon_client.post("/api/authors/Jane Doe/rename", json={"new_name": "Jane Smith"})

    assert response.status_code == 403


def test_rename_author_unknown_author_returns_404(client):
    response = client.post("/api/authors/Does Not Exist/rename", json={"new_name": "New Name"})
    assert response.status_code == 404


def test_rename_author_rejects_empty_new_name(client):
    client.post("/api/sources", json={"title": "Quelle", "authors": ["Jane Doe"], "text": "Text."})

    response = client.post("/api/authors/Jane Doe/rename", json={"new_name": "   "})

    assert response.status_code == 400


def test_generate_author_bio_returns_ai_result(client, monkeypatch):
    client.post("/api/sources", json={"title": "Quelle", "authors": ["Jane Doe"], "text": "Text."})
    monkeypatch.setattr(
        summarization, "generate_author_bio", lambda name, texts, lang="de": "KI-Vita."
    )

    response = client.post("/api/authors/Jane Doe/generate-bio")

    assert response.status_code == 200
    assert response.json()["bio"] == "KI-Vita."
    listed = next(a for a in client.get("/api/authors").json() if a["name"] == "Jane Doe")
    assert listed["bio"] == "KI-Vita."
    assert listed["bio_ai_generated"] is True


def test_update_author_profile_clears_ai_flag_when_bio_text_changes(client, monkeypatch):
    client.post("/api/sources", json={"title": "Quelle", "authors": ["Jane Doe"], "text": "Text."})
    monkeypatch.setattr(
        summarization, "generate_author_bio", lambda name, texts, lang="de": "KI-Vita."
    )
    client.post("/api/authors/Jane Doe/generate-bio")

    response = client.put("/api/authors/Jane Doe", json={"bio": "Von Hand überarbeitete Vita."})

    assert response.status_code == 200
    assert response.json()["bio_ai_generated"] is False


def test_list_authors_resolves_bio_per_language(client, monkeypatch):
    # Backlog-Fix: die Vita ist seit der Sprachumschaltung bilingual
    # gespeichert (bio_de/bio_en) - GET /api/authors muss je nach X-Lang die
    # jeweils passende Sprachversion (plus deren eigenes bio_ai_generated-Flag)
    # zurückgeben, nicht immer dieselbe.
    client.post("/api/sources", json={"title": "Quelle", "authors": ["Jane Doe"], "text": "Text."})
    client.put(
        "/api/authors/Jane Doe", json={"bio": "Deutsche Vita."}, headers={"X-Lang": "de"}
    )
    client.put(
        "/api/authors/Jane Doe", json={"bio": "English bio."}, headers={"X-Lang": "en"}
    )

    listed_de = next(a for a in client.get("/api/authors", headers={"X-Lang": "de"}).json() if a["name"] == "Jane Doe")
    listed_en = next(a for a in client.get("/api/authors", headers={"X-Lang": "en"}).json() if a["name"] == "Jane Doe")

    assert listed_de["bio"] == "Deutsche Vita."
    assert listed_en["bio"] == "English bio."


def test_update_author_profile_writes_only_current_language_bio(client):
    client.post("/api/sources", json={"title": "Quelle", "authors": ["Jane Doe"], "text": "Text."})

    client.put("/api/authors/Jane Doe", json={"bio": "Deutsche Vita."}, headers={"X-Lang": "de"})
    response = client.put("/api/authors/Jane Doe", json={"bio": "English bio."}, headers={"X-Lang": "en"})

    assert response.json()["bio"] == "English bio."
    listed_de = next(a for a in client.get("/api/authors", headers={"X-Lang": "de"}).json() if a["name"] == "Jane Doe")
    assert listed_de["bio"] == "Deutsche Vita."


def test_generate_author_bio_endpoint_writes_only_current_language(client, monkeypatch):
    client.post("/api/sources", json={"title": "Quelle", "authors": ["Jane Doe"], "text": "Text."})
    monkeypatch.setattr(
        summarization,
        "generate_author_bio",
        lambda name, texts, lang="de": f"Vita ({lang}).",
    )

    client.post("/api/authors/Jane Doe/generate-bio", headers={"X-Lang": "en"})

    listed_de = next(a for a in client.get("/api/authors", headers={"X-Lang": "de"}).json() if a["name"] == "Jane Doe")
    listed_en = next(a for a in client.get("/api/authors", headers={"X-Lang": "en"}).json() if a["name"] == "Jane Doe")
    assert listed_de["bio"] == ""
    assert listed_en["bio"] == "Vita (en)."
    assert listed_en["bio_ai_generated"] is True


def test_generate_author_bio_background_generates_both_languages(client, monkeypatch):
    calls = []
    monkeypatch.setattr(
        summarization,
        "generate_author_bio",
        lambda name, texts, lang="de": calls.append(lang) or f"Vita ({lang}).",
    )

    client.post("/api/sources", json={"title": "Quelle", "authors": ["Jane Doe"], "text": "Text."})

    assert sorted(calls) == ["de", "en"]
    listed_de = next(a for a in client.get("/api/authors", headers={"X-Lang": "de"}).json() if a["name"] == "Jane Doe")
    listed_en = next(a for a in client.get("/api/authors", headers={"X-Lang": "en"}).json() if a["name"] == "Jane Doe")
    assert listed_de["bio"] == "Vita (de)."
    assert listed_en["bio"] == "Vita (en)."


def test_generate_author_bio_requires_pfleger_role(client, anon_client):
    client.post("/api/sources", json={"title": "Quelle", "authors": ["Jane Doe"], "text": "Text."})

    response = anon_client.post("/api/authors/Jane Doe/generate-bio")

    assert response.status_code == 403


def test_generate_author_bio_unknown_author_returns_404(client):
    response = client.post("/api/authors/Does Not Exist/generate-bio")
    assert response.status_code == 404


def test_generate_author_bio_preview_works_for_unregistered_author(client, monkeypatch):
    # Backlog #86: KI-Vita-Vorschlag für eine gerade erst im Formular
    # eingetragene, noch nicht gespeicherte Person - _find_author kennt sie
    # noch nicht, der Vorschlag stützt sich stattdessen auf den aktuell im
    # Formular stehenden Text.
    monkeypatch.setattr(
        summarization,
        "generate_author_bio",
        lambda name, texts, lang="de": f"Vita für {name} aus: {texts[0]}",
    )

    response = client.post(
        "/api/authors/generate-bio-preview",
        json={"name": "Neue Person", "text": "Titel: Zusammenfassung."},
    )

    assert response.status_code == 200
    assert response.json()["bio"] == "Vita für Neue Person aus: Titel: Zusammenfassung."


def test_generate_author_bio_preview_does_not_persist_profile(client, monkeypatch):
    monkeypatch.setattr(
        summarization, "generate_author_bio", lambda name, texts, lang="de": "KI-Vita."
    )

    client.post(
        "/api/authors/generate-bio-preview",
        json={"name": "Neue Person", "text": "Text."},
    )

    assert all(a["name"] != "Neue Person" for a in client.get("/api/authors").json())


def test_generate_author_bio_preview_requires_pfleger_role(anon_client):
    response = anon_client.post(
        "/api/authors/generate-bio-preview",
        json={"name": "Neue Person", "text": "Text."},
    )

    assert response.status_code == 403


def test_generate_key_terms_preview_derives_from_given_text(client, monkeypatch):
    # Backlog: Begriffsliste soll aus dem aktuell im Formular stehenden
    # (ggf. von Hand überarbeiteten) Zusammenfassungstext ableitbar sein,
    # ohne die gespeicherte Quelle oder deren Zusammenfassung anzurühren.
    monkeypatch.setattr(
        summarization,
        "extract_key_terms",
        lambda text, lang="de", known_terms=None: [f"Begriff aus: {text}"],
    )

    response = client.post(
        "/api/sources/generate-key-terms-preview",
        json={"text": "Eine von Hand geschriebene Zusammenfassung."},
    )

    assert response.status_code == 200
    assert response.json()["key_terms"] == ["Begriff aus: Eine von Hand geschriebene Zusammenfassung."]


def test_generate_key_terms_preview_does_not_persist_anything(client, monkeypatch):
    create_res = client.post("/api/sources", json={"title": "Quelle", "text": "Text."})
    source_id = create_res.json()["id"]
    client.put(
        f"/api/sources/{source_id}",
        json={"title": "Quelle", "text": "Text.", "summary": "Alte Zusammenfassung.", "key_terms": ["Alt"]},
    )
    monkeypatch.setattr(summarization, "extract_key_terms", lambda text, lang="de", known_terms=None: ["Neu"])

    client.post(
        "/api/sources/generate-key-terms-preview",
        json={"text": "Andere Zusammenfassung."},
    )

    stored = client.get("/api/sources").json()
    source = next(s for s in stored if s["id"] == source_id)
    assert source["summary"] == "Alte Zusammenfassung."
    assert source["key_terms"] == ["Alt"]


def test_generate_key_terms_preview_requires_pfleger_role(anon_client):
    response = anon_client.post(
        "/api/sources/generate-key-terms-preview",
        json={"text": "Text."},
    )

    assert response.status_code == 403


def test_add_source_auto_generates_bio_for_new_author(client, monkeypatch):
    monkeypatch.setattr(
        summarization, "generate_author_bio", lambda name, texts, lang="de": "Automatische Vita."
    )

    client.post("/api/sources", json={"title": "Quelle", "authors": ["Jane Doe"], "text": "Text."})

    listed = next(a for a in client.get("/api/authors").json() if a["name"] == "Jane Doe")
    assert listed["bio"] == "Automatische Vita."
    assert listed["bio_ai_generated"] is True


def test_generate_author_bio_background_does_not_overwrite_bio_saved_during_ai_call(client, monkeypatch):
    # Regressionstest für Backlog #86: das "Autorenprofil pflegen"-Panel im
    # Anlegen-Formular sendet direkt nach dem Anlegen der Quelle ein PUT mit
    # der von Hand eingegebenen Vita. Der KI-Aufruf zur automatischen
    # Vita-Generierung läuft im selben Moment im Hintergrund und dauert
    # länger - schreibt er NACH dem manuellen PUT, darf er die von Hand
    # gepflegte Vita nicht mehr überschreiben (siehe zweite Prüfung in
    # _generate_author_bio_background unmittelbar vor dem Schreiben).
    def fake_generate_author_bio(name, texts, lang="de"):
        client.put(f"/api/authors/{name}", json={"bio": "Manuell gepflegte Vita."})
        return "Automatische Vita."

    monkeypatch.setattr(summarization, "generate_author_bio", fake_generate_author_bio)

    client.post("/api/sources", json={"title": "Quelle", "authors": ["Jane Doe"], "text": "Text."})

    listed = next(a for a in client.get("/api/authors").json() if a["name"] == "Jane Doe")
    assert listed["bio"] == "Manuell gepflegte Vita."
    assert listed["bio_ai_generated"] is not True


def test_add_source_does_not_regenerate_bio_for_already_known_author(client, monkeypatch):
    # Seit der bilingualen Vita wird pro neuer Person zweimal generiert
    # (einmal je Sprache, siehe _generate_author_bio_background) - die
    # zweite Quelle mit derselben, bereits bekannten Person darf aber
    # keinen weiteren Aufruf auslösen.
    calls = []
    monkeypatch.setattr(
        summarization,
        "generate_author_bio",
        lambda name, texts, lang="de": calls.append(name) or "Automatische Vita.",
    )

    client.post("/api/sources", json={"title": "Erste Quelle", "authors": ["Jane Doe"], "text": "Text."})
    client.post("/api/sources", json={"title": "Zweite Quelle", "authors": ["Jane Doe"], "text": "Text."})

    assert calls == ["Jane Doe", "Jane Doe"]


def test_add_source_does_not_generate_bio_for_empty_author_name(client, monkeypatch):
    calls = []
    monkeypatch.setattr(
        summarization,
        "generate_author_bio",
        lambda name, texts, lang="de": calls.append(name) or "Vita.",
    )

    client.post("/api/sources", json={"title": "Quelle", "authors": [""], "text": "Text."})

    assert calls == []


def test_update_source_auto_generates_bio_only_for_newly_added_author(client, monkeypatch):
    calls = []
    monkeypatch.setattr(
        summarization,
        "generate_author_bio",
        lambda name, texts, lang="de": calls.append(name) or "Vita.",
    )
    create_res = client.post(
        "/api/sources", json={"title": "Quelle", "authors": ["Jane Doe"], "text": "Text."}
    )
    source_id = create_res.json()["id"]
    calls.clear()

    client.put(
        f"/api/sources/{source_id}",
        json={"title": "Quelle", "authors": ["Jane Doe", "Neue Person"], "text": "Text."},
    )

    assert calls == ["Neue Person", "Neue Person"]


def test_update_source_does_not_treat_authors_sole_source_edit_as_new(client, monkeypatch):
    # Regressionstest: unregister_source() (vor dem Neu-Registrieren in
    # update_source) löscht den Registry-Eintrag einer Person kurzzeitig,
    # wenn dies ihre einzige Quelle war - das darf nicht dazu führen, dass
    # eine bereits vorhandene Vita durch eine neu generierte überschrieben wird.
    monkeypatch.setattr(
        summarization, "generate_author_bio", lambda name, texts, lang="de": "Sollte nicht erscheinen."
    )
    create_res = client.post(
        "/api/sources", json={"title": "Quelle", "authors": ["Jane Doe"], "text": "Text."}
    )
    source_id = create_res.json()["id"]
    client.put("/api/authors/Jane Doe", json={"bio": "Von Hand gepflegte Vita."})

    client.put(
        f"/api/sources/{source_id}",
        json={"title": "Aktualisierter Titel", "authors": ["Jane Doe"], "text": "Text."},
    )

    listed = next(a for a in client.get("/api/authors").json() if a["name"] == "Jane Doe")
    assert listed["bio"] == "Von Hand gepflegte Vita."


def test_extract_pdf_upload_returns_extracted_fields(client, monkeypatch):
    monkeypatch.setattr(
        extraction,
        "extract_pdf",
        lambda data: {
            "title": "PDF-Titel",
            "authors": ["PDF-Autor"],
            "date": "2023-01-01",
            "text": "PDF-Inhalt.",
            "extracted": True,
        },
    )

    response = client.post(
        "/api/extract-pdf-upload",
        files={"file": ("test.pdf", b"%PDF-1.4 fake", "application/pdf")},
    )

    assert response.status_code == 200
    data = response.json()
    assert data["title"] == "PDF-Titel"
    assert data["extracted"] is True
    assert data["upload_id"]


def test_extract_pdf_upload_without_role_is_forbidden(anon_client):
    response = anon_client.post(
        "/api/extract-pdf-upload",
        files={"file": ("test.pdf", b"%PDF-1.4 fake", "application/pdf")},
    )
    assert response.status_code == 403


def test_add_source_with_pdf_upload_id_persists_file(client, monkeypatch):
    monkeypatch.setattr(
        extraction,
        "extract_pdf",
        lambda data: {
            "title": "PDF-Titel",
            "authors": [],
            "date": "",
            "text": "PDF-Inhalt.",
            "extracted": True,
        },
    )
    upload_res = client.post(
        "/api/extract-pdf-upload",
        files={"file": ("test.pdf", b"%PDF-1.4 fake", "application/pdf")},
    )
    upload_id = upload_res.json()["upload_id"]

    create_res = client.post(
        "/api/sources",
        json={"title": "Aus PDF", "text": "PDF-Inhalt.", "pdf_upload_id": upload_id},
    )

    source_id = create_res.json()["id"]
    assert (main_module.PDF_DIR / f"{source_id}.pdf").exists()
    assert not (main_module.PDF_UPLOAD_STAGING_DIR / f"{upload_id}.pdf").exists()

    sources = client.get("/api/sources").json()
    entry = next(s for s in sources if s["id"] == source_id)
    assert entry["has_pdf"] is True


def test_add_source_rejects_pdf_upload_id_with_missing_staged_file(client):
    """Regressionstest (Bug 2026-08-23, per realem Produktions-Vorfall): ein
    pdf_upload_id, dessen hochgeladene Datei nicht mehr existiert (z.B.
    bereits verwendeter/veralteter Wert), führte bisher klaglos zu einer
    angelegten Quelle, deren Hintergrund-OCR-Job garantiert scheitert - mit
    der irreführenden Meldung "Texterkennung fehlgeschlagen", obwohl die
    KI-Texterkennung nie aufgerufen wurde. add_source() muss das synchron
    UND FRÜH ablehnen, statt eine zum Scheitern verurteilte Quelle
    anzulegen."""
    response = client.post(
        "/api/sources",
        json={"title": "Aus PDF", "text": "", "pdf_upload_id": "nie-hochgeladen"},
    )

    assert response.status_code == 400
    assert client.get("/api/sources").json() == []


def test_add_source_with_pdf_upload_id_and_manual_text_still_validates_upload(client):
    """Die Prüfung greift unabhängig davon, ob gleichzeitig schon Text
    manuell eingegeben wurde (dann wäre die Quelle selbst nicht "deferred",
    die PDF-Datei würde aber trotzdem nie existieren)."""
    response = client.post(
        "/api/sources",
        json={"title": "Aus PDF", "text": "Von Hand eingegeben.", "pdf_upload_id": "nie-hochgeladen"},
    )

    assert response.status_code == 400


def test_add_source_rejects_path_traversal_pdf_upload_id(client, tmp_path):
    # Sicherheit (2026-09-23): pdf_upload_id kommt ungeprüft vom Client -
    # _pdf_upload_staging_path baute den Dateipfad bisher direkt daraus
    # (f"{upload_id}.pdf"), ein "../"-präpariertes upload_id hätte damit auf
    # eine beliebige, auf ".pdf" endende Datei des Systembenutzers zeigen
    # können (siehe _consume_pdf_upload: staged_path.replace()). Legt
    # gezielt eine Datei AUSSERHALB des Staging-Verzeichnisses an, die vom
    # Namen her als Ziel eines Traversal-Versuchs passen würde.
    outside_target = main_module.PDF_UPLOAD_STAGING_DIR.parent / "secret.pdf"
    outside_target.write_bytes(b"geheime Datei, darf nicht bewegt werden")
    traversal_id = f"../{outside_target.stem}"

    response = client.post(
        "/api/sources",
        json={"title": "Angriff", "text": "", "pdf_upload_id": traversal_id},
    )

    assert response.status_code == 400
    assert client.get("/api/sources").json() == []
    assert outside_target.exists()
    assert outside_target.read_bytes() == b"geheime Datei, darf nicht bewegt werden"


def test_add_source_audio_upload_id_wildcard_cannot_steal_another_upload(client, monkeypatch):
    # Sicherheit (2026-09-23): _consume_audio_upload nutzte upload_id
    # ungeprüft als Glob-Muster (AUDIO_UPLOAD_STAGING_DIR.glob(f"{upload_id}.*"))
    # - "*" als audio_upload_id hätte damit die zuerst gefundene, FREMDE
    # gerade hochgeladene Audiodatei im selben Verzeichnis getroffen, egal
    # unter welcher echten ID sie lag.
    monkeypatch.setattr(extraction, "transcribe_audio", lambda path, **kw: ("Text.", None))
    legit_upload = client.post(
        "/api/extract-audio-upload",
        files={"file": ("opfer.mp3", b"fremde-datei", "audio/mpeg")},
    ).json()
    legit_upload_id = legit_upload["upload_id"]

    response = client.post(
        "/api/sources",
        json={"title": "Angriff", "text": "Beliebiger Text.", "audio_upload_id": "*"},
    )

    assert response.status_code == 200
    source_id = response.json()["id"]
    assert response.json()["has_audio"] is False
    assert not list(main_module.AUDIO_DIR.glob(f"{source_id}.*"))
    # Die fremde Datei liegt weiterhin unangetastet unter ihrer echten ID.
    remaining = list(main_module.AUDIO_UPLOAD_STAGING_DIR.glob(f"{legit_upload_id}.*"))
    assert len(remaining) == 1
    assert remaining[0].read_bytes() == b"fremde-datei"


def test_extract_audio_upload_returns_immediately_without_transcribing(client, monkeypatch):
    # Transkription kann Minuten dauern und läuft deshalb erst als
    # Hintergrund-Job nach dem Anlegen der Quelle - die Upload-Vorschau
    # darf transcribe_audio gar nicht erst aufrufen.
    def _fail_if_called(*args, **kwargs):
        raise AssertionError("transcribe_audio darf beim Upload-Preview nicht aufgerufen werden")

    monkeypatch.setattr(extraction, "transcribe_audio", _fail_if_called)

    response = client.post(
        "/api/extract-audio-upload",
        files={"file": ("episode.mp3", b"fake-mp3-bytes", "audio/mpeg")},
    )

    assert response.status_code == 200
    data = response.json()
    assert data["title"] == "Episode"
    assert data["text"] == ""
    assert data["extracted"] is False
    assert data["upload_id"]


def test_extract_audio_upload_without_role_is_forbidden(anon_client):
    response = anon_client.post(
        "/api/extract-audio-upload",
        files={"file": ("episode.mp3", b"fake-mp3-bytes", "audio/mpeg")},
    )
    assert response.status_code == 403


def test_add_source_with_audio_upload_id_persists_file(client, monkeypatch):
    monkeypatch.setattr(extraction, "transcribe_audio", lambda path, **kw: ("Transkribierter Text.", None))
    upload_res = client.post(
        "/api/extract-audio-upload",
        files={"file": ("episode.mp3", b"fake-mp3-bytes", "audio/mpeg")},
    )
    upload_id = upload_res.json()["upload_id"]

    create_res = client.post(
        "/api/sources",
        json={"title": "Aus Audio", "text": "Transkribierter Text.", "audio_upload_id": upload_id},
    )

    source_id = create_res.json()["id"]
    stored = list(main_module.AUDIO_DIR.glob(f"{source_id}.*"))
    assert len(stored) == 1
    assert stored[0].read_bytes() == b"fake-mp3-bytes"
    assert not list(main_module.AUDIO_UPLOAD_STAGING_DIR.glob(f"{upload_id}.*"))

    sources = client.get("/api/sources").json()
    entry = next(s for s in sources if s["id"] == source_id)
    assert entry["has_audio"] is True


def test_get_source_audio_returns_file_content(client, monkeypatch):
    monkeypatch.setattr(extraction, "transcribe_audio", lambda path, **kw: ("Transkribierter Text.", None))
    upload_res = client.post(
        "/api/extract-audio-upload",
        files={"file": ("episode.mp3", b"fake-mp3-bytes", "audio/mpeg")},
    )
    upload_id = upload_res.json()["upload_id"]
    create_res = client.post(
        "/api/sources",
        json={"title": "Aus Audio", "text": "Transkribierter Text.", "audio_upload_id": upload_id},
    )
    source_id = create_res.json()["id"]

    response = client.get(f"/api/sources/{source_id}/audio")

    assert response.status_code == 200
    assert response.content == b"fake-mp3-bytes"
    assert response.headers["content-type"] == "audio/mpeg"


def test_get_source_audio_requires_pfleger_role(client, anon_client):
    create_res = client.post("/api/sources", json={"title": "Quelle", "text": "Text."})
    source_id = create_res.json()["id"]

    response = anon_client.get(f"/api/sources/{source_id}/audio")

    assert response.status_code == 403


def test_get_source_audio_returns_404_without_audio_file(client):
    create_res = client.post("/api/sources", json={"title": "Quelle", "text": "Text."})
    source_id = create_res.json()["id"]

    response = client.get(f"/api/sources/{source_id}/audio")

    assert response.status_code == 404


def test_source_without_pdf_reports_has_pdf_false(client):
    create_res = client.post("/api/sources", json={"title": "Quelle", "text": "Text."})
    source_id = create_res.json()["id"]

    sources = client.get("/api/sources").json()
    entry = next(s for s in sources if s["id"] == source_id)
    assert entry["has_pdf"] is False


def test_get_source_pdf_returns_file_content(client, monkeypatch):
    monkeypatch.setattr(
        extraction,
        "extract_pdf",
        lambda data: {"title": "PDF-Titel", "authors": [], "date": "", "text": "PDF-Inhalt.", "extracted": True},
    )
    upload_res = client.post(
        "/api/extract-pdf-upload",
        files={"file": ("test.pdf", b"%PDF-1.4 fake", "application/pdf")},
    )
    upload_id = upload_res.json()["upload_id"]
    create_res = client.post(
        "/api/sources",
        json={"title": "Aus PDF", "text": "PDF-Inhalt.", "pdf_upload_id": upload_id},
    )
    source_id = create_res.json()["id"]

    response = client.get(f"/api/sources/{source_id}/pdf")

    assert response.status_code == 200
    assert response.content == b"%PDF-1.4 fake"
    assert response.headers["content-type"] == "application/pdf"


def test_get_source_pdf_requires_pfleger_role(client, anon_client):
    create_res = client.post("/api/sources", json={"title": "Quelle", "text": "Text."})
    source_id = create_res.json()["id"]

    response = anon_client.get(f"/api/sources/{source_id}/pdf")

    assert response.status_code == 403


def test_get_source_pdf_returns_404_when_no_pdf_stored(client):
    create_res = client.post("/api/sources", json={"title": "Quelle", "text": "Text."})
    source_id = create_res.json()["id"]

    response = client.get(f"/api/sources/{source_id}/pdf")

    assert response.status_code == 404


def test_check_source_url_reports_reachability(client, monkeypatch):
    create_res = client.post(
        "/api/sources",
        json={"title": "Mit URL", "url": "https://example.org", "text": "Text."},
    )
    source_id = create_res.json()["id"]

    monkeypatch.setattr(
        monitoring,
        "check_url",
        lambda url: {"reachable": False, "status_code": 404, "reason_code": "http_error"},
    )

    response = client.get(f"/api/sources/{source_id}/check-url")

    assert response.status_code == 200
    data = response.json()
    assert data["has_url"] is True
    assert data["reachable"] is False
    assert data["status_code"] == 404
    assert data["reason_code"] == "http_error"


def test_check_source_url_without_url_reports_has_url_false(client):
    create_res = client.post("/api/sources", json={"title": "Ohne URL", "text": "Text."})
    source_id = create_res.json()["id"]

    response = client.get(f"/api/sources/{source_id}/check-url")

    assert response.status_code == 200
    assert response.json() == {
        "has_url": False,
        "reachable": None,
        "status_code": None,
        "reason_code": None,
    }


def test_check_source_url_without_role_is_forbidden(client, anon_client):
    create_res = client.post(
        "/api/sources", json={"title": "Mit URL", "url": "https://example.org", "text": "Text."}
    )
    source_id = create_res.json()["id"]

    response = anon_client.get(f"/api/sources/{source_id}/check-url")

    assert response.status_code == 403


def _mark_source_link_broken(source_id: str) -> None:
    sources = main_module._load_sources()
    sources[source_id]["url_reachable"] = False
    sources[source_id]["url_reason_code"] = "http_error"
    sources[source_id]["url_status_code"] = 404
    sources[source_id]["url_checked_at"] = "2026-01-01T00:00:00+00:00"
    main_module._save_sources(sources)


def test_verify_source_link_marks_broken_link_as_reachable(client):
    # Nutzerwunsch (2026-09-01, real gemeldet): der automatische Link-Check
    # meldet gelegentlich fälschlich einen funktionierenden Link als nicht
    # erreichbar - Quellen-Pfleger:innen können ihn nach eigener manueller
    # Prüfung selbst wieder als in Ordnung markieren.
    source_id = client.post(
        "/api/sources", json={"title": "Mit URL", "url": "https://example.org", "text": "Text."}
    ).json()["id"]
    _mark_source_link_broken(source_id)

    response = client.post(f"/api/sources/{source_id}/verify-link")

    assert response.status_code == 200
    entry = main_module._load_sources()[source_id]
    assert entry["url_reachable"] is True
    assert entry["url_reason_code"] is None
    assert entry["url_status_code"] is None


def test_verify_source_link_rejects_when_link_not_currently_broken(client):
    source_id = client.post(
        "/api/sources", json={"title": "Mit URL", "url": "https://example.org", "text": "Text."}
    ).json()["id"]

    response = client.post(f"/api/sources/{source_id}/verify-link")

    assert response.status_code == 400


def test_verify_source_link_requires_pfleger_role(client, anon_client):
    source_id = client.post(
        "/api/sources", json={"title": "Mit URL", "url": "https://example.org", "text": "Text."}
    ).json()["id"]
    _mark_source_link_broken(source_id)

    response = anon_client.post(f"/api/sources/{source_id}/verify-link")

    assert response.status_code == 403


def test_verify_source_link_returns_404_for_unknown_source(client):
    response = client.post("/api/sources/does-not-exist/verify-link")

    assert response.status_code == 404


def test_verify_source_link_logs_revertible_audit_entry(client):
    source_id = client.post(
        "/api/sources", json={"title": "Mit URL", "url": "https://example.org", "text": "Text."}
    ).json()["id"]
    _mark_source_link_broken(source_id)

    client.post(f"/api/sources/{source_id}/verify-link")

    entries = audit.list_entries()
    assert entries[0]["action"] == "source_link_manually_verified"
    assert entries[0]["entity_type"] == "source"
    assert entries[0]["entity_id"] == source_id
    assert entries[0]["revertible"] is True
    assert entries[0]["changes"]["url_reachable"] == {"old": False, "new": True}


def test_verify_source_link_can_be_reverted(client):
    source_id = client.post(
        "/api/sources", json={"title": "Mit URL", "url": "https://example.org", "text": "Text."}
    ).json()["id"]
    _mark_source_link_broken(source_id)
    client.post(f"/api/sources/{source_id}/verify-link")
    entry_id = audit.list_entries()[0]["id"]

    response = client.post(f"/api/audit-log/{entry_id}/revert")

    assert response.status_code == 200
    entry = main_module._load_sources()[source_id]
    assert entry["url_reachable"] is False
    assert entry["url_reason_code"] == "http_error"
    assert entry["url_status_code"] == 404


def test_get_version_returns_a_string(client):
    response = client.get("/api/version")
    assert response.status_code == 200
    assert isinstance(response.json()["version"], str)
    assert response.json()["version"]


# Backlog #75: Embed-Snippet für die Konversationsansicht. Ohne gesetztes
# EMBED_ENABLED (Standardfall) bleibt /embed.html unerreichbar und der Footer-
# Link unsichtbar - ohne Schalter kein Widget. Die "...by_default"-Tests
# unten setzen den Wert bewusst per monkeypatch.delenv explizit auf "nicht
# gesetzt", statt sich (wie ursprünglich) auf eine zufällig leere Ambient-
# Umgebungsvariable zu verlassen - Bug (2026-08-29): schlug plötzlich fehl,
# nachdem EMBED_ENABLED=true lokal in .env aktiviert wurde, da os.environ.get
# das reale Prozess-Environment liest, nicht nur die Testkonfiguration.


def test_version_reports_embed_disabled_by_default(client, monkeypatch):
    monkeypatch.delenv("EMBED_ENABLED", raising=False)
    response = client.get("/api/version")
    assert response.json()["embed_enabled"] is False


def test_version_reports_embed_enabled_when_flag_set(client, monkeypatch):
    monkeypatch.setenv("EMBED_ENABLED", "true")
    response = client.get("/api/version")
    assert response.json()["embed_enabled"] is True


def test_embed_page_returns_404_by_default(anon_client, monkeypatch):
    monkeypatch.delenv("EMBED_ENABLED", raising=False)
    response = anon_client.get("/embed.html")
    assert response.status_code == 404


def test_embed_page_reachable_when_flag_set(anon_client, monkeypatch):
    monkeypatch.setenv("EMBED_ENABLED", "true")
    response = anon_client.get("/embed.html")
    assert response.status_code == 200
    assert 'id="question-form"' in response.text


def test_embed_page_allows_framing_only_when_flag_set(anon_client, monkeypatch):
    monkeypatch.setenv("EMBED_ENABLED", "true")
    response = anon_client.get("/embed.html")
    assert "X-Frame-Options" not in response.headers
    assert "frame-ancestors *" in response.headers["Content-Security-Policy"]


def test_embed_page_stays_denied_when_flag_unset_even_if_file_requested(anon_client, monkeypatch):
    # /embed.html liefert zwar 404, aber die Sicherheits-Header-Middleware
    # greift trotzdem VOR der Route - stellt sicher, dass ein versehentlich
    # falsch konfigurierter Zustand nie "halb offen" ist.
    monkeypatch.delenv("EMBED_ENABLED", raising=False)
    response = anon_client.get("/embed.html")
    assert response.headers["X-Frame-Options"] == "DENY"
    assert "frame-ancestors 'none'" in response.headers["Content-Security-Policy"]


def test_other_pages_stay_denied_even_when_embed_enabled(client, monkeypatch):
    monkeypatch.setenv("EMBED_ENABLED", "true")
    response = client.get("/")
    assert response.headers["X-Frame-Options"] == "DENY"
    assert "frame-ancestors 'none'" in response.headers["Content-Security-Policy"]


def _embed_script_paths() -> set[str]:
    """Alle JS-Pfade, die /embed.html lädt - direkt per <script src> und
    transitiv über statische `import ... from '/x.js'` und dynamisches
    `import('/x.js')`."""
    static_dir = Path(main_module.STATIC_DIR)
    html = (static_dir / "embed.html").read_text(encoding="utf-8")
    found: set[str] = set()
    todo = re.findall(r'<script[^>]*\ssrc="(/[^"?]+\.js)"', html)
    while todo:
        path = todo.pop()
        if path in found:
            continue
        found.add(path)
        source = (static_dir / path.lstrip("/")).read_text(encoding="utf-8")
        todo += re.findall(r"""from\s+['"](/[^'"?]+\.js)(?:\?[^'"]*)?['"]""", source)
        todo += re.findall(r"""import\(\s*['"](/[^'"?]+\.js)(?:\?[^'"]*)?['"]\s*\)""", source)
    return found


def test_embed_script_imports_reachable(anon_client, monkeypatch):
    # Regression (Idee 313ad93d): die Pfade werden aus den Imports von
    # question.js abgeleitet, nicht von Hand gepflegt.
    monkeypatch.setenv("EMBED_ENABLED", "true")

    paths = _embed_script_paths()
    assert {"/question.js", "/source-lang.js", "/answer-feedback.js", "/source-edit.js"} <= paths

    for path in sorted(paths):
        response = anon_client.get(path)
        assert response.status_code == 200, path

    favicon_response = anon_client.get("/icons/favicon.png")
    assert favicon_response.status_code == 200
    assert favicon_response.headers["content-type"].startswith("image/")


def test_get_turnstile_config_returns_configured_site_key(client, monkeypatch):
    monkeypatch.setattr(main_module, "TURNSTILE_SITE_KEY", "1x00000000000000000000AA")

    response = client.get("/api/turnstile-config")

    assert response.status_code == 200
    assert response.json() == {"site_key": "1x00000000000000000000AA"}


def test_get_turnstile_config_returns_empty_string_when_unset(client, monkeypatch):
    monkeypatch.setattr(main_module, "TURNSTILE_SITE_KEY", "")

    response = client.get("/api/turnstile-config")

    assert response.status_code == 200
    assert response.json() == {"site_key": ""}


def test_check_source_url_returns_404_for_unknown_source(client):
    response = client.get("/api/sources/does-not-exist/check-url")
    assert response.status_code == 404


def test_add_source_generates_summary_in_background_and_registers_terms(client, monkeypatch):
    monkeypatch.setattr(
        summarization,
        "generate_bilingual_summary",
        lambda text, *_known_terms: {
            "de": {
                "summary": "Eine Zusammenfassung.",
                "key_terms": ["BetaCodex", "Dezentralisierung"],
            },
            "en": {"summary": "", "key_terms": []},
        },
    )

    create_res = client.post("/api/sources", json={"title": "Quelle", "text": "Ein Text."})

    assert create_res.status_code == 200
    data = create_res.json()
    # Die Zusammenfassung wird im Hintergrund generiert, damit die Antwort auf
    # /api/sources nicht auf den KI-Aufruf warten muss (schnellerer Import).
    assert data["summary"] == ""
    assert data["key_terms"] == []

    source_id = data["id"]
    updated = next(s for s in client.get("/api/sources").json() if s["id"] == source_id)
    assert updated["summary"] == "Eine Zusammenfassung."
    assert set(updated["key_terms"]) == {"BetaCodex", "Dezentralisierung"}

    terms_res = client.get("/api/terms").json()
    term_names = {t["term"] for t in terms_res}
    assert term_names == {"BetaCodex", "Dezentralisierung"}


def test_get_term_merge_suggestions_requires_pfleger_role(anon_client):
    response = anon_client.post("/api/terms/merge-suggestions", json={"lang": "de"})
    assert response.status_code == 403


def test_get_term_merge_suggestions_passes_established_language_terms_to_summarization(client, monkeypatch):
    # Nutzerwunsch (2026-09-22): bestehende Schlagworte auf Ähnlichkeiten
    # prüfen lassen (z.B. "hierarchiefreie Organisationen" vs.
    # "hierarchielose Organisation") - die Analyse bekommt ALLE Begriffe der
    # angefragten Sprache (nicht nur bereits "etablierte", siehe
    # terms.list_established_terms - gerade seltene/neue Varianten sind der
    # Fall, den diese Funktion abdecken soll).
    source_id = client.post("/api/sources", json={"title": "Q", "text": "T."}).json()["id"]
    sources = main_module._load_sources()
    sources[source_id]["key_terms_de"] = ["hierarchiefreie Organisationen", "hierarchielose Organisation"]
    sources[source_id]["key_terms_en"] = ["hierarchy-free organizations"]
    main_module._save_sources(sources)
    main_module._register_all_terms(source_id, sources[source_id])

    captured = {}

    def fake_find_groups(term_list, lang):
        captured["term_list"] = term_list
        captured["lang"] = lang
        return [{"canonical": "hierarchiefreie Organisationen", "variants": ["hierarchielose Organisation"]}]

    monkeypatch.setattr(summarization, "find_similar_term_groups", fake_find_groups)

    response = client.post("/api/terms/merge-suggestions", json={"lang": "de"})

    # Nutzerwunsch (2026-09-23): die Antwort ist jetzt ein NDJSON-Stream
    # (Häppchen-weise, siehe _term_merge_suggestions_stream) statt einer
    # einzelnen JSON-Liste, damit erste Treffer nicht erst nach dem
    # kompletten Durchlauf über alle Begriffe erscheinen.
    assert response.status_code == 200
    events = [json.loads(line) for line in response.text.split("\n") if line.strip()]
    assert events == [
        {
            "type": "group",
            "lang": "de",
            "canonical": "hierarchiefreie Organisationen",
            "variants": ["hierarchielose Organisation"],
        },
        {"type": "done"},
    ]
    assert captured["lang"] == "de"
    assert set(captured["term_list"]) == {"hierarchiefreie Organisationen", "hierarchielose Organisation"}
    assert "hierarchy-free organizations" not in captured["term_list"]


def test_get_term_merge_suggestions_streams_results_batch_by_batch(client, monkeypatch):
    # Nutzerwunsch (2026-09-23): erste Treffer sollen deutlich früher zur
    # Bearbeitung erscheinen, statt auf den kompletten Analyse-Durchlauf zu
    # warten - die Begriffsliste wird dafür in Häppchen aufgeteilt, jedes
    # löst einen eigenen find_similar_term_groups-Aufruf aus.
    monkeypatch.setattr(main_module, "_TERM_MERGE_BATCH_SIZE", 2)
    source_id = client.post("/api/sources", json={"title": "Q", "text": "T."}).json()["id"]
    sources = main_module._load_sources()
    sources[source_id]["key_terms_de"] = ["A1", "A2", "B1", "B2"]
    main_module._save_sources(sources)
    main_module._register_all_terms(source_id, sources[source_id])

    batches = []

    def fake_find_groups(term_list, lang):
        batches.append(list(term_list))
        return [{"canonical": term_list[0], "variants": term_list[1:]}]

    monkeypatch.setattr(summarization, "find_similar_term_groups", fake_find_groups)

    response = client.post("/api/terms/merge-suggestions", json={"lang": "de"})

    assert len(batches) == 2
    assert all(len(b) == 2 for b in batches)
    events = [json.loads(line) for line in response.text.split("\n") if line.strip()]
    assert [e["type"] for e in events] == ["group", "group", "done"]


def test_get_term_merge_suggestions_failed_batch_keeps_other_groups_and_ends_with_error(client, monkeypatch):
    monkeypatch.setattr(main_module, "_TERM_MERGE_BATCH_SIZE", 2)
    source_id = client.post("/api/sources", json={"title": "Q", "text": "T."}).json()["id"]
    sources = main_module._load_sources()
    sources[source_id]["key_terms_de"] = ["A1", "A2", "B1", "B2", "C1", "C2"]
    main_module._save_sources(sources)
    main_module._register_all_terms(source_id, sources[source_id])

    def fake_find_groups(term_list, lang):
        if "B1" in term_list:
            raise summarization.MergeSuggestionsError()
        return [{"canonical": term_list[0], "variants": term_list[1:]}]

    monkeypatch.setattr(summarization, "find_similar_term_groups", fake_find_groups)

    response = client.post("/api/terms/merge-suggestions", json={"lang": "de"})

    events = [json.loads(line) for line in response.text.split("\n") if line.strip()]
    assert [e["type"] for e in events] == ["group", "group", "error"]
    assert [e["canonical"] for e in events[:2]] == ["A1", "C1"]


def test_merge_terms_requires_pfleger_role(anon_client):
    response = anon_client.post(
        "/api/terms/merge", json={"lang": "de", "canonical": "A", "variants": ["B"]}
    )
    assert response.status_code == 403


def test_merge_terms_rejects_missing_canonical_or_variants(client):
    response = client.post("/api/terms/merge", json={"lang": "de", "canonical": "", "variants": ["B"]})
    assert response.status_code == 400

    response = client.post("/api/terms/merge", json={"lang": "de", "canonical": "A", "variants": []})
    assert response.status_code == 400


def test_merge_terms_replaces_variants_across_sources_and_updates_registry(client):
    id_a = client.post("/api/sources", json={"title": "Q1", "text": "T."}).json()["id"]
    id_b = client.post("/api/sources", json={"title": "Q2", "text": "T."}).json()["id"]
    id_c = client.post("/api/sources", json={"title": "Q3", "text": "T."}).json()["id"]
    sources = main_module._load_sources()
    sources[id_a]["key_terms_de"] = ["hierarchiefreie Organisationen"]
    # id_b hat schon BEIDES eingetragen - nach dem Merge darf der kanonische
    # Begriff nicht doppelt in der Liste stehen.
    sources[id_b]["key_terms_de"] = ["hierarchielose Organisation", "hierarchiefreie Organisationen"]
    sources[id_c]["key_terms_de"] = ["Unbeteiligter Begriff"]
    main_module._save_sources(sources)
    for sid in (id_a, id_b, id_c):
        main_module._register_all_terms(sid, sources[sid])

    response = client.post(
        "/api/terms/merge",
        json={
            "lang": "de",
            "canonical": "hierarchiefreie Organisationen",
            "variants": ["hierarchielose Organisation"],
        },
    )

    # id_a hatte den Variantenbegriff nie im Bestand (nur den bereits
    # kanonischen) - bleibt also unangetastet, nur id_b wird tatsächlich
    # geändert.
    assert response.status_code == 200
    assert response.json() == {"affected_sources": 1}

    updated = main_module._load_sources()
    assert updated[id_a]["key_terms_de"] == ["hierarchiefreie Organisationen"]
    assert updated[id_b]["key_terms_de"] == ["hierarchiefreie Organisationen"]
    assert updated[id_c]["key_terms_de"] == ["Unbeteiligter Begriff"]

    term_names = {t["term"]: t for t in client.get("/api/terms").json()}
    assert "hierarchielose Organisation" not in term_names
    assert term_names["hierarchiefreie Organisationen"]["source_count"] == 2


def test_merge_terms_logs_a_revertible_audit_entry_per_affected_source(client):
    # Nutzerwunsch (2026-09-22): "Es gibt für Tags ein Undo, da es ja das
    # Change-Log gibt" - merge_terms muss also, wie jede andere Quellen-
    # Änderung, über audit.log_change protokollieren, damit ein fälschlich
    # zusammengeführtes Begriffspaar über den bestehenden
    # POST /api/audit-log/{id}/revert-Weg pro Quelle rückgängig gemacht
    # werden kann.
    source_id = client.post("/api/sources", json={"title": "Q", "text": "T."}).json()["id"]
    sources = main_module._load_sources()
    sources[source_id]["key_terms_de"] = ["hierarchielose Organisation"]
    main_module._save_sources(sources)
    main_module._register_all_terms(source_id, sources[source_id])

    client.post(
        "/api/terms/merge",
        json={
            "lang": "de",
            "canonical": "hierarchiefreie Organisationen",
            "variants": ["hierarchielose Organisation"],
        },
    )

    entry = next(e for e in audit.list_entries() if e["action"] == "terms_merged")
    assert entry["entity_type"] == "source"
    assert entry["entity_id"] == source_id
    assert entry["revertible"] is True
    assert entry["changes"]["key_terms_de"] == {
        "old": ["hierarchielose Organisation"],
        "new": ["hierarchiefreie Organisationen"],
    }

    revert_res = client.post(f"/api/audit-log/{entry['id']}/revert")
    assert revert_res.status_code == 200
    reverted = main_module._load_sources()[source_id]
    assert reverted["key_terms_de"] == ["hierarchielose Organisation"]
    term_names = {t["term"] for t in client.get("/api/terms").json()}
    assert "hierarchielose Organisation" in term_names
    assert "hierarchiefreie Organisationen" not in term_names


def test_delete_terms_requires_pfleger_role(anon_client):
    response = anon_client.post("/api/terms/delete", json={"lang": "de", "terms": ["A"]})
    assert response.status_code == 403


def test_delete_terms_rejects_empty_terms(client):
    response = client.post("/api/terms/delete", json={"lang": "de", "terms": []})
    assert response.status_code == 400


def test_delete_terms_removes_terms_across_sources_and_updates_registry(client):
    id_a = client.post("/api/sources", json={"title": "Q1", "text": "T."}).json()["id"]
    id_b = client.post("/api/sources", json={"title": "Q2", "text": "T."}).json()["id"]
    sources = main_module._load_sources()
    sources[id_a]["key_terms_de"] = ["Rauschen A", "Echter Begriff"]
    sources[id_b]["key_terms_de"] = ["Unbeteiligter Begriff"]
    main_module._save_sources(sources)
    for sid in (id_a, id_b):
        main_module._register_all_terms(sid, sources[sid])

    response = client.post("/api/terms/delete", json={"lang": "de", "terms": ["Rauschen A"]})

    assert response.status_code == 200
    assert response.json() == {"affected_sources": 1}
    updated = main_module._load_sources()
    assert updated[id_a]["key_terms_de"] == ["Echter Begriff"]
    assert updated[id_b]["key_terms_de"] == ["Unbeteiligter Begriff"]
    term_names = {t["term"] for t in client.get("/api/terms").json()}
    assert "Rauschen A" not in term_names
    assert "Echter Begriff" in term_names


def test_delete_terms_logs_a_revertible_audit_entry(client):
    source_id = client.post("/api/sources", json={"title": "Q", "text": "T."}).json()["id"]
    sources = main_module._load_sources()
    sources[source_id]["key_terms_de"] = ["Rauschen A"]
    main_module._save_sources(sources)
    main_module._register_all_terms(source_id, sources[source_id])

    client.post("/api/terms/delete", json={"lang": "de", "terms": ["Rauschen A"]})

    entry = next(e for e in audit.list_entries() if e["action"] == "terms_deleted")
    assert entry["changes"]["key_terms_de"] == {"old": ["Rauschen A"], "new": []}

    revert_res = client.post(f"/api/audit-log/{entry['id']}/revert")
    assert revert_res.status_code == 200
    reverted = main_module._load_sources()[source_id]
    assert reverted["key_terms_de"] == ["Rauschen A"]


def test_add_source_stays_in_progress_until_summary_generated(client, monkeypatch):
    # Nutzerwunsch (2026-09-22): processing_status durfte bisher schon vor
    # Abschluss von Zusammenfassung/Schlagworten auf None springen - die
    # Fortschrittsanzeige zeigte "fertig", während im Hintergrund noch die
    # KI-Zusammenfassung lief.
    summary_started = threading.Event()
    release_summary = threading.Event()

    def slow_summary(text, *_known_terms):
        summary_started.set()
        release_summary.wait(timeout=5)
        return {
            "de": {"summary": "Fertige Zusammenfassung.", "key_terms": ["X"]},
            "en": {"summary": "Finished summary.", "key_terms": ["X"]},
        }

    monkeypatch.setattr(summarization, "generate_bilingual_summary", slow_summary)

    # Dieser Test prüft GENAU den Zwischenzustand, während die (hier
    # absichtlich per release_summary pausierte) Zusammenfassung noch läuft -
    # das automatische Warten der client-Fixture (siehe dort) auf neu
    # gestartete Hintergrund-Threads würde genau diesen Zwischenzustand
    # verdecken, deshalb hier lokal deaktiviert.
    client.wait_for_background_threads = False
    response = client.post("/api/sources", json={"title": "Quelle", "text": "Ein Text."})
    client.wait_for_background_threads = True
    data = response.json()
    assert data["processing_status"] == "running"

    source_id = data["id"]

    def entry():
        return next(s for s in client.get("/api/sources").json() if s["id"] == source_id)

    wait_until(summary_started.is_set)
    assert entry()["processing_status"] == "running"
    assert source_id in {job["id"] for job in client.get("/api/import-jobs").json()}

    release_summary.set()
    wait_until(lambda: entry()["processing_status"] is None)
    assert entry()["summary"] == "Fertige Zusammenfassung."


def test_generate_summary_with_retries_retries_on_total_failure(monkeypatch):
    """Vorfall (2026-08-03): generate_bilingual_summary() liefert bei einem
    echten Fehlschlag (API-Fehler, Rate-Limit) bewusst ein leeres Ergebnis
    statt eine Exception zu werfen (siehe app/summarization.py) - das muss
    hier als Fehlschlag erkannt und wiederholt werden, nicht als "nichts zu
    sagen" akzeptiert werden."""
    monkeypatch.setattr(main_module, "SUMMARY_RETRY_DELAY_SECONDS", 0)
    calls = []
    empty = {"de": {"summary": "", "key_terms": []}, "en": {"summary": "", "key_terms": []}}
    success = {
        "de": {"summary": "Erfolgreich.", "key_terms": ["X"]},
        "en": {"summary": "Success.", "key_terms": ["X"]},
    }

    def fake_generate(text, *_known_terms):
        calls.append(text)
        return empty if len(calls) < 3 else success

    monkeypatch.setattr(summarization, "generate_bilingual_summary", fake_generate)

    result = main_module._generate_summary_with_retries("Ein Text.")

    assert result == success
    assert len(calls) == 3


def test_generate_summary_with_retries_gives_up_after_max_attempts(monkeypatch):
    monkeypatch.setattr(main_module, "SUMMARY_RETRY_DELAY_SECONDS", 0)
    calls = []
    empty = {"de": {"summary": "", "key_terms": []}, "en": {"summary": "", "key_terms": []}}

    def fake_generate(text, *_known_terms):
        calls.append(text)
        return empty

    monkeypatch.setattr(summarization, "generate_bilingual_summary", fake_generate)

    result = main_module._generate_summary_with_retries("Ein Text.")

    assert result == empty
    assert len(calls) == main_module.SUMMARY_RETRY_ATTEMPTS


def test_backfill_missing_summaries_fills_in_gaps(client, monkeypatch):
    """Nutzerwunsch (2026-08-03): eine Quelle mit Text, aber ohne
    Zusammenfassung (z.B. aus der Zeit vor dem Retry-Fix, oder weil alle
    Retries damals fehlschlugen) soll beim naechsten Sweep automatisch
    nachgezogen werden."""
    create_res = client.post("/api/sources", json={"title": "Quelle", "text": "Ein Text."})
    source_id = create_res.json()["id"]
    sources = main_module._load_sources()
    sources[source_id]["summary_de"] = ""
    sources[source_id]["summary_en"] = ""
    main_module._save_sources(sources)

    monkeypatch.setattr(
        summarization,
        "generate_bilingual_summary",
        lambda text, *_known_terms: {
            "de": {"summary": "Nachgezogen.", "key_terms": ["Y"]},
            "en": {"summary": "Backfilled.", "key_terms": ["Y"]},
        },
    )

    main_module._backfill_missing_summaries_once()

    updated = next(s for s in client.get("/api/sources").json() if s["id"] == source_id)
    assert updated["summary"] == "Nachgezogen."


def test_backfill_missing_summaries_ignores_sources_without_text(client, monkeypatch):
    # z.B. eine noch textlose Audio-/PDF-Quelle, deren Verarbeitung noch
    # aussteht - fuer die gibt es (noch) nichts zu summarisieren.
    create_res = client.post("/api/sources", json={"title": "Quelle", "text": "Text."})
    source_id = create_res.json()["id"]
    sources = main_module._load_sources()
    sources[source_id]["text"] = ""
    sources[source_id]["summary_de"] = ""
    sources[source_id]["summary_en"] = ""
    main_module._save_sources(sources)

    calls = []
    monkeypatch.setattr(
        summarization,
        "generate_bilingual_summary",
        lambda text, *_known_terms: calls.append(text) or {"de": {"summary": "X", "key_terms": []}, "en": {"summary": "X", "key_terms": []}},
    )

    main_module._backfill_missing_summaries_once()

    assert calls == []


def test_backfill_missing_summaries_ignores_deleted_sources(client, monkeypatch):
    create_res = client.post("/api/sources", json={"title": "Quelle", "text": "Text."})
    source_id = create_res.json()["id"]
    sources = main_module._load_sources()
    sources[source_id]["summary_de"] = ""
    sources[source_id]["summary_en"] = ""
    sources[source_id]["deleted_at"] = "2026-08-03T00:00:00+00:00"
    main_module._save_sources(sources)

    calls = []
    monkeypatch.setattr(
        summarization,
        "generate_bilingual_summary",
        lambda text, *_known_terms: calls.append(text) or {"de": {"summary": "X", "key_terms": []}, "en": {"summary": "X", "key_terms": []}},
    )

    main_module._backfill_missing_summaries_once()

    assert calls == []


def test_summary_is_served_in_the_requested_language(client, monkeypatch):
    monkeypatch.setattr(
        summarization,
        "generate_bilingual_summary",
        lambda text, *_known_terms: {
            "de": {"summary": "Deutsche Zusammenfassung.", "key_terms": ["BetaCodex"]},
            "en": {"summary": "English summary.", "key_terms": ["BetaCodex EN"]},
        },
    )
    create_res = client.post("/api/sources", json={"title": "Quelle", "text": "Ein Text."})
    source_id = create_res.json()["id"]

    de_sources = client.get("/api/sources", headers={"X-Lang": "de"}).json()
    en_sources = client.get("/api/sources", headers={"X-Lang": "en"}).json()
    de_entry = next(s for s in de_sources if s["id"] == source_id)
    en_entry = next(s for s in en_sources if s["id"] == source_id)

    assert de_entry["summary"] == "Deutsche Zusammenfassung."
    assert de_entry["key_terms"] == ["BetaCodex"]
    assert en_entry["summary"] == "English summary."
    assert en_entry["key_terms"] == ["BetaCodex EN"]

    term_names = {t["term"] for t in client.get("/api/terms").json()}
    assert term_names == {"BetaCodex", "BetaCodex EN"}


def test_update_source_can_edit_summary_and_key_terms(client, monkeypatch):
    monkeypatch.setattr(
        summarization,
        "generate_bilingual_summary",
        lambda text, *_known_terms: {
            "de": {"summary": "Alte Zusammenfassung.", "key_terms": ["Alt"]},
            "en": {"summary": "", "key_terms": []},
        },
    )
    create_res = client.post("/api/sources", json={"title": "Quelle", "text": "Text."})
    source_id = create_res.json()["id"]

    update_res = client.put(
        f"/api/sources/{source_id}",
        json={
            "title": "Quelle",
            "text": "Text.",
            "summary": "Korrigierte Zusammenfassung.",
            "key_terms": ["Neu"],
        },
    )

    assert update_res.status_code == 200
    assert update_res.json()["summary"] == "Korrigierte Zusammenfassung."
    assert update_res.json()["key_terms"] == ["Neu"]

    term_names = {t["term"] for t in client.get("/api/terms").json()}
    assert term_names == {"Neu"}


def test_update_source_without_summary_field_keeps_existing_summary(client, monkeypatch):
    monkeypatch.setattr(
        summarization,
        "generate_bilingual_summary",
        lambda text, *_known_terms: {
            "de": {"summary": "Ursprüngliche Zusammenfassung.", "key_terms": ["Alt"]},
            "en": {"summary": "", "key_terms": []},
        },
    )
    create_res = client.post("/api/sources", json={"title": "Quelle", "text": "Text."})
    source_id = create_res.json()["id"]

    update_res = client.put(
        f"/api/sources/{source_id}",
        json={"title": "Neuer Titel", "text": "Text."},
    )

    assert update_res.json()["summary"] == "Ursprüngliche Zusammenfassung."
    assert update_res.json()["key_terms"] == ["Alt"]


def test_delete_source_removes_terms(client, monkeypatch):
    monkeypatch.setattr(
        summarization,
        "generate_bilingual_summary",
        lambda text, *_known_terms: {
            "de": {"summary": "S.", "key_terms": ["EinzigerBegriff"]},
            "en": {"summary": "", "key_terms": []},
        },
    )
    create_res = client.post("/api/sources", json={"title": "Quelle", "text": "Text."})
    source_id = create_res.json()["id"]

    client.delete(f"/api/sources/{source_id}")

    assert client.get("/api/terms").json() == []


def test_listen_url_persists_and_appears_in_ask_citation(client, monkeypatch):
    captured = {}

    def fake_answer(question, chunks, lang="de", author_bios=None, history=None, **kwargs):
        captured["lang"] = lang
        return iter(["Testantwort [1]."])

    monkeypatch.setattr(llm, "stream_answer_question", fake_answer)

    create_res = client.post(
        "/api/sources",
        json={
            "title": "Podcast-Folge",
            "url": "https://cdn.example.org/episode.mp3",
            "listen_url": "https://podcasts.example.org/episode-1",
            "text": "Inhalt der Folge.",
        },
    )
    assert create_res.json()["listen_url"] == "https://podcasts.example.org/episode-1"

    response = client.post("/api/ask", json={"question": "Worum geht es?"})
    assert response.status_code == 200
    source = ask_result(response)["sources"][0]
    assert source["listen_url"] == "https://podcasts.example.org/episode-1"
    assert source["url"] == "https://cdn.example.org/episode.mp3"


def test_add_source_with_audio_url_stores_audio_file(client, monkeypatch, tmp_path):
    monkeypatch.setattr(extraction, "looks_like_audio", lambda url: True)
    monkeypatch.setattr(extraction, "looks_like_pdf", lambda url: False)
    monkeypatch.setattr(extraction, "download_audio_bytes", lambda url: b"ID3-fake-audio-data")

    create_res = client.post(
        "/api/sources",
        json={
            "title": "Podcast-Folge",
            "url": "https://cdn.example.org/episode.mp3",
            "text": "Inhalt der Folge.",
        },
    )
    source_id = create_res.json()["id"]

    stored = list((main_module.AUDIO_DIR).glob(f"{source_id}.*"))
    assert len(stored) == 1
    assert stored[0].read_bytes() == b"ID3-fake-audio-data"


def test_source_with_audio_file_reports_has_audio_true(client, monkeypatch):
    monkeypatch.setattr(extraction, "looks_like_audio", lambda url: True)
    monkeypatch.setattr(extraction, "looks_like_pdf", lambda url: False)
    monkeypatch.setattr(extraction, "download_audio_bytes", lambda url: b"ID3-fake-audio-data")

    create_res = client.post(
        "/api/sources",
        json={
            "title": "Podcast-Folge",
            "url": "https://cdn.example.org/episode.mp3",
            "text": "Inhalt der Folge.",
        },
    )
    source_id = create_res.json()["id"]

    sources = client.get("/api/sources").json()
    entry = next(s for s in sources if s["id"] == source_id)
    assert entry["has_audio"] is True


def test_source_without_audio_reports_has_audio_false(client):
    create_res = client.post("/api/sources", json={"title": "Quelle", "text": "Text."})
    source_id = create_res.json()["id"]

    sources = client.get("/api/sources").json()
    entry = next(s for s in sources if s["id"] == source_id)
    assert entry["has_audio"] is False


def test_delete_source_keeps_audio_file_for_later_restore(client, monkeypatch):
    # Backlog #45/#99: weiches Löschen - eine angehängte Audiodatei bleibt
    # auf der Platte liegen, damit ein späteres Rückgängig-machen über das
    # Änderungs-Log die Quelle inklusive Datei wiederherstellen kann.
    monkeypatch.setattr(extraction, "looks_like_audio", lambda url: True)
    monkeypatch.setattr(extraction, "looks_like_pdf", lambda url: False)
    monkeypatch.setattr(extraction, "download_audio_bytes", lambda url: b"ID3-fake-audio-data")

    create_res = client.post(
        "/api/sources",
        json={
            "title": "Podcast-Folge",
            "url": "https://cdn.example.org/episode.mp3",
            "text": "Inhalt der Folge.",
        },
    )
    source_id = create_res.json()["id"]
    assert list(main_module.AUDIO_DIR.glob(f"{source_id}.*"))

    client.delete(f"/api/sources/{source_id}")

    assert list(main_module.AUDIO_DIR.glob(f"{source_id}.*"))


def test_security_headers_include_csp(client):
    response = client.get("/api/version")

    assert "Content-Security-Policy" in response.headers
    assert "default-src 'self'" in response.headers["Content-Security-Policy"]
    assert response.headers["X-Content-Type-Options"] == "nosniff"


def test_unknown_static_path_returns_branded_404_page(client):
    response = client.get("/this-page-does-not-exist")

    assert response.status_code == 404
    assert "text/html" in response.headers["content-type"]
    assert 'data-i18n="error404.heading"' in response.text


def test_api_404_still_returns_json(client):
    response = client.get("/api/this-route-does-not-exist")

    assert response.status_code == 404
    assert response.headers["content-type"].startswith("application/json")


# Backlog #45/#99: weiches Löschen + Änderungs-Log mit Rückgängig-Funktion.


def test_delete_source_soft_deletes_keeps_raw_record(client):
    create_res = client.post("/api/sources", json={"title": "Löschmich", "text": "Text zum Löschen."})
    source_id = create_res.json()["id"]

    client.delete(f"/api/sources/{source_id}")

    raw = json.loads(main_module.SOURCES_FILE.read_text())
    assert raw[source_id]["deleted_at"] is not None
    assert raw[source_id]["text"] == "Text zum Löschen."


def test_deleted_source_excluded_from_ask(client):
    create_res = client.post("/api/sources", json={"title": "Quelle", "text": "Text zum Fragen."})
    source_id = create_res.json()["id"]
    client.delete(f"/api/sources/{source_id}")

    response = client.post("/api/ask", json={"question": "Frage?"})

    assert response.status_code == 400


def test_update_source_logs_only_changed_fields(client):
    create_res = client.post("/api/sources", json={"title": "Alt", "text": "Text.", "date": "2020-01-01"})
    source_id = create_res.json()["id"]

    client.put(f"/api/sources/{source_id}", json={"title": "Neu", "text": "Text.", "date": "2020-01-01"})

    entries = client.get("/api/audit-log").json()
    entry = next(e for e in entries if e["action"] == "source_updated")
    assert entry["changes"] == {"title": {"old": "Alt", "new": "Neu"}}
    assert entry["revertible"] is True
    assert entry["entity_type"] == "source"
    assert entry["entity_id"] == source_id


def test_update_source_with_no_actual_changes_does_not_log(client):
    create_res = client.post("/api/sources", json={"title": "Gleich", "text": "Text."})
    source_id = create_res.json()["id"]
    before_count = len(client.get("/api/audit-log").json())

    client.put(f"/api/sources/{source_id}", json={"title": "Gleich", "text": "Text."})

    assert len(client.get("/api/audit-log").json()) == before_count


def test_delete_source_logs_deleted_at_change(client):
    create_res = client.post("/api/sources", json={"title": "Löschmich", "text": "Text."})
    source_id = create_res.json()["id"]

    client.delete(f"/api/sources/{source_id}")

    entries = client.get("/api/audit-log").json()
    entry = next(e for e in entries if e["action"] == "source_deleted")
    assert entry["changes"]["deleted_at"]["old"] is None
    assert entry["changes"]["deleted_at"]["new"] is not None
    assert entry["revertible"] is True


def test_audit_log_includes_actor_name(client):
    users.set_name(PFLEGER, "Lena Pflegerin")

    client.post("/api/sources", json={"title": "Quelle", "text": "Text."})

    entries = client.get("/api/audit-log").json()
    assert entries[0]["actor_name"] == "Lena Pflegerin"


def test_revert_field_change_restores_old_value(client):
    create_res = client.post("/api/sources", json={"title": "Alt", "text": "Text."})
    source_id = create_res.json()["id"]
    client.put(f"/api/sources/{source_id}", json={"title": "Neu", "text": "Text."})
    entry = next(e for e in client.get("/api/audit-log").json() if e["action"] == "source_updated")

    response = client.post(f"/api/audit-log/{entry['id']}/revert")

    assert response.status_code == 200
    source = next(s for s in client.get("/api/sources").json() if s["id"] == source_id)
    assert source["title"] == "Alt"


def test_revert_text_change_rebuilds_chunks(client):
    create_res = client.post("/api/sources", json={"title": "Quelle", "text": "Einzigartiger Fakt Zyxwvu."})
    source_id = create_res.json()["id"]
    client.put(f"/api/sources/{source_id}", json={"title": "Quelle", "text": "Komplett anderer Inhalt."})
    entry = next(e for e in client.get("/api/audit-log").json() if e["action"] == "source_updated")

    response = client.post(f"/api/audit-log/{entry['id']}/revert")
    assert response.status_code == 200

    source = next(s for s in client.get("/api/sources").json() if s["id"] == source_id)
    assert source["text"] == "Einzigartiger Fakt Zyxwvu."

    ask_response = client.post("/api/ask", json={"question": "Frage?"})
    assert ask_result(ask_response)["sources"][0]["text"] == "Einzigartiger Fakt Zyxwvu."


def test_revert_deletion_restores_source_and_file(client, monkeypatch):
    monkeypatch.setattr(extraction, "looks_like_audio", lambda url: True)
    monkeypatch.setattr(extraction, "looks_like_pdf", lambda url: False)
    monkeypatch.setattr(extraction, "download_audio_bytes", lambda url: b"ID3-fake-audio-data")
    create_res = client.post(
        "/api/sources",
        json={"title": "Podcast", "url": "https://cdn.example.org/ep.mp3", "text": "Inhalt der Folge."},
    )
    source_id = create_res.json()["id"]
    client.delete(f"/api/sources/{source_id}")
    assert all(s["id"] != source_id for s in client.get("/api/sources").json())
    entry = next(e for e in client.get("/api/audit-log").json() if e["action"] == "source_deleted")

    response = client.post(f"/api/audit-log/{entry['id']}/revert")

    assert response.status_code == 200
    assert any(s["id"] == source_id for s in client.get("/api/sources").json())
    assert client.get(f"/api/sources/{source_id}/audio").status_code == 200


def test_revert_author_rename(client):
    client.post("/api/sources", json={"title": "Quelle", "authors": ["Jane Doe"], "text": "Text."})
    client.post("/api/authors/Jane Doe/rename", json={"new_name": "Jane Smith"})
    entry = next(e for e in client.get("/api/audit-log").json() if e["action"] == "author_renamed")

    response = client.post(f"/api/audit-log/{entry['id']}/revert")

    assert response.status_code == 200
    author_names = {a["name"] for a in client.get("/api/authors").json()}
    assert "Jane Doe" in author_names
    assert "Jane Smith" not in author_names


def test_revert_author_profile_change(client):
    client.post("/api/sources", json={"title": "Quelle", "authors": ["Jane Doe"], "text": "Text."})
    client.put("/api/authors/Jane Doe", json={"website": "https://alt.example.org"})
    client.put("/api/authors/Jane Doe", json={"website": "https://neu.example.org"})
    entry = next(
        e
        for e in client.get("/api/audit-log").json()
        if e["action"] == "author_profile_updated" and "website" in (e["changes"] or {})
    )

    response = client.post(f"/api/audit-log/{entry['id']}/revert")

    assert response.status_code == 200
    author = next(a for a in client.get("/api/authors").json() if a["name"] == "Jane Doe")
    assert author["website"] == "https://alt.example.org"


def test_revert_already_reverted_entry_returns_409(client):
    create_res = client.post("/api/sources", json={"title": "Alt", "text": "Text."})
    source_id = create_res.json()["id"]
    client.put(f"/api/sources/{source_id}", json={"title": "Neu", "text": "Text."})
    entry = next(e for e in client.get("/api/audit-log").json() if e["action"] == "source_updated")
    client.post(f"/api/audit-log/{entry['id']}/revert")

    response = client.post(f"/api/audit-log/{entry['id']}/revert")

    assert response.status_code == 409


def test_revert_unknown_entry_returns_404(client):
    response = client.post("/api/audit-log/does-not-exist/revert")

    assert response.status_code == 404


def test_revert_non_revertible_entry_returns_400(client):
    client.post("/api/sources", json={"title": "Neu", "text": "Text."})
    entry = next(e for e in client.get("/api/audit-log").json() if e["action"] == "source_created")

    response = client.post(f"/api/audit-log/{entry['id']}/revert")

    assert response.status_code == 400


def test_revert_requires_pfleger_role(client, anon_client):
    create_res = client.post("/api/sources", json={"title": "Alt", "text": "Text."})
    source_id = create_res.json()["id"]
    client.put(f"/api/sources/{source_id}", json={"title": "Neu", "text": "Text."})
    entry = next(e for e in client.get("/api/audit-log").json() if e["action"] == "source_updated")

    response = anon_client.post(f"/api/audit-log/{entry['id']}/revert")

    assert response.status_code == 403


def test_audit_log_requires_pfleger_role(anon_client):
    response = anon_client.get("/api/audit-log")

    assert response.status_code == 403


# Backlog #51: Relevanz-Score (1-10) - Pflegeinformation für spätere
# KI-Gewichtung, nur für Quellen-Pfleger:innen/System-Admins sichtbar.


def test_new_source_defaults_relevance_score_to_five(client):
    create_res = client.post("/api/sources", json={"title": "Quelle", "text": "Text."})

    assert create_res.json()["relevance_score"] == 5


def test_relevance_score_hidden_for_anonymous_users(client, anon_client):
    create_res = client.post("/api/sources", json={"title": "Quelle", "text": "Text."})
    source_id = create_res.json()["id"]

    sources = anon_client.get("/api/sources").json()
    source = next(s for s in sources if s["id"] == source_id)

    assert source["relevance_score"] is None


def test_relevance_score_visible_for_pfleger(client):
    create_res = client.post("/api/sources", json={"title": "Quelle", "text": "Text."})
    source_id = create_res.json()["id"]

    sources = client.get("/api/sources").json()
    source = next(s for s in sources if s["id"] == source_id)

    assert source["relevance_score"] == 5


def test_update_source_sets_relevance_score_and_logs_change(client):
    create_res = client.post("/api/sources", json={"title": "Quelle", "text": "Text."})
    source_id = create_res.json()["id"]

    update_res = client.put(
        f"/api/sources/{source_id}", json={"title": "Quelle", "text": "Text.", "relevance_score": 9}
    )
    assert update_res.json()["relevance_score"] == 9

    entries = client.get("/api/audit-log").json()
    entry = next(e for e in entries if e["action"] == "source_updated")
    assert entry["changes"]["relevance_score"] == {"old": 5, "new": 9}


def test_revert_relevance_score_change_restores_old_value(client):
    create_res = client.post("/api/sources", json={"title": "Quelle", "text": "Text."})
    source_id = create_res.json()["id"]
    client.put(f"/api/sources/{source_id}", json={"title": "Quelle", "text": "Text.", "relevance_score": 9})
    entry = next(e for e in client.get("/api/audit-log").json() if e["action"] == "source_updated")

    response = client.post(f"/api/audit-log/{entry['id']}/revert")

    assert response.status_code == 200
    source = next(s for s in client.get("/api/sources").json() if s["id"] == source_id)
    assert source["relevance_score"] == 5


def test_legacy_source_without_relevance_score_defaults_to_five(client):
    create_res = client.post("/api/sources", json={"title": "Quelle", "text": "Text."})
    source_id = create_res.json()["id"]

    raw = json.loads(main_module.SOURCES_FILE.read_text())
    del raw[source_id]["relevance_score"]
    main_module.SOURCES_FILE.write_text(json.dumps(raw))

    sources = client.get("/api/sources").json()
    source = next(s for s in sources if s["id"] == source_id)
    assert source["relevance_score"] == 5


# Backlog (2026-08-02): wöchentliche Link-Prüfung + Warn-Badge am
# "Quellen"-Menüpunkt statt Live-Prüfung beim Öffnen der Übersicht.


def test_broken_links_count_is_zero_when_no_source_has_a_url(client):
    client.post("/api/sources", json={"title": "Ohne URL", "text": "Text."})

    response = client.get("/api/sources/broken-links-count")

    assert response.status_code == 200
    assert response.json() == {"count": 0}


def test_broken_links_count_reflects_persisted_url_reachable_field(client):
    create_res = client.post(
        "/api/sources", json={"title": "Mit URL", "url": "https://example.org", "text": "Text."}
    )
    source_id = create_res.json()["id"]
    raw = json.loads(main_module.SOURCES_FILE.read_text())
    raw[source_id]["url_reachable"] = False
    main_module.SOURCES_FILE.write_text(json.dumps(raw))

    response = client.get("/api/sources/broken-links-count")

    assert response.json() == {"count": 1}


# Nutzerwunsch (2026-09-25): Einzelabruf fürs Bearbeiten-Formular in der
# Konversation - inkl. Volltext, nur für Quellen-Pfleger:innen.
def test_get_single_source_returns_full_text(client):
    source_id = client.post("/api/sources", json={"title": "Einzeln", "text": "Volltext."}).json()["id"]

    response = client.get(f"/api/sources/{source_id}")

    assert response.status_code == 200
    assert response.json()["title"] == "Einzeln"
    assert response.json()["text"] == "Volltext."


def test_get_single_source_404_for_unknown_or_deleted(client):
    source_id = client.post("/api/sources", json={"title": "Weg", "text": "Text."}).json()["id"]
    client.delete(f"/api/sources/{source_id}")

    assert client.get(f"/api/sources/{source_id}").status_code == 404
    assert client.get("/api/sources/gibt-es-nicht").status_code == 404


def test_get_single_source_is_public_but_hides_restricted_text(client, anon_client):
    """Lese-Dialog (2026-09-25): öffentlich, aber Gäste bekommen nie Volltext
    (Idee 669405f0); geschützte Volltexte nur für Quellen-Pfleger:innen."""
    open_id = client.post("/api/sources", json={"title": "Offen", "text": "Offener Text."}).json()["id"]
    restricted_id = client.post(
        "/api/sources", json={"title": "Geschützt", "text": "Geheimer Text.", "restricted": True}
    ).json()["id"]

    assert anon_client.get(f"/api/sources/{open_id}").json()["text"] == ""
    assert client.get(f"/api/sources/{open_id}").json()["text"] == "Offener Text."
    anon_restricted = anon_client.get(f"/api/sources/{restricted_id}").json()
    assert anon_restricted["title"] == "Geschützt"
    assert anon_restricted["text"] == ""
    assert client.get(f"/api/sources/{restricted_id}").json()["text"] == "Geheimer Text."


def test_broken_links_count_route_not_shadowed_by_single_source_route(client):
    assert client.get("/api/sources/broken-links-count").json() == {"count": 0}


def test_broken_links_count_ignores_deleted_sources(client):
    create_res = client.post(
        "/api/sources", json={"title": "Mit URL", "url": "https://example.org", "text": "Text."}
    )
    source_id = create_res.json()["id"]
    raw = json.loads(main_module.SOURCES_FILE.read_text())
    raw[source_id]["url_reachable"] = False
    main_module.SOURCES_FILE.write_text(json.dumps(raw))
    client.delete(f"/api/sources/{source_id}")

    response = client.get("/api/sources/broken-links-count")

    assert response.json() == {"count": 0}


def test_broken_links_count_requires_pfleger_role(anon_client):
    response = anon_client.get("/api/sources/broken-links-count")
    assert response.status_code == 403


# Backlog: LLM/Internet-Fallback bei dünner Quellenlage - CRUD für die
# freigegebenen externen Domains/Pfade (app/web_allowlist.py) sowie die
# automatische Ergänzung von /api/ask bei dünner kuratierter Trefferlage.


def test_add_web_allowlist_entry_creates_reviewed_entry(client):
    response = client.post(
        "/api/web-allowlist",
        json={
            "url_prefix": "https://beispiel.org/blog",
            "label": "Beispiel-Blog",
            "reason": "BetaCodex-nahe Redaktion.",
            "max_pages": 30,
        },
    )

    assert response.status_code == 201
    data = response.json()
    assert data["url_prefix"] == "https://beispiel.org/blog"
    assert data["label"] == "Beispiel-Blog"
    assert data["reason"] == "BetaCodex-nahe Redaktion."
    assert data["max_pages"] == 30
    assert data["added_by"] == PFLEGER
    assert data["reviewed_at"] == data["added_at"]
    assert data["page_count"] == 0
    assert data["needs_review"] is False


def test_add_web_allowlist_entry_triggers_immediate_background_crawl(client, monkeypatch):
    calls = []
    done = threading.Event()

    def fake_run_web_crawl_subprocess(entry_id, url_prefix, max_pages):
        calls.append((entry_id, url_prefix, max_pages))
        done.set()
        return 0

    monkeypatch.setattr(main_module, "_run_web_crawl_subprocess", fake_run_web_crawl_subprocess)

    response = client.post(
        "/api/web-allowlist",
        json={
            "url_prefix": "https://beispiel.org/blog",
            "label": "Beispiel-Blog",
            "reason": "BetaCodex-nahe Redaktion.",
            "max_pages": 30,
        },
    )
    entry_id = response.json()["id"]

    assert done.wait(timeout=5), "Sofort-Crawl wurde nicht im Hintergrund ausgelöst"
    assert calls == [(entry_id, "https://beispiel.org/blog", 30)]


def test_add_web_allowlist_entry_rejects_invalid_url(client):
    response = client.post(
        "/api/web-allowlist", json={"url_prefix": "not-a-url", "label": "", "reason": "Grund"}
    )
    assert response.status_code == 400


@pytest.mark.parametrize("ip", ["127.0.0.1", "169.254.169.254", "10.0.0.5"])
def test_add_web_allowlist_entry_rejects_internal_address(client, monkeypatch, ip):
    # Idee 3b23b0e1 (S1): Sitemap-Abruf hat kein eigenes Pinning, daher Vorprüfung.
    monkeypatch.setattr(
        extraction, "_getaddrinfo", lambda *a, **k: [(2, 1, 6, "", (ip, 0))]
    )
    response = client.post(
        "/api/web-allowlist",
        json={"url_prefix": "https://intern.example.org/blog", "label": "", "reason": "Grund"},
    )
    assert response.status_code == 400
    assert client.get("/api/web-allowlist").json() == []


def test_add_web_allowlist_entry_requires_reason(client):
    response = client.post(
        "/api/web-allowlist",
        json={"url_prefix": "https://beispiel.org", "label": "", "reason": "   "},
    )
    assert response.status_code == 400


def test_add_web_allowlist_entry_defaults_label_to_url_prefix_when_blank(client):
    response = client.post(
        "/api/web-allowlist",
        json={"url_prefix": "https://beispiel.org", "label": "  ", "reason": "Grund"},
    )
    assert response.json()["label"] == "https://beispiel.org"


def test_web_allowlist_list_requires_pfleger_role(anon_client):
    response = anon_client.get("/api/web-allowlist")
    assert response.status_code == 403


def test_web_allowlist_add_requires_pfleger_role(anon_client):
    response = anon_client.post(
        "/api/web-allowlist",
        json={"url_prefix": "https://beispiel.org", "label": "", "reason": "Grund"},
    )
    assert response.status_code == 403


def test_list_web_allowlist_entries_flags_stale_review_as_needing_review(client):
    web_allowlist.add_entry(
        url_prefix="https://beispiel.org",
        label="Beispiel",
        reason="Grund",
        added_by=PFLEGER,
        added_at="2020-01-01T00:00:00+00:00",
    )

    response = client.get("/api/web-allowlist")

    assert response.json()[0]["needs_review"] is True


def test_list_web_allowlist_entries_recent_review_does_not_need_review(client):
    client.post(
        "/api/web-allowlist",
        json={"url_prefix": "https://beispiel.org", "label": "", "reason": "Grund"},
    )

    response = client.get("/api/web-allowlist")

    assert response.json()[0]["needs_review"] is False


def test_list_web_allowlist_entries_reports_indexed_page_count(client):
    create_res = client.post(
        "/api/web-allowlist",
        json={"url_prefix": "https://beispiel.org", "label": "", "reason": "Grund"},
    )
    entry_id = create_res.json()["id"]
    web_index.upsert_page(
        "page-1",
        allowlist_entry_id=entry_id,
        url="https://beispiel.org/a",
        title="A",
        indexed_at="2026-01-01T00:00:00+00:00",
        chunk_count=3,
    )

    response = client.get("/api/web-allowlist")

    assert response.json()[0]["page_count"] == 1


def test_list_web_allowlist_entries_page_count_excludes_excluded_pages(client):
    # Nutzerwunsch: schließt eine Pfleger:in Seiten aus, soll die angezeigte
    # Seitenzahl entsprechend sinken (40 Seiten, 20 ausgeschlossen -> 20),
    # nicht weiterhin die Gesamtzahl aller je gecrawlten Seiten zeigen.
    create_res = client.post(
        "/api/web-allowlist",
        json={"url_prefix": "https://beispiel.org", "label": "", "reason": "Grund"},
    )
    entry_id = create_res.json()["id"]
    web_index.upsert_page(
        "page-1",
        allowlist_entry_id=entry_id,
        url="https://beispiel.org/a",
        title="A",
        indexed_at="2026-01-01T00:00:00+00:00",
        chunk_count=1,
    )
    web_index.upsert_page(
        "page-2",
        allowlist_entry_id=entry_id,
        url="https://beispiel.org/b",
        title="B",
        indexed_at="2026-01-01T00:00:00+00:00",
        chunk_count=1,
    )
    web_index.set_excluded("page-2", True)

    response = client.get("/api/web-allowlist")

    assert response.json()[0]["page_count"] == 1


def test_mark_web_allowlist_entry_reviewed_updates_reviewed_at(client):
    create_res = client.post(
        "/api/web-allowlist",
        json={"url_prefix": "https://beispiel.org", "label": "", "reason": "Grund"},
    )
    entry_id = create_res.json()["id"]
    raw = json.loads(web_allowlist.WEB_ALLOWLIST_FILE.read_text())
    raw[entry_id]["reviewed_at"] = "2020-01-01T00:00:00+00:00"
    web_allowlist.WEB_ALLOWLIST_FILE.write_text(json.dumps(raw))

    response = client.post(f"/api/web-allowlist/{entry_id}/mark-reviewed")

    assert response.status_code == 200
    assert response.json()["needs_review"] is False
    assert response.json()["reviewed_at"] != "2020-01-01T00:00:00+00:00"


def test_mark_web_allowlist_entry_reviewed_returns_404_for_unknown_id(client):
    response = client.post("/api/web-allowlist/unknown-id/mark-reviewed")
    assert response.status_code == 404


def test_delete_web_allowlist_entry_removes_it_and_its_indexed_pages(client):
    create_res = client.post(
        "/api/web-allowlist",
        json={"url_prefix": "https://beispiel.org", "label": "", "reason": "Grund"},
    )
    entry_id = create_res.json()["id"]
    web_index.upsert_page(
        "page-1",
        allowlist_entry_id=entry_id,
        url="https://beispiel.org/a",
        title="A",
        indexed_at="2026-01-01T00:00:00+00:00",
        chunk_count=1,
    )
    vectorstore.add_web_chunks(
        ["page-1::0"],
        ["Chunk-Text"],
        [[1.0, 0.0]],
        [
            {
                "page_id": "page-1",
                "allowlist_entry_id": entry_id,
                "url": "https://beispiel.org/a",
                "title": "A",
                "position": 0,
            }
        ],
    )

    response = client.delete(f"/api/web-allowlist/{entry_id}")

    assert response.status_code == 204
    assert web_allowlist.list_entries() == {}
    assert web_index.pages_for_entry(entry_id) == {}
    remaining = vectorstore.query_web([1.0, 0.0], top_k=5)
    assert remaining["ids"][0] == []


def test_delete_web_allowlist_entry_returns_404_for_unknown_id(client):
    response = client.delete("/api/web-allowlist/unknown-id")
    assert response.status_code == 404


def _create_web_allowlist_entry_with_page(client, page_id="page-1", excluded=False):
    create_res = client.post(
        "/api/web-allowlist",
        json={"url_prefix": "https://beispiel.org", "label": "", "reason": "Grund"},
    )
    entry_id = create_res.json()["id"]
    web_index.upsert_page(
        page_id,
        allowlist_entry_id=entry_id,
        url="https://beispiel.org/a",
        title="Seite A",
        date="2026-02-01",
        indexed_at="2026-01-01T00:00:00+00:00",
        chunk_count=1,
    )
    if excluded:
        web_index.set_excluded(page_id, True)
    return entry_id


def test_list_web_allowlist_pages_returns_pages_for_entry(client):
    entry_id = _create_web_allowlist_entry_with_page(client)

    response = client.get(f"/api/web-allowlist/{entry_id}/pages")

    assert response.status_code == 200
    pages = response.json()
    assert len(pages) == 1
    assert pages[0]["id"] == "page-1"
    assert pages[0]["title"] == "Seite A"
    assert pages[0]["date"] == "2026-02-01"
    assert pages[0]["excluded"] is False


def test_list_web_allowlist_pages_returns_404_for_unknown_entry(client):
    response = client.get("/api/web-allowlist/unknown-entry/pages")
    assert response.status_code == 404


def test_list_web_allowlist_pages_requires_pfleger_role(anon_client):
    response = anon_client.get("/api/web-allowlist/unknown-entry/pages")
    assert response.status_code == 403


def test_exclude_web_allowlist_page_sets_excluded_and_logs_audit_entry(client):
    entry_id = _create_web_allowlist_entry_with_page(client)

    response = client.post(f"/api/web-allowlist/{entry_id}/pages/page-1/exclude")

    assert response.status_code == 200
    assert response.json()["excluded"] is True
    assert web_index.get_page("page-1")["excluded"] is True
    entry = next(e for e in client.get("/api/audit-log").json() if e["action"] == "web_page_excluded")
    assert entry["target_label"] == "Seite A"


def test_include_web_allowlist_page_clears_excluded_and_logs_audit_entry(client):
    entry_id = _create_web_allowlist_entry_with_page(client, excluded=True)

    response = client.post(f"/api/web-allowlist/{entry_id}/pages/page-1/include")

    assert response.status_code == 200
    assert response.json()["excluded"] is False
    assert web_index.get_page("page-1")["excluded"] is False
    assert any(e["action"] == "web_page_included" for e in client.get("/api/audit-log").json())


def test_exclude_web_allowlist_page_returns_404_for_unknown_page(client):
    entry_id = _create_web_allowlist_entry_with_page(client)
    response = client.post(f"/api/web-allowlist/{entry_id}/pages/unknown-page/exclude")
    assert response.status_code == 404


def test_exclude_web_allowlist_page_returns_404_when_page_belongs_to_other_entry(client):
    entry_id = _create_web_allowlist_entry_with_page(client)
    other_entry_id = client.post(
        "/api/web-allowlist",
        json={"url_prefix": "https://andere.org", "label": "", "reason": "Grund"},
    ).json()["id"]

    response = client.post(f"/api/web-allowlist/{other_entry_id}/pages/page-1/exclude")

    assert response.status_code == 404
    assert web_index.get_page("page-1")["excluded"] is False


def test_add_web_allowlist_entry_defaults_selection_mode_to_negativ(client):
    response = client.post(
        "/api/web-allowlist",
        json={"url_prefix": "https://beispiel.org", "label": "", "reason": "Grund"},
    )
    assert response.json()["selection_mode"] == "negativ"


def _create_web_allowlist_entry_with_candidate(client, candidate_score=0.5):
    create_res = client.post(
        "/api/web-allowlist",
        json={"url_prefix": "https://beispiel.org", "label": "", "reason": "Grund"},
    )
    entry_id = create_res.json()["id"]
    web_candidates.upsert_candidates(
        entry_id,
        [
            {
                "url": "https://beispiel.org/kandidat",
                "title": "Kandidaten-Seite",
                "snippet": "Ein kurzer Textausschnitt.",
                "relevance_score": candidate_score,
            }
        ],
    )
    candidate_id = next(iter(web_candidates.candidates_for_entry(entry_id)))
    return entry_id, candidate_id


def test_list_web_allowlist_candidates_returns_sorted_by_relevance_desc(client):
    entry_id, _ = _create_web_allowlist_entry_with_candidate(client, candidate_score=0.3)
    web_candidates.upsert_candidates(
        entry_id,
        [
            {
                "url": "https://beispiel.org/besser",
                "title": "Besserer Kandidat",
                "snippet": "Text.",
                "relevance_score": 0.9,
            }
        ],
    )

    response = client.get(f"/api/web-allowlist/{entry_id}/candidates")

    assert response.status_code == 200
    titles = [c["title"] for c in response.json()]
    assert titles == ["Besserer Kandidat", "Kandidaten-Seite"]


def test_list_web_allowlist_candidates_returns_404_for_unknown_entry(client):
    response = client.get("/api/web-allowlist/unknown-entry/candidates")
    assert response.status_code == 404


def test_list_web_allowlist_candidates_requires_pfleger_role(anon_client):
    response = anon_client.get("/api/web-allowlist/unknown-entry/candidates")
    assert response.status_code == 403


def test_approve_web_allowlist_candidate_indexes_page_and_logs_audit_entry(client, monkeypatch):
    entry_id, candidate_id = _create_web_allowlist_entry_with_candidate(client)
    monkeypatch.setattr(
        web_crawler, "index_approved_candidate", lambda entry_id, url: web_index.upsert_page(
            "approved-page",
            allowlist_entry_id=entry_id,
            url=url,
            title="Kandidaten-Seite",
            indexed_at="2026-01-01T00:00:00+00:00",
            chunk_count=1,
        ) or True,
    )

    response = client.post(f"/api/web-allowlist/{entry_id}/candidates/{candidate_id}/approve")

    assert response.status_code == 200
    assert response.json()["url"] == "https://beispiel.org/kandidat"
    assert web_candidates.get_candidate(candidate_id) is None
    entry = next(e for e in client.get("/api/audit-log").json() if e["action"] == "web_candidate_approved")
    assert entry["target_label"] == "Kandidaten-Seite"


def test_approve_web_allowlist_candidate_returns_502_on_indexing_failure(client, monkeypatch):
    entry_id, candidate_id = _create_web_allowlist_entry_with_candidate(client)
    monkeypatch.setattr(web_crawler, "index_approved_candidate", lambda entry_id, url: False)

    response = client.post(f"/api/web-allowlist/{entry_id}/candidates/{candidate_id}/approve")

    assert response.status_code == 502
    assert web_candidates.get_candidate(candidate_id) is not None


def test_approve_web_allowlist_candidate_returns_404_for_unknown_candidate(client):
    entry_id, _ = _create_web_allowlist_entry_with_candidate(client)
    response = client.post(f"/api/web-allowlist/{entry_id}/candidates/unknown-id/approve")
    assert response.status_code == 404


def test_approve_web_allowlist_candidate_returns_404_when_candidate_belongs_to_other_entry(client):
    entry_id, candidate_id = _create_web_allowlist_entry_with_candidate(client)
    other_entry_id = client.post(
        "/api/web-allowlist",
        json={"url_prefix": "https://andere.org", "label": "", "reason": "Grund"},
    ).json()["id"]

    response = client.post(f"/api/web-allowlist/{other_entry_id}/candidates/{candidate_id}/approve")

    assert response.status_code == 404


def test_reject_web_allowlist_candidate_marks_rejected_and_logs_audit_entry(client):
    entry_id, candidate_id = _create_web_allowlist_entry_with_candidate(client)

    response = client.post(f"/api/web-allowlist/{entry_id}/candidates/{candidate_id}/reject")

    assert response.status_code == 200
    assert response.json()["status"] == "rejected"
    assert web_candidates.candidates_for_entry(entry_id) == {}
    assert any(e["action"] == "web_candidate_rejected" for e in client.get("/api/audit-log").json())


def test_reject_web_allowlist_candidate_returns_404_for_unknown_candidate(client):
    entry_id, _ = _create_web_allowlist_entry_with_candidate(client)
    response = client.post(f"/api/web-allowlist/{entry_id}/candidates/unknown-id/reject")
    assert response.status_code == 404


def _create_source_suggestion(*, url="https://beispiel.org/artikel", author_hint=None):
    suggestion_id = source_suggestions.add_suggestion(
        {
            "url": url,
            "title": "Ein Artikel",
            "reason": "Passt thematisch zur Sammlung.",
            "discovered_via": "author" if author_hint else "topic",
            "author_hint": author_hint,
        },
        "2026-01-01T00:00:00+00:00",
    )
    return suggestion_id


def test_list_source_suggestions_returns_only_pending(client):
    pending_id = _create_source_suggestion(url="https://a.org")
    rejected_id = _create_source_suggestion(url="https://b.org")
    source_suggestions.set_status(rejected_id, "rejected")

    response = client.get("/api/source-suggestions")

    assert response.status_code == 200
    assert [s["id"] for s in response.json()] == [pending_id]


def test_list_source_suggestions_requires_pfleger_role(anon_client):
    response = anon_client.get("/api/source-suggestions")
    assert response.status_code == 403


def test_accept_source_suggestion_only_changes_status_and_weight(client):
    """Nutzerkorrektur: "Annehmen" legt bewusst KEINE Quelle an - das
    Frontend öffnet stattdessen das bestehende URL-Formular. Der Endpunkt
    selbst darf also nur den Status ändern."""
    suggestion_id = _create_source_suggestion(author_hint="Niels Pflaeging")

    response = client.post(f"/api/source-suggestions/{suggestion_id}/accept")

    assert response.status_code == 200
    assert response.json()["status"] == "accepted"
    assert client.get("/api/sources").json() == []
    weights = source_suggestions._load_weights()
    assert weights["authors"]["Niels Pflaeging"] == 1
    assert weights["domains"]["beispiel.org"] == 1
    assert any(e["action"] == "source_suggestion_accepted" for e in client.get("/api/audit-log").json())


def test_accept_source_suggestion_returns_404_for_unknown_id(client):
    response = client.post("/api/source-suggestions/unknown-id/accept")
    assert response.status_code == 404


def test_reject_source_suggestion_marks_rejected_and_lowers_weight(client):
    suggestion_id = _create_source_suggestion(author_hint="Niels Pflaeging")

    response = client.post(f"/api/source-suggestions/{suggestion_id}/reject")

    assert response.status_code == 200
    assert response.json()["status"] == "rejected"
    weights = source_suggestions._load_weights()
    assert weights["authors"]["Niels Pflaeging"] == -1
    assert any(e["action"] == "source_suggestion_rejected" for e in client.get("/api/audit-log").json())


def test_reject_source_suggestion_returns_404_for_unknown_id(client):
    response = client.post("/api/source-suggestions/unknown-id/reject")
    assert response.status_code == 404


def test_undo_accept_source_suggestion_restores_pending_and_weight(client):
    suggestion_id = _create_source_suggestion(author_hint="Niels Pflaeging")
    client.post(f"/api/source-suggestions/{suggestion_id}/accept")
    entry = next(
        e for e in client.get("/api/audit-log").json() if e["action"] == "source_suggestion_accepted"
    )

    response = client.post(f"/api/audit-log/{entry['id']}/revert")

    assert response.status_code == 200
    assert source_suggestions.get_suggestion(suggestion_id)["status"] == "pending"
    assert source_suggestions._load_weights()["authors"]["Niels Pflaeging"] == 0
    # Der Vorschlag taucht dadurch wieder in der Warteschlange auf.
    assert suggestion_id in {s["id"] for s in client.get("/api/source-suggestions").json()}


def test_undo_reject_source_suggestion_restores_pending_and_weight(client):
    suggestion_id = _create_source_suggestion(author_hint="Niels Pflaeging")
    client.post(f"/api/source-suggestions/{suggestion_id}/reject")
    entry = next(
        e for e in client.get("/api/audit-log").json() if e["action"] == "source_suggestion_rejected"
    )

    response = client.post(f"/api/audit-log/{entry['id']}/revert")

    assert response.status_code == 200
    assert source_suggestions.get_suggestion(suggestion_id)["status"] == "pending"
    assert source_suggestions._load_weights()["authors"]["Niels Pflaeging"] == 0


def test_run_source_suggestion_discovery_once_stops_at_queue_target(client, monkeypatch):
    monkeypatch.setattr(main_module, "SOURCE_SUGGESTION_QUEUE_TARGET", 2)
    monkeypatch.setattr(
        source_discovery,
        "discover_by_author",
        lambda author, known, excluded, max_results=5: [
            {"url": "https://a.org", "title": "A", "reason": "R", "discovered_via": "author", "author_hint": author}
        ],
    )
    monkeypatch.setattr(
        source_discovery,
        "discover_by_topic",
        lambda seed, known, excluded, max_results=5: [
            {"url": "https://b.org", "title": "B", "reason": "R", "discovered_via": "topic", "author_hint": None},
            {"url": "https://c.org", "title": "C", "reason": "R", "discovered_via": "topic", "author_hint": None},
        ],
    )

    main_module._run_source_suggestion_discovery_once()

    pending = source_suggestions.list_suggestions(status="pending")
    assert len(pending) == 2


def test_run_source_suggestion_discovery_once_interleaves_prolific_author_with_topic(client, monkeypatch):
    """Nutzerfeedback (2026-08-23): eine Autorin/ein Autor mit sehr vielen
    Veröffentlichungen (z.B. Alfie Kohn) darf mit einer einzigen Anfrage
    nicht die gesamte Warteschlange füllen - erst reihum je einen Kandidaten
    aus jeder Gruppe nehmen, statt eine Gruppe komplett auszuschöpfen."""
    client.post("/api/sources", json={"title": "Q", "text": "Text.", "authors": ["Vielschreiber"]})
    monkeypatch.setattr(main_module, "SOURCE_SUGGESTION_QUEUE_TARGET", 2)
    monkeypatch.setattr(
        source_suggestions, "pick_next_authors", lambda names, n: ["Vielschreiber"]
    )
    monkeypatch.setattr(
        source_discovery,
        "discover_by_author",
        lambda author, known, excluded, max_results=5: [
            {"url": f"https://viel.org/{i}", "title": f"V{i}", "reason": "R", "discovered_via": "author", "author_hint": author}
            for i in range(5)
        ],
    )
    monkeypatch.setattr(
        source_discovery,
        "discover_by_topic",
        lambda seed, known, excluded, max_results=5: [
            {"url": "https://thema.org/1", "title": "T", "reason": "R", "discovered_via": "topic", "author_hint": None}
        ],
    )

    main_module._run_source_suggestion_discovery_once()

    pending = source_suggestions.list_suggestions(status="pending").values()
    discovered_via = sorted(s["discovered_via"] for s in pending)
    # Bei nur 2 freien Plätzen darf nicht beides von "Vielschreiber" kommen -
    # der Themenvorschlag muss dank Durchmischung mit reinrutschen.
    assert discovered_via == ["author", "topic"]


def test_run_source_suggestion_discovery_once_skips_already_known_urls(client, monkeypatch):
    client.post("/api/sources", json={"title": "Q", "text": "Text.", "url": "https://a.org"})
    monkeypatch.setattr(
        source_discovery,
        "discover_by_author",
        lambda author, known, excluded, max_results=5: [],
    )
    monkeypatch.setattr(
        source_discovery,
        "discover_by_topic",
        lambda seed, known, excluded, max_results=5: [
            {"url": "https://a.org", "title": "A", "reason": "R", "discovered_via": "topic", "author_hint": None}
        ],
    )

    main_module._run_source_suggestion_discovery_once()

    assert source_suggestions.list_suggestions(status="pending") == {}


def test_run_source_suggestion_discovery_once_does_nothing_when_queue_already_full(client, monkeypatch):
    monkeypatch.setattr(main_module, "SOURCE_SUGGESTION_QUEUE_TARGET", 1)
    _create_source_suggestion(url="https://existing.org")
    called = {"n": 0}

    def fail_if_called(*args, **kwargs):
        called["n"] += 1
        return []

    monkeypatch.setattr(source_discovery, "discover_by_author", fail_if_called)
    monkeypatch.setattr(source_discovery, "discover_by_topic", fail_if_called)

    main_module._run_source_suggestion_discovery_once()

    assert called["n"] == 0


def test_delete_web_allowlist_entry_removes_its_candidates(client):
    entry_id, candidate_id = _create_web_allowlist_entry_with_candidate(client)

    response = client.delete(f"/api/web-allowlist/{entry_id}")

    assert response.status_code == 204
    assert web_candidates.get_candidate(candidate_id) is None


def test_ask_includes_web_fallback_chunk_alongside_curated_results(client):
    # Nutzerfeedback (2026-08-15): der Web-Fallback wird seither IMMER
    # mitabgefragt (nicht mehr nur bei "dünner" kuratierter Lage) und fließt
    # direkt mit ins Reranking ein - hier passt beides (top_k=5) locker
    # zusammen rein, unabhängig von der genauen Distanz.
    client.post("/api/sources", json={"title": "Kuratierte Quelle", "text": "Kurzer Text zur Organisation."})
    vectorstore.add_web_chunks(
        ["page-1::0"],
        ["Ergänzender Web-Text zur Führung in Organisationen."],
        [[1.0, 0.0]],
        [
            {
                "page_id": "page-1",
                "allowlist_entry_id": "entry-1",
                "url": "https://beispiel.org/blog/artikel",
                "title": "Web-Artikel",
                "position": 0,
            }
        ],
    )

    response = client.post("/api/ask", json={"question": "Wie funktioniert Führung?"})

    result = ask_result(response)
    web_sources = [s for s in result["sources"] if s["is_web_fallback"]]
    assert len(web_sources) == 1
    assert web_sources[0]["title"] == "Web-Artikel"
    assert web_sources[0]["url"] == "https://beispiel.org/blog/artikel"
    assert web_sources[0]["authors"] == []
    # Nutzerwunsch: Quellen-Pfleger:innen sollen eine unpassende Web-
    # Fallback-Quelle direkt aus der Konversationsansicht ausschließen
    # können (siehe question.js: appendExcludeWebPageButton) - dafür muss
    # die zugehörige web_allowlist-Eintrags-ID mitgeliefert werden.
    assert web_sources[0]["allowlist_entry_id"] == "entry-1"
    curated_sources = [s for s in result["sources"] if not s["is_web_fallback"]]
    assert curated_sources[0]["allowlist_entry_id"] is None


def test_ask_omits_excluded_web_fallback_page(client):
    client.post("/api/sources", json={"title": "Kuratierte Quelle", "text": "Kurzer Text zur Organisation."})
    web_index.upsert_page(
        "page-1",
        allowlist_entry_id="entry-1",
        url="https://beispiel.org/blog/artikel",
        title="Web-Artikel",
        indexed_at="2026-01-01T00:00:00+00:00",
        chunk_count=1,
    )
    web_index.set_excluded("page-1", True)
    vectorstore.add_web_chunks(
        ["page-1::0"],
        ["Ergänzender Web-Text zur Führung in Organisationen."],
        [[1.0, 0.0]],
        [
            {
                "page_id": "page-1",
                "allowlist_entry_id": "entry-1",
                "url": "https://beispiel.org/blog/artikel",
                "title": "Web-Artikel",
                "position": 0,
            }
        ],
    )

    response = client.post("/api/ask", json={"question": "Wie funktioniert Führung?"})

    result = ask_result(response)
    assert all(not s["is_web_fallback"] for s in result["sources"])


def test_ask_ranks_out_less_relevant_web_fallback_chunk_when_curated_is_closer(client, monkeypatch):
    """Gegenstück zum nächsten Test: liegt der kuratierte Treffer eindeutig
    näher am Anfrageembedding als der Web-Treffer, gewinnt bei top_k=1 die
    kuratierte Quelle - der Web-Treffer verliert auf Basis echten
    Reranking-Wettbewerbs, nicht mehr über einen pauschalen Schwellwert."""
    embedding_by_text = {
        "Näher am Anfrageembedding, kuratierte Quelle.": [1.0, 0.0],
        "Weiter entfernt, Web-Fallback-Text.": [0.0, 1.0954],
    }
    monkeypatch.setattr(embeddings, "embed_passages", lambda texts: [embedding_by_text[t] for t in texts])
    monkeypatch.setattr(embeddings, "embed_query", lambda text: [0.0, 0.0])

    client.post(
        "/api/sources",
        json={"title": "Kuratierte Quelle", "text": "Näher am Anfrageembedding, kuratierte Quelle."},
    )
    vectorstore.add_web_chunks(
        ["page-1::0"],
        ["Weiter entfernt, Web-Fallback-Text."],
        [[0.0, 1.0954]],
        [
            {
                "page_id": "page-1",
                "allowlist_entry_id": "entry-1",
                "url": "https://beispiel.org",
                "title": "Web",
                "position": 0,
            }
        ],
    )

    response = client.post("/api/ask", json={"question": "Frage?", "top_k": 1})

    result = ask_result(response)
    assert len(result["sources"]) == 1
    assert result["sources"][0]["is_web_fallback"] is False


def test_ask_prefers_more_relevant_web_fallback_chunk_over_curated(client, monkeypatch):
    """Regressionstest für einen real gemeldeten Fall: eine auf der
    freigegebenen Website eindeutig vorhandene, passende Aussage wurde nie
    herangezogen, weil der alte Schwellwert-Trigger bei diesem dicht
    gefüllten Korpus praktisch nie ausgelöst hat. Liegt der Web-Treffer
    NÄHER am Anfrageembedding als der kuratierte, muss er ihn bei knappem
    top_k jetzt verdrängen können."""
    embedding_by_text = {
        "Weiter entfernt, kuratierte Quelle.": [0.0, 1.0954],
        "Näher am Anfrageembedding, Web-Fallback-Text.": [1.0, 0.0],
    }
    monkeypatch.setattr(embeddings, "embed_passages", lambda texts: [embedding_by_text[t] for t in texts])
    monkeypatch.setattr(embeddings, "embed_query", lambda text: [0.0, 0.0])

    client.post(
        "/api/sources",
        json={"title": "Kuratierte Quelle", "text": "Weiter entfernt, kuratierte Quelle."},
    )
    vectorstore.add_web_chunks(
        ["page-1::0"],
        ["Näher am Anfrageembedding, Web-Fallback-Text."],
        [[1.0, 0.0]],
        [
            {
                "page_id": "page-1",
                "allowlist_entry_id": "entry-1",
                "url": "https://beispiel.org/artikel",
                "title": "Passender Web-Artikel",
                "position": 0,
            }
        ],
    )

    response = client.post("/api/ask", json={"question": "Frage?", "top_k": 1})

    result = ask_result(response)
    assert len(result["sources"]) == 1
    assert result["sources"][0]["is_web_fallback"] is True
    assert result["sources"][0]["title"] == "Passender Web-Artikel"


def test_index_web_allowlist_entry_with_status_skips_when_already_running(client, monkeypatch):
    # Nutzerfeedback (real reproduziert): ein Server-Neustart löst sofort
    # einen wöchentlichen Sweep-Durchlauf aus - läuft zufällig zeitgleich
    # noch ein Sofort-Crawl desselben Eintrags, entstanden sonst doppelte
    # Seiten mit unterschiedlichen page_ids (beide Läufe kannten sich
    # gegenseitig nicht).
    entry = web_allowlist.add_entry(
        url_prefix="https://a.org", label="A", reason="R", added_by=PFLEGER, added_at="2026-01-01T00:00:00+00:00"
    )
    web_allowlist.set_indexing_status(entry["id"], "running")
    calls = []
    monkeypatch.setattr(
        main_module, "_run_web_crawl_subprocess", lambda entry_id, url_prefix, max_pages: calls.append(entry_id) or 0
    )

    main_module._index_web_allowlist_entry_with_status(entry["id"], "https://a.org", 50)

    assert calls == []
    assert web_allowlist.get_entry(entry["id"])["indexing_status"] == "running"


def test_run_web_allowlist_crawl_once_indexes_each_entry(client, monkeypatch):
    web_allowlist.add_entry(
        url_prefix="https://a.org",
        label="A",
        reason="R",
        added_by=PFLEGER,
        added_at="2026-01-01T00:00:00+00:00",
    )
    web_allowlist.add_entry(
        url_prefix="https://b.org",
        label="B",
        reason="R",
        added_by=PFLEGER,
        added_at="2026-01-01T00:00:00+00:00",
    )
    calls = []
    monkeypatch.setattr(
        main_module,
        "_run_web_crawl_subprocess",
        lambda entry_id, url_prefix, max_pages: calls.append(url_prefix) or 0,
    )

    main_module._run_web_allowlist_crawl_once()

    assert set(calls) == {"https://a.org", "https://b.org"}


def test_run_web_allowlist_crawl_once_continues_after_one_entry_fails(client, monkeypatch):
    web_allowlist.add_entry(
        url_prefix="https://a.org",
        label="A",
        reason="R",
        added_by=PFLEGER,
        added_at="2026-01-01T00:00:00+00:00",
    )
    web_allowlist.add_entry(
        url_prefix="https://b.org",
        label="B",
        reason="R",
        added_by=PFLEGER,
        added_at="2026-01-01T00:00:00+00:00",
    )
    calls = []

    def fake_run_web_crawl_subprocess(entry_id, url_prefix, max_pages):
        # Nutzerfeedback: der eigentliche Crawl läuft seit dem Unterprozess-
        # Fix in einem separaten Prozess - ein Fehlschlag zeigt sich dort als
        # Exit-Code != 0, nicht mehr als Python-Exception (siehe
        # app/web_crawl_subprocess.py).
        if url_prefix == "https://a.org":
            return 1
        calls.append(url_prefix)
        return 0

    monkeypatch.setattr(main_module, "_run_web_crawl_subprocess", fake_run_web_crawl_subprocess)

    main_module._run_web_allowlist_crawl_once()

    assert calls == ["https://b.org"]


def test_recover_interrupted_web_allowlist_indexing_resets_stale_running_status(client):
    # Realer Vorfall: ein abrupt beendeter Prozess (z.B. daemon=True-Thread,
    # der mitten im Crawl abgewürgt wurde) hinterlässt "running" dauerhaft im
    # Datenbestand, obwohl gar kein Crawl mehr läuft - der Fortschrittsring
    # am Globus-Icon bliebe sonst für immer "drehend" hängen.
    entry = web_allowlist.add_entry(
        url_prefix="https://a.org", label="A", reason="R", added_by=PFLEGER, added_at="2026-01-01T00:00:00+00:00"
    )
    web_allowlist.set_indexing_status(entry["id"], "running")

    main_module._recover_interrupted_web_allowlist_indexing()

    assert web_allowlist.get_entry(entry["id"])["indexing_status"] is None


def test_recover_interrupted_web_allowlist_indexing_leaves_other_statuses_untouched(client):
    entry = web_allowlist.add_entry(
        url_prefix="https://a.org", label="A", reason="R", added_by=PFLEGER, added_at="2026-01-01T00:00:00+00:00"
    )
    web_allowlist.set_indexing_status(entry["id"], "error")

    main_module._recover_interrupted_web_allowlist_indexing()

    assert web_allowlist.get_entry(entry["id"])["indexing_status"] == "error"


def test_ask_ignores_web_fallback_collection_when_empty(client):
    client.post("/api/sources", json={"title": "Kuratierte Quelle", "text": "Kurzer Text."})

    response = client.post("/api/ask", json={"question": "Frage?"})

    result = ask_result(response)
    assert all(not s["is_web_fallback"] for s in result["sources"])


def test_url_reachable_visible_for_anonymous_users_but_reason_hidden(client, anon_client):
    create_res = client.post(
        "/api/sources", json={"title": "Mit URL", "url": "https://example.org", "text": "Text."}
    )
    source_id = create_res.json()["id"]
    raw = json.loads(main_module.SOURCES_FILE.read_text())
    raw[source_id]["url_reachable"] = False
    raw[source_id]["url_reason_code"] = "http_error"
    raw[source_id]["url_status_code"] = 404
    main_module.SOURCES_FILE.write_text(json.dumps(raw))

    sources = anon_client.get("/api/sources").json()
    source = next(s for s in sources if s["id"] == source_id)

    assert source["url_reachable"] is False
    assert source["url_reason_code"] is None
    assert source["url_status_code"] is None


def test_url_reachable_and_reason_both_visible_for_pfleger(client):
    create_res = client.post(
        "/api/sources", json={"title": "Mit URL", "url": "https://example.org", "text": "Text."}
    )
    source_id = create_res.json()["id"]
    raw = json.loads(main_module.SOURCES_FILE.read_text())
    raw[source_id]["url_reachable"] = False
    raw[source_id]["url_reason_code"] = "http_error"
    raw[source_id]["url_status_code"] = 404
    main_module.SOURCES_FILE.write_text(json.dumps(raw))

    sources = client.get("/api/sources").json()
    source = next(s for s in sources if s["id"] == source_id)

    assert source["url_reachable"] is False
    assert source["url_reason_code"] == "http_error"
    assert source["url_status_code"] == 404


def test_new_source_has_no_url_health_status_before_first_check(client):
    create_res = client.post(
        "/api/sources", json={"title": "Mit URL", "url": "https://example.org", "text": "Text."}
    )
    assert create_res.json()["url_reachable"] is None
    assert create_res.json()["url_checked_at"] is None


def test_run_url_health_check_once_persists_results_and_skips_deleted_sources(client, monkeypatch):
    reachable_res = client.post(
        "/api/sources", json={"title": "Erreichbar", "url": "https://example.org", "text": "Text."}
    )
    reachable_id = reachable_res.json()["id"]
    broken_res = client.post(
        "/api/sources", json={"title": "Kaputt", "url": "https://broken.example", "text": "Text."}
    )
    broken_id = broken_res.json()["id"]
    deleted_res = client.post(
        "/api/sources", json={"title": "Gelöscht", "url": "https://deleted.example", "text": "Text."}
    )
    deleted_id = deleted_res.json()["id"]
    client.delete(f"/api/sources/{deleted_id}")

    def fake_check_url(url):
        if url == "https://broken.example":
            return {"reachable": False, "status_code": 404, "reason_code": "http_error"}
        return {"reachable": True, "status_code": 200, "reason_code": None}

    monkeypatch.setattr(monitoring, "check_url", fake_check_url)

    main_module._run_url_health_check_once()

    raw = json.loads(main_module.SOURCES_FILE.read_text())
    assert raw[reachable_id]["url_reachable"] is True
    assert raw[reachable_id]["url_checked_at"] is not None
    assert raw[broken_id]["url_reachable"] is False
    assert raw[broken_id]["url_reason_code"] == "http_error"
    assert raw[broken_id]["url_status_code"] == 404
    assert "url_reachable" not in raw[deleted_id] or raw[deleted_id]["url_reachable"] is None

    response = client.get("/api/sources/broken-links-count")
    assert response.json() == {"count": 1}


def test_run_url_health_check_once_persists_in_batches_of_ten(client, monkeypatch):
    """Regression-Schutz (2026-08-02, Nutzerwunsch): bei einem wachsenden
    Quellenverzeichnis kann ein Lauf (sequenzielle Netzwerk-Checks, bis zu
    monitoring.TIMEOUT_SECONDS pro Quelle) lange dauern. Bricht der Prozess
    mittendrin ab (Neustart, Deploy, Absturz), darf nicht die gesamte
    bisherige Arbeit verloren gehen - es wird alle
    URL_HEALTH_CHECK_BATCH_SIZE (10) geprüften Quellen zwischengespeichert."""
    ids = []
    for i in range(12):
        create_res = client.post(
            "/api/sources", json={"title": f"Quelle {i}", "url": f"https://example.org/{i}", "text": "Text."}
        )
        ids.append(create_res.json()["id"])

    call_count = {"n": 0}

    def flaky_check_url(url):
        call_count["n"] += 1
        if call_count["n"] > 10:
            raise RuntimeError("Simulierter Absturz nach der ersten Zehnergruppe")
        return {"reachable": True, "status_code": 200, "reason_code": None}

    monkeypatch.setattr(monitoring, "check_url", flaky_check_url)

    with pytest.raises(RuntimeError):
        main_module._run_url_health_check_once()

    raw = json.loads(main_module.SOURCES_FILE.read_text())
    checked = [sid for sid in ids if raw[sid].get("url_checked_at")]
    assert len(checked) == 10
    unchecked = [sid for sid in ids if not raw[sid].get("url_checked_at")]
    assert len(unchecked) == 2


# Backlog (Nutzerwunsch, 2026-08-02): wer eine als kaputt markierte Quelle
# bearbeitet, soll direkt sehen, ob der Link jetzt wieder erreichbar ist -
# statt bis zu eine Woche auf den naechsten Hintergrund-Lauf warten zu
# muessen (siehe _run_url_health_check_once).


def _mark_url_broken(source_id):
    raw = json.loads(main_module.SOURCES_FILE.read_text())
    raw[source_id]["url_reachable"] = False
    raw[source_id]["url_reason_code"] = "http_error"
    raw[source_id]["url_status_code"] = 404
    main_module.SOURCES_FILE.write_text(json.dumps(raw))


def test_update_source_rechecks_url_immediately_when_previously_broken(client, monkeypatch):
    create_res = client.post(
        "/api/sources", json={"title": "Quelle", "url": "https://example.org", "text": "Text."}
    )
    source_id = create_res.json()["id"]
    _mark_url_broken(source_id)
    monkeypatch.setattr(
        monitoring, "check_url", lambda url: {"reachable": True, "status_code": 200, "reason_code": None}
    )

    update_res = client.put(
        f"/api/sources/{source_id}",
        json={"title": "Quelle", "url": "https://example.org", "text": "Text."},
    )

    assert update_res.status_code == 200
    assert update_res.json()["url_reachable"] is True
    assert update_res.json()["url_reason_code"] is None

    raw = json.loads(main_module.SOURCES_FILE.read_text())
    assert raw[source_id]["url_reachable"] is True
    assert raw[source_id]["url_checked_at"] is not None


def test_update_source_reports_url_still_broken_after_recheck(client, monkeypatch):
    create_res = client.post(
        "/api/sources", json={"title": "Quelle", "url": "https://example.org", "text": "Text."}
    )
    source_id = create_res.json()["id"]
    _mark_url_broken(source_id)
    monkeypatch.setattr(
        monitoring,
        "check_url",
        lambda url: {"reachable": False, "status_code": 500, "reason_code": "http_error"},
    )

    update_res = client.put(
        f"/api/sources/{source_id}",
        json={"title": "Aktualisierter Titel", "url": "https://example.org", "text": "Text."},
    )

    assert update_res.json()["url_reachable"] is False
    assert update_res.json()["url_status_code"] == 500


def test_update_source_does_not_recheck_url_when_not_previously_broken(client, monkeypatch):
    create_res = client.post(
        "/api/sources", json={"title": "Quelle", "url": "https://example.org", "text": "Text."}
    )
    source_id = create_res.json()["id"]

    def fail_if_called(url):
        raise AssertionError("check_url haette hier nicht aufgerufen werden duerfen")

    monkeypatch.setattr(monitoring, "check_url", fail_if_called)

    update_res = client.put(
        f"/api/sources/{source_id}",
        json={"title": "Neuer Titel", "url": "https://example.org", "text": "Text."},
    )

    assert update_res.status_code == 200


def test_update_source_clears_broken_status_when_url_removed(client, monkeypatch):
    create_res = client.post(
        "/api/sources", json={"title": "Quelle", "url": "https://example.org", "text": "Text."}
    )
    source_id = create_res.json()["id"]
    _mark_url_broken(source_id)

    def fail_if_called(url):
        raise AssertionError("check_url haette hier nicht aufgerufen werden duerfen - keine URL mehr")

    monkeypatch.setattr(monitoring, "check_url", fail_if_called)

    update_res = client.put(
        f"/api/sources/{source_id}", json={"title": "Quelle", "url": "", "text": "Text."}
    )

    assert update_res.json()["url_reachable"] is None
    raw = json.loads(main_module.SOURCES_FILE.read_text())
    assert raw[source_id]["url_reachable"] is None
    assert raw[source_id]["url_reason_code"] is None
    assert raw[source_id]["url_checked_at"] is None


# Backlog (Vorfall 2026-08-03): ein Blue/Green-Deploy sendet dem alten
# Prozess SIGTERM, sobald der neue Slot gesund ist - uvicorns eigenes
# "graceful shutdown" wartet dabei nur auf offene HTTP-Requests, nicht auf
# unsere eigenen Hintergrund-Threads (Embedding+Zusammenfassung, PDF-OCR,
# Audio-Transkription). Ein Import, der genau waehrend eines Deploys noch
# verarbeitet wurde, blieb dadurch fuer immer auf processing_status=
# "pending" stehen (real beobachtet auf Produktion). _track_background_job()
# + der Shutdown-Hook unten sollen das verhindern.


def test_track_background_job_keeps_drained_event_cleared_while_running():
    assert main_module._in_flight_jobs_drained.is_set()

    with main_module._track_background_job("src-1"):
        assert not main_module._in_flight_jobs_drained.is_set()

    assert main_module._in_flight_jobs_drained.is_set()


def test_track_background_job_handles_overlapping_jobs():
    """Zwei gleichzeitig laufende Hintergrund-Jobs duerfen den Drained-
    Status nicht schon setzen, solange noch EINER von beiden laeuft - sonst
    koennte ein Deploy mitten in einen zweiten, noch laufenden Import
    hineinplatzen."""
    started_first = threading.Event()
    release_first = threading.Event()

    def slow_job():
        with main_module._track_background_job("src-1"):
            started_first.set()
            release_first.wait(timeout=5)

    t = threading.Thread(target=slow_job, daemon=True)
    t.start()
    started_first.wait(timeout=5)

    assert not main_module._in_flight_jobs_drained.is_set()
    with main_module._track_background_job("src-2"):
        # zweiter, gleichzeitig laufender Job - Drained darf jetzt erst
        # recht nicht gesetzt sein
        assert not main_module._in_flight_jobs_drained.is_set()

    # Erster Job laeuft noch (release_first noch nicht gesetzt) - Drained
    # muss weiterhin false sein, auch nachdem der zweite fertig ist.
    assert not main_module._in_flight_jobs_drained.is_set()

    release_first.set()
    t.join(timeout=5)
    assert main_module._in_flight_jobs_drained.is_set()


def test_shutdown_hook_returns_quickly_when_nothing_in_flight():
    start = time.monotonic()
    main_module._wait_for_background_jobs_on_shutdown()
    assert time.monotonic() - start < 1


def test_shutdown_hook_waits_for_in_flight_job_to_finish(monkeypatch):
    monkeypatch.setattr(main_module, "BACKGROUND_JOB_SHUTDOWN_GRACE_SECONDS", 5)
    release = threading.Event()

    def slow_job():
        with main_module._track_background_job("src-1"):
            release.wait(timeout=5)

    t = threading.Thread(target=slow_job, daemon=True)
    t.start()
    time.sleep(0.05)  # sicherstellen, dass der Job wirklich laeuft

    def release_soon():
        time.sleep(0.2)
        release.set()

    threading.Thread(target=release_soon, daemon=True).start()

    start = time.monotonic()
    main_module._wait_for_background_jobs_on_shutdown()
    elapsed = time.monotonic() - start

    assert elapsed < 5  # muss NICHT das volle Grace-Timeout ausschoepfen
    assert elapsed >= 0.15
    t.join(timeout=5)


def test_shutdown_hook_marks_source_interrupted_by_deploy_when_grace_expires(client, monkeypatch):
    """Nutzerwunsch (2026-08-03): reicht die Wartezeit nicht (z.B. eine sehr
    lange Audio-Transkription), muss die betroffene Quelle ein Merkmal
    bekommen, damit _recover_interrupted_processing_jobs sie beim naechsten
    Start automatisch neu einreihen kann, statt sie nur als Fehler zu
    markieren."""
    monkeypatch.setattr(main_module, "BACKGROUND_JOB_SHUTDOWN_GRACE_SECONDS", 0.05)
    source_id = client.post("/api/sources", json={"title": "Quelle", "text": "Text."}).json()["id"]
    sources = main_module._load_sources()
    sources[source_id]["processing_status"] = "running"
    main_module._save_sources(sources)

    release = threading.Event()

    def slow_job():
        with main_module._track_background_job(source_id):
            release.wait(timeout=5)

    t = threading.Thread(target=slow_job, daemon=True)
    t.start()
    time.sleep(0.02)  # sicherstellen, dass der Job wirklich laeuft

    main_module._wait_for_background_jobs_on_shutdown()

    entry = main_module._load_sources()[source_id]
    assert entry["interrupted_by_deploy"] is True

    release.set()
    t.join(timeout=5)


def test_shutdown_hook_does_not_mark_source_when_job_finishes_in_time(client):
    source_id = client.post("/api/sources", json={"title": "Quelle", "text": "Text."}).json()["id"]
    sources = main_module._load_sources()
    sources[source_id]["processing_status"] = "running"
    main_module._save_sources(sources)

    with main_module._track_background_job(source_id):
        pass

    main_module._wait_for_background_jobs_on_shutdown()

    entry = main_module._load_sources()[source_id]
    assert "interrupted_by_deploy" not in entry


def _set_key_terms(source_id: str, terms: list[str], lang: str = "de") -> None:
    """Hilfsfunktion für die Explore-Graph-Tests: setzt key_terms_{lang}
    direkt, ohne den vollen update_source()-Zyklus (Chunking/Embeddings)
    durchlaufen zu müssen - gleiches Muster wie andere Tests, die
    main_module._load_sources()/_save_sources() direkt nutzen (siehe z.B.
    test_shutdown_hook_* oben)."""
    sources = main_module._load_sources()
    sources[source_id][f"key_terms_{lang}"] = terms
    main_module._save_sources(sources)


def test_knowledge_graph_includes_authors_and_terms_occurring_at_least_twice(client):
    source_id = client.post(
        "/api/sources", json={"title": "Q1", "text": "Text.", "authors": ["Autor Eins"]}
    ).json()["id"]
    _set_key_terms(source_id, ["Selbstorganisation", "Dezentralisierung"])
    source_id_2 = client.post("/api/sources", json={"title": "Q2", "text": "Text."}).json()["id"]
    _set_key_terms(source_id_2, ["Selbstorganisation", "Beyond Budgeting"])

    data = client.get("/api/knowledge-graph").json()
    node_ids = {n["id"] for n in data["nodes"]}
    assert "author:Autor Eins" in node_ids
    assert "term:Selbstorganisation" in node_ids


def test_knowledge_graph_uses_english_key_terms_when_requested(client):
    """Regressionstest (Nutzerfeedback 2026-08-23): das Explore-Netzwerk
    blieb beim Umschalten auf Englisch weiterhin deutsch, weil der
    Endpoint hart auf key_terms_de verdrahtet war."""
    source_id = client.post("/api/sources", json={"title": "Q1", "text": "Text."}).json()["id"]
    _set_key_terms(source_id, ["Selbstorganisation", "Dezentralisierung"], lang="de")
    _set_key_terms(source_id, ["Self-organization", "Decentralization"], lang="en")
    source_id_2 = client.post("/api/sources", json={"title": "Q2", "text": "Text."}).json()["id"]
    _set_key_terms(source_id_2, ["Selbstorganisation", "Beyond Budgeting"], lang="de")
    _set_key_terms(source_id_2, ["Self-organization", "Beyond Budgeting"], lang="en")

    data_de = client.get("/api/knowledge-graph").json()
    data_en = client.get("/api/knowledge-graph", headers={"X-Lang": "en"}).json()

    de_ids = {n["id"] for n in data_de["nodes"]}
    en_ids = {n["id"] for n in data_en["nodes"]}
    assert "term:Selbstorganisation" in de_ids
    assert "term:Self-organization" not in de_ids
    assert "term:Self-organization" in en_ids
    assert "term:Selbstorganisation" not in en_ids


def test_knowledge_graph_excludes_terms_occurring_only_once(client):
    source_id = client.post("/api/sources", json={"title": "Q1", "text": "Text."}).json()["id"]
    _set_key_terms(source_id, ["Einzelgänger", "Selbstorganisation"])
    source_id_2 = client.post("/api/sources", json={"title": "Q2", "text": "Text."}).json()["id"]
    _set_key_terms(source_id_2, ["Selbstorganisation"])

    data = client.get("/api/knowledge-graph").json()
    node_ids = {n["id"] for n in data["nodes"]}
    assert "term:Einzelgänger" not in node_ids
    assert "term:Selbstorganisation" in node_ids


def test_knowledge_graph_connects_coocurring_terms_with_edge(client):
    source_id = client.post("/api/sources", json={"title": "Q1", "text": "Text."}).json()["id"]
    _set_key_terms(source_id, ["Alpha", "Beta"])
    source_id_2 = client.post("/api/sources", json={"title": "Q2", "text": "Text."}).json()["id"]
    _set_key_terms(source_id_2, ["Alpha", "Beta"])

    data = client.get("/api/knowledge-graph").json()
    edge = next(
        e
        for e in data["edges"]
        if {e["source"], e["target"]} == {"term:Alpha", "term:Beta"}
    )
    assert edge["weight"] == 2


def test_knowledge_graph_connects_author_to_their_terms(client):
    source_id = client.post(
        "/api/sources", json={"title": "Q1", "text": "Text.", "authors": ["Autorin X"]}
    ).json()["id"]
    _set_key_terms(source_id, ["Gamma", "Delta"])
    source_id_2 = client.post("/api/sources", json={"title": "Q2", "text": "Text."}).json()["id"]
    _set_key_terms(source_id_2, ["Gamma", "Delta"])

    data = client.get("/api/knowledge-graph").json()
    edges = {(e["source"], e["target"]) for e in data["edges"]} | {
        (e["target"], e["source"]) for e in data["edges"]
    }
    assert ("author:Autorin X", "term:Gamma") in edges


def test_knowledge_graph_merges_term_equal_to_author_name_into_author_node(client):
    """Nutzerwunsch (2026-08-24): Ein Schlagwort, das namensgleich mit einer
    registrierten Autorin/einem Autor ist (hier "Jos de Blok" als Thema in
    einem FREMDEN Text), bekommt keinen eigenen Schlagwort-Knoten - der
    Text soll stattdessen direkt mit dem Autor-Knoten verbunden sein."""
    client.post("/api/sources", json={"title": "Eigener Text", "text": "Text.", "authors": ["Jos de Blok"]})
    # "Jos de Blok" muss als Schlagwort in mind. 2 Quellen vorkommen, um die
    # Mindesthäufigkeit (_GRAPH_MIN_TERM_OCCURRENCES) zu erreichen - sonst
    # würde er schon vor dem Merge-Schritt als Schlagwort herausgefiltert.
    source_id = client.post(
        "/api/sources", json={"title": "Fremder Text", "text": "Text.", "authors": ["Elisabeth Sechser"]}
    ).json()["id"]
    _set_key_terms(source_id, ["Jos de Blok", "Buurtzorg"])
    source_id_2 = client.post("/api/sources", json={"title": "Q3", "text": "Text."}).json()["id"]
    _set_key_terms(source_id_2, ["Jos de Blok", "Buurtzorg"])

    data = client.get("/api/knowledge-graph").json()
    node_ids = {n["id"] for n in data["nodes"]}
    assert "term:Jos de Blok" not in node_ids
    assert "author:Jos de Blok" in node_ids

    edges = {(e["source"], e["target"]) for e in data["edges"]} | {
        (e["target"], e["source"]) for e in data["edges"]
    }
    assert ("author:Jos de Blok", "term:Buurtzorg") in edges


def test_knowledge_graph_skips_self_loop_when_author_mentions_own_name(client):
    """"Jos de Blok" muss hier in 2 Quellen als Schlagwort auftauchen, damit
    er die Mindesthäufigkeit erreicht und überhaupt gemerged wird - eine
    davon ist seine EIGENE Quelle, in der sein Name als eigenes Schlagwort
    vorkommt (z.B. durch die automatische Schlagwort-Extraktion). Ohne den
    key_a == key_b-Schutz in _bump_edge würde das einen Self-Loop erzeugen."""
    source_id = client.post(
        "/api/sources", json={"title": "Selbstreferenz", "text": "Text.", "authors": ["Jos de Blok"]}
    ).json()["id"]
    _set_key_terms(source_id, ["Jos de Blok", "Buurtzorg"])
    source_id_2 = client.post("/api/sources", json={"title": "Q2", "text": "Text."}).json()["id"]
    _set_key_terms(source_id_2, ["Jos de Blok", "Buurtzorg"])

    response = client.get("/api/knowledge-graph")
    assert response.status_code == 200
    edges = response.json()["edges"]
    assert all(e["source"] != e["target"] for e in edges)


def test_normalize_pflaeging_spelling_once_fixes_summary_and_key_terms(client):
    """Nutzerwunsch (2026-08-25): "Niels Pfläging" wich in vorhandenen
    Zusammenfassungen/Schlagworten von der registrierten Autor:innen-
    Schreibweise "Niels Pflaeging" ab - genau wie beim Jos-de-Blok-Fall
    verhinderte das den Keyword-Autor:innen-Merge im Explore-Netzwerk."""
    source_id = client.post("/api/sources", json={"title": "Q", "text": "Text."}).json()["id"]
    sources = main_module._load_sources()
    sources[source_id]["summary_de"] = "Ein Text von Niels Pfläging."
    sources[source_id]["summary_en"] = "A text by Niels Pfläging."
    sources[source_id]["key_terms_de"] = ["Niels Pfläging", "Selbstorganisation"]
    sources[source_id]["key_terms_en"] = ["Niels Pfläging"]
    main_module._save_sources(sources)
    main_module._register_all_terms(source_id, sources[source_id])

    main_module._normalize_pflaeging_spelling_once()

    fixed = main_module._load_sources()[source_id]
    assert fixed["summary_de"] == "Ein Text von Niels Pflaeging."
    assert fixed["summary_en"] == "A text by Niels Pflaeging."
    assert fixed["key_terms_de"] == ["Niels Pflaeging", "Selbstorganisation"]
    assert fixed["key_terms_en"] == ["Niels Pflaeging"]

    term_names = {t["term"] for t in terms.list_terms()}
    assert "Niels Pflaeging" in term_names
    assert "Niels Pfläging" not in term_names


def test_backfill_term_languages_once_tags_existing_terms_by_language(client, monkeypatch):
    # Nutzerwunsch (2026-09-22): terms.json unterschied bisher nicht nach
    # Sprache - die Tag-Vorschläge (static/import.js) mischten deutsche und
    # englische Begriffe. register_term() bekommt jetzt eine Sprache mit;
    # bestehende, noch unmarkierte Einträge (simuliert hier durch direktes
    # Schreiben ohne "langs", wie es vor diesem Fix in terms.json stand)
    # müssen einmalig aus den Quellen neu aufgebaut werden.
    source_id = client.post("/api/sources", json={"title": "Q", "text": "Text."}).json()["id"]
    sources = main_module._load_sources()
    sources[source_id]["key_terms_de"] = ["Selbstorganisation"]
    sources[source_id]["key_terms_en"] = ["Self-organization"]
    main_module._save_sources(sources)
    main_module._register_all_terms(source_id, sources[source_id])

    # terms.json auf den alten, sprach-losen Stand zurücksetzen.
    raw_terms = terms._load()
    for entry in raw_terms.values():
        entry.pop("langs", None)
    terms._save(raw_terms)

    main_module._backfill_term_languages_once()

    by_term = {t["term"]: t["langs"] for t in terms.list_terms()}
    assert by_term["Selbstorganisation"] == ["de"]
    assert by_term["Self-organization"] == ["en"]


def test_backfill_term_languages_once_is_a_noop_once_migrated(client, monkeypatch):
    source_id = client.post("/api/sources", json={"title": "Q", "text": "Text."}).json()["id"]
    sources = main_module._load_sources()
    sources[source_id]["key_terms_de"] = ["Selbstorganisation"]
    main_module._save_sources(sources)
    main_module._register_all_terms(source_id, sources[source_id])

    calls = []
    monkeypatch.setattr(
        main_module,
        "_register_all_terms",
        lambda *args: calls.append(args),
    )

    main_module._backfill_term_languages_once()

    assert calls == []


def test_normalize_pflaeging_spelling_once_leaves_raw_text_and_title_untouched(client):
    source_id = client.post(
        "/api/sources", json={"title": "Niels Pfläging im Titel", "text": "Zitat von Niels Pfläging im Text."}
    ).json()["id"]
    sources = main_module._load_sources()
    sources[source_id]["summary_de"] = "Niels Pfläging erklärt etwas."
    main_module._save_sources(sources)

    main_module._normalize_pflaeging_spelling_once()

    fixed = main_module._load_sources()[source_id]
    assert fixed["summary_de"] == "Niels Pflaeging erklärt etwas."
    assert fixed["title"] == "Niels Pfläging im Titel"
    assert "Niels Pfläging" in fixed["text"]


def test_normalize_pflaeging_spelling_once_is_idempotent(client):
    source_id = client.post("/api/sources", json={"title": "Q", "text": "Text."}).json()["id"]
    sources = main_module._load_sources()
    sources[source_id]["summary_de"] = "Von Niels Pfläging."
    main_module._save_sources(sources)

    main_module._normalize_pflaeging_spelling_once()
    main_module._normalize_pflaeging_spelling_once()

    assert main_module._load_sources()[source_id]["summary_de"] == "Von Niels Pflaeging."


def test_normalize_pflaeging_spelling_once_does_nothing_without_matches(client):
    source_id = client.post("/api/sources", json={"title": "Q", "text": "Text."}).json()["id"]
    sources = main_module._load_sources()
    sources[source_id]["summary_de"] = "Unrelated summary."
    main_module._save_sources(sources)

    main_module._normalize_pflaeging_spelling_once()

    assert main_module._load_sources()[source_id]["summary_de"] == "Unrelated summary."


def test_knowledge_graph_includes_author_photo_url(client):
    client.post("/api/sources", json={"title": "Q1", "text": "Text.", "authors": ["Foto Autor"]})
    client.put("/api/authors/Foto Autor", json={"photo_url": "https://example.org/foto.jpg"})

    data = client.get("/api/knowledge-graph").json()
    node = next(n for n in data["nodes"] if n["id"] == "author:Foto Autor")
    assert node["photo_url"] == "https://example.org/foto.jpg"


def test_knowledge_graph_author_without_photo_has_none(client):
    client.post("/api/sources", json={"title": "Q1", "text": "Text.", "authors": ["Ohne Foto"]})

    data = client.get("/api/knowledge-graph").json()
    node = next(n for n in data["nodes"] if n["id"] == "author:Ohne Foto")
    assert node["photo_url"] is None


def test_knowledge_graph_excludes_soft_deleted_sources(client):
    source_id = client.post("/api/sources", json={"title": "Q1", "text": "Text."}).json()["id"]
    _set_key_terms(source_id, ["Gelöscht Eins", "Gelöscht Zwei"])
    source_id_2 = client.post("/api/sources", json={"title": "Q2", "text": "Text."}).json()["id"]
    _set_key_terms(source_id_2, ["Gelöscht Eins", "Gelöscht Zwei"])
    client.delete(f"/api/sources/{source_id_2}")

    data = client.get("/api/knowledge-graph").json()
    node_ids = {n["id"] for n in data["nodes"]}
    # Nach dem Löschen kommt "Gelöscht Eins"/"Gelöscht Zwei" nur noch in
    # EINER aktiven Quelle vor - unterschreitet die Mindestanzahl von 2.
    assert "term:Gelöscht Eins" not in node_ids


def test_knowledge_graph_cluster_assignment_is_deterministic_across_requests(client):
    source_id = client.post("/api/sources", json={"title": "Q1", "text": "Text."}).json()["id"]
    _set_key_terms(source_id, ["Stabil Eins", "Stabil Zwei"])
    source_id_2 = client.post("/api/sources", json={"title": "Q2", "text": "Text."}).json()["id"]
    _set_key_terms(source_id_2, ["Stabil Eins", "Stabil Zwei"])

    first = client.get("/api/knowledge-graph").json()
    second = client.get("/api/knowledge-graph").json()
    cluster_by_id_first = {n["id"]: n["cluster"] for n in first["nodes"]}
    cluster_by_id_second = {n["id"]: n["cluster"] for n in second["nodes"]}
    assert cluster_by_id_first == cluster_by_id_second


def test_knowledge_graph_is_public_without_authentication(anon_client):
    response = anon_client.get("/api/knowledge-graph")
    assert response.status_code == 200


def test_update_author_profile_caches_new_photo_url_in_background(client, monkeypatch):
    """Regressionstest (Nutzerfeedback 2026-08-23): externe Autor:innen-
    Fotos (v.a. LinkedIn-CDN-Links mit eingebautem Ablaufdatum) sterben
    regelmäßig weg - eine neu gesetzte photo_url wird deshalb einmalig im
    Hintergrund lokal gecacht (siehe app/author_photos.py), ohne den
    Speicher-Request selbst zu verlangsamen/zu blockieren."""
    client.post("/api/sources", json={"title": "Q", "text": "Text.", "authors": ["Foto Autor"]})
    done = threading.Event()
    calls = []

    def fake_cache_photo(name, url):
        calls.append((name, url))
        done.set()
        return True

    monkeypatch.setattr(author_photos, "cache_photo", fake_cache_photo)
    client.put("/api/authors/Foto Autor", json={"photo_url": "https://example.org/foto.jpg"})

    assert done.wait(timeout=5), "Foto-Caching wurde nicht im Hintergrund ausgelöst"
    assert calls == [("Foto Autor", "https://example.org/foto.jpg")]


def test_update_author_profile_skips_caching_when_photo_url_unchanged(client, monkeypatch):
    client.post("/api/sources", json={"title": "Q", "text": "Text.", "authors": ["Foto Autor"]})
    calls = []
    monkeypatch.setattr(author_photos, "cache_photo", lambda name, url: calls.append((name, url)))
    client.put("/api/authors/Foto Autor", json={"photo_url": "https://example.org/foto.jpg"})
    time.sleep(0.1)
    calls.clear()

    # Zweite Aktualisierung OHNE Änderung der photo_url (nur die Vita) darf
    # keinen erneuten Download auslösen.
    client.put(
        "/api/authors/Foto Autor",
        json={"photo_url": "https://example.org/foto.jpg", "bio": "Neue Vita"},
    )
    time.sleep(0.1)
    assert calls == []


def test_update_author_profile_recaches_when_photo_url_changes(client, monkeypatch):
    client.post("/api/sources", json={"title": "Q", "text": "Text.", "authors": ["Foto Autor"]})
    calls = []
    monkeypatch.setattr(author_photos, "cache_photo", lambda name, url: calls.append((name, url)))
    client.put("/api/authors/Foto Autor", json={"photo_url": "https://example.org/alt.jpg"})
    time.sleep(0.1)
    calls.clear()

    client.put("/api/authors/Foto Autor", json={"photo_url": "https://example.org/neu.jpg"})
    time.sleep(0.1)
    assert calls == [("Foto Autor", "https://example.org/neu.jpg")]


def test_rename_author_also_renames_cached_photo(client, monkeypatch):
    client.post("/api/sources", json={"title": "Q", "text": "Text.", "authors": ["Alter Name"]})
    calls = []
    monkeypatch.setattr(author_photos, "rename", lambda old, new: calls.append((old, new)))

    response = client.post("/api/authors/Alter Name/rename", json={"new_name": "Neuer Name"})

    assert response.status_code == 200
    assert calls == [("Alter Name", "Neuer Name")]


def test_get_author_photo_returns_404_when_not_cached(client):
    client.post("/api/sources", json={"title": "Q", "text": "Text.", "authors": ["Ohne Foto"]})
    response = client.get("/api/authors/Ohne Foto/photo/small")
    assert response.status_code == 404


def test_get_author_photo_returns_404_for_invalid_size(client):
    response = client.get("/api/authors/Irgendwer/photo/medium")
    assert response.status_code == 404


def test_get_author_photo_serves_cached_file(client, monkeypatch):
    import io

    from PIL import Image

    client.post("/api/sources", json={"title": "Q", "text": "Text.", "authors": ["Foto Autor"]})

    def fake_cache_photo(name, url):
        image = Image.new("RGB", (200, 200), color=(10, 20, 30))
        for size_name, dimension in author_photos.SIZES.items():
            resized = image.resize((dimension, dimension))
            author_photos.AUTHOR_PHOTOS_DIR.mkdir(parents=True, exist_ok=True)
            resized.save(author_photos.photo_path(name, size_name), "WEBP")
        return True

    monkeypatch.setattr(author_photos, "cache_photo", fake_cache_photo)
    client.put("/api/authors/Foto Autor", json={"photo_url": "https://example.org/foto.jpg"})
    # cache_photo läuft in einem Hintergrund-Thread (siehe app/main.py) - ein
    # festes time.sleep(0.1) war auf einem ausgelasteten Runner nicht
    # zuverlässig genug (derselbe Bug wie bei wait_until dokumentiert).
    wait_until(lambda: author_photos.has_cached_photo("Foto Autor", "small"))

    response = client.get("/api/authors/Foto Autor/photo/small")
    assert response.status_code == 200
    assert response.headers["content-type"] == "image/webp"


def test_list_authors_exposes_photo_small_and_large_when_cached(client, monkeypatch):
    client.post("/api/sources", json={"title": "Q", "text": "Text.", "authors": ["Foto Autor"]})
    monkeypatch.setattr(author_photos, "has_cached_photo", lambda name, size="small": True)

    data = client.get("/api/authors").json()
    entry = next(a for a in data if a["name"] == "Foto Autor")
    assert entry["photo_small"] == "/api/authors/Foto%20Autor/photo/small"
    assert entry["photo_large"] == "/api/authors/Foto%20Autor/photo/large"


def test_list_authors_photo_small_and_large_empty_without_cache(client):
    client.post("/api/sources", json={"title": "Q", "text": "Text.", "authors": ["Ohne Foto"]})

    data = client.get("/api/authors").json()
    entry = next(a for a in data if a["name"] == "Ohne Foto")
    assert entry["photo_small"] == ""
    assert entry["photo_large"] == ""


def test_knowledge_graph_uses_cached_small_photo_when_available(client, monkeypatch):
    client.post("/api/sources", json={"title": "Q", "text": "Text.", "authors": ["Foto Autor"]})
    client.put("/api/authors/Foto Autor", json={"photo_url": "https://example.org/foto.jpg"})
    monkeypatch.setattr(author_photos, "has_cached_photo", lambda name, size="small": True)

    data = client.get("/api/knowledge-graph").json()
    node = next(n for n in data["nodes"] if n["id"] == "author:Foto Autor")
    assert node["photo_url"] == "/api/authors/Foto%20Autor/photo/small"


def test_knowledge_graph_falls_back_to_raw_photo_url_when_not_yet_cached(client):
    client.post("/api/sources", json={"title": "Q", "text": "Text.", "authors": ["Foto Autor"]})
    client.put("/api/authors/Foto Autor", json={"photo_url": "https://example.org/foto.jpg"})

    data = client.get("/api/knowledge-graph").json()
    node = next(n for n in data["nodes"] if n["id"] == "author:Foto Autor")
    assert node["photo_url"] == "https://example.org/foto.jpg"


def test_set_roles_adds_and_removes_roles(anon_client):
    login(anon_client, "admin@test.local", users.USER_ADMIN)
    anon_client.post("/api/auth/invite", json={"email": "new@test.local", "role": users.QUELLEN_PFLEGER})

    response = anon_client.put(
        "/api/auth/users/new@test.local/roles", json={"roles": [users.MCP_NUTZER]}
    )

    assert response.status_code == 200
    assert response.json()["roles"] == [users.MCP_NUTZER]


def test_set_roles_forbids_user_admin_from_changing_admin_roles(anon_client):
    login(anon_client, "admin@test.local", users.USER_ADMIN)
    anon_client.post("/api/auth/invite", json={"email": "new@test.local", "role": users.QUELLEN_PFLEGER})

    response = anon_client.put(
        "/api/auth/users/new@test.local/roles", json={"roles": [users.QUELLEN_PFLEGER, users.USER_ADMIN]}
    )

    assert response.status_code == 403


def test_set_roles_rejects_unknown_role_and_unknown_user(anon_client):
    login(anon_client, "admin@test.local", users.USER_ADMIN)
    anon_client.post("/api/auth/invite", json={"email": "new@test.local", "role": users.QUELLEN_PFLEGER})

    assert anon_client.put("/api/auth/users/new@test.local/roles", json={"roles": ["x"]}).status_code == 400
    assert anon_client.put("/api/auth/users/nobody@test.local/roles", json={"roles": []}).status_code == 404


def test_set_roles_keeps_last_system_admin(anon_client):
    login(anon_client, "root@test.local", users.SYSTEM_ADMIN)

    response = anon_client.put("/api/auth/users/root@test.local/roles", json={"roles": [users.MCP_NUTZER]})

    assert response.status_code == 400
    assert users.SYSTEM_ADMIN in users.get_roles("root@test.local")


def test_set_roles_allows_system_admin_to_grant_admin_roles(anon_client):
    login(anon_client, "root@test.local", users.SYSTEM_ADMIN)
    anon_client.post("/api/auth/invite", json={"email": "new@test.local", "role": users.QUELLEN_PFLEGER})

    response = anon_client.put(
        "/api/auth/users/new@test.local/roles", json={"roles": [users.USER_ADMIN, users.MCP_NUTZER]}
    )

    assert response.status_code == 200
    assert response.json()["roles"] == [users.MCP_NUTZER, users.USER_ADMIN]


def test_creative_records_ui_usage_and_passes_web_search_flag(client, monkeypatch):
    calls = []
    fake_usage = {
        "model": "claude-haiku-4-5-20251001",
        "input_tokens": 100,
        "output_tokens": 50,
        "cache_creation_input_tokens": 0,
        "cache_read_input_tokens": 0,
        "web_search_requests": 0,
    }

    def fake_stream(instruction, document, chunks, lang="de", section=None, web_search=True):
        calls.append(web_search)
        return _FakeCreativeStream(["Text."], usage=fake_usage)

    monkeypatch.setattr(llm, "stream_creative_response", fake_stream)

    client.post("/api/creative", json={"document": "", "instruction": "Schreib was.", "web_search": False})

    assert calls == [False]
    entries = usage.list_entries()
    assert len(entries) == 1
    assert entries[0]["channel"] == "ui" and entries[0]["web_search_enabled"] is False
    # Seit 2026-09-26 dem angemeldeten Konto zugeordnet ("Meine Kosten").
    assert entries[0]["key_id"] is None and entries[0]["email"] == PFLEGER



def test_mcp_route_is_wired_and_requires_key(anon_client):
    response = anon_client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    assert response.status_code == 401


def test_mcp_key_lifecycle_for_owner(anon_client):
    login(anon_client, "mcp@test.local", users.MCP_NUTZER)

    created = anon_client.post("/api/mcp/keys", json={"label": "Laptop"})
    assert created.status_code == 201
    secret = created.json()["secret"]
    key = created.json()["key"]
    assert secret.startswith("bcx_") and key["label"] == "Laptop"
    assert key["daily_call_limit"] == 30 and key["monthly_eur_limit"] == 5.0

    listed = anon_client.get("/api/mcp/keys").json()
    assert [k["id"] for k in listed] == [key["id"]]
    assert "secret" not in listed[0] and "key_hash" not in listed[0]

    revoked = anon_client.delete(f"/api/mcp/keys/{key['id']}")
    assert revoked.status_code == 200 and revoked.json()["revoked_at"]
    assert mcp_keys.authenticate(secret) is None


def test_mcp_keys_require_mcp_role(anon_client):
    login(anon_client, "pfleger@test.local", users.QUELLEN_PFLEGER)
    assert anon_client.post("/api/mcp/keys", json={"label": "x"}).status_code == 403
    assert anon_client.get("/api/mcp/keys").status_code == 403


def test_mcp_key_of_someone_else_cannot_be_revoked_by_other_mcp_user(anon_client):
    users.invite_user("owner@test.local", users.MCP_NUTZER, invited_by="root@test.local")
    key, _ = mcp_keys.create_key("owner@test.local", "Laptop")
    login(anon_client, "other@test.local", users.MCP_NUTZER)

    assert anon_client.delete(f"/api/mcp/keys/{key['id']}").status_code == 403


def test_user_admin_sees_all_keys_sets_limits_and_exports_usage(anon_client):
    users.invite_user("owner@test.local", users.MCP_NUTZER, invited_by="root@test.local")
    key, _ = mcp_keys.create_key("owner@test.local", "Laptop")
    usage.record(
        {"model": "claude-sonnet-5", "input_tokens": 1000, "output_tokens": 100, "cache_creation_input_tokens": 0,
         "cache_read_input_tokens": 0, "web_search_requests": 0},
        channel="mcp", web_search=True, key_id=key["id"], email="owner@test.local",
    )
    login(anon_client, "admin@test.local", users.USER_ADMIN)

    all_keys = anon_client.get("/api/mcp/admin/keys").json()
    assert all_keys[0]["id"] == key["id"] and all_keys[0]["calls_today"] == 1

    limits = anon_client.put(f"/api/mcp/keys/{key['id']}/limits", json={"daily_call_limit": 50, "monthly_eur_limit": 12.5})
    assert limits.json()["daily_call_limit"] == 50 and limits.json()["monthly_eur_limit"] == 12.5
    assert anon_client.put(f"/api/mcp/keys/{key['id']}/limits", json={"daily_call_limit": -1, "monthly_eur_limit": 1}).status_code == 400

    # Kosten stehen seit 2026-09-26 auf der eigenen Kostenübersicht - nur System-Admins.
    assert anon_client.get("/api/costs").status_code == 403


def test_admin_key_list_reports_costs_for_selected_month(anon_client):
    users.invite_user("owner@test.local", users.MCP_NUTZER, invited_by="root@test.local")
    key, _ = mcp_keys.create_key("owner@test.local", "Laptop")
    usage.record(
        {"model": "claude-sonnet-5", "input_tokens": 1_000_000, "output_tokens": 0, "cache_creation_input_tokens": 0,
         "cache_read_input_tokens": 0, "web_search_requests": 0},
        channel="mcp", web_search=True, key_id=key["id"], email="owner@test.local",
    )
    login(anon_client, "admin@test.local", users.USER_ADMIN)

    current = anon_client.get("/api/mcp/admin/keys").json()[0]
    older = anon_client.get("/api/mcp/admin/keys?month=2020-01").json()[0]

    assert current["month_usd"] == pytest.approx(2.0) and current["month_eur"] == pytest.approx(1.8)
    assert older["month_usd"] == 0 and older["calls_today"] == 1


def test_creative_still_finishes_when_usage_recording_fails(client, monkeypatch):
    fake_usage = {
        "model": "claude-haiku-4-5-20251001",
        "input_tokens": 1,
        "output_tokens": 1,
        "cache_creation_input_tokens": 0,
        "cache_read_input_tokens": 0,
        "web_search_requests": 0,
    }
    monkeypatch.setattr(
        llm, "stream_creative_response", lambda *a, **k: _FakeCreativeStream(["Text."], usage=fake_usage)
    )

    def broken_record(*args, **kwargs):
        raise OSError("Platte voll")

    monkeypatch.setattr(usage, "record", broken_record)

    response = client.post("/api/creative", json={"document": "", "instruction": "Schreib was."})

    events = [json.loads(line) for line in response.text.splitlines() if line.strip()]
    assert events[-1]["type"] == "done"
    assert any(e["type"] == "document" and e["document"] == "Text." for e in events)


def test_creative_requests_land_in_question_log_with_section_flag(client, monkeypatch):
    monkeypatch.setattr(main_module, "IS_DEV_ENVIRONMENT", False)
    monkeypatch.setattr(llm, "stream_creative_response", lambda *a, **k: _FakeCreativeStream(["Neuer Text."]))

    client.post("/api/creative", json={"document": "", "instruction": "Schreib was."})
    client.post("/api/creative", json={"document": "# A\n\nAlt.", "instruction": "Kürzer.", "section": "# A\n\nAlt."})

    entries = question_log.list_entries()
    assert [(e["text"], e["answer"], e.get("section")) for e in entries] == [
        ("Kürzer.", "Neuer Text.", True),
        ("Schreib was.", "Neuer Text.", None),
    ]
    assert all(e["event_types"] == ["creative"] and e["mode"] == "creative" for e in entries)


def test_creative_requests_not_logged_in_dev_environment(client, monkeypatch):
    monkeypatch.setattr(main_module, "IS_DEV_ENVIRONMENT", True)
    client.post("/api/creative", json={"document": "", "instruction": "Schreib was."})
    assert question_log.list_entries() == []


def test_question_terms_prefers_longest_known_term_and_quotes(monkeypatch):
    """Hybrid-Suche (2026-09-25): Begriffe aus Anführungszeichen und bekannte
    Schlagworte, längster zuerst, ohne Teilbegriffe doppelt."""
    known = ["OpenSpace Agility", "OpenSpace", "Agility", "Intrinsify", "Zel", "Taylor"]
    monkeypatch.setattr(terms, "list_terms", lambda: [{"term": t} for t in known])

    assert main_module._question_terms("Wie hängen Intrinsify und OpenSpace Agility zusammen?") == [
        "OpenSpace Agility",
        "Intrinsify",
    ]
    assert main_module._question_terms('Was ist der „Democratic Taylorism“?') == ["Democratic Taylorism"]
    # "Zel" ist zu kurz, "Taylor" steckt nur als Wortteil in "Taylorism"
    assert main_module._question_terms("Was ist Zel und Taylorism?") == []


def test_question_terms_matches_inflected_forms(monkeypatch):
    """Backlog (2026-09-25): gebeugte Formen in der Frage treffen das
    Schlagwort in Grundform - der Chunk-Abgleich läuft dann mit der Grundform."""
    known = ["Leistungsbeurteilung", "Zellstruktur", "Team"]
    monkeypatch.setattr(terms, "list_terms", lambda: [{"term": t} for t in known])

    assert main_module._question_terms("Was taugen Leistungsbeurteilungen?") == ["Leistungsbeurteilung"]
    assert main_module._question_terms("Wie entstehen Zellstrukturen in Teams?") == ["Zellstruktur", "Team"]
    assert main_module._question_terms("Was macht ein Teamleiter?") == []


def test_ensure_term_hits_forces_literal_chunk_only_when_missing(monkeypatch):
    monkeypatch.setattr(terms, "list_terms", lambda: [{"term": "NUMMI"}, {"term": "Peripherie"}])
    calls = []

    def fake_query(embedding, top_k=5, where=None, where_document=None):
        calls.append(where_document)
        return {"ids": [["n1"]], "documents": [["Bei NUMMI ..."]], "metadatas": [[{"source_id": "s"}]]}

    monkeypatch.setattr(vectorstore, "query", fake_query)
    ids = ["a", "b", "c"]
    docs = ["Die Peripherie ...", "x", "y"]
    metas = [{}, {}, {}]

    out_ids, out_docs, _ = main_module._ensure_term_hits(
        ids, docs, metas, [0.1], "Was hat NUMMI mit der Peripherie zu tun?", top_k=3
    )

    # Peripherie steckt schon in einem Ausschnitt -> nur NUMMI wird nachgeholt
    assert calls == [{"$contains": "NUMMI"}]
    assert out_ids == ["a", "b", "n1"]
    assert out_docs[-1] == "Bei NUMMI ..."


def test_rerank_drops_duplicate_texts_and_fills_up_to_top_k():
    """Backlog (2026-09-25): identischer Text (z. B. doppelt importierte
    Quelle) darf nur EINEN der wenigen Plätze belegen - der nächstbeste
    andere Ausschnitt rückt nach."""
    ids = ["a", "b", "c", "d"]
    docs = ["Gleicher  Text.", "Gleicher Text.", "Anderer Text.", "Dritter Text."]
    metas = [{"source_id": s} for s in ("s1", "s2", "s3", "s4")]
    dists = [0.1, 0.2, 0.3, 0.4]

    out_ids, out_docs, _ = main_module._rerank_by_relevance(ids, docs, metas, dists, {}, 3)

    assert out_ids == ["a", "c", "d"]


def test_ask_logs_no_answer_when_phrase_comes_in_question_language_not_ui_language(client, monkeypatch):
    """Backlog (2026-09-25): englische Frage auf deutscher Oberfläche -> das
    Modell antwortet mit dem englischen Absage-Satz. Erkennung (Fragen-Log)
    und freundliche Erklärung müssen trotzdem greifen."""
    monkeypatch.setattr(main_module, "IS_DEV_ENVIRONMENT", False)
    monkeypatch.setattr(llm, "stream_answer_question", lambda *a, **k: iter(["The available sources do not answer this."]))
    client.post("/api/sources", json={"title": "Q", "text": "Text."})

    res = client.post("/api/ask", json={"question": "What about aquarium fish?"}, headers={"X-Lang": "de"})

    answer = [json.loads(line)["answer"] for line in res.text.splitlines() if json.loads(line)["type"] == "answer"][-1]
    assert answer == main_module.NO_ANSWER_EXPLANATIONS["en"]
    assert [e for e in question_log.list_entries() if "no_answer" in e["event_types"]]


def test_creative_context_uses_hybrid_search_for_instruction_terms(client, monkeypatch):
    """Backlog (2026-09-25): auch Kreativ-Modus/MCP bekommen für Begriffe aus
    der Anweisung einen garantierten Ausschnitt, der sie wörtlich enthält."""
    client.post("/api/sources", json={"title": "Q", "text": "Irgendein Text."})
    monkeypatch.setattr(terms, "list_terms", lambda: [{"term": "NUMMI"}])
    calls = []

    def fake_query(embedding, top_k=5, where=None, where_document=None):
        calls.append(where_document)
        if where_document:
            return {"ids": [["n1"]], "documents": [["Bei NUMMI ..."]], "metadatas": [[{"source_id": "s", "title": "NUMMI-Studie", "url": "", "date": ""}]]}
        return {"ids": [["a"]], "documents": [["Anderes Thema."]], "metadatas": [[{"source_id": "s2", "title": "Anderes", "url": "", "date": ""}]]}

    monkeypatch.setattr(vectorstore, "query", fake_query)

    llm_chunks, sources = main_module._creative_context("Schreib über NUMMI", "", "de")

    assert {"$contains": "NUMMI"} in calls
    assert any(c["text"] == "Bei NUMMI ..." for c in llm_chunks)
    assert "NUMMI-Studie" in [s["title"] for s in sources]


def test_normalize_beta_kodex_spelling_once_per_language_and_idempotent(client):
    """Nutzerwunsch (2026-09-25): im Deutschen "Beta-Kodex", im Englischen
    "BetaCodex" - Eigennamen, Titel und Volltext bleiben unverändert."""
    source_id = client.post(
        "/api/sources", json={"title": "Presenting the BetaCodex", "text": "Im Englischen BetaCodex."}
    ).json()["id"]
    sources = main_module._load_sources()
    sources[source_id]["summary_de"] = "Der BetaCodex und das BetaCodex-Modell; Gründer des BetaCodex Networks."
    sources[source_id]["summary_en"] = "The Beta-Kodex explained."
    sources[source_id]["key_terms_de"] = ["BetaCodex", "Selbstorganisation"]
    main_module._save_sources(sources)

    main_module._normalize_beta_kodex_spelling_once()
    main_module._normalize_beta_kodex_spelling_once()

    fixed = main_module._load_sources()[source_id]
    assert fixed["summary_de"] == "Der Beta-Kodex und das Beta-Kodex-Modell; Gründer des BetaCodex Networks."
    assert fixed["summary_en"] == "The BetaCodex explained."
    assert fixed["key_terms_de"] == ["Beta-Kodex", "Selbstorganisation"]
    assert fixed["title"] == "Presenting the BetaCodex"
    assert fixed["text"] == "Im Englischen BetaCodex."


def test_creative_event_stream_uses_cleaned_text_for_revisions():
    """Nutzer-Bug (2026-09-25): bei Überarbeitungen mit Websuche landeten
    Ankündigungen ("Ich recherchiere ...") im Dokument. Live gestreamt wird
    weiter roh, als Dokument zählt aber nur die bereinigte Fassung - und
    erst am Ende (kein frühes document-Event aus dem Rohtext)."""

    class FakeStream:
        is_revision = True
        clean_text = "# Titel\n\nSauberer Text.\n\n---SOURCES---\n[Web]: A — https://a.org"
        real_web_urls = {"https://a.org"}
        usage = None

        def __iter__(self):
            return iter(["Ich recherchiere.", "# Titel\n\nSauberer Text.\n\n---SOURCES---\n[Web]: A — https://a.org"])

    events = [json.loads(line) for line in main_module._creative_event_stream("de", [], FakeStream())]

    documents = [e["document"] for e in events if e["type"] == "document"]
    assert documents == ["# Titel\n\nSauberer Text."]
    assert events[-1]["sources"]["web"] == [{"title": "A", "url": "https://a.org"}]


def test_update_source_keeps_ai_flags_when_summary_and_terms_unchanged(client, monkeypatch):
    """Fix (2026-09-26): das Formular schickt Zusammenfassung/Schlagworte bei
    jedem Speichern mit - nur eine echte Änderung zählt als "von Hand"."""
    translations = []
    monkeypatch.setattr(summarization, "translate_summary", lambda text, target_lang="de": translations.append(text) or "x")
    source_id = client.post("/api/sources", json={"title": "Q", "text": "Text."}).json()["id"]
    sources = main_module._load_sources()
    sources[source_id].update({"summary_de": "KI-Text.", "key_terms_de": ["Team"], "summary_ai_generated_de": True})
    main_module._save_sources(sources)

    stored = client.put(
        f"/api/sources/{source_id}",
        json={"title": "Neuer Titel", "text": "Text.", "summary": "KI-Text.", "key_terms": ["Team"]},
    ).json()

    assert stored["summary_ai_generated"] is True
    assert stored["key_terms_ai_generated"] is True
    assert translations == []

    stored = client.put(
        f"/api/sources/{source_id}",
        json={"title": "Neuer Titel", "text": "Text.", "summary": "KI-Text.", "key_terms": ["Team", "Rolle"]},
    ).json()
    assert stored["summary_ai_generated"] is True
    assert stored["key_terms_ai_generated"] is False


# --- Nutzerverwaltung als eigene Seite (2026-09-26) ---


def test_invite_with_multiple_roles_and_mail_lists_them(anon_client, monkeypatch):
    sent = []
    monkeypatch.setattr(mail, "send_mail", lambda to, subject, body: sent.append(body))
    login(anon_client, "admin@test.local", users.USER_ADMIN)

    response = anon_client.post(
        "/api/auth/invite",
        json={"email": "new@test.local", "roles": [users.QUELLEN_PFLEGER, users.MCP_NUTZER]},
    )

    assert response.status_code == 201
    assert set(response.json()["roles"]) == {users.QUELLEN_PFLEGER, users.MCP_NUTZER}
    assert "Quellen-Pfleger:in, MCP-Nutzung" in sent[-1]


def test_invite_rejects_empty_roles_and_admin_roles_for_user_admin(anon_client):
    login(anon_client, "admin@test.local", users.USER_ADMIN)

    assert anon_client.post("/api/auth/invite", json={"email": "a@test.local", "roles": []}).status_code == 400
    forbidden = anon_client.post(
        "/api/auth/invite", json={"email": "a@test.local", "roles": [users.MCP_NUTZER, users.USER_ADMIN]}
    )
    assert forbidden.status_code == 403
    assert users.get_user("a@test.local") is None


def test_resend_invite_only_for_invited_accounts(anon_client, monkeypatch):
    sent = []
    monkeypatch.setattr(mail, "send_mail", lambda to, subject, body: sent.append(to))
    login(anon_client, "admin@test.local", users.USER_ADMIN)
    anon_client.post("/api/auth/invite", json={"email": "new@test.local", "roles": [users.MCP_NUTZER]})

    assert anon_client.post("/api/auth/users/new@test.local/resend-invite").status_code == 200
    assert sent[-1] == "new@test.local"
    # Das eigene (bereits angemeldete) Konto hat Status "active".
    assert anon_client.post("/api/auth/users/admin@test.local/resend-invite").status_code == 400
    assert anon_client.post("/api/auth/users/unknown@test.local/resend-invite").status_code == 404


def test_delete_user_removes_account(anon_client):
    login(anon_client, "admin@test.local", users.USER_ADMIN)
    anon_client.post("/api/auth/invite", json={"email": "new@test.local", "roles": [users.MCP_NUTZER]})

    assert anon_client.delete("/api/auth/users/new@test.local").status_code == 204
    assert users.get_user("new@test.local") is None
    assert anon_client.delete("/api/auth/users/new@test.local").status_code == 404


def test_delete_user_protections(anon_client):
    users.invite_user("root@test.local", users.SYSTEM_ADMIN, invited_by="test-bootstrap")
    login(anon_client, "admin@test.local", users.USER_ADMIN)

    # eigenes Konto nicht, Admin-Konten nur durch System-Admins
    assert anon_client.delete("/api/auth/users/admin@test.local").status_code == 400
    assert anon_client.delete("/api/auth/users/root@test.local").status_code == 403


def test_delete_user_keeps_last_system_admin(anon_client):
    login(anon_client, "root@test.local", users.SYSTEM_ADMIN)
    users.invite_user("other-root@test.local", users.SYSTEM_ADMIN, invited_by="test-bootstrap")

    assert anon_client.delete("/api/auth/users/other-root@test.local").status_code == 204
    # Jetzt ist root der letzte System-Admin - und das eigene Konto ohnehin tabu.
    assert anon_client.delete("/api/auth/users/root@test.local").status_code == 400


def test_user_management_endpoints_require_user_admin(anon_client):
    login(anon_client, "pfleger@test.local", users.QUELLEN_PFLEGER)

    assert anon_client.post("/api/auth/users/x@test.local/resend-invite").status_code == 403
    assert anon_client.delete("/api/auth/users/x@test.local").status_code == 403


def test_speech_records_tts_cost_per_character(anon_client, monkeypatch):
    """2026-09-26: Vorlesen (Google TTS) fließt je Zeichen in die Kostenübersicht."""
    monkeypatch.setattr(tts, "synthesize_speech", lambda text, lang="de", speaking_rate=1.0: b"mp3")

    anon_client.post("/api/speech", json={"text": "Hallo Welt"})

    (entry,) = usage.list_entries()
    assert (entry["channel"], entry["quantity"], entry["unit"]) == ("tts", 10, "chars")


# --- Eigene Kostenübersicht (2026-09-26) ---


def _record_cost(channel, email=None, cost_input=1000):
    usage.record(
        {"model": "claude-haiku-4-5-20251001", "input_tokens": cost_input, "output_tokens": 0,
         "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0, "web_search_requests": 0},
        channel=channel, web_search=False, email=email,
    )


def test_system_admin_sees_all_costs_by_account(anon_client):
    _record_cost("ask", "lena@test.local")
    _record_cost("ask")          # anonym
    _record_cost("summary")      # Hintergrund -> System
    login(anon_client, "root@test.local", users.SYSTEM_ADMIN)

    summary = anon_client.get("/api/costs").json()

    assert summary["total"]["calls"] == 3
    assert set(summary["by_email"]) == {"lena@test.local", "anonymous", "system"}
    csv_response = anon_client.get("/api/costs.csv")
    assert csv_response.headers["content-type"].startswith("text/csv")
    assert "lena@test.local" in csv_response.text
    assert anon_client.get("/api/costs?month=kaputt").status_code == 400


def test_user_sees_only_own_costs(anon_client):
    _record_cost("ask", "lena@test.local")
    _record_cost("tts", "other@test.local")
    login(anon_client, "lena@test.local", users.QUELLEN_PFLEGER)

    mine = anon_client.get("/api/costs/mine").json()

    assert mine["total"]["calls"] == 1
    assert list(mine["by_email"]) == ["lena@test.local"]
    assert "other@test.local" not in anon_client.get("/api/costs/mine.csv").text
    assert anon_client.get("/api/costs").status_code == 403


def test_my_costs_require_login(anon_client):
    assert anon_client.get("/api/costs/mine").status_code == 401


def test_logged_in_speech_cost_is_attributed_to_account(anon_client, monkeypatch):
    monkeypatch.setattr(tts, "synthesize_speech", lambda text, lang="de", speaking_rate=1.0: b"mp3")
    login(anon_client, "lena@test.local", users.QUELLEN_PFLEGER)

    anon_client.post("/api/speech", json={"text": "Hallo"})

    (entry,) = usage.list_entries()
    assert entry["email"] == "lena@test.local"


def test_costs_history_for_admin_and_own_account(anon_client):
    _record_cost("ask", "lena@test.local")
    _record_cost("ask")
    login(anon_client, "lena@test.local", users.QUELLEN_PFLEGER)

    mine = anon_client.get("/api/costs/mine/history").json()
    assert len(mine) == 12 and mine[-1]["calls"] == 1
    assert anon_client.get("/api/costs/history").status_code == 403


def test_costs_history_admin_sees_all(anon_client):
    _record_cost("ask", "lena@test.local")
    _record_cost("ask")
    login(anon_client, "root@test.local", users.SYSTEM_ADMIN)

    history = anon_client.get("/api/costs/history").json()
    assert history[-1]["calls"] == 2 and history[-1]["by_channel"]["ask"] > 0


# --- Idee 8d1b69dd: EPUB-Upload, Reindex, Restricted-Schutz ------------------


def _fake_epub(monkeypatch, text="# Kapitel\n\nInhalt."):
    monkeypatch.setattr(
        extraction,
        "extract_epub",
        lambda data: {"title": "Buch", "authors": ["Autor"], "date": "2020", "text": text, "extracted": True},
    )


def test_extract_epub_upload_returns_fields_without_staging(client, monkeypatch):
    _fake_epub(monkeypatch)
    response = client.post(
        "/api/extract-epub-upload",
        files={"file": ("b.epub", b"PK fake", "application/epub+zip")},
    )
    assert response.status_code == 200
    data = response.json()
    assert data["title"] == "Buch" and data["text"].startswith("# Kapitel")
    assert data["extracted"] is True
    assert data["upload_id"] is None
    assert not (main_module.PDF_UPLOAD_STAGING_DIR).exists()


def test_extract_epub_upload_anonymous_and_without_role_forbidden(client, anon_client, monkeypatch):
    _fake_epub(monkeypatch)
    files = {"file": ("b.epub", b"PK fake", "application/epub+zip")}
    assert anon_client.post("/api/extract-epub-upload", files=files).status_code == 403
    other = TestClient(main_module.app)
    login(other, "ohne.rolle@test.local")
    assert other.post("/api/extract-epub-upload", files=files).status_code == 403


def test_extract_epub_upload_has_large_body_limit(client, monkeypatch):
    _fake_epub(monkeypatch)
    assert main_module.REQUEST_BODY_LIMITS["/api/extract-epub-upload"] == 200 * 1024 * 1024
    big = b"x" * (main_module.REQUEST_BODY_DEFAULT_LIMIT + 1)
    # über Standardgrenze, unter Upload-Grenze: nicht 413
    r = client.post("/api/extract-epub-upload", files={"file": ("b.epub", big)})
    assert r.status_code == 200
    # über der Upload-Grenze: 413
    r = client.post(
        "/api/extract-epub-upload",
        content=b"x",
        headers={"Content-Length": str(200 * 1024 * 1024 + 1), "Content-Type": "multipart/form-data; boundary=x"},
    )
    assert r.status_code == 413


@pytest.fixture
def embed_calls(monkeypatch):
    calls = []

    def fake(texts):
        calls.append(list(texts))
        return [[1.0, 0.0] for _ in texts]

    monkeypatch.setattr(embeddings, "embed_passages", fake)
    return calls


def _seed_sources(client, n=2):
    ids = []
    for i in range(n):
        r = client.post("/api/sources", json={"title": f"Q{i}", "text": f"# Kapitel {i}\n\nText {i}."})
        ids.append(r.json()["id"])
    return ids


def test_reindex_only_changed_skips_unchanged_and_embeds_zero_chunk_sources(client, embed_calls):
    ids = _seed_sources(client, 2)
    # Quelle 0: Chunks stimmen; Quelle 1: Index veraltet (anderer Chunk-Text)
    vectorstore.delete_source_chunks(ids[1])
    vectorstore.add_chunks([f"{ids[1]}::0"], ["alter Zuschnitt"], [[1.0, 0.0]],
                           [{"source_id": ids[1], "position": 0, "title": "Q1", "date": "", "url": "", "listen_url": ""}])
    embed_calls.clear()

    main_module._reindex_all_sources(only_changed=True)

    assert len(embed_calls) == 1  # nur Quelle 1
    assert vectorstore.get_source_chunk_texts(ids[1]) == ["# Kapitel 1\n\nText 1."]
    # zweiter Lauf: nichts mehr zu tun
    embed_calls.clear()
    main_module._reindex_all_sources(only_changed=True)
    assert embed_calls == []


def test_reindex_only_changed_drops_toc_from_index_keeps_text(client, embed_calls):
    toc = "\n".join(f"Kapitel {i} über ein Thema {10 + 4 * i}" for i in range(8))
    body = "\n".join(f"Fließtext Zeile {i} mit etwas Inhalt." for i in range(40))
    text = f"Titel\n\nInhalt\n{toc}\n\n# Erstes Kapitel\n{body}"
    sid = client.post("/api/sources", json={"title": "Buch", "text": text}).json()["id"]
    # Altstand im Index: Verzeichnis steckt noch in den Chunks
    vectorstore.delete_source_chunks(sid)
    vectorstore.add_chunks([f"{sid}::0"], [text], [[1.0, 0.0]],
                           [{"source_id": sid, "position": 0, "title": "Buch", "date": "", "url": "", "listen_url": ""}])
    embed_calls.clear()

    main_module._reindex_all_sources(only_changed=True)

    assert len(embed_calls) == 1
    assert "Kapitel 3 über ein Thema" not in "\n".join(vectorstore.get_source_chunk_texts(sid))
    assert main_module._load_sources()[sid]["text"] == text
    embed_calls.clear()
    main_module._reindex_all_sources(only_changed=True)
    assert embed_calls == []


def test_reindex_only_changed_treats_zero_chunks_as_changed(client, embed_calls):
    ids = _seed_sources(client, 1)
    vectorstore.delete_source_chunks(ids[0])
    embed_calls.clear()
    main_module._reindex_all_sources(only_changed=True)
    assert len(embed_calls) == 1
    assert vectorstore.get_source_chunk_texts(ids[0])


def test_reindex_updates_chunk_count(client, embed_calls):
    ids = _seed_sources(client, 1)
    sources = main_module._load_sources()
    sources[ids[0]]["chunk_count"] = 99
    main_module._save_sources(sources)
    main_module._reindex_all_sources()
    assert main_module._load_sources()[ids[0]]["chunk_count"] == 1


def test_reindex_does_not_overwrite_text_changed_meanwhile(client, monkeypatch):
    ids = _seed_sources(client, 1)

    def embed_and_edit(texts):
        sources = main_module._load_sources()
        sources[ids[0]]["text"] = "# Neu\n\nWährend des Laufs geändert."
        main_module._save_sources(sources)
        return [[1.0, 0.0] for _ in texts]

    monkeypatch.setattr(embeddings, "embed_passages", embed_and_edit)
    before = vectorstore.get_source_chunk_texts(ids[0])
    main_module._reindex_all_sources()
    assert vectorstore.get_source_chunk_texts(ids[0]) == before  # nicht überschrieben
    assert main_module._load_sources()[ids[0]]["text"].startswith("# Neu")


def test_reindex_skips_soft_deleted_source(client, embed_calls):
    ids = _seed_sources(client, 1)
    sources = main_module._load_sources()
    sources[ids[0]]["deleted_at"] = "2026-01-01T00:00:00+00:00"
    main_module._save_sources(sources)
    vectorstore.delete_source_chunks(ids[0])
    embed_calls.clear()
    main_module._reindex_all_sources(only_changed=True)
    assert embed_calls == []
    assert vectorstore.get_source_chunk_texts(ids[0]) == []


def test_reindex_continues_after_broken_source(client, monkeypatch):
    ids = _seed_sources(client, 2)
    real = embeddings.embed_passages
    state = {"n": 0}

    def flaky(texts):
        state["n"] += 1
        if state["n"] == 1:
            raise RuntimeError("kaputt")
        return real(texts)

    monkeypatch.setattr(embeddings, "embed_passages", flaky)
    main_module._reindex_all_sources()
    assert state["n"] == 2  # zweite Quelle wurde trotzdem versucht


def test_startup_reindex_runs_once_and_skips_when_lock_held(client, embed_calls, monkeypatch, tmp_path):
    import fcntl

    ids = _seed_sources(client, 1)
    vectorstore.delete_source_chunks(ids[0])
    embed_calls.clear()

    held = open(tmp_path / "reindex.lock", "w")
    fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
    main_module._startup_reindex(delay=0)
    assert embed_calls == []  # fremde Sperre -> ausgelassen
    held.close()

    main_module._startup_reindex(delay=0)
    assert len(embed_calls) == 1
    main_module._startup_reindex(delay=0)
    assert len(embed_calls) == 1  # idempotent


def test_highlight_finds_quote_in_follow_up_chunk_with_heading_prefix():
    doc = "# Kapitel Eins\nTeams entscheiden selbst, wie sie arbeiten."
    assert main_module._find_quote_span(doc, "Teams entscheiden selbst") == "Teams entscheiden selbst"


def _restricted_ask_setup(client, monkeypatch):
    client.post(
        "/api/sources",
        json={
            "title": "Buch",
            "text": "Erster Satz des Buchs. Der geheime Belegsatz steht hier. Weiterer Buchtext folgt.",
            "restricted": True,
        },
    )
    monkeypatch.setattr(
        llm,
        "stream_answer_question",
        lambda *a, **k: iter(["Antwort [1].\n---QUOTES---\n[1]: \"Der geheime Belegsatz steht hier.\"\n"]),
    )


def test_restricted_source_ask_truncates_excerpt_for_anonymous(client, anon_client, monkeypatch):
    _restricted_ask_setup(client, monkeypatch)
    response = anon_client.post("/api/ask", json={"question": "Frage?"})
    events = [json.loads(l) for l in response.text.split("\n") if l.strip()]
    early = next(e for e in events if e["type"] == "sources")["sources"][0]
    done = next(e for e in events if e["type"] == "done")["sources"][0]
    assert "Erster Satz" not in early["text"] and "Weiterer" not in early["text"]
    assert "Erster Satz" not in done["text"] and "Weiterer" not in done["text"]
    assert done["text"] == "Der geheime Belegsatz steht hier."
    assert done["highlighted_texts"] == ["Der geheime Belegsatz steht hier."]


def test_restricted_source_ask_full_chunk_for_pfleger(client, monkeypatch):
    _restricted_ask_setup(client, monkeypatch)
    response = client.post("/api/ask", json={"question": "Frage?"})
    done = ask_result(response)["sources"][0]
    assert "Erster Satz" in done["text"] and "Weiterer Buchtext" in done["text"]


def test_unrestricted_source_ask_keeps_full_chunk_for_anonymous(client, anon_client, monkeypatch):
    client.post("/api/sources", json={"title": "Offen", "text": "Erster Satz. Zweiter Satz. Dritter Satz."})
    response = anon_client.post("/api/ask", json={"question": "Frage?"})
    done = ask_result(response)["sources"][0]
    assert done["text"] == "Erster Satz. Zweiter Satz. Dritter Satz."


def _ref(text, highlights):
    from app.models import ChunkRef
    return ChunkRef(chunk_id="c", source_id="s", title="T", position=0, text=text, highlighted_texts=highlights)


def test_redact_restricted_refs_caps_length_without_sentence_punctuation():
    chunk = " ".join(f"wort{i}" for i in range(2000))  # kein Satzzeichen: "ein Satz"
    out = main_module._redact_restricted_refs([_ref(chunk, [chunk])], {"s": {"restricted": True}}, False)[0]
    assert len(out.text) <= 301


def test_redact_restricted_refs_keeps_at_most_two_passages():
    hl = [f"Stelle {i}." for i in range(6)]
    out = main_module._redact_restricted_refs([_ref("x " * 500, hl)], {"s": {"restricted": True}}, False)[0]
    assert out.text == "Stelle 0. … Stelle 1."


def test_redact_restricted_refs_cap_applies_per_passage():
    hl = ["a" * 1000, "b" * 1000]
    out = main_module._redact_restricted_refs([_ref("x", hl)], {"s": {"restricted": True}}, False)[0]
    assert len(out.text) <= 2 * 301 + 3
    assert out.text.count("a") == 300 and out.text.count("b") == 300


def test_redact_restricted_refs_leaves_pfleger_and_open_sources_alone():
    full = "Voller Chunk. " * 50
    assert main_module._redact_restricted_refs([_ref(full, ["x"])], {"s": {"restricted": True}}, True)[0].text == full
    assert main_module._redact_restricted_refs([_ref(full, ["x"])], {"s": {}}, False)[0].text == full


def test_reindex_uses_current_metadata_when_title_changed_meanwhile(client, monkeypatch):
    ids = _seed_sources(client, 1)

    def embed_and_rename(texts):
        sources = main_module._load_sources()
        sources[ids[0]]["title"] = "Neuer Titel"
        main_module._save_sources(sources)
        return [[1.0, 0.0] for _ in texts]

    monkeypatch.setattr(embeddings, "embed_passages", embed_and_rename)
    main_module._reindex_all_sources()
    metas = vectorstore._get_collection().get(where={"source_id": ids[0]})["metadatas"]
    assert {m["title"] for m in metas} == {"Neuer Titel"}


def test_manual_reindex_conflicts_when_lock_held(client, embed_calls, tmp_path):
    import fcntl

    _seed_sources(client, 1)
    held = open(tmp_path / "reindex.lock", "w")
    fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
    en = client.post("/api/admin/reindex-sources", headers={"X-Lang": "en"})
    de = client.post("/api/admin/reindex-sources", headers={"X-Lang": "de"})
    assert en.status_code == de.status_code == 409
    assert en.json()["detail"] != de.json()["detail"]
    held.close()
    assert client.post("/api/admin/reindex-sources").status_code == 200


def test_startup_reindex_logs_count_from_run(client, embed_calls, caplog):
    import logging

    ids = _seed_sources(client, 2)
    vectorstore.delete_source_chunks(ids[0])
    with caplog.at_level(logging.INFO):
        main_module._startup_reindex(delay=0)
    assert any("1 Quellen" in r.getMessage() for r in caplog.records)


def test_ask_still_answers_when_question_log_cannot_be_written(client, monkeypatch):
    monkeypatch.setattr(main_module, "IS_DEV_ENVIRONMENT", False)
    monkeypatch.setattr(llm, "stream_answer_question", lambda *a, **k: iter(["Eine Antwort."]))

    def full_disk(entries):
        raise OSError("No space left on device")

    monkeypatch.setattr(question_log, "_save", full_disk)
    client.post("/api/sources", json={"title": "Q", "text": "Text."})

    res = client.post("/api/ask", json={"question": "Frage?", "is_first_message": True, "conversation_id": CID})

    assert res.status_code == 200
    assert '"type": "answer"' in res.text or '"type":"answer"' in res.text
    assert '"type": "error"' not in res.text and '"type":"error"' not in res.text


def test_feedback_on_repeated_question_lands_in_entry_with_matching_answer(client, monkeypatch):
    monkeypatch.setattr(main_module, "IS_DEV_ENVIRONMENT", False)
    first = question_log.log_question("Gleiche Frage", CID)
    question_log.set_answer(first, "Antwort eins.")
    second = question_log.log_question("Gleiche Frage", CID, first=False)
    question_log.set_answer(second, "Antwort zwei.")

    client.post(
        "/api/answer-feedback",
        json={"question": "Gleiche Frage", "answer": "Antwort eins.", "feedback": "bad", "conversation_id": CID},
    )

    by_id = {e["id"]: e for e in question_log.list_entries()}
    assert by_id[first]["feedback"] == "bad"
    assert "feedback" not in by_id[second]


def test_ask_does_not_log_system_admins_follow_up_with_conversation_id(anon_client, monkeypatch):
    login(anon_client, "admin@test.local", users.SYSTEM_ADMIN)
    monkeypatch.setattr(main_module, "IS_DEV_ENVIRONMENT", False)

    anon_client.post("/api/ask", json={"question": "Folge des Admins", "is_first_message": False, "conversation_id": CID})

    assert question_log.list_entries() == []


# --- Bildleiste aus Web- und PDF-Quellen (Idee ff895248) -----------------------

_IMG_TEXT = "# Titel\n\nDer erste Absatz handelt vom Hof.\n\nDer zweite Absatz handelt von Teams."
_IMG_ANCHOR = "Der zweite Absatz handelt von Teams."
_IMG_WEB = {"kind": "url", "url": "https://img.example.org/a.jpg", "alt": "Ein Bild", "anchor": _IMG_ANCHOR}


def _chunk_image_lists(source_id):
    metas = vectorstore._get_collection().get(where={"source_id": source_id})["metadatas"]
    metas = sorted(metas, key=lambda m: m["position"])
    return [json.loads(m["images_json"]) if m.get("images_json") else [] for m in metas]


def _import_web_with_images(client, monkeypatch, url="https://example.org/artikel", images=None, text=_IMG_TEXT, **extra):
    images = [_IMG_WEB] if images is None else images
    monkeypatch.setattr(
        extraction,
        "extract_from_url",
        lambda u: {"title": "T", "authors": [], "date": "", "text": text, "extracted": True, "images": images},
    )
    monkeypatch.setattr(extraction, "looks_like_audio", lambda u: False)
    monkeypatch.setattr(extraction, "looks_like_pdf", lambda u: False)
    token = client.post("/api/extract-url", json={"url": url}).json().get("image_token")
    body = {"title": "T", "text": text, "url": url, "image_token": token, **extra}
    response = client.post("/api/sources", json=body)
    assert response.status_code == 200, response.text
    return response.json()["id"], token


def test_extract_url_stages_web_images_and_returns_token(client, monkeypatch, tmp_path):
    monkeypatch.setattr(
        extraction,
        "extract_from_url",
        lambda u: {"title": "T", "authors": [], "date": "", "text": _IMG_TEXT, "extracted": True, "images": [_IMG_WEB]},
    )
    monkeypatch.setattr(extraction, "looks_like_audio", lambda u: False)
    monkeypatch.setattr(extraction, "looks_like_pdf", lambda u: False)

    data = client.post("/api/extract-url", json={"url": "https://example.org/artikel"}).json()

    assert "images" not in data
    staged = json.loads((tmp_path / "image_staging" / f"{data['image_token']}.json").read_text())
    assert staged == {"url": "https://example.org/artikel", "images": [_IMG_WEB]}


def test_extract_url_without_images_still_stages_empty_list_for_checked_marker(client, monkeypatch, tmp_path):
    monkeypatch.setattr(
        extraction,
        "extract_from_url",
        lambda u: {"title": "T", "authors": [], "date": "", "text": "Text.", "extracted": True},
    )
    monkeypatch.setattr(extraction, "looks_like_audio", lambda u: False)

    token = client.post("/api/extract-url", json={"url": "https://example.org/x"}).json().get("image_token")

    assert json.loads((tmp_path / "image_staging" / f"{token}.json").read_text())["images"] == []


def test_add_source_from_page_without_images_is_marked_checked(client, monkeypatch):
    # L6: sonst ruft jeder Admin-Reindex diese Seite erneut ab.
    source_id, _ = _import_web_with_images(client, monkeypatch, images=[])

    entry = main_module._load_sources()[source_id]
    assert entry["images"] == [] and entry["images_checked_at"]


def test_add_source_stores_staged_images_in_entry_and_chunk_metadata(client, monkeypatch):
    source_id, _ = _import_web_with_images(client, monkeypatch)

    entry = main_module._load_sources()[source_id]
    assert [i["url"] for i in entry["images"]] == ["https://img.example.org/a.jpg"]
    assert entry["images_checked_at"]
    assert _chunk_image_lists(source_id) == [
        [{"kind": "url", "url": "https://img.example.org/a.jpg", "alt": "Ein Bild", "page": None}]
    ]


def test_add_source_ignores_staged_images_of_other_url(client, monkeypatch):
    monkeypatch.setattr(
        extraction,
        "extract_from_url",
        lambda u: {"title": "T", "authors": [], "date": "", "text": _IMG_TEXT, "extracted": True, "images": [_IMG_WEB]},
    )
    monkeypatch.setattr(extraction, "looks_like_audio", lambda u: False)
    monkeypatch.setattr(extraction, "looks_like_pdf", lambda u: False)
    token = client.post("/api/extract-url", json={"url": "https://example.org/artikel"}).json()["image_token"]

    response = client.post(
        "/api/sources",
        json={"title": "T", "text": _IMG_TEXT, "url": "https://example.org/andere-seite", "image_token": token},
    )

    entry = main_module._load_sources()[response.json()["id"]]
    assert not entry.get("images")
    assert _chunk_image_lists(entry["id"]) == [[]]


def test_add_source_ignores_images_sent_in_body(client):
    body = {"title": "T", "text": _IMG_TEXT, "url": "https://example.org/x", "images": [_IMG_WEB]}
    response = client.post("/api/sources", json=body)

    entry = main_module._load_sources()[response.json()["id"]]
    assert not entry.get("images")
    assert _chunk_image_lists(entry["id"]) == [[]]


def test_add_source_pdf_upload_creates_local_webp_images(client, monkeypatch, tmp_path):
    from tests.test_extraction import _PAGE_TEXT, _pdf_with_images, _png

    pdf = _pdf_with_images([(_PAGE_TEXT, [(_png((1200, 900)), (200, 150))])])
    (tmp_path / "pdf_uploads").mkdir()
    upload_id = str(uuid.uuid4())
    (tmp_path / "pdf_uploads" / f"{upload_id}.pdf").write_bytes(pdf)

    response = client.post("/api/sources", json={"title": "PDF", "text": _PAGE_TEXT, "pdf_upload_id": upload_id})

    source_id = response.json()["id"]
    entry = main_module._load_sources()[source_id]
    assert len(entry["images"]) == 1 and entry["images"][0]["kind"] == "file" and entry["images"][0]["page"] == 1
    assert (tmp_path / "source_images" / source_id / entry["images"][0]["file"]).is_file()
    chunk_images = _chunk_image_lists(source_id)[0]
    assert chunk_images == [{"kind": "file", "file": entry["images"][0]["file"], "alt": "", "page": 1}]


def _put_image(tmp_path, source_id):
    from PIL import Image

    from app import source_images

    buf = __import__("io").BytesIO()
    Image.new("RGB", (40, 30), (1, 2, 3)).save(buf, format="PNG")
    return source_images.store_images(tmp_path / "source_images", source_id, [{"data": buf.getvalue(), "page": 1, "anchor": "x"}])[0]["file"]


def test_image_endpoint_serves_webp_with_headers(client, anon_client, tmp_path):
    source_id = client.post("/api/sources", json={"title": "T", "text": "Text."}).json()["id"]
    name = _put_image(tmp_path, source_id)

    response = anon_client.get(f"/api/sources/{source_id}/images/{name}")

    assert response.status_code == 200
    assert response.headers["content-type"] == "image/webp"
    assert response.headers["x-content-type-options"] == "nosniff"
    assert "private" in response.headers["cache-control"] and "max-age=604800" in response.headers["cache-control"]


def test_image_endpoint_rejects_traversal_bad_names_and_unknown_sources(client, anon_client, tmp_path):
    source_id = client.post("/api/sources", json={"title": "T", "text": "Text."}).json()["id"]
    name = _put_image(tmp_path, source_id)

    for path in (
        f"/api/sources/x/images/../pdfs/x.pdf",
        f"/api/sources/{source_id}/images/..%2Fpdfs%2Fx.pdf",
        f"/api/sources/{source_id}/images/{'0' * 32}.webp",
        f"/api/sources/{source_id}/images/{name[:-5]}.png",
        f"/api/sources/{source_id}/images/{name.upper()}",
        f"/api/sources/..%2F{source_id}/images/{name}",
        f"/api/sources/{uuid.uuid4()}/images/{name}",
    ):
        assert anon_client.get(path).status_code == 404, path


def test_image_endpoint_404_for_deleted_source(client, anon_client, tmp_path):
    source_id = client.post("/api/sources", json={"title": "T", "text": "Text."}).json()["id"]
    name = _put_image(tmp_path, source_id)
    client.delete(f"/api/sources/{source_id}")

    assert anon_client.get(f"/api/sources/{source_id}/images/{name}").status_code == 404


def test_edit_keeps_images_in_entry_and_chunks(client, monkeypatch):
    source_id, _ = _import_web_with_images(client, monkeypatch)
    before = main_module._load_sources()[source_id]["images"]

    client.put(f"/api/sources/{source_id}", json={"title": "Neuer Titel", "text": _IMG_TEXT, "url": "https://example.org/artikel"})

    assert main_module._load_sources()[source_id]["images"] == before
    assert _chunk_image_lists(source_id)[0][0]["url"] == "https://img.example.org/a.jpg"


def test_revert_text_change_keeps_images(client, monkeypatch):
    source_id, _ = _import_web_with_images(client, monkeypatch)
    client.put(f"/api/sources/{source_id}", json={"title": "T", "text": _IMG_TEXT + " Mehr.", "url": "https://example.org/artikel"})
    entry = next(e for e in client.get("/api/audit-log").json() if e["action"] == "source_updated")

    assert client.post(f"/api/audit-log/{entry['id']}/revert").status_code == 200

    assert main_module._load_sources()[source_id]["images"][0]["url"] == "https://img.example.org/a.jpg"
    assert _chunk_image_lists(source_id)[0][0]["url"] == "https://img.example.org/a.jpg"


def test_restore_deleted_source_keeps_images(client, monkeypatch):
    source_id, _ = _import_web_with_images(client, monkeypatch)
    client.delete(f"/api/sources/{source_id}")
    entry = next(e for e in client.get("/api/audit-log").json() if e["action"] == "source_deleted")

    assert client.post(f"/api/audit-log/{entry['id']}/revert").status_code == 200

    assert _chunk_image_lists(source_id)[0][0]["url"] == "https://img.example.org/a.jpg"


def test_reindex_keeps_images(client, monkeypatch):
    source_id, _ = _import_web_with_images(client, monkeypatch)
    vectorstore.delete_source_chunks(source_id)

    main_module._reindex_all_sources()

    assert _chunk_image_lists(source_id)[0][0]["url"] == "https://img.example.org/a.jpg"


# --- Bilder nachladen ---


def _hand_curated(source_id, url="https://example.org/alt"):
    sources = main_module._load_sources()
    sources[source_id].update(
        {
            "url": url,
            "summary_de": "Von Hand geschrieben.",
            "summary_ai_generated_de": False,
            "key_terms_de": ["Hand"],
            "key_terms_ai_generated_de": False,
        }
    )
    main_module._save_sources(sources)


def _forbid_ai(monkeypatch):
    def boom(*a, **k):
        raise AssertionError("KI-Aufruf beim Bild-Nachladen")

    monkeypatch.setattr(summarization, "generate_bilingual_summary", boom)
    monkeypatch.setattr(main_module, "_generate_summary_with_retries", boom)
    monkeypatch.setattr(main_module, "_register_all_terms", boom)


def test_backfill_images_leaves_text_summary_terms_and_flags_untouched(client, monkeypatch):
    source_id = client.post("/api/sources", json={"title": "Alt", "text": _IMG_TEXT}).json()["id"]
    _hand_curated(source_id)
    before = main_module._load_sources()[source_id]
    monkeypatch.setattr(
        extraction,
        "extract_from_url",
        lambda u: {"title": "x", "authors": [], "date": "", "text": _IMG_TEXT, "extracted": True, "images": [_IMG_WEB]},
    )
    _forbid_ai(monkeypatch)

    assert main_module._backfill_images(source_id) is True

    after = main_module._load_sources()[source_id]
    assert [i["url"] for i in after["images"]] == ["https://img.example.org/a.jpg"]
    assert after["images_checked_at"]
    changed = {k for k in set(before) | set(after) if before.get(k) != after.get(k)}
    assert changed == {"images", "images_checked_at"}
    assert json.dumps(after["text"]) == json.dumps(before["text"])
    assert _chunk_image_lists(source_id)[0][0]["url"] == "https://img.example.org/a.jpg"


def test_reindex_without_parameter_fetches_nothing(client, monkeypatch):
    source_id = client.post("/api/sources", json={"title": "Alt", "text": _IMG_TEXT}).json()["id"]
    _hand_curated(source_id)

    def boom(u):
        raise AssertionError("Abruf ohne fetch_missing_images")

    monkeypatch.setattr(extraction, "extract_from_url", boom)

    main_module._reindex_all_sources()
    main_module._reindex_all_sources(only_changed=True)

    assert "images_checked_at" not in main_module._load_sources()[source_id]


def test_reindex_with_fetch_missing_images_backfills_once(client, monkeypatch):
    source_id = client.post("/api/sources", json={"title": "Alt", "text": _IMG_TEXT}).json()["id"]
    _hand_curated(source_id)
    calls = []

    def fake(u):
        calls.append(u)
        return {"title": "x", "authors": [], "date": "", "text": _IMG_TEXT, "extracted": True, "images": [_IMG_WEB]}

    monkeypatch.setattr(extraction, "extract_from_url", fake)
    _forbid_ai(monkeypatch)

    main_module._reindex_all_sources(fetch_missing_images=True)
    main_module._reindex_all_sources(fetch_missing_images=True)

    assert calls == ["https://example.org/alt"]
    assert _chunk_image_lists(source_id)[0][0]["url"] == "https://img.example.org/a.jpg"


def test_backfill_failure_sets_nothing_and_next_run_retries(client, monkeypatch):
    source_id = client.post("/api/sources", json={"title": "Alt", "text": _IMG_TEXT}).json()["id"]
    _hand_curated(source_id)
    monkeypatch.setattr(
        extraction, "extract_from_url", lambda u: {"title": "", "authors": [], "date": "", "text": "", "extracted": False}
    )

    assert main_module._backfill_images(source_id) is False

    entry = main_module._load_sources()[source_id]
    assert "images_checked_at" not in entry and not entry.get("images")
    monkeypatch.setattr(
        extraction,
        "extract_from_url",
        lambda u: {"title": "x", "authors": [], "date": "", "text": _IMG_TEXT, "extracted": True, "images": []},
    )
    assert main_module._backfill_images(source_id) is True
    assert main_module._load_sources()[source_id]["images_checked_at"]


def test_backfill_reads_pdf_file_instead_of_url(client, monkeypatch, tmp_path):
    from tests.test_extraction import _PAGE_TEXT, _pdf_with_images, _png

    source_id = client.post("/api/sources", json={"title": "PDF", "text": _PAGE_TEXT}).json()["id"]
    _hand_curated(source_id, url="https://example.org/buch.pdf")
    (tmp_path / "pdfs").mkdir(exist_ok=True)
    (tmp_path / "pdfs" / f"{source_id}.pdf").write_bytes(_pdf_with_images([(_PAGE_TEXT, [(_png((1200, 900)), (200, 150))])]))

    def boom(u):
        raise AssertionError("URL abgerufen, obwohl PDF-Datei vorliegt")

    monkeypatch.setattr(extraction, "extract_from_url", boom)
    _forbid_ai(monkeypatch)

    assert main_module._backfill_images(source_id) is True

    entry = main_module._load_sources()[source_id]
    assert entry["images"][0]["kind"] == "file" and entry["images"][0]["page"] == 1
    assert (tmp_path / "source_images" / source_id / entry["images"][0]["file"]).is_file()


def test_backfill_skips_youtube_and_audio(client, monkeypatch):
    yt = client.post("/api/sources", json={"title": "YT", "text": "Transkript."}).json()["id"]
    _hand_curated(yt, url="https://www.youtube.com/watch?v=abcdefghijk")

    def boom(u):
        raise AssertionError("Abruf")

    monkeypatch.setattr(extraction, "extract_from_url", boom)
    monkeypatch.setattr(extraction, "looks_like_audio", lambda u: False)

    assert main_module._backfill_images(yt) is False


def test_admin_reindex_endpoint_enables_image_backfill(client, monkeypatch):
    calls = []
    monkeypatch.setattr(main_module, "_reindex_all_sources", lambda **kw: calls.append(kw))

    assert client.post("/api/admin/reindex-sources").status_code == 200

    assert calls == [{"only_changed": False, "fetch_missing_images": True}]


def test_startup_reindex_does_not_fetch_images(client, monkeypatch):
    calls = []
    monkeypatch.setattr(main_module, "_reindex_all_sources", lambda **kw: calls.append(kw) or 0)

    main_module._startup_reindex(delay=0)

    assert calls and not any(c.get("fetch_missing_images") for c in calls)


# --- Antwort: ChunkRef.images ---


def _seed_image_chunks(client, images_per_chunk, restricted=False, title="Q"):
    """Legt eine Quelle mit einem Chunk je Eintrag an; Bilder je Chunk als images_json."""
    source_id = client.post("/api/sources", json={"title": title, "text": "x.", "restricted": restricted}).json()["id"]
    vectorstore.delete_source_chunks(source_id)
    ids = [f"{source_id}::{i}" for i in range(len(images_per_chunk))]
    metas = []
    for i, imgs in enumerate(images_per_chunk):
        meta = {"source_id": source_id, "title": title, "date": "", "url": "https://example.org/q", "listen_url": "", "position": i}
        if imgs is not None:
            meta["images_json"] = imgs if isinstance(imgs, str) else json.dumps(imgs)
        metas.append(meta)
    vectorstore.add_chunks(ids, [f"Chunk {i}" for i in range(len(ids))], [[1.0, 0.0]] * len(ids), metas)
    return source_id


def _ask_events(client, monkeypatch, **kw):
    monkeypatch.setattr(llm, "stream_answer_question", lambda *a, **k: iter(["Antwort [1]."]))
    response = client.post("/api/ask", json={"question": "Frage?", **kw})
    return [json.loads(line) for line in response.text.split("\n") if line.strip()]


def test_ask_returns_images_in_sources_and_done_events(client, monkeypatch):
    name = "a" * 32 + ".webp"
    source_id = _seed_image_chunks(
        client,
        [[
            {"kind": "url", "url": "https://img.example.org/a.jpg", "alt": "Web", "page": None},
            {"kind": "file", "file": name, "alt": "", "page": 4},
        ]],
    )

    events = _ask_events(client, monkeypatch)

    expected = [
        {"src": "https://img.example.org/a.jpg", "alt": "Web", "page": None},
        {"src": f"/api/sources/{source_id}/images/{name}", "alt": "", "page": 4},
    ]
    assert next(e for e in events if e["type"] == "sources")["sources"][0]["images"] == expected
    assert next(e for e in events if e["type"] == "done")["sources"][0]["images"] == expected


def test_ask_missing_or_broken_images_field_gives_empty_list(client, monkeypatch):
    _seed_image_chunks(client, [None, "{kaputt", json.dumps([{"kind": "url", "url": "javascript:alert(1)"}, {"kind": "file", "file": "../x"}, 5, {"kind": "x"}])])

    events = _ask_events(client, monkeypatch, top_k=5)

    refs = next(e for e in events if e["type"] == "done")["sources"]
    assert len(refs) == 3 and all(r["images"] == [] for r in refs)


def test_ask_restricted_source_returns_exactly_one_image_over_all_refs(client, monkeypatch):
    imgs = lambda n: [{"kind": "url", "url": f"https://img.example.org/{n}-{k}.jpg", "alt": "", "page": None} for k in range(2)]
    _seed_image_chunks(client, [imgs(0), imgs(1), imgs(2)], restricted=True)

    events = _ask_events(client, monkeypatch, top_k=5)

    refs = next(e for e in events if e["type"] == "done")["sources"]
    assert len(refs) == 3
    assert sum(len(r["images"]) for r in refs) == 1


def test_ask_open_source_keeps_all_images(client, monkeypatch):
    imgs = lambda n: [{"kind": "url", "url": f"https://img.example.org/{n}.jpg", "alt": "", "page": None}]
    _seed_image_chunks(client, [imgs(0), imgs(1), imgs(2)])

    refs = next(e for e in _ask_events(client, monkeypatch, top_k=5) if e["type"] == "done")["sources"]

    assert sum(len(r["images"]) for r in refs) == 3


def test_ask_web_fallback_refs_have_no_images():
    from app.models import ChunkRef

    ref = ChunkRef(chunk_id="w", source_id="p", title="T", position=0, text="t", is_web_fallback=True)
    main_module._apply_chunk_images([ref], [{"source_id": "p", "images_json": json.dumps([{"kind": "url", "url": "https://i.example.org/a.jpg"}])}])

    assert ref.images == []


def test_ask_prompt_contains_no_image_url(client, monkeypatch):
    # Idee fe44f080: Alt-Text und Dateiname dürfen in den Prompt, die URL nie.
    _seed_image_chunks(client, [[{"kind": "url", "url": "https://img.example.org/geheim-bild.jpg", "alt": "Bildtext", "page": None}]])
    captured = []

    def fake_stream(question, chunks, **kwargs):
        captured.append(llm._build_context(chunks, "de", None))
        return iter(["Antwort [1]."])

    monkeypatch.setattr(llm, "stream_answer_question", fake_stream)
    client.post("/api/ask", json={"question": "Frage?"})

    assert "[bild:1.1] „Bildtext“ (Datei: geheim-bild.jpg)" in captured[0]
    assert "https://" not in captured[0].split("Bilder:")[1]


# --- Handoff ---


def test_handoff_replaces_injected_images_by_chunk_id(client, monkeypatch):
    source_id = _seed_image_chunks(client, [[{"kind": "url", "url": "https://img.example.org/echt.jpg", "alt": "Echt", "page": None}]])
    turn = {
        "question": "F?",
        "answer": "A.",
        "sources": [
            {
                "chunk_id": f"{source_id}::0", "source_id": source_id, "title": "Q", "position": 0, "text": "Chunk 0",
                "images": [{"src": "https://boese.example.net/x.png", "alt": "Böse", "page": None}],
            },
            {
                "chunk_id": "erfunden::0", "source_id": "erfunden", "title": "Fake", "position": 0, "text": "t",
                "images": [{"src": "https://boese.example.net/y.png", "alt": "Böse", "page": None}],
            },
        ],
    }
    token = client.post("/api/conversation-handoff", json={"history": [turn]}).json()["token"]

    sources = client.get(f"/api/conversation-handoff/{token}").json()["history"][0]["sources"]

    assert sources[0]["images"] == [{"src": "https://img.example.org/echt.jpg", "alt": "Echt", "page": None}]
    assert sources[1]["images"] == []


def test_handoff_applies_restricted_limit_and_sanitizes_urls(client, monkeypatch):
    imgs = lambda n: [{"kind": "url", "url": f"https://img.example.org/{n}.jpg", "alt": "", "page": None}]
    source_id = _seed_image_chunks(client, [imgs(0), imgs(1)], restricted=True)
    base = {"source_id": source_id, "title": "Q", "text": "t", "images": []}
    turn = {
        "question": "F?",
        "answer": "A.",
        "sources": [
            {**base, "chunk_id": f"{source_id}::0", "position": 0, "url": "javascript:alert(1)", "listen_url": "data:text/html,x"},
            {**base, "chunk_id": f"{source_id}::1", "position": 1, "url": "https://example.org/ok"},
        ],
    }
    token = client.post("/api/conversation-handoff", json={"history": [turn]}).json()["token"]

    sources = client.get(f"/api/conversation-handoff/{token}").json()["history"][0]["sources"]

    assert sum(len(s["images"]) for s in sources) == 1
    assert sources[0]["url"] is None and sources[0]["listen_url"] is None
    assert sources[1]["url"] == "https://example.org/ok"


# --- Fehler-Check-Befunde Bildleiste (S1, S2, L1-L3) ---


def test_handoff_restricted_limit_is_shared_across_turns(client):
    imgs = lambda n: [{"kind": "url", "url": f"https://img.example.org/{n}.jpg", "alt": "", "page": None}]
    source_id = _seed_image_chunks(client, [imgs(0), imgs(1), imgs(2)], restricted=True)
    turns = [
        {
            "question": "F?", "answer": "A.",
            "sources": [{"chunk_id": f"{source_id}::{i}", "source_id": source_id, "title": "Q", "position": i, "text": "t", "images": []}],
        }
        for i in range(3)
    ]
    token = client.post("/api/conversation-handoff", json={"history": turns}).json()["token"]

    history = client.get(f"/api/conversation-handoff/{token}").json()["history"]

    assert sum(len(t["sources"][0]["images"]) for t in history) == 1


def test_handoff_ignores_chunk_id_that_belongs_to_another_source(client):
    source_id = _seed_image_chunks(client, [[{"kind": "url", "url": "https://img.example.org/a.jpg", "alt": "", "page": None}]])
    turn = {
        "question": "F?", "answer": "A.",
        "sources": [{"chunk_id": f"{source_id}::0", "source_id": "andere-quelle", "title": "Q", "position": 0, "text": "t", "images": []}],
    }
    token = client.post("/api/conversation-handoff", json={"history": [turn]}).json()["token"]

    assert client.get(f"/api/conversation-handoff/{token}").json()["history"][0]["sources"][0]["images"] == []


def _pdf_source(client, tmp_path, with_image=True):
    from tests.test_extraction import _PAGE_TEXT, _pdf_with_images, _png

    pdf = _pdf_with_images([(_PAGE_TEXT, [(_png((1200, 900)), (200, 150))])])
    (tmp_path / "pdf_uploads").mkdir(exist_ok=True)
    upload_id = str(uuid.uuid4())
    (tmp_path / "pdf_uploads" / f"{upload_id}.pdf").write_bytes(pdf)
    response = client.post("/api/sources", json={"title": "PDF", "text": _PAGE_TEXT, "pdf_upload_id": upload_id})
    return response.json()["id"], _PAGE_TEXT


def test_update_with_new_url_drops_old_pdf_images(client, tmp_path, monkeypatch):
    source_id, text = _pdf_source(client, tmp_path)
    name = main_module._load_sources()[source_id]["images"][0]["file"]
    monkeypatch.setattr(extraction, "looks_like_pdf", lambda u: False)
    monkeypatch.setattr(extraction, "looks_like_audio", lambda u: False)

    client.put(f"/api/sources/{source_id}", json={"title": "PDF", "text": text, "url": "https://example.org/neu"})

    entry = main_module._load_sources()[source_id]
    assert not entry.get("images") and "images_checked_at" not in entry
    assert not (tmp_path / "source_images" / source_id).exists()
    assert client.get(f"/api/sources/{source_id}/images/{name}").status_code == 404
    assert _chunk_image_lists(source_id) == [[]]


def test_update_with_new_pdf_upload_drops_old_pdf_images(client, tmp_path):
    source_id, text = _pdf_source(client, tmp_path)
    (tmp_path / "pdf_uploads").mkdir(exist_ok=True)
    upload_id = str(uuid.uuid4())
    (tmp_path / "pdf_uploads" / f"{upload_id}.pdf").write_bytes(b"%PDF-1.4 neu")

    client.put(f"/api/sources/{source_id}", json={"title": "PDF", "text": text, "pdf_upload_id": upload_id})

    entry = main_module._load_sources()[source_id]
    assert not entry.get("images") and "images_checked_at" not in entry
    assert not (tmp_path / "source_images" / source_id).exists()


def test_update_without_file_or_url_change_keeps_images(client, tmp_path):
    source_id, text = _pdf_source(client, tmp_path)
    before = main_module._load_sources()[source_id]["images"]

    client.put(f"/api/sources/{source_id}", json={"title": "Neu", "text": text, "url": None})

    assert main_module._load_sources()[source_id]["images"] == before


def test_pdf_images_are_extracted_in_import_thread_not_in_request(client, tmp_path, monkeypatch):
    import threading as _threading

    from tests.test_extraction import _PAGE_TEXT, _pdf_with_images, _png

    seen = []
    real = extraction.extract_pdf_images
    monkeypatch.setattr(extraction, "extract_pdf_images", lambda d, *a, **k: seen.append(_threading.current_thread()) or real(d, *a, **k))
    (tmp_path / "pdf_uploads").mkdir(exist_ok=True)
    upload_id = str(uuid.uuid4())
    (tmp_path / "pdf_uploads" / f"{upload_id}.pdf").write_bytes(
        _pdf_with_images([(_PAGE_TEXT, [(_png((400, 300)), (200, 150))])])
    )
    # Der TestClient-Request läuft in einem eigenen Thread; der Import-Thread ist ein weiterer.
    request_threads = []
    original_import = main_module._finish_synchronous_import
    monkeypatch.setattr(
        main_module, "_finish_synchronous_import", lambda *a, **k: (request_threads.append(_threading.current_thread()), original_import(*a, **k))[1]
    )

    client.post("/api/sources", json={"title": "PDF", "text": _PAGE_TEXT, "pdf_upload_id": upload_id})

    assert seen and request_threads and seen[0] is request_threads[0]


def test_restricted_image_moves_to_first_cited_ref(client, monkeypatch):
    imgs = lambda n: [{"kind": "url", "url": f"https://img.example.org/{n}.jpg", "alt": "", "page": None}]
    _seed_image_chunks(client, [imgs(0), imgs(1), imgs(2)], restricted=True)
    monkeypatch.setattr(llm, "stream_answer_question", lambda *a, **k: iter(["Antwort [2]."]))

    response = client.post("/api/ask", json={"question": "Frage?", "top_k": 5})
    events = [json.loads(l) for l in response.text.split("\n") if l.strip()]

    early = next(e for e in events if e["type"] == "sources")["sources"]
    done = next(e for e in events if e["type"] == "done")["sources"]
    assert [len(r["images"]) for r in early] == [1, 0, 0]
    assert [len(r["images"]) for r in done] == [0, 1, 0]


def test_conversation_handoff_store_is_thread_safe_and_keeps_cap(monkeypatch):
    from concurrent.futures import ThreadPoolExecutor

    monkeypatch.setattr(conversation_handoff, "_store", {})
    monkeypatch.setattr(conversation_handoff, "MAX_TOTAL_BYTES", 1000)

    def attempt(_):
        try:
            conversation_handoff.create([{"question": "q", "answer": "a"}], None, 100, "o")
            return True
        except conversation_handoff.StoreFull:
            return False

    with ThreadPoolExecutor(max_workers=32) as pool:
        results = list(pool.map(attempt, range(400)))  # wirft ein RuntimeError, schlägt der Test fehl

    assert sum(results) == 10  # 10 x 100 Bytes = Obergrenze, nie mehr
    assert sum(e[3] for e in conversation_handoff._store.values()) == 1000


# Idee 3c32da30: Umschalter vielfalt=aus

def _spy_ask(client, monkeypatch, dev, referer):
    seen = {}

    def fake(question, history, lang, top_k=5, usage_email=None, max_per_source=None):
        seen["max_per_source"] = max_per_source
        raise HTTPException(400, "stop")

    monkeypatch.setattr(main_module, "_ask_context", fake)
    monkeypatch.setattr(main_module, "IS_DEV_ENVIRONMENT", dev)
    headers = {"Referer": referer} if referer else {}
    client.post("/api/ask", json={"question": "Frage?"}, headers=headers)
    return seen["max_per_source"]


def test_vielfalt_aus_switches_off_on_dev_only(client, monkeypatch):
    url = "http://localhost/index.html?vielfalt=aus"
    assert _spy_ask(client, monkeypatch, True, url) == 0
    assert _spy_ask(client, monkeypatch, False, url) is None
    assert _spy_ask(client, monkeypatch, True, None) is None
    assert _spy_ask(client, monkeypatch, True, "http://localhost/?vielfalt=an") is None



def test_vielfalt_ignores_malformed_referer(client, monkeypatch):
    assert _spy_ask(client, monkeypatch, True, "http://[::1/?vielfalt=aus") is None


def test_repair_char_split_key_terms_empties_only_broken_fields(client):
    broken = list("OpenSpaceBeta,BetaCodex")
    sources = main_module._load_sources()
    sources["bad"] = {"title": "Kaputt", "key_terms_de": ["Theorie X"], "key_terms_en": broken}
    sources["ok"] = {"title": "Gut", "key_terms_de": ["A"], "key_terms_en": ["Beyond Budgeting", "X"]}
    main_module._save_sources(sources)
    terms.register_term("O", "bad", "en")

    main_module._repair_char_split_key_terms_once()
    main_module._repair_char_split_key_terms_once()  # idempotent

    after = main_module._load_sources()
    assert after["bad"]["key_terms_en"] == [] and after["bad"]["key_terms_de"] == ["Theorie X"]
    assert after["ok"]["key_terms_de"] == ["A"] and after["ok"]["key_terms_en"] == ["Beyond Budgeting", "X"]
    assert "O" not in [e["term"] for e in terms.list_terms()]


def test_event_stream_with_several_restricted_sources_redacts_text_and_limits_images(monkeypatch):
    from app.models import ChunkRef, ImageRef

    def ref(i, sid):
        return ChunkRef(chunk_id=f"c{i}", source_id=sid, title=sid, position=i, text=f"Geheimer Volltext {i}.")

    refs = [ref(0, "R1"), ref(1, "R1"), ref(2, "R2"), ref(3, "OPEN")]
    for r in refs:
        r.images = [ImageRef(src=f"https://example.invalid/{r.chunk_id}a.webp"), ImageRef(src=f"https://example.invalid/{r.chunk_id}b.webp")]
    sources = {"R1": {"restricted": True}, "R2": {"restricted": True}, "OPEN": {}}
    monkeypatch.setattr(main_module, "_load_sources", lambda: sources)
    monkeypatch.setattr(llm, "stream_answer_question", lambda *a, **k: iter(["Antwort [1][2][3][4]."]))
    monkeypatch.setattr(main_module, "_compute_occurrence_highlights", lambda answer, docs, quotes: [["Beleg."] for _ in docs])
    monkeypatch.setattr(main_module, "_best_local_sentence", lambda doc, emb: None)
    events = [
        json.loads(line)
        for line in main_module._ask_event_stream("Frage?", [], "de", None, refs, [r.text for r in refs], [0.1], [], False, None, None, False)
        if line.strip()
    ]
    for event in (e for e in events if e["type"] in ("sources", "done")):
        by_source = {}
        for s in event["sources"]:
            by_source.setdefault(s["source_id"], []).append(s)
        for sid in ("R1", "R2"):
            assert sum(len(s["images"]) for s in by_source[sid]) <= 1
            assert all("Geheimer Volltext" not in s["text"] for s in by_source[sid])
        assert len(by_source["OPEN"][0]["images"]) == 2


# --- Textsprache + englischer Titel (Idee 134c868a, Paket A) ---

_REAL_DETECT_SOURCE_LANGUAGE = summarization.detect_source_language


def _fake_detect(text_lang="de", title_en="English Title", calls=None):
    def detect(title, text, known_lang=None):
        if calls is not None:
            calls.append((title, text))
        return {"text_lang": text_lang, "title_en": title_en}

    return detect


def _lang_source(client, **extra):
    body = {"title": "Deutscher Titel", "text": "Ein deutscher Text.", **extra}
    return client.post("/api/sources", json=body).json()["id"]


def _raw(source_id):
    return main_module._load_sources()[source_id]


def _listed(client, source_id):
    return next(s for s in client.get("/api/sources").json() if s["id"] == source_id)


def test_new_source_gets_text_lang_and_title_en_after_summary_run(client, monkeypatch):
    monkeypatch.setattr(summarization, "detect_source_language", _fake_detect("de", "German Title"))

    source_id = _lang_source(client)

    listed = _listed(client, source_id)
    assert listed["text_lang"] == "de"
    assert listed["title_en"] == "German Title"
    assert listed["title"] == "Deutscher Titel"
    assert listed["text_lang_ai_generated"] is True
    assert listed["title_en_ai_generated"] is True


def test_detection_failure_keeps_the_generated_summary(client, monkeypatch):
    monkeypatch.setattr(
        summarization,
        "generate_bilingual_summary",
        lambda text, *_known: {
            "de": {"summary": "Zusammenfassung.", "key_terms": ["X"]},
            "en": {"summary": "Summary.", "key_terms": ["X"]},
        },
    )

    def boom(title, text, known_lang=None):
        raise RuntimeError("Erkennung kaputt")

    monkeypatch.setattr(summarization, "detect_source_language", boom)

    source_id = _lang_source(client)

    listed = _listed(client, source_id)
    assert listed["summary"] == "Zusammenfassung."
    assert listed["text_lang"] is None


def test_detection_none_result_overwrites_nothing(client, monkeypatch):
    source_id = _lang_source(client)
    raw = main_module._load_sources()
    raw[source_id]["text_lang"] = "fr"
    raw[source_id]["title_en"] = "Alt"
    main_module._save_sources(raw)

    main_module._generate_summary_background(source_id, "Ein deutscher Text.")

    assert _raw(source_id)["text_lang"] == "fr"
    assert _raw(source_id)["title_en"] == "Alt"


def test_language_backfill_fills_only_sources_without_text_lang(client, monkeypatch):
    done = _lang_source(client, title="Schon erkannt")
    todo = _lang_source(client, title="Offen")
    no_text = _lang_source(client, title="Ohne Text")
    deleted = _lang_source(client, title="Gelöscht")
    raw = main_module._load_sources()
    raw[done]["text_lang"] = "en"
    raw[no_text]["text"] = ""
    raw[deleted]["deleted_at"] = "2026-11-01T00:00:00+00:00"
    raw[todo]["summary_de"] = "Handgepflegte Zusammenfassung."
    main_module._save_sources(raw)
    calls = []
    monkeypatch.setattr(summarization, "detect_source_language", _fake_detect("de", "Open", calls))

    main_module._backfill_source_language_once()

    assert [c[0] for c in calls] == ["Offen"]
    assert _raw(todo)["text_lang"] == "de"
    assert _raw(todo)["title_en"] == "Open"
    assert _raw(todo)["title"] == "Offen"
    assert _raw(todo)["summary_de"] == "Handgepflegte Zusammenfassung."
    assert _raw(done)["text_lang"] == "en"
    assert not _raw(no_text).get("text_lang")
    assert not _raw(deleted).get("text_lang")

    main_module._backfill_source_language_once()
    assert len(calls) == 1  # zweiter Lauf: alles erledigt, kein KI-Aufruf


def test_language_backfill_ai_failure_leaves_field_empty_and_retries_next_run(client, monkeypatch):
    source_id = _lang_source(client)
    monkeypatch.setattr(summarization, "detect_source_language", _fake_detect(None, None))
    main_module._backfill_source_language_once()
    assert not _raw(source_id).get("text_lang")

    monkeypatch.setattr(summarization, "detect_source_language", _fake_detect("de", "T"))
    main_module._backfill_source_language_once()
    assert _raw(source_id)["text_lang"] == "de"


def test_language_backfill_does_not_recreate_source_deleted_during_run(client, monkeypatch):
    hard = _lang_source(client, title="Hart gelöscht")
    soft = _lang_source(client, title="Weich gelöscht")

    def detect(title, text, known_lang=None):
        current = main_module._load_sources()
        if title == "Hart gelöscht":
            del current[hard]
        else:
            current[soft]["deleted_at"] = "2026-11-01T00:00:00+00:00"
        main_module._save_sources(current)
        return {"text_lang": "de", "title_en": "X"}

    monkeypatch.setattr(summarization, "detect_source_language", detect)

    main_module._backfill_source_language_once()

    current = main_module._load_sources()
    assert hard not in current
    assert not current[soft].get("text_lang")


def test_language_backfill_stops_after_five_failures_in_a_row(client, monkeypatch):
    for i in range(8):
        _lang_source(client, title=f"Quelle {i}")
    calls = []
    monkeypatch.setattr(summarization, "detect_source_language", _fake_detect(None, None, calls))

    main_module._backfill_source_language_once()

    assert len(calls) == 5


def test_language_backfill_runs_right_after_summary_backfill_in_same_worker(client, monkeypatch):
    order = []
    monkeypatch.setattr(main_module, "_backfill_missing_summaries_once", lambda: order.append("summary"))
    monkeypatch.setattr(main_module, "_backfill_source_language_once", lambda: order.append("language"))

    main_module._backfill_summaries_and_language_once()

    assert order == ["summary", "language"]


def test_sources_list_and_ask_stream_deliver_language_fields_and_keep_title(client, monkeypatch):
    monkeypatch.setattr(summarization, "detect_source_language", _fake_detect("de", "German Title"))
    source_id = _lang_source(client, url="https://example.org/de", text="Der BetaCodex beschreibt Organisation.")

    listed = _listed(client, source_id)
    assert (listed["text_lang"], listed["title_en"], listed["title"]) == ("de", "German Title", "Deutscher Titel")

    data = ask_result(client.post("/api/ask", json={"question": "Was beschreibt der BetaCodex?"}))
    ref = data["sources"][0]
    assert ref["text_lang"] == "de"
    assert ref["title_en"] == "German Title"
    assert ref["title"] == "Deutscher Titel"
    assert ref["restricted"] is False


def test_ask_and_creative_mark_restricted_source_and_carry_language_fields(client, monkeypatch):
    monkeypatch.setattr(summarization, "detect_source_language", _fake_detect("de", "German Title"))
    _lang_source(
        client, restricted=True, url="https://example.org/geschuetzt", listen_url="https://example.org/audio",
        text="Der BetaCodex beschreibt Zentrumszellen.",
    )

    ref = ask_result(client.post("/api/ask", json={"question": "Was beschreibt der BetaCodex?"}))["sources"][0]
    assert ref["restricted"] is True

    result = creative_result(
        client.post("/api/creative", json={"document": "", "instruction": "Schreibe über Zentrumszellen."})
    )
    entry = next(s for s in result["sources"]["betacodex"] if s["title"] == "Deutscher Titel")
    assert entry["restricted"] is True
    assert entry["listen_url"] == "https://example.org/audio"
    assert entry["text_lang"] == "de"
    assert entry["title_en"] == "German Title"


def test_conversation_handoff_resets_language_fields_from_the_source(client, monkeypatch):
    monkeypatch.setattr(summarization, "detect_source_language", _fake_detect("de", "Real English Title"))
    _lang_source(client, restricted=True, url="https://example.org/x", text="Der BetaCodex beschreibt Organisation.")
    ref = ask_result(client.post("/api/ask", json={"question": "Was beschreibt der BetaCodex?"}))["sources"][0]
    ref.update({"text_lang": "de&u=https://evil.example", "title_en": "Gefälscht", "restricted": False})
    turn = {"question": "Q", "answer": "A [1]", "sources": [ref]}

    token = client.post("/api/conversation-handoff", json={"history": [turn]}).json()["token"]

    got = client.get(f"/api/conversation-handoff/{token}").json()["history"][0]["sources"][0]
    assert got["text_lang"] == "de"
    assert got["title_en"] == "Real English Title"
    assert got["restricted"] is True


def test_conversation_handoff_clears_language_fields_of_unknown_source(client):
    ref = {
        "chunk_id": "nope::0", "source_id": "nope", "title": "T", "position": 0, "text": "x",
        "text_lang": "de", "title_en": "Fake", "restricted": True,
    }
    token = client.post(
        "/api/conversation-handoff", json={"history": [{"question": "Q", "answer": "A", "sources": [ref]}]}
    ).json()["token"]

    got = client.get(f"/api/conversation-handoff/{token}").json()["history"][0]["sources"][0]
    assert (got["text_lang"], got["title_en"], got["restricted"]) == (None, None, False)


def _put(client, source_id, **overrides):
    raw = _raw(source_id)
    body = {"title": raw["title"], "text": raw["text"], "authors": raw.get("authors", [])}
    body.update(overrides)
    return client.put(f"/api/sources/{source_id}", json=body)


def test_title_change_clears_language_fields_and_restarts_detection(client, monkeypatch):
    monkeypatch.setattr(summarization, "detect_source_language", _fake_detect("de", "Old English"))
    source_id = _lang_source(client)
    calls = []
    monkeypatch.setattr(summarization, "detect_source_language", _fake_detect("de", "New English", calls))

    assert _put(client, source_id, title="Neuer Titel").status_code == 200

    assert calls == [("Neuer Titel", "Ein deutscher Text.")]
    assert _raw(source_id)["title_en"] == "New English"


def test_text_change_restarts_detection_and_failed_detection_leaves_fields_cleared(client, monkeypatch):
    monkeypatch.setattr(summarization, "detect_source_language", _fake_detect("de", "Old English"))
    source_id = _lang_source(client)
    monkeypatch.setattr(summarization, "detect_source_language", _fake_detect(None, None))

    assert _put(client, source_id, text="Completely different English text.").status_code == 200

    assert not _raw(source_id).get("text_lang")
    assert not _raw(source_id).get("title_en")


def test_put_without_title_or_text_change_does_not_clear_or_detect(client, monkeypatch):
    monkeypatch.setattr(summarization, "detect_source_language", _fake_detect("de", "English"))
    source_id = _lang_source(client)
    calls = []
    monkeypatch.setattr(summarization, "detect_source_language", _fake_detect("fr", "Other", calls))

    assert _put(client, source_id, text_lang="de", title_en="English").status_code == 200

    assert calls == []
    assert _raw(source_id)["text_lang"] == "de"
    assert _raw(source_id)["title_en"] == "English"
    assert _listed(client, source_id)["title_en_ai_generated"] is True  # unverändert mitgeschickt = bleibt KI


def test_manual_title_en_edit_sets_flag_false_and_is_never_overwritten_by_ai(client, monkeypatch):
    monkeypatch.setattr(summarization, "detect_source_language", _fake_detect("de", "AI English"))
    source_id = _lang_source(client)

    assert _put(client, source_id, text_lang="de", title_en="Hand English").status_code == 200

    listed = _listed(client, source_id)
    assert listed["title_en"] == "Hand English"
    assert listed["title_en_ai_generated"] is False
    assert listed["text_lang_ai_generated"] is True  # nur das geänderte Feld wird Handpflege

    monkeypatch.setattr(summarization, "detect_source_language", _fake_detect("fr", "AI Again"))
    main_module._generate_summary_background(source_id, "Ein deutscher Text.")
    assert _raw(source_id)["title_en"] == "Hand English"
    assert _raw(source_id)["text_lang"] == "fr"  # nicht gepflegtes Feld darf KI weiter setzen

    raw = main_module._load_sources()
    raw[source_id].pop("text_lang")
    main_module._save_sources(raw)
    main_module._backfill_source_language_once()
    assert _raw(source_id)["title_en"] == "Hand English"


def test_manual_title_en_survives_title_change_but_ai_fields_are_cleared(client, monkeypatch):
    monkeypatch.setattr(summarization, "detect_source_language", _fake_detect("de", "AI English"))
    source_id = _lang_source(client)
    _put(client, source_id, text_lang="de", title_en="Hand English")
    monkeypatch.setattr(summarization, "detect_source_language", _fake_detect("fr", "AI New"))

    _put(client, source_id, title="Anderer Titel", text_lang="de", title_en="Hand English")

    assert _raw(source_id)["title_en"] == "Hand English"
    assert _raw(source_id)["text_lang"] == "fr"  # KI-Feld wurde geleert und neu erkannt


def test_put_rejects_invalid_text_lang(client):
    source_id = _lang_source(client)
    for bad in ("de&u=https://evil.example", "DE", "d", "deutsch"):
        assert _put(client, source_id, text_lang=bad).status_code == 400, bad
    assert not _raw(source_id).get("text_lang")


def test_put_title_en_is_cleaned_and_truncated(client):
    source_id = _lang_source(client)

    _put(client, source_id, text_lang="de", title_en="A\nB " + "x" * 400)

    assert len(_raw(source_id)["title_en"]) == 300
    assert "\n" not in _raw(source_id)["title_en"]


def test_revert_of_title_change_clears_and_redetects(client, monkeypatch):
    monkeypatch.setattr(summarization, "detect_source_language", _fake_detect("de", "Old English"))
    source_id = _lang_source(client)
    _put(client, source_id, title="Neuer Titel")
    entry = next(e for e in audit.list_entries() if e["action"] == "source_updated")
    calls = []
    monkeypatch.setattr(summarization, "detect_source_language", _fake_detect("de", "Reverted English", calls))

    assert client.post(f"/api/audit-log/{entry['id']}/revert").status_code == 200

    assert calls == [("Deutscher Titel", "Ein deutscher Text.")]
    assert _raw(source_id)["title_en"] == "Reverted English"


def test_detect_language_endpoint_saves_result_as_ai_generated_and_returns_it(client, monkeypatch):
    source_id = _lang_source(client)
    calls = []
    monkeypatch.setattr(summarization, "detect_source_language", _fake_detect("fr", "Suggested", calls))

    response = client.post(f"/api/sources/{source_id}/detect-language")

    assert response.status_code == 200
    assert response.json() == {"text_lang": "fr", "title_en": "Suggested"}
    assert calls == [("Deutscher Titel", "Ein deutscher Text.")]
    listed = _listed(client, source_id)
    assert (listed["text_lang"], listed["title_en"]) == ("fr", "Suggested")
    assert listed["text_lang_ai_generated"] is True
    assert listed["title_en_ai_generated"] is True


def test_detect_language_endpoint_keeps_hand_maintained_field_like_generate_summary(client, monkeypatch):
    monkeypatch.setattr(summarization, "detect_source_language", _fake_detect("de", "AI English"))
    source_id = _lang_source(client)
    _put(client, source_id, text_lang="de", title_en="Hand English")
    monkeypatch.setattr(summarization, "detect_source_language", _fake_detect("fr", "AI Again"))

    response = client.post(f"/api/sources/{source_id}/detect-language")

    assert response.json() == {"text_lang": "fr", "title_en": "Hand English"}
    listed = _listed(client, source_id)
    assert listed["title_en"] == "Hand English"
    assert listed["title_en_ai_generated"] is False
    assert listed["text_lang"] == "fr"
    assert listed["text_lang_ai_generated"] is True


def test_detect_language_endpoint_requires_pfleger_role_and_saves_nothing(client, anon_client, monkeypatch):
    source_id = _lang_source(client)
    calls = []
    monkeypatch.setattr(summarization, "detect_source_language", _fake_detect("fr", "Suggested", calls))

    response = anon_client.post(f"/api/sources/{source_id}/detect-language")

    assert response.status_code in (401, 403)
    assert calls == []
    assert not _raw(source_id).get("text_lang")  # ohne Rechte wird nichts gespeichert


def test_detect_language_endpoint_unknown_source_returns_404(client):
    assert client.post("/api/sources/does-not-exist/detect-language").status_code == 404


def test_invalid_ai_language_code_is_not_stored_and_long_title_is_truncated_end_to_end(client, monkeypatch):
    # Echter Erkennungspfad, nur der API-Client ist gemockt.
    monkeypatch.setattr(summarization, "detect_source_language", _REAL_DETECT_SOURCE_LANGUAGE)
    block = type("B", (), {"type": "tool_use", "input": {"text_lang": "de&u=x", "title_en": "T"}})()
    fake = type("C", (), {})()
    fake.messages = type("M", (), {"create": lambda self, **kw: type("R", (), {"content": [block], "usage": None})()})()
    monkeypatch.setattr(summarization, "_get_client", lambda: fake)
    monkeypatch.setattr(usage, "track_anthropic", lambda *a, **k: None)

    bad = _lang_source(client, title="Ungültig")
    assert not _raw(bad).get("text_lang")
    assert not _raw(bad).get("title_en")

    block.input = {"text_lang": "de", "title_en": "x" * 500}
    ok = _lang_source(client, title="Lang")
    assert _raw(ok)["text_lang"] == "de"
    assert len(_raw(ok)["title_en"]) == 300


def test_revert_of_text_lang_sets_ai_flag_true(client, monkeypatch):
    monkeypatch.setattr(summarization, "detect_source_language", _fake_detect("de", "English"))
    source_id = _lang_source(client)
    _put(client, source_id, text_lang="fr")
    assert _raw(source_id)["text_lang_ai_generated"] is False
    entry = next(e for e in audit.list_entries() if e["action"] == "source_updated" and "text_lang" in e["changes"])

    assert client.post(f"/api/audit-log/{entry['id']}/revert").status_code == 200

    assert _raw(source_id)["text_lang"] == "de"
    assert _raw(source_id)["text_lang_ai_generated"] is True


def test_revert_of_text_lang_to_none_gives_one_redetection_not_a_daily_loop(client, monkeypatch):
    source_id = _lang_source(client)  # Standard-Mock: keine Erkennung, text_lang bleibt leer
    _put(client, source_id, text_lang="fr")
    entry = next(e for e in audit.list_entries() if e["action"] == "source_updated" and "text_lang" in e["changes"])
    client.post(f"/api/audit-log/{entry['id']}/revert")
    assert not _raw(source_id).get("text_lang")
    assert _raw(source_id)["text_lang_ai_generated"] is True
    calls = []
    monkeypatch.setattr(summarization, "detect_source_language", _fake_detect("de", "T", calls))

    main_module._backfill_source_language_once()
    main_module._backfill_source_language_once()

    assert len(calls) == 1
    assert _raw(source_id)["text_lang"] == "de"


def test_language_backfill_skips_hand_maintained_empty_language(client, monkeypatch):
    source_id = _lang_source(client)
    raw = main_module._load_sources()
    raw[source_id]["text_lang_ai_generated"] = False
    main_module._save_sources(raw)
    calls = []
    monkeypatch.setattr(summarization, "detect_source_language", _fake_detect("de", "T", calls))

    main_module._backfill_source_language_once()

    assert calls == []


def test_hand_maintained_language_is_passed_to_detection_and_title_en_is_filled(client, monkeypatch):
    source_id = _lang_source(client)
    _put(client, source_id, text_lang="de")
    seen = []

    def detect(title, text, known_lang=None):
        seen.append(known_lang)
        return {"text_lang": known_lang or "en", "title_en": "English Title"}

    monkeypatch.setattr(summarization, "detect_source_language", detect)

    main_module._generate_summary_background(source_id, "Ein deutscher Text.")

    assert seen == ["de"]
    assert _raw(source_id)["text_lang"] == "de"
    assert _raw(source_id)["title_en"] == "English Title"


def test_language_backfill_does_not_count_stale_sources_as_failures(client, monkeypatch):
    ids = [_lang_source(client, title=f"Quelle {i}") for i in range(8)]
    calls = []

    def detect(title, text, known_lang=None):
        calls.append(title)
        current = main_module._load_sources()
        current[ids[len(calls) - 1]]["title"] = title + " (geändert)"
        main_module._save_sources(current)
        return {"text_lang": "de", "title_en": "X"}

    monkeypatch.setattr(summarization, "detect_source_language", detect)

    main_module._backfill_source_language_once()

    assert len(calls) == 8


def test_ask_marks_web_chunks_with_is_web_for_the_model(client, monkeypatch):
    monkeypatch.setattr(embeddings, "embed_passages", lambda texts: [[0.0, 1.0954] for _ in texts])
    monkeypatch.setattr(embeddings, "embed_query", lambda text: [0.0, 0.0])
    client.post("/api/sources", json={"title": "Kuratierte Quelle", "text": "Weit entfernt."})
    vectorstore.add_web_chunks(
        ["page-1::0"], ["Web-Text."], [[1.0, 0.0]],
        [{"page_id": "page-1", "allowlist_entry_id": "entry-1", "url": "https://beispiel.org/a",
          "title": "Web-Artikel", "position": 0}],
    )
    seen = {}

    def fake_stream(question, chunks, *a, **k):
        seen["chunks"] = chunks
        return iter(["Antwort."])

    monkeypatch.setattr(llm, "stream_answer_question", fake_stream)
    client.post("/api/ask", json={"question": "Frage?", "top_k": 1})

    assert [c.get("is_web") for c in seen["chunks"]] == [True]


# --- Zitat-Zuordnung mit Markdown-Zeichen (Idee af02ecb1, Befund B) ---

def test_find_quote_span_ignores_list_and_bold_markers_in_quote():
    doc = "Einleitung.\n- **Social technologies derived from the BetaCodex**\n- Anderes Thema."
    got = main_module._find_quote_span(doc, "- **Social technologies derived from the BetaCodex")
    assert got is not None and "Social technologies derived from the BetaCodex" in got
    assert "Anderes" not in got and "Einleitung" not in got
    plain = "Einleitung.\nSocial technologies derived from the BetaCodex\nAnderes Thema."
    assert main_module._find_quote_span(plain, "- **Social technologies derived from the BetaCodex") == (
        "Social technologies derived from the BetaCodex"
    )


def test_find_quote_span_ignores_heading_marker_in_quote():
    doc = "Vorspann.\n\nDie Zellstruktur ordnet Teams um Kunden. Ende."
    assert main_module._find_quote_span(doc, "## Die Zellstruktur ordnet Teams um Kunden.") == (
        "Die Zellstruktur ordnet Teams um Kunden."
    )


def test_find_quote_span_matches_when_only_the_text_has_markdown():
    doc = "Davor. Das **System** arbeitet **dezentral** und schnell. Danach."
    got = main_module._find_quote_span(doc, "Das System arbeitet dezentral und schnell")
    assert got is not None and got.startswith("Das **System**") and got.endswith("schnell")


def test_find_quote_span_plain_text_and_no_false_hit():
    doc = "Teams entscheiden selbst. Budgets sind schädlich."
    assert main_module._find_quote_span(doc, "Teams entscheiden selbst.") == "Teams entscheiden selbst."
    assert main_module._find_quote_span(doc, "- **Budgets sind nützlich**") is None
    assert main_module._find_quote_span(doc, "- ** **") is None


# --- Inline-Bild (Idee fe44f080): Modell-Angebot, Marker-Stream, Verlauf, Feedback ---


def _img(n):
    return {"kind": "url", "url": f"https://img.example.org/{n}.jpg", "alt": f"Bild {n}", "page": None}


def _stream_events(client, monkeypatch, raw, size=None, top_k=5, **kw):
    pieces = [raw] if size is None else [raw[i : i + size] for i in range(0, len(raw), size)]
    monkeypatch.setattr(llm, "stream_answer_question", lambda *a, **k: iter(pieces))
    response = client.post("/api/ask", json={"question": "Frage?", "top_k": top_k, **kw})
    return ask_result(response)


def test_ask_answer_events_drop_foreign_links_but_keep_creative_link(client, monkeypatch):
    # Idee 1e25bed5 (F4): A filtert fremde Links/Bilder serverseitig im frühen und im End-answer.
    from urllib.parse import quote

    raw = (
        f"Siehe [Hier](https://evil.example/?q=geheim) ![p](https://evil.example/i.png) "
        f"und [Kreativ-Modus]({llm.CREATIVE_LINK_PLACEHOLDER}) [1].\n\n---QUOTES---\n[1]: \"Text.\"\n"
    )
    client.post("/api/sources", json={"title": "Q", "text": "Text."})
    result = _stream_events(client, monkeypatch, raw)
    answers = [e for e in result["events"] if e["type"] == "answer"]
    assert answers
    for event in answers:
        assert "evil.example" not in event["answer"] and "!" not in event["answer"]
        assert f"[Kreativ-Modus](/creative.html?instruction={quote('Frage?')})" in event["answer"]


def _deltas(result):
    return [e["text"] for e in result["events"] if e["type"] == "delta"]


def test_ask_offers_images_to_model_in_chunks(client, monkeypatch):
    _seed_image_chunks(client, [[_img(0), _img(1)], None])
    captured = []

    def fake_stream(question, chunks, **kwargs):
        captured.append(chunks)
        return iter(["Antwort [1]."])

    monkeypatch.setattr(llm, "stream_answer_question", fake_stream)
    client.post("/api/ask", json={"question": "Frage?", "top_k": 5})

    images = [c.get("images") or [] for c in captured[0]]
    assert [[i["src"] for i in imgs] for imgs in images] == [["https://img.example.org/0.jpg", "https://img.example.org/1.jpg"], []]
    assert images[0][0]["alt"] == "Bild 0"


def test_ask_offers_restricted_source_at_most_one_image_to_model(client, monkeypatch):
    _seed_image_chunks(client, [[_img(0), _img(1)], [_img(2)], [_img(3)]], restricted=True)
    captured = []
    monkeypatch.setattr(llm, "stream_answer_question", lambda q, chunks, **k: captured.append(chunks) or iter(["A [1]."]))

    client.post("/api/ask", json={"question": "Frage?", "top_k": 5})

    assert sum(len(c.get("images") or []) for c in captured[0]) == 1


@pytest.mark.parametrize("size", [None, 1, 2, 3, 7])
def test_ask_keeps_valid_inline_marker_and_never_streams_half_marker(client, monkeypatch, size):
    _seed_image_chunks(client, [[_img(0)]])
    raw = "Erster Absatz [1].\n\n[bild:1.1]\n\nZweiter Absatz ohne Beleg, aber lang genug für den Holdback."

    result = _stream_events(client, monkeypatch, raw, size)

    assert result["answer"] == raw
    assert result["streamed_text"] == raw
    start = raw.index("[bild:")
    shown = ""
    for piece in _deltas(result):
        shown += piece
        assert not (start < len(shown) < start + len("[bild:1.1]")), shown


def test_ask_streams_same_text_chunked_and_unchunked(client, monkeypatch):
    _seed_image_chunks(client, [[_img(0)]])
    raw = "A [1].\n\n[bild:1.1]\n\nB [1].\n\n[bild:1.1]\n\nC.\n\n---QUOTES---\n[1]: \"A\"\n"
    whole = _stream_events(client, monkeypatch, raw)
    chunked = _stream_events(client, monkeypatch, raw, 1)

    assert chunked["answer"] == whole["answer"] and chunked["streamed_text"] == whole["streamed_text"]
    assert whole["answer"].count("[bild:") == 1


@pytest.mark.parametrize(
    "raw",
    [
        "Aussage [1].\n\n[bild:2.1]",
        "Aussage [1].\n\n[bild:1.2]",
        "Aussage [1].\n\n[bild:7.7] mehr Text, damit der Holdback greift.",
    ],
)
def test_ask_removes_invalid_markers_everywhere(client, monkeypatch, raw):
    _seed_image_chunks(client, [[_img(0)]])
    result = _stream_events(client, monkeypatch, raw, 1)

    assert "[bild:" not in result["answer"]
    assert "[bild" not in result["streamed_text"]
    shown = ""
    for piece in _deltas(result):
        shown += piece
        assert "[bild" not in shown


def test_ask_removed_marker_keeps_already_streamed_prefix_stable(client, monkeypatch):
    _seed_image_chunks(client, [[_img(0)]])
    raw = "Absatz [1].   \n\n\n[bild:9.9]  \n\nNächster Absatz, lang genug für den Holdback."

    result = _stream_events(client, monkeypatch, raw, 1)

    assert result["streamed_text"] == result["answer"] == "Absatz [1].   \n\n\nNächster Absatz, lang genug für den Holdback."


def test_done_keeps_restricted_image_at_chunk_with_marker(client, monkeypatch):
    _seed_image_chunks(client, [[_img(0)], [_img(1)], [_img(2)]], restricted=True)
    raw = "Zweite Aussage [2]. Erste Aussage [1].\n\n[bild:1.1]"

    result = _stream_events(client, monkeypatch, raw)

    assert [len(r["images"]) for r in result["sources"]] == [1, 0, 0]
    assert result["sources"][0]["images"][0]["src"] == "https://img.example.org/0.jpg"
    assert "[bild:1.1]" in result["answer"]


def test_ask_log_answer_has_no_marker(client, monkeypatch):
    monkeypatch.setattr(main_module, "IS_DEV_ENVIRONMENT", False)
    _seed_image_chunks(client, [[_img(0)]])

    _stream_events(client, monkeypatch, "A [1].\n\n[bild:1.1]\n\nB.", is_first_message=True)

    assert [e["answer"] for e in question_log.list_entries()] == ["A [1].\n\nB."]


def test_ask_strips_image_markers_from_history_for_model_and_rewrite(client, monkeypatch):
    history = [{"question": "F?", "answer": "A [1].\n\n[bild:1.1]\n\nB."}]

    _, captured = _ask_with_history(client, monkeypatch, history)

    assert captured["answer"] == [{"question": "F?", "answer": "A [1].\n\nB."}]
    assert captured["rewrite"] == [{"question": "F?", "answer": "A [1].\n\nB."}]


def test_answer_feedback_with_marker_hits_existing_log_entry_without_duplicate(client, monkeypatch):
    monkeypatch.setattr(main_module, "IS_DEV_ENVIRONMENT", False)
    _seed_image_chunks(client, [[_img(0)]])
    _stream_events(client, monkeypatch, "A [1].\n\n[bild:1.1]\n\nB.", is_first_message=True, conversation_id=CID)

    client.post(
        "/api/answer-feedback",
        json={"question": "Frage?", "answer": "A [1].\n\n[bild:1.1]\n\nB.", "feedback": "good", "conversation_id": CID},
    )

    entries = question_log.list_entries()
    assert len(entries) == 1 and entries[0]["feedback"] == "good"


@pytest.mark.parametrize("size", [None, 1, 3, 7])
def test_ask_marker_after_citation_behind_period_stays_intact(client, monkeypatch, size):
    _seed_image_chunks(client, [[_img(0)]])
    raw = "Aussage A ist so. [1]\n\n[bild:1.1]\n\nNächster Absatz ist lang genug für den Holdback."

    result = _stream_events(client, monkeypatch, raw, size)

    assert "[bild:1.1]" in result["answer"] and "[bild:1 [" not in result["answer"]
    assert "[bild:1.1]" in result["streamed_text"]


@pytest.mark.parametrize("size", [None, 1, 5])
def test_ask_long_digit_marker_is_removed_and_never_half_visible(client, monkeypatch, size):
    _seed_image_chunks(client, [[_img(0)]])
    raw = "Aussage [1].\n\n[bild:123.456789]\n\nNächster Absatz ist lang genug für den Holdback."

    result = _stream_events(client, monkeypatch, raw, size)

    assert "[bild" not in result["answer"] and "[bild" not in result["streamed_text"]
    shown = ""
    for piece in _deltas(result):
        shown += piece
        assert "[bild" not in shown and not shown.endswith("[")


def test_ask_stream_ending_inside_marker_drops_the_fragment(client, monkeypatch):
    monkeypatch.setattr(main_module, "IS_DEV_ENVIRONMENT", False)
    _seed_image_chunks(client, [[_img(0)]])

    result = _stream_events(client, monkeypatch, "Aussage [1].\n\n[bild:1.", 1, is_first_message=True)

    assert result["answer"].strip() == "Aussage [1]." and "[bild" not in result["streamed_text"]
    assert [e["answer"] for e in question_log.list_entries()] == ["Aussage [1]."]


@pytest.mark.parametrize("junk", ["[Bild:1.1]", "[bild:1]", "[bild: 1.1]", "[bild:x]"])
def test_ask_removes_bild_like_leftovers_from_answer(client, monkeypatch, junk):
    _seed_image_chunks(client, [[_img(0)]])

    result = _stream_events(client, monkeypatch, f"Aussage [1].\n\n{junk}\n\nNächster Absatz ist lang genug.", 1)

    assert result["answer"] == result["streamed_text"] == "Aussage [1].\n\nNächster Absatz ist lang genug."


# --- Inline-Bild: Quellen-Fallback für Refs ohne eigenes Chunk-Bild (Nachtrag Nutzer 2) ---


def _url_item(n, alt=""):
    return {"kind": "url", "url": f"https://img.example.org/{n}.jpg", "alt": alt, "page": None}


def _fb_ref(source_id, i=0, web=False):
    from app.models import ChunkRef

    return ChunkRef(chunk_id=f"{source_id}::{i}", source_id=source_id, title=source_id, position=i, text="t", is_web_fallback=web)


def _fb_apply(monkeypatch, refs, metas, sources, stored_metas=None):
    monkeypatch.setattr(
        vectorstore, "get_source_chunks", lambda sid: ([], [], (stored_metas or {}).get(sid, []))
    )
    main_module._apply_chunk_images(refs, metas, sources)
    return [[(i.src.rsplit("/", 1)[-1], i.from_source) for i in r.images] for r in refs]


def test_fallback_gives_ref_without_images_two_source_images_unassigned_first(monkeypatch):
    sources = {"S": {"images": [_url_item(1), _url_item(2), _url_item(3)]}}
    stored = {"S": [{"images_json": json.dumps([_url_item(1)])}]}  # Bild 1 hängt schon an einem Chunk

    result = _fb_apply(monkeypatch, [_fb_ref("S")], [{"source_id": "S"}], sources, stored)

    assert result == [[("2.jpg", True), ("3.jpg", True)]]


def test_fallback_tops_up_with_assigned_images_in_source_order(monkeypatch):
    sources = {"S": {"images": [_url_item(1), _url_item(2)]}}
    stored = {"S": [{"images_json": json.dumps([_url_item(1), _url_item(2)])}]}

    assert _fb_apply(monkeypatch, [_fb_ref("S")], [{"source_id": "S"}], sources, stored) == [[("1.jpg", True), ("2.jpg", True)]]


def test_fallback_not_for_ref_with_own_image_or_second_ref_of_same_source(monkeypatch):
    sources = {"S": {"images": [_url_item(1), _url_item(2)]}, "T": {"images": [_url_item(5)]}}
    own = {"source_id": "S", "images_json": json.dumps([_url_item(9)])}
    refs = [_fb_ref("S", 0), _fb_ref("S", 1), _fb_ref("T", 0), _fb_ref("T", 1)]

    result = _fb_apply(monkeypatch, refs, [own, {"source_id": "S"}, {"source_id": "T"}, {"source_id": "T"}], sources)

    assert result == [[("9.jpg", False)], [], [("5.jpg", True)], []]


def test_fallback_never_repeats_a_src_across_refs(monkeypatch):
    sources = {"A": {"images": [_url_item(1), _url_item(2)]}, "B": {"images": [_url_item(1), _url_item(3)]}}

    result = _fb_apply(monkeypatch, [_fb_ref("A"), _fb_ref("B")], [{"source_id": "A"}, {"source_id": "B"}], sources)

    assert result == [[("1.jpg", True), ("2.jpg", True)], [("3.jpg", True)]]


def test_fallback_skips_web_fallback_refs_and_sources_without_images(monkeypatch):
    sources = {"W": {"images": [_url_item(1)]}}

    assert _fb_apply(monkeypatch, [_fb_ref("W", web=True), _fb_ref("X")], [{}, {"source_id": "X"}], sources) == [[], []]


def test_fallback_drops_broken_or_unsafe_source_entries(monkeypatch):
    bad = [5, "x", {"kind": "url", "url": "javascript:alert(1)"}, {"kind": "url", "url": "http://insecure.example/a.jpg"},
           {"kind": "file", "file": "../x"}, {"kind": "x"}]
    sources = {"S": {"images": bad + [_url_item(7)]}, "K": {"images": "kaputt"}}

    result = _fb_apply(monkeypatch, [_fb_ref("S"), _fb_ref("K")], [{"source_id": "S"}, {"source_id": "K"}], sources)

    assert result == [[("7.jpg", True)], []]


def test_fallback_file_image_gets_local_endpoint_src(monkeypatch):
    name = "b" * 32 + ".webp"
    sources = {"S": {"images": [{"kind": "file", "file": name, "alt": "", "page": 3}]}}

    monkeypatch.setattr(vectorstore, "get_source_chunks", lambda sid: ([], [], []))
    refs = [_fb_ref("S")]
    main_module._apply_chunk_images(refs, [{"source_id": "S"}], sources)

    assert [(i.src, i.page) for i in refs[0].images] == [(f"/api/sources/S/images/{name}", 3)]


def _give_source_images(source_id, items):
    sources = main_module._load_sources()
    sources[source_id]["images"] = items
    main_module._save_sources(sources)


def test_ask_offers_fallback_images_to_model_marked_as_same_source(client, monkeypatch):
    source_id = _seed_image_chunks(client, [None])
    _give_source_images(source_id, [_url_item(1, "Zellstruktur")])
    captured = []

    def fake_stream(question, chunks, **kwargs):
        captured.append(llm._build_context(chunks, "de", None))
        return iter(["Antwort [1]."])

    monkeypatch.setattr(llm, "stream_answer_question", fake_stream)
    response = client.post("/api/ask", json={"question": "Frage?"})

    assert "Bilder (aus derselben Quelle, nicht aus diesem Ausschnitt): [bild:1.1] „Zellstruktur“" in captured[0]
    done = ask_result(response)["sources"][0]
    assert done["images"] == [{"src": "https://img.example.org/1.jpg", "alt": "Zellstruktur", "page": None}]


def test_ask_fallback_respects_restricted_limit(client, monkeypatch):
    source_id = _seed_image_chunks(client, [None, None], restricted=True)
    _give_source_images(source_id, [_url_item(1), _url_item(2)])

    events = _ask_events(client, monkeypatch, top_k=5)

    for kind in ("sources", "done"):
        refs = next(e for e in events if e["type"] == kind)["sources"]
        assert sum(len(r["images"]) for r in refs) == 1


def test_handoff_returns_same_fallback_images_as_ask(client, monkeypatch):
    source_id = _seed_image_chunks(client, [None])
    _give_source_images(source_id, [_url_item(1), _url_item(2)])
    ask_images = next(e for e in _ask_events(client, monkeypatch) if e["type"] == "done")["sources"][0]["images"]
    turn = {"question": "F?", "answer": "A.", "sources": [
        {"chunk_id": f"{source_id}::0", "source_id": source_id, "title": "Q", "position": 0, "text": "t", "images": []}]}
    token = client.post("/api/conversation-handoff", json={"history": [turn]}).json()["token"]

    sources = client.get(f"/api/conversation-handoff/{token}").json()["history"][0]["sources"]

    assert len(ask_images) == 2 and sources[0]["images"] == ask_images


# Fix v0.94.1: Bestandsdaten heilen ohne Reindex - die Abfrage liefert für
# Wix-Vorschauen die große Fassung (Bildleiste und Inline-Bild).
def test_chunk_images_upgrade_wix_thumbnails_at_query_time():
    name = "827034_abc~mv2.jpg"
    thumb = f"https://static.wixstatic.com/media/{name}/v1/fill/w_300,h_204,blur_2/{name}"
    meta = {"source_id": "s1", "images_json": json.dumps([{"kind": "url", "url": thumb, "alt": "x", "page": None}])}
    refs = main_module._chunk_images(meta)
    assert refs[0].src == f"https://static.wixstatic.com/media/{name}/v1/fit/w_1200,h_1200,q_85/{name}"


# Fix v0.94.1: Quellen, deren Bildsuche vor dem Stichtag 0 Bilder ergab
# (Seiten haben inzwischen Bilder/Alt-Texte bekommen), werden einmal neu
# geprüft; danach nie wieder (idempotent über images_checked_at).
def test_reindex_rechecks_empty_image_results_from_before_cutoff_once(client, monkeypatch):
    source_id = client.post("/api/sources", json={"title": "Alt", "text": _IMG_TEXT}).json()["id"]
    _hand_curated(source_id)
    with main_module._sources_write_lock:
        sources = main_module._load_sources()
        sources[source_id]["images"] = []
        sources[source_id]["images_checked_at"] = "2026-10-25T18:56:32+00:00"
        main_module._save_sources(sources)
    calls = []

    def fake(u):
        calls.append(u)
        return {"title": "x", "authors": [], "date": "", "text": _IMG_TEXT, "extracted": True, "images": [_IMG_WEB]}

    monkeypatch.setattr(extraction, "extract_from_url", fake)
    _forbid_ai(monkeypatch)

    main_module._reindex_all_sources(fetch_missing_images=True)
    main_module._reindex_all_sources(fetch_missing_images=True)

    assert len(calls) == 1
    assert [i["url"] for i in main_module._load_sources()[source_id]["images"]] == ["https://img.example.org/a.jpg"]


def test_reindex_does_not_recheck_sources_that_have_images(client, monkeypatch):
    source_id = client.post("/api/sources", json={"title": "Alt", "text": _IMG_TEXT}).json()["id"]
    _hand_curated(source_id)
    with main_module._sources_write_lock:
        sources = main_module._load_sources()
        sources[source_id]["images"] = [_IMG_WEB]
        sources[source_id]["images_checked_at"] = "2026-10-25T18:56:32+00:00"
        main_module._save_sources(sources)

    def boom(u):
        raise AssertionError("Quelle mit Bildern darf nicht neu abgerufen werden")

    monkeypatch.setattr(extraction, "extract_from_url", boom)
    main_module._reindex_all_sources(fetch_missing_images=True)



# Fix v0.95.3: Der volle Reindex bettet alle Quellen neu ein (> 1 h) und wurde
# 2026-11-16 zweimal von Deploys abgebrochen. images_only holt nur Bilder nach,
# ohne Neu-Einbetten.
def test_admin_reindex_images_only_backfills_without_reembedding(client, embed_calls, monkeypatch):
    source_id = client.post("/api/sources", json={"title": "Alt", "text": _IMG_TEXT}).json()["id"]
    _hand_curated(source_id)
    embed_calls.clear()
    monkeypatch.setattr(
        main_module, "_reindex_all_sources", lambda **kw: (_ for _ in ()).throw(AssertionError("kein voller Reindex"))
    )
    monkeypatch.setattr(
        extraction,
        "extract_from_url",
        lambda u: {"title": "x", "authors": [], "date": "", "text": _IMG_TEXT, "extracted": True, "images": [_IMG_WEB]},
    )
    _forbid_ai(monkeypatch)

    assert client.post("/api/admin/reindex-sources?images_only=true").status_code == 200

    assert embed_calls == []
    assert [i["url"] for i in main_module._load_sources()[source_id]["images"]] == ["https://img.example.org/a.jpg"]


def test_admin_reindex_images_only_respects_lock(client, tmp_path):
    import fcntl

    held = open(main_module.DATA_DIR / "reindex.lock", "w")
    fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
    try:
        assert client.post("/api/admin/reindex-sources?images_only=true").status_code == 409
    finally:
        held.close()


# Login-/Einladungslinks nie aus fremdem Host-Header bauen (2026-11-18, Nachbefund
# Audit 8b157c5c): Caddy filtert heute fremde Hosts, der Code soll sich nicht darauf verlassen.
@pytest.mark.parametrize(
    "host, expected_prefix",
    [
        ("evil.example", "https://companion.betahof.com/api/auth/verify?token="),
        ("companion.betahof.com.evil.example", "https://companion.betahof.com/api/auth/verify?token="),
        ("companion.betahof.com", "https://companion.betahof.com/api/auth/verify?token="),
        ("127.0.0.1:8000", "http://127.0.0.1:8000/api/auth/verify?token="),
        ("localhost:8000", "http://localhost:8000/api/auth/verify?token="),
    ],
)
def test_login_link_ignores_foreign_host_header(anon_client, monkeypatch, host, expected_prefix):
    users.invite_user("host@test.local", users.MCP_NUTZER, invited_by="test-bootstrap")
    links = []
    monkeypatch.setattr(mail, "send_login_link_email", lambda email, link, lang: links.append(link))

    response = anon_client.post("/api/auth/request-link", json={"email": "host@test.local"}, headers={"Host": host})

    assert response.status_code == 200
    assert len(links) == 1 and links[0].startswith(expected_prefix), links


def test_invite_link_ignores_foreign_host_header(monkeypatch):
    links = []
    monkeypatch.setattr(mail, "send_invite_email", lambda email, link, roles, lang: links.append(link))
    request = type("R", (), {"url": type("U", (), {"hostname": "evil.example"})(), "base_url": "http://evil.example/"})()

    main_module._send_invite(request, "neu@test.local", [users.MCP_NUTZER], "de")

    assert links[0].startswith("https://companion.betahof.com/api/auth/verify?token=")


# --- KI-Bildprüfung (Nutzerwunsch 2026-11-19) --------------------------------
_IMG_DECO = {"kind": "url", "url": "https://img.example.org/cover.jpg", "alt": "", "anchor": _IMG_ANCHOR}


def test_review_hides_decoration_and_sets_descriptions(client, monkeypatch):
    from app import image_review

    source_id = client.post("/api/sources", json={"title": "Alt", "text": _IMG_TEXT}).json()["id"]
    sources = main_module._load_sources()
    sources[source_id]["images"] = [dict(_IMG_DECO), dict(_IMG_WEB)]
    main_module._save_sources(sources)
    calls = []

    def fake_review(source, title, context, alt):
        calls.append(source["url"])
        if source["url"].endswith("cover.jpg"):
            return {"relevant": False, "alt_de": "Buchcover", "alt_en": "Book cover"}
        return {"relevant": True, "alt_de": "Ein Teammodell", "alt_en": "A team model"}

    monkeypatch.setattr(image_review, "review_image", fake_review)

    assert main_module._review_source_images(source_id) == 2
    # Deko belegt keinen Chunk-Platz, das relevante Bild trägt beide Beschreibungen.
    chunk_images = [i for lst in _chunk_image_lists(source_id) for i in lst]
    assert [i["url"] for i in chunk_images] == ["https://img.example.org/a.jpg"]
    meta = {"source_id": source_id, "images_json": json.dumps(chunk_images)}
    assert main_module._chunk_images(meta, lang="en")[0].alt == "A team model"
    assert main_module._chunk_images(meta, lang="de")[0].alt == "Ein Teammodell"
    # Quellen-Fallback zeigt die Deko auch nicht.
    entry_meta = {"source_id": source_id, "images_json": json.dumps(main_module._load_sources()[source_id]["images"])}
    assert [i.src for i in main_module._chunk_images(entry_meta)] == ["https://img.example.org/a.jpg"]
    # Idempotent: zweiter Lauf schickt nichts mehr.
    assert main_module._review_source_images(source_id) == 0
    assert len(calls) == 2


def test_review_failure_leaves_image_unreviewed_and_visible(client, monkeypatch):
    source_id = client.post("/api/sources", json={"title": "Alt", "text": _IMG_TEXT}).json()["id"]
    sources = main_module._load_sources()
    sources[source_id]["images"] = [dict(_IMG_WEB)]
    main_module._save_sources(sources)

    assert main_module._review_source_images(source_id) == 0  # conftest: review_image -> None
    assert "relevant" not in main_module._load_sources()[source_id]["images"][0]


# --- Bilder von Hand zeigen/ausblenden (Nutzerwunsch 2026-11-19) ------------
def _source_with_reviewed_images(client):
    source_id = client.post("/api/sources", json={"title": "Alt", "text": _IMG_TEXT}).json()["id"]
    sources = main_module._load_sources()
    sources[source_id]["images"] = [
        {**_IMG_DECO, "relevant": False, "alt_de": "Buchcover", "alt_en": "Book cover"},
        {**_IMG_WEB, "relevant": True, "alt_de": "Teammodell", "alt_en": "Team model"},
    ]
    main_module._save_sources(sources)
    main_module._reassign_chunk_images(source_id, sources[source_id]["images"])
    return source_id


def test_list_source_images_shows_ai_verdict_in_requested_language(client):
    source_id = _source_with_reviewed_images(client)
    data = client.get(f"/api/sources/{source_id}/images", headers={"X-Lang": "en"}).json()
    assert [(i["alt"], i["relevant"], i["manual"]) for i in data] == [("Book cover", False, False), ("Team model", True, False)]


def test_manual_show_puts_image_into_chunks_and_survives_review(client, monkeypatch):
    from app import image_review

    source_id = _source_with_reviewed_images(client)
    res = client.patch(f"/api/sources/{source_id}/images", json={"key": _IMG_DECO["url"], "relevant": True})
    assert res.status_code == 200 and res.json()["manual"] is True and res.json()["relevant"] is True
    urls = [i["url"] for lst in _chunk_image_lists(source_id) for i in lst]
    assert _IMG_DECO["url"] in urls

    monkeypatch.setattr(image_review, "review_image", lambda *a, **k: {"relevant": False, "alt_de": "", "alt_en": ""})
    assert main_module._review_source_images(source_id) == 0
    assert main_module._load_sources()[source_id]["images"][0]["relevant"] is True


def test_manual_hide_removes_image_and_unknown_key_is_404(client):
    source_id = _source_with_reviewed_images(client)
    assert client.patch(f"/api/sources/{source_id}/images", json={"key": _IMG_WEB["url"], "relevant": False}).status_code == 200
    assert _chunk_image_lists(source_id) == [[] for _ in _chunk_image_lists(source_id)]
    assert client.patch(f"/api/sources/{source_id}/images", json={"key": "https://nope", "relevant": True}).status_code == 404


def test_source_images_endpoints_need_curator_role(client, anon_client):
    source_id = _source_with_reviewed_images(client)
    assert anon_client.get(f"/api/sources/{source_id}/images").status_code in (401, 403)
    assert anon_client.patch(f"/api/sources/{source_id}/images", json={"key": "x", "relevant": True}).status_code in (401, 403)


def test_source_list_shows_image_count_only_to_curators(client, anon_client):
    source_id = _source_with_reviewed_images(client)  # 2 Bilder, eins davon ausgeblendet
    mine = {s["id"]: s for s in client.get("/api/sources?include_text=false").json()}
    assert mine[source_id]["image_count"] == 2
    theirs = {s["id"]: s for s in anon_client.get("/api/sources?include_text=false").json()}
    assert theirs.get(source_id, {"image_count": 0})["image_count"] == 0


# Idee 918e687b: Antwort-Bewertung 1-5 hinter ANSWER_VARIANTS_ENABLED.
def _rating_ask_events(client, **extra):
    client.post("/api/sources", json={"title": "Q", "text": "Text."})
    res = client.post("/api/ask", json={"question": "Frage?", "is_first_message": True, **extra})
    return [json.loads(line) for line in res.text.splitlines()]


def _answer_events(events):
    return [e for e in events if e["type"] == "answer"]


def _rating_on(monkeypatch):
    monkeypatch.setenv("ANSWER_VARIANTS_ENABLED", "true")
    monkeypatch.setattr(varianten_rollout, "start", lambda *a, **kw: None)  # keine echten B/C-Läufe
    monkeypatch.setattr(main_module, "IS_DEV_ENVIRONMENT", False)


def test_rating_off_answer_event_has_no_log_id_and_entry_no_variant(client, monkeypatch):
    monkeypatch.delenv("ANSWER_VARIANTS_ENABLED", raising=False)
    monkeypatch.setattr(main_module, "IS_DEV_ENVIRONMENT", False)

    answers = _answer_events(_rating_ask_events(client))

    assert answers and all(set(a) == {"type", "answer"} for a in answers)
    entry = question_log.list_entries()[0]
    assert "variant" not in entry and "rating" not in entry


def test_rating_endpoint_is_404_when_off(client, monkeypatch):
    monkeypatch.delenv("ANSWER_VARIANTS_ENABLED", raising=False)

    res = client.post("/api/answer-rating", json={"log_id": "a" * 32, "rating": 3})

    assert res.status_code == 404


def test_rating_on_answer_event_carries_logged_id_and_entry_has_variant_a(client, monkeypatch):
    _rating_on(monkeypatch)

    answers = _answer_events(_rating_ask_events(client))

    entry = question_log.list_entries()[0]
    assert answers and all(a["log_id"] == entry["id"] for a in answers)
    assert entry["variant"] == "A"


def test_rating_variant_is_never_taken_from_request(client, monkeypatch):
    _rating_on(monkeypatch)

    _rating_ask_events(client, variant="Z")

    assert question_log.list_entries()[0]["variant"] == "A"


def test_rating_on_in_dev_gives_throwaway_hex_id_and_logs_nothing(client, monkeypatch):
    monkeypatch.setenv("ANSWER_VARIANTS_ENABLED", "true")  # client-Fixture: IS_DEV_ENVIRONMENT True
    monkeypatch.setattr(varianten_rollout, "start", lambda *a, **kw: None)

    answers = _answer_events(_rating_ask_events(client))

    assert answers and re.fullmatch(r"[0-9a-f]{32}", answers[0]["log_id"])
    assert question_log.list_entries() == []
    res = client.post("/api/answer-rating", json={"log_id": answers[0]["log_id"], "rating": 3})
    assert res.status_code == 200 and question_log.list_entries() == []


def test_rating_on_system_admin_gets_null_log_id(anon_client, monkeypatch):
    login(anon_client, "admin@test.local", users.SYSTEM_ADMIN)
    _rating_on(monkeypatch)

    answers = _answer_events(_rating_ask_events(anon_client))

    assert answers and all(a["log_id"] is None for a in answers)


def test_rating_stores_value_and_second_rating_changes_nothing(client, monkeypatch):
    _rating_on(monkeypatch)
    entry_id = _answer_events(_rating_ask_events(client))[0]["log_id"]

    assert client.post("/api/answer-rating", json={"log_id": entry_id, "rating": 4}).status_code == 200
    assert client.post("/api/answer-rating", json={"log_id": entry_id, "rating": 1}).status_code == 200

    entry = question_log.list_entries()[0]
    assert entry["rating"] == 4 and "rating" in entry["event_types"]


def test_rating_rejects_bad_values_and_formats(client, monkeypatch):
    _rating_on(monkeypatch)
    good = "a" * 32
    for body in (
        {"log_id": good, "rating": 0},
        {"log_id": good, "rating": 6},
        {"log_id": good, "rating": True},
        {"log_id": good, "rating": "3"},
        {"log_id": "nicht-hex", "rating": 3},
        {"log_id": "A" * 32, "rating": 3},
    ):
        assert client.post("/api/answer-rating", json=body).status_code == 422, body


def test_rating_unknown_id_is_200_without_change(client, monkeypatch):
    _rating_on(monkeypatch)
    _rating_ask_events(client)
    before = question_log.list_entries()

    res = client.post("/api/answer-rating", json={"log_id": "b" * 32, "rating": 3})

    assert res.status_code == 200 and question_log.list_entries() == before


def test_rating_is_rate_limited_after_30_per_hour(client, monkeypatch):
    _rating_on(monkeypatch)
    body = {"log_id": "b" * 32, "rating": 3}

    codes = [client.post("/api/answer-rating", json=body).status_code for _ in range(31)]

    assert codes[:30] == [200] * 30 and codes[30] == 429


def test_question_log_entry_out_has_rating_and_variant(admin_client):
    entry_id = question_log.log_question("Frage", variant="A")
    question_log.set_rating(entry_id, 2)

    entry = admin_client.get("/api/question-log").json()[0]

    assert entry["rating"] == 2 and entry["variant"] == "A"


def test_handoff_roundtrip_keeps_log_id_and_rating(client):
    turn = {**_HANDOFF_TURN, "log_id": "c" * 32, "rating": 4}
    token = client.post("/api/conversation-handoff", json={"history": [turn]}).json()["token"]

    got = client.get(f"/api/conversation-handoff/{token}").json()["history"][0]

    assert got["log_id"] == "c" * 32 and got["rating"] == 4


def test_handoff_without_log_id_and_rating_works(client):
    token = client.post("/api/conversation-handoff", json={"history": [_HANDOFF_TURN]}).json()["token"]

    got = client.get(f"/api/conversation-handoff/{token}").json()["history"][0]

    assert not got.get("log_id") and not got.get("rating")


def test_handoff_rejects_invalid_log_id_and_rating(client):
    for extra in ({"log_id": "xyz"}, {"rating": 6}, {"rating": 0}, {"rating": "3"}):
        res = client.post("/api/conversation-handoff", json={"history": [{**_HANDOFF_TURN, **extra}]})
        assert res.status_code == 422, extra


def test_answer_rating_endpoint_reachable_anonymously(anon_client, monkeypatch):
    monkeypatch.delenv("ANSWER_VARIANTS_ENABLED", raising=False)
    assert anon_client.post("/api/answer-rating", json={"log_id": "a" * 32, "rating": 3}).status_code == 404

    monkeypatch.setenv("ANSWER_VARIANTS_ENABLED", "true")
    assert anon_client.post("/api/answer-rating", json={"log_id": "a" * 32, "rating": 9}).status_code == 422


# Idee 918e687b: Der Datenschutz-Text zur Antwort-Bewertung erscheint nur bei
# ANSWER_VARIANTS_ENABLED=true; der Server entfernt den inaktiven Text.
@pytest.mark.parametrize(
    "page, rating_text, thumbs_text",
    [
        ("/datenschutz.html", "Bewertung von Antworten:", "Daumen-hoch/-runter-Feedbacks dazu"),
        ("/privacy.html", "Rating answers:", "thumbs-up/-down feedback you give on them"),
    ],
)
def test_privacy_page_rating_text_only_when_flag_set(anon_client, monkeypatch, page, rating_text, thumbs_text):
    monkeypatch.delenv("ANSWER_VARIANTS_ENABLED", raising=False)
    off = anon_client.get(page)
    assert off.status_code == 200
    assert rating_text not in off.text
    assert thumbs_text in off.text
    assert "answer-rating:" not in off.text

    monkeypatch.setenv("ANSWER_VARIANTS_ENABLED", "true")
    on = anon_client.get(page)
    assert on.status_code == 200
    assert rating_text in on.text
    assert thumbs_text not in on.text
    assert "answer-rating:" not in on.text


# --- Idee 621f83fa: Rolle Antwort-Qualitätsprüfer ---


def test_user_admin_cannot_grant_or_revoke_antwort_pruefer(anon_client):
    login(anon_client, "uadmin@test.local", users.USER_ADMIN)
    invite = anon_client.post(
        "/api/auth/invite", json={"email": "new@test.local", "role": users.ANTWORT_PRUEFER}
    )
    assert invite.status_code == 403
    users.invite_user("new@test.local", users.QUELLEN_PFLEGER, invited_by="test")
    grant = anon_client.put("/api/auth/users/new@test.local/roles", json={"roles": [users.ANTWORT_PRUEFER]})
    assert grant.status_code == 403
    users.invite_user("rev@test.local", users.ANTWORT_PRUEFER, invited_by="test")
    revoke = anon_client.put("/api/auth/users/rev@test.local/roles", json={"roles": []})
    assert revoke.status_code == 403


def test_system_admin_can_grant_and_revoke_antwort_pruefer(anon_client):
    login(anon_client, "root@test.local", users.SYSTEM_ADMIN)
    invite = anon_client.post(
        "/api/auth/invite", json={"email": "new@test.local", "role": users.ANTWORT_PRUEFER}
    )
    assert invite.status_code == 201
    revoke = anon_client.put("/api/auth/users/new@test.local/roles", json={"roles": [users.QUELLEN_PFLEGER]})
    assert revoke.status_code == 200
    grant = anon_client.put("/api/auth/users/new@test.local/roles", json={"roles": [users.ANTWORT_PRUEFER]})
    assert grant.status_code == 200
    assert grant.json()["roles"] == [users.ANTWORT_PRUEFER]


def test_ask_does_not_log_antwort_pruefer_questions(anon_client, monkeypatch):
    login(anon_client, "pruefer@test.local", users.ANTWORT_PRUEFER)
    monkeypatch.setattr(main_module, "IS_DEV_ENVIRONMENT", False)

    anon_client.post("/api/ask", json={"question": "Frage der Prüferin", "is_first_message": True})

    assert question_log.list_entries() == []


def test_restricted_source_hides_text_from_antwort_pruefer(client, anon_client):
    client.post(
        "/api/sources",
        json={"title": "Geschützt", "text": "Urheberrechtlich geschützter Inhalt.", "restricted": True},
    )
    login(anon_client, "pruefer@test.local", users.ANTWORT_PRUEFER)

    sources = anon_client.get("/api/sources").json()

    assert sources[0]["restricted"] is True
    assert sources[0]["text"] == ""


def test_user_admin_cannot_delete_antwort_pruefer_account(anon_client):
    login(anon_client, "uadmin@test.local", users.USER_ADMIN)
    users.invite_user("rev@test.local", users.ANTWORT_PRUEFER, invited_by="test")

    assert anon_client.delete("/api/auth/users/rev@test.local").status_code == 403
    assert users.get_user("rev@test.local") is not None


# Idee ec21da55: anonymes Quellen-Tracking (nur Gäste, nur Tageszähler).


def _tracking_days():
    return json.loads(source_tracking.FILE.read_text()) if source_tracking.FILE.exists() else {}


def _tracking_total(event):
    return sum(day.get(event, 0) for day in _tracking_days().values())


def test_track_counts_guest_event_per_day(anon_client):
    assert anon_client.post("/api/track", json={"event": "cite_open"}).status_code == 204
    assert _tracking_total("cite_open") == 1
    assert anon_client.post("/api/track", json={"event": "cite_open"}).status_code == 204
    assert _tracking_total("cite_open") == 2
    assert len(_tracking_days()) == 1


@pytest.mark.parametrize("event", ["cite_summary", "cite_reader", "used_reader", "cite_summary_original", "cite_translate", "cite_translation_link", "used_translation_link", "list_translation_link"])
def test_track_counts_new_translation_and_summary_events_for_guests(anon_client, event):
    # Idee daea2459: neue Klickarten; Gäste zählen, gespeichert wird nur Datum + Art + Anzahl.
    assert anon_client.post("/api/track", json={"event": event}).status_code == 204
    assert _tracking_total(event) == 1
    assert {k for day in _tracking_days().values() for k in day} == {event}


@pytest.mark.parametrize("event", ["cite_summary", "cite_translate", "cite_translation_link"])
def test_track_ignores_logged_in_users_for_new_events(anon_client, event):
    login(anon_client, "angemeldet@test.local", users.QUELLEN_PFLEGER)
    assert anon_client.post("/api/track", json={"event": event}).status_code == 204
    assert _tracking_days() == {}


def test_every_event_sent_by_the_frontend_is_a_known_event():
    # Idee daea2459 Nachtrag 4: ein Tippfehler im Frontend würde sonst mit 422 still verloren gehen.
    from pathlib import Path
    static = Path(__file__).resolve().parent.parent / "static"
    sent = set()
    for name in ("source-tracking.js", "source-translation.js", "import-list.js", "import-authors.js", "question-sources.js"):
        sent |= set(re.findall(r"track\('([a-z_]+)'", (static / name).read_text(encoding="utf-8")))
    sent |= {f"{a}_{k}" for a in ("cite", "used", "list") for k in ("original", "translation_link")}
    sent |= {"cite_reader", "used_reader"}  # `${area}_reader` in question-sources.js
    assert {"cite_open", "cite_summary", "cite_summary_original", "cite_translate", "used_summary", "list_summary", "list_author_filter"} <= sent
    assert sent <= set(source_tracking.EVENTS), sent - set(source_tracking.EVENTS)


@pytest.mark.parametrize("role", [None, users.QUELLEN_PFLEGER, users.USER_ADMIN, users.SYSTEM_ADMIN, users.ANTWORT_PRUEFER])
def test_track_ignores_logged_in_users(anon_client, role):
    login(anon_client, "angemeldet@test.local", role or users.QUELLEN_PFLEGER)
    assert anon_client.post("/api/track", json={"event": "cite_open"}).status_code == 204
    assert _tracking_days() == {}


@pytest.mark.parametrize(
    "body",
    [{"event": "gibtsnicht"}, {"event": "conversation"}, {}, {"event": "cite_open", "source_id": "x"}],
)
def test_track_rejects_invalid_bodies(anon_client, body):
    assert anon_client.post("/api/track", json=body).status_code == 422
    assert _tracking_days() == {}


def test_track_rate_limit_61st_call_per_minute(anon_client, monkeypatch):
    # Uhr anhalten: Unter Last dauern 61 Aufrufe sonst länger als das 60-s-Fenster.
    monkeypatch.setattr(ratelimit, "time", types.SimpleNamespace(monotonic=lambda: 1000.0))
    for _ in range(60):
        assert anon_client.post("/api/track", json={"event": "list_summary"}).status_code == 204
    assert anon_client.post("/api/track", json={"event": "list_summary"}).status_code == 429
    assert _tracking_total("list_summary") == 60


def test_track_logged_in_users_are_not_rate_limited(anon_client):
    # Session zuerst prüfen: Angemeldete verbrauchen kein Limit der Gast-IP.
    login(anon_client, "angemeldet@test.local", users.QUELLEN_PFLEGER)
    for _ in range(61):
        assert anon_client.post("/api/track", json={"event": "cite_open"}).status_code == 204


def test_tracking_file_holds_only_dates_and_event_names(anon_client):
    anon_client.post("/api/track", json={"event": "cite_author"})
    data = _tracking_days()
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}", next(iter(data)))
    assert {e for day in data.values() for e in day} <= set(source_tracking.COUNTER_EVENTS)
    raw = source_tracking.FILE.read_text()
    assert "testclient" not in raw and "@" not in raw and "source_id" not in raw


def test_tracking_deletes_days_older_than_730_days(anon_client):
    source_tracking.FILE.write_text(json.dumps({"2000-01-01": {"cite_open": 5}, "2999-01-01": {"cite_open": 1}}))
    anon_client.post("/api/track", json={"event": "cite_open"})
    days = _tracking_days()
    assert "2000-01-01" not in days
    assert "2999-01-01" in days


def test_tracking_corrupt_file_restarts_at_zero_and_logs_warning(anon_client, caplog):
    source_tracking.FILE.write_text("{kaputt")
    assert anon_client.post("/api/track", json={"event": "cite_open"}).status_code == 204
    assert not list(source_tracking.FILE.parent.glob("*.corrupt"))
    assert _tracking_total("cite_open") == 1
    assert any("source_tracking" in r.getMessage() for r in caplog.records)


def _ask_first(client_, first=True):
    return client_.post("/api/ask", json={"question": "Was ist der BetaCodex?", "is_first_message": first})


def test_ask_counts_guest_conversation_only_on_first_message(anon_client):
    _ask_first(anon_client)
    assert _tracking_total("conversation") == 1
    _ask_first(anon_client, first=False)
    assert _tracking_total("conversation") == 1


def test_ask_does_not_count_logged_in_conversation(anon_client):
    login(anon_client, "angemeldet@test.local", users.QUELLEN_PFLEGER)
    _ask_first(anon_client)
    assert _tracking_total("conversation") == 0


def test_ask_survives_tracking_failure(anon_client, monkeypatch):
    def boom(*_a):
        raise OSError("platte voll")

    monkeypatch.setattr(source_tracking, "record", boom)
    assert _ask_first(anon_client).status_code != 500


def test_access_log_filter_drops_track_but_keeps_other_paths():
    import logging

    def rec(path):
        return logging.LogRecord("uvicorn.access", logging.INFO, "", 0, '%s - "%s %s HTTP/%s" %d', ("1.2.3.4", "POST", path, "1.1", 204), None)

    f = main_module._HideSearchQuery()
    assert f.filter(rec("/api/track")) is False
    assert f.filter(rec("/api/ask")) is True


def test_track_endpoint_and_script_reachable_anonymously(anon_client):
    assert anon_client.post("/api/track", json={"event": "cite_open"}).status_code == 204
    response = anon_client.get("/source-tracking.js")
    assert response.status_code == 200


def test_source_tracking_summary_requires_system_admin(anon_client):
    assert anon_client.get("/api/source-tracking").status_code == 403
    login(anon_client, "pfleger@test.local", users.QUELLEN_PFLEGER)
    assert anon_client.get("/api/source-tracking").status_code == 403


def test_source_tracking_summary_for_system_admin_even_with_variants_off(admin_client, monkeypatch):
    monkeypatch.delenv("ANSWER_VARIANTS_ENABLED", raising=False)
    source_tracking.record("cite_open")
    source_tracking.record("conversation")
    source_tracking.record("conversation")
    response = admin_client.get("/api/source-tracking")
    assert response.status_code == 200
    counts = response.json()["counts"]
    assert counts["cite_open"] == {"period": 1, "total": 1}
    assert counts["conversation"] == {"period": 2, "total": 2}
    assert set(counts) == set(source_tracking.COUNTER_EVENTS)
    assert response.json()["by_variant"]["cite_open"]["b"] == {"period": 0, "total": 0}


def test_track_counts_per_variant_from_the_question_log_and_never_stores_the_id(anon_client):
    id_b = question_log.log_question("F?", variant="B")
    id_none = question_log.log_question("F?")  # Vergleich aus: kein Buchstabe
    for log_id in (id_b, id_none, "0" * 32, None):
        assert anon_client.post("/api/track", json={"event": "cite_open", **({"log_id": log_id} if log_id else {})}).status_code == 204
    assert anon_client.post("/api/track", json={"event": "cite_open", "log_id": "kein-hex"}).status_code == 422
    assert anon_client.post("/api/track", json={"event": "cite_open", "variant": "b"}).status_code == 422
    body = source_tracking.summary()
    assert body["counts"]["cite_open"] == {"period": 4, "total": 4}  # Gesamt zählt jeden Klick
    assert body["by_variant"]["cite_open"] == {"a": {"period": 0, "total": 0}, "b": {"period": 1, "total": 1},
                                              "c": {"period": 0, "total": 0}}
    assert id_b not in source_tracking.FILE.read_text()


def test_ask_counts_conversation_per_variant_only_with_comparison_on(anon_client, monkeypatch):
    monkeypatch.delenv("ANSWER_VARIANTS_ENABLED", raising=False)
    _ask_first(anon_client)
    assert {k for day in _tracking_days().values() for k in day} == {"conversation"}


def test_source_tracking_summary_filters_by_chosen_days(admin_client):
    from datetime import datetime, timedelta, timezone

    today = datetime.now(timezone.utc).date()
    days_ago = lambda n: (today - timedelta(days=n)).isoformat()
    source_tracking.FILE.write_text(json.dumps({
        days_ago(0): {"cite_open": 1},
        days_ago(10): {"cite_open": 2},
        days_ago(100): {"cite_open": 4},
        days_ago(400): {"cite_open": 8},
    }))
    expected = {7: 1, 30: 3, 90: 3, 365: 7, 730: 15}
    for days, period in expected.items():
        body = admin_client.get(f"/api/source-tracking?days={days}").json()
        assert body["days"] == days
        assert body["counts"]["cite_open"] == {"period": period, "total": 15}, days
    assert admin_client.get("/api/source-tracking").json()["days"] == 30


def test_source_tracking_summary_rejects_other_days(admin_client):
    for days in ("0", "1", "31", "-7", "abc", "100000"):
        assert admin_client.get(f"/api/source-tracking?days={days}").status_code == 422, days


def test_privacy_pages_describe_anonymous_source_tracking():
    static = Path(main_module.STATIC_DIR)
    de = (static / "datenschutz.html").read_text(encoding="utf-8")
    en = (static / "privacy.html").read_text(encoding="utf-8")
    de, en = " ".join(de.split()), " ".join(en.split())  # Zeilenumbrüche im HTML ignorieren
    for text, needles in (
        (de, ("Nutzungsstatistik der Quellen", "keine IP-Adresse", "kein Cookie", "Zähl-Aufrufe", "normale Fragen-Anfrage", "gekürzter IP-Adresse", "730 Tagen", "Art. 6 Abs. 1 lit. f")),
        (en, ("Source usage statistics", "no IP address", "no cookie", "counting requests", "normal question request", "shortened IP address", "730 days", "Art. 6(1)(f)")),
    ):
        for needle in needles:
            assert needle in text, needle


# Idee f0284ebb: Eingabeart (Mikrofon/Text) im Fragen-Log.
@pytest.mark.parametrize("mode", ["voice", "text"])
def test_ask_logs_input_mode(client, monkeypatch, mode):
    monkeypatch.setattr(main_module, "IS_DEV_ENVIRONMENT", False)

    client.post("/api/ask", json={"question": "Frage", "is_first_message": True, "input_mode": mode})

    assert question_log.list_entries()[0]["input_mode"] == mode


def test_ask_logs_input_mode_for_follow_up(client, monkeypatch):
    monkeypatch.setattr(main_module, "IS_DEV_ENVIRONMENT", False)

    client.post("/api/ask", json={"question": "Folge", "conversation_id": CID, "input_mode": "voice"})

    entry = question_log.list_entries()[0]
    assert entry["event_types"] == ["follow_up"] and entry["input_mode"] == "voice"


@pytest.mark.parametrize("body_extra", [{}, {"input_mode": None}])
def test_ask_without_input_mode_logs_no_key(client, monkeypatch, body_extra):
    monkeypatch.setattr(main_module, "IS_DEV_ENVIRONMENT", False)
    client.post("/api/sources", json={"title": "Q", "text": "Text."})

    res = client.post("/api/ask", json={"question": "Frage", "is_first_message": True, **body_extra})

    assert res.status_code == 200
    assert "input_mode" not in question_log.list_entries()[0]


@pytest.mark.parametrize("bad", ["audio", "", True, 1, "VOICE"])
def test_ask_rejects_invalid_input_mode(client, monkeypatch, bad):
    monkeypatch.setattr(main_module, "IS_DEV_ENVIRONMENT", False)

    res = client.post("/api/ask", json={"question": "Frage", "input_mode": bad})

    assert res.status_code == 422
    assert question_log.list_entries() == []


def test_ask_does_not_log_input_mode_in_dev_environment(client):
    client.post("/api/ask", json={"question": "Frage", "input_mode": "voice"})

    assert question_log.list_entries() == []


def test_ask_does_not_log_input_mode_for_system_admin(anon_client, monkeypatch):
    login(anon_client, "admin@test.local", users.SYSTEM_ADMIN)
    monkeypatch.setattr(main_module, "IS_DEV_ENVIRONMENT", False)

    anon_client.post("/api/ask", json={"question": "Frage", "input_mode": "voice"})

    assert question_log.list_entries() == []


def test_question_log_api_returns_input_mode_and_null_for_old_entries(admin_client):
    question_log.log_question("Neu", input_mode="voice")
    question_log.log_question("Alt")

    lst = {e["text"]: e for e in admin_client.get("/api/question-log").json()}
    single = admin_client.get(f"/api/question-log/{lst['Neu']['id']}").json()

    assert lst["Neu"]["input_mode"] == "voice"
    assert lst["Alt"]["input_mode"] is None
    assert single["input_mode"] == "voice"


@pytest.mark.parametrize("path", ["datenschutz.html", "privacy.html"])
def test_privacy_pages_mention_input_mode_and_no_longer_claim_local_speech(path):
    html = (Path(__file__).resolve().parent.parent / "static" / path).read_text(encoding="utf-8")
    flat = " ".join(html.split())

    assert ("eingesprochen oder als Text eingegeben" if path == "datenschutz.html"
            else "spoken using the microphone button or entered as text") in flat
    assert "vollständig lokal" not in flat and "entirely locally" not in flat


# Idee 31a81645: Note je Konversation über scope="conversation".
def _three_round_conversation(monkeypatch):
    _rating_on(monkeypatch)
    ids = [
        question_log.log_question(f"Frage {i}", conversation_id="k" * 32, first=i == 0, variant="A")
        for i in range(3)
    ]
    return ids


def test_conversation_rating_endpoint_sets_note_on_first_entry(client, monkeypatch):
    ids = _three_round_conversation(monkeypatch)

    res = client.post("/api/answer-rating", json={"log_id": ids[2], "rating": 4, "scope": "conversation"})

    assert res.status_code == 200
    entries = {e["id"]: e for e in question_log.list_entries()}
    assert entries[ids[0]]["conversation_rating"] == 4
    assert all("conversation_rating" not in entries[i] and "rating" not in entries[i] for i in ids[1:])


def test_conversation_rating_endpoint_second_note_changes_nothing(client, monkeypatch):
    ids = _three_round_conversation(monkeypatch)
    for rating in (4, 1):
        assert client.post("/api/answer-rating", json={"log_id": ids[1], "rating": rating, "scope": "conversation"}).status_code == 200

    assert {e["id"]: e for e in question_log.list_entries()}[ids[0]]["conversation_rating"] == 4


def test_answer_scope_default_and_explicit_behave_as_before(client, monkeypatch):
    ids = _three_round_conversation(monkeypatch)
    assert client.post("/api/answer-rating", json={"log_id": ids[1], "rating": 2}).status_code == 200
    assert client.post("/api/answer-rating", json={"log_id": ids[2], "rating": 3, "scope": "answer"}).status_code == 200

    entries = {e["id"]: e for e in question_log.list_entries()}
    assert entries[ids[1]]["rating"] == 2 and entries[ids[2]]["rating"] == 3
    assert all("conversation_rating" not in e for e in entries.values())


def test_conversation_rating_rejects_bad_scope_and_values(client, monkeypatch):
    _rating_on(monkeypatch)
    good = "a" * 32
    for body in (
        {"log_id": good, "rating": 3, "scope": "all"},
        {"log_id": good, "rating": 3, "scope": ""},
        {"log_id": good, "rating": 0, "scope": "conversation"},
        {"log_id": good, "rating": 6, "scope": "conversation"},
        {"log_id": good, "rating": "3", "scope": "conversation"},
        {"log_id": good, "rating": True, "scope": "conversation"},
    ):
        assert client.post("/api/answer-rating", json=body).status_code == 422, body


def test_conversation_rating_is_404_when_off(client, monkeypatch):
    monkeypatch.delenv("ANSWER_VARIANTS_ENABLED", raising=False)

    res = client.post("/api/answer-rating", json={"log_id": "a" * 32, "rating": 3, "scope": "conversation"})

    assert res.status_code == 404


def test_conversation_and_answer_ratings_share_the_rate_limit(client, monkeypatch):
    _rating_on(monkeypatch)
    bodies = [{"log_id": "b" * 32, "rating": 3}, {"log_id": "b" * 32, "rating": 3, "scope": "conversation"}]

    codes = [client.post("/api/answer-rating", json=bodies[i % 2]).status_code for i in range(31)]

    assert codes[:30] == [200] * 30 and codes[30] == 429


def test_conversation_rating_unknown_and_foreign_entries_change_nothing(client, monkeypatch):
    _rating_on(monkeypatch)
    question_log.log_feedback("Frage", "Antwort", "up")
    before = question_log.list_entries()

    for log_id in ("b" * 32, before[0]["id"]):
        res = client.post("/api/answer-rating", json={"log_id": log_id, "rating": 3, "scope": "conversation"})
        assert res.status_code == 200
    assert question_log.list_entries() == before


def test_conversation_rating_in_dev_stores_nothing(client, monkeypatch):
    monkeypatch.setenv("ANSWER_VARIANTS_ENABLED", "true")  # client-Fixture: IS_DEV_ENVIRONMENT True
    entry_id = question_log.log_question("Frage")
    before = question_log.list_entries()

    res = client.post("/api/answer-rating", json={"log_id": entry_id, "rating": 3, "scope": "conversation"})

    assert res.status_code == 200 and question_log.list_entries() == before


def test_conversation_rating_by_system_admin_stores_nothing(anon_client, monkeypatch):
    login(anon_client, "admin@test.local", users.SYSTEM_ADMIN)
    _rating_on(monkeypatch)
    entry_id = question_log.log_question("Frage")
    before = question_log.list_entries()

    res = anon_client.post("/api/answer-rating", json={"log_id": entry_id, "rating": 3, "scope": "conversation"})

    assert res.status_code == 200 and question_log.list_entries() == before


def test_question_log_entry_out_has_conversation_rating(admin_client):
    entry_id = question_log.log_question("Frage", variant="A")
    question_log.set_conversation_rating(entry_id, 5)

    assert admin_client.get("/api/question-log").json()[0]["conversation_rating"] == 5
    assert admin_client.get(f"/api/question-log/{entry_id}").json()["conversation_rating"] == 5


def test_handoff_roundtrip_keeps_conversation_rating_and_rejects_6(client):
    turn = {**_HANDOFF_TURN, "rating": 4, "conversation_rating": 4}
    token = client.post("/api/conversation-handoff", json={"history": [turn]}).json()["token"]

    assert client.get(f"/api/conversation-handoff/{token}").json()["history"][0]["conversation_rating"] == 4
    bad = {**_HANDOFF_TURN, "conversation_rating": 6}
    assert client.post("/api/conversation-handoff", json={"history": [bad]}).status_code == 422
