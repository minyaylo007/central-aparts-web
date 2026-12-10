"""Сторінка міста /chernivtsi: де ми, як дістатися, що поруч — ua і en, розмітка, sitemap, llms."""
import html as _html
import json
import re

import pytest

import seo
from config import Config
from translations import TRANSLATIONS, get_t

ROOT = Config.SITE_URL.rstrip("/")
CITY_KEYS = [k for k in TRANSLATIONS["ua"] if k.startswith("city_")]


def _ld(page: str) -> list:
    return [json.loads(m) for m in
            re.findall(r'<script type="application/ld\+json">(.*?)</script>', page, re.S)]


def _text(page: str) -> str:
    body = re.sub(r"<(script|style)\b.*?</\1>", " ", page, flags=re.S)
    return re.sub(r"\s+", " ", _html.unescape(re.sub(r"<[^>]+>", " ", body)))


@pytest.mark.critical
@pytest.mark.parametrize("path,lang", [("/chernivtsi", "ua"), ("/chernivtsi?lang=en", "en")])
def test_city_page_answers_where_how_and_what_is_near_without_javascript(client, path, lang):
    r = client.get(path)
    assert r.status_code == 200
    page = r.get_data(as_text=True)
    text, t = _text(page), get_t(lang)
    for key in ("city_h1", "city_where_text", "city_train_text", "city_road_text",
                "city_sight1_name", "city_sight2_text", "city_sight6_text", "city_faq_q5", "city_faq_a5"):
        assert t(key) in text, key
    assert f'<html lang="{seo.HREFLANG[lang]}"' in page
    assert not re.search(r"\bcity_[a-z0-9_]+\b", text)           # неперекладений ключ не світиться


def test_city_page_lives_without_backoffice(client, mock_client, monkeypatch):
    def boom(*a, **k):
        raise AssertionError("сторінка міста не має ходити в бек-офіс")
    monkeypatch.setattr(mock_client, "list_apartments", boom)
    assert client.get("/chernivtsi").status_code == 200


@pytest.mark.parametrize("path,home", [("/chernivtsi", "/"), ("/chernivtsi?lang=en", "/?lang=en")])
def test_city_page_has_exactly_one_button_to_dates(client, path, home):
    page = client.get(path).get_data(as_text=True)
    main = page.split('data-testid="city-page"', 1)[1].split("<footer", 1)[0]
    buttons = re.findall(r'<a [^>]*class="[^"]*\bbtn-[a-z]+\b[^"]*"[^>]*>', main)
    assert len(buttons) == 1 and f'href="{home}"' in buttons[0]
    assert "<form" not in main and "<button" not in main


@pytest.mark.parametrize("path,lang", [("/chernivtsi", "ua"), ("/chernivtsi?lang=en", "en")])
def test_city_structured_data_is_destination_and_the_faq_guest_sees(client, path, lang):
    page = client.get(path).get_data(as_text=True)
    nodes = {n["@type"]: n for n in _ld(page)}
    assert set(nodes) == {"TouristDestination", "FAQPage"}
    dest, text, t = nodes["TouristDestination"], _text(page), get_t(lang)
    assert dest["name"] == t("city_name") and dest["url"] == seo.lang_url("/chernivtsi", lang)
    assert dest["containsPlace"]["@id"] == f"{ROOT}/#lodging"
    assert dest["containsPlace"]["address"]["streetAddress"]
    assert len(dest["includesAttraction"]) == len(seo.CITY_NEAR + seo.CITY_MORE)
    for a in dest["includesAttraction"]:                          # у розмітці лише те, що бачить гість
        assert a["name"] in text and a["description"] in text
    assert "geo" not in dest and "aggregateRating" not in json.dumps(dest)
    faq = nodes["FAQPage"]["mainEntity"]
    assert len(faq) == seo.CITY_FAQ_COUNT + 1               # і питання про світло під час відключень
    for q in faq:
        assert q["name"] in text and q["acceptedAnswer"]["text"] in text


def test_city_page_has_canonical_and_hreflang_for_both_languages(client):
    for path, canonical in (("/chernivtsi", f"{ROOT}/chernivtsi"),
                            ("/chernivtsi?lang=en", f"{ROOT}/chernivtsi?lang=en")):
        page = client.get(path).get_data(as_text=True)
        assert f'<link rel="canonical" href="{canonical}">' in page
        assert f'hreflang="uk" href="{ROOT}/chernivtsi"' in page
        assert f'hreflang="en" href="{ROOT}/chernivtsi?lang=en"' in page


def test_city_page_is_in_llms_txt_in_both_languages(client, mock_client):
    body = client.get("/llms.txt").get_data(as_text=True)
    assert f"]({ROOT}/chernivtsi):" in body and f"]({ROOT}/chernivtsi?lang=en):" in body
    full = client.get("/llms-full.txt").get_data(as_text=True)
    for lang in ("ua", "en"):
        t = get_t(lang)
        assert t("city_road_text") in full and t("city_faq_a5") in full and t("city_sight7_text") in full


@pytest.mark.parametrize("path,href", [("/", "/chernivtsi"), ("/?lang=en", "/chernivtsi?lang=en")])
def test_home_links_to_city_page_once_in_the_footer(client, mock_client, path, href):
    page = client.get(path).get_data(as_text=True)
    assert len(re.findall(r'href="/chernivtsi[^"]*"', page)) == 1
    assert f'href="{href}"' in page.split("<footer", 1)[1]


def test_city_strings_exist_in_both_languages_and_english_has_no_cyrillic():
    assert CITY_KEYS and set(CITY_KEYS) <= set(TRANSLATIONS["en"])
    for key in CITY_KEYS:
        assert TRANSLATIONS["ua"][key].strip() and TRANSLATIONS["en"][key].strip(), key
        assert not re.search(r"[А-Яа-яІіЇїЄєҐґ]", TRANSLATIONS["en"][key]), key


def test_city_page_states_no_walking_minutes_or_distances():
    """Хвилин пішки й кілометрів на сторінці нема: їх ніхто не міряв по карті."""
    for lang in ("ua", "en"):
        for key in CITY_KEYS:
            assert not re.search(r"\d+\s*(хв|км|м\b|min|km|metres|meters|minutes)", TRANSLATIONS[lang][key]), key
