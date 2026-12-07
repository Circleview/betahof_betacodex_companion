import re
from pathlib import Path

from app import jsonstore

BASE_DIR = Path(__file__).resolve().parent.parent
AUTHORS_FILE = BASE_DIR / "data" / "authors.json"

# Ab dieser Nachnamenlänge lohnt sich ein Tippfehler-toleranter Abgleich -
# bei kürzeren Nachnamen würde er zu viele unbeteiligte Wörter treffen.
# Idee 35aebb02: höchstens 1 Änderung (difflib mit Cutoff 0.8 machte aus
# "Marketing" Martin, aus "warum" Warmo, aus "BetaCodex" betacodex.org).
_FUZZY_MIN_SURNAME_LEN = 5


def _within_one_edit(a: str, b: str) -> bool:
    """Gleich, 1 Zeichen ersetzt, eingefügt, gelöscht oder 2 Nachbarn vertauscht."""
    if a == b:
        return True
    if abs(len(a) - len(b)) > 1:
        return False
    if len(a) == len(b):
        diff = [i for i in range(len(a)) if a[i] != b[i]]
        return len(diff) == 1 or (
            len(diff) == 2 and diff[1] == diff[0] + 1
            and a[diff[0]] == b[diff[1]] and a[diff[1]] == b[diff[0]]
        )
    short, long_ = sorted((a, b), key=len)
    return any(long_[:i] + long_[i + 1:] == short for i in range(len(long_)))


def _normalize(name: str) -> str:
    return " ".join(name.strip().split()).lower()


def normalize_name(name: str) -> str:
    """Öffentlicher Zugriff auf _normalize() für Abgleiche außerhalb dieses
    Moduls (z.B. app/main.py:_build_knowledge_graph gegen Schlagworte)."""
    return _normalize(name)


def _load() -> dict:
    return jsonstore.load(AUTHORS_FILE, {})


def _save(authors: dict) -> None:
    jsonstore.save(AUTHORS_FILE, authors)


def register_author(name: str, source_id: str) -> None:
    name = (name or "").strip()
    if not name:
        return

    key = _normalize(name)
    authors = _load()
    entry = authors.get(key)
    if entry is None:
        entry = {"name": name, "source_ids": []}
    if source_id not in entry["source_ids"]:
        entry["source_ids"].append(source_id)
    authors[key] = entry
    _save(authors)


def unregister_source(source_id: str) -> None:
    authors = _load()
    changed = False
    for key in list(authors.keys()):
        entry = authors[key]
        if source_id in entry["source_ids"]:
            entry["source_ids"].remove(source_id)
            changed = True
            if not entry["source_ids"]:
                del authors[key]
    if changed:
        _save(authors)


def list_authors() -> list[dict]:
    authors = _load()
    entries = [
        {
            "name": entry["name"],
            "source_count": len(entry["source_ids"]),
            "source_ids": entry["source_ids"],
        }
        for entry in authors.values()
    ]
    return sorted(entries, key=lambda a: a["name"].lower())


def find_mentioned(text: str) -> list[str]:
    """Findet registrierte Autor:innen, die in text (z.B. eine Chat-Frage)
    per vollem Namen, per Nachnamen allein (Wortgrenze, siehe Bug
    2026-09-14: "List die Texte von Ackoff auf" nannte nie "Russell Ackoff"
    vollständig) oder per Tippfehler-nahem Nachnamen (z.B. "Russel Ackoff")
    erwähnt werden - Grundlage dafür, biografische Fragen ("Wer ist X?") mit
    der gepflegten Autor:innen-Vita zu beantworten statt nur mit inhaltlich
    unpassenden Quellen-Chunks (siehe app/main.py, ask()). Reiner Vorname
    allein zählt bewusst NICHT (zu häufig mehrdeutig, siehe
    test_find_mentioned_ignores_partial_first_name_only) - die
    Tippfehler-Toleranz gilt deshalb nur für den Nachnamen, nicht für
    beliebige Wörter im Text."""
    text_lower = text.lower()
    words = re.findall(r"\w+", text_lower)
    mentioned = []
    for entry in list_authors():
        full_name_lower = entry["name"].lower()
        surname = full_name_lower.rsplit(" ", 1)[-1]
        exact = full_name_lower in text_lower or re.search(rf"\b{re.escape(surname)}\b", text_lower)
        fuzzy = (
            not exact
            and len(surname) >= _FUZZY_MIN_SURNAME_LEN
            and any(_within_one_edit(surname, w) for w in words)
        )
        if exact or fuzzy:
            mentioned.append(entry["name"])
    return mentioned
