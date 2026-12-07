"""Misst die Antwortlänge/-struktur auf Beratungsfragen (Idee ffd7eda8).

KOSTENPFLICHTIG (je Frage, Lauf und Variante ein Modellaufruf). Nur auf einem
lokalen Dev-Server, der mit ENVIRONMENT=development läuft; er stellt
POST /api/dev/vergleich bereit (app/routes_account.py). Messung auf einer
Prod-Kopie der Daten, siehe tools/retrieval_eval.py (Kopf, Abschnitt
"Vor einem Tag mit Änderung an der Suche"):

    ENVIRONMENT=development python -m uvicorn app.main:app --port 8000
    PYTHONPATH=. python tools/beratung_messung.py --varianten basis,sonnet \
        --laeufe 2 --port 8000 --ausgabe data/beratung_messung.json

Varianten: basis (Haiku ohne Stimme), stimme (Stimme + Tonalität = heutiger Chat), sonnet.
Idee dce2e57f: Tonalität vorher/nachher = Variante stimme auf main bzw. auf dem Branch,
je Frage DE und EN, zwei Läufe; Kennzahlen Don't-Treffer und Belegquote. Ausgabe: Markdown-Tabelle
auf stdout, alle Antworten als JSON in --ausgabe.
"""
import argparse
import json
import re
import urllib.request
from pathlib import Path

TONALITAET_FILE = Path(__file__).resolve().parent.parent / "app" / "prompts" / "tonalitaet.md"

CONCEPTS = ("zellstruktur", "peripherie", "zentrum", "pfirsich", "leistung", "markt")

QUESTIONS = {
    "Jan1-DE": (
        "Du bist Organisationsberater und stehst vor der Aufgabe, ein Unternehmen in der Pflegebranche bei der "
        "Re-Organisation der Marketing-Arbeit zu unterstützen. Die Organisation hat zwei Geschäftsfelder (eines im "
        "Pflege-Bereich mit rund 60 Einrichtungen, eines im Reha-Bereich mit rund 20 Einrichtungen). Die "
        "Einrichtungen agieren sehr selbstständig, die Organisation ist insgesamt recht dezentral strukturiert. "
        "Was ist aus der Perspektive des Beta-Codex bei der Arbeit an dieser Aufgabe zu beachten?",
        "de",
    ),
    "Jan2-DE": (
        "Du bist Organisationsberater und berätst ein Unternehmen, das bereits weitgehend nach Beta-Prinzipien "
        "organisiert ist. Das Unternehmen ist in Deutschland (drei Markt-Teams) und in Österreich (vier Markt-Teams) "
        "tätig. Während das Geschäft in Österreich gut läuft und die Teams sich gut selbst organisieren können, läuft "
        "es bei zwei der drei deutschen Teams schlecht - und das langfristig. Sie schaffen es nicht, sich selbst zu "
        "erhalten (was eine Prämisse des Organisationsmodells ist). Worauf gilt es aus Beta-Codex-Sicht bei der "
        "Re-Organisation in Deutschland oder bei anderen Interventionen durch die Geschäftsführung zu achten?",
        "de",
    ),
    "Gegenprobe-DE": ("Was ist eine Zentrumszelle?", "de"),
    "Jan2-EN": (
        "You are an organizational consultant advising a company that is already largely organized according to "
        "Beta principles. The company operates in Germany (three market teams) and Austria (four market teams). "
        "While business in Austria is going well and the teams can organize themselves well, two of the three German "
        "teams are doing badly - and have been for a long time. They fail to sustain themselves (which is a premise "
        "of the organizational model). What should be considered from a BetaCodex perspective when reorganizing in "
        "Germany or in other interventions by management?",
        "en",
    ),
}


def count_words(text):
    return len(text.split())


def count_distinct_sources(text):
    return len(set(re.findall(r"\[(\d+)\]", text)))


def count_table_rows(text):
    return sum(1 for line in text.splitlines() if line.startswith("|"))


def count_questions(text):
    return sum(1 for line in text.splitlines() if "?" in line)


def count_concepts(text):
    low = text.lower()
    return sum(1 for c in CONCEPTS if c in low)


def dont_terms():
    """Begriffe der dunklen Seite aus app/prompts/tonalitaet.md (Zeile nach
    "Don’ts"). "abholen (jemanden)" zählt als "abholen"; steht in der Klammer
    ein Großbuchstabe ("(High Performer)"), ist das ein weiterer Begriff."""
    lines = TONALITAET_FILE.read_text(encoding="utf-8").splitlines()
    start = next(i for i, line in enumerate(lines) if line.startswith("Don’ts"))
    terms = []
    for raw in lines[start + 1].split(","):
        base, _, paren = raw.strip().partition("(")
        terms.append(base.strip())
        paren = paren.rstrip(")").strip()
        if paren[:1].isupper():
            terms.append(paren)
    return [t for t in terms if t]


def count_dont_hits(text):
    """Jedes Vorkommen eines Dont-Begriffs als ganzes Wort (bei Begriffen ab 5
    Zeichen mit Beugungsendung s/e/en/n). Zählt auch erlaubte Fälle (in
    Anführungszeichen eingeordnet) - eine Rohzahl für den Vorher/Nachher-Vergleich."""
    total = 0
    for term in dont_terms():
        ending = r"(?:s|e|en|n)?" if len(term) >= 5 else ""
        total += len(re.findall(rf"(?<!\w){re.escape(term)}{ending}(?!\w)", text, flags=re.IGNORECASE))
    return total


def cite_rate(text):
    """Anteil der Sätze mit Quellenverweis [n] an allen Sätzen."""
    sentences = [s for s in re.split(r"(?<=[.!?])\s+", text.strip()) if s]
    return sum(1 for s in sentences if re.search(r"\[\d+\]", s)) / len(sentences) if sentences else 0.0


def _mean(values):
    return sum(values) / len(values)


def summarize(runs):
    answers = [r["answer"] for r in runs]
    return {
        "words": _mean([count_words(a) for a in answers]),
        "sources": _mean([count_distinct_sources(a) for a in answers]),
        "table_rows": _mean([count_table_rows(a) for a in answers]),
        "questions": _mean([count_questions(a) for a in answers]),
        "concepts": _mean([count_concepts(a) for a in answers]),
        "dont_hits": _mean([count_dont_hits(a) for a in answers]),
        "cite_rate": _mean([cite_rate(a) for a in answers]),
        "stop_reasons": [r.get("stop_reason") for r in runs],
    }


def render_markdown(results):
    lines = [
        "| Frage | Variante | Wörter | Quellen | Tabellenzeilen | Fragen | Konzepte | Don't-Treffer | Belegquote | stop_reason |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    for question, by_variant in results.items():
        for variant, runs in by_variant.items():
            s = summarize(runs)
            lines.append(
                f"| {question} | {variant} | {s['words']:.0f} | {s['sources']:.1f} | {s['table_rows']:.1f} "
                f"| {s['questions']:.1f} | {s['concepts']:.1f} | {s['dont_hits']:.1f} | {s['cite_rate']:.0%} | {','.join(str(x) for x in s['stop_reasons'])} |"
            )
    return "\n".join(lines)


def ask(port, question, lang, variant):
    body = json.dumps({"question": question, "variants": [variant]}).encode()
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}/api/dev/vergleich", data=body,
        headers={"Content-Type": "application/json", "X-Lang": lang},
    )
    with urllib.request.urlopen(req, timeout=300) as resp:
        column = json.load(resp)["columns"][variant]
    if column["error"]:
        raise RuntimeError(f"{variant}: {column['error']}")
    return column


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--varianten", default="basis,sonnet")
    ap.add_argument("--laeufe", type=int, default=2)
    ap.add_argument("--port", type=int, default=8000)
    ap.add_argument("--ausgabe", default="data/beratung_messung.json")
    args = ap.parse_args()
    results = {}
    for name, (question, lang) in QUESTIONS.items():
        for variant in args.varianten.split(","):
            results.setdefault(name, {})[variant] = [
                ask(args.port, question, lang, variant) for _ in range(args.laeufe)
            ]
    with open(args.ausgabe, "w", encoding="utf-8") as f:
        json.dump(results, f, ensure_ascii=False, indent=1)
    print(render_markdown(results))


if __name__ == "__main__":
    main()
