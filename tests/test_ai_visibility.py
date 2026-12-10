"""Видимість у ШІ-помічниках: /llms.txt, schema.org, текст без JavaScript, мовні адреси,
лічильник заходів роботів і звіт scripts/ai_report.py (лише читання бази)."""
import html as _html
import json
import os
import re
import sqlite3
import sys

import pytest

from config import Config
from translations import TRANSLATIONS, get_t

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))
import ai_report  # noqa: E402

ROOT = Config.SITE_URL.rstrip("/")
GPTBOT = "Mozilla/5.0 AppleWebKit/537.36 (KHTML, like Gecko; compatible; GPTBot/1.2; +https://openai.com/gptbot)"
CHROME = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0 Safari/537.36"


def _ld(page: str) -> list:
    return [json.loads(b) for b in
            re.findall(r'<script type="application/ld\+json">(.*?)</script>', page, re.S)]


def _text(page: str) -> str:
    """Те, що бачить робот без JavaScript: розмітка без <script>/<style> і тегів."""
    page = re.sub(r"<(script|style)\b.*?</\1>", " ", page, flags=re.S)
    return re.sub(r"\s+", " ", _html.unescape(re.sub(r"<[^>]+>", " ", page)))


# ---- /llms.txt -------------------------------------------------------------

@pytest.mark.parametrize("path", ["/llms.txt", "/llms-full.txt"])
def test_llms_txt_is_plain_text_with_facts_in_both_languages(client, mock_client, path):
    resp = client.get(path)
    assert resp.status_code == 200 and resp.mimetype == "text/plain"
    body = resp.get_data(as_text=True)
    lines = body.splitlines()
    assert lines[0] == "# Central Square Apartments" and lines[2].startswith("> ")
    for lang in ("ua", "en"):
        t = get_t(lang)
        for key in ("how_to_get_text", "rule_checkin", "rule_checkout", "backup_power",
                    "benefit4_desc", "checkin_step1_desc", "checkin_24_7"):
            assert t(key) in body, (lang, key)
    assert "WiFi" in body and "Джакузі" in body                       # зручності — з каталогу
    assert f"- [Апартаменти A]({ROOT}/apartment/apt-uuid-a):" in body
    assert f"({ROOT}/apartment/apt-uuid-a?lang=en)" in body
    assert "1490" in body and "1850" in body                          # ціна — число бек-офісу
    assert not re.search(r"\b(llms|faq|rule|checkin|site|apt)_[a-z0-9_]+\b", body)   # ключ без перекладу


def test_llms_full_adds_faq_and_descriptions(client, mock_client):
    short = client.get("/llms.txt").get_data(as_text=True)
    full = client.get("/llms-full.txt").get_data(as_text=True)
    assert f"({ROOT}/llms-full.txt)" in short and "## Optional" in short
    for lang in ("ua", "en"):
        t = get_t(lang)
        assert t("faq_q1") not in short
        assert f"**{t('faq_q1')}**" in full and t("faq_a5") in full
    assert "Тест опис" in full


def test_llms_price_changes_with_backoffice(client, mock_client):
    mock_client.apartments[0]["price"] = 2777
    assert "2777" in client.get("/llms.txt").get_data(as_text=True)


@pytest.mark.critical
def test_llms_txt_without_backoffice_is_static_part_not_500(client, mock_client, monkeypatch):
    def down(lang="ua"):
        raise RuntimeError("backoffice down")
    monkeypatch.setattr(mock_client, "list_apartments", down)
    resp = client.get("/llms.txt")
    assert resp.status_code == 200 and resp.headers["Cache-Control"] == "public, max-age=60"
    body = resp.get_data(as_text=True)
    assert get_t("ua")("how_to_get_text") in body and get_t("en")("rule_checkout") in body
    assert "/apartment/" not in body


def test_robots_keeps_llms_and_language_urls_open(client, mock_client):
    robots = client.get("/robots.txt").get_data(as_text=True)
    rules = [line.split(":", 1)[1].strip() for line in robots.splitlines() if line.startswith("Disallow:")]
    for url in ("/llms.txt", "/llms-full.txt", "/?lang=en", "/apartment/apt-uuid-a?lang=en"):
        assert not any(url.startswith(rule) for rule in rules), url


# ---- schema.org ------------------------------------------------------------

def test_home_structured_data(client, mock_client):
    mock_client.apartments[0]["photos"] = ["https://img.example.test/a1.webp", "/static/img/a2.webp"]
    nodes = {n["@type"]: n for n in _ld(client.get("/").get_data(as_text=True))}
    lodging = nodes["LodgingBusiness"]
    assert lodging["url"] == f"{ROOT}/" and lodging["checkinTime"] == "14:00" and lodging["checkoutTime"] == "11:00"
    assert lodging["address"]["streetAddress"] == "вул. Головна, 51"
    assert lodging["sameAs"] == ["https://instagram.com/Central_Square_CV"]
    assert lodging["image"] == [f"{ROOT}/static/img/hero.webp", "https://img.example.test/a1.webp"]
    names = [f["name"] for f in lodging["amenityFeature"]]
    assert names[:3] == ["WiFi", "Кухня", "Джакузі"]
    assert get_t("ua")("backup_power_short") in names and get_t("ua")("backup_power") in lodging["description"]
    assert lodging["numberOfRooms"] == 2
    assert [p["@id"] for p in lodging["containsPlace"]] == [
        f"{ROOT}/apartment/apt-uuid-a#place", f"{ROOT}/apartment/apt-uuid-b#place"]
    assert "aggregateRating" not in lodging and "review" not in lodging


def test_home_faq_markup_is_the_faq_guest_sees(client, mock_client):
    page = client.get("/").get_data(as_text=True)
    faq = next(n for n in _ld(page) if n["@type"] == "FAQPage")
    text = _text(page)
    assert len(faq["mainEntity"]) == 6          # п'ять питань і питання про світло
    for item in faq["mainEntity"]:
        assert item["@type"] == "Question"
        assert item["name"] in text and item["acceptedAnswer"]["text"] in text


def test_apartment_structured_data_has_occupancy_amenities_images(client, mock_client):
    mock_client.apartments[0]["photos"] = ["https://img.example.test/a1.webp"]
    page = client.get("/apartment/apt-uuid-a").get_data(as_text=True)
    place = _ld(page)[0]["@graph"][0]
    assert place["@type"] == ["Apartment", "Accommodation"]
    assert place["occupancy"]["maxValue"] == 4 and place["image"] == ["https://img.example.test/a1.webp"]
    names = [f["name"] for f in place["amenityFeature"]]
    assert names[:2] == ["WiFi", "Кухня"] and get_t("ua")("backup_power_short") in names
    assert "floorSize" not in place and "aggregateRating" not in place   # у даних нема — не вигадуємо


def test_structured_data_survives_markup_in_backoffice_text(client, mock_client):
    """Текст бек-офісу з </script> не має закрити блок розмітки (| tojson)."""
    mock_client.apartments[0]["description"] = 'Опис </script><script>alert(1)</script> "лапки"'
    page = client.get("/apartment/apt-uuid-a").get_data(as_text=True)
    assert "<script>alert(1)</script>" not in page
    assert "alert(1)" in _ld(page)[0]["@graph"][0]["description"]


# ---- текст без JavaScript --------------------------------------------------

@pytest.mark.critical
@pytest.mark.parametrize("path", ["/", "/apartment/apt-uuid-a"])
def test_page_text_without_javascript_has_the_main_facts(client, mock_client, path):
    t = get_t("ua")
    text = _text(client.get(path).get_data(as_text=True))
    for needle in ("Головна, 51", t("up_to_guests").replace("{n}", "4"), "WiFi", t("backup_power"),
                   t("rule_checkin"), t("rule_checkout"), t("book_now")):
        assert needle in text, needle
    assert ("Visa" in text) and ("Mono" in text)                      # спосіб оплати броні


# ---- англійська за постійною адресою --------------------------------------

def _links(page: str) -> dict:
    return dict(re.findall(r'<link rel="alternate" hreflang="([^"]+)" href="([^"]+)">', page))


@pytest.mark.parametrize("path", ["/", "/apartment/apt-uuid-a"])
def test_english_page_has_permanent_url_canonical_and_hreflang(client, mock_client, path):
    want = {"uk": f"{ROOT}{path}", "en": f"{ROOT}{path}?lang=en", "x-default": f"{ROOT}{path}"}
    ua = client.get(path).get_data(as_text=True)
    assert f'<link rel="canonical" href="{ROOT}{path}">' in ua and _links(ua) == want
    assert '<html lang="uk">' in ua
    en = client.get(f"{path}?lang=en").get_data(as_text=True)
    assert f'<link rel="canonical" href="{ROOT}{path}?lang=en">' in en and _links(en) == want
    assert '<html lang="en">' in en and TRANSLATIONS["en"]["rule_checkout"] in _text(en)
    assert "Чернівці" not in re.search(r"<title>(.*?)</title>", en, re.S).group(1)


def test_english_home_markup_is_english(client, mock_client):
    nodes = {n["@type"]: n for n in _ld(client.get("/?lang=en").get_data(as_text=True))}
    assert nodes["LodgingBusiness"]["address"]["streetAddress"] == "51 Holovna St"
    assert nodes["LodgingBusiness"]["url"] == f"{ROOT}/?lang=en"
    assert nodes["FAQPage"]["mainEntity"][0]["name"] == TRANSLATIONS["en"]["faq_q1"]


def test_lang_param_is_ignored_where_it_is_not_a_page_language(client, mock_client):
    client.get("/sitemap.xml?lang=en")
    client.get("/?lang=xx")
    assert '<html lang="uk">' in client.get("/").get_data(as_text=True)
    page = client.get("/booking-confirmed?booking_id=test1234").get_data(as_text=True)
    assert _links(page) == {} and f'<link rel="canonical" href="{ROOT}/booking-confirmed">' in page


def test_sitemap_lists_both_languages(client, mock_client):
    sitemap = client.get("/sitemap.xml").get_data(as_text=True)
    locs = re.findall(r"<loc>([^<]+)</loc>", sitemap)
    assert locs[:6] == [f"{ROOT}/", f"{ROOT}/?lang=en",
                        f"{ROOT}/chernivtsi", f"{ROOT}/chernivtsi?lang=en",
                        f"{ROOT}/apartment/apt-uuid-a", f"{ROOT}/apartment/apt-uuid-a?lang=en"]
    assert sitemap.count('hreflang="x-default"') == len(locs) == 8


# ---- лічильник і звіт ------------------------------------------------------

@pytest.fixture
def stats_db(tmp_path, monkeypatch):
    db = str(tmp_path / "stats.sqlite")
    monkeypatch.setattr(Config, "ANALYTICS_DB", db)
    return db


def _hits(db: str) -> dict:
    con = sqlite3.connect(db)
    try:
        return {(bot, kind): n for bot, kind, n in con.execute("SELECT bot, kind, n FROM ai_hits")}
    finally:
        con.close()


def test_ai_bot_visits_are_counted_by_name_and_kind(client, mock_client, stats_db):
    for path in ("/", "/apartment/apt-uuid-a", "/llms.txt", "/robots.txt"):
        client.get(path, headers={"User-Agent": GPTBOT})
    client.get("/", headers={"User-Agent": "Mozilla/5.0 (compatible; ClaudeBot/1.0; +claudebot@anthropic.com)"})
    client.get("/", headers={"User-Agent": CHROME})                    # гість — не рахується
    client.get("/apartment/nope", headers={"User-Agent": GPTBOT})      # 404 — не рахується
    assert _hits(stats_db) == {("GPTBot", "page"): 2, ("GPTBot", "llms"): 1,
                               ("GPTBot", "service"): 1, ("ClaudeBot", "page"): 1}


def test_ai_bot_counter_is_off_without_stats_db(client, mock_client, monkeypatch):
    monkeypatch.setattr(Config, "ANALYTICS_DB", "")
    assert client.get("/", headers={"User-Agent": GPTBOT}).status_code == 200


def test_ai_bot_counter_failure_does_not_break_the_page(client, mock_client, monkeypatch, tmp_path, caplog):
    monkeypatch.setattr(Config, "ANALYTICS_DB", str(tmp_path / "no-such-dir" / "stats.sqlite"))
    assert client.get("/", headers={"User-Agent": GPTBOT}).status_code == 200
    assert "ai_hit_store_failed err=OperationalError" in caplog.text


def test_ai_report_counts_bots_and_guests_and_only_reads(client, mock_client, stats_db, capsys):
    from analytics import store
    client.get("/", headers={"User-Agent": GPTBOT})
    con = store.connect()
    with con:
        for sid, ref, src, interacted, bot in (
                ("s1", "chatgpt.com", "", 1, 0), ("s2", "", "chatgpt.com", 0, 0),
                ("s3", "www.perplexity.ai", "", 1, 0), ("s4", "google.com", "", 1, 0),
                ("s5", "claude.ai", "", 1, 1), ("s6", "notchatgpt.com", "", 1, 0)):
            con.execute("INSERT INTO sessions(sid, day, first_ts, last_ts, ref, utm_source, interacted, bot) "
                        "VALUES (?,?,?,?,?,?,?,?)", (sid, store.day_of(__import__("time").time()), 1, 1,
                                                     ref, src, interacted, bot))
    con.close()
    before = os.stat(stats_db).st_mtime_ns
    assert ai_report.main(["--days", "7", "--db", stats_db]) == 0
    out = capsys.readouterr().out
    assert "| GPTBot | 1 | 0 | 0 | 0 | 0 | 1 |" in out and "| ClaudeBot | 0 | 0 | 0 | 0 | 0 | 0 |" in out
    assert "| ChatGPT | chatgpt.com | 2 | 1 |" in out
    assert "| Perplexity | perplexity.ai | 1 | 1 |" in out
    assert "| Claude | claude.ai | 0 | 0 |" in out                     # бот — не гість
    assert "Всего гостей от ИИ: 3" in out
    assert os.stat(stats_db).st_mtime_ns == before


def test_ai_report_on_db_without_counter_table_says_so(tmp_path, capsys):
    db = str(tmp_path / "old.sqlite")
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE sessions (sid TEXT, day TEXT, ref TEXT, utm_source TEXT, interacted INTEGER, bot INTEGER)")
    con.commit()
    con.close()
    assert ai_report.main(["--db", db]) == 0
    assert "счётчика в базе ещё нет" in capsys.readouterr().out
    con = sqlite3.connect(db)
    assert [r[0] for r in con.execute("SELECT name FROM sqlite_master")] == ["sessions"]
    con.close()
    assert ai_report.main(["--db", str(tmp_path / "missing.sqlite")]) == 2
