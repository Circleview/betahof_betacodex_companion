import gzip
import io
import urllib.error

import pytest
import trafilatura.downloads
import trafilatura.sitemaps

from app import embeddings, extraction, vectorstore, web_allowlist, web_candidates, web_crawler, web_index

# POSITIVE_SELECTION_MAX_DISCOVERED ist 2 - Sitemap-Fixtures unten mit mehr
# als 2 URLs testen bewusst den normalen ("negativ") Indizierungspfad, mit
# hoechstens 2 URLs den neuen Positivselektions-Pfad (siehe eigene Tests
# weiter unten).
@pytest.fixture(autouse=True)
def _public_dns(monkeypatch):
    # _sitemap_urls prüft die URL vorab (Idee 3b23b0e1): nie echtes DNS.
    monkeypatch.setattr(extraction, "_getaddrinfo", lambda *a, **k: [(2, 1, 6, "", ("93.184.216.34", 0))])


@pytest.mark.parametrize("ip", ["127.0.0.1", "169.254.169.254", "10.0.0.5"])
def test_sitemap_urls_skips_internal_hosts_without_fetching(monkeypatch, ip):
    monkeypatch.setattr(extraction, "_getaddrinfo", lambda *a, **k: [(2, 1, 6, "", (ip, 0))])
    fetched = []
    monkeypatch.setattr(trafilatura.sitemaps, "sitemap_search", lambda url, **kw: fetched.append(url) or ["x"])
    assert web_crawler._sitemap_urls("https://intern.example.org") == []
    assert fetched == []


class _FakeResponse(io.BytesIO):
    status = 200


def _fake_web(monkeypatch, pages):
    """Netz-Attrappe unter dem echten SSRF-Schutz: `pages` je URL Bytes oder
    Exception. Liefert die Liste der wirklich geöffneten URLs."""
    opened = []

    def resolve(host, *args, **kwargs):
        ip = host if host[0].isdigit() else "93.184.216.34"
        return [(2, 1, 6, "", (ip, 0))]

    def fake_open(req, timeout=None):
        opened.append(req.full_url)
        page = pages.get(req.full_url, urllib.error.URLError("nicht da"))
        if isinstance(page, Exception):
            raise page
        return _FakeResponse(page)

    def no_own_network(*args, **kwargs):
        raise AssertionError("trafilatura darf nicht selbst ins Netz")

    monkeypatch.setattr(extraction, "_getaddrinfo", resolve)
    monkeypatch.setattr(extraction._safe_opener, "open", fake_open)
    monkeypatch.setattr(trafilatura.downloads, "fetch_response", no_own_network)
    monkeypatch.setattr(trafilatura.downloads, "_urllib3_is_live_page", no_own_network)
    monkeypatch.setattr(trafilatura.sitemaps, "sleep", lambda s: None)
    return opened


_SITEMAP = (
    b'<?xml version="1.0"?><urlset><url><loc>https://beispiel.org/a</loc></url>'
    b"<url><loc>https://beispiel.org/b</loc></url></urlset>"
)


@pytest.mark.parametrize("body", [_SITEMAP, gzip.compress(_SITEMAP)], ids=["xml", "gzip"])
def test_sitemap_is_fetched_through_ssrf_guard(monkeypatch, body):
    opened = _fake_web(
        monkeypatch, {"https://beispiel.org": b"", "https://beispiel.org/post-sitemap.xml": body}
    )
    urls = web_crawler._sitemap_urls("https://beispiel.org/post-sitemap.xml")
    assert sorted(urls) == ["https://beispiel.org/a", "https://beispiel.org/b"]
    assert "https://beispiel.org/post-sitemap.xml" in opened


def test_robots_txt_cannot_point_sitemap_fetch_to_internal_address(monkeypatch):
    opened = _fake_web(
        monkeypatch,
        {
            "https://beispiel.org": b"",
            "https://beispiel.org/robots.txt": (
                b"Sitemap: http://169.254.169.254/sitemap.xml\nSitemap: https://beispiel.org/s.xml\n"
            ),
            "https://beispiel.org/s.xml": _SITEMAP,
        },
    )
    urls = web_crawler._sitemap_urls("https://beispiel.org")
    assert sorted(urls) == ["https://beispiel.org/a", "https://beispiel.org/b"]
    assert not [u for u in opened if "169.254" in u]


def test_sitemap_path_with_umlaut_is_encoded(monkeypatch):
    # urllib verschickt nur ASCII-Pfade; bereits kodierte Zeichen bleiben.
    opened = _fake_web(
        monkeypatch,
        {
            "https://beispiel.org": b"",
            "https://beispiel.org/robots.txt": "Sitemap: https://beispiel.org/über%20uns.xml?a=1&b=ü".encode(),
            "https://beispiel.org/%C3%BCber%20uns.xml?a=1&b=%C3%BC": _SITEMAP,
        },
    )
    urls = web_crawler._sitemap_urls("https://beispiel.org")
    assert sorted(urls) == ["https://beispiel.org/a", "https://beispiel.org/b"]
    assert all(u.isascii() for u in opened)


def test_unreachable_site_stops_before_sitemap_guesses(monkeypatch):
    opened = _fake_web(monkeypatch, {})
    assert web_crawler._sitemap_urls("https://beispiel.org") == []
    assert opened == ["https://beispiel.org"]


def test_sitemap_gzip_bomb_is_rejected(monkeypatch):
    monkeypatch.setattr(extraction, "_MAX_HTML_BYTES", 10_000)
    bomb = gzip.compress(_SITEMAP + b" " * 1_000_000)
    assert len(bomb) < 10_000
    _fake_web(monkeypatch, {"https://beispiel.org": b"", "https://beispiel.org/s.xml.gz": bomb})
    assert web_crawler._sitemap_urls("https://beispiel.org/s.xml.gz") == []


MANY_URLS = [f"https://beispiel.org/{i}" for i in range(5)]


def test_index_entry_indexes_each_discovered_url(tmp_path, monkeypatch):
    monkeypatch.setattr(vectorstore, "DB_PATH", tmp_path / "chroma")
    # Fix (2026-08-25, siehe app/vectorstore.py:_get_client()): _client wird
    # seit dem Client-Wiederverwendungs-Fix nicht mehr automatisch mit
    # DB_PATH neu erzeugt - ohne diesen Reset würde _get_web_collection()
    # einen ggf. schon von einem anderen Test geöffneten (und auf dessen
    # tmp_path zeigenden) Client wiederverwenden, statt den hier gesetzten
    # DB_PATH zu berücksichtigen.
    monkeypatch.setattr(vectorstore, "_client", None)
    monkeypatch.setattr(vectorstore, "_web_collection", None)
    monkeypatch.setattr(web_index, "WEB_INDEX_FILE", tmp_path / "web_index.json")

    monkeypatch.setattr(
        trafilatura.sitemaps,
        "sitemap_search",
        lambda url, **kw: ["https://beispiel.org/a", "https://beispiel.org/b", "https://beispiel.org/c"],
    )
    pages = {
        "https://beispiel.org/a": {"title": "Seite A", "text": "Inhalt A zur Organisation."},
        "https://beispiel.org/b": {"title": "Seite B", "text": "Inhalt B zur Führung."},
        "https://beispiel.org/c": {"title": "Seite C", "text": "Inhalt C zur Struktur."},
    }
    monkeypatch.setattr(extraction, "extract_from_url", lambda url: pages[url])
    monkeypatch.setattr(embeddings, "embed_passages", lambda texts: [[1.0, 0.0] for _ in texts])

    count = web_crawler.index_entry("entry-1", "https://beispiel.org", max_pages=10)

    assert count == 3
    indexed_pages = web_index.pages_for_entry("entry-1")
    assert {p["url"] for p in indexed_pages.values()} == set(pages)
    assert {p["title"] for p in indexed_pages.values()} == {"Seite A", "Seite B", "Seite C"}


def test_index_entry_stores_extracted_date_per_page(tmp_path, monkeypatch):
    monkeypatch.setattr(vectorstore, "DB_PATH", tmp_path / "chroma")
    # Fix (2026-08-25, siehe app/vectorstore.py:_get_client()): _client wird
    # seit dem Client-Wiederverwendungs-Fix nicht mehr automatisch mit
    # DB_PATH neu erzeugt - ohne diesen Reset würde _get_web_collection()
    # einen ggf. schon von einem anderen Test geöffneten (und auf dessen
    # tmp_path zeigenden) Client wiederverwenden, statt den hier gesetzten
    # DB_PATH zu berücksichtigen.
    monkeypatch.setattr(vectorstore, "_client", None)
    monkeypatch.setattr(vectorstore, "_web_collection", None)
    monkeypatch.setattr(web_index, "WEB_INDEX_FILE", tmp_path / "web_index.json")

    monkeypatch.setattr(trafilatura.sitemaps, "sitemap_search", lambda url, **kw: MANY_URLS)
    monkeypatch.setattr(
        extraction,
        "extract_from_url",
        lambda url: {"title": "Seite A", "date": "2026-03-01", "text": "Inhalt A."},
    )
    monkeypatch.setattr(embeddings, "embed_passages", lambda texts: [[1.0, 0.0] for _ in texts])

    web_crawler.index_entry("entry-1", "https://beispiel.org", max_pages=1)

    page = list(web_index.pages_for_entry("entry-1").values())[0]
    assert page["date"] == "2026-03-01"


def test_index_entry_stores_extracted_authors_in_chunk_metadata(tmp_path, monkeypatch):
    # Nutzerfeedback (real reproduziert für flipping-points.org/Jan Krims):
    # trafilatura extrahiert Autor:innen bereits zuverlässig (siehe
    # extraction.extract_from_url), sie wurden beim Indizieren aber
    # verworfen - app/main.py:ask() zeigte Web-Fallback-Zitate dem
    # Sprachmodell deshalb immer als "Autor: unbekannt", selbst wenn die
    # Seite eindeutig einer Person zuzuordnen war. Das Modell verweigerte
    # dadurch berechtigt eine Antwort auf ausdrücklich autor:innen-bezogene
    # Fragen ("...nach Jan Krims?").
    monkeypatch.setattr(vectorstore, "DB_PATH", tmp_path / "chroma")
    # Fix (2026-08-25, siehe app/vectorstore.py:_get_client()): _client wird
    # seit dem Client-Wiederverwendungs-Fix nicht mehr automatisch mit
    # DB_PATH neu erzeugt - ohne diesen Reset würde _get_web_collection()
    # einen ggf. schon von einem anderen Test geöffneten (und auf dessen
    # tmp_path zeigenden) Client wiederverwenden, statt den hier gesetzten
    # DB_PATH zu berücksichtigen.
    monkeypatch.setattr(vectorstore, "_client", None)
    monkeypatch.setattr(vectorstore, "_web_collection", None)
    monkeypatch.setattr(web_index, "WEB_INDEX_FILE", tmp_path / "web_index.json")

    monkeypatch.setattr(trafilatura.sitemaps, "sitemap_search", lambda url, **kw: MANY_URLS)
    monkeypatch.setattr(
        extraction,
        "extract_from_url",
        lambda url: {"title": "Seite A", "authors": ["Jan Krims"], "text": "Inhalt A."},
    )
    monkeypatch.setattr(embeddings, "embed_passages", lambda texts: [[1.0, 0.0] for _ in texts])

    web_crawler.index_entry("entry-1", "https://beispiel.org", max_pages=1)

    collection = vectorstore._get_web_collection()
    res = collection.get(where={"allowlist_entry_id": "entry-1"})
    assert res["metadatas"][0]["authors"] == ["Jan Krims"]


def test_index_entry_omits_authors_key_when_none_extracted(tmp_path, monkeypatch):
    # ChromaDB-Metadata-Listen dürfen nicht leer sein (siehe
    # app/main.py:_store_chunks) - der Schlüssel muss bei keinem erkannten
    # Autor ganz weggelassen werden statt "authors": [].
    monkeypatch.setattr(vectorstore, "DB_PATH", tmp_path / "chroma")
    # Fix (2026-08-25, siehe app/vectorstore.py:_get_client()): _client wird
    # seit dem Client-Wiederverwendungs-Fix nicht mehr automatisch mit
    # DB_PATH neu erzeugt - ohne diesen Reset würde _get_web_collection()
    # einen ggf. schon von einem anderen Test geöffneten (und auf dessen
    # tmp_path zeigenden) Client wiederverwenden, statt den hier gesetzten
    # DB_PATH zu berücksichtigen.
    monkeypatch.setattr(vectorstore, "_client", None)
    monkeypatch.setattr(vectorstore, "_web_collection", None)
    monkeypatch.setattr(web_index, "WEB_INDEX_FILE", tmp_path / "web_index.json")

    monkeypatch.setattr(trafilatura.sitemaps, "sitemap_search", lambda url, **kw: MANY_URLS)
    monkeypatch.setattr(
        extraction, "extract_from_url", lambda url: {"title": "Seite A", "text": "Inhalt A."}
    )
    monkeypatch.setattr(embeddings, "embed_passages", lambda texts: [[1.0, 0.0] for _ in texts])

    web_crawler.index_entry("entry-1", "https://beispiel.org", max_pages=1)

    collection = vectorstore._get_web_collection()
    res = collection.get(where={"allowlist_entry_id": "entry-1"})
    assert "authors" not in res["metadatas"][0]


def test_index_entry_skips_already_indexed_urls(tmp_path, monkeypatch):
    monkeypatch.setattr(vectorstore, "DB_PATH", tmp_path / "chroma")
    # Fix (2026-08-25, siehe app/vectorstore.py:_get_client()): _client wird
    # seit dem Client-Wiederverwendungs-Fix nicht mehr automatisch mit
    # DB_PATH neu erzeugt - ohne diesen Reset würde _get_web_collection()
    # einen ggf. schon von einem anderen Test geöffneten (und auf dessen
    # tmp_path zeigenden) Client wiederverwenden, statt den hier gesetzten
    # DB_PATH zu berücksichtigen.
    monkeypatch.setattr(vectorstore, "_client", None)
    monkeypatch.setattr(vectorstore, "_web_collection", None)
    monkeypatch.setattr(web_index, "WEB_INDEX_FILE", tmp_path / "web_index.json")
    web_index.upsert_page(
        "existing-page",
        allowlist_entry_id="entry-1",
        url="https://beispiel.org/0",
        title="Seite A",
        indexed_at="2026-01-01T00:00:00+00:00",
        chunk_count=1,
    )

    monkeypatch.setattr(trafilatura.sitemaps, "sitemap_search", lambda url, **kw: MANY_URLS)
    extract_calls = []
    monkeypatch.setattr(
        extraction,
        "extract_from_url",
        lambda url: extract_calls.append(url) or {"title": "Seite", "text": "Inhalt."},
    )
    monkeypatch.setattr(embeddings, "embed_passages", lambda texts: [[1.0, 0.0] for _ in texts])

    count = web_crawler.index_entry("entry-1", "https://beispiel.org", max_pages=1)

    assert count == 0
    assert extract_calls == []


def test_index_entry_respects_max_pages(tmp_path, monkeypatch):
    monkeypatch.setattr(vectorstore, "DB_PATH", tmp_path / "chroma")
    # Fix (2026-08-25, siehe app/vectorstore.py:_get_client()): _client wird
    # seit dem Client-Wiederverwendungs-Fix nicht mehr automatisch mit
    # DB_PATH neu erzeugt - ohne diesen Reset würde _get_web_collection()
    # einen ggf. schon von einem anderen Test geöffneten (und auf dessen
    # tmp_path zeigenden) Client wiederverwenden, statt den hier gesetzten
    # DB_PATH zu berücksichtigen.
    monkeypatch.setattr(vectorstore, "_client", None)
    monkeypatch.setattr(vectorstore, "_web_collection", None)
    monkeypatch.setattr(web_index, "WEB_INDEX_FILE", tmp_path / "web_index.json")

    monkeypatch.setattr(trafilatura.sitemaps, "sitemap_search", lambda url, **kw: MANY_URLS)
    monkeypatch.setattr(
        extraction, "extract_from_url", lambda url: {"title": url, "text": "Inhalt zum Thema."}
    )
    monkeypatch.setattr(embeddings, "embed_passages", lambda texts: [[1.0, 0.0] for _ in texts])

    count = web_crawler.index_entry("entry-1", "https://beispiel.org", max_pages=2)

    assert count == 2


def test_index_entry_skips_urls_with_empty_extracted_text(tmp_path, monkeypatch):
    monkeypatch.setattr(vectorstore, "DB_PATH", tmp_path / "chroma")
    # Fix (2026-08-25, siehe app/vectorstore.py:_get_client()): _client wird
    # seit dem Client-Wiederverwendungs-Fix nicht mehr automatisch mit
    # DB_PATH neu erzeugt - ohne diesen Reset würde _get_web_collection()
    # einen ggf. schon von einem anderen Test geöffneten (und auf dessen
    # tmp_path zeigenden) Client wiederverwenden, statt den hier gesetzten
    # DB_PATH zu berücksichtigen.
    monkeypatch.setattr(vectorstore, "_client", None)
    monkeypatch.setattr(vectorstore, "_web_collection", None)
    monkeypatch.setattr(web_index, "WEB_INDEX_FILE", tmp_path / "web_index.json")

    monkeypatch.setattr(trafilatura.sitemaps, "sitemap_search", lambda url, **kw: MANY_URLS)
    monkeypatch.setattr(extraction, "extract_from_url", lambda url: {"title": "Leer", "text": ""})

    count = web_crawler.index_entry("entry-1", "https://beispiel.org", max_pages=10)

    assert count == 0
    assert web_index.pages_for_entry("entry-1") == {}


def test_index_entry_skips_urls_with_lorem_ipsum_placeholder_text(tmp_path, monkeypatch):
    # Nutzerfeedback (real reproduziert für sichtart.at): mitgelieferte
    # WordPress-Theme-Demo-Beiträge bestehen aus reinem Lorem-Ipsum-Text,
    # sind aber URL-technisch nicht von echten Artikeln unterscheidbar -
    # landeten deshalb trotz funktionierendem post-sitemap.xml-Fix
    # weiterhin unter den indizierten Seiten ("selbst wenn es mathematisch
    # korrekt ist, ergibt das aus Nutzersicht keinen Sinn").
    monkeypatch.setattr(vectorstore, "DB_PATH", tmp_path / "chroma")
    # Fix (2026-08-25, siehe app/vectorstore.py:_get_client()): _client wird
    # seit dem Client-Wiederverwendungs-Fix nicht mehr automatisch mit
    # DB_PATH neu erzeugt - ohne diesen Reset würde _get_web_collection()
    # einen ggf. schon von einem anderen Test geöffneten (und auf dessen
    # tmp_path zeigenden) Client wiederverwenden, statt den hier gesetzten
    # DB_PATH zu berücksichtigen.
    monkeypatch.setattr(vectorstore, "_client", None)
    monkeypatch.setattr(vectorstore, "_web_collection", None)
    monkeypatch.setattr(web_index, "WEB_INDEX_FILE", tmp_path / "web_index.json")

    monkeypatch.setattr(
        trafilatura.sitemaps,
        "sitemap_search",
        lambda url, **kw: [
            "https://beispiel.org/demo",
            "https://beispiel.org/echt",
            "https://beispiel.org/echt-2",
        ],
    )

    def fake_extract(url):
        if url.endswith("demo"):
            return {"title": "Demo-Beitrag", "text": "Lorem ipsum dolor sit amet, consetetur sadipscing elitr."}
        return {"title": "Echter Artikel", "text": "Ein echter Artikel über Selbstorganisation."}

    monkeypatch.setattr(extraction, "extract_from_url", fake_extract)
    monkeypatch.setattr(embeddings, "embed_passages", lambda texts: [[1.0, 0.0] for _ in texts])

    count = web_crawler.index_entry("entry-1", "https://beispiel.org", max_pages=10)

    assert count == 2
    pages = web_index.pages_for_entry("entry-1")
    assert {p["url"] for p in pages.values()} == {"https://beispiel.org/echt", "https://beispiel.org/echt-2"}


def test_index_entry_continues_after_extraction_error_for_one_url(tmp_path, monkeypatch):
    monkeypatch.setattr(vectorstore, "DB_PATH", tmp_path / "chroma")
    # Fix (2026-08-25, siehe app/vectorstore.py:_get_client()): _client wird
    # seit dem Client-Wiederverwendungs-Fix nicht mehr automatisch mit
    # DB_PATH neu erzeugt - ohne diesen Reset würde _get_web_collection()
    # einen ggf. schon von einem anderen Test geöffneten (und auf dessen
    # tmp_path zeigenden) Client wiederverwenden, statt den hier gesetzten
    # DB_PATH zu berücksichtigen.
    monkeypatch.setattr(vectorstore, "_client", None)
    monkeypatch.setattr(vectorstore, "_web_collection", None)
    monkeypatch.setattr(web_index, "WEB_INDEX_FILE", tmp_path / "web_index.json")

    monkeypatch.setattr(
        trafilatura.sitemaps,
        "sitemap_search",
        lambda url, **kw: ["https://beispiel.org/kaputt", "https://beispiel.org/ok1", "https://beispiel.org/ok2"],
    )

    def fake_extract(url):
        if url.endswith("kaputt"):
            raise RuntimeError("Netzwerkfehler")
        return {"title": "OK-Seite", "text": "Funktionierender Inhalt."}

    monkeypatch.setattr(extraction, "extract_from_url", fake_extract)
    monkeypatch.setattr(embeddings, "embed_passages", lambda texts: [[1.0, 0.0] for _ in texts])

    count = web_crawler.index_entry("entry-1", "https://beispiel.org", max_pages=10)

    assert count == 2
    pages = web_index.pages_for_entry("entry-1")
    assert {p["url"] for p in pages.values()} == {"https://beispiel.org/ok1", "https://beispiel.org/ok2"}


def test_index_entry_prefers_post_sitemap_over_full_sitemap_search(tmp_path, monkeypatch):
    monkeypatch.setattr(vectorstore, "DB_PATH", tmp_path / "chroma")
    # Fix (2026-08-25, siehe app/vectorstore.py:_get_client()): _client wird
    # seit dem Client-Wiederverwendungs-Fix nicht mehr automatisch mit
    # DB_PATH neu erzeugt - ohne diesen Reset würde _get_web_collection()
    # einen ggf. schon von einem anderen Test geöffneten (und auf dessen
    # tmp_path zeigenden) Client wiederverwenden, statt den hier gesetzten
    # DB_PATH zu berücksichtigen.
    monkeypatch.setattr(vectorstore, "_client", None)
    monkeypatch.setattr(vectorstore, "_web_collection", None)
    monkeypatch.setattr(web_index, "WEB_INDEX_FILE", tmp_path / "web_index.json")

    def fake_sitemap_search(url, **kw):
        if url == "https://beispiel.org/post-sitemap.xml":
            return ["https://beispiel.org/echter-artikel-1", "https://beispiel.org/echter-artikel-2", "https://beispiel.org/echter-artikel-3"]
        # Die volle Sitemap enthielte auch Archivseiten - darf nicht
        # verwendet werden, solange post-sitemap.xml etwas liefert.
        return ["https://beispiel.org/event-archiv/1"]

    monkeypatch.setattr(trafilatura.sitemaps, "sitemap_search", fake_sitemap_search)
    monkeypatch.setattr(
        extraction, "extract_from_url", lambda url: {"title": "Echter Artikel", "text": "Inhalt."}
    )
    monkeypatch.setattr(embeddings, "embed_passages", lambda texts: [[1.0, 0.0] for _ in texts])

    web_crawler.index_entry("entry-1", "https://beispiel.org", max_pages=10)

    pages = web_index.pages_for_entry("entry-1")
    assert {p["url"] for p in pages.values()} == {
        "https://beispiel.org/echter-artikel-1",
        "https://beispiel.org/echter-artikel-2",
        "https://beispiel.org/echter-artikel-3",
    }


def test_index_entry_filters_post_sitemap_urls_by_url_prefix(tmp_path, monkeypatch):
    monkeypatch.setattr(vectorstore, "DB_PATH", tmp_path / "chroma")
    # Fix (2026-08-25, siehe app/vectorstore.py:_get_client()): _client wird
    # seit dem Client-Wiederverwendungs-Fix nicht mehr automatisch mit
    # DB_PATH neu erzeugt - ohne diesen Reset würde _get_web_collection()
    # einen ggf. schon von einem anderen Test geöffneten (und auf dessen
    # tmp_path zeigenden) Client wiederverwenden, statt den hier gesetzten
    # DB_PATH zu berücksichtigen.
    monkeypatch.setattr(vectorstore, "_client", None)
    monkeypatch.setattr(vectorstore, "_web_collection", None)
    monkeypatch.setattr(web_index, "WEB_INDEX_FILE", tmp_path / "web_index.json")

    def fake_sitemap_search(url, **kw):
        assert url == "https://beispiel.org/post-sitemap.xml"
        return [
            "https://beispiel.org/blog/a",
            "https://beispiel.org/blog/b",
            "https://beispiel.org/blog/c",
            "https://beispiel.org/andere-sektion/d",
        ]

    monkeypatch.setattr(trafilatura.sitemaps, "sitemap_search", fake_sitemap_search)
    monkeypatch.setattr(extraction, "extract_from_url", lambda url: {"title": "A", "text": "Inhalt."})
    monkeypatch.setattr(embeddings, "embed_passages", lambda texts: [[1.0, 0.0] for _ in texts])

    web_crawler.index_entry("entry-1", "https://beispiel.org/blog", max_pages=10)

    pages = web_index.pages_for_entry("entry-1")
    assert {p["url"] for p in pages.values()} == {
        "https://beispiel.org/blog/a",
        "https://beispiel.org/blog/b",
        "https://beispiel.org/blog/c",
    }


def test_index_entry_matches_post_sitemap_urls_despite_www_prefix_mismatch(tmp_path, monkeypatch):
    # Nutzerfeedback (real reproduziert für sichtart.at): eine Sitemap listet
    # ihre URLs in EINER kanonischen Form (hier: immer mit "www."), auch wenn
    # der eingegebene url_prefix das weglässt - ein wörtlicher String-
    # Präfix-Vergleich hätte hier ALLE URLs verworfen und wäre auf die volle,
    # ungefilterte Sitemap-Suche zurückgefallen (siehe Kommentar in
    # _url_path_matches_prefix).
    monkeypatch.setattr(vectorstore, "DB_PATH", tmp_path / "chroma")
    # Fix (2026-08-25, siehe app/vectorstore.py:_get_client()): _client wird
    # seit dem Client-Wiederverwendungs-Fix nicht mehr automatisch mit
    # DB_PATH neu erzeugt - ohne diesen Reset würde _get_web_collection()
    # einen ggf. schon von einem anderen Test geöffneten (und auf dessen
    # tmp_path zeigenden) Client wiederverwenden, statt den hier gesetzten
    # DB_PATH zu berücksichtigen.
    monkeypatch.setattr(vectorstore, "_client", None)
    monkeypatch.setattr(vectorstore, "_web_collection", None)
    monkeypatch.setattr(web_index, "WEB_INDEX_FILE", tmp_path / "web_index.json")

    def fake_sitemap_search(url, **kw):
        assert url == "https://beispiel.org/post-sitemap.xml"
        return [
            "https://www.beispiel.org/artikel-1",
            "https://www.beispiel.org/artikel-2",
            "https://www.beispiel.org/artikel-3",
        ]

    monkeypatch.setattr(trafilatura.sitemaps, "sitemap_search", fake_sitemap_search)
    monkeypatch.setattr(extraction, "extract_from_url", lambda url: {"title": "A", "text": "Inhalt."})
    monkeypatch.setattr(embeddings, "embed_passages", lambda texts: [[1.0, 0.0] for _ in texts])

    web_crawler.index_entry("entry-1", "https://beispiel.org/", max_pages=10)

    pages = web_index.pages_for_entry("entry-1")
    assert {p["url"] for p in pages.values()} == {
        "https://www.beispiel.org/artikel-1",
        "https://www.beispiel.org/artikel-2",
        "https://www.beispiel.org/artikel-3",
    }


def test_index_entry_falls_back_to_full_sitemap_when_post_sitemap_empty(tmp_path, monkeypatch):
    monkeypatch.setattr(vectorstore, "DB_PATH", tmp_path / "chroma")
    # Fix (2026-08-25, siehe app/vectorstore.py:_get_client()): _client wird
    # seit dem Client-Wiederverwendungs-Fix nicht mehr automatisch mit
    # DB_PATH neu erzeugt - ohne diesen Reset würde _get_web_collection()
    # einen ggf. schon von einem anderen Test geöffneten (und auf dessen
    # tmp_path zeigenden) Client wiederverwenden, statt den hier gesetzten
    # DB_PATH zu berücksichtigen.
    monkeypatch.setattr(vectorstore, "_client", None)
    monkeypatch.setattr(vectorstore, "_web_collection", None)
    monkeypatch.setattr(web_index, "WEB_INDEX_FILE", tmp_path / "web_index.json")

    def fake_sitemap_search(url, **kw):
        if url == "https://beispiel.org/post-sitemap.xml":
            return []
        return MANY_URLS

    monkeypatch.setattr(trafilatura.sitemaps, "sitemap_search", fake_sitemap_search)
    monkeypatch.setattr(extraction, "extract_from_url", lambda url: {"title": "A", "text": "Inhalt."})
    monkeypatch.setattr(embeddings, "embed_passages", lambda texts: [[1.0, 0.0] for _ in texts])

    web_crawler.index_entry("entry-1", "https://beispiel.org", max_pages=10)

    pages = web_index.pages_for_entry("entry-1")
    assert {p["url"] for p in pages.values()} == set(MANY_URLS)


def test_index_entry_falls_back_to_full_sitemap_when_post_sitemap_fails(tmp_path, monkeypatch):
    monkeypatch.setattr(vectorstore, "DB_PATH", tmp_path / "chroma")
    # Fix (2026-08-25, siehe app/vectorstore.py:_get_client()): _client wird
    # seit dem Client-Wiederverwendungs-Fix nicht mehr automatisch mit
    # DB_PATH neu erzeugt - ohne diesen Reset würde _get_web_collection()
    # einen ggf. schon von einem anderen Test geöffneten (und auf dessen
    # tmp_path zeigenden) Client wiederverwenden, statt den hier gesetzten
    # DB_PATH zu berücksichtigen.
    monkeypatch.setattr(vectorstore, "_client", None)
    monkeypatch.setattr(vectorstore, "_web_collection", None)
    monkeypatch.setattr(web_index, "WEB_INDEX_FILE", tmp_path / "web_index.json")

    def fake_sitemap_search(url, **kw):
        if url == "https://beispiel.org/post-sitemap.xml":
            raise RuntimeError("404")
        return MANY_URLS

    monkeypatch.setattr(trafilatura.sitemaps, "sitemap_search", fake_sitemap_search)
    monkeypatch.setattr(extraction, "extract_from_url", lambda url: {"title": "A", "text": "Inhalt."})
    monkeypatch.setattr(embeddings, "embed_passages", lambda texts: [[1.0, 0.0] for _ in texts])

    web_crawler.index_entry("entry-1", "https://beispiel.org", max_pages=10)

    pages = web_index.pages_for_entry("entry-1")
    assert {p["url"] for p in pages.values()} == set(MANY_URLS)


def test_index_entry_returns_zero_when_sitemap_search_fails(tmp_path, monkeypatch):
    monkeypatch.setattr(vectorstore, "DB_PATH", tmp_path / "chroma")
    # Fix (2026-08-25, siehe app/vectorstore.py:_get_client()): _client wird
    # seit dem Client-Wiederverwendungs-Fix nicht mehr automatisch mit
    # DB_PATH neu erzeugt - ohne diesen Reset würde _get_web_collection()
    # einen ggf. schon von einem anderen Test geöffneten (und auf dessen
    # tmp_path zeigenden) Client wiederverwenden, statt den hier gesetzten
    # DB_PATH zu berücksichtigen.
    monkeypatch.setattr(vectorstore, "_client", None)
    monkeypatch.setattr(vectorstore, "_web_collection", None)
    monkeypatch.setattr(web_index, "WEB_INDEX_FILE", tmp_path / "web_index.json")

    def raise_error(url, **kw):
        raise RuntimeError("kein Netzwerk")

    monkeypatch.setattr(trafilatura.sitemaps, "sitemap_search", raise_error)

    count = web_crawler.index_entry("entry-1", "https://beispiel.org", max_pages=10)

    assert count == 0


def test_index_entry_sets_selection_mode_negativ_on_healthy_yield(tmp_path, monkeypatch):
    monkeypatch.setattr(vectorstore, "DB_PATH", tmp_path / "chroma")
    # Fix (2026-08-25, siehe app/vectorstore.py:_get_client()): _client wird
    # seit dem Client-Wiederverwendungs-Fix nicht mehr automatisch mit
    # DB_PATH neu erzeugt - ohne diesen Reset würde _get_web_collection()
    # einen ggf. schon von einem anderen Test geöffneten (und auf dessen
    # tmp_path zeigenden) Client wiederverwenden, statt den hier gesetzten
    # DB_PATH zu berücksichtigen.
    monkeypatch.setattr(vectorstore, "_client", None)
    monkeypatch.setattr(vectorstore, "_web_collection", None)
    monkeypatch.setattr(web_index, "WEB_INDEX_FILE", tmp_path / "web_index.json")
    monkeypatch.setattr(web_allowlist, "WEB_ALLOWLIST_FILE", tmp_path / "web_allowlist.json")
    entry = web_allowlist.add_entry(
        url_prefix="https://beispiel.org", label="B", reason="R", added_by="x", added_at="2026-01-01T00:00:00+00:00"
    )
    web_allowlist.set_selection_mode(entry["id"], "positiv")

    monkeypatch.setattr(trafilatura.sitemaps, "sitemap_search", lambda url, **kw: MANY_URLS)
    monkeypatch.setattr(extraction, "extract_from_url", lambda url: {"title": "A", "text": "Inhalt."})
    monkeypatch.setattr(embeddings, "embed_passages", lambda texts: [[1.0, 0.0] for _ in texts])

    web_crawler.index_entry(entry["id"], "https://beispiel.org", max_pages=10)

    assert web_allowlist.get_entry(entry["id"])["selection_mode"] == "negativ"


# --- Positivselektion (Backlog: Website ohne klar abgrenzbare Quellenstruktur) ---


def test_index_entry_switches_to_positive_selection_when_too_few_urls_discovered(tmp_path, monkeypatch):
    monkeypatch.setattr(vectorstore, "DB_PATH", tmp_path / "chroma")
    # Fix (2026-08-25, siehe app/vectorstore.py:_get_client()): _client wird
    # seit dem Client-Wiederverwendungs-Fix nicht mehr automatisch mit
    # DB_PATH neu erzeugt - ohne diesen Reset würde _get_web_collection()
    # einen ggf. schon von einem anderen Test geöffneten (und auf dessen
    # tmp_path zeigenden) Client wiederverwenden, statt den hier gesetzten
    # DB_PATH zu berücksichtigen.
    monkeypatch.setattr(vectorstore, "_client", None)
    monkeypatch.setattr(vectorstore, "_web_collection", None)
    monkeypatch.setattr(web_index, "WEB_INDEX_FILE", tmp_path / "web_index.json")
    monkeypatch.setattr(web_allowlist, "WEB_ALLOWLIST_FILE", tmp_path / "web_allowlist.json")
    monkeypatch.setattr(web_candidates, "WEB_CANDIDATES_FILE", tmp_path / "web_candidates.json")
    entry = web_allowlist.add_entry(
        url_prefix="https://beispiel.org", label="B", reason="R", added_by="x", added_at="2026-01-01T00:00:00+00:00"
    )

    # Nur 2 entdeckte URLs (post-sitemap.xml UND volle Sitemap liefern
    # gleichermaßen wenig) - <= POSITIVE_SELECTION_MAX_DISCOVERED.
    monkeypatch.setattr(
        trafilatura.sitemaps,
        "sitemap_search",
        lambda url, **kw: ["https://beispiel.org/a", "https://beispiel.org/b"],
    )
    monkeypatch.setattr(
        extraction,
        "extract_from_url",
        lambda url: {"title": f"Titel {url}", "text": "Ein Text über Selbstorganisation und Beta-Kodex."},
    )
    monkeypatch.setattr(embeddings, "embed_query", lambda text: [1.0, 0.0])
    monkeypatch.setattr(vectorstore, "query", lambda embedding, top_k=1: {"distances": [[0.1]]})

    count = web_crawler.index_entry(entry["id"], "https://beispiel.org", max_pages=50)

    assert count == 2  # 2 neue Kandidaten, KEINE indizierten Seiten
    assert web_index.pages_for_entry(entry["id"]) == {}
    assert web_allowlist.get_entry(entry["id"])["selection_mode"] == "positiv"
    candidates = web_candidates.candidates_for_entry(entry["id"])
    assert {c["url"] for c in candidates.values()} == {"https://beispiel.org/a", "https://beispiel.org/b"}


def test_positive_selection_ranks_candidates_by_distance_to_curated_corpus(tmp_path, monkeypatch):
    monkeypatch.setattr(vectorstore, "DB_PATH", tmp_path / "chroma")
    # Fix (2026-08-25, siehe app/vectorstore.py:_get_client()): _client wird
    # seit dem Client-Wiederverwendungs-Fix nicht mehr automatisch mit
    # DB_PATH neu erzeugt - ohne diesen Reset würde _get_web_collection()
    # einen ggf. schon von einem anderen Test geöffneten (und auf dessen
    # tmp_path zeigenden) Client wiederverwenden, statt den hier gesetzten
    # DB_PATH zu berücksichtigen.
    monkeypatch.setattr(vectorstore, "_client", None)
    monkeypatch.setattr(vectorstore, "_web_collection", None)
    monkeypatch.setattr(web_index, "WEB_INDEX_FILE", tmp_path / "web_index.json")
    monkeypatch.setattr(web_allowlist, "WEB_ALLOWLIST_FILE", tmp_path / "web_allowlist.json")
    monkeypatch.setattr(web_candidates, "WEB_CANDIDATES_FILE", tmp_path / "web_candidates.json")
    entry = web_allowlist.add_entry(
        url_prefix="https://beispiel.org", label="B", reason="R", added_by="x", added_at="2026-01-01T00:00:00+00:00"
    )

    monkeypatch.setattr(
        trafilatura.sitemaps,
        "sitemap_search",
        lambda url, **kw: ["https://beispiel.org/nah", "https://beispiel.org/fern"],
    )
    monkeypatch.setattr(
        extraction, "extract_from_url", lambda url: {"title": url, "text": "Text " + url}
    )

    # embed_query bekommt Titel+Kurztext - wir kodieren die URL einfach im
    # (gemockten) "Embedding" selbst, um "nah" und "fern" unterscheidbar zu
    # machen, ohne ein echtes Embedding-Modell zu laden.
    monkeypatch.setattr(embeddings, "embed_query", lambda text: [text])

    def fake_query(embedding, top_k=1):
        return {"distances": [[0.1 if "nah" in embedding[0] else 0.9]]}

    monkeypatch.setattr(vectorstore, "query", fake_query)

    web_crawler.index_entry(entry["id"], "https://beispiel.org", max_pages=50)

    candidates = list(web_candidates.candidates_for_entry(entry["id"]).values())
    scores = {c["url"]: c["relevance_score"] for c in candidates}
    assert scores["https://beispiel.org/nah"] > scores["https://beispiel.org/fern"]


def test_positive_selection_does_not_suggest_lorem_ipsum_candidates(tmp_path, monkeypatch):
    # Nutzerfeedback: dieselben WordPress-Theme-Demo-Beiträge dürfen auch in
    # der Positivselektion nicht als Kandidaten vorgeschlagen werden - eine
    # Pfleger:in müsste sie sonst einzeln manuell ablehnen, obwohl sie
    # eindeutig identifizierbarer Platzhaltertext sind.
    monkeypatch.setattr(vectorstore, "DB_PATH", tmp_path / "chroma")
    # Fix (2026-08-25, siehe app/vectorstore.py:_get_client()): _client wird
    # seit dem Client-Wiederverwendungs-Fix nicht mehr automatisch mit
    # DB_PATH neu erzeugt - ohne diesen Reset würde _get_web_collection()
    # einen ggf. schon von einem anderen Test geöffneten (und auf dessen
    # tmp_path zeigenden) Client wiederverwenden, statt den hier gesetzten
    # DB_PATH zu berücksichtigen.
    monkeypatch.setattr(vectorstore, "_client", None)
    monkeypatch.setattr(vectorstore, "_web_collection", None)
    monkeypatch.setattr(web_index, "WEB_INDEX_FILE", tmp_path / "web_index.json")
    monkeypatch.setattr(web_allowlist, "WEB_ALLOWLIST_FILE", tmp_path / "web_allowlist.json")
    monkeypatch.setattr(web_candidates, "WEB_CANDIDATES_FILE", tmp_path / "web_candidates.json")
    entry = web_allowlist.add_entry(
        url_prefix="https://beispiel.org", label="B", reason="R", added_by="x", added_at="2026-01-01T00:00:00+00:00"
    )

    monkeypatch.setattr(
        trafilatura.sitemaps,
        "sitemap_search",
        lambda url, **kw: ["https://beispiel.org/demo", "https://beispiel.org/echt"],
    )

    def fake_extract(url):
        if url.endswith("demo"):
            return {"title": "Demo-Beitrag", "text": "Lorem ipsum dolor sit amet."}
        return {"title": "Echter Artikel", "text": "Ein echter Artikel über Selbstorganisation."}

    monkeypatch.setattr(extraction, "extract_from_url", fake_extract)
    monkeypatch.setattr(embeddings, "embed_query", lambda text: [1.0, 0.0])
    monkeypatch.setattr(vectorstore, "query", lambda embedding, top_k=1: {"distances": [[0.1]]})

    web_crawler.index_entry(entry["id"], "https://beispiel.org", max_pages=50)

    candidates = web_candidates.candidates_for_entry(entry["id"])
    assert {c["url"] for c in candidates.values()} == {"https://beispiel.org/echt"}


def test_positive_selection_skips_already_known_urls_on_repeated_runs(tmp_path, monkeypatch):
    monkeypatch.setattr(vectorstore, "DB_PATH", tmp_path / "chroma")
    # Fix (2026-08-25, siehe app/vectorstore.py:_get_client()): _client wird
    # seit dem Client-Wiederverwendungs-Fix nicht mehr automatisch mit
    # DB_PATH neu erzeugt - ohne diesen Reset würde _get_web_collection()
    # einen ggf. schon von einem anderen Test geöffneten (und auf dessen
    # tmp_path zeigenden) Client wiederverwenden, statt den hier gesetzten
    # DB_PATH zu berücksichtigen.
    monkeypatch.setattr(vectorstore, "_client", None)
    monkeypatch.setattr(vectorstore, "_web_collection", None)
    monkeypatch.setattr(web_index, "WEB_INDEX_FILE", tmp_path / "web_index.json")
    monkeypatch.setattr(web_allowlist, "WEB_ALLOWLIST_FILE", tmp_path / "web_allowlist.json")
    monkeypatch.setattr(web_candidates, "WEB_CANDIDATES_FILE", tmp_path / "web_candidates.json")
    entry = web_allowlist.add_entry(
        url_prefix="https://beispiel.org", label="B", reason="R", added_by="x", added_at="2026-01-01T00:00:00+00:00"
    )

    monkeypatch.setattr(
        trafilatura.sitemaps, "sitemap_search", lambda url, **kw: ["https://beispiel.org/a"]
    )
    extract_calls = []
    monkeypatch.setattr(
        extraction,
        "extract_from_url",
        lambda url: extract_calls.append(url) or {"title": "A", "text": "Inhalt."},
    )
    monkeypatch.setattr(embeddings, "embed_query", lambda text: [1.0, 0.0])
    monkeypatch.setattr(vectorstore, "query", lambda embedding, top_k=1: {"distances": [[0.1]]})

    web_crawler.index_entry(entry["id"], "https://beispiel.org", max_pages=50)
    assert len(extract_calls) == 1

    count = web_crawler.index_entry(entry["id"], "https://beispiel.org", max_pages=50)

    assert count == 0
    assert len(extract_calls) == 1  # kein erneuter Fetch für bereits bekannte URL


def test_positive_selection_does_not_resurrect_rejected_candidates(tmp_path, monkeypatch):
    monkeypatch.setattr(vectorstore, "DB_PATH", tmp_path / "chroma")
    # Fix (2026-08-25, siehe app/vectorstore.py:_get_client()): _client wird
    # seit dem Client-Wiederverwendungs-Fix nicht mehr automatisch mit
    # DB_PATH neu erzeugt - ohne diesen Reset würde _get_web_collection()
    # einen ggf. schon von einem anderen Test geöffneten (und auf dessen
    # tmp_path zeigenden) Client wiederverwenden, statt den hier gesetzten
    # DB_PATH zu berücksichtigen.
    monkeypatch.setattr(vectorstore, "_client", None)
    monkeypatch.setattr(vectorstore, "_web_collection", None)
    monkeypatch.setattr(web_index, "WEB_INDEX_FILE", tmp_path / "web_index.json")
    monkeypatch.setattr(web_allowlist, "WEB_ALLOWLIST_FILE", tmp_path / "web_allowlist.json")
    monkeypatch.setattr(web_candidates, "WEB_CANDIDATES_FILE", tmp_path / "web_candidates.json")
    entry = web_allowlist.add_entry(
        url_prefix="https://beispiel.org", label="B", reason="R", added_by="x", added_at="2026-01-01T00:00:00+00:00"
    )

    monkeypatch.setattr(
        trafilatura.sitemaps, "sitemap_search", lambda url, **kw: ["https://beispiel.org/a"]
    )
    monkeypatch.setattr(extraction, "extract_from_url", lambda url: {"title": "A", "text": "Inhalt."})
    monkeypatch.setattr(embeddings, "embed_query", lambda text: [1.0, 0.0])
    monkeypatch.setattr(vectorstore, "query", lambda embedding, top_k=1: {"distances": [[0.1]]})

    web_crawler.index_entry(entry["id"], "https://beispiel.org", max_pages=50)
    candidate_id = next(iter(web_candidates.candidates_for_entry(entry["id"])))
    web_candidates.set_status(candidate_id, "rejected")

    web_crawler.index_entry(entry["id"], "https://beispiel.org", max_pages=50)

    assert web_candidates.candidates_for_entry(entry["id"], status="pending") == {}


def test_index_approved_candidate_indexes_the_page(tmp_path, monkeypatch):
    monkeypatch.setattr(vectorstore, "DB_PATH", tmp_path / "chroma")
    # Fix (2026-08-25, siehe app/vectorstore.py:_get_client()): _client wird
    # seit dem Client-Wiederverwendungs-Fix nicht mehr automatisch mit
    # DB_PATH neu erzeugt - ohne diesen Reset würde _get_web_collection()
    # einen ggf. schon von einem anderen Test geöffneten (und auf dessen
    # tmp_path zeigenden) Client wiederverwenden, statt den hier gesetzten
    # DB_PATH zu berücksichtigen.
    monkeypatch.setattr(vectorstore, "_client", None)
    monkeypatch.setattr(vectorstore, "_web_collection", None)
    monkeypatch.setattr(web_index, "WEB_INDEX_FILE", tmp_path / "web_index.json")

    monkeypatch.setattr(
        extraction, "extract_from_url", lambda url: {"title": "Freigegebene Seite", "text": "Inhalt."}
    )
    monkeypatch.setattr(embeddings, "embed_passages", lambda texts: [[1.0, 0.0] for _ in texts])

    result = web_crawler.index_approved_candidate("entry-1", "https://beispiel.org/a")

    assert result is True
    pages = web_index.pages_for_entry("entry-1")
    assert {p["url"] for p in pages.values()} == {"https://beispiel.org/a"}


def test_index_approved_candidate_returns_false_on_extraction_failure(tmp_path, monkeypatch):
    monkeypatch.setattr(vectorstore, "DB_PATH", tmp_path / "chroma")
    # Fix (2026-08-25, siehe app/vectorstore.py:_get_client()): _client wird
    # seit dem Client-Wiederverwendungs-Fix nicht mehr automatisch mit
    # DB_PATH neu erzeugt - ohne diesen Reset würde _get_web_collection()
    # einen ggf. schon von einem anderen Test geöffneten (und auf dessen
    # tmp_path zeigenden) Client wiederverwenden, statt den hier gesetzten
    # DB_PATH zu berücksichtigen.
    monkeypatch.setattr(vectorstore, "_client", None)
    monkeypatch.setattr(vectorstore, "_web_collection", None)
    monkeypatch.setattr(web_index, "WEB_INDEX_FILE", tmp_path / "web_index.json")

    def raise_error(url):
        raise RuntimeError("nicht erreichbar")

    monkeypatch.setattr(extraction, "extract_from_url", raise_error)

    result = web_crawler.index_approved_candidate("entry-1", "https://beispiel.org/a")

    assert result is False
    assert web_index.pages_for_entry("entry-1") == {}


def test_index_entry_chunks_markdown_page_at_headings(tmp_path, monkeypatch):
    # Idee 8d1b69dd: trafilatura liefert Markdown - Seiten werden kapitelweise zerlegt.
    monkeypatch.setattr(vectorstore, "DB_PATH", tmp_path / "chroma")
    monkeypatch.setattr(vectorstore, "_client", None)
    monkeypatch.setattr(vectorstore, "_web_collection", None)
    monkeypatch.setattr(web_index, "WEB_INDEX_FILE", tmp_path / "web_index.json")
    monkeypatch.setattr(trafilatura.sitemaps, "sitemap_search", lambda url, **kw: MANY_URLS)
    body = lambda p: " ".join(f"{p}{i}" for i in range(300))  # >450 Tokens
    text = f"# Eins\n\n{body('eins')}\n\n# Zwei\n\n{body('zwei')}"
    monkeypatch.setattr(
        extraction, "extract_from_url", lambda url: {"title": "S", "authors": [], "text": text}
    )
    monkeypatch.setattr(embeddings, "embed_passages", lambda texts: [[1.0, 0.0] for _ in texts])

    web_crawler.index_entry("entry-1", "https://beispiel.org", max_pages=1)

    docs = vectorstore._get_web_collection().get(where={"allowlist_entry_id": "entry-1"})["documents"]
    assert sorted(d.split("\n")[0] for d in docs) == ["# Eins", "# Zwei"]
    assert not any("eins0 " in d and "zwei0 " in d for d in docs)
