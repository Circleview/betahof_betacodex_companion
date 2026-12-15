import logging
import re

import tiktoken

_encoding = tiktoken.get_encoding("cl100k_base")

CHUNK_SIZE = 900
CHUNK_OVERLAP = 130

# Wie weit (relativ zur Chunk-Größe) darf ein Chunk-Ende von der Ziel-
# Tokenanzahl abweichen, um noch auf die nächste Satzgrenze "einzurasten"?
# Wird keine Satzgrenze in diesem Toleranzfenster gefunden (z.B. bei
# interpunktionsfreiem Text), fällt chunk_text() auf den harten Schnitt
# bei der Ziel-Tokenanzahl zurück.
_BOUNDARY_TOLERANCE = 0.15

_SENTENCE_END_RE = re.compile(r"[.!?](?=\s|$)")
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+")


def split_sentences(text: str) -> list[str]:
    """Zerlegt Text anhand von Satzzeichen (./!/?) gefolgt von Leerraum -
    ein regex-basierter Heuristik-Ansatz, der bewusst KEINE Absatz- oder
    Markdown-Struktur voraussetzt, weil die bei PDF-Extraktion und
    Transkripten (YouTube, künftig Audio) nicht robust vorhanden ist."""
    text = text.strip()
    if not text:
        return []
    return [s.strip() for s in _SENTENCE_SPLIT_RE.split(text) if s.strip()]


def _snap_to_sentence_boundary(tokens: list[int], start: int, target_end: int) -> int | None:
    """Sucht nahe `target_end` eine Satzgrenze und gibt die Token-Position
    direkt danach zurück. None, wenn keine Satzgrenze innerhalb der
    Toleranz gefunden wird."""
    tolerance = max(1, int((target_end - start) * _BOUNDARY_TOLERANCE))
    window_end = min(len(tokens), target_end + tolerance)
    window_text = _encoding.decode(tokens[start:window_end])

    matches = list(_SENTENCE_END_RE.finditer(window_text))
    if not matches:
        return None

    target_len = target_end - start
    best_end = None
    best_distance = None
    for match in matches:
        candidate_len = len(_encoding.encode(window_text[: match.end()]))
        distance = abs(candidate_len - target_len)
        if distance <= tolerance and (best_distance is None or distance < best_distance):
            best_distance = distance
            best_end = start + candidate_len
    return best_end


def _chunk_plain(text: str, chunk_size: int, overlap: int) -> list[str]:
    """Token-Fenster mit Satzgrenzen-Einrasten (der Algorithmus ohne Struktur)."""
    if chunk_size <= overlap:
        raise ValueError("chunk_size muss größer als overlap sein")
    tokens = _encoding.encode(text)
    if not tokens:
        return []

    chunks = []
    start = 0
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


_HEADING_RE = re.compile(r"#{1,3} \S")
_PREFIX_MAX_TOKENS = 50


def _section_starts(text: str) -> list[int]:
    """Zeichenpositionen der Überschriftszeilen (# bis ###), Codeblöcke ausgenommen."""
    starts, pos, in_code = [], 0, False
    for line in text.splitlines(keepends=True):
        if line.lstrip().startswith("```"):
            in_code = not in_code
        elif not in_code and _HEADING_RE.match(line):
            starts.append(pos)
        pos += len(line)
    return starts


def _split_long_section(section: str, chunk_size: int, overlap: int) -> list[str]:
    """Abschnitt > chunk_size: Folge-Chunks bekommen die (gekappte) Überschrift."""
    first_line = section.split("\n", 1)[0]
    if not _HEADING_RE.match(first_line):  # Text vor der ersten Überschrift
        return _chunk_plain(section, chunk_size, overlap)
    heading = _encoding.decode(_encoding.encode(first_line)[:_PREFIX_MAX_TOKENS]).replace("\ufffd", "")
    prefix = heading + "\n"
    # 2 Tokens Reserve, weil Zusammensetzen Token-Grenzen verschieben kann
    budget = max(overlap + 1, chunk_size - len(_encoding.encode(prefix)) - 2)
    chunks = _chunk_plain(section, budget, overlap)
    return chunks[:1] + [prefix + c for c in chunks[1:]]


_TOC_HEADERS = {"inhalt", "inhaltsverzeichnis", "contents", "table of contents"}
_ROMAN_RE = re.compile(r"^m{0,3}(cm|cd|d?c{0,3})(xc|xl|l?x{0,3})(ix|iv|v?i{0,3})$")
_ROMAN_NOT_PAGES = {"mm", "cd", "cm", "mix", "mi", "di", "li", "mc", "md", "cc", "dc", "lc", "dl", "ml"}
_TOC_GAP = 4  # Zeilen ohne Seitenzahl, nach denen das Verzeichnis als zu Ende gilt
_TOC_MIN_LINES = 5
_TOC_MAX_CHARS = 12000
_TOC_MAX_SHARE = 0.15
_TOC_HEAD_SHARE = 0.2
_TOC_LINE_MAX = 200
_log = logging.getLogger(__name__)


def _page_number(line: str) -> str | None:
    """Letztes Wort der Zeile, wenn es eine Seitenzahl ist (1-4 Ziffern oder
    römisch, einheitlich groß/klein), sonst None. Nur auf kurzen Zeilen."""
    if len(line) > _TOC_LINE_MAX:
        return None
    words = line.split()
    if not words:
        return None
    w = words[-1]
    if w.isascii() and w.isdigit() and len(w) <= 4:
        return w
    if len(w) <= 8 and (w.islower() or w.isupper()) and w.isalpha() and w.lower() not in _ROMAN_NOT_PAGES and _ROMAN_RE.match(w.lower()):
        return w
    return None


def _toc_block_end(lines: list[str], start: int, limit_chars: int) -> int | None:
    """Index (einschließlich) der letzten Seitenzahl-Zeile ab der Kopfzeile
    `start`; None, wenn keine folgt."""
    last = None
    gap = 0
    chars = 0
    for i in range(start + 1, len(lines)):
        chars += len(lines[i])
        if chars > limit_chars:
            break
        if not lines[i].strip():
            continue
        if _page_number(lines[i].strip()):
            last, gap = i, 0
        else:
            gap += 1
            if gap > _TOC_GAP:
                break
    return last


def _toc_ok(block: list[str]) -> bool:
    filled = [ln.strip() for ln in block if ln.strip()]
    if len(filled) < _TOC_MIN_LINES:
        return False
    numbers = [_page_number(ln) for ln in filled]
    if sum(n is not None for n in numbers) * 2 < len(filled):
        return False
    arabic = [int(n) for n in numbers if n and n.isdigit()]
    pairs = list(zip(arabic, arabic[1:]))
    return not pairs or sum(b >= a for a, b in pairs) >= 0.7 * len(pairs)


def _strip_toc_once(text: str) -> str:
    lines = text.splitlines(keepends=True)
    head_limit = len(text) * _TOC_HEAD_SHARE
    max_chars = min(_TOC_MAX_CHARS, len(text) * _TOC_MAX_SHARE)
    out: list[str] = []
    pos = i = 0
    while i < len(lines):
        ln = lines[i]
        if pos < head_limit and ln.strip().lstrip("#|").strip().rstrip(":").strip().lower() in _TOC_HEADERS:
            end = _toc_block_end(lines, i, max_chars)
            if end is not None:
                block = lines[i:end + 1]
                size = sum(len(b) for b in block)
                if size <= max_chars and _toc_ok(block):
                    out.append("\n\n")
                    pos += size
                    i = end + 1
                    continue
        out.append(ln)
        pos += len(ln)
        i += 1
    return "".join(out)


def strip_toc(text: str) -> str:
    """Entfernt Inhaltsverzeichnisse (Kopfzeile + Zeilen mit Seitenzahl am Ende)
    vor dem Zerlegen; der gespeicherte Volltext bleibt unberührt. Im Zweifel
    unverändert. Deterministisch.
    # ponytail: feste Grenzwerte; Verzeichnisse ohne Seitenzahlen (EPUB/Web) und
    # Punktreihen bleiben; anpassen erst bei Fällen aus scripts/toc_report.py."""
    result = text
    for _ in range(3):
        nxt = _strip_toc_once(result)
        if nxt == result or not nxt.strip():
            break
        result = nxt
    if result != text:
        _log.info("Inhaltsverzeichnis entfernt: %d Zeichen", len(text) - len(result))
    return result


def chunk_text(text: str, chunk_size: int = CHUNK_SIZE, overlap: int = CHUNK_OVERLAP) -> list[str]:
    """Zerlegt Text kapitelweise (Markdown-Überschriften # bis ###); ohne
    Überschriften exakt das Token-Fenster-Verfahren."""
    if chunk_size <= overlap:
        raise ValueError("chunk_size muss größer als overlap sein")
    text = strip_toc(text)
    starts = _section_starts(text)
    if not starts:
        return _chunk_plain(text, chunk_size, overlap)
    bounds = ([0] if starts[0] > 0 else []) + starts + [len(text)]
    sections = [(a, b) for a, b in zip(bounds, bounds[1:]) if text[a:b].strip()]

    chunks: list[str] = []
    cur: tuple[int, int] | None = None  # laufende Gruppe ganzer Abschnitte
    for a, b in sections:
        if cur and len(_encoding.encode(text[cur[0]:b].strip())) <= chunk_size:
            cur = (cur[0], b)
            continue
        if cur:
            chunks.append(text[cur[0]:cur[1]].strip())
            cur = None
        if len(_encoding.encode(text[a:b].strip())) <= chunk_size:
            cur = (a, b)
        else:
            chunks.extend(_split_long_section(text[a:b].strip(), chunk_size, overlap))
    if cur:
        chunks.append(text[cur[0]:cur[1]].strip())
    return chunks


MAX_IMAGES_PER_CHUNK = 3


def norm_anchor(text: str) -> str:
    """Vergleichsform für Bild-Anker: nur Buchstaben/Ziffern, klein - robust
    gegen Markdown-Zeichen, Zeilenumbrüche und Leerraum."""
    return re.sub(r"\W+", "", text.lower())


def assign_images(chunks: list[str], images: list[dict]) -> list[list[dict]]:
    """Ordnet jedem Chunk seine Bilder zu: ein Bild kommt in den ersten Chunk,
    der seinen Anker enthält (höchstens 3 je Chunk). Unbekannter Anker oder
    voller Chunk -> das Bild entfällt. Von der KI als Deko erkannte Bilder
    (relevant=False) belegen keinen Platz. Ergebnis ohne Anker:
    {kind, url|file, alt, page} plus alt_de/alt_en der KI-Prüfung."""
    normalized = [norm_anchor(c) for c in chunks]
    result: list[list[dict]] = [[] for _ in chunks]
    for image in images:
        anchor = norm_anchor(image.get("anchor") or "")
        if not anchor or image.get("relevant") is False:
            continue
        for i, chunk in enumerate(normalized):
            if anchor in chunk:
                if len(result[i]) >= MAX_IMAGES_PER_CHUNK:
                    break  # voller Chunk: Bild entfällt, wandert nicht weiter
                ref = {"kind": image["kind"], "alt": image.get("alt") or "", "page": image.get("page")}
                ref["url" if image["kind"] == "url" else "file"] = image.get("url" if image["kind"] == "url" else "file")
                ref.update({k: image[k] for k in ("alt_de", "alt_en") if image.get(k)})
                result[i].append(ref)
                break
    return result
