"""Idee ec21da55: anonyme Tageszähler für Quellen-Klicks (Gäste im Chat/Embed)."""

import logging
from datetime import datetime, timedelta, timezone
from pathlib import Path

from app import jsonstore

BASE_DIR = Path(__file__).resolve().parent.parent
FILE = BASE_DIR / "data" / "source_tracking.json"
RETENTION_DAYS = 730
EVENTS = (
    "cite_open", "cite_author", "cite_original",
    "used_summary", "used_original", "used_author",
    "list_summary", "list_original", "list_author_filter",
)
COUNTER_EVENTS = EVENTS + ("conversation",)
_lock = jsonstore.ProcessLock(lambda: FILE)


def _today():
    return datetime.now(timezone.utc).date()


def record(event: str) -> None:
    """Zählt ein Ereignis für heute (nur Datum + Anzahl, nie IP/Quelle/Konto)."""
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
        day[event] = day.get(event, 0) + 1
        jsonstore.save(FILE, data)


def summary(days: int = 30) -> dict:
    """{"days": N, "counts": {event: {"period": Summe letzte N Tage, "total": gesamt}}}."""
    first = (_today() - timedelta(days=days - 1)).isoformat()
    data = jsonstore.load(FILE, {}, tolerant=True)
    counts = {e: {"period": 0, "total": 0} for e in COUNTER_EVENTS}
    for day, per_event in data.items():
        for event, n in per_event.items():
            if event in counts:
                counts[event]["total"] += n
                if day >= first:
                    counts[event]["period"] += n
    return {"days": days, "counts": counts}
