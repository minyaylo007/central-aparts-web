"""
Резервне живлення (слово власника 09.12) і «сайт завжди світлий».

Текст про резерв — один ключ `backup_power`: на головній у hero і під перевагами, на сторінці
квартири — у віджеті до форми. Мітки проти перефарбування браузером — на кожній сторінці.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest

import api_client
from app import app
from translations import TRANSLATIONS

# critical: аргумент, з яким гість узимку обирає житло, і читабельність сторінки на телефоні
pytestmark = pytest.mark.critical

APT = {
    "id": "apt-1", "code": "A1", "name": "Park View Suite", "price": 1450,
    "photos": [f"https://cdn.example.com/p{i}.webp" for i in range(1, 4)],
    "amenities": ["WiFi"], "description": "Затишні апартаменти.",
}

PAGES = ["/", "/apartment/apt-1"]


class FakeClient:
    def list_apartments(self, lang="ua"):
        return [APT]

    def get_apartment(self, apt_id, lang="ua"):
        return APT if apt_id == "apt-1" else None

    def get_availability(self, apt_id):
        return []


@pytest.fixture
def client():
    api_client.set_client(FakeClient())
    app.config["TESTING"] = True
    with app.test_client() as c:
        yield c
    api_client.set_client(None)


def _page(client, path, lang):
    with client.session_transaction() as sess:
        sess["lang"] = lang
    r = client.get(path)
    assert r.status_code == 200
    return r.get_data(as_text=True)


@pytest.mark.parametrize("lang", ["ua", "en"])
@pytest.mark.parametrize("path", PAGES)
def test_backup_power_text_on_page(client, path, lang):
    text = TRANSLATIONS[lang]["backup_power"]
    assert "10" in text
    assert text in _page(client, path, lang)


def test_backup_power_places(client):
    home = _page(client, "/", "ua")
    text = TRANSLATIONS["ua"]["backup_power"]
    assert home.count(text) == 2                       # hero і рядок під перевагами
    assert home.index("hero-trust-power") < home.index('id="heroSearch"')
    apt = _page(client, "/apartment/apt-1", "ua")
    assert apt.index(text) < apt.index('id="booking-form"')   # до форми


def test_backup_power_makes_no_unverified_promises():
    for lang in ("ua", "en"):
        low = TRANSLATIONS[lang]["backup_power"].lower()
        for word in ("єдині", "завжди", "ніколи", "only ones", "always", "never"):
            assert word not in low


@pytest.mark.parametrize("path", PAGES)
def test_site_is_always_light(client, path):
    html = _page(client, path, "ua")
    assert '<meta name="color-scheme" content="only light">' in html
    assert '<meta name="darkreader-lock">' in html


def test_color_scheme_on_root_in_styles():
    css = open(os.path.join(os.path.dirname(__file__), "..", "static", "styles.css"), encoding="utf-8").read()
    assert ":root { color-scheme: only light; }" in css
    assert "prefers-color-scheme" not in css
