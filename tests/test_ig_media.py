"""/ig-media/<імʼя> — файли публікацій Instagram з одного каталогу на диску (Config.IG_MEDIA_DIR).
Meta забирає файл сама за публічною адресою: потрібні 200, чесний Content-Type, HEAD і Range."""
import pytest

from config import Config

JPG = b"\xff\xd8\xff\xe0" + b"j" * 60
MP4 = b"\x00\x00\x00\x18ftypmp42" + b"v" * 500


@pytest.fixture
def media(tmp_path, monkeypatch):
    folder = tmp_path / "ig-media"
    folder.mkdir()
    (folder / "story-2026_12.09.jpg").write_bytes(JPG)
    (folder / "reel.mp4").write_bytes(MP4)
    (folder / "notes.txt").write_text("x")
    (tmp_path / "secret.jpg").write_bytes(JPG)          # поруч із каталогом, не в ньому
    monkeypatch.setattr(Config, "IG_MEDIA_DIR", str(folder))
    return folder


@pytest.mark.parametrize("name, mimetype, body", [("story-2026_12.09.jpg", "image/jpeg", JPG),
                                                  ("reel.mp4", "video/mp4", MP4)])
def test_file_is_served_with_type_and_noindex(client, media, name, mimetype, body):
    r = client.get(f"/ig-media/{name}")
    assert r.status_code == 200
    assert r.mimetype == mimetype
    assert r.data == body
    assert r.headers["X-Robots-Tag"] == "noindex"


def test_head_gives_length_without_body(client, media):
    r = client.head("/ig-media/reel.mp4")
    assert r.status_code == 200
    assert r.mimetype == "video/mp4"
    assert int(r.headers["Content-Length"]) == len(MP4)
    assert r.data == b""


def test_range_request_gives_206(client, media):
    r = client.get("/ig-media/reel.mp4", headers={"Range": "bytes=10-109"})
    assert r.status_code == 206
    assert r.headers["Content-Range"] == f"bytes 10-109/{len(MP4)}"
    assert r.data == MP4[10:110]


@pytest.mark.parametrize("path", [
    "/ig-media/notes.txt",                 # чуже розширення, файл є
    "/ig-media/missing.jpg",               # файла нема
    "/ig-media/../secret.jpg",             # вихід із каталогу
    "/ig-media/%2e%2e/secret.jpg",
    "/ig-media/..%2fsecret.jpg",
    "/ig-media/sub/reel.mp4",              # вкладений шлях
    "/ig-media/.jpg",
    "/ig-media/",
])
def test_everything_else_is_404(client, media, path):
    assert client.get(path).status_code == 404


def test_unset_folder_is_404(client, media, monkeypatch):
    monkeypatch.setattr(Config, "IG_MEDIA_DIR", "")
    assert client.get("/ig-media/reel.mp4").status_code == 404


def test_robots_disallows_and_sitemap_omits(client, mock_client):
    assert "Disallow: /ig-media/" in client.get("/robots.txt").get_data(as_text=True)
    assert "ig-media" not in client.get("/sitemap.xml").get_data(as_text=True)
