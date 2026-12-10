"""
Резервне живлення (слова власника 09.12 і 10.12) і «сайт завжди світлий».

Єдина фраза — ключ `backup_power` (та сама в Booking, Airbnb і листах гостям): на головній —
бейдж у hero, пункт під перевагами і відповідь у FAQ; на квартирі — рядок біля ціни, до форми;
для пошуковиків і ШІ — /llms.txt, FAQPage і amenityFeature (коротка назва `backup_power_short`).
Мітки проти перефарбування браузером — на кожній сторінці.
"""
import json
import re
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest

import api_client
import seo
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


def test_backup_power_phrase_is_the_agreed_one():
    """Фраза одна на всі канали — зміна тут має бути свідомою, а не побіжною правкою тексту."""
    assert TRANSLATIONS["ua"]["backup_power"] == "Резервне живлення — до 10 годин без міського світла"
    assert TRANSLATIONS["en"]["backup_power"] == "Backup power — up to 10 hours during outages"
    assert TRANSLATIONS["ua"]["backup_power_short"] == "Резервне живлення"
    assert TRANSLATIONS["en"]["backup_power_short"] == "Backup power"


@pytest.mark.parametrize("lang", ["ua", "en"])
def test_backup_power_places(client, lang):
    text, note = TRANSLATIONS[lang]["backup_power"], TRANSLATIONS[lang]["backup_power_note"]
    home = _page(client, "/", lang)
    visible = re.sub(r"<script.*?</script>", "", home, flags=re.S)
    assert visible.count(text) == 3                    # бейдж у hero, пункт під перевагами, відповідь FAQ
    assert visible.count(note) == 2                    # пояснення: під перевагами і в FAQ
    badge = home.index('class="power-badge"')
    assert home.index('class="hero-title"') < badge < home.index('id="heroSearch"')
    assert "<svg" in home[badge:home.index("</p>", badge)]     # знак — inline SVG, не шрифт і не файл
    apt = _page(client, "/apartment/apt-1", lang)
    line = apt.index('class="widget-power"')
    assert apt.index('class="widget-price"') < line < apt.index('id="booking-form"')   # біля ціни, до форми
    assert text in apt[line:apt.index("</p>", line)]


@pytest.mark.parametrize("lang", ["ua", "en"])
def test_backup_power_faq_visible_equals_markup(client, lang):
    """Питання про світло: те саме в розмітці FAQPage, на сторінці і на /chernivtsi."""
    q, a = seo.power_faq(lang)
    assert a == f"{TRANSLATIONS[lang]['backup_power']}. {TRANSLATIONS[lang]['backup_power_note']}"
    for path in ("/", "/chernivtsi"):
        html = _page(client, path, lang)
        nodes = [json.loads(m) for m in re.findall(r'<script type="application/ld\+json">(.*?)</script>', html, re.S)]
        faq = next(n for n in nodes if n.get("@type") == "FAQPage")
        pairs = {i["name"]: i["acceptedAnswer"]["text"] for i in faq["mainEntity"]}
        assert pairs[q] == a
        visible = re.sub(r"<script.*?</script>", "", html, flags=re.S)
        assert q in visible and a in visible


@pytest.mark.parametrize("lang", ["ua", "en"])
def test_backup_power_in_structured_data_and_llms(client, lang):
    short, text = TRANSLATIONS[lang]["backup_power_short"], TRANSLATIONS[lang]["backup_power"]
    feature = {"@type": "LocationFeatureSpecification", "name": short, "value": True}
    lodging = seo.home_ld([APT], lang, 4)[0]
    assert lodging["@type"] == "LodgingBusiness" and feature in lodging["amenityFeature"]
    place = seo.apartment_ld(APT, lang, 4)["@graph"][0]
    assert feature in place["amenityFeature"]
    apt = _page(client, "/apartment/apt-1", lang)
    assert json.dumps(short)[1:-1] in apt or short in apt          # розмітка квартири справді на сторінці
    for path in ("/llms.txt", "/llms-full.txt"):
        body = client.get(path).get_data(as_text=True)
        assert f"; {text}" in body                                 # у переліку зручностей
    full = client.get("/llms-full.txt").get_data(as_text=True)
    q, a = seo.power_faq(lang)
    assert full.count(f"**{q}**") == 1 and a in full               # питання раз, хоч воно в обох списках


def test_backup_power_makes_no_unverified_promises():
    """Факт один: резерв є, до 10 годин. Що саме від нього працює — не підтверджено."""
    banned = ("єдині", "завжди", "ніколи", "генератор", "без перебоїв", "не зникає", "інтернет", "опален",
              "плит", "замок", "only ones", "always", "never", "generator", "uninterrupt", "wi-fi", "wifi",
              "internet", "heating", "stove", "lock")
    for lang in ("ua", "en"):
        for key in ("backup_power", "backup_power_short", "backup_power_note", "backup_power_faq_q"):
            low = TRANSLATIONS[lang][key].lower()
            for word in banned:
                assert word not in low, (lang, key, word)


@pytest.mark.parametrize("path", PAGES)
def test_site_is_always_light(client, path):
    html = _page(client, path, "ua")
    assert '<meta name="color-scheme" content="only light">' in html
    assert '<meta name="darkreader-lock">' in html


def test_color_scheme_on_root_in_styles():
    css = open(os.path.join(os.path.dirname(__file__), "..", "static", "styles.css"), encoding="utf-8").read()
    assert ":root { color-scheme: only light; }" in css
    assert "prefers-color-scheme" not in css
