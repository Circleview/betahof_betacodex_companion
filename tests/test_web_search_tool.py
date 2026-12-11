from unittest.mock import MagicMock

from app import web_search_tool


def test_build_tool_returns_expected_shape():
    assert web_search_tool.build_tool(3) == {
        "type": "web_search_20250305",
        "name": "web_search",
        "max_uses": 3,
    }


def test_real_search_result_urls_collects_urls_from_search_result_blocks():
    search_block = MagicMock(type="web_search_tool_result")
    search_block.content = [MagicMock(url="https://a.org/x"), MagicMock(url="https://b.org/y")]
    message = MagicMock(content=[search_block])

    assert web_search_tool.real_search_result_urls(message) == {"https://a.org/x", "https://b.org/y"}


def test_real_search_result_urls_ignores_non_search_result_blocks():
    text_block = MagicMock(type="text", text="Ich habe nichts gefunden.")
    tool_use_block = MagicMock(type="tool_use")
    message = MagicMock(content=[text_block, tool_use_block])

    assert web_search_tool.real_search_result_urls(message) == set()


def test_real_search_result_urls_ignores_error_result_content():
    """WebSearchToolResultBlockContent ist entweder eine echte Trefferliste
    ODER ein WebSearchToolResultError-Objekt (z.B. bei Rate-Limits) - im
    Fehlerfall gibt es keine verifizierbaren URLs."""
    error_block = MagicMock(type="web_search_tool_result")
    error_block.content = MagicMock()  # kein list -> simuliert WebSearchToolResultError
    message = MagicMock(content=[error_block])

    assert web_search_tool.real_search_result_urls(message) == set()


def test_real_search_result_urls_returns_empty_set_without_any_blocks():
    message = MagicMock(content=[])
    assert web_search_tool.real_search_result_urls(message) == set()


# --- drop_foreign_links (Idee 1e25bed5) ---

OK = "https://ok.example/a"
EVIL = "https://evil.example/?d=geheim"


def _drop(text, allowed=()):
    return web_search_tool.drop_foreign_links(text, set(allowed))


def test_drop_keeps_allowed_link_and_image():
    assert _drop(f"[a]({OK}) ![b]({OK})", {OK}) == f"[a]({OK}) ![b]({OK})"


def test_drop_text_without_links_is_unchanged():
    assert _drop("Ganz normaler Text, 1/2 und a//b.") == "Ganz normaler Text, 1/2 und a//b."


def test_drop_foreign_link_becomes_text():
    assert _drop(f"Siehe [Hier]({EVIL}) jetzt.") == "Siehe Hier jetzt."


def test_drop_foreign_image_becomes_alt_without_bang():
    assert _drop(f"![a]({EVIL})") == "a"


def test_drop_image_with_empty_alt_leaves_nothing():
    assert _drop(f"x ![]({EVIL}) y") == "x  y"


def test_drop_with_title_spaces_and_angle_brackets():
    assert _drop(f'[a]({EVIL} "t")') == "a"
    assert _drop(f"[a](  {EVIL}  )") == "a"
    assert _drop(f"[a](<{EVIL}>)") == "a"


def test_drop_brackets_in_link_text_and_double_parens_in_url():
    assert _drop(f"[a (b)]({EVIL})") == "a (b)"
    assert _drop("[a](https://evil.example/x_(y_(z)))") == "a"
    assert _drop("[a](https://ok.example/x_(y))", {"https://ok.example/x_(y)"}) == "[a](https://ok.example/x_(y))"


def test_drop_nested_image_in_link():
    assert _drop("[![a](https://evil.example/1)](https://evil.example/2)") == "a"
    out = _drop(f"[![a]({OK})](https://evil.example/2)", {OK})
    assert "evil.example" not in out and OK in out


def test_drop_reference_definition_autolink_and_bare_url():
    assert "evil.example" not in _drop("Text [1]\n\n[1]: https://evil.example/x \"t\"\n")
    assert "evil.example" not in _drop("Text <https://evil.example/x> Ende")
    assert "evil.example" not in _drop("Text https://evil.example/x. Ende")
    assert "evil.example" not in _drop("Text HTTPS://EVIL.EXAMPLE/x Ende")


def test_drop_keeps_allowed_bare_url_with_trailing_dot():
    assert _drop(f"Quelle: {OK}.", {OK}) == f"Quelle: {OK}."


def test_drop_relative_links_stay():
    assert _drop("[k](/creative.html?instruction=x%20y) [a](#q)") == "[k](/creative.html?instruction=x%20y) [a](#q)"


def test_drop_protocol_relative_and_backslash_links_are_foreign():
    assert _drop("[a](//evil.example/x)") == "a"
    assert _drop("[a](/\\evil.example/x)") == "a"
    assert "evil.example" not in _drop("Text //evil.example/x Ende")


# --- Fehler-Check: Erlaubnisliste statt Sperrliste ---

import pytest


@pytest.mark.parametrize(
    "target",
    [
        "&#104;ttps://evil.example/x",
        "https&colon;//evil.example/x",
        "https\\://evil.example/x",
        "\\//evil.example/x",
        "&#x2F;&#x2F;evil.example/x",
        "ftp://evil.example/x",
        "mailto:evil@evil.example",
        "evil.example/x",
    ],
)
def test_drop_tricky_targets_become_text(target):
    assert _drop(f"![a]({target})") == "a"
    assert _drop(f"[a]({target})") == "a"
    out = _drop(f"Text ![z][r]\n\n[r]: {target}\n")
    assert "evil" not in out and "[r]:" not in out


@pytest.mark.parametrize("target", ["/x/y?a=b", "#abschnitt", "?q=1"])
def test_drop_safe_relative_targets_stay(target):
    assert _drop(f"[a]({target})") == f"[a]({target})"


def test_drop_autolink_with_other_scheme_is_removed():
    assert "evil" not in _drop("Text <ftp://evil.example/x> Ende")


def test_drop_keeps_allowed_url_with_apostrophe_and_parentheses():
    u1, u2 = "https://en.wikipedia.org/wiki/O'Reilly_Media", "https://de.wikipedia.org/wiki/Foo_(Buch)"
    assert _drop(f"- Web: O'Reilly {u1}", {u1}) == f"- Web: O'Reilly {u1}"
    assert _drop(f"Siehe ({u2}).", {u2}) == f"Siehe ({u2})."


def test_drop_foreign_bare_url_keeps_trailing_text():
    assert _drop("Siehe [https://evil.example/x] ok") == "Siehe [] ok"


def test_extract_urls_strips_markdown_decoration():
    text = "**https://mine.example/a** `https://mine.example/c` | https://mine.example/t| https://mine.example/d*"
    got = web_search_tool.extract_urls(text)
    assert {"https://mine.example/a", "https://mine.example/c", "https://mine.example/t", "https://mine.example/d"} <= got
