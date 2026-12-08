"""Idee dce2e57f (P2): og:image fremder Seiten und Bild-Proxy - ohne Netz."""
import io

import pytest
from PIL import Image

from app import auth, extraction, web_images


class FakeResp:
    def __init__(self, body=b"", content_type="text/html; charset=utf-8", url="https://example.org/a", step=None, clock=None):
        self._body, self.headers, self._url = body, {"Content-Type": content_type}, url
        self._pos, self._step, self._clock = 0, step, clock

    def read(self, n=-1):
        if self._clock is not None:
            self._clock[0] += 1.0  # jeder Lesevorgang kostet eine Sekunde (Tröpfel-Server)
        n = len(self._body) if n is None or n < 0 else n
        if self._step:
            n = min(n, self._step)
        chunk = self._body[self._pos : self._pos + n]
        self._pos += len(chunk)
        return chunk

    read1 = read

    def geturl(self):
        return self._url

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def _page(og):
    return f'<html><head><meta property="og:image" content="{og}"></head><body></body></html>'.encode()


def _png(size=(4, 4)):
    buf = io.BytesIO()
    Image.new("RGB", size, "red").save(buf, "PNG")
    return buf.getvalue()


@pytest.fixture
def opener(monkeypatch):
    calls = []

    def install(resp):
        def fake(req, timeout):
            calls.append((req.full_url, timeout))
            if isinstance(resp, Exception):
                raise resp
            if isinstance(resp, FakeResp):  # frische Kopie je Aufruf (Leseposition)
                return FakeResp(resp._body, resp.headers["Content-Type"], resp._url, resp._step, resp._clock)
            return resp
        monkeypatch.setattr(web_images, "_open", fake)
        return calls

    return install


def test_og_image_found_absolute_and_relative(opener):
    opener(FakeResp(_page("https://cdn.example.org/b.png")))
    assert web_images.og_image("https://example.org/a") == "https://cdn.example.org/b.png"
    opener(FakeResp(_page("/img/b.png"), url="https://example.org/dir/a"))
    assert web_images.og_image("https://example.org/dir/a") == "https://example.org/img/b.png"


def test_og_image_none_without_tag(opener):
    opener(FakeResp(b"<html><head><title>x</title></head></html>"))
    assert web_images.og_image("https://example.org/a") is None


def test_og_image_rejects_http_image(opener):
    opener(FakeResp(_page("http://cdn.example.org/b.png")))
    assert web_images.og_image("https://example.org/a") is None


def test_og_image_rejects_http_page_start(opener):
    calls = opener(FakeResp(_page("https://cdn.example.org/b.png")))
    assert web_images.og_image("http://example.org/a") is None
    assert calls == []


def test_og_image_rejects_https_to_http_redirect(opener):
    opener(FakeResp(_page("https://cdn.example.org/b.png"), url="http://example.org/a"))
    assert web_images.og_image("https://example.org/a") is None


def test_og_image_only_html(opener):
    opener(FakeResp(_page("https://cdn.example.org/b.png"), content_type="application/pdf"))
    assert web_images.og_image("https://example.org/a") is None


def test_og_image_ignores_html_beyond_512kb(opener):
    opener(FakeResp(b"<html><head>" + b" " * web_images.MAX_HTML_BYTES + _page("https://c.example.org/b.png")))
    assert web_images.og_image("https://example.org/a") is None


def test_og_image_private_ip_real_ssrf_check():
    # Echte Prüfung (extraction._assert_safe_url): kein Verbindungsaufbau nötig.
    assert web_images.og_image("https://127.0.0.1/a") is None
    assert web_images.og_image("https://10.0.0.5/a") is None


def test_og_image_hostname_resolving_to_private_ip(monkeypatch):
    monkeypatch.setattr(extraction, "_getaddrinfo", lambda *a, **k: [(2, 1, 6, "", ("192.168.1.9", 0))])
    assert web_images.og_image("https://intern.example.org/a") is None


def test_og_image_error_returns_none(opener):
    opener(TimeoutError("zu langsam"))
    assert web_images.og_image("https://example.org/a") is None


def test_og_image_total_deadline_stops_dripping_server(opener, monkeypatch):
    clock = [0.0]
    monkeypatch.setattr(web_images, "_now", lambda: clock[0])
    opener(FakeResp(b"x" * 100_000, step=1, clock=clock))
    assert web_images.og_image("https://example.org/a", budget=5.0) is None
    assert clock[0] <= 8  # brach nach wenigen Lesevorgängen ab


def test_og_images_limits_pages_and_respects_budget(opener, monkeypatch):
    calls = opener(FakeResp(_page("https://cdn.example.org/b.png")))
    urls = [f"https://example.org/{i}" for i in range(6)]
    out = web_images.og_images(urls)
    assert len(calls) == web_images.MAX_PAGES == 3
    assert out == {u: "https://cdn.example.org/b.png" for u in urls[:3]}


def test_og_images_budget_exhausted_skips_rest(opener, monkeypatch):
    clock = [0.0]
    monkeypatch.setattr(web_images, "_now", lambda: clock[0])

    class Slow(FakeResp):
        def read(self, n=-1):
            clock[0] += 10.0  # die erste Seite verbraucht die ganze Frist
            return super().read(n)

        read1 = read

    calls = []

    def fake(req, timeout):
        calls.append(req.full_url)
        return Slow(_page("https://cdn.example.org/b.png"))

    monkeypatch.setattr(web_images, "_open", fake)
    assert web_images.og_images(["https://example.org/1", "https://example.org/2"], budget=5.0) == {}
    assert calls == ["https://example.org/1"]


# --- Proxy ---

def test_signature_roundtrip_and_not_a_session_token():
    url = "https://cdn.example.org/b.png"
    sig = web_images.sign(url)
    assert web_images.verify(url, sig)
    assert not web_images.verify(url + "x", sig)
    assert not web_images.verify(url, "")
    assert auth.verify_session_token(sig) is None
    assert auth.verify_session_token(f"{url}.{sig}") is None


def test_proxy_path_contains_url_and_signature():
    path = web_images.proxy_path("https://cdn.example.org/b.png?x=1&y=2")
    assert path.startswith("/api/varianten/bild?u=") and "&s=" in path


def test_fetch_image_reencodes_and_sets_type(opener):
    opener(FakeResp(_png(), content_type="image/png", url="https://cdn.example.org/b.png"))
    data, ctype = web_images.fetch_image("https://cdn.example.org/b.png")
    assert ctype == "image/png" and data != b"" and Image.open(io.BytesIO(data)).size == (4, 4)


def test_fetch_image_type_from_content_not_header(opener):
    jpeg = io.BytesIO()
    Image.new("RGB", (3, 3), "blue").save(jpeg, "JPEG")
    opener(FakeResp(jpeg.getvalue(), content_type="image/png", url="https://cdn.example.org/b.png"))
    assert web_images.fetch_image("https://cdn.example.org/b.png")[1] == "image/jpeg"


@pytest.mark.parametrize(
    "body,ctype",
    [
        (b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>', "image/svg+xml"),
        (b"<html>kein Bild</html>", "text/html"),
        (b"<html>kein Bild</html>", "image/png"),  # falscher Typ, kein Bild
        (b"x" * (web_images.MAX_IMAGE_BYTES + 5), "image/png"),
    ],
)
def test_fetch_image_rejects_non_images(opener, body, ctype):
    opener(FakeResp(body, content_type=ctype, url="https://cdn.example.org/b.png"))
    with pytest.raises(web_images.ImageError):
        web_images.fetch_image("https://cdn.example.org/b.png")


def test_fetch_image_rejects_http_final_url_and_non_https_start(opener):
    opener(FakeResp(_png(), content_type="image/png", url="http://cdn.example.org/b.png"))
    with pytest.raises(web_images.ImageError):
        web_images.fetch_image("https://cdn.example.org/b.png")
    for bad in ("http://cdn.example.org/b.png", "/b.png", "https://127.0.0.1/b.png", "javascript:alert(1)"):
        with pytest.raises(web_images.ImageError):
            web_images.fetch_image(bad)


def test_fetch_image_network_error_becomes_image_error(opener):
    opener(TimeoutError("x"))
    with pytest.raises(web_images.ImageError):
        web_images.fetch_image("https://cdn.example.org/b.png")


# --- Fehler-Check-Befunde ---

def test_deadline_holds_on_real_socket_with_dripping_server():
    import http.client, socket, threading, time
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)

    def serve():
        c, _ = srv.accept()
        c.recv(4096)
        c.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: text/html\r\nContent-Length: 100000\r\n\r\n")
        try:
            for _ in range(40):
                c.sendall(b"x")
                time.sleep(0.2)
        except OSError:
            pass
        c.close()

    threading.Thread(target=serve, daemon=True).start()
    conn = http.client.HTTPConnection("127.0.0.1", srv.getsockname()[1], timeout=1.0)
    conn.request("GET", "/")
    resp = conn.getresponse()
    start = time.monotonic()
    assert web_images._read_limited(resp, 512 * 1024, time.monotonic() + 1.0) is None
    assert time.monotonic() - start < 3
    conn.close()
    srv.close()


def test_fetch_image_rejects_pixel_bomb(opener):
    buf = io.BytesIO()
    Image.new("1", (13000, 13000)).save(buf, "PNG")
    assert len(buf.getvalue()) < web_images.MAX_IMAGE_BYTES
    opener(FakeResp(buf.getvalue(), content_type="image/png", url="https://cdn.example.org/b.png"))
    with pytest.raises(web_images.ImageError):
        web_images.fetch_image("https://cdn.example.org/b.png")


def test_verify_with_non_ascii_signature_is_false_not_error():
    assert web_images.verify("https://cdn.example.org/b.png", "ä\u2603") is False


# --- Idee 6293338a (S2): Weiterleitung auf http wird nicht mehr verfolgt ---

def test_redirect_to_http_is_refused_before_any_request():
    import urllib.request

    handler = web_images._HttpsOnlyRedirectHandler()
    req = urllib.request.Request("https://example.org/a")
    with pytest.raises(extraction.UnsafeUrlError):
        handler.redirect_request(req, None, 302, "Found", {}, "http://example.org/b")


def test_redirect_to_public_https_is_followed(monkeypatch):
    import urllib.request

    monkeypatch.setattr(extraction, "_getaddrinfo", lambda *a, **k: [(2, 1, 6, "", ("93.184.216.34", 0))])
    handler = web_images._HttpsOnlyRedirectHandler()
    req = urllib.request.Request("https://example.org/a")
    new = handler.redirect_request(req, None, 302, "Found", {}, "https://example.org/b")
    assert new.full_url == "https://example.org/b"


def test_default_opener_uses_the_https_only_redirect_handler():
    assert any(isinstance(h, web_images._HttpsOnlyRedirectHandler) for h in web_images._opener.handlers)
    assert web_images._open is not extraction._safe_urlopen
