"""Gemeinsame Bausteine für Claudes serverseitiges Web-Search-Tool
(web_search_20250305), genutzt sowohl von app/source_discovery.py (Hintergrund-
Suche nach neuen Quellen) als auch von app/llm.py (Kreativ-Modus). Enthält
insbesondere die Halluzinations-Bremse real_search_result_urls(): egal was ein
Modell selbst über gefundene Quellen behauptet, nur URLs, die tatsächlich als
echter Websuche-Treffer in DIESEM Call zurückkamen, gelten als real."""
import re


def build_tool(max_uses: int) -> dict:
    return {"type": "web_search_20250305", "name": "web_search", "max_uses": max_uses}


def real_search_result_urls(message) -> set[str]:
    """Sammelt die URLs, die die Websuche in DIESEM Call tatsächlich
    gefunden hat (message.content enthält dafür eigene
    "web_search_tool_result"-Blöcke, unabhängig von etwaigen anderen
    Tool-Calls im selben Response)."""
    urls: set[str] = set()
    for block in message.content:
        if getattr(block, "type", None) != "web_search_tool_result":
            continue
        content = getattr(block, "content", None)
        if not isinstance(content, list):
            continue  # WebSearchToolResultError statt echter Trefferliste
        for item in content:
            url = getattr(item, "url", None)
            if url:
                urls.add(url)
    return urls


# --- Link-Filter gegen Prompt Injection (Idee 1e25bed5) ---
# Markdown-Link oder -Bild; URL darf Klammern bis zwei Ebenen enthalten (.../Foo_(Buch)),
# <url>, Titel "t" und Leerzeichen um die URL. Gruppe 1 = Text, Gruppe 2 = URL.
MD_LINK_RE = re.compile(
    r"!?\[([^\[\]]*)\]\(\s*<?((?:[^\s()<>]|\((?:[^\s()]|\([^\s()]*\))*\))+)>?(?:\s+\"[^\"]*\")?\s*\)"
)
_REF_DEF_RE = re.compile(r"^[ \t]*\[[^\]\n]*\]:[ \t]*<?(\S+?)>?(?:[ \t]+\"[^\"\n]*\")?[ \t]*$", re.MULTILINE)
_AUTOLINK_RE = re.compile(r"<((?:[a-z][a-z0-9+.-]*:|//)[^\s<>]*)>", re.IGNORECASE)
_BARE_URL_RE = re.compile(r"(?:(?<![\w:/])//|https?://)[^\s<>\"]+", re.IGNORECASE)
# Erlaubnisliste: / (nicht // oder /\), # oder ? am Anfang, kein & (Entity) und kein \ (Escape).
_SAFE_REL_RE = re.compile(r"(?:/(?![/\\])|#|\?)[^&\\]*\Z")
_TRAIL = ".,;:!?)'\"]*_`|~"


def extract_urls(text: str) -> set[str]:
    """Exakte URLs, die ein Text nennt (als Link oder nackt)."""
    urls = {m.group(2) for m in MD_LINK_RE.finditer(text)}
    for m in _BARE_URL_RE.finditer(text):
        urls.update((m.group(0), m.group(0).rstrip(_TRAIL)))
    return urls


def drop_foreign_links(text: str, allowed: set[str]) -> str:
    """Entfernt jede http(s)://- und //-Adresse, die nicht exakt in allowed steht.
    Markdown-Link/-Bild davor wird zum Linktext (ohne "!"). Relative Adressen
    (/ gefolgt von weder / noch \\, #, ...) bleiben."""
    kept: list[str] = []

    def keep(s: str) -> str:
        kept.append(s)
        return f"\x00{len(kept) - 1}\x00"

    def foreign(url: str) -> bool:
        return url not in allowed and not _SAFE_REL_RE.match(url)

    def link(m: re.Match) -> str:
        return m.group(1) if foreign(m.group(2)) else keep(m.group(0))

    text = text.replace("\x00", "")
    prev = None
    while prev != text:  # innen nach außen: [![a](u1)](u2)
        prev = text
        text = MD_LINK_RE.sub(link, text)
    text = _REF_DEF_RE.sub(lambda m: keep(m.group(0)) if not foreign(m.group(1)) else "", text)
    text = _AUTOLINK_RE.sub(lambda m: keep(m.group(0)) if m.group(1) in allowed else "", text)

    def bare(m: re.Match) -> str:
        url = m.group(0)
        if any(url.startswith(a) and not url[len(a):].strip(_TRAIL) for a in allowed):
            return url
        return url[len(url.rstrip(_TRAIL)):]  # Satzzeichen am Ende bleiben

    text = _BARE_URL_RE.sub(bare, text)
    return re.sub(r"\x00(\d+)\x00", lambda m: kept[int(m.group(1))], text)
