"""Idee dce2e57f: Bilder zu Websuche-Treffern (og:image) für den Testbereich
und ein Bild-Proxy dafür. Beides läuft nur für System-Admins.

Fremde Seiten sind unvertrauenswürdig: SSRF-Schutz und Weiterleitungs-Prüfung
kommen aus extraction._safe_urlopen, dazu harte Grenzen (Größe, Zeit, Typ).
Das Bild geht nie direkt zum Browser, sondern über den Proxy: Der Server holt
es, kodiert es mit Pillow neu (nur png/jpeg/webp/gif, kein SVG) und liefert es
mit eigenem Content-Type - so sieht die Zielseite weder IP noch Cookies der
Admin-Sitzung, und ein manipuliertes Bild kann nichts ausführen.
Idee 6293338a: og_images läuft auch im öffentlichen Chat (nur URLs aus der
Websuche, HTML geht nie an den Browser, das Bild lädt der Browser direkt).
ponytail: DNS-Rebinding-TOCTOU wie in extraction._assert_safe_url bleibt als
blinde SSRF (Antwort sieht nur das og:image-Ergebnis); echtes IP-Pinning wäre
ein eigener HTTP-Transport."""
import hashlib
import hmac
import io
import time
import urllib.request
from html.parser import HTMLParser
from urllib.parse import quote, urljoin

from PIL import Image

from app import auth, extraction
from app.source_images import is_safe_https

MAX_HTML_BYTES = 512 * 1024
MAX_IMAGE_BYTES = 3 * 1024 * 1024
MAX_PAGES = 3
MAX_PIXELS = 20_000_000
PAGE_TIMEOUT = 5.0
TOTAL_BUDGET = 12.0
MAX_URL_LEN = 2000
_ALLOWED_FORMATS = {"PNG", "JPEG", "WEBP", "GIF"}
_CHUNK = 8192

class _HttpsOnlyRedirectHandler(extraction._SafeRedirectHandler):
    """Weiterleitungen auf http werden gar nicht erst angefragt (blinde SSRF/Klartext)."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not newurl.lower().startswith("https://"):
            raise extraction.UnsafeUrlError(f"Weiterleitung nicht auf https: {newurl}")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_opener = urllib.request.build_opener(_HttpsOnlyRedirectHandler)


def _https_urlopen(req: urllib.request.Request, timeout: float):
    extraction._assert_safe_url(req.full_url)
    return _opener.open(req, timeout=timeout)


_open = _https_urlopen  # in Tests ersetzbar
_now = time.monotonic


class ImageError(Exception):
    """Bild nicht abrufbar oder nicht erlaubt (Proxy antwortet mit 4xx)."""


def _read_limited(resp, limit: int, deadline: float) -> bytes | None:
    """Liest höchstens `limit` Bytes; None bei Überschreitung oder Zeitablauf
    (ein Tröpfel-Server hebelt das Timeout je Lesevorgang sonst aus)."""
    data = b""
    while len(data) <= limit:
        if _now() > deadline:
            return None
        # read1: kehrt mit dem zurück, was da ist; read(n) würde bis n Bytes blockieren.
        chunk = resp.read1(min(_CHUNK, limit + 1 - len(data)))
        if not chunk:
            return data
        data += chunk
    return None


def _fetch(url: str, deadline: float) -> tuple[bytes | None, str, str]:
    """(Bytes, Content-Type, End-URL); Bytes None bei Grenzverletzung."""
    req = urllib.request.Request(url, headers=extraction._REQUEST_HEADERS)
    with _open(req, timeout=max(0.5, min(PAGE_TIMEOUT, deadline - _now()))) as resp:
        final_url = resp.geturl()
        ctype = (resp.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        if not is_safe_https(final_url):  # https -> http-Weiterleitung
            return None, ctype, final_url
        limit = MAX_HTML_BYTES if ctype == "text/html" else MAX_IMAGE_BYTES
        return _read_limited(resp, limit, deadline), ctype, final_url


class _OgParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.image = None

    def handle_starttag(self, tag, attrs):
        if tag == "meta" and self.image is None:
            a = dict(attrs)
            if (a.get("property") or a.get("name") or "").lower() == "og:image" and a.get("content"):
                self.image = a["content"].strip()


def og_image(url: str, budget: float = TOTAL_BUDGET) -> str | None:
    """https-Adresse des og:image einer Seite oder None (jede Abweichung)."""
    if not is_safe_https(url) or len(url) > MAX_URL_LEN:
        return None
    try:
        data, ctype, final_url = _fetch(url, _now() + budget)
        if data is None or ctype != "text/html":
            return None
        parser = _OgParser()
        parser.feed(data.decode("utf-8", errors="replace"))
        if not parser.image:
            return None
        image = urljoin(final_url, parser.image)
        return image if is_safe_https(image) and len(image) <= MAX_URL_LEN else None
    except Exception:
        return None


def og_images(urls: list[str], budget: float = TOTAL_BUDGET) -> dict[str, str]:
    """og:image für höchstens MAX_PAGES Seiten in einer gemeinsamen Frist."""
    deadline = _now() + budget
    out = {}
    for url in urls[:MAX_PAGES]:
        remaining = deadline - _now()
        if remaining <= 0:
            break
        image = og_image(url, remaining)
        if image:
            out[url] = image
    return out


def sign(url: str) -> str:
    # Eigene Signatur mit eigenem Präfix: ein Bild-Link ist nie ein Sitzungs-Token.
    return hmac.new(auth._get_secret().encode(), f"varianten-bild:{url}".encode(), hashlib.sha256).hexdigest()


def verify(url: str, sig: str) -> bool:
    return bool(sig) and sig.isascii() and hmac.compare_digest(sign(url), sig)


def proxy_path(image_url: str) -> str:
    return f"/api/varianten/bild?u={quote(image_url, safe='')}&s={sign(image_url)}"


def fetch_image(url: str) -> tuple[bytes, str]:
    """Holt und kodiert ein Bild neu; (Bytes, Content-Type) oder ImageError."""
    if not is_safe_https(url) or len(url) > MAX_URL_LEN:
        raise ImageError("url")
    try:
        data, ctype, _ = _fetch(url, _now() + TOTAL_BUDGET)
    except Exception as exc:
        raise ImageError("fetch") from exc
    if data is None or not ctype.startswith("image/") or ctype == "image/svg+xml":
        raise ImageError("type")
    try:
        with Image.open(io.BytesIO(data)) as img:
            fmt = img.format
            if fmt not in _ALLOWED_FORMATS:
                raise ImageError("format")
            if img.width * img.height > MAX_PIXELS:  # PIL warnt erst ab ~179 MP
                raise ImageError("pixels")
            img.load()  # DecompressionBombError bei Pixel-Bomben
            out = io.BytesIO()
            img.save(out, format=fmt)
    except ImageError:
        raise
    except Exception as exc:
        raise ImageError("decode") from exc
    return out.getvalue(), f"image/{fmt.lower()}"
