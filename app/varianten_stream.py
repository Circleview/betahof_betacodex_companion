"""Idee 6293338a: B und C als ausgespielte Antwort im Chat.

Der Modelllauf (routes_varianten._run_b/_run_c) läuft in einem eigenen Thread und meldet jedes
rohe Stream-Ereignis über on_event in eine Queue; der Generator hier liest daraus und sendet
dieselben NDJSON-Ereignisse wie A (sources, delta, answer, done, error). Fertiger Text und Quellen
kommen allein aus _finish_claude; gestreamt wird nur eine Vorschau (sichtbarer Text).

Fallback auf A (stream() gibt dann den Grund zurück): Budget aus, alle Plätze belegt oder ein
Lauf, der vor dem ersten delta nicht ok endet. Nach dem ersten delta gibt es kein A mehr, sondern
ein error-Ereignis. Ist der Client weg (Generator geschlossen), bricht stop den Lauf ab; der Thread
schreibt dann Antwort, Kennung und Meta selbst ins Fragen-Log und startet den Hintergrund."""
import json
import logging
import os
import queue
import re
import threading
import time
from datetime import datetime, timezone

from app import i18n, llm, main, question_log, varianten_rollout
from app.retrieval import (
    _PENDING_IMAGE_MARKER_RE,
    _limit_restricted_images,
    _redact_restricted_refs,
    _truncate_for_log,
    _with_images,
)

logger = logging.getLogger("app.main")

VARIANT_STREAM_MIN_LEN = 300  # erstes delta erst ab so viel sichtbarem Text (Ankündigungen vor der Suche)
RESERVE_SECONDS = 30  # Brücke wartet höchstens DEADLINE_BC + Reserve auf den Thread
# Gleichzeitige B/C im Chat (VARIANTEN_MAX_PARALLEL wie der Hintergrund). Nicht über varianten_rollout:
# das Modul ist beim Import hier evtl. noch nicht fertig (Importreihenfolge).
try:
    _slots = threading.BoundedSemaphore(max(1, int(float(os.environ.get("VARIANTEN_MAX_PARALLEL", "") or 2))))
except ValueError:
    _slots = threading.BoundedSemaphore(2)

# Ein halber Bildmarker am Ende (auch "[", "[bi") und ein noch offener Markdown-Link werden zurückgehalten.
_OPEN_MARKER_RE = re.compile(r"\[(?:b|bi|bil|bild)?\Z|\[bild:[^\]\n]{0,12}\Z", re.I)
_LINK_TAIL_RE = re.compile(r"\[[^\[\]]{0,200}\Z|\[[^\[\]]{0,200}\]\Z|\[[^\[\]]{0,200}\]\([^\s]{0,500}\Z")


def visible_variant_text(buf: str, offered: list[int], final: bool = False) -> str:
    """Text, den die Nutzer:in beim Streamen sieht: ohne Steuerzeichen, ungültige Bildmarker,
    Markdown-Links als reiner Linktext. Nicht final hält ein offenes Ende (Marker, Link) zurück.
    Wächst bei wachsendem buf nur am Ende."""
    from app import routes_varianten as rv  # lazy: routes_varianten importiert routes_ask

    text = rv._CONTROL_RE.sub("", buf)
    if final:
        text = llm.drop_partial_marker(text)
    else:
        hold = _PENDING_IMAGE_MARKER_RE.search(text) or _OPEN_MARKER_RE.search(text)
        text = text[: hold.start()] if hold else text
    text = rv._MD_LINK_RE.sub(lambda m: m.group(1), llm.filter_image_markers(text, offered))
    if not final:
        tail = _LINK_TAIL_RE.search(text)
        text = text[: tail.start()] if tail else text
    return text.lstrip()


def _remaining(sent: str, final: str) -> str:
    base = sent if final.startswith(sent) else sent.rstrip()
    return final[len(base):] if final.startswith(base) else ""


def _line(event: dict) -> str:
    return json.dumps(event) + "\n"


def _fallback(key: str, model: str, reason: str, result: dict | None = None, started: str | None = None) -> dict:
    meta = varianten_rollout._meta(reason, model, started, result)
    meta["fallback_from"] = key  # evaluation.aggregate zählt A danach nicht als freie Ausspielung
    return {"key": key, "meta": {key: meta}}


def stream(served: str, a: dict):
    """Generator der NDJSON-Zeilen von B oder C. a = Argumente von routes_ask._ask_event_stream.
    Rückgabewert (yield from): None = fertig, sonst Fallback-Dict für A."""
    from app import routes_ask
    from app import routes_varianten as rv

    key = served
    model = rv.MODEL_B if key == "b" else rv.MODEL_C
    lang = rv._lang(a["lang"])
    if not varianten_rollout._budget_ok():
        return _fallback(key, model, "skipped_budget")
    slots = _slots  # dieselbe Sperre bis zum Ende (Tests tauschen _slots aus)
    if not slots.acquire(blocking=False):
        return _fallback(key, model, "skipped_busy")

    started_iso = datetime.now(timezone.utc).isoformat()
    q: queue.Queue = queue.Queue()
    stop, lock = threading.Event(), threading.Lock()
    st = {"closed": False, "done": False, "handled": False}
    box: dict = {}
    todo = "abc".replace(key, "")

    def log(result: dict, partial_ok: bool = False) -> None:
        """Antwort (mit Markdown-Links), Kennung und Meta ins Fragen-Log; der Rest läuft im Hintergrund.
        partial_ok: Client weg, der Lauf wurde abgebrochen - der bis dahin geschriebene Text steht im Log
        (Meta zeigt "timeout")."""
        try:
            if not a["log_id"]:
                return
            status = "no_topic" if result.get("offer") else result.get("status", "error")
            text = result.get("answer", "") if status == "ok" or partial_ok else ""
            text = _truncate_for_log(llm.strip_image_markers(text), main.ANSWER_FEEDBACK_MAX_ANSWER_CHARS)
            meta = {**varianten_rollout.waiting_meta(todo), key: varianten_rollout._meta(status, model, started_iso, result)}
            question_log.set_answer(a["log_id"], text, served=key, meta=meta)
            varianten_rollout.start(a["log_id"], a["question_text"], a["history"], lang, todo)
        except Exception:
            logger.exception("Fragen-Log der ausgespielten Variante %s fehlgeschlagen", key)

    def on_event(event) -> None:
        kind = getattr(event, "type", None)
        if kind == "content_block_start" and getattr(event.content_block, "type", None) in llm._WEB_SEARCH_BLOCK_TYPES:
            q.put(("search", None))
        elif kind == "content_block_delta" and getattr(event.delta, "type", None) == "text_delta":
            q.put(("text", event.delta.text))

    def work() -> None:
        try:
            if key == "b":
                box["result"] = rv._run_b(
                    a["question_text"], lang, None, a["history"], web_pics=False, on_event=on_event, stop=stop,
                    context=(a["llm_chunks"], a["chunk_refs"], a["author_bios"]),
                )
            else:
                box["result"] = rv._run_c(
                    a["question_text"], lang, None, False, a["history"], web_pics=False, on_event=on_event, stop=stop
                )
        except BaseException:
            logger.exception("Variante %s im Chat fehlgeschlagen", key)
            box["result"] = rv._result(key, model, rv._now(), status="error")
        finally:
            q.put(("end", None))
            slots.release()
            with lock:
                st["done"] = True
                orphan = st["closed"] and not st["handled"]
                st["handled"] = st["handled"] or orphan
            if orphan:  # Client weg: der Thread schreibt das Log selbst
                log(box["result"], partial_ok=True)

    sources_by_id = main._load_sources()
    offered_images = _limit_restricted_images(a["chunk_refs"], sources_by_id) if key == "b" else []
    offered = [len(images) for images in offered_images]
    sent = buf = ""
    stopped = False
    try:
        threading.Thread(target=work, name=f"variante-{key}-chat", daemon=False).start()
    except BaseException:
        slots.release()
        raise
    deadline = time.monotonic() + rv.DEADLINE_BC + RESERVE_SECONDS
    try:
        while True:
            try:
                kind, payload = q.get(timeout=max(0.0, deadline - time.monotonic()))
            except queue.Empty:  # Thread hängt: wie eine Frist behandeln
                box.setdefault("result", rv._result(key, model, rv._now(), status="timeout"))
                break
            if kind == "end":
                break
            if kind == "search":
                if sent:
                    stopped = True
                else:
                    buf = ""
            elif not stopped:
                buf += payload
                visible = visible_variant_text(buf, offered)
                if not sent and (len(visible) < VARIANT_STREAM_MIN_LEN or rv.KEIN_BEZUG in buf):
                    continue
                if visible.startswith(sent) and len(visible) > len(sent):
                    yield _line({"type": "delta", "text": visible[len(sent):]})
                    sent = visible
        with lock:
            st["handled"] = True  # ab hier gehört das Log dieser Schleife (oder A nach dem Fallback)
        result = box["result"]
        if result.get("status") != "ok" or result.get("offer"):
            reason = "no_topic" if result.get("offer") else result.get("status", "error")
            if not sent:
                return _fallback(key, model, reason, result, started_iso)
            yield _line({"type": "error", "message": i18n.get_message("ask_llm_failed", lang)})
            log(result)
            return None
        text_md = result["answer"]
        offset = len(a["chunk_refs"]) if key == "b" else 0
        if not stopped:
            rest = _remaining(sent, visible_variant_text(text_md, offered, final=True))
            if rest:
                yield _line({"type": "delta", "text": rest})
        corpus = (
            _redact_restricted_refs(
                _with_images(a["chunk_refs"], offered_images), sources_by_id, a["can_view_full_text"]
            )
            if key == "b" else []
        )
        text_chat = rv._links_to_cards(text_md, result, offset)
        yield _line({
            "type": "sources",
            "sources": [r.model_dump() for r in corpus] + [r.model_dump() for r in rv._as_chat_refs(result, offset)],
        })
        yield _line({"type": "answer", "answer": text_chat, **(a["answer_extra"] or {})})
        log(result)
        try:  # Bilder erst nach dem Text (og:image-Abruf braucht bis zu 12 s)
            if result["web_sources"]:
                result["web_images"] = rv.web_image_entries([s["url"] for s in result["web_sources"]])
        except Exception:
            logger.exception("Bilder der Web-Quellen fehlgeschlagen")
        yield routes_ask._done_event(
            text_chat, a["chunk_refs"] if key == "b" else [], a["chunk_docs"] if key == "b" else [],
            a["query_embedding"], {}, sources_by_id, a["can_view_full_text"], rv._as_chat_refs(result, offset),
        )
        return None
    except Exception:
        logger.exception("Variante %s im Chat fehlgeschlagen", key)
        with lock:
            st["handled"] = True
        if not sent:
            return _fallback(key, model, "error", None, started_iso)
        yield _line({"type": "error", "message": i18n.get_message("ask_llm_failed", lang)})
        return None
    finally:
        stop.set()
        with lock:
            st["closed"] = True
            claim = st["done"] and not st["handled"]
            st["handled"] = st["handled"] or claim
        if claim:  # Client weg, Thread schon fertig: hier ins Log
            log(box["result"], partial_ok=True)
