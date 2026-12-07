from app import authors


def _isolate(tmp_path, monkeypatch):
    monkeypatch.setattr(authors, "AUTHORS_FILE", tmp_path / "authors.json")


def test_register_author_creates_entry(tmp_path, monkeypatch):
    _isolate(tmp_path, monkeypatch)

    authors.register_author("Niels Pfläging", "source-1")

    assert authors.list_authors() == [
        {"name": "Niels Pfläging", "source_count": 1, "source_ids": ["source-1"]}
    ]


def test_register_author_merges_same_author_different_casing_and_whitespace(tmp_path, monkeypatch):
    _isolate(tmp_path, monkeypatch)

    authors.register_author("Niels Pfläging", "source-1")
    authors.register_author("niels   pfläging", "source-2")

    result = authors.list_authors()
    assert len(result) == 1
    assert result[0]["source_count"] == 2
    assert set(result[0]["source_ids"]) == {"source-1", "source-2"}


def test_register_author_keeps_first_seen_spelling(tmp_path, monkeypatch):
    _isolate(tmp_path, monkeypatch)

    authors.register_author("Niels Pfläging", "source-1")
    authors.register_author("niels   pfläging", "source-2")

    assert authors.list_authors()[0]["name"] == "Niels Pfläging"


def test_register_author_ignores_empty_name(tmp_path, monkeypatch):
    _isolate(tmp_path, monkeypatch)

    authors.register_author("", "source-1")
    authors.register_author("   ", "source-2")

    assert authors.list_authors() == []


def test_register_author_does_not_duplicate_same_source(tmp_path, monkeypatch):
    _isolate(tmp_path, monkeypatch)

    authors.register_author("Jane Doe", "source-1")
    authors.register_author("Jane Doe", "source-1")

    assert authors.list_authors()[0]["source_count"] == 1


def test_unregister_source_removes_source_from_author(tmp_path, monkeypatch):
    _isolate(tmp_path, monkeypatch)

    authors.register_author("Jane Doe", "source-1")
    authors.register_author("Jane Doe", "source-2")

    authors.unregister_source("source-1")

    result = authors.list_authors()
    assert result[0]["source_ids"] == ["source-2"]


def test_unregister_source_removes_author_entirely_when_empty(tmp_path, monkeypatch):
    _isolate(tmp_path, monkeypatch)

    authors.register_author("Jane Doe", "source-1")
    authors.unregister_source("source-1")

    assert authors.list_authors() == []


def test_unregister_source_is_noop_for_unknown_source(tmp_path, monkeypatch):
    _isolate(tmp_path, monkeypatch)

    authors.register_author("Jane Doe", "source-1")
    authors.unregister_source("unknown-source")

    assert authors.list_authors()[0]["source_ids"] == ["source-1"]


def test_list_authors_sorted_alphabetically(tmp_path, monkeypatch):
    _isolate(tmp_path, monkeypatch)

    authors.register_author("Zora Zeisig", "s1")
    authors.register_author("Anna Adler", "s2")
    authors.register_author("moritz mueller", "s3")

    result = authors.list_authors()
    assert [a["name"] for a in result] == ["Anna Adler", "moritz mueller", "Zora Zeisig"]


def test_find_mentioned_matches_full_name_case_insensitively(tmp_path, monkeypatch):
    _isolate(tmp_path, monkeypatch)
    authors.register_author("Peter Pröll", "source-1")

    assert authors.find_mentioned("Wer ist peter pröll?") == ["Peter Pröll"]


def test_find_mentioned_ignores_partial_first_name_only(tmp_path, monkeypatch):
    _isolate(tmp_path, monkeypatch)
    authors.register_author("Peter Pröll", "source-1")

    assert authors.find_mentioned("Was denkt Peter über Führung?") == []


def test_find_mentioned_matches_surname_only(tmp_path, monkeypatch):
    _isolate(tmp_path, monkeypatch)
    authors.register_author("Russell Ackoff", "source-1")

    assert authors.find_mentioned("List die Texte von Ackoff auf.") == ["Russell Ackoff"]
    # Realer Bug 2026-09-14: Tippfehler im Vornamen ("Russel" statt
    # "Russell") verhinderte bisher den Treffer, obwohl der Nachname korrekt
    # geschrieben war.
    assert authors.find_mentioned("Russel Ackoff spricht über Führung.") == ["Russell Ackoff"]


def test_find_mentioned_tolerates_surname_typo(tmp_path, monkeypatch):
    _isolate(tmp_path, monkeypatch)
    authors.register_author("Russell Ackoff", "source-1")

    assert authors.find_mentioned("Was sagt Ackof über Systeme?") == ["Russell Ackoff"]
    assert authors.find_mentioned("Was sagt Akcoff über Systeme?") == ["Russell Ackoff"]


def test_find_mentioned_no_fuzzy_match_for_short_surname(tmp_path, monkeypatch):
    _isolate(tmp_path, monkeypatch)
    authors.register_author("Jos de Blok", "source-1")

    assert authors.find_mentioned("Wir haben ein Bob dabei.") == []


def test_find_mentioned_returns_empty_list_without_match(tmp_path, monkeypatch):
    _isolate(tmp_path, monkeypatch)
    authors.register_author("Peter Pröll", "source-1")

    assert authors.find_mentioned("Was ist der Beta-Kodex?") == []


def test_find_mentioned_can_match_multiple_authors(tmp_path, monkeypatch):
    _isolate(tmp_path, monkeypatch)
    authors.register_author("Peter Pröll", "source-1")
    authors.register_author("Niels Pfläging", "source-2")

    result = authors.find_mentioned("Was verbindet Peter Pröll und Niels Pfläging?")
    assert set(result) == {"Peter Pröll", "Niels Pfläging"}


def test_normalize_name_ignores_casing_and_whitespace():
    assert authors.normalize_name("  Jos   de Blok ") == authors.normalize_name("jos de blok")


def test_find_mentioned_ignores_common_words_similar_to_names(tmp_path, monkeypatch):
    # Idee 35aebb02: difflib-Cutoff 0.8 hielt normale Wörter für Namen.
    _isolate(tmp_path, monkeypatch)
    for name in ["Tory Martin", "Matthias Warmo", "betacodex.org", "Max Dent", "Ina Roeder"]:
        authors.register_author(name, "source-1")

    for text in [
        "Braucht ein Unternehmen eine Marketingabteilung?",
        "Marketing und warum es nervt",
        "Was ist BetaCodex?",
        "Wer sind den Beta-Leuten oder nicht?",
    ]:
        assert authors.find_mentioned(text) == [], text


def test_find_mentioned_allows_one_edit_from_five_chars_but_not_two(tmp_path, monkeypatch):
    _isolate(tmp_path, monkeypatch)
    authors.register_author("Anna Pfeil", "source-1")

    assert authors.find_mentioned("Was sagt Pfiel?") == ["Anna Pfeil"]  # Vertauschung
    assert authors.find_mentioned("Was sagt Pfeill?") == ["Anna Pfeil"]  # Einfügung
    assert authors.find_mentioned("Was sagt Pfel?") == ["Anna Pfeil"]  # Löschung
    assert authors.find_mentioned("Was sagt Pfeul?") == []  # 2 Änderungen
    assert authors.find_mentioned("Was sagt Pfei?") == ["Anna Pfeil"]
