"""Bericht: welche Quellen verlieren beim Chunking ein Inhaltsverzeichnis?

Aufruf: python scripts/toc_report.py PFAD/sources.json  (nur stdout, schreibt nie).
Nennt je Quelle ID (8), entfernte Zeichen, Anteil, erste/letzte entfernte Zeile
(bei restricted nur Zahlen) und Quellen mit Kopfzeile ohne Entfernung.
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app.chunking import _TOC_HEADERS, strip_toc  # noqa: E402


def _removed_lines(old: str, new: str) -> list[str]:
    left = set(new.splitlines())
    return [ln.strip() for ln in old.splitlines() if ln.strip() and ln not in left]


def main(path: str) -> None:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    sources = data.values() if isinstance(data, dict) else data
    hit = miss = 0
    for s in sources:
        text = s.get("text") or ""
        if s.get("deleted_at") or not text:
            continue
        sid = s["id"][:8]
        new = strip_toc(text)
        if new != text:
            hit += 1
            gone = _removed_lines(text, new)
            note = ""
            if not s.get("restricted") and gone:
                note = f' erste="{gone[0][:80]}" letzte="{gone[-1][:80]}"'
            print(f"ENTFERNT {sid} {len(text) - len(new)} Zeichen {100 * (len(text) - len(new)) / len(text):.1f}%{note}")
        elif any(ln.strip().lstrip("#|").strip().rstrip(":").strip().lower() in _TOC_HEADERS
                 for ln in text[: len(text) // 5].splitlines()):
            miss += 1
            print(f"KOPFZEILE OHNE ENTFERNUNG {sid} (Schutzregel hat gegriffen)")
    print(f"Summe: {hit} entfernt, {miss} Kopfzeile ohne Entfernung")


if __name__ == "__main__":
    main(sys.argv[1])
