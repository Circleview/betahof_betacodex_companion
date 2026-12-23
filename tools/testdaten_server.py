"""Echte App mit erfundenen Daten starten, um Fragen-Log, Expertenbewertung und Quellenpflege im Browser zu prüfen.

Alle Dateipfade unter data/ zeigen auf einen Temp-Ordner, angemeldet ist ein erfundenes Konto mit allen Rollen.
Kein Login, keine echten Daten, kein KI-Schlüssel (ANTHROPIC_API_KEY wird geleert). Nur 127.0.0.1.

    PYTHONPATH=. venv/bin/python tools/testdaten_server.py --port 8812

Erster Start rund 1 Minute (Embedding-Modell). Seiten: /question-log.html, /answer-review.html (Idee bb299e7a).
"""
import argparse
import io
import json
import os
import sys
import tempfile
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

EMAIL = "dev@example.com"
OLD_QUESTION = "Was bedeutet Rollenklarheit? (Altbestand ohne Quellen)"
_RESERVED_PORTS = {8000, 8001}  # Produktion blue/green und Stabil


def data_paths() -> list[tuple[str, str, Path]]:
    """Alle Path-Konstanten der App-Module, die unter data/ liegen (Modul, Name, Pfad)."""
    from app import main

    data = main.BASE_DIR / "data"
    out = []
    for name, module in list(sys.modules.items()):
        if not name.startswith("app.") and name != "app":
            continue
        for attr, value in vars(module).items():
            if isinstance(value, Path) and (value == data or data in value.parents):
                out.append((name, attr, value))
    return out


def isolate(tmp: Path, setattr_=setattr) -> None:
    """Biegt jeden data/-Pfad der App in tmp um (gleiche Unterstruktur). setattr_ = monkeypatch.setattr in Tests."""
    from app import main

    data = main.BASE_DIR / "data"
    for name, attr, path in data_paths():
        target = tmp / path.relative_to(data)
        if not target.suffix:
            target.mkdir(parents=True, exist_ok=True)
        setattr_(sys.modules[name], attr, target)


def as_admin(setattr_=setattr) -> None:
    """Erfundenes Konto mit allen Rollen (Fragen-Log, Bewertung, Pflege)."""
    from app import main, question_log, users

    setattr_(users, "has_role", lambda *a, **k: True)
    setattr_(users, "get_roles", lambda *a, **k: [users.SYSTEM_ADMIN, users.QUELLEN_PFLEGER, users.ANTWORT_PRUEFER])
    setattr_(main, "_get_current_user_email", lambda request: EMAIL)
    setattr_(main, "_session_user_email", lambda request: EMAIL)
    setattr_(question_log, "REVIEW_QUIET", timedelta(0))


def _source(i: int, title: str, text: str, highlight: str) -> dict:
    return {"source_id": f"demo-{i}", "title": title, "authors": ["Erika Beispiel"], "date": "2021",
            "url": f"https://beispiel.invalid/quelle-{i}", "is_web_fallback": False, "text": text,
            "chunk_id": f"demo-{i}-c1", "highlighted_texts": [highlight], "listen_url": None, "url_reachable": None,
            "text_lang": "de", "title_en": None}


def _picture(color: str) -> bytes:
    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (800, 450), color).save(buf, format="PNG")
    return buf.getvalue()


def seed() -> str:
    """Schreibt erfundene Quellen und zwei Log-Einträge in die (umgebogenen) Dateien. Liefert die ID des Gesprächs."""
    from app import main, question_log, source_images

    s1 = _source(1, "Leitfaden Teamentscheidung (Beispieltext)",
                 "Ein Team ohne feste Leitung braucht klare Rollen. Wer eine Rolle innehat, entscheidet in ihrem Raum.",
                 "Wer eine Rolle innehat, entscheidet in ihrem Raum.")
    s2 = _source(2, "Notizen zur Rückschau (Beispieltext)",
                 "Eine regelmäßige Rückschau zeigt, ob die Rollen noch passen.", "Eine regelmäßige Rückschau")
    gone = _source(3, "Gelöschte Quelle (Beispieltext)", "Dieser Text darf nirgends erscheinen.", "nirgends")
    # Bild 1 steht im Text (Marker [bild:1.1]), Bild 2 und das der zweiten Quelle in der Bildleiste.
    for source, colors in ((s1, ("#c0392b", "#2c7fb8")), (s2, ("#2e8b57",))):
        items = [{"data": _picture(c), "page": None} for c in colors]
        source["images"] = [
            {"src": source_images.image_src(source["source_id"], e), "alt": "Erfundenes Schaubild", "page": None}
            for e in source_images.store_images(main.SOURCE_IMAGES_DIR, source["source_id"], items)
        ]
    gone["images"] = [{"src": "https://beispiel.invalid/nie.png", "alt": "", "page": None}]
    now = datetime.now(timezone.utc)
    sources = {s["source_id"]: {"id": s["source_id"], "title": s["title"], "authors": s["authors"], "date": s["date"],
                                "url": s["url"], "text": s["text"], "imported_at": now.isoformat(),
                                "chunk_count": 1,
                                "summary_de": "Erfundene Zusammenfassung.", "summary_en": "Made-up summary."}
               for s in (s1, s2, gone)}
    sources["demo-3"]["deleted_at"] = now.isoformat()
    sources["demo-2"]["url_reachable"] = False  # Warnzeile in der Quellenliste (Idee be0d439f)
    main.SOURCES_FILE.write_text(json.dumps(sources), encoding="utf-8")

    texts = {"a": "Kurz: Rollen klären [1] und zurückschauen [2].",
             "b": "Ein Team entscheidet gut, wenn **Rollen klar** sind [1].\n\n[bild:1.1]\n\n- Rückschau [2]\n- Alte Notiz [3]\n\n"
                  "Mehr unter [diesem Link](/creative.html).",
             "c": "Vertrauen und klare Rollen [1].\n\n```\n┌────────┐      ┌────────┐\n│ Markt  │ ───► │ Team   │\n└────────┘      └────────┘"
                  + "─" * 90 + "\n```\n\nAls Grafik:\n\n```svg\n<svg xmlns=\"\" viewBox=\"0 0 500 200\"><rect width=\"500\" "
                  "height=\"200\" fill=\"#eef6ff\"/>\n\n<text x=\"200\" y=\"100\">MARKT</text></svg>\n```\n\n| Pyramide | Zellstruktur | Dritte Spalte | Vierte Spalte |\n|---|---|---|---|\n"
                  "| Steuerung von oben nach unten (**Push**) [1] | Steuerung vom Markt nach innen (Pull) | c | d |\n\n"
                  "> **Merksatz:** Zentrum dient der Peripherie.\n\n- Punkt\n  - Unterpunkt\n\nKaputt:\n\n"
                  "```svg\n<svg><text>A & B</svg>\n```"}
    eid = uuid.uuid4().hex
    entry = {"id": eid, "timestamp": (now - timedelta(hours=2)).isoformat(), "event_types": ["first_question"],
             "text": "Wie trifft ein Team Entscheidungen ohne Chef?", "answer": texts["b"].replace("[bild:1.1]\n\n", ""), "variant": "b",
             "conversation_id": uuid.uuid4().hex, "version": "v0.0.0-testdaten", "input_mode": "text",
             "variants": texts, "variant_sources": {"a": [s1, s2], "b": [s1, s2, gone], "c": [s1]},
             "variant_meta": {k: {"status": "ok", "model": "testmodell", "cost_eur": 0.01} for k in "abc"}}
    old = {"id": uuid.uuid4().hex, "timestamp": (now - timedelta(days=90)).isoformat(),
           "event_types": ["first_question"], "text": OLD_QUESTION,
           "answer": "**Rollenklarheit** heißt: Jede Person weiß, wofür sie entscheidet [1].", "version": "v0.50.0"}
    question_log.QUESTION_LOG_FILE.write_text(json.dumps([entry, old, *_rated_conversations(now)]), encoding="utf-8")
    return eid


def _rated_conversations(now: datetime) -> list[dict]:
    """Idee be8e40ba: drei Konversationen mit Expertenbewertung - 1/2 (bewertbar), 2/2 (Mülleimer, Feedback, eine Person
    ohne Konto) und 1/2 nicht mehr bewertbar (Variante B abgebrochen). Die erste Konversation bleibt bei 0/2 und in /next vorn."""
    from app import users

    users.invite_user("erika@example.com", users.ANTWORT_PRUEFER, invited_by="testdaten", name="Erika Beispiel")
    users.invite_user("max@example.com", users.ANTWORT_PRUEFER, invited_by="testdaten", name="Max Muster")

    def review(order: str, ranks: dict, bad: list, day: int, feedback: dict | None = None) -> dict:
        out = {"order": list(order), "ranks": {str(k): v for k, v in ranks.items()}, "bad": bad,
               "updated_at": (now - timedelta(days=day)).isoformat()}
        return {**out, "feedback": feedback} if feedback else out

    def conversation(text: str, days: int, reviews: dict, status_b: str = "ok") -> dict:
        variants = {k: f"Erfundene Antwort {k.upper()} zu: {text}" for k in "abc"}
        meta = {k: {"status": status_b if k == "b" else "ok", "model": "testmodell", "cost_eur": 0.01} for k in "abc"}
        return {"id": uuid.uuid4().hex, "timestamp": (now - timedelta(days=days)).isoformat(), "event_types": ["first_question"],
                "text": text, "answer": variants["a"], "variant": "a", "conversation_id": uuid.uuid4().hex,
                "version": "v0.0.0-testdaten", "variants": variants, "variant_meta": meta, "reviews": reviews}

    return [
        conversation("Wie läuft eine Konsentmoderation ab?", 9, {
            "erika@example.com": review("bca", {1: 1, 2: 2, 3: 3}, [], 8, {"b": "Klar gegliedert, passende Quelle.", "c": "Tabelle ist unübersichtlich."})}),
        conversation("Was bedeutet Subsidiarität im Beta-Kodex?", 6, {
            "erika@example.com": review("abc", {1: 1, 2: 2, 3: 3}, [], 5, {"a": "Beste Erklärung, wörtliche Zitate helfen."}),
            "kim@example.com": review("cab", {1: 1, 3: 2}, [2], 4, {"a": "Ohne Beleg für die zweite Aussage."})}),
        conversation("Wer entscheidet über Budgets?", 4, {
            "max@example.com": review("acb", {1: 2, 2: 1, 3: 3}, [], 3)}, status_b="timeout"),
    ]


def parse_args(argv=None):
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--port", type=int, required=True, help="freier Port, nie 8000/8001")
    args = p.parse_args(argv)
    if args.port in _RESERVED_PORTS:
        p.error(f"Port {args.port} gehört einer echten Instanz")
    return args


def run(argv=None) -> None:
    args = parse_args(argv)
    os.environ["ANTHROPIC_API_KEY"] = ""  # nie echte KI-Aufrufe
    os.environ.setdefault("ANSWER_VARIANTS_ENABLED", "true")
    from app import main

    tmp = Path(tempfile.mkdtemp(prefix="betacodex-testdaten-"))
    isolate(tmp)
    as_admin()
    seed()
    print(f"Testdaten in {tmp}\nhttp://127.0.0.1:{args.port}/question-log.html", flush=True)
    import uvicorn

    uvicorn.run(main.app, host="127.0.0.1", port=args.port, log_level="warning")


if __name__ == "__main__":
    run()
