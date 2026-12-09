"""IndexNow (https://www.indexnow.org/documentation): файл-ключ /<ключ>.txt і команда
scripts/indexnow_ping.py. Мережі нема: urlopen підмінено, ключ вигаданий."""
import io
import json
import logging
import pathlib
import sys
import urllib.error

import pytest

from config import Config

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "scripts"))
import indexnow_ping  # noqa: E402

KEY = "0f1e2d3c-fake-KEY-4b5a69788796"
SITE = "https://www.example.test"
SITEMAP = ('<?xml version="1.0" encoding="UTF-8"?>'
           '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9" '
           'xmlns:xhtml="http://www.w3.org/1999/xhtml">'
           f'<url><loc>{SITE}/</loc>'
           f'<xhtml:link rel="alternate" hreflang="en" href="{SITE}/en/"/></url>'
           f'<url><loc>{SITE}/en/</loc></url>'
           f'<url><loc>{SITE}/apartment/a1</loc></url>'
           f'<url><loc>{SITE}/</loc></url>'                       # повтор
           '<url><loc>https://other.example.test/x</loc></url>'    # чужий хост
           '</urlset>')
URLS = [f"{SITE}/", f"{SITE}/en/", f"{SITE}/apartment/a1"]


@pytest.fixture
def key(monkeypatch):
    monkeypatch.setattr(Config, "INDEXNOW_KEY", KEY)
    return KEY


# ---- файл-ключ ----

@pytest.mark.critical
def test_key_file_is_served_at_its_own_address_only(client, key):
    r = client.get(f"/{KEY}.txt")
    assert r.status_code == 200
    assert r.mimetype == "text/plain"
    assert r.data.decode("utf-8") == KEY
    for path in (f"/{KEY}", f"/{KEY}x.txt", f"/x{KEY}.txt", f"/en/{KEY}.txt",
                 f"/static/{KEY}.txt", "/other-key-12345678.txt", "/.txt"):
        assert client.get(path).status_code == 404, path


@pytest.mark.critical
def test_key_file_is_404_without_key(client, monkeypatch):
    monkeypatch.setattr(Config, "INDEXNOW_KEY", "")
    assert client.get(f"/{KEY}.txt").status_code == 404
    assert client.get("/.txt").status_code == 404


@pytest.mark.parametrize("bad", ["short", "has_underscore_12345", "has.dot.12345678",
                                 "пробіл 12345678", "a" * 129])
def test_key_outside_protocol_format_is_not_served(client, monkeypatch, bad):
    monkeypatch.setattr(Config, "INDEXNOW_KEY", bad)
    assert client.get(f"/{bad}.txt").status_code == 404


def test_root_text_files_keep_their_routes(client, key):
    assert b"Sitemap:" in client.get("/robots.txt").data
    assert client.get("/llms.txt").status_code == 200
    assert client.get("/llms-full.txt").status_code == 200


def test_foreign_txt_404_stays_scan_in_log(client, key, caplog):
    caplog.set_level(logging.INFO, logger="app")
    assert client.get("/secrets-backup.txt").status_code == 404
    lines = [r.getMessage() for r in caplog.records if r.name == "app"
             and r.getMessage().startswith("http_404")]
    assert len(lines) == 1 and lines[0].startswith("http_404 scan=1 method=GET")


# ---- команда ----

class FakeNet:
    """urlopen: карта сайту на GET, заданий код на POST; кожен запит записано."""

    def __init__(self, post_code=200, sitemap=SITEMAP):
        self.post_code, self.sitemap, self.requests = post_code, sitemap, []

    def __call__(self, req, timeout=None):
        self.requests.append(req)
        if req.get_method() == "GET":
            return _Resp(200, self.sitemap.encode("utf-8"))
        if self.post_code >= 400:
            raise urllib.error.HTTPError(req.full_url, self.post_code, "x", {}, io.BytesIO(b""))
        return _Resp(self.post_code, b"")

    @property
    def posts(self):
        return [r for r in self.requests if r.get_method() == "POST"]


class _Resp:
    def __init__(self, status, body):
        self.status, self._body = status, body

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


@pytest.fixture
def net(monkeypatch):
    fake = FakeNet()
    monkeypatch.setattr(indexnow_ping.urllib.request, "urlopen", fake)
    monkeypatch.setattr(Config, "SITE_URL", SITE + "/")
    return fake


@pytest.mark.parametrize("argv", [[], ["--dry-run"]])
def test_dry_run_prints_sitemap_urls_and_sends_nothing(net, key, capsys, argv):
    assert indexnow_ping.main(argv) == 0
    out = capsys.readouterr().out
    assert "адрес у карті сайту: 3" in out
    assert [line for line in out.splitlines() if line.startswith("http")] == URLS
    assert KEY not in out
    assert net.posts == []
    assert [r.full_url for r in net.requests] == [f"{SITE}/sitemap.xml"]


def test_dry_run_works_without_key(net, monkeypatch, capsys):
    monkeypatch.setattr(Config, "INDEXNOW_KEY", "")
    assert indexnow_ping.main([]) == 0
    assert "не заданий" in capsys.readouterr().out


@pytest.mark.parametrize("code, exit_code", [(200, 0), (202, 0), (403, 1), (422, 1), (429, 1)])
def test_send_is_one_post_by_protocol(net, key, capsys, code, exit_code):
    net.post_code = code
    assert indexnow_ping.main(["--send"]) == exit_code
    out = capsys.readouterr().out
    assert "адрес у карті сайту: 3" in out and f"код відповіді: {code}" in out
    assert KEY not in out
    (post,) = net.posts
    assert post.full_url == "https://api.indexnow.org/indexnow"
    assert post.get_header("Content-type") == "application/json; charset=utf-8"
    assert json.loads(post.data) == {"host": "www.example.test", "key": KEY, "urlList": URLS}


def test_send_without_key_refuses(net, monkeypatch, capsys):
    monkeypatch.setattr(Config, "INDEXNOW_KEY", "")
    assert indexnow_ping.main(["--send"]) == 2
    assert net.posts == []
    assert "нічого не надіслано" in capsys.readouterr().out


def test_empty_or_broken_sitemap_sends_nothing(net, key, capsys):
    net.sitemap = '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"></urlset>'
    assert indexnow_ping.main(["--send"]) == 2
    net.sitemap = "<html>502"
    assert indexnow_ping.main(["--send"]) == 2
    assert net.posts == []


def test_dry_run_and_send_together_is_refused(net, key):
    with pytest.raises(SystemExit):
        indexnow_ping.main(["--dry-run", "--send"])
    assert net.requests == []
