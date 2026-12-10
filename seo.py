"""
Те, що читають пошуковики й ШІ-помічники: schema.org (JSON-LD), /llms.txt і мовні адреси.

Правило одне: тут лише факти, які гість уже бачить на сайті, — рядки з translations.py і дані
каталогу бек-офісу (назва, опис, зручності, фото, ціна за ніч). Нових обіцянок, рейтингу в
розмітці й чисел «з голови» тут нема: оцінка Booking на сторінці показана, але в schema.org
чужий рейтинг не ставимо — джерело цього не дозволяє.
"""
from config import Config
from translations import get_t, SUPPORTED_LANGS, DEFAULT_LANG

BRAND = "Central Square Apartments"
PHONE = "+380502648312"
INSTAGRAM = "https://instagram.com/Central_Square_CV"   # той самий адрес, що у футері
GEO = {"@type": "GeoCoordinates", "latitude": 48.2908, "longitude": 25.9344}
CHECKIN_TIME, CHECKOUT_TIME = "14:00", "11:00"           # ті самі, що в rule_checkin / rule_checkout
FAQ_COUNT = 5                                            # faq_q1..5 / faq_a1..5 у translations.py
HREFLANG = {"ua": "uk", "en": "en"}
# сторінки з постійною адресою для кожної мови: /шлях (ua) і /шлях?lang=en
LANG_ENDPOINTS = ("home", "apartment_detail", "city")
CITY_PATH = "/chernivtsi"                                # сторінка-відповідь: де ми, як дістатися, що поруч
CITY_FAQ_COUNT = 5                                       # city_faq_q1..5 / city_faq_a1..5
CITY_NEAR = (1, 2, 3)                                    # city_sight<N>_*: поруч пішки (площа, Кобилянської)
CITY_MORE = (4, 5, 6, 7)                                 # решта міста — без відстаней: їх не міряли


def _root() -> str:
    return Config.SITE_URL.rstrip("/")


def lang_url(path: str, lang: str) -> str:
    """Постійна адреса сторінки мовою lang: українська — сам шлях, інша — ?lang=<код>."""
    return f"{_root()}{path}" + ("" if lang == DEFAULT_LANG else f"?lang={lang}")


def page_links(endpoint: str | None, path: str, lang: str) -> dict:
    """canonical і hreflang для <head>. Мовні адреси — лише в головної й квартири; решта
    сторінок (подяка, помилки) канонічна за шляхом, як і раніше."""
    if endpoint not in LANG_ENDPOINTS:
        return {"canonical": f"{_root()}{path}", "alternates": []}
    alternates = [(HREFLANG[code], lang_url(path, code)) for code in SUPPORTED_LANGS]
    alternates.append(("x-default", lang_url(path, DEFAULT_LANG)))
    return {"canonical": lang_url(path, lang), "alternates": alternates}


def faq(lang: str) -> list:
    """Питання-відповіді головної: той самий список бачить гість і отримує FAQPage."""
    t = get_t(lang)
    return [(t(f"faq_q{i}"), t(f"faq_a{i}")) for i in range(1, FAQ_COUNT + 1)] + [power_faq(lang)]


def power_faq(lang: str) -> tuple:
    """Питання про світло під час відключень — одне й те саме на головній і на сторінці міста.
    Відповідь складена з єдиної фрази і пояснення: окремого тексту, який міг би розійтися, нема."""
    t = get_t(lang)
    return t("backup_power_faq_q"), f"{t('backup_power')}. {t('backup_power_note')}"


def amenities(apartments: list, lang: str, power: str = "backup_power") -> list:
    """Зручності будинку: зручності квартир з каталогу (без повторів, у порядку каталогу),
    далі самостійний заїзд і резервне живлення — тими самими рядками, що на сторінці.
    power — ключ рядка про резерв: повна фраза для тексту (/llms.txt), коротка — для назви
    в розмітці (amenityFeature.name)."""
    t = get_t(lang)
    out = []
    for name in [a for apt in apartments for a in (apt.get("amenities") or [])] + \
                [t("checkin_24_7"), t(power)]:
        if name and name not in out:
            out.append(str(name))
    return out


def _features(names: list) -> list:
    return [{"@type": "LocationFeatureSpecification", "name": n, "value": True} for n in names]


def _address(lang: str) -> dict:
    t = get_t(lang)
    return {"@type": "PostalAddress", "streetAddress": t("street_address"),
            "addressLocality": t("city_name"), "addressCountry": "UA"}


def _photos(apt: dict) -> list:
    root = _root()
    return [f"{root}{p}" if str(p).startswith("/") else str(p) for p in (apt.get("photos") or []) if p]


def _apt_name(apt: dict) -> str:
    return str(apt.get("name") or apt.get("code") or "")


def _occupancy(guests_max: int) -> dict:
    return {"@type": "QuantitativeValue", "minValue": 1, "maxValue": guests_max, "unitText": "guests"}


def home_ld(apartments: list, lang: str, guests_max: int) -> list:
    """LodgingBusiness + FAQPage головної."""
    t = get_t(lang)
    root = _root()
    lodging = {
        "@context": "https://schema.org",
        "@type": "LodgingBusiness",
        "@id": f"{root}/#lodging",
        "name": BRAND,
        "description": f"{t('about_text')} {t('backup_power')}.",
        "url": lang_url("/", lang),
        "sameAs": [INSTAGRAM],
        "image": [f"{root}/static/img/hero.webp"] + [p for a in apartments for p in _photos(a)[:1]],
        "telephone": PHONE,
        "email": t("contact_email_addr"),
        "address": _address(lang),
        "geo": GEO,
        "priceRange": "₴₴",
        "currenciesAccepted": "UAH",
        "checkinTime": CHECKIN_TIME,
        "checkoutTime": CHECKOUT_TIME,
        "petsAllowed": t("rule_pets"),
        "amenityFeature": _features(amenities(apartments, lang, "backup_power_short")),
    }
    if apartments:
        lodging["numberOfRooms"] = len(apartments)
        lodging["containsPlace"] = [
            {"@type": "Apartment", "@id": f"{root}/apartment/{a.get('id')}#place",
             "name": _apt_name(a), "url": lang_url(f"/apartment/{a.get('id')}", lang),
             "occupancy": _occupancy(guests_max)}
            for a in apartments]
    return [lodging, _faq_ld(f"{root}/#faq", faq(lang), lang)]


def _faq_ld(node_id: str, pairs: list, lang: str) -> dict:
    return {
        "@context": "https://schema.org",
        "@type": "FAQPage",
        "@id": node_id,
        "inLanguage": HREFLANG.get(lang, "uk"),
        "mainEntity": [{"@type": "Question", "name": q,
                        "acceptedAnswer": {"@type": "Answer", "text": a}} for q, a in pairs],
    }


# ---------------------------------------------------------------------------
# Сторінка міста /chernivtsi — ті самі рядки бачить гість, отримує розмітка і /llms-full.txt
# ---------------------------------------------------------------------------

def city_faq(lang: str) -> list:
    t = get_t(lang)
    return [(t(f"city_faq_q{i}"), t(f"city_faq_a{i}")) for i in range(1, CITY_FAQ_COUNT + 1)] + \
        [power_faq(lang)]


def city_sights(lang: str, numbers: tuple) -> list:
    """Пари (назва, одне речення). Факти — зі scripts/ig_rubrics.json, де в кожного два джерела."""
    t = get_t(lang)
    return [(t(f"city_sight{i}_name"), t(f"city_sight{i}_text")) for i in numbers]


def city_ld(lang: str) -> list:
    """TouristDestination (місто з памʼятками й нашим будинком у ньому) + FAQPage сторінки міста.
    Координат міста, відстаней і рейтингів тут нема: їх ніхто не міряв."""
    t = get_t(lang)
    root = _root()
    destination = {
        "@context": "https://schema.org",
        "@type": "TouristDestination",
        "@id": f"{root}{CITY_PATH}#destination",
        "name": t("city_name"),
        "description": t("city_about"),
        "url": lang_url(CITY_PATH, lang),
        "inLanguage": HREFLANG.get(lang, "uk"),
        "address": {"@type": "PostalAddress", "addressLocality": t("city_name"), "addressCountry": "UA"},
        "includesAttraction": [{"@type": "TouristAttraction", "name": name, "description": text}
                               for name, text in city_sights(lang, CITY_NEAR + CITY_MORE)],
        "containsPlace": {"@type": "LodgingBusiness", "@id": f"{root}/#lodging", "name": BRAND,
                          "url": lang_url("/", lang), "address": _address(lang), "geo": GEO},
    }
    return [destination, _faq_ld(f"{root}{CITY_PATH}#faq", city_faq(lang), lang)]


def apartment_ld(apt: dict, lang: str, guests_max: int) -> dict:
    """Квартира — місце (Apartment) у будинку LodgingBusiness з головної, а ціна «від» — Offer.
    Наявність не заявляємо: вона залежить від дат, а «InStock завжди» — неправда.
    Площі (floorSize) і кількості кімнат у даних каталогу нема — не вигадуємо."""
    t = get_t(lang)
    root = _root()
    url = f"{root}/apartment/{apt.get('id')}"
    description = str(apt.get("description") or t("apt_default_desc1"))
    place = {
        "@type": ["Apartment", "Accommodation"],
        "@id": f"{url}#place",
        "name": _apt_name(apt),
        "description": description,
        "url": lang_url(f"/apartment/{apt.get('id')}", lang),
        "image": _photos(apt),
        "address": _address(lang),
        "geo": GEO,
        "occupancy": _occupancy(guests_max),
        "amenityFeature": _features(amenities([apt], lang, "backup_power_short")),
        "containedInPlace": {"@id": f"{root}/#lodging"},
    }
    product = {
        "@type": "Product",
        "@id": f"{url}#offer",
        "name": _apt_name(apt),
        "sku": str(apt.get("id")),
        "brand": {"@type": "Brand", "name": BRAND},
        "description": description,
        "image": _photos(apt),
        "offers": {"@type": "Offer", "price": int(apt.get("price") or 0),
                   "priceCurrency": "UAH", "url": url},
    }
    return {"@context": "https://schema.org", "@graph": [place, product]}


# ---------------------------------------------------------------------------
# /llms.txt і /llms-full.txt — https://llmstxt.org: заголовок, короткий опис, розділи з посиланнями
# ---------------------------------------------------------------------------

def _facts(lang: str, apartments: list, guests_max: int) -> list:
    """Пари (підпис, текст) — усе з рядків сайту й каталогу."""
    t = get_t(lang)
    rows = [
        (t("llms_what"), t("about_text")),
        (t("address_label"), t("how_to_get_text")),
    ]
    if apartments:
        rows.append((t("apartments"), t("llms_capacity").replace("{n}", str(len(apartments)))
                     .replace("{g}", str(guests_max))))
    rows += [
        (t("llms_amenities"), "; ".join(amenities(apartments, lang))),
        (t("llms_stay"), f"{t('rule_checkin')}. {t('rule_checkout')}. {t('checkin_step3_desc')}."),
        (t("llms_booking"), f"{t('checkin_step1_desc')}. {t('checkin_step2_desc')}."),
        (t("llms_payment"), f"{t('benefit4_desc')}. {t('footer_pay_desc')}"),
        (t("rules_title"), "; ".join(t(k) for k in ("rule_no_smoking", "rule_no_parties",
                                                    "rule_quiet", "rule_pets"))),
        (t("reviews_title"), t("reviews_subtitle")),
        (t("contacts"), f"{PHONE}, {t('contact_email_addr')}, Telegram @minyaylo, Instagram @Central_Square_CV"),
    ]
    return rows


def _apartment_line(apt: dict, lang: str) -> str:
    """Рядок-посилання на квартиру. Ціна — число з каталогу бек-офісу, не константа."""
    t = get_t(lang)
    note = t("llms_price_note")
    price = int(apt.get("price") or 0)
    if price:
        note = f"{t('from')} {price} {t('uah')} {t('per_night')}; {note}"
    return f"- [{_apt_name(apt)}]({lang_url('/apartment/' + str(apt.get('id')), lang)}): {note}"


def llms_txt(catalog: dict, guests_max: int, full: bool = False) -> str:
    """catalog — {мова: список квартир}; порожній список = каталог недоступний, тоді
    віддаємо статичну частину без переліку квартир. full — ще описи квартир і питання-відповіді."""
    en, ua = get_t("en"), get_t("ua")
    root = _root()
    out = [f"# {BRAND}", "",
           f"> {en('llms_summary')}", ">", f"> {ua('llms_summary')}", ""]
    for lang in ("en", "ua"):
        t = get_t(lang)
        apartments = catalog.get(lang) or []
        out += [f"**{t('llms_lang_name')}**", ""]
        out += [f"- {label}: {text}" for label, text in _facts(lang, apartments, guests_max) if text]
        out.append("")
    for lang in ("en", "ua"):
        t = get_t(lang)
        apartments = catalog.get(lang) or []
        out += [f"## {t('llms_h_pages')}", "",
                f"- [{t('llms_home_link')}]({lang_url('/', lang)}): {t('footer_tagline')}"]
        out += [_apartment_line(a, lang) for a in apartments]
        out += [f"- [{t('city_llms_link')}]({lang_url(CITY_PATH, lang)}): {t('city_where_text')}", ""]
    if not full:
        out += ["## Optional", "",
                f"- [llms-full.txt]({root}/llms-full.txt): {en('llms_full_note')}", ""]
        return "\n".join(out)
    for lang in ("en", "ua"):
        t = get_t(lang)
        for apt in catalog.get(lang) or []:
            out += [f"## {_apt_name(apt)} ({t('llms_lang_name')})", "",
                    str(apt.get("description") or t("apt_default_desc1")), ""]
            own = [str(a) for a in (apt.get("amenities") or []) if a]
            if own:
                out += [f"{t('llms_amenities')}: {'; '.join(own)}.", ""]
            out += [f"{t('llms_capacity_one').replace('{g}', str(guests_max))}", ""]
        out += [f"## {t('faq_title')}", ""]
        for q, a in dict(faq(lang) + city_faq(lang)).items():   # питання про світло — в обох списках, тут раз
            out += [f"**{q}**", "", a, ""]
        out += [f"## {t('city_route_title')}", "", t("city_train_text"), "", t("city_road_text"), "",
                f"## {t('city_near_title')}", ""]
        out += [f"- {name}: {text}" for name, text in city_sights(lang, CITY_NEAR)]
        out += ["", f"## {t('city_more_title')}", "", t("city_about"), ""]
        out += [f"- {name}: {text}" for name, text in city_sights(lang, CITY_MORE)]
        out.append("")
    return "\n".join(out)
