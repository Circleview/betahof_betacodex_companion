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
