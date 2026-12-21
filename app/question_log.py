"""Speichert anonymisiert Ereignisse aus Konversation und Kreativ-Modus
(kein Bezug zu Nutzerkonto oder IP, nur Text + Zeitstempel + Version der Instanz, Idee 7a0fe1f7):
- "first_question" (Backlog #97): die erste Frage jeder Konversation -
  Grundlage für eine Trend-/Lücken-Analyse.
- "follow_up" (Idee 56580b6e): jede weitere Frage derselben Konversation.
  Einträge einer Konversation tragen dieselbe zufällige "conversation_id"
  (ohne Verknüpfung mit IP-Adresse oder Konto).
- "no_answer" (Nutzerwunsch 2026-09-01): eine Frage, auf die der Companion
  laut eigener Systemanweisung explizit keine (oder nur teilweise eine)
  Antwort aus den Quellen geben konnte (siehe app/main.py: NO_ANSWER_PHRASES).
- "feedback" (Nutzerwunsch 2026-09-01): Daumen-hoch/-runter zu einer
  konkreten Antwort (siehe static/question.js: attachFeedbackButtons).

Note je Konversation (Idee 31a81645): "conversation_rating" (1-5) steht einmalig am ersten Eintrag der
Konversation (set_conversation_rating; Popup im Chat, Variantenvergleich zählt sie vor den Rundennoten).

Antwortbewertung (Idee 6c29251b), nur bei ANSWER_VARIANTS_ENABLED befüllt:
- "variants": {"a": str, "b": str, "c": str} - drei Antwortvarianten zur
  selben Frage; "answer" bleibt die tatsächlich ausgespielte Antwort.
  Bewertet wird die ganze Konversation am Eintrag mit "first_question":
  jede Runde (Erst- und Folgefragen derselben conversation_id) braucht
  alle drei Varianten mit Status ok, und seit 30 Minuten (REVIEW_QUIET)
  kam keine neue Frage. "reviews" steht nur am ersten Eintrag. Beim Schreiben wie "answer"
  gekürzt (20000 Zeichen), aber MIT Bildmarkern [bild:n.m], damit Log und Bewertung das Bild an
  derselben Stelle zeigen wie der Chat ("answer" bleibt ohne Marker: Feedback-Abgleich);
  next_for_review kürzt nicht neu.
- "variant_sources": {"a": [...], "b": [...], "c": [...]} (Idee 01a4f0bd) - je Variante die
  Quellen der Antwort (Titel, Link, Ausschnitt, Hervorhebungen, Bilder; geschützte Quellen nur als
  Ausschnitt), in der Nummernfolge des Textes. Für die blinde Bewertung (/api/answer-review/next)
  und für System-Admins am Fragen-Log-Detail (GET /api/question-log/{id}, aufbereitet über
  routes_varianten.log_detail_view, Idee bb299e7a); die Liste gibt sie nie aus. Verschwindet mit dem Eintrag (730 Tage/Löschen).
- "reviews": {prüfer_email_normalisiert: {...}} - Bewertungen blinder
  Prüfer:innen. Die E-Mail (users._normalize_email) ist hier bewusst
  personenbezogen; sie bleibt auch nach einer Kontolöschung stehen
  (Nutzerentscheidung) und verschwindet mit dem Eintrag (730 Tage/Löschen).
  Je Prüfer: {"order": ["c","a","b"] (Slot 1..3 -> Variante, nie nach außen),
  "ranks": {"<slot>": rang}, "bad": [slot, ...] (höchstens 2),
  "updated_at": iso, "skips"?: n, "skipped_at"?: iso,
  "feedback"?: {"<buchstabe>": text} (Idee f92ffd8c: freiwilliger Freitext je Variante, Schlüssel =
  Variantenbuchstabe, damit er nach neuer Mischung bei seiner Variante bleibt; höchstens 2000 Zeichen;
  bleibt beim Zurückstellen; zählt nie für Vollständigkeit/Grenze 2, ändert updated_at nicht;
  nur die schreibende Person sieht ihn, solange die Bewertung unvollständig ist; nie die zweite Prüfer:in. Idee be8e40ba:
  System-Admins sehen im Fragen-Log (Detail) das Feedback VOLLSTÄNDIGER Bewertungen mit Name der Person - expert_ratings)}.
  Ohne "order" = zurückgestellt (skips>=1): zählt nie für die Grenze 2.
  Vollständig = alle Slots entweder bad oder mit eindeutigem Rang 1..n,
  n = 3 - len(bad). Für die Grenze 2 zählen vollständige Bewertungen und
  unvollständige Reservierungen mit updated_at jünger als 7 Tage.

Alle drei teilen sich dieselbe Datei/denselben Namensraum, damit sich das
Fragen-Log (question-log.html) chronologisch gemischt und nach Ereignistyp
filterbar darstellen lässt. Ausschlüsse (System-Admin, Antwort-Qualitätsprüfer:in, Dev/Stabil) prüft
einheitlich app/main.py: _should_log_question_event()."""
import logging
import math
import random
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

from app import jsonstore, llm, users
from app.version import APP_VERSION

BASE_DIR = Path(__file__).resolve().parent.parent
QUESTION_LOG_FILE = BASE_DIR / "data" / "question_log.json"

logger = logging.getLogger(__name__)

# Eigener Lock, nach demselben Muster wie in app/audit.py.
_question_log_lock = jsonstore.ProcessLock(lambda: QUESTION_LOG_FILE)


def _load() -> list[dict]:
    # Bewusst NICHT tolerant: eine kaputte Datei als leer zu lesen hieße, dass
    # der nächste Schreibvorgang den ganzen Bestand überschreibt (jede Frage
    # wird jetzt geloggt). Die Schreibwege fangen den Fehler über _writable().
    return jsonstore.load(QUESTION_LOG_FILE, [])


def _save(entries: list[dict]) -> None:
    # ponytail: ganze Datei pro Schreibvorgang (kompakt, ohne Einrückung);
    # SQLite erst, wenn das Log spürbar langsam wird.
    jsonstore.save(QUESTION_LOG_FILE, entries, indent=None)


def _writable() -> list[dict] | None:
    """Für jeden Schreibweg (unter _question_log_lock): lädt den Bestand oder
    gibt None zurück, wenn die Datei nicht lesbar ist - dann wird der Vorgang
    übersprungen, die Datei bleibt unverändert, der Chat läuft weiter."""
    try:
        return _load()
    except Exception:
        logger.exception("Fragen-Log nicht lesbar - Schreibvorgang übersprungen")
        return None


def _try_save(entries: list[dict]) -> bool:
    """Für die Logging-Schreibwege: ein Schreibfehler (z.B. Platte voll) darf
    den Chat nicht abbrechen. Löschwege rufen _save() direkt auf."""
    try:
        _save(entries)
        return True
    except Exception:
        logger.exception("Fragen-Log nicht schreibbar")
        return False


def _append(entry: dict) -> str | None:
    """Gibt die vergebene id zurück - log_question() reicht sie weiter, damit
    app/main.py die Antwort nachträglich per set_answer() ergänzen kann,
    sobald sie feststeht (siehe dortiger Kommentar, warum das Loggen selbst
    schon VOR der Antwort-Erzeugung passiert)."""
    with _question_log_lock:
        entries = _writable()
        if entries is None:
            return None
        entry_id = uuid.uuid4().hex
        # Idee 7a0fe1f7: Version je Eintrag, um Antwortqualität über Versionen zu vergleichen.
        entries.append(
            {"version": APP_VERSION, **entry, "id": entry_id, "timestamp": datetime.now(timezone.utc).isoformat()}
        )
        return entry_id if _try_save(entries) else None


def log_question(
    text: str, conversation_id: str | None = None, first: bool = True, variant: str | None = None,
    input_mode: str | None = None,
) -> str | None:
    """first=False: Folgefrage ("follow_up") statt "first_question".
    variant (Idee 918e687b): Antwortweise, nur bei aktiver Bewertung gesetzt.
    input_mode (Idee f0284ebb): "voice" oder "text", nur wenn vom Client gesetzt."""
    entry = {"event_types": ["first_question" if first else "follow_up"], "text": text}
    if variant is not None:
        entry["variant"] = variant
    if input_mode is not None:
        entry["input_mode"] = input_mode
    if conversation_id:
        entry["conversation_id"] = conversation_id
    return _append(entry)


def _clip_variant(text: str) -> str:
    text = text or ""
    return text if len(text) <= VARIANT_MAX_CHARS else text[: VARIANT_MAX_CHARS - 1] + "…"


def set_answer(entry_id: str, answer: str, served: str | None = None, meta: dict[str, dict] | None = None,
               prompts: dict[str, int | None] | None = None) -> None:
    """Nutzerwunsch (Livegang-Vorbereitung, 2026-09-10): ergänzt einen
    first_question-Eintrag nachträglich um die Antwort. log_question() läuft
    bewusst schon VOR der eigentlichen RAG-Suche/Antwort-Erzeugung (siehe
    app/main.py: ask() - damit auch Fragen ohne Treffer für die
    Lücken-Analyse erfasst werden) - die Antwort steht deshalb erst hier,
    einen Schritt später, fest. Kein Fehler, falls die id inzwischen
    gelöscht wurde (z.B. durch die Löschfunktion, während die Antwort noch
    lief) - dann bleibt einfach nichts zu ergänzen."""
    with _question_log_lock:
        entries = _writable()
        if entries is None:
            return
        for entry in entries:
            if entry.get("id") == entry_id:
                entry["answer"] = llm.strip_image_markers(answer)
                if served:  # Idee 6293338a: ausgespielte Variante (a/b/c) und Kennung im selben Schreibvorgang
                    entry.setdefault("variants", {})[served] = _clip_variant(answer)
                    entry["variant"] = served.upper()
                if meta:
                    entry.setdefault("variant_meta", {}).update(meta)
                if prompts:  # Idee 9f755652: Version der Anweisung je Variante (None = Repo-Text)
                    entry.setdefault("prompts", {}).update(prompts)
                _try_save(entries)
                return


def add_event_type(entry_id: str, event_type: str) -> bool:
    """Ergänzt einen bestehenden Eintrag um einen weiteren event_type, statt
    für dieselbe Frage einen komplett separaten Eintrag anzulegen (Bug
    2026-09-14, per Screenshot gemeldet: eine Frage, die sowohl "erste
    Frage" als auch z.B. "keine Antwort gefunden" war, tauchte bisher
    zweimal im Log auf, jeweils nur mit einem Label). Wird von app/main.py
    für "no_answer" genutzt, wenn dieselbe Anfrage bereits einen
    first_question-Eintrag hat (log_id bekannt - kein
    Text-Abgleich nötig, da beide Ereignisse aus demselben ask()-Aufruf
    stammen). Gibt False zurück, wenn die id nicht (mehr) existiert (z.B.
    zwischenzeitlich gelöscht)."""
    with _question_log_lock:
        entries = _writable()
        if entries is None:
            return False
        for entry in entries:
            if entry.get("id") == entry_id:
                event_types = entry.setdefault("event_types", [])
                if event_type not in event_types:
                    event_types.append(event_type)
                    return _try_save(entries)
                return True
        return False


def set_rating(entry_id: str, rating: int) -> bool:
    """Idee 918e687b: Bewertung 1-5 je Antwort. Nur Frage-Einträge
    (first_question/follow_up), nur einmal; False bei sonstigem Eintrag,
    schon vorhandener Bewertung, unbekannter id oder nicht schreibbarem Log."""
    with _question_log_lock:
        entries = _writable()
        if entries is None:
            return False
        for entry in entries:
            if entry.get("id") == entry_id:
                event_types = entry.setdefault("event_types", [])
                if "rating" in entry or not {"first_question", "follow_up"} & set(event_types):
                    return False
                entry["rating"] = rating
                if "rating" not in event_types:
                    event_types.append("rating")
                return _try_save(entries)
        return False


def set_conversation_rating(entry_id: str, rating: int) -> bool:
    """Idee 31a81645: Note 1-5 je Konversation, gespeichert am ersten Eintrag der Konversation
    ("conversation_rating"). entry_id = irgendeine Runde. Nur Frage-Einträge, nur einmal; False bei
    sonstigem Eintrag, vorhandener Note, unbekannter id oder nicht schreibbarem Log."""
    with _question_log_lock:
        entries = _writable()
        if entries is None:
            return False
        first = next((g[0] for g in _turns(entries).values() if any(e["id"] == entry_id for e in g)), None)
        if first is None or "conversation_rating" in first:
            return False
        first["conversation_rating"] = rating
        event_types = first.setdefault("event_types", [])
        if "rating" not in event_types:
            event_types.append("rating")
        return _try_save(entries)


def log_feedback(
    question: str, answer: str, feedback: str, mode: str = "conversation", conversation_id: str | None = None
) -> None:
    """Feedback kommt über einen eigenen, späteren Request ohne Bezug zu
    einer evtl. schon geloggten id (siehe /api/answer-feedback). Abgleich:
    1. Mit conversation_id: neuester Eintrag mit gleicher ID, gleichem
       Fragetext UND gleicher Antwort, sonst der neueste mit ID + Text (die
       ID allein reicht nie - sonst landete das Feedback bei einer anderen
       Frage des Chats). Die Antwort ist nur Vorrang, kein Muss: bei einer
       Absage steht im Log der kurze Satz, das Frontend schickt die lange
       Erklärung.
    2. Sonst (und ohne Treffer) wie bisher über den exakten Frage- UND
       Antworttext: eine identische Kombination ist praktisch immer
       derselbe reale Konversations-Turn (Antworten sind frei generierter
       Text, eine zufällige Kollision ist nicht realistisch).
    Bei einem Treffer wird "feedback" dort ergänzt statt eines separaten
    Eintrags - sonst ein eigener Eintrag (mit conversation_id, falls
    bekannt). Feedback aus dem Kreativ-Modus (mode="creative", text =
    Anweisung, answer = erzeugter Text) bekommt das zusätzliche Feld "mode",
    damit das Fragen-Log es kennzeichnen kann."""
    extra = {} if mode == "conversation" else {"mode": mode}
    with _question_log_lock:
        entries = _writable()
        if entries is None:
            return
        match = None
        if conversation_id:
            same = [e for e in reversed(entries) if e.get("conversation_id") == conversation_id and e.get("text") == question]
            match = next((e for e in same if e.get("answer") == answer), same[0] if same else None)
        if match is None:
            match = next(
                (e for e in reversed(entries) if e.get("text") == question and e.get("answer") == answer), None
            )
        if match is not None:
            event_types = match.setdefault("event_types", [])
            if "feedback" not in event_types:
                event_types.append("feedback")
            match["feedback"] = feedback
            match.update(extra)
            _try_save(entries)
            return
    new_entry = {"event_types": ["feedback"], "text": question, "answer": answer, "feedback": feedback, **extra}
    if conversation_id:
        new_entry["conversation_id"] = conversation_id
    _append(new_entry)


def log_creative(instruction: str, document: str, section: bool) -> None:
    """2026-09-24: jede Anfrage im Kreativ-Modus der Oberfläche - Anweisung
    + erzeugter Text (bei section=True nur der überarbeitete Abschnitt),
    anonym. Gleiche Kürzung wie beim Feedback (app/main.py:
    ANSWER_FEEDBACK_MAX_*), damit späteres Daumen-Feedback per exaktem
    Text-Abgleich (log_feedback) in DIESEN Eintrag wandert."""
    entry = {"event_types": ["creative"], "text": instruction[:2000], "answer": document[:20000], "mode": "creative"}
    if section:
        entry["section"] = True
    _append(entry)


def log_mcp(instruction: str, document: str) -> None:
    """2026-09-24: Aufruf des Kreativ-Modus über MCP (app/mcp_server.py) -
    wie Kreativ-Feedback Anweisung + erzeugter Text, aber bewusst OHNE Konto:
    das Fragen-Log bleibt anonym, die Zuordnung zum Schlüssel steht nur im
    Verbrauchsprotokoll (app/usage.py)."""
    _append({"event_types": ["mcp"], "text": instruction[:2000], "answer": document[:20000], "mode": "mcp"})


def list_entries() -> list[dict]:
    # Nicht lesbare Datei: leere Liste, nichts speichern (Datei bleibt).
    with _question_log_lock:
        entries = _writable()
        if entries is None:
            return []
        # Rückwärtskompatibel: vor der Einführung mehrerer Ereignistypen
        # gespeicherte Einträge haben noch kein event_type-Feld; vor der
        # Löschfunktion (Nutzerwunsch, Livegang-Vorbereitung 2026-09-10)
        # gespeicherte Einträge haben noch keine id - einmalig vergeben und
        # SOFORT persistieren, damit sie über mehrere list_entries()-Aufrufe
        # hinweg stabil bleibt (sonst würde ein zuvor angezeigtes id beim
        # nächsten Laden nicht mehr zum tatsächlichen Eintrag passen). Die
        # Migration läuft unter dem Lock, damit sie keinen parallelen
        # Schreibvorgang (z.B. set_answer) überschreibt.
        changed = False
        for entry in entries:
            # Migration (2026-09-14): vor der Mehrfach-Label-Fähigkeit gespeicherte
            # Einträge haben noch das alte einzelne "event_type"-Feld statt der
            # neuen "event_types"-Liste.
            if "event_types" not in entry:
                entry["event_types"] = [entry.pop("event_type", "first_question")]
                changed = True
            if "id" not in entry:
                entry["id"] = uuid.uuid4().hex
                changed = True
        if changed:
            _save(entries)
    return sorted(entries, key=lambda e: e["timestamp"], reverse=True)


def get_entry(entry_id: str) -> dict | None:
    return next((e for e in list_entries() if e["id"] == entry_id), None)


def purge_older_than(days: int) -> int:
    """Löscht alle Einträge, die älter als `days` Tage sind (Aufbewahrungsfrist,
    siehe app/main.py: QUESTION_LOG_RETENTION_DAYS), und gibt die Anzahl der
    gelöschten Einträge zurück. Jeder Eintrag hat einen Zeitstempel (siehe
    _append)."""
    cutoff = datetime.now(timezone.utc) - timedelta(days=days)
    with _question_log_lock:
        entries = _writable()
        if entries is None:
            return 0
        kept = [e for e in entries if datetime.fromisoformat(e["timestamp"]) >= cutoff]
        if len(kept) != len(entries):
            _save(kept)
        return len(entries) - len(kept)


def delete_entry(entry_id: str) -> bool:
    """Löscht einen einzelnen Fragen-Log-Eintrag (jeden event_type - erste
    Frage, unbeantwortete Frage, Feedback) unwiderruflich. Gibt False
    zurück, wenn keine id passte (z.B. schon gelöscht/nie existiert), statt
    einen Fehler zu werfen - der Aufrufer entscheidet, ob das ein 404 wird."""
    with _question_log_lock:
        entries = _writable()
        if entries is None:
            return False
        remaining = [e for e in entries if e.get("id") != entry_id]
        if len(remaining) == len(entries):
            return False
        _save(remaining)
        return True


def delete_conversation(conversation_id: str) -> int:
    """Löscht alle Einträge einer Konversation (Idee 56580b6e) und gibt die
    Anzahl zurück - 0 bei unbekannter ID (der Aufrufer macht daraus ein 404)."""
    with _question_log_lock:
        entries = _writable()
        if entries is None:
            return 0
        remaining = [e for e in entries if e.get("conversation_id") != conversation_id]
        removed = len(entries) - len(remaining)
        if removed:
            _save(remaining)
        return removed


# --- Antwortbewertung (Idee 6c29251b) ---

VARIANT_MAX_CHARS = 20000  # wie app/main.py: ANSWER_FEEDBACK_MAX_ANSWER_CHARS
REVIEWS_PER_ENTRY = 2
RESERVATION_DAYS = 7
SKIP_PAUSE_DAYS = 3
MAX_SKIPS = 2
_SLOTS = (1, 2, 3)
REVIEW_QUIET = timedelta(minutes=30)  # Konversation gilt als fertig, wenn so lange keine Frage mehr kam


def set_variants(entry_id: str, variants: dict[str, str], meta: dict[str, dict] | None = None,
                 prompts: dict[str, int | None] | None = None, sources: dict[str, list] | None = None) -> bool:
    """Ergänzt die übergebenen Varianten (gekürzt wie "answer") und optional
    je Schlüssel variant_meta (status, model, cost_eur, seconds, started) in
    einem Schreibvorgang; nicht übergebene Schlüssel bleiben unverändert.
    sources = Quellen je Variante (variant_sources), je Schlüssel ersetzt.
    prompts = Version der Anweisung je Variante (None = Repo-Text), wird zusammengeführt."""
    clean = {key: _clip_variant(text) for key, text in variants.items()}
    with _question_log_lock:
        entries = _writable()
        if entries is None:
            return False
        for entry in entries:
            if entry.get("id") == entry_id:
                if clean:
                    entry.setdefault("variants", {}).update(clean)
                if meta:
                    entry.setdefault("variant_meta", {}).update(meta)
                if prompts:
                    entry.setdefault("prompts", {}).update(prompts)
                if sources:
                    entry.setdefault("variant_sources", {}).update(sources)
                return _try_save(entries)
        return False


def set_review_title(entry_id: str, title: str) -> bool:
    """Kurzüberschrift langer Fragen für die Antwortbewertung (einmal erzeugt, bleibt am Eintrag)."""
    with _question_log_lock:
        entries = _writable()
        if entries is None:
            return False
        for entry in entries:
            if entry.get("id") == entry_id:
                entry["review_title"] = title
                return _try_save(entries)
        return False


def _now(now: datetime | None) -> datetime:
    return now or datetime.now(timezone.utc)


def _variants_ok(entry: dict) -> bool:
    variants = entry.get("variants")
    meta = entry.get("variant_meta")
    # Idee 6293338a: Absagen von A zählen mit; ein Teiltext (Meta nicht "ok") nie. Alteinträge ohne Meta bleiben.
    meta_ok = not meta or all((meta.get(k) or {}).get("status") == "ok" for k in "abc")
    return (
        isinstance(variants, dict)
        and all(isinstance(variants.get(k), str) and variants[k].strip() for k in "abc")
        and meta_ok
    )


def _turns(entries: list[dict]) -> dict[str, list[dict]]:
    """Runden je Konversation (Erst- und Folgefragen nach Zeit), Schlüssel = ID des ersten Eintrags.
    Einträge ohne conversation_id sind eine Konversation mit einer Runde."""
    groups: dict[str, list[dict]] = {}
    for e in entries:
        if {"first_question", "follow_up"} & set(e.get("event_types", [])):
            groups.setdefault(e.get("conversation_id") or e["id"], []).append(e)
    out = {}
    for group in groups.values():
        group.sort(key=lambda e: e.get("timestamp", ""))
        out[group[0]["id"]] = group
    return out


def _reviewable(entry: dict, turns: list[dict] | None, now: datetime) -> bool:
    """Bewertet wird die ganze Konversation am ersten Eintrag: jede Runde mit A, B und C "ok",
    seit REVIEW_QUIET keine neue Frage."""
    return (
        bool(turns)
        and "first_question" in entry.get("event_types", [])
        and all(_variants_ok(t) for t in turns)
        and now - datetime.fromisoformat(turns[-1]["timestamp"]) >= REVIEW_QUIET
    )


def _complete(review: dict) -> bool:
    bad = review.get("bad", [])
    return bool(review.get("order")) and len(review.get("ranks", {})) == 3 - len(bad) and len(bad) < 3


def _counts(review: dict, now: datetime) -> bool:
    """Zählt die Bewertung für die Grenze 2 (vollständig oder frische Reservierung)?"""
    if not review.get("order"):
        return False
    if _complete(review):
        return True
    return now - datetime.fromisoformat(review["updated_at"]) < timedelta(days=RESERVATION_DAYS)


def _others_complete(entry: dict, email: str) -> int:
    return sum(1 for e, r in entry.get("reviews", {}).items() if e != email and _complete(r))


def _may_get_again(review: dict, now: datetime) -> bool:
    """Eigener Eintrag ohne Reservierung: nur nach einmaligem Zurückstellen und 3 Tagen Pause."""
    if review.get("order"):
        return False
    return review.get("skips", 0) < MAX_SKIPS and now >= datetime.fromisoformat(review["skipped_at"]) + timedelta(
        days=SKIP_PAUSE_DAYS
    )


def _view(entry: dict, review: dict, turns: list[dict]) -> dict:
    letters = review["order"]
    return {
        "entry_id": entry["id"],
        "text": entry["text"],
        "title": entry.get("review_title"),
        "turns": [
            {
                "question": t["text"],
                "answers": [
                    {
                        "slot": i + 1,
                        "text": t["variants"][letters[i]],
                        "sources": list((t.get("variant_sources") or {}).get(letters[i]) or []),
                    }
                    for i in range(3)
                ],
            }
            for t in turns
        ],
        "ranks": dict(review.get("ranks", {})),
        "bad": list(review.get("bad", [])),
        "feedback": {str(i + 1): review["feedback"][c] for i, c in enumerate(letters) if (review.get("feedback") or {}).get(c)},
    }


def next_for_review(email: str, now: datetime | None = None):
    """Nächste Frage für diese Prüfer:in: zuerst die eigene unvollständige,
    sonst die älteste mit den wenigsten zählenden Bewertungen (0 vor 1).
    Reserviert sofort (order wird gespeichert). None = nichts offen,
    "unavailable" = Log nicht lesbar/schreibbar. Nie Buchstaben/order nach außen."""
    email = users._normalize_email(email)
    now = _now(now)
    with _question_log_lock:
        entries = _writable()
        if entries is None:
            return "unavailable"
        turns = _turns(entries)
        ready = [e for e in entries if _reviewable(e, turns.get(e["id"]), now)]
        mine = [e for e in ready if (e.get("reviews", {}).get(email) or {}).get("order")]
        for entry in mine:
            review = entry["reviews"][email]
            if not _complete(review) and _others_complete(entry, email) < REVIEWS_PER_ENTRY:
                return _view(entry, review, turns[entry["id"]])
        best = None
        for entry in ready:
            reviews = entry.get("reviews", {})
            if email in reviews and not _may_get_again(reviews[email], now):
                continue
            count = sum(1 for r in reviews.values() if _counts(r, now))
            if count >= REVIEWS_PER_ENTRY:
                continue
            key = (count, entry["timestamp"])
            if best is None or key < best[0]:
                best = (key, entry)
        if best is None:
            return None
        entry = best[1]
        order = list("abc")
        random.shuffle(order)
        old = entry.setdefault("reviews", {}).get(email, {})
        review = {"order": order, "ranks": {}, "bad": [], "updated_at": now.isoformat()}
        if old.get("skips"):
            review["skips"] = old["skips"]
        if old.get("feedback"):
            review["feedback"] = old["feedback"]
        entry["reviews"][email] = review
        return _view(entry, review, turns[entry["id"]]) if _try_save(entries) else "unavailable"


def save_review(entry_id: str, email: str, ranks: dict[int, int], bad: set[int], now: datetime | None = None) -> str:
    """Ersetzt den Stand der Bewertung (idempotent). ValueError bei ungültigen
    Rängen; sonst "ok" | "not_found" | "conflict" | "unavailable"."""
    n = 3 - len(bad)
    if (
        not bad <= set(_SLOTS)
        or n < 1
        or not set(ranks) <= set(_SLOTS) - bad
        or len(set(ranks.values())) != len(ranks)
        or not all(1 <= r <= n for r in ranks.values())
    ):
        raise ValueError("invalid ranking")
    email = users._normalize_email(email)
    now = _now(now)
    with _question_log_lock:
        entries = _writable()
        if entries is None:
            return "unavailable"
        entry = next((e for e in entries if e.get("id") == entry_id), None)
        review = ((entry or {}).get("reviews") or {}).get(email)
        if not review or not review.get("order"):
            return "not_found"
        if not _complete(review) and _others_complete(entry, email) >= REVIEWS_PER_ENTRY:
            return "conflict"
        review["ranks"] = {str(s): r for s, r in sorted(ranks.items())}
        review["bad"] = sorted(bad)
        review["updated_at"] = now.isoformat()
        return "ok" if _try_save(entries) else "unavailable"


def skip_review(entry_id: str, email: str, now: datetime | None = None) -> str:
    """Stellt die Frage für diese Person zurück: gibt sie sofort für andere
    frei; für sie selbst nach 3 Tagen wieder (1. Mal), nach dem 2. Mal nie."""
    email = users._normalize_email(email)
    now = _now(now)
    with _question_log_lock:
        entries = _writable()
        if entries is None:
            return "unavailable"
        entry = next((e for e in entries if e.get("id") == entry_id), None)
        review = ((entry or {}).get("reviews") or {}).get(email)
        if not review or not review.get("order") or _complete(review):
            return "not_found"
        entry["reviews"][email] = {
            "ranks": {},
            "bad": [],
            "skips": review.get("skips", 0) + 1,
            "skipped_at": now.isoformat(),
            "updated_at": now.isoformat(),
        }
        if review.get("feedback"):
            entry["reviews"][email]["feedback"] = review["feedback"]
        return "ok" if _try_save(entries) else "unavailable"


def save_feedback(entry_id: str, email: str, slot: int, text: str) -> str:
    """Setzt das Feedback zu einem Slot (getrimmt; leer löscht). Nur mit eigener Reservierung.
    "ok" | "not_found" | "unavailable". Rührt Ränge und updated_at nicht an, kein Schreibvorgang bei gleichem Text."""
    email = users._normalize_email(email)
    text = text.strip()
    with _question_log_lock:
        entries = _writable()
        if entries is None:
            return "unavailable"
        entry = next((e for e in entries if e.get("id") == entry_id), None)
        review = ((entry or {}).get("reviews") or {}).get(email)
        if not review or not review.get("order"):
            return "not_found"
        letter = review["order"][slot - 1]
        feedback = review.get("feedback") or {}
        if feedback.get(letter, "") == text:
            return "ok"
        if text:
            feedback[letter] = text
        else:
            feedback.pop(letter, None)
        if feedback:
            review["feedback"] = feedback
        else:
            review.pop("feedback", None)
        return "ok" if _try_save(entries) else "unavailable"


# --- Bewertungsübersicht (Idee be8e40ba) ---

BACKLOG_DAYS = 30  # Zeitfenster fürs Tempo und die aktiven Prüfer:innen


def expert_states(entries: list[dict], now: datetime | None = None) -> dict[str, tuple[int, bool]]:
    """Je Konversation (Schlüssel = ID des ersten Eintrags): (vollständige Bewertungen, höchstens 2; bewertbar?).
    Nur Konversationen, die bewertbar sind oder schon eine vollständige Bewertung haben. Rohe Einträge übergeben."""
    now = _now(now)
    turns = _turns(entries)
    out = {}
    for entry in entries:
        group = turns.get(entry.get("id"))
        if not group:
            continue
        done = min(sum(1 for r in (entry.get("reviews") or {}).values() if _complete(r)), REVIEWS_PER_ENTRY)
        reviewable = _reviewable(entry, group, now)
        if reviewable or done:
            out[entry["id"]] = (done, reviewable)
    return out


def review_backlog(now: datetime | None = None) -> dict | None:
    """Rückstau der Expertenbewertung für System-Admins. None = Log nicht lesbar (kein falsches "0 offen").
    weeks = Wochen bis zum Abbau bei dem Tempo der letzten BACKLOG_DAYS Tage (0 ohne Rückstau, None ohne Hochrechnung:
    weniger als 2 aktive Prüfer:innen); die Anzeige zeigt das Tempo gerundet, weeks rechnet mit dem genauen Wert."""
    now = _now(now)
    with _question_log_lock:
        entries = _writable()
        if entries is None:
            return None
        states = expert_states(entries, now)
        cutoff = now - timedelta(days=BACKLOG_DAYS)
        recent = [
            (email, r) for e in entries for email, r in (e.get("reviews") or {}).items()
            if _complete(r) and datetime.fromisoformat(r["updated_at"]) >= cutoff
        ]
    # Entfernte Konten und entzogene Rollen bewerten nicht mehr: zählen nicht fürs Tempo.
    current = {email for email in {e for e, _ in recent} if users.has_role(email, users.ANTWORT_PRUEFER)}
    recent = [pair for pair in recent if pair[0] in current]
    none = sum(1 for done, ok in states.values() if ok and done == 0)
    partial = sum(1 for done, ok in states.values() if ok and done == 1)
    active = len(current)
    pace = len(recent) * 7 / BACKLOG_DAYS
    waiting = none + partial
    weeks = 0 if not waiting else math.ceil((REVIEWS_PER_ENTRY * none + partial) / pace) if active >= 2 else None
    return {
        "waiting": waiting, "none": none, "partial": partial,
        "done": sum(1 for done, _ in states.values() if done == REVIEWS_PER_ENTRY),
        "active_reviewers": active, "reviews_per_week": round(pace, 1), "weeks": weeks,
    }


def expert_ratings(entry: dict) -> list[dict]:
    """Vollständige Bewertungen am ersten Eintrag für System-Admins: Name (sonst E-Mail), E-Mail und je Variante
    Rang (None = Mülleimer) und Feedback (None = keins). Unvollständige und zurückgestellte fehlen samt Feedback."""
    out = []
    for email, review in sorted((entry.get("reviews") or {}).items(), key=lambda kv: kv[1].get("updated_at", "")):
        if not _complete(review):
            continue
        person = users.get_user(email) or {}
        variants = {}
        for slot, letter in enumerate(review["order"], start=1):
            trash = slot in review["bad"]
            variants[letter] = {
                "rank": None if trash else review["ranks"][str(slot)],
                "feedback": (review.get("feedback") or {}).get(letter) or None,
            }
        out.append({"name": person.get("name") or email, "email": email, "variants": dict(sorted(variants.items()))})
    return out


# --- Kosten x blinde Bewertung (Idee c17c5b0f) ---

def variant_rows(month: str) -> list[dict]:
    """Eine Zeile je Frage und Variante mit variant_meta im Monat (UTC): Datum,
    Variante, meta und die Ränge der vollständigen Bewertungen (Mülleimer = 3).
    Einträge ohne variant_meta (Altdaten) fehlen. Liest nur das Fragen-Log,
    nie das Verbrauchsprotokoll (Testkanäle varianten_* bleiben draußen)."""
    from app.varianten_rollout import with_effective_status  # lazy: das Rollout importiert dieses Modul

    rows = []
    entries = list_entries()
    turns = _turns(entries)
    for raw in entries:
        if not str(raw.get("timestamp", "")).startswith(month):
            continue
        entry = with_effective_status(raw)
        conv = turns.get(entry["id"])  # nur am ersten Eintrag: Kosten aller Runden der Konversation
        reviews = [r for r in (entry.get("reviews") or {}).values() if _complete(r)]
        for variant, meta in (entry.get("variant_meta") or {}).items():
            ranks, bad = [], 0
            for review in reviews:
                slot = review["order"].index(variant) + 1
                trash = slot in review["bad"]
                bad += trash
                ranks.append(3 if trash else review["ranks"][str(slot)])
            rows.append({"date": entry["timestamp"][:10], "variant": variant, "meta": meta, "ranks": ranks, "bad": bad,
                         "conv_cost": _conversation_cost(conv, variant) if conv else None})
    return rows


def _conversation_cost(turns: list[dict], variant: str) -> float | None:
    """Summe der Kosten dieser Variante über alle Runden; None, wenn eine Runde nicht ok ist
    oder ihre Kosten unbekannt sind (eine Teilsumme würde Kosten je Sieg zu niedrig zeigen)."""
    metas = [(t.get("variant_meta") or {}).get(variant) or {} for t in turns]
    if any(m.get("status") != "ok" or m.get("cost_eur") is None for m in metas):
        return None
    return sum(m["cost_eur"] for m in metas)


def _mean(values: list) -> float | None:
    return sum(values) / len(values) if values else None


TOKEN_AVG_MIN_N = 5  # Token-Durchschnitte erst ab 5 Fragen je Variante und Monat (Re-Identifizierung)


def variant_cost_stats(month: str) -> dict:
    """Je Variante a/b/c: Kosten (nur Status ok zählt als Frage mit Kosten; jeder andere Status
    mit bekannten Kosten, z. B. timeout, max_tokens, no_topic, error, aborted, fließt in die Summe und
    in not_ok_with_cost), Ø Sekunden/Suchen, Ø Tokens erst ab TOKEN_AVG_MIN_N Fragen, Bewertung
    (Ø Rang, Anteil Rang 1, Mülleimer-Anteil) und Kosten je Sieg (Summe der Kosten je Bewertung /
    Anzahl Siege; nur ok-Läufe; None bei 0 Siegen). Exakte Tokens je Frage verlässt dieses Modul nie."""
    rows = variant_rows(month)
    out = {}
    for variant in "abc":
        mine = [r for r in rows if r["variant"] == variant]
        ok = [r["meta"] for r in mine if r["meta"].get("status") == "ok"]
        known = [x for x in ok if x.get("cost_eur") is not None]
        not_ok = [r["meta"] for r in mine if r["meta"].get("status") != "ok" and r["meta"].get("cost_eur") is not None]

        def avg(field):
            return _mean([x[field] for x in known if x.get(field) is not None])

        ranks = [rank for r in mine for rank in r["ranks"]]
        wins = sum(rank == 1 for rank in ranks)
        # Kosten je Sieg: Kosten der ganzen Konversation (alle Runden dieser Variante) je Bewertung.
        costed = [r for r in mine if r["conv_cost"] is not None]
        per_win_cost = sum(r["conv_cost"] * len(r["ranks"]) for r in costed)
        per_win_wins = sum(rank == 1 for r in costed for rank in r["ranks"])
        enough = len(known) >= TOKEN_AVG_MIN_N
        out[variant] = {
            "n_cost": len(known),
            "unknown": len(ok) - len(known),
            "incomplete": sum(bool(x.get("incomplete")) for x in ok),
            "not_ok_with_cost": len(not_ok),
            "cost_eur_sum": sum(x["cost_eur"] for x in known + not_ok),
            "avg_eur": avg("cost_eur"),
            "avg_input_tokens": avg("input_tokens") if enough else None,
            "avg_output_tokens": avg("output_tokens") if enough else None,
            "avg_searches": avg("web_search_requests"), "avg_seconds": avg("seconds"),
            "n_reviews": len(ranks),
            "avg_rank": _mean(ranks),
            "win_share": wins / len(ranks) if ranks else None,
            "bad_share": sum(r["bad"] for r in mine) / len(ranks) if ranks else None,
            "cost_per_win_eur": per_win_cost / per_win_wins if per_win_wins else None,
        }
    return {"month": month, "variants": out}
