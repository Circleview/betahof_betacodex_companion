from app.chunking import _encoding, chunk_text, split_sentences, strip_toc


def test_empty_text_returns_no_chunks():
    assert chunk_text("") == []


def test_short_text_returns_single_chunk():
    text = "Ein kurzer Satz über den BetaCodex."
    chunks = chunk_text(text)
    assert chunks == [text]


def test_long_text_is_split_into_multiple_chunks():
    text = " ".join(f"wort{i}" for i in range(3000))
    chunks = chunk_text(text, chunk_size=900, overlap=130)
    assert len(chunks) > 1


def test_non_final_chunks_match_requested_token_size():
    text = " ".join(f"wort{i}" for i in range(3000))
    chunks = chunk_text(text, chunk_size=900, overlap=130)
    for chunk in chunks[:-1]:
        assert len(_encoding.encode(chunk)) == 900


def test_consecutive_chunks_overlap():
    text = " ".join(f"wort{i}" for i in range(3000))
    chunks = chunk_text(text, chunk_size=900, overlap=130)
    first_word_of_second_chunk = chunks[1].split()[0]
    assert first_word_of_second_chunk in chunks[0]


def test_chunk_boundaries_snap_to_sentence_ends_when_punctuation_present():
    # Viele kurze Sätze, damit garantiert eine Satzgrenze innerhalb der
    # Toleranz um jede Ziel-Chunk-Grenze liegt.
    text = " ".join(f"Dies ist Satz Nummer {i}." for i in range(600))
    chunks = chunk_text(text, chunk_size=900, overlap=130)
    assert len(chunks) > 1
    for chunk in chunks[:-1]:
        assert chunk.rstrip().endswith(".")


def test_split_sentences_splits_on_punctuation():
    text = "Erster Satz. Zweiter Satz! Dritter Satz?"
    assert split_sentences(text) == ["Erster Satz.", "Zweiter Satz!", "Dritter Satz?"]


def test_split_sentences_returns_single_sentence_unchanged():
    assert split_sentences("Nur ein Satz ohne Satzzeichen") == ["Nur ein Satz ohne Satzzeichen"]


def test_split_sentences_returns_empty_list_for_empty_text():
    assert split_sentences("") == []
    assert split_sentences("   ") == []


# --- Kapitelweises Chunking (Idee 8d1b69dd) ---------------------------------

def _old_chunk_text(text, chunk_size=900, overlap=130):
    """Eingefrorene Kopie des Algorithmus vor der Kapitel-Erweiterung."""
    from app.chunking import _snap_to_sentence_boundary
    tokens = _encoding.encode(text)
    if not tokens:
        return []
    chunks, start = [], 0
    while start < len(tokens):
        target_end = start + chunk_size
        if target_end >= len(tokens):
            end = len(tokens)
        else:
            end = _snap_to_sentence_boundary(tokens, start, target_end) or target_end
        chunks.append(_encoding.decode(tokens[start:end]))
        if end >= len(tokens):
            break
        start = end - overlap
    return chunks


def _words(prefix, n):
    return " ".join(f"{prefix}{i}" for i in range(n))


def _ntok(s):
    return len(_encoding.encode(s))


def test_without_headings_identical_to_old_algorithm():
    for n in (10, 900, 1500, 3000):
        text = _words("wort", n)
        assert chunk_text(text) == _old_chunk_text(text)
    sentences = " ".join(f"Dies ist Satz Nummer {i}." for i in range(600))
    assert chunk_text(sentences, 300, 50) == _old_chunk_text(sentences, 300, 50)
    # '#' ohne gültige Überschrift ändert nichts
    odd = "#Tag und #### vier und # \n" + _words("x", 2000)
    assert chunk_text(odd) == _old_chunk_text(odd)


def test_sections_are_not_mixed_across_chunks():
    secs = [f"# Kapitel {i}\n\n{_words(f'k{i}w', 150)}" for i in range(4)]
    chunks = chunk_text("\n\n".join(secs))
    for c in chunks:
        # kein Chunk enthält Teile mehrerer Kapitel
        assert sum(f"# Kapitel {i}" in c for i in range(4)) <= 1
        # und jeder beginnt an einer Überschrift
        assert c.startswith("# Kapitel")
    assert len(chunks) == 4


def test_small_sections_are_merged_up_to_limit():
    secs = [f"## Abschnitt {i}\n\n{_words(f'a{i}w', 30)}" for i in range(3)]
    text = "\n\n".join(secs)
    chunks = chunk_text(text)
    assert chunks == [text]  # wörtlicher Ausschnitt, alles in einem Chunk


def test_merged_chunks_respect_limit():
    secs = [f"# K{i}\n\n{_words(f'k{i}w', 60)}" for i in range(10)]
    chunks = chunk_text("\n\n".join(secs))
    assert all(_ntok(c) <= 900 for c in chunks)
    assert len(chunks) > 3


def test_long_section_split_with_heading_prefix():
    text = "# Langes Kapitel\n\n" + _words("lang", 3000)
    chunks = chunk_text(text)
    assert len(chunks) > 2
    assert chunks[0].startswith("# Langes Kapitel")
    for c in chunks:
        assert c.startswith("# Langes Kapitel")
        assert _ntok(c) <= 900


def test_overlap_never_crosses_heading():
    text = "# Eins\n\n" + _words("eins", 2000) + "\n\n# Zwei\n\n" + _words("zwei", 2000)
    chunks = chunk_text(text)
    for c in chunks:
        assert not ("eins" in c and "zwei" in c)


def test_huge_heading_terminates_and_prefix_is_capped():
    text = "# " + _words("titel", 2000) + "\n\n" + _words("body", 3000)
    chunks = chunk_text(text)
    assert len(chunks) > 2
    for c in chunks[1:]:
        assert _ntok(c) <= 900
        assert c.startswith("# titel0")


def test_chunk_size_not_above_overlap_raises():
    import pytest
    for text in ("# A\n\ntext", "ohne Überschrift"):
        with pytest.raises(ValueError):
            chunk_text(text, chunk_size=100, overlap=100)
        with pytest.raises(ValueError):
            chunk_text(text, chunk_size=50, overlap=100)


def test_text_before_first_heading_is_own_section():
    pre = _words("vor", 350)
    text = pre + "\n\n# Kapitel\n\n" + _words("kap", 350)
    chunks = chunk_text(text)
    assert chunks[0] == pre
    assert chunks[1].startswith("# Kapitel")


def test_heading_after_heading_gives_no_empty_chunk():
    text = "# A\n# B\n## C\n\n" + _words("x", 50)
    chunks = chunk_text(text)
    assert all(c.strip() for c in chunks)
    assert chunks == [text]


def test_no_boundary_in_code_block_or_invalid_heading():
    text = (
        "# Echt\n\nText\n```\n# kein Kapitel im Code\n```\n"
        "#Tag\n#### vier\n# \nEnde"
    )
    assert chunk_text(text) == [text]
    big = "# Echt\n\n" + _words("a", 700) + "\n```\n# im Code\n" + _words("b", 700) + "\n```\n"
    for c in chunk_text(big):
        assert c.startswith("# Echt")  # kein Chunk beginnt mit der Code-Zeile


def test_heading_only_text_returns_chunk():
    assert chunk_text("# Nur Titel") == ["# Nur Titel"]
    assert chunk_text("   \n  ") == _old_chunk_text("   \n  ")


def test_truncated_heading_prefix_has_no_broken_characters():
    for heading in ("🎉" * 80, "✨" * 80, "🇩🇪" * 80):
        text = "# " + heading + "\n\n" + _words("body", 3000)
        chunks = chunk_text(text)
        assert len(chunks) > 2
        assert all("\ufffd" not in c for c in chunks)


# --- Bild-Zuordnung (Idee ff895248) -------------------------------------------


def _img(anchor, name="a"):
    return {"kind": "url", "url": f"https://img.example.org/{name}.jpg", "alt": "Alt", "anchor": anchor}


def test_assign_images_puts_image_into_chunk_with_its_anchor():
    from app.chunking import assign_images

    chunks = ["Erster Chunk über Budgets und Steuerung.", "Zweiter Chunk über die Selbstorganisation von Teams."]

    result = assign_images(chunks, [_img("Zweiter Chunk über die Selbstorganisation")])

    assert result[0] == []
    assert result[1] == [{"kind": "url", "url": "https://img.example.org/a.jpg", "alt": "Alt", "page": None}]


def test_assign_images_matches_despite_markdown_and_whitespace_differences():
    from app.chunking import assign_images

    chunks = ["Einleitung.", "Statt **Kontrolle** und\nBürokratie: Ansätze für Teams."]

    result = assign_images(chunks, [_img("Statt Kontrolle und Bürokratie: Ansätze für Teams.")])

    assert len(result[1]) == 1


def test_assign_images_discards_image_with_unknown_anchor():
    from app.chunking import assign_images

    assert assign_images(["Nur dieser Text."], [_img("Ein ganz anderer Satz, der nirgends steht.")]) == [[]]


def test_assign_images_takes_first_chunk_that_contains_anchor():
    from app.chunking import assign_images

    chunks = ["Gemeinsamer Satz im Überlapp.", "Gemeinsamer Satz im Überlapp. Und mehr."]

    result = assign_images(chunks, [_img("Gemeinsamer Satz im Überlapp.")])

    assert [len(r) for r in result] == [1, 0]


def test_assign_images_allows_at_most_three_per_chunk():
    from app.chunking import assign_images

    images = [_img("Gemeinsamer Anker Satz", name=f"i{i}") for i in range(5)]

    result = assign_images(["Gemeinsamer Anker Satz steht hier."], images)

    assert len(result[0]) == 3


def test_assign_images_keeps_file_images_with_page_and_drops_anchor():
    from app.chunking import assign_images

    image = {"kind": "file", "file": "a" * 32 + ".webp", "page": 7, "anchor": "Seitentext der siebten Seite"}

    result = assign_images(["Seitentext der siebten Seite und mehr."], [image])

    assert result == [[{"kind": "file", "file": "a" * 32 + ".webp", "alt": "", "page": 7}]]


def test_assign_images_discards_image_when_its_first_matching_chunk_is_full():
    from app.chunking import assign_images

    chunks = ["Gemeinsamer Anker Satz hier.", "Gemeinsamer Anker Satz hier und weiter."]
    images = [_img("Gemeinsamer Anker Satz", name=f"i{i}") for i in range(4)]

    result = assign_images(chunks, images)

    assert [len(r) for r in result] == [3, 0]


def test_assign_images_skips_irrelevant_and_keeps_descriptions():
    from app.chunking import assign_images

    images = [
        {"kind": "url", "url": "https://x/deko.jpg", "anchor": "Teams", "relevant": False},
        {"kind": "url", "url": "https://x/modell.jpg", "anchor": "Teams", "relevant": True, "alt_de": "Modell", "alt_en": "Model"},
    ]
    result = assign_images(["Es geht um Teams."], images)
    assert [i["url"] for i in result[0]] == ["https://x/modell.jpg"]
    assert result[0][0]["alt_en"] == "Model"


# --- Inhaltsverzeichnis (Idee 6f76d649) ---------------------------------------
import time

_BODY = "\n".join(f"Dieser Satz im Fließtext Nummer {i} erzählt etwas über Zellstruktur und Führung." for i in range(60))


def _toc_lines(n=12, start=10):
    return [f"Kapitel {i} über ein Thema {start + 4 * i}" for i in range(n)]


def _book(header, toc_lines, first_heading="# Erstes Kapitel Anfang", body=_BODY):
    return "Titelseite\nVorwort kurz\n\n" + header + "\n" + "\n".join(toc_lines) + "\n\n" + first_heading + "\n" + body


def _joined(chunks):
    return "\n".join(chunks)


def test_toc_german_inhalt_removed_chapter_kept():
    lines = _toc_lines()
    lines.insert(3, "10")  # Zahl auf eigener Zeile (Seitenumbruch)
    lines[8] = "Titel ohne Zahl in der Zeile"
    chunks = chunk_text(_book("Inhalt", lines))
    text = _joined(chunks)
    assert "Kapitel 4 über ein Thema" not in text
    assert "# Erstes Kapitel Anfang" in text


def test_toc_inhaltsverzeichnis_uppercase_narrow_lines_removed():
    lines = ["1 SUBSIDIARITÄT IN DER ZUSAMMENARBEIT –", "HERAUSFORDERUNG FÜR DIE FÜHRUNG 9 ",
             "1.1 UNTERNEHMENSGESTALTUNG: INITIATIVE ZUSAMMEN-", "ARBEIT DER EINZELNEN 9", "1.2 FÜHREN UND GEFÜHRT 14",
             "1.3 SUBSIDIARITÄT UND FÜHRUNG 22", "2 DURCH FÜHRUNG ZUM", "MARKENWERT 25", "2.1 BEGEGNUNG MIT DER MARKE 26"]
    text = _joined(chunk_text(_book("Inhaltsverzeichnis ", lines)))
    assert "2.1 BEGEGNUNG MIT DER MARKE" not in text
    assert "# Erstes Kapitel Anfang" in text


def test_toc_table_of_contents_columns_removed():
    lines = ["Introduction       3", "Myths About Motivation     5", "Hygiene vs. Motivators    8",
             "Steps for Job Enrichment     17", "Exhibit 1 Factors affecting job attitudes   7", "reported in 12 investigation",
             "Exhibit 2 Principles of vertical job loading   13"]
    text = _joined(chunk_text(_book("Table of Contents ", lines)))
    assert "Hygiene vs. Motivators" not in text
    assert "# Erstes Kapitel Anfang" in text


def test_toc_with_page_header_is_all_or_nothing():
    first = ["Contributors ix Acknowledgments xi", "1 Lean Production 2", "Unions and Management 20", "Workers Roles 41"]
    second = ["6 Transformation of Relations 108", "7 Beyond Management 131", "8 Are Transplants Restoring 156", "9 Assembly Plant Study 181"]
    raw = _book("Contents ", first + ["| CONTENTS"] + second)
    text = _joined(chunk_text(raw))
    removed = "Unions and Management 20" not in text
    also = "Assembly Plant Study 181" not in text
    assert removed == also


def test_toc_duplicate_block_both_removed():
    toc = _toc_lines(8)
    raw = "Titel\n\nInhalt\n" + "\n".join(toc) + "\n\nFußzeile Verlag und Adresse\nZweite Zeile Impressum\nDritte Zeile Impressum\nVierte Zeile Impressum\nFünfte Zeile Impressum\n\nInhalt\n" + "\n".join(toc) + "\n\n# Erstes Kapitel Anfang\n" + _BODY
    text = _joined(chunk_text(raw))
    assert "Kapitel 3 über ein Thema" not in text
    assert "# Erstes Kapitel Anfang" in text


def test_toc_with_three_entries_unchanged():
    raw = _book("Inhalt", _toc_lines(3))
    assert "Kapitel 1 über ein Thema" in _joined(chunk_text(raw))


def test_toc_header_after_20_percent_unchanged():
    raw = _BODY + "\n\nInhalt\n" + "\n".join(_toc_lines()) + "\n\n" + _BODY + "\n" + _BODY
    assert "Kapitel 4 über ein Thema" in _joined(chunk_text(raw))


def test_toc_block_over_15_percent_unchanged():
    raw = "Inhalt\n" + "\n".join(_toc_lines(12)) + "\n\nEin kurzer Rest."
    assert "Kapitel 4 über ein Thema" in _joined(chunk_text(raw))


def test_list_with_years_and_words_unchanged():
    lines = ["Gegründet im Jahr 1998.", "Das Wetter war mild", "Er kam im", "Es war ein Zeitraum von 2001 bis 2005.",
             "Ein ruhiger Tag war es im", "Wir treffen uns im Mai 2020"]
    raw = _book("Inhalt", lines)
    assert "Das Wetter war mild" in _joined(chunk_text(raw))


def test_toc_descending_numbers_unchanged():
    lines = [f"Eintrag {i} Zahl {90 - 7 * i}" for i in range(10)]
    assert "Eintrag 3 Zahl" in _joined(chunk_text(_book("Inhalt", lines)))


def test_text_only_toc_unchanged_and_not_empty():
    raw = "Inhalt\n" + "\n".join(_toc_lines(10))
    chunks = chunk_text(raw)
    assert chunks and "Kapitel 4 über ein Thema" in _joined(chunks)


def test_toc_removal_deterministic():
    raw = _book("Inhalt", _toc_lines())
    assert chunk_text(raw) == chunk_text(raw)


def test_toc_pathological_input_is_fast():
    for raw in ("Inhalt\n" + "." * 200_000 + "\n" + _BODY, "\n" * 40_000 + _BODY, "Inhalt" + "\n" * 40_000 + _BODY):
        start = time.perf_counter()
        strip_toc(raw)
        assert time.perf_counter() - start < 1


def test_toc_anchor_image_lands_in_chapter_chunk():
    from app.chunking import assign_images
    anchor_line = "Zellstruktur Anker Zeile Besonders"
    toc = _toc_lines(8)
    toc.append(anchor_line + " 99")
    raw = _book("Inhalt", toc, body=anchor_line + " im Kapitel steht.\n" + _BODY)
    chunks = chunk_text(raw)
    refs = assign_images(chunks, [{"kind": "url", "url": "https://x/y.png", "anchor": anchor_line}])
    idx = next(i for i, r in enumerate(refs) if r)
    assert "im Kapitel steht" in chunks[idx]


def _gone(raw, needle):
    return needle not in _joined(chunk_text(raw))


def test_toc_stops_before_chapter_heading():
    raw = "Titel\n\nInhalt\n" + "\n".join(_toc_lines(8)) + "\n# Teil 1 Grundlagen\nEin Zitat aus dem Jahr\nvon Meyer, 1960\n" + _BODY
    text = _joined(chunk_text(raw))
    assert "Kapitel 3 über ein Thema" not in text and "# Teil 1 Grundlagen" in text


def test_toc_prose_with_trailing_years_is_kept():
    prose = [f"Dies ist eine lange Prosazeile Nummer {i} mit genug Text um sicher über sechzig Zeichen zu liegen" + (" 1997" if i % 3 == 2 else "") for i in range(60)]
    raw = "Titel\n\nInhalt\n" + "\n".join(_toc_lines(45)) + "\n" + "\n".join(prose) + "\n\n" + _BODY * 4
    text = _joined(chunk_text(raw))
    assert "Kapitel 3 über ein Thema" not in text
    assert all(p in text for p in prose)


def test_toc_over_12000_chars_is_unchanged():
    lines = [f"Kapitel {i} " + "x" * 100 + f" {i + 1}" for i in range(150)]
    raw = "Titel\n\nInhalt\n" + "\n".join(lines) + "\n\n" + "Fließtext Satz. " * 3000
    assert "Kapitel 3 " in _joined(chunk_text(raw)) and "Kapitel 140 " in _joined(chunk_text(raw))


def test_toc_overview_header_glued_and_range_page_numbers():
    lines = ["Seite", "Die Erfindung zweier Managements: Geschichte paralleler Einsichten3",
             "Follett und Taylor: Die Gründerin und der Gründer im Vergleich 4-5",
             "Von der Schwierigkeit, Mary P. Follett zu verorten6", "Die langlebigen Fehlinterpretationen 7",
             "Wie Forscher unser Bild der Geschichte prägten9-10", "Die Taylor-Wanne und die Renaissance 11"]
    raw = _book("Inhaltsübersicht", lines)
    assert _gone(raw, "Taylor-Wanne") and "# Erstes Kapitel Anfang" in _joined(chunk_text(raw))


def test_toc_header_flood_is_fast():
    raw = "Inhalt\n9\n8\n7\n6\n5\n" * 170_000
    # Nur strip_toc messen: chunk_text selbst braucht für 1 Mio. Zeichen ~0,5 s
    # (Tokenizer) und reißt unter pytest -n auto die Grenze ohne TOC-Bezug.
    start = time.perf_counter()
    strip_toc(raw[:1_000_000])
    assert time.perf_counter() - start < 1


def test_single_uppercase_roman_is_no_page_number():
    from app.chunking import _page_number
    assert _page_number("Das Kapitel X") is None and _page_number("Teil I") is None
    assert _page_number("Vorwort xi") == "xi" and _page_number("Vorwort XI") == "XI"


def test_toc_header_detection_function_is_shared():
    from app.chunking import is_toc_header
    assert is_toc_header("## Inhaltsübersicht:") and not is_toc_header("Inhalt der Tasche")
