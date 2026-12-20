#!/usr/bin/env python3
"""Klickdummy für die Fragen-Log-Seite (Idee bb299e7a, Stufe 1).

Liefert static/ aus und beantwortet /api/... mit erfundenen Testdaten (keine echten Daten, keine
Anmeldung nötig, Löschen wirkt nur im Speicher). Nur Standardbibliothek, nur 127.0.0.1.

    python3 tools/klickdummy_fragen_log.py [port]      # Standard 8799
    -> http://localhost:8799/question-log.html

Wird vor dem Merge von Stufe 2 gelöscht.
"""
import json
import re
import sys
from datetime import datetime, timedelta, timezone
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

STATIC = Path(__file__).resolve().parent.parent / "static"
DEFAULT_PORT = 8799
# Wie app/main.py: CONTENT_SECURITY_POLICY (keine Inline-Skripte).
CSP = (
    "default-src 'self'; script-src 'self' https://challenges.cloudflare.com; style-src 'self'; "
    "img-src 'self' data: https:; font-src 'self'; media-src 'self' blob:; "
    "connect-src 'self' https://challenges.cloudflare.com; frame-src https://challenges.cloudflare.com; "
    "base-uri 'self'; form-action 'self'; frame-ancestors 'none'"
)
NOW = datetime.now(timezone.utc).replace(microsecond=0)


def iso(**delta):
    return (NOW - timedelta(**delta)).isoformat()


# --- Erfundene Quellen (Form wie in app/routes_varianten.py: _review_answer) ---

def src(i, title, text, highlight, **over):
    d = {
        "source_id": f"demo-{i}", "title": title, "authors": ["Erika Beispiel"], "date": "2021",
        "url": f"https://beispiel.invalid/quelle-{i}", "is_web_fallback": False, "images": [],
        "text": text, "chunk_id": f"demo-chunk-{i}", "highlighted_texts": [highlight], "listen_url": None,
        "url_reachable": True, "text_lang": "de", "title_en": None,
        "summary": f"Erfundene Zusammenfassung zu „{title}“: kurz, sachlich, nur für den Klickdummy.",
        "summary_ai_generated": True, "restricted": False, "deleted": False,
    }
    d.update(over)
    return d


T1 = ("Das Leitfaden-Beispiel beschreibt, wie ein Team ohne feste Leitung Entscheidungen trifft. "
      "Rollen sind klar benannt und jede Rolle hat einen kleinen Entscheidungsraum. "
      "Wer eine Rolle innehat, darf innerhalb dieses Raums ohne Rückfrage handeln. "
      "Wichtige Entscheidungen laufen über ein festes Format mit Vorschlag, Rückfragen und Einwänden.")
H1 = "Wer eine Rolle innehat, darf innerhalb dieses Raums ohne Rückfrage handeln."
T2 = ("Die Notizen zur Rückschau empfehlen einen festen Rhythmus. Alle vier Wochen schaut das Team gemeinsam "
      "auf die Rollen und prüft, ob sie noch zur Arbeit passen. Änderungen werden kurz festgehalten.")
H2 = "Alle vier Wochen schaut das Team gemeinsam auf die Rollen"
T3 = ("Ein erfundenes Fallbeispiel: In der Werkstatt-Runde wurde ein Einwand ernst genommen und der Vorschlag "
      "angepasst, bis niemand mehr einen schwerwiegenden Grund dagegen hatte.")
H3 = "bis niemand mehr einen schwerwiegenden Grund dagegen hatte"
S1 = src(1, "Leitfaden Teamentscheidung (Beispieltext)", T1, H1, title_en="Guide to team decisions (sample text)")
S2 = src(2, "Notizen zur Rückschau (Beispieltext)", T2, H2, authors=["Max Muster"], date="2022")
S3 = src(3, "Fallbeispiel Werkstatt-Runde (Beispieltext)", T3, H3, authors=["Lena Testfrau"], date="2020")
S_WEB = src(4, "Beispielseite: Rollen im Team", "Webseiten-Auszug, erfunden. Rollen werden offen besprochen und aufgeschrieben.",
            "Rollen werden offen besprochen", source_id="web:demo-seite", is_web_fallback=True, allowlist_entry_id="demo-allow",
            url="https://beispiel.invalid/rollen", authors=[], date=None, summary=None)
S_RESTRICTED = src(5, "Geschützte Quelle (Beispieltext)", "…ein kurzer, gekürzter Auszug aus einer geschützten Quelle…",
                   "ein kurzer, gekürzter Auszug", restricted=True)
S_DELETED = src(6, "Gelöschte Quelle (Beispieltext)", "", "", deleted=True, highlighted_texts=[], summary=None)

ANSWER_B = (
    "Ohne feste Leitung entscheidet ein Team gut, wenn Rollen klar sind [1]. **Drei Bausteine** helfen dabei:\n\n"
    "- Klare Rollen mit kleinem Entscheidungsraum [1]\n- Ein festes Format für wichtige Entscheidungen [3]\n"
    "- Eine regelmäßige Rückschau [2]\n\n## Wie fange ich an?\n\nBeginnen Sie mit *einer* Rolle und prüfen Sie nach vier Wochen."
)
ANSWER_A = "Kurz gesagt: Rollen klären [1] und regelmäßig zurückschauen [2]. Mehr braucht es zum Start nicht."
ANSWER_C = "Ein Team braucht **Vertrauen** und ein Format für Einwände [1]. Rollen allein reichen nicht."
META = {"model": "claude-demo-modell", "status": "ok"}


def meta(key, cost, **over):
    return {key: {**META, "cost_eur": cost, **over}}


def entry(i, text, minutes_ago, **over):
    e = {
        "id": f"{i:032x}", "event_types": ["first_question"], "text": text, "answer": None, "feedback": None,
        "mode": None, "section": None, "version": "v0.0.0-demo", "has_answer": False, "conversation_id": None,
        "rating": None, "conversation_rating": None, "variant": None, "input_mode": "text", "variants": None,
        "variant_meta": None, "prompts": None, "timestamp": iso(minutes=minutes_ago),
    }
    e.update(over)
    return e


CID1, CID2 = "1a2b3c4d" + "0" * 24, "9f8e7d6c" + "0" * 24
FULL_META = {**meta("a", 0.012), **meta("b", 0.034), **meta("c", 0.051)}

ENTRIES = [
    # Gespräch mit 3 Runden und A/B/C, ausgespielt B (Runde 1); Runde 2 ausgespielt A; Runde 3: C läuft noch.
    entry(1, "Wie trifft ein Team Entscheidungen ohne Chef?", 60 * 5, conversation_id=CID1, variant="B", rating=4, conversation_rating=5,
          answer=ANSWER_B, has_answer=True, variants={"a": ANSWER_A, "b": ANSWER_B, "c": ANSWER_C}, variant_meta=FULL_META,
          prompts={"a": 2, "b": 1, "c": None}),
    entry(2, "Und wie halten wir die Rollen aktuell?", 60 * 5 - 20, event_types=["follow_up"], conversation_id=CID1, variant="A",
          answer=ANSWER_A, has_answer=True, variants={"a": ANSWER_A, "b": ANSWER_B, "c": ANSWER_C}, variant_meta=FULL_META),
    entry(3, "Gibt es ein Beispiel aus der Praxis?", 60 * 5 - 40, event_types=["follow_up"], conversation_id=CID1,
          answer="Ein erfundenes Beispiel: Die Werkstatt-Runde [1].", has_answer=True,
          variants={"a": "Ein erfundenes Beispiel: Die Werkstatt-Runde [1].", "b": "Beispiel folgt [1]."},
          variant_meta={**meta("a", 0.01), **meta("b", 0.02), "c": {"status": "running", "model": "claude-demo-modell"}}),
    # Zweites, kurzes Gespräch ohne Variantenvergleich (Altbestand im Gespräch).
    entry(4, "Was ist ein Einwand?", 60 * 8, conversation_id=CID2, answer="Ein **Einwand** ist ein Grund, der gegen einen Vorschlag spricht.",
          has_answer=True),
    entry(5, "Wer darf Einwände erheben?", 60 * 8 - 10, event_types=["follow_up"], conversation_id=CID2,
          answer="Alle im Team dürfen Einwände erheben.", has_answer=True),
    # Quellenarten: Web, geschützt, gelöscht.
    entry(6, "Welche Quellenarten gibt es?", 60 * 10, variant="A", answer="Eine Webseite [1], eine geschützte Quelle [2] und eine gelöschte Quelle [3].",
          has_answer=True, variants={"a": "Eine Webseite [1], eine geschützte Quelle [2] und eine gelöschte Quelle [3]."}, variant_meta=meta("a", 0.02)),
    # Altbestand: nur Text, keine Quellen, kein Varianten-Meta.
    entry(7, "Was bedeutet Rollenklarheit?", 60 * 12, answer="**Rollenklarheit** heißt: Jede Person weiß, was ihre Rolle darf.\n\n- kurz\n- klar", has_answer=True),
    entry(8, "Schreibe einen Aushang über die Rückschau.", 60 * 14, event_types=["creative"], mode="creative", input_mode=None,
          answer="## Aushang\n\nAlle vier Wochen: **Rückschau** im Team. Kommt vorbei!", has_answer=True),
    entry(9, "Frage über den MCP-Zugang (erfunden)", 60 * 15, event_types=["mcp"], mode="mcp", input_mode=None,
          answer="Antwort aus dem MCP-Zugang, nur Text.", has_answer=True),
    entry(10, "Eine sehr lange Frage, die über mehrere Zeilen läuft und deshalb gekürzt wird: Wie gehen wir damit um, wenn zwei Rollen "
              "sich überschneiden, niemand sich zuständig fühlt, die Rückschau ausfällt und gleichzeitig ein Einwand offen ist?", 60 * 16,
          event_types=["first_question", "feedback"], feedback="bad", answer="Das lässt sich im Team klären.", has_answer=True),
    entry(11, "Wie sieht eine Antwort mit gefährlichem Inhalt aus?", 60 * 18,
          answer="<script>alert('x')</script> **fett** [Böse](javascript:alert(1)) [Fremd](https://beispiel.invalid/x) [Intern](/creative.html) "
                 "<img src=x onerror=alert(2)>",
          has_answer=True),
    entry(12, "Was passiert, wenn das Laden scheitert?", 60 * 20, answer="Beim zweiten Öffnen klappt es.", has_answer=True),
    entry(13, "Wie war der erste Eindruck?", 60 * 22, event_types=["no_answer"], answer="Dazu habe ich keine Quellen.", has_answer=True),
]
# Mehr als LOG_PAGE_SIZE (30) Blöcke, damit das Nachladen sichtbar wird.
for n in range(14, 14 + 34):
    ENTRIES.append(entry(n, f"Beispielfrage Nr. {n} (Altbestand)", 60 * 24 + n * 90, answer=f"Kurze Beispielantwort Nr. {n}.", has_answer=True))

VARIANT_SOURCES = {
    f"{1:032x}": {"a": [S1, S2], "b": [S1, S2, S3], "c": [S3]},
    f"{2:032x}": {"a": [S1, S2], "b": [S1, S2, S3], "c": [S3]},
    f"{3:032x}": {"a": [S3], "b": [S3]},
    f"{6:032x}": {"a": [S_WEB, S_RESTRICTED, S_DELETED]},
}
# Bearbeiten-Dialog: dieselben Objekte wie in VARIANT_SOURCES, Speichern wirkt also auch nach dem Neuladen.
EDITABLE = {s["source_id"]: s for s in (S1, S2, S3, S_RESTRICTED)}
EDIT_EXTRA = {i: {"text": s["text"], "key_terms": ["Rollen", "Entscheidung"], "relevance_score": 3} for i, s in EDITABLE.items()}
EDIT_FIELDS = ("title", "authors", "date", "url", "listen_url", "restricted", "summary", "text_lang", "title_en")


def source_out(i):
    s = EDITABLE[i]
    return {"id": i, "imported_at": NOW.isoformat(), "chunk_count": 1, "key_terms_ai_generated": True, "has_pdf": False,
            "has_audio": False, "image_count": 0, "text_lang_ai_generated": True, "title_en_ai_generated": True,
            "url_reachable": s["url_reachable"], "summary_ai_generated": s["summary_ai_generated"],
            **{k: s[k] for k in EDIT_FIELDS}, **EDIT_EXTRA[i]}


FAIL_ONCE = {f"{12:032x}"}  # erster Detail-Abruf: 500


def detail(e):
    out = dict(e)
    out["variant_sources"] = VARIANT_SOURCES.get(e["id"], {})
    return out


def lean(e):
    return {k: v for k, v in e.items() if k not in ("answer", "variants")}


class Handler(SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def end_headers(self):
        self.send_header("Content-Security-Policy", CSP)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cache-Control", "no-store")
        super().end_headers()

    def _host_ok(self):
        return re.fullmatch(r"(localhost|127\.0\.0\.1)(:\d+)?", self.headers.get("Host", "")) is not None

    def _json(self, body, status=200):
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _empty(self, status=204):
        self.send_response(status)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _api(self, method):
        path = self.path.split("?")[0]
        if path == "/api/auth/whoami":
            return self._json({"email": "pflege@beispiel.test", "roles": ["quellen_pfleger"], "name": "Test-Quellenpflege"})
        if path == "/api/version":
            return self._json({"version": "klickdummy"})
        if path == "/api/turnstile-config":
            return self._json({"site_key": ""})
        if path == "/api/sources/broken-links-count":
            return self._json({"count": 0})
        if path == "/api/track":
            return self._empty()
        if path == "/api/question-log" and method == "GET":
            return self._json([lean(e) for e in ENTRIES])
        m = re.fullmatch(r"/api/question-log/conversation/([0-9a-f]+)", path)
        if m and method == "DELETE":  # nur im Speicher
            ENTRIES[:] = [e for e in ENTRIES if e["conversation_id"] != m.group(1)]
            return self._json({"message": "ok"})
        m = re.fullmatch(r"/api/question-log/([0-9a-f]{32})", path)
        if m:
            found = next((e for e in ENTRIES if e["id"] == m.group(1)), None)
            if found is None:
                return self._json({"detail": "nicht gefunden"}, 404)
            if method == "DELETE":
                ENTRIES.remove(found)
                return self._json({"message": "ok"})
            if found["id"] in FAIL_ONCE:
                FAIL_ONCE.discard(found["id"])
                return self._json({"detail": "Testfehler (Klickdummy)"}, 500)
            return self._json(detail(found))
        if path == "/api/authors" and method == "GET":
            return self._json([{"name": n} for n in ("Erika Beispiel", "Lena Testfrau", "Max Muster")])
        if path == "/api/chunk-translation" and method == "POST":
            return self._json({"translation": "Made-up sample translation: the guide describes how a team decides without a fixed "
                                              "lead. Whoever holds a role may act within its scope without asking first.",
                               "highlight": "Whoever holds a role may act within its scope without asking first."})
        if path == "/api/terms":
            return self._json(["Entscheidung", "Rollen", "Rückschau"])
        if re.fullmatch(r"/api/sources/[\w-]+/images", path):
            return self._json([])
        if re.fullmatch(r"/api/web-allowlist/demo-allow/pages/[^/]+/exclude", path) and method == "POST":
            return self._json({"message": "ok"})
        m = re.fullmatch(r"/api/sources/(demo-\d+)", path)
        if m and m.group(1) in EDITABLE:
            i = m.group(1)
            if method == "PUT":
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)))
                EDITABLE[i].update({k: body[k] for k in EDIT_FIELDS if k in body})
                EDIT_EXTRA[i].update({k: body[k] for k in EDIT_EXTRA[i] if k in body})
            if method == "DELETE":
                EDITABLE.pop(i).update(deleted=True, text="", highlighted_texts=[])
                return self._json({"message": "ok"})
            return self._json(source_out(i))
        return self._json({"detail": "Im Klickdummy nicht verfügbar"}, 404)

    def _guard(self, method):
        if not self._host_ok():
            return self._json({"detail": "Host nicht erlaubt"}, 403) or True
        if self.path.startswith("/api/"):
            self._api(method)
            return True
        return False

    def do_GET(self):
        if not self._guard("GET"):
            super().do_GET()

    def do_HEAD(self):
        if not self._guard("HEAD"):
            super().do_HEAD()

    def do_DELETE(self):
        self._guard("DELETE") or self._json({"detail": "nur /api"}, 404)

    def do_POST(self):
        self._guard(self.command) or self._json({"detail": "nur /api"}, 404)

    do_PUT = do_PATCH = do_POST


def main(argv):
    port = int(argv[1]) if len(argv) > 1 else DEFAULT_PORT
    server = ThreadingHTTPServer(("127.0.0.1", port), partial(Handler, directory=str(STATIC)))
    print(f"Klickdummy: http://localhost:{port}/question-log.html  (Strg+C beendet)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main(sys.argv)
