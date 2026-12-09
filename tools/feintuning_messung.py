"""Misst den Überarbeitungsvorschlag der Feintuning-Funktion (Idee 9f755652).

KOSTENPFLICHTIG: je Variante A, B, C ein echter Opus-Aufruf (zusammen ca. 0,25 bis 0,35 USD).
Nur gegen einen Dev-Server mit Temp-Daten, nie gegen Produktion: das Skript legt je Variante
drei Feedbacks an, die dort offen bleiben. Der Server braucht einen System-Admin (Dev-Server
mit überbrückter Rolle) und den Anthropic-Schlüssel:

    PYTHONPATH=. python tools/feintuning_messung.py --port 8794

Prüft je Variante: Antwort 200, Text nicht leer und höchstens 20000 Zeichen (C: de und en),
Schutzregeln bestanden (prompt_tuning.check_rules), jede Feedback-Kennung in "umsetzung",
Kosten. Ende: Summe in USD und EUR; Abweichung vom Erwartungsbereich wird gemeldet.
Exit-Code 1, wenn eine Prüfung scheitert."""
import argparse
import json
import sys
import urllib.error
import urllib.request

from app import prompt_tuning

FEEDBACK = {
    "a": ["Die Antwort darf kürzer und sachlicher sein.", "Weniger Fachwörter, mehr Alltagssprache.",
          "Beginne mit der Kernaussage in einem Satz."],
    "b": ["Nenne zuerst die Quelle, dann die Deutung.", "Bitte weniger Aufzählungen, mehr zusammenhängende Sätze.",
          "Bei unklarer Quellenlage ausdrücklich sagen, was fehlt."],
    "c": ["Antworte knapper und ohne Einleitung.", "Zeige Gegenpositionen kurz an.",
          "Verwende kürzere Absätze."],
}
QUESTION = "Was bedeutet Selbstorganisation im Beta-Kodex?"
ANSWER = ("Selbstorganisation bedeutet, dass Teams ihre Entscheidungen selbst treffen und sich über Leistung "
          "und Markt koordinieren, statt über Hierarchie. [1]")
EXPECTED_USD = (0.25, 0.35)


def call(port, path, body=None):
    req = urllib.request.Request(
        f"http://localhost:{port}{path}", data=None if body is None else json.dumps(body).encode(),
        headers={"Content-Type": "application/json"}, method="GET" if body is None else "POST")
    try:
        with urllib.request.urlopen(req, timeout=240) as res:
            return res.status, json.load(res)
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read() or b"{}")


def check(k, port):
    problems = []
    ids = []
    for text in FEEDBACK[k]:
        status, entry = call(port, "/api/varianten/feedback", {"variant": k, "question": QUESTION, "answer": ANSWER, "text": text})
        if status != 200:
            return None, [f"Feedback speichern: HTTP {status}"]
        ids.append(entry["id"])
    status, body = call(port, f"/api/varianten/prompt/{k}/vorschlag", {})
    if status != 200:
        return None, [f"Vorschlag: HTTP {status} {body.get('detail')}"]
    keys = ("de", "en") if k == "c" else ("prompt",)
    for key in keys:
        text = body.get(key) or ""
        if not text.strip() or len(text) > prompt_tuning.MAX_PROMPT:
            problems.append(f"{key}: Text leer oder über {prompt_tuning.MAX_PROMPT} Zeichen ({len(text)})")
    proposal = {"c": {x: body.get(x) for x in keys}}.get(k) or body.get("prompt")
    problems += [f"Schutzregel: {r}" for r in prompt_tuning.check_rules(k, proposal)]
    done = {u["feedback_id"] for u in body.get("umsetzung", [])}
    problems += [f"Feedback {i[:8]} fehlt in umsetzung" for i in ids if i not in done]
    print(f"{k.upper()}: {'OK' if not problems else 'FEHLER'} · Zeichen "
          f"{', '.join(str(len(body.get(x) or '')) for x in keys)} · {body.get('seconds')} s · "
          f"{body.get('cost_usd')} USD")
    return body, problems


def main():
    parser = argparse.ArgumentParser(description="Messung des Überarbeitungsvorschlags (kostenpflichtig)")
    parser.add_argument("--port", type=int, default=8794)
    port = parser.parse_args().port
    total_usd = total_eur = 0.0
    failed = False
    for k in ("a", "b", "c"):
        body, problems = check(k, port)
        for p in problems:
            print(f"  - {p}")
        failed |= bool(problems)
        if body:
            total_usd += body.get("cost_usd") or 0
            total_eur += body.get("cost_eur") or 0
    print(f"Summe: {total_usd:.4f} USD ({total_eur:.4f} EUR); erwartet {EXPECTED_USD[0]} bis {EXPECTED_USD[1]} USD")
    if not EXPECTED_USD[0] <= total_usd <= EXPECTED_USD[1]:
        print("Hinweis: Kosten ausserhalb des Erwartungsbereichs")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
