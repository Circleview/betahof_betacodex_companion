"""Idee bcf23cb8: Rollout der Antwort-Varianten B und C im Hintergrund.

Jede geloggte Frage (erste und Folgefragen) bekommt nach der Chat-Antwort (= A)
auch B (Sonnet mit Skill) und C (Opus frei, mit Themencheck) ins Fragen-Log
(question_log.set_variants), mit Verlauf, ohne Bildsuche und ohne E-Mail im
Verbrauch. Schalter wie die Antwortbewertung: ANSWER_VARIANTS_ENABLED.

start() reiht nur ein und wirft nie: der Chat darf wegen des Rollouts nie
scheitern. Zwei Worker-Threads (VARIANTEN_MAX_PARALLEL) arbeiten eine Schlange
von höchstens QUEUE_MAX wartenden Fragen ab; ist sie voll, steht "skipped_busy"
im Log. Die Worker sind keine Daemon-Threads (ein Neustart wartet auf laufende
Läufe), beenden sich aber, sobald die Schlange leer ist, und nehmen beim
Herunterfahren keine neue Frage mehr an.

Idee 6293338a: pick() lost die ausgespielte Variante je Konversation; start(todo=...) rollt nur die
übrigen Varianten aus (z. B. "ac", wenn B ausgespielt wurde). Kanäle: varianten_a/_b/_c.

Kostenbremse: VARIANTEN_EUR_TAG / VARIANTEN_EUR_MONAT (Standard 10 / 150 EUR)
über die usage-Einträge der Kanäle varianten_b/varianten_c (UTC)."""
import hashlib
import hmac
import logging
import os
import queue
import random
import threading
from datetime import datetime, timezone

from app import auth, main, question_log
from app import usage as usage_log
from app.retrieval import _valid_conversation_id

logger = logging.getLogger("app.main")

QUEUE_MAX = 20
DEFAULT_EUR_DAY = 10.0
DEFAULT_EUR_MONTH = 150.0
CHANNELS = ("varianten_a", "varianten_b", "varianten_c")

_queue: queue.Queue = queue.Queue(maxsize=QUEUE_MAX)
_lock = threading.Lock()
_workers: list[threading.Thread] = []


def _env_number(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, "") or default)
    except ValueError:
        return default


def _max_workers() -> int:
    return max(1, int(_env_number("VARIANTEN_MAX_PARALLEL", 2)))


# Gesetzt am Ende des Lifespans (app/main.py): wartende Fragen werden dann nicht mehr begonnen.
STOP = threading.Event()


def _budget_ok(now: datetime | None = None) -> bool:
    # ponytail: laufende Läufe zählen nicht mit; Überschreitung höchstens 2 x ca. 0,30 EUR.
    now = now or datetime.now(timezone.utc)
    day_start = now.replace(hour=0, minute=0, second=0, microsecond=0).isoformat()
    month = now.strftime("%Y-%m")
    day_eur = month_eur = 0.0
    for e in usage_log.list_entries():
        if e.get("channel") in CHANNELS and e["ts"].startswith(month):
            month_eur += e.get("cost_eur", 0.0)
            if e["ts"] >= day_start:
                day_eur += e.get("cost_eur", 0.0)
    return day_eur < _env_number("VARIANTEN_EUR_TAG", DEFAULT_EUR_DAY) and month_eur < _env_number(
        "VARIANTEN_EUR_MONAT", DEFAULT_EUR_MONTH
    )


def pick(conversation_id: str | None) -> str:
    """Idee 6293338a: ausgespielte Variante (a/b/c) je Konversation. Gleiche Kennung = gleicher
    Buchstabe (HMAC mit dem Server-Geheimnis, nicht vorhersagbar); ohne gültige Kennung Zufall."""
    cid = _valid_conversation_id(conversation_id)
    if not cid:
        return random.choice("abc")
    digest = hmac.new(auth._get_secret().encode(), b"variante:" + cid.encode(), hashlib.sha256).digest()
    return "abc"[int.from_bytes(digest, "big") % 3]


def waiting_meta(keys: str = "bc") -> dict:
    """Meta für set_answer: die Varianten in keys warten (queued = Zeitpunkt des Einreihens)."""
    queued = datetime.now(timezone.utc).isoformat()
    return {k: {"status": "waiting", "queued": queued} for k in keys}


def _mark(log_id: str, status: str, keys: str = "bc") -> None:
    try:
        old = (question_log.get_entry(log_id) or {}).get("variant_meta") or {}
        question_log.set_variants(log_id, {}, meta={k: {**old.get(k, {}), "status": status} for k in keys})
    except Exception:
        logger.exception("Varianten-Status %s nicht geschrieben", status)


def _enqueue(job: tuple) -> None:
    with _lock:
        _queue.put_nowait(job)  # queue.Full = Schlange voll
        if len(_workers) < _max_workers():
            worker = threading.Thread(target=_work, name="varianten-rollout", daemon=False)
            _workers.append(worker)
            worker.start()


def _work() -> None:
    while True:
        dropped = []
        with _lock:
            job = None
            if STOP.is_set():
                while not _queue.empty():
                    dropped.append(_queue.get_nowait())
            else:
                try:
                    job = _queue.get_nowait()
                except queue.Empty:
                    pass
            if job is None:
                _workers.remove(threading.current_thread())
        for lost in dropped:
            _mark(lost[0], "aborted", lost[4])  # Neustart: wartende Fragen nicht mehr bearbeitet
        if job is None:
            return
        try:
            _process(*job)
        except Exception:
            logger.exception("Varianten-Rollout fehlgeschlagen")
            _mark(job[0], "error", job[4])


def _meta(status: str, model: str, started: str | None = None, result: dict | None = None) -> dict:
    """Meta von B/C fürs Fragen-Log. Fehlende Kosten sind None (unbekannt), nie 0.
    result: _result/_with_cost-Dict. Keine E-Mail, keine Texte (Fragen-Log bleibt anonym)."""
    meta = {"status": status, "model": model}
    if started:
        meta["started"] = started
    if result is not None:
        usage = result.get("usage") or {}
        meta.update({k: result.get(k) for k in ("cost_usd", "cost_eur", "seconds")})
        meta.update({k: usage.get(k) for k in ("input_tokens", "output_tokens", "web_search_requests")})
        meta["incomplete"] = bool(result.get("incomplete"))
    return meta


def a_meta(usage: dict | None, seconds: float) -> dict:
    """Meta für A (Chat-Antwort ohne Umformulierung). A wird im Verbrauch mit E-Mail gebucht:
    darum nur grobe Werte (EUR auf 0,001, Sekunden auf 1 s), keine Tokens, kein USD.
    usage = info["usage"] aus llm, None = Kosten unbekannt."""
    from app import llm
    from app import routes_varianten as rv  # lazy: routes_ask importiert dieses Modul

    cost = rv._with_cost(usage)
    eur = cost.get("cost_eur")
    return {"status": "ok", "model": llm.MODEL_NAME, "cost_eur": None if eur is None else round(eur, 3),
            "seconds": round(seconds), "incomplete": bool(cost.get("incomplete"))}


def _process(log_id: str, question: str, history: list[dict], lang: str, todo: str = "bc") -> None:
    from app import llm
    from app import routes_varianten as rv  # lazy: routes_ask importiert dieses Modul

    lang = rv._lang(lang)
    if not _budget_ok():
        question_log.set_variants(log_id, {}, meta={k: {"status": "skipped_budget"} for k in todo})
        return
    runs = {
        "a": (llm.MODEL_NAME, lambda: rv._run_a(question, lang, None, history)),
        "b": (rv.MODEL_B, lambda: rv._run_b(question, lang, None, history, web_pics=False)),
        "c": (rv.MODEL_C, lambda: rv._run_c(question, lang, None, False, history, web_pics=False)),
    }
    runs = {k: v for k, v in runs.items() if k in todo}
    started = datetime.now(timezone.utc).isoformat()
    for index, (key, (model, run)) in enumerate(runs.items()):
        try:
            result = run()
        except Exception:
            logger.exception("Variante %s im Rollout fehlgeschlagen", key)
            result = {"status": "error", "answer": "", "offer": False}
        # Text nur bei Status ok und ohne Themenhinweis (KEIN_BEZUG -> "no_topic").
        status = "no_topic" if result.get("offer") else result.get("status", "error")
        text = {key: result["answer"]} if status == "ok" else {}
        meta = {key: _meta(status, model, started, result)}
        following = list(runs)[index + 1 :]
        if following:  # die nächste beginnt gleich: im selben Schreibvorgang als "running" markieren
            started = datetime.now(timezone.utc).isoformat()
            meta[following[0]] = _meta("running", runs[following[0]][0], started)
        if not question_log.set_variants(log_id, text, meta=meta):
            return  # Eintrag gelöscht oder Log nicht schreibbar: kein weiterer Modellaufruf


def start(log_id: str, question: str, history: list[dict], lang: str, todo: str = "bc") -> None:
    """Reiht die Frage ein; todo = Varianten, die noch fehlen (nicht die ausgespielte). Wirft nie."""
    try:
        if not main.answer_variants_enabled() or not todo:
            return
        try:
            _enqueue((log_id, question, list(history), lang, todo))
        except queue.Full:
            _mark(log_id, "skipped_busy", todo)
    except Exception:
        logger.exception("Varianten-Rollout nicht gestartet")
        _mark(log_id, "error", todo)


ABORT_GRACE_SECONDS = 120


def with_effective_status(entry: dict) -> dict:
    """Fürs Lesen: ein "running" länger als B plus C zusammen dauern dürfen
    (2 x Frist + Reserve; hart beendeter Prozess) wird als "aborted" geliefert,
    ein "waiting" erst nach der längstmöglichen Wartezeit in der Schlange.
    Das Log bleibt unverändert."""
    from app import routes_varianten as rv

    meta = entry.get("variant_meta")
    if not meta:
        return entry
    run_limit = 2 * rv.DEADLINE_BC + ABORT_GRACE_SECONDS
    wait_limit = (QUEUE_MAX // _max_workers() + 1) * run_limit

    def age(m: dict, field: str) -> float:
        try:
            return (datetime.now(timezone.utc) - datetime.fromisoformat(m[field])).total_seconds()
        except Exception:
            return 0.0

    out = {k: dict(v) for k, v in meta.items()}
    for m in out.values():
        if (m.get("status") == "running" and age(m, "started") > run_limit) or (
            m.get("status") == "waiting" and age(m, "queued") > wait_limit
        ):
            m["status"] = "aborted"
    return {**entry, "variant_meta": out}
