"""Idee ec21da55: anonyme Tageszähler für Quellen-Klicks (Gäste im Chat/Embed)."""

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


def record(event: str) -> None:
    pass


def summary(days: int = 30) -> dict:
    return {}
