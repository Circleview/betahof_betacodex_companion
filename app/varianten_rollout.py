"""Idee bcf23cb8: Rollout der Antwort-Varianten B und C im Hintergrund.

Jede geloggte Frage (erste und Folgefragen) bekommt nach der Chat-Antwort (= A)
auch B (Sonnet mit Skill) und C (Opus frei, mit Themencheck) ins Fragen-Log
(question_log.set_variants), mit Verlauf, mit den Bildern des Chats und ohne E-Mail im
Verbrauch. Schalter wie die Antwortbewertung: ANSWER_VARIANTS_ENABLED.

start() reiht nur ein und wirft nie: der Chat darf wegen des Rollouts nie
scheitern. Zwei Worker-Threads (VARIANTEN_MAX_PARALLEL) arbeiten eine Schlange
von höchstens QUEUE_MAX wartenden Fragen ab; ist sie voll, steht "skipped_busy"
im Log. Worker beenden sich, sobald die Schlange leer ist. uvicorn beendet den
Prozess nach dem Lifespan per Signal, ohne auf Threads zu warten: darum wartet
drain() am Ende des Lifespans auf alle Varianten. Was trotzdem liegen bleibt
(Absturz, Frist), holt resume_orphans() beim nächsten Start nach.

Idee 6293338a: pick() lost die ausgespielte Variante je Konversation; start(todo=...) rollt nur die
übrigen Varianten aus (z. B. "ac", wenn B ausgespielt wurde). Kanäle: varianten_a/_b/_c.

Kostenbremse: VARIANTEN_EUR_TAG / VARIANTEN_EUR_MONAT (Standard 20 / 150 EUR)
über die usage-Einträge der Kanäle varianten_a/_b/_c (UTC). Bei 50, 80 und 95 % des Monatslimits
geht je eine Mail an SYSTEM_ADMIN_EMAIL (_warn_budget)."""
import hashlib
import hmac
import logging
import os
import queue
import random
import threading
import time
from datetime import datetime, timezone

from app import auth, jsonstore, mail, main, question_log
from app import usage as usage_log
from app.retrieval import _valid_conversation_id

logger = logging.getLogger("app.main")

QUEUE_MAX = 20
DEFAULT_EUR_DAY = 20.0
DEFAULT_EUR_MONTH = 150.0
CHANNELS = ("varianten_a", "varianten_b", "varianten_c")
BUDGET_STEPS = (95, 80, 50)  # Prozent des Monatslimits, je Schwelle eine Mail an SYSTEM_ADMIN_EMAIL
BUDGET_ALERTS_FILE = main.BASE_DIR / "data" / "variant_budget_alerts.json"  # {"2026-12/150": 80} = zuletzt gemeldet
_alerts_lock = jsonstore.ProcessLock(lambda: BUDGET_ALERTS_FILE)

_queue: queue.Queue = queue.Queue(maxsize=QUEUE_MAX)
_lock = threading.Lock()
_workers: list[threading.Thread] = []
# Nutzerwunsch 2026-12-09: Runden einer Konversation laufen nacheinander, damit jede
# Variante auf ihre eigene, schon fertige frühere Antwort aufbauen kann.
# conversation_id -> wartende Jobs dieser Konversation (der laufende steht nicht darin).
_busy: dict[str, list[tuple]] = {}


def _env_number(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, "") or default)
    except ValueError:
        return default


def _max_workers() -> int:
    return max(1, int(_env_number("VARIANTEN_MAX_PARALLEL", 2)))


# Gesetzt am Ende von drain(): wartende Fragen werden dann nicht mehr begonnen.
STOP = threading.Event()

_OPEN = ("waiting", "running")
# So lange wartet eine Folgefrage höchstens auf ihre Vorgängerrunde (ab deren Frage gerechnet).
ORDER_WAIT_SECONDS = 300
# Älter als die Stopp-Frist der alten Farbe (deploy: TimeoutStopSec 660 s): sonst liefe die Frage doppelt.
ORPHAN_MIN_SECONDS = 15 * 60
ORPHAN_MAX_SECONDS = 24 * 3600


def _age(iso: str) -> float:
    return (datetime.now(timezone.utc) - datetime.fromisoformat(iso)).total_seconds()


def drain(timeout: float) -> None:
    """Ende des Lifespans: wartet auf Rollout-Worker und auf Chat-Läufe, deren Client weg ist
    (Threads "varianten-rollout" und "variante-x-chat"), höchstens timeout Sekunden."""
    end = time.monotonic() + timeout
    while time.monotonic() < end and any(t.name.startswith("variante") for t in threading.enumerate()):
        time.sleep(0.1)
    STOP.set()


def resume_orphans() -> None:
    """Serverstart: reiht Fragen neu ein, deren Varianten beim Ende eines früheren Prozesses offen blieben.
    Auch "no_history": der Verlauf kann inzwischen da sein; fehlt er weiter, folgt kein Modellaufruf."""
    from app import llm

    try:
        if main.IS_DEV_ENVIRONMENT or not main.answer_variants_enabled():
            return
        for e in sorted(question_log.list_entries(), key=lambda e: e["timestamp"]):
            todo = "".join(k for k in "abc" if ((e.get("variant_meta") or {}).get(k) or {}).get("status") in (*_OPEN, "no_history"))
            if todo and ORPHAN_MIN_SECONDS < _age(e["timestamp"]) < ORPHAN_MAX_SECONDS:
                logger.info("Varianten %s einer Frage werden nachgeholt", todo)
                # Verlauf kommt aus dem Log; ohne Konversation ist er unbekannt und bleibt leer.
                start(e["id"], e["text"], [], llm._question_language(e["text"]) or "de", todo)
    except Exception:
        logger.exception("Offene Varianten nicht nachgeholt")


def _budget_ok(now: datetime | None = None) -> bool:
    # ponytail: laufende Läufe zählen nicht mit; Überschreitung höchstens etwa 12 x 0,30 EUR (10 im Chat, 2 im Hintergrund).
    now = now or datetime.now(timezone.utc)
    day_start = now.replace(hour=0, minute=0, second=0, microsecond=0).isoformat()
    month = now.strftime("%Y-%m")
    day_eur = month_eur = 0.0
    for e in usage_log.list_entries():
        # Idee 9f755652 (S4): Admin-Läufe (/varianten, Gegenprobe) tragen eine E-Mail; nur Rollout-Läufe zählen.
        if e.get("channel") in CHANNELS and not e.get("email") and e["ts"].startswith(month):
            month_eur += e.get("cost_eur", 0.0)
            if e["ts"] >= day_start:
                day_eur += e.get("cost_eur", 0.0)
    month_limit = _env_number("VARIANTEN_EUR_MONAT", DEFAULT_EUR_MONTH)
    _warn_budget(month, month_eur, month_limit)
    return day_eur < _env_number("VARIANTEN_EUR_TAG", DEFAULT_EUR_DAY) and month_eur < month_limit


def _warn_budget(month: str, eur: float, limit: float) -> threading.Thread | None:
    """Mail, wenn 50, 80 oder 95 % des Monatslimits verbraucht sind: je Schwelle, Monat und Limit einmal,
    bei einem Sprung nur die höchste. Eigener Thread: der Chat wartet nie auf den Mailserver."""
    try:
        step = next((s for s in BUDGET_STEPS if limit > 0 and eur >= limit * s / 100), None)
        to = os.environ.get("SYSTEM_ADMIN_EMAIL", "").strip()
        key = f"{month}/{limit:g}"
        if step is None or not to or jsonstore.load(BUDGET_ALERTS_FILE, {}, tolerant=True).get(key, 0) >= step:
            return None
        thread = threading.Thread(target=_send_budget_mail, args=(to, key, step, month, eur, limit), name="variante-budget")
        thread.start()
        return thread
    except Exception:
        logger.exception("Budget-Meldung nicht gestartet")
        return None


def _send_budget_mail(to: str, key: str, step: int, month: str, eur: float, limit: float) -> None:
    try:
        with _alerts_lock:
            before = jsonstore.load(BUDGET_ALERTS_FILE, {}, tolerant=True)
            if before.get(key, 0) >= step:  # ein paralleler Lauf war schneller
                return
            jsonstore.save(BUDGET_ALERTS_FILE, {key: step})  # erst merken: lieber keine als viele Mails
            try:
                mail.send_mail(
                    to,
                    f"BetaCodex Chat: {step} % des Monatsbudgets für Antwort-Varianten verbraucht",
                    f"Im Monat {month} (UTC) haben die Antwort-Varianten {eur:.2f} € von {limit:.2f} € verbraucht.\n\n"
                    "Ist das Limit erreicht, antwortet im Chat bis Monatsende nur noch Variante A, und es entstehen "
                    "keine Varianten im Hintergrund.\n\n"
                    "Das Limit steht in der Einstellung VARIANTEN_EUR_MONAT.\n",
                )
            except Exception:
                jsonstore.save(BUDGET_ALERTS_FILE, before)  # nächste Frage versucht es erneut
                raise
    except Exception:
        logger.exception("Budget-Meldung (%s %%) nicht verschickt", step)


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
    cid = job[5]
    with _lock:
        if _queue.qsize() + sum(map(len, _busy.values())) >= QUEUE_MAX:
            raise queue.Full
        if cid in _busy:
            _busy[cid].append(job)  # läuft schon eine Runde: dahinter einreihen
            return
        _queue.put_nowait(job)
        if cid:
            _busy[cid] = []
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
                for pending in _busy.values():
                    dropped += pending
                    pending.clear()
            else:
                try:
                    job = _queue.get_nowait()
                except queue.Empty:
                    pass
            # Neustart: wartende Fragen nicht mehr bearbeitet. Noch unter dem Lock markieren, damit niemand
            # den Worker für beendet hält, bevor die Markierung steht (wackelte in test_varianten_rollout).
            for lost in dropped:
                _mark(lost[0], "aborted", lost[4])
            if job is None:
                _workers.remove(threading.current_thread())
        if job is None:
            return
        while job is not None:
            job = _in_order(job)
            if STOP.is_set():
                _mark(job[0], "aborted", job[4])
            else:
                try:
                    _process(*job[:5])
                except Exception:
                    logger.exception("Varianten-Rollout fehlgeschlagen")
                    _mark(job[0], "error", job[4])
            job = _next_in_conversation(job[5])


def _in_order(job: tuple) -> tuple:
    """Eine schnelle Folgefrage kann vor ihrer Vorgängerrunde eingereiht werden (deren Antwort noch
    nachbereitet wird). Dann hier warten und die frühere Runde vorziehen, sonst fehlt ihr Verlauf."""
    while job[5] and not STOP.is_set():
        try:
            open_ids = [e["id"] for e in _prior_turns(job[0])[1] if _age(e["timestamp"]) < ORDER_WAIT_SECONDS and (
                not e.get("variant_meta") or any(m.get("status") in _OPEN for m in e["variant_meta"].values()))]
        except Exception:
            logger.exception("Reihenfolge der Konversation nicht prüfbar")
            return job
        if not open_ids:
            return job
        with _lock:
            pending = _busy.get(job[5], [])
            earlier = next((p for i in open_ids for p in pending if p[0] == i), None)
            if earlier:
                pending.remove(earlier)
                pending.insert(0, job)
                job = earlier
        if not earlier:
            time.sleep(0.5)
    return job


def _next_in_conversation(cid: str | None) -> tuple | None:
    """Nächste wartende Runde derselben Konversation (läuft im selben Worker) oder None."""
    if not cid:
        return None
    with _lock:
        pending = _busy.get(cid)
        if pending:
            return pending.pop(0)
        _busy.pop(cid, None)
        return None


def _prior_turns(log_id: str) -> tuple[str | None, list[dict]]:
    """Konversation der Frage und deren frühere Runden nach Zeit."""
    entries = question_log.list_entries()
    me = next((e for e in entries if e.get("id") == log_id), None)
    cid = (me or {}).get("conversation_id")
    if not cid:
        return None, []
    return cid, sorted(
        (e for e in entries if e.get("conversation_id") == cid and e.get("id") != log_id
         and e.get("timestamp", "") < me.get("timestamp", "")
         and {"first_question", "follow_up"} & set(e.get("event_types", []))),
        key=lambda e: e.get("timestamp", ""),
    )


def _variant_history(log_id: str, key: str, fallback: list[dict]) -> list[dict] | None:
    """Verlauf der Variante key aus dem Log: frühere Fragen derselben Konversation mit
    den EIGENEN Antworten dieser Variante. Ohne Konversation: fallback (Chat-Verlauf).
    None = eine frühere Antwort dieser Variante fehlt oder ist nicht "ok"."""
    from app import llm

    cid, prior = _prior_turns(log_id)
    if not cid:
        return list(fallback)
    history = []
    for e in prior:
        text = (e.get("variants") or {}).get(key)
        if not text or ((e.get("variant_meta") or {}).get(key) or {}).get("status") != "ok":
            return None
        history.append({"question": e.get("text", ""), "answer": llm.strip_image_markers(text)})
    return history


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
        "a": (llm.MODEL_NAME, lambda h: rv._run_a(question, lang, None, h)),
        "b": (rv.MODEL_B, lambda h: rv._run_b(question, lang, None, h, highlights=True)),
        "c": (rv.MODEL_C, lambda h: rv._run_c(question, lang, None, False, h)),
    }
    runs = {k: v for k, v in runs.items() if k in todo}
    started = datetime.now(timezone.utc).isoformat()
    first = next(iter(runs))
    if not question_log.set_variants(log_id, {}, meta={first: _meta("running", runs[first][0], started)}):
        return
    for index, (key, (model, run)) in enumerate(runs.items()):
        own = _variant_history(log_id, key, history)
        if own is None:  # frühere Antwort dieser Variante fehlt: ihr Gespräch endet hier
            text, meta, prompts, sources = {}, {key: _meta("no_history", model)}, None, None
        else:
            try:
                result = run(own)
            except Exception:
                logger.exception("Variante %s im Rollout fehlgeschlagen", key)
                result = {"status": "error", "answer": "", "offer": False}
            # Text nur bei Status ok und ohne Themenhinweis (KEIN_BEZUG -> "no_topic").
            status = "no_topic" if result.get("offer") else result.get("status", "error")
            text = {key: result["answer"]} if status == "ok" else {}
            meta = {key: _meta(status, model, started, result)}
            prompts = {key: result.get("prompt_version")}  # Idee 9f755652: None = Repo-Text
            sources = rv.sources_arg(key, result, result["answer"]) if status == "ok" else None
        following = list(runs)[index + 1 :]
        if following:  # die nächste beginnt gleich: im selben Schreibvorgang als "running" markieren
            started = datetime.now(timezone.utc).isoformat()
            meta[following[0]] = _meta("running", runs[following[0]][0], started)
        if not question_log.set_variants(log_id, text, meta=meta, prompts=prompts, sources=sources):
            return  # Eintrag gelöscht oder Log nicht schreibbar: kein weiterer Modellaufruf


def start(log_id: str, question: str, history: list[dict], lang: str, todo: str = "bc") -> None:
    """Reiht die Frage ein; todo = Varianten, die noch fehlen (nicht die ausgespielte). Wirft nie."""
    try:
        if not main.answer_variants_enabled() or not todo:
            return
        cid = (question_log.get_entry(log_id) or {}).get("conversation_id")
        try:
            _enqueue((log_id, question, list(history), lang, todo, cid))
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
