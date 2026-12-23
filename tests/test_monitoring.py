import io
import socket
import ssl
import urllib.error
import urllib.request
import urllib.response
from http.client import HTTPMessage
from unittest.mock import MagicMock, patch

import pytest

from app import extraction
from app.monitoring import check_url


# SSRF-Schutz löst Hostnamen per DNS auf: in Tests nie echtes Netz.
def _fake_dns(ip):
    def fake(host, *args, **kwargs):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, 0))]

    return fake


@pytest.fixture(autouse=True)
def _mock_dns_resolution(monkeypatch):
    monkeypatch.setattr(extraction, "_getaddrinfo", _fake_dns("93.184.216.34"))


def _cm_response(status):
    resp = MagicMock()
    resp.status = status
    resp.__enter__.return_value = resp
    return resp


def test_check_url_reachable():
    with patch("app.monitoring._open", return_value=_cm_response(200)):
        assert check_url("https://example.org") == {
            "reachable": True,
            "status_code": 200,
            "reason_code": None,
        }


def test_check_url_unreachable_status():
    with patch("app.monitoring._open", return_value=_cm_response(500)):
        assert check_url("https://example.org") == {
            "reachable": False,
            "status_code": 500,
            "reason_code": "http_error",
        }


def test_check_url_falls_back_to_get_when_head_not_allowed():
    error = urllib.error.HTTPError(
        url="https://example.org", code=405, msg="Method Not Allowed", hdrs=None, fp=None
    )
    with patch(
        "app.monitoring._open", side_effect=[error, _cm_response(200)]
    ):
        assert check_url("https://example.org") == {
            "reachable": True,
            "status_code": 200,
            "reason_code": None,
        }


def test_check_url_reports_http_error_status_for_non_405():
    error = urllib.error.HTTPError(
        url="https://example.org", code=404, msg="Not Found", hdrs=None, fp=None
    )
    with patch("app.monitoring._open", side_effect=error):
        assert check_url("https://example.org") == {
            "reachable": False,
            "status_code": 404,
            "reason_code": "http_error",
        }


def test_check_url_treats_403_as_reachable():
    # Manche Seiten (z. B. academia.edu) blockieren automatisierte HEAD-Anfragen
    # pauschal mit 403, obwohl die Seite im Browser normal erreichbar ist.
    error = urllib.error.HTTPError(
        url="https://example.org", code=403, msg="Forbidden", hdrs=None, fp=None
    )
    with patch("app.monitoring._open", side_effect=error):
        assert check_url("https://example.org") == {
            "reachable": True,
            "status_code": 403,
            "reason_code": None,
        }


def test_check_url_treats_403_as_reachable_after_405_fallback():
    error_405 = urllib.error.HTTPError(
        url="https://example.org", code=405, msg="Method Not Allowed", hdrs=None, fp=None
    )
    error_403 = urllib.error.HTTPError(
        url="https://example.org", code=403, msg="Forbidden", hdrs=None, fp=None
    )
    with patch(
        "app.monitoring._open", side_effect=[error_405, error_403]
    ):
        assert check_url("https://example.org") == {
            "reachable": True,
            "status_code": 403,
            "reason_code": None,
        }


def test_check_url_treats_429_as_reachable():
    # LinkedIn (hinter Cloudflare) blockiert automatisierte Anfragen mit 429 +
    # Bot-Challenge-Seite, obwohl der Artikel selbst existiert und im Browser
    # normal erreichbar ist.
    error = urllib.error.HTTPError(
        url="https://example.org", code=429, msg="Too Many Requests", hdrs=None, fp=None
    )
    with patch("app.monitoring._open", side_effect=error):
        assert check_url("https://example.org") == {
            "reachable": True,
            "status_code": 429,
            "reason_code": None,
        }


def test_check_url_handles_network_errors():
    with patch("app.monitoring._open", side_effect=RuntimeError("boom")):
        assert check_url("https://example.org") == {
            "reachable": False,
            "status_code": None,
            "reason_code": "unknown_error",
        }


# Backlog #163: konkreter Fehlergrund statt nur "nicht erreichbar" -
# urllib wickelt Verbindungsfehler in URLError.reason ein, siehe
# app/monitoring.py:_classify_url_error.
def test_check_url_reports_timeout_reason_code():
    with patch(
        "app.monitoring._open", side_effect=socket.timeout("timed out")
    ):
        assert check_url("https://example.org") == {
            "reachable": False,
            "status_code": None,
            "reason_code": "timeout",
        }


def test_check_url_reports_timeout_reason_code_when_wrapped_in_url_error():
    error = urllib.error.URLError(socket.timeout("timed out"))
    with patch("app.monitoring._open", side_effect=error):
        assert check_url("https://example.org") == {
            "reachable": False,
            "status_code": None,
            "reason_code": "timeout",
        }


def test_check_url_reports_dns_error_reason_code():
    error = urllib.error.URLError(socket.gaierror("Name or service not known"))
    with patch("app.monitoring._open", side_effect=error):
        assert check_url("https://example.org") == {
            "reachable": False,
            "status_code": None,
            "reason_code": "dns_error",
        }


def test_check_url_reports_ssl_error_reason_code():
    error = urllib.error.URLError(ssl.SSLError("certificate verify failed"))
    with patch("app.monitoring._open", side_effect=error):
        assert check_url("https://example.org") == {
            "reachable": False,
            "status_code": None,
            "reason_code": "ssl_error",
        }


def _incomplete_chain_error():
    err = ssl.SSLCertVerificationError(
        "certificate verify failed: unable to get local issuer certificate"
    )
    err.verify_code = 20
    err.verify_message = "unable to get local issuer certificate"
    return urllib.error.URLError(err)


def test_check_url_treats_incomplete_certificate_chain_as_reachable():
    # Vorfall (2026-08-03): der Server schickt sein Zertifikat, aber nicht
    # das dazugehoerige Zwischenzertifikat mit - ein Browser laedt das
    # fehlende Zertifikat automatisch selbst nach und zeigt die Seite ganz
    # normal an. Der zweite Versuch ohne Kettenpruefung soll das nachbilden.
    with patch(
        "app.monitoring._open",
        side_effect=[_incomplete_chain_error(), _cm_response(200)],
    ):
        assert check_url("https://example.org") == {
            "reachable": True,
            "status_code": 200,
            "reason_code": None,
        }


def test_check_url_still_reports_other_cert_errors_as_broken():
    # Abgrenzung: ein ECHTER Zertifikatsfehler (hier simuliert per
    # anderem verify_code, z.B. abgelaufenes Zertifikat) darf NICHT den
    # Kettenpruefung-Fallback ausloesen - Browser wuerden hierfuer
    # ebenfalls eine Warnung zeigen.
    err = ssl.SSLCertVerificationError("certificate has expired")
    err.verify_code = 10  # X509_V_ERR_CERT_HAS_EXPIRED
    with patch(
        "app.monitoring._open", side_effect=urllib.error.URLError(err)
    ):
        assert check_url("https://example.org") == {
            "reachable": False,
            "status_code": None,
            "reason_code": "ssl_error",
        }


def test_check_url_falls_back_to_ssl_error_when_relaxed_retry_also_fails():
    with patch(
        "app.monitoring._open",
        side_effect=[_incomplete_chain_error(), socket.timeout("timed out")],
    ):
        assert check_url("https://example.org") == {
            "reachable": False,
            "status_code": None,
            "reason_code": "timeout",
        }


def test_check_url_reports_connection_error_reason_code():
    error = urllib.error.URLError(ConnectionRefusedError("Connection refused"))
    with patch("app.monitoring._open", side_effect=error):
        assert check_url("https://example.org") == {
            "reachable": False,
            "status_code": None,
            "reason_code": "connection_error",
        }


def test_check_url_reports_unknown_error_reason_code_for_unclassified_url_error():
    error = urllib.error.URLError("something else entirely")
    with patch("app.monitoring._open", side_effect=error):
        assert check_url("https://example.org") == {
            "reachable": False,
            "status_code": None,
            "reason_code": "unknown_error",
        }


def test_check_url_reports_reason_code_for_url_error_after_405_fallback():
    error_405 = urllib.error.HTTPError(
        url="https://example.org", code=405, msg="Method Not Allowed", hdrs=None, fp=None
    )
    error_dns = urllib.error.URLError(socket.gaierror("Name or service not known"))
    with patch(
        "app.monitoring._open", side_effect=[error_405, error_dns]
    ):
        assert check_url("https://example.org") == {
            "reachable": False,
            "status_code": None,
            "reason_code": "dns_error",
        }


@pytest.mark.parametrize(
    "url", ["http://169.254.169.254/latest/meta-data", "file:///etc/passwd"]
)
def test_check_url_rejects_internal_targets_without_network(url, monkeypatch):
    monkeypatch.setattr(extraction, "_getaddrinfo", _fake_dns(
        "169.254.169.254" if url.startswith("http") else "93.184.216.34"))
    with patch.object(urllib.request.OpenerDirector, "open") as opened:
        result = check_url(url)
    assert result["reachable"] is False
    assert result["reason_code"] == "unknown_error"
    opened.assert_not_called()


@pytest.mark.parametrize("ip", ["10.0.0.1", "100.64.0.1"])
def test_check_url_rejects_hostname_resolving_to_internal_ip(ip, monkeypatch):
    monkeypatch.setattr(extraction, "_getaddrinfo", _fake_dns(ip))
    with patch.object(urllib.request.OpenerDirector, "open") as opened:
        result = check_url("https://intern.example/")
    assert result["reachable"] is False
    opened.assert_not_called()


def test_check_url_reports_dns_error_for_unresolvable_host(monkeypatch):
    def boom(host, *args, **kwargs):
        raise socket.gaierror("nicht auflösbar")

    monkeypatch.setattr(extraction, "_getaddrinfo", boom)
    assert check_url("https://nirgendwo.invalid/") == {
        "reachable": False,
        "status_code": None,
        "reason_code": "dns_error",
    }


def test_check_url_rejects_redirect_to_loopback(monkeypatch):
    def fake_dns(host, *args, **kwargs):
        ip = "127.0.0.1" if host == "127.0.0.1" else "93.184.216.34"
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, 0))]

    monkeypatch.setattr(extraction, "_getaddrinfo", fake_dns)
    calls = []

    def fake_https_open(self, req):
        calls.append(req.full_url)
        headers = HTTPMessage()
        headers["Location"] = "http://127.0.0.1/admin"
        resp = urllib.response.addinfourl(io.BytesIO(), headers, req.full_url, 302)
        resp.msg = "Found"
        return resp

    with patch.object(extraction._SafeHTTPSHandler, "https_open", fake_https_open):
        result = check_url("https://oeffentlich.example/")
    assert result["reachable"] is False
    assert result["reason_code"] == "unknown_error"
    assert calls == ["https://oeffentlich.example/"]
