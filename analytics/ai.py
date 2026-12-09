"""Видимість у ШІ-помічниках: хто з роботів заходив і хто з гостей прийшов від них.

Імена роботів і сайтів-джерел — лише тут: їх бере лічильник заходів (app.count_ai_bot) і
звіт scripts/ai_report.py. Додати робота — один рядок в AI_BOTS.
У базу йде лише число: день, імʼя робота, вид сторінки. Ні адреси, ні User-Agent.
"""
import logging
import sqlite3
import time

from analytics import store

logger = logging.getLogger(__name__)

# (імʼя у звіті, підрядок User-Agent у нижньому регістрі). Порядок — для звіту.
AI_BOTS = (
    ("GPTBot", "gptbot"),                    # OpenAI: навчання
    ("OAI-SearchBot", "oai-searchbot"),      # OpenAI: пошук ChatGPT
    ("ChatGPT-User", "chatgpt-user"),        # ChatGPT відкриває сторінку на запит людини
    ("ClaudeBot", "claudebot"),              # Anthropic: навчання
    ("Claude-SearchBot", "claude-searchbot"),
    ("Claude-User", "claude-user"),
    ("PerplexityBot", "perplexitybot"),
    ("Perplexity-User", "perplexity-user"),
    ("Google-Extended", "google-extended"),  # слово для robots.txt; у User-Agent зазвичай не приходить
    ("Googlebot", "googlebot"),              # індекс Google — з нього відповідає Gemini
    ("bingbot", "bingbot"),                  # індекс Bing — з нього відповідають Copilot і ChatGPT
    ("Applebot", "applebot"),
    ("Amazonbot", "amazonbot"),
    ("meta-externalagent", "meta-externalagent"),
    ("DuckAssistBot", "duckassistbot"),
    ("MistralAI-User", "mistralai-user"),
    ("CCBot", "ccbot"),                      # Common Crawl — звідти беруть тексти для навчання
    ("Bytespider", "bytespider"),
)

# (назва у звіті, домен реферера, значення utm_source). Гість «від ШІ» — реферер на цьому
# домені (або піддомені) чи utm_source, що дорівнює домену або короткому імені.
AI_REFERRERS = (
    ("ChatGPT", "chatgpt.com", ("chatgpt.com", "chatgpt", "openai")),
    ("Perplexity", "perplexity.ai", ("perplexity.ai", "perplexity")),
    ("Gemini", "gemini.google.com", ("gemini.google.com", "gemini")),
    ("Claude", "claude.ai", ("claude.ai", "claude")),
    ("Grok", "grok.com", ("grok.com", "grok")),
    ("Copilot", "copilot.microsoft.com", ("copilot.microsoft.com", "copilot")),
)

_KINDS = {"home": "page", "apartment_detail": "page", "city": "city",
          "llms_txt": "llms", "llms_full_txt": "llms",
          "robots_txt": "service", "sitemap_xml": "service"}


def bot_name(ua: str | None) -> str | None:
    low = (ua or "").lower()
    return next((name for name, needle in AI_BOTS if needle in low), None) if low else None


def kind_of(endpoint: str | None) -> str:
    """page — головна й квартира, city — сторінка міста /chernivtsi, llms — /llms*.txt,
    service — robots і sitemap, other — решта."""
    return _KINDS.get(endpoint or "", "other")


def referrer_name(ref: str | None, utm_source: str | None) -> str | None:
    host, src = (ref or "").lower(), (utm_source or "").lower()
    for name, domain, sources in AI_REFERRERS:
        if host == domain or host.endswith("." + domain) or src in sources:
            return name
    return None


def record_hit(bot: str, kind: str) -> None:
    """+1 заходу робота за сьогодні. База вимкнена — нічого; збій запису гостю не видно."""
    if not store.enabled():
        return
    try:
        con = store.connect()
        try:
            with con:
                con.execute("INSERT INTO ai_hits(day, bot, kind, n) VALUES (?,?,?,1) "
                            "ON CONFLICT(day, bot, kind) DO UPDATE SET n = n + 1",
                            (store.day_of(time.time()), bot, kind))
        finally:
            con.close()
    except sqlite3.Error as e:
        logger.warning("ai_hit_store_failed err=%s", type(e).__name__)
