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

Kostenbremse: VARIANTEN_EUR_TAG / VARIANTEN_EUR_MONAT (Standard 10 / 150 EUR)
über die usage-Einträge der Kanäle varianten_b/varianten_c (UTC)."""
import logging
import os
import queue
import threading
import time
from datetime import datetime, timezone

from app import main, question_log
from app import usage as usage_log

logger = logging.getLogger("app.main")

QUEUE_MAX = 20
DEFAULT_EUR_DAY = 10.0
DEFAULT_EUR_MONTH = 150.0
CHANNELS = ("varianten_b", "varianten_c")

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


def _stopping() -> bool:
    # Beim Herunterfahren ist der Hauptthread beendet, während Nicht-Daemon-Threads noch laufen.
    return not threading.main_thread().is_alive()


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


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _enqueue(job: tuple) -> None:
    with _lock:
        _queue.put_nowait(job)  # queue.Full = Schlange voll
        if len(_workers) < _max_workers():
            worker = threading.Thread(target=_work, name="varianten-rollout", daemon=False)
            _workers.append(worker)
            worker.start()


def _work() -> None:
    while True:
        with _lock:
            try:
                job = None if _stopping() else _queue.get_nowait()
            except queue.Empty:
                job = None
            if job is None:
                _workers.remove(threading.current_thread())
                return
        try:
            _process(*job)
        except Exception:
            logger.exception("Varianten-Rollout fehlgeschlagen")


def _meta(status: str, model: str, started: str | None = None, result: dict | None = None) -> dict:
    meta = {"status": status, "model": model}
    if started:
        meta["started"] = started
    if result:
        meta.update(cost_eur=result.get("cost_eur", 0.0), seconds=result.get("seconds", 0.0))
    return meta


def _process(log_id: str, question: str, history: list[dict], lang: str) -> None:
    from app import routes_varianten as rv  # lazy: routes_ask importiert dieses Modul

    lang = rv._lang(lang)
    if not _budget_ok():
        question_log.set_variants(log_id, {}, meta={k: {"status": "skipped_budget"} for k in "bc"})
        return
    runs = {
        "b": (rv.MODEL_B, lambda: rv._run_b(question, lang, None, history, web_pics=False)),
        "c": (rv.MODEL_C, lambda: rv._run_c(question, lang, None, False, history, web_pics=False)),
    }
    for key, (model, run) in runs.items():
        started = _now_iso()
        meta = {key: _meta("running", model, started)}
        if key == "b":
            meta["c"] = {"status": "waiting"}
        if not question_log.set_variants(log_id, {}, meta=meta):
            return  # Eintrag gelöscht oder Log nicht schreibbar: kein Modellaufruf mehr
        try:
            result = run()
        except Exception:
            logger.exception("Variante %s im Rollout fehlgeschlagen", key)
            result = {"status": "error", "answer": "", "offer": False}
        # Text nur bei Status ok und ohne Themenhinweis (KEIN_BEZUG -> "no_topic").
        status = "no_topic" if result.get("offer") else result.get("status", "error")
        text = {key: result["answer"]} if status == "ok" else {}
        question_log.set_variants(log_id, text, meta={key: _meta(status, model, started, result)})


def start(log_id: str, question: str, history: list[dict], lang: str) -> None:
    """Reiht die Frage ein. Wirft nie."""
    try:
        if not main.answer_variants_enabled():
            return
        try:
            _enqueue((log_id, question, list(history), lang))
        except queue.Full:
            question_log.set_variants(log_id, {}, meta={k: {"status": "skipped_busy"} for k in "bc"})
    except Exception:
        logger.exception("Varianten-Rollout nicht gestartet")


ABORT_GRACE_SECONDS = 120


def with_effective_status(entry: dict) -> dict:
    """Fürs Lesen: ein "running" länger als Frist + Reserve (hart beendeter
    Prozess) wird als "aborted" geliefert, ein "waiting" C, wenn B so alt ist,
    dass auch B und C zusammen längst fertig sein müssten. Das Log bleibt unverändert."""
    from app import routes_varianten as rv

    meta = entry.get("variant_meta")
    if not meta:
        return entry
    limit = rv.DEADLINE_BC + ABORT_GRACE_SECONDS

    def age(m: dict | None) -> float:
        try:
            return (datetime.now(timezone.utc) - datetime.fromisoformat(m["started"])).total_seconds()
        except Exception:
            return 0.0

    out = {k: dict(v) for k, v in meta.items()}
    for key, m in out.items():
        if (m.get("status") == "running" and age(m) > limit) or (
            m.get("status") == "waiting" and age(meta.get("b")) > 2 * limit
        ):
            m["status"] = "aborted"
    return {**entry, "variant_meta": out}


def _wait_idle(timeout: float = 60) -> None:
    """Nur für Tests: wartet, bis alle Worker fertig sind, und leert die Schlange."""
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        with _lock:
            if not _workers:
                break
        time.sleep(0.01)
    while not _queue.empty():
        _queue.get_nowait()
