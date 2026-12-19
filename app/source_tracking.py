"""Idee ec21da55: anonyme Tageszähler für Quellen-Klicks (Gäste im Chat/Embed)."""

import logging
from datetime import datetime, timedelta, timezone
from pathlib import Path

from app import jsonstore

BASE_DIR = Path(__file__).resolve().parent.parent
FILE = BASE_DIR / "data" / "source_tracking.json"
RETENTION_DAYS = 730
EVENTS = (
    "cite_open", "cite_summary", "cite_reader", "cite_author", "cite_original", "cite_translation_link", "cite_summary_original",
    "cite_translate",
    "used_summary", "used_reader", "used_original", "used_translation_link", "used_author",
    "list_summary", "list_original", "list_translation_link", "list_author_filter",
)
COUNTER_EVENTS = EVENTS + ("conversation",)
VARIANTS = ("a", "b", "c")  # ausgespielte Antwortvariante; Zähler zusätzlich als "<event>:<variante>"
_lock = jsonstore.ProcessLock(lambda: FILE)


def _today():
    return datetime.now(timezone.utc).date()


def record(event: str, variant: str | None = None) -> None:
    """Zählt ein Ereignis für heute (nur Datum + Anzahl, nie IP/Quelle/Konto); mit variant zusätzlich
    "<event>:<variant>" (welche Antwortvariante A/B/C die Konversation bekam)."""
    today = _today()
    cutoff = (today - timedelta(days=RETENTION_DAYS)).isoformat()
    with _lock:
        try:
            data = jsonstore.load(FILE, {})
        except Exception:  # kaputte Datei: Warnung, bei 0 weiterzählen
            logging.getLogger(__name__).warning("source_tracking: Datei nicht lesbar, Zähler starten bei 0", exc_info=True)
            data = {}
        data = {day: counts for day, counts in data.items() if day >= cutoff}
        day = data.setdefault(today.isoformat(), {})
        for key in (event, f"{event}:{variant}") if variant in VARIANTS else (event,):
            day[key] = day.get(key, 0) + 1
        jsonstore.save(FILE, data)


def summary(days: int = 30) -> dict:
    """{"days": N, "counts": {event: {"period": Summe letzte N Tage, "total": gesamt}},
    "by_variant": {event: {a|b|c: {"period", "total"}}}}."""
    first = (_today() - timedelta(days=days - 1)).isoformat()
    data = jsonstore.load(FILE, {}, tolerant=True)
    counts = {e: {"period": 0, "total": 0} for e in COUNTER_EVENTS}
    by_variant = {e: {v: {"period": 0, "total": 0} for v in VARIANTS} for e in COUNTER_EVENTS}
    for day, per_event in data.items():
        for key, n in per_event.items():
            event, _, variant = key.partition(":")
            cell = (by_variant.get(event) or {}).get(variant) if variant else counts.get(event)
            if cell is not None:
                cell["total"] += n
                if day >= first:
                    cell["period"] += n
    return {"days": days, "counts": counts, "by_variant": by_variant}
