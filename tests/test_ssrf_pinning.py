"""Idee 3b23b0e1: DNS-Rebinding-Pinning. Nur gemockte DNS-/Verbindungs-Aufrufe,
nie echte Netzziele (tests/conftest.py sperrt extraction._connect)."""
import socket
import urllib.request
from unittest.mock import MagicMock

import pytest

from app import extraction


def _info(ip):
    family = socket.AF_INET6 if ":" in ip else socket.AF_INET
    return (family, socket.SOCK_STREAM, 6, "", (ip, 0))


def _dns(*ips):
    return lambda *a, **k: [_info(ip) for ip in ips]


@pytest.fixture
def connects(monkeypatch):
    """Zeichnet Verbindungsversuche auf; jeder scheitert (kein Socket nötig)."""
    calls = []

    def fake(address, *rest):
        calls.append(address)
        raise ConnectionRefusedError("test")

    monkeypatch.setattr(extraction, "_connect", fake)
    return calls


@pytest.mark.parametrize(
    "ip",
    [
        "::ffff:127.0.0.1",
        "::ffff:169.254.169.254",
        "64:ff9b::7f00:1",
        "2002:7f00:1::",
        "0.0.0.0",
        "100.64.0.1",
        "fe80::1%en0",
        "::1",
        "fec0::1",
        "10.0.0.1",
    ],
)
def test_is_unsafe_ip_rejects_internal_forms(ip):
    assert extraction._is_unsafe_ip(ip) is True


@pytest.mark.parametrize("ip", ["93.184.216.34", "2606:2800:220:1:248:1893:25c8:1946"])
def test_is_unsafe_ip_accepts_public(ip):
    assert extraction._is_unsafe_ip(ip) is False


def test_rebinding_between_check_and_connect_is_blocked(monkeypatch, connects):
    answers = iter(["93.184.216.34", "127.0.0.1"])
    monkeypatch.setattr(extraction, "_getaddrinfo", lambda *a, **k: [_info(next(answers))])
    req = urllib.request.Request("http://rebind.example/")
    with pytest.raises(extraction.UnsafeUrlError):
        extraction._safe_urlopen(req, timeout=5)
    assert connects == []


def test_precheck_public_but_connect_host_internal_is_blocked(monkeypatch, connects):
    # Vorprüfung (port=None) sieht öffentlich, die Verbindungsauflösung intern.
    def per_call(host, port, *a, **k):
        return [_info("93.184.216.34" if port is None else "10.0.0.7")]

    monkeypatch.setattr(extraction, "_getaddrinfo", per_call)
    with pytest.raises(extraction.UnsafeUrlError):
        extraction._safe_urlopen(urllib.request.Request("https://x.example/"), timeout=5)
    assert connects == []


def test_mixed_public_and_private_records_abort_without_connecting(monkeypatch, connects):
    monkeypatch.setattr(extraction, "_getaddrinfo", _dns("93.184.216.34", "192.168.0.5"))
    with pytest.raises(extraction.UnsafeUrlError):
        extraction._safe_urlopen(urllib.request.Request("http://mixed.example/"), timeout=5)
    assert connects == []


def test_second_public_ip_is_used_when_first_refuses(monkeypatch, connects):
    monkeypatch.setattr(extraction, "_getaddrinfo", _dns("93.184.216.34", "93.184.216.35"))
    with pytest.raises(ConnectionRefusedError):
        extraction._pinned_create_connection(("multi.example", 80), 5)
    assert connects == [("93.184.216.34", 80), ("93.184.216.35", 80)]


def test_second_public_ip_succeeds(monkeypatch):
    sock = object()

    def fake(address, *rest):
        if address[0] == "93.184.216.34":
            raise OSError("refused")
        return sock

    monkeypatch.setattr(extraction, "_connect", fake)
    monkeypatch.setattr(extraction, "_getaddrinfo", _dns("93.184.216.34", "93.184.216.35"))
    assert extraction._pinned_create_connection(("multi.example", 80), 5) is sock


@pytest.mark.parametrize("ip", ["::1", "fe80::1%en0"])
def test_ipv6_internal_is_rejected(monkeypatch, connects, ip):
    monkeypatch.setattr(extraction, "_getaddrinfo", _dns(ip))
    with pytest.raises(extraction.UnsafeUrlError):
        extraction._pinned_create_connection(("v6.example", 80), 5)
    assert connects == []


def test_public_ipv6_connects_as_ip_and_port(monkeypatch, connects):
    monkeypatch.setattr(extraction, "_getaddrinfo", _dns("2606:2800:220:1:248:1893:25c8:1946"))
    with pytest.raises(ConnectionRefusedError):
        extraction._pinned_create_connection(("v6.example", 8443), 5)
    assert connects == [("2606:2800:220:1:248:1893:25c8:1946", 8443)]


def test_empty_address_list_raises_oserror(monkeypatch, connects):
    monkeypatch.setattr(extraction, "_getaddrinfo", lambda *a, **k: [])
    with pytest.raises(OSError, match="empty list"):
        extraction._pinned_create_connection(("leer.example", 80), 5)
    assert connects == []


def test_unresolvable_host_becomes_unsafe_url_error(monkeypatch, connects):
    def boom(*a, **k):
        raise socket.gaierror("nope")

    monkeypatch.setattr(extraction, "_getaddrinfo", boom)
    with pytest.raises(extraction.UnsafeUrlError) as exc:
        extraction._pinned_create_connection(("weg.example", 80), 5)
    assert isinstance(exc.value.__cause__, socket.gaierror)


@pytest.mark.parametrize("var", ["HTTP_PROXY", "http_proxy", "HTTPS_PROXY", "https_proxy"])
def test_environment_proxy_is_ignored(monkeypatch, connects, var):
    monkeypatch.setenv(var, "http://127.0.0.1:3128")
    monkeypatch.setattr(extraction, "_getaddrinfo", _dns("93.184.216.34"))
    opener = extraction.build_safe_opener()  # nach setenv gebaut
    for url in ("http://proxy.example/", "https://proxy.example/"):
        with pytest.raises(Exception):
            opener.open(urllib.request.Request(url), timeout=5)
    assert connects == [("93.184.216.34", 80), ("93.184.216.34", 443)]


def test_all_records_are_checked_not_only_the_first(monkeypatch, connects):
    monkeypatch.setattr(extraction, "_getaddrinfo", _dns("93.184.216.34", "10.0.0.5"))
    with pytest.raises(extraction.UnsafeUrlError):
        extraction._pinned_create_connection(("mixed.example", 80), 5)
    assert connects == []


def test_web_images_opener_is_pinned():
    from app import web_images

    kinds = {type(h) for h in web_images._opener.handlers}
    assert extraction._SafeHTTPHandler in kinds
    assert extraction._SafeHTTPSHandler in kinds


def test_build_safe_opener_passes_ssl_context():
    ctx = object()
    opener = extraction.build_safe_opener(context=ctx)
    handler = next(h for h in opener.handlers if isinstance(h, extraction._SafeHTTPSHandler))
    assert handler._context is ctx


def test_https_connection_uses_hostname_for_sni_not_ip(monkeypatch):
    monkeypatch.setattr(extraction, "_connect", lambda *a, **k: MagicMock())
    monkeypatch.setattr(extraction, "_getaddrinfo", _dns("93.184.216.34"))
    context = MagicMock()
    conn = extraction._PinnedHTTPSConnection("sni.example", 443, context=context)
    conn.connect()
    assert context.wrap_socket.call_args.kwargs["server_hostname"] == "sni.example"


def test_build_safe_opener_pins_http_and_https_and_ignores_proxy():
    opener = extraction.build_safe_opener()
    kinds = {type(h) for h in opener.handlers}
    assert extraction._SafeHTTPHandler in kinds
    assert extraction._SafeHTTPSHandler in kinds
    assert urllib.request.HTTPHandler not in kinds
    assert urllib.request.HTTPSHandler not in kinds
    assert not any(isinstance(h, urllib.request.ProxyHandler) and h.proxies for h in opener.handlers)
