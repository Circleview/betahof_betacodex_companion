from tools import beratung_messung as bm

ANSWER = """Kurze Einordnung zum Fall [1].

Die Zellstruktur gibt Peripherie und Zentrum klare Rollen [2][3]. Die Zentrumszelle dient der Peripherie [2].

| Zelle | Aufgabe |
|---|---|
| A | Markt |

Für euren Fall heißt das: Marktnähe zuerst.

1. Wer trägt die Leistung heute?
2. Was kostet ein Wechsel?
Kein Fragezeichen hier.
"""


def test_word_count():
    assert bm.count_words("eins zwei\ndrei   vier") == 4
    assert bm.count_words("") == 0


def test_distinct_sources_counts_each_number_once():
    assert bm.count_distinct_sources(ANSWER) == 3
    assert bm.count_distinct_sources("Keine Quelle.") == 0


def test_table_rows_are_lines_starting_with_pipe():
    assert bm.count_table_rows(ANSWER) == 3
    assert bm.count_table_rows("a | b") == 0


def test_guiding_questions_are_lines_with_question_mark():
    assert bm.count_questions(ANSWER) == 2


def test_concept_hits_are_distinct_and_case_insensitive():
    # Zellstruktur, Peripherie, Zentrum, Leistung, Markt -> 5 (Pfirsich fehlt)
    assert bm.count_concepts(ANSWER) == 5
    assert bm.count_concepts("PFIRSICH pfirsich") == 1


def test_summarize_means_over_runs():
    runs = [
        {"answer": "a b", "stop_reason": "end_turn"},
        {"answer": "a b c d [1]", "stop_reason": "max_tokens"},
    ]
    s = bm.summarize(runs)
    assert s["words"] == 3.5
    assert s["sources"] == 0.5
    assert s["stop_reasons"] == ["end_turn", "max_tokens"]


def test_markdown_table_has_one_row_per_question_and_variant():
    results = {"F1": {"basis": [{"answer": "a [1]", "stop_reason": "end_turn"}]}}
    lines = bm.render_markdown(results).splitlines()
    assert lines[0].startswith("| Frage | Variante |")
    assert len([l for l in lines if l.startswith("| F1 | basis")]) == 1


# --- Idee dce2e57f: Tonalität messen ---

def test_dont_terms_come_from_tonalitaet_file():
    terms = bm.dont_terms()
    assert {"Mitarbeiter", "Abteilung", "Schnittstelle", "Budget", "abholen", "Leistungsträger"} <= set(terms)
    assert "High Performer" in terms  # Klammer mit Großbuchstaben = eigener Begriff
    assert "jemanden" not in terms and not any("(" in t for t in terms)


def test_dont_hits_count_every_occurrence_whole_words_only():
    assert bm.count_dont_hits("Die Abteilung und die Abteilungen, jede Schnittstelle.") == 3
    assert bm.count_dont_hits("Mitarbeitende und Zellen.") == 0
    assert bm.count_dont_hits("Man weiß es nicht, Mannschaft schon.") == 1  # "man" nur als ganzes Wort
    assert bm.count_dont_hits("") == 0


def test_cite_rate_is_sentences_with_reference_over_all_sentences():
    assert bm.cite_rate("Eins [1]. Zwei. Drei [2][3]. Vier?") == 0.5
    assert bm.cite_rate("") == 0.0


def test_summarize_and_table_include_dont_hits_and_cite_rate():
    runs = [{"answer": "Die Abteilung [1]. Ohne.", "stop_reason": "end_turn"}]
    s = bm.summarize(runs)
    assert s["dont_hits"] == 1 and s["cite_rate"] == 0.5
    header = bm.render_markdown({"F": {"stimme": runs}}).splitlines()[0]
    assert "Don't-Treffer" in header and "Belegquote" in header
