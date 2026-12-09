#!/usr/bin/env python3
"""Повідомити пошуковикам адреси сайту за протоколом IndexNow
(https://www.indexnow.org/documentation): Bing, Yandex, Seznam, Naver та інші учасники
діляться отриманим між собою, тож досить одного запиту на спільну адресу api.indexnow.org.

Запуск (з оточенням сайту — там SITE_URL і INDEXNOW_KEY):
    .venv/bin/python scripts/indexnow_ping.py            # нічого не шле: друкує адреси
    .venv/bin/python scripts/indexnow_ping.py --send     # один POST з усіма адресами

Адреси — <loc> із sitemap.xml канонічного хоста (Config.SITE_URL); чужий хост у карті
відкидається (протокол відповів би 422). Ключ береться з INDEXNOW_KEY і в вивід не
потрапляє; пошуковик перевіряє його за файлом <SITE_URL>/<ключ>.txt, який віддає сам сайт.

Коди відповіді за протоколом: 200 — прийнято; 202 — прийнято, ключ ще перевіряється;
400 — невірний формат; 403 — ключ не підтверджено (файла нема або в ньому інше);
422 — адреси не цього хоста або ключ не за схемою; 429 — надто часто.
Код виходу: 0 — список надруковано або відповідь 200 / 202; 1 — інша відповідь чи збій
мережі; 2 — нема чого або нема чим слати (карта не читається, порожня, ключ не заданий).
"""
import argparse
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from config import Config, indexnow_key  # noqa: E402

ENDPOINT = "https://api.indexnow.org/indexnow"
MAX_URLS = 10000                      # межа протоколу на один POST
TIMEOUT_S = 20
USER_AGENT = "indexnow-ping/1.0"
_LOC = "{http://www.sitemaps.org/schemas/sitemap/0.9}loc"


def _open(req):
    return urllib.request.urlopen(req, timeout=TIMEOUT_S)  # noqa: S310 — адреси лише https, свої


def sitemap_urls(site_url: str) -> list:
    """Адреси з <loc> карти сайту: лише свого хоста, без повторів, у порядку карти."""
    root = site_url.rstrip("/")
    host = urllib.parse.urlsplit(root).netloc
    req = urllib.request.Request(f"{root}/sitemap.xml", headers={"User-Agent": USER_AGENT})
    with _open(req) as resp:
        tree = ET.fromstring(resp.read())
    urls = []
    for loc in tree.iter(_LOC):
        url = (loc.text or "").strip()
        if urllib.parse.urlsplit(url).netloc == host and url not in urls:
            urls.append(url)
    return urls


def send(site_url: str, key: str, urls: list) -> int:
    """Один POST за протоколом; повертає код відповіді (і для 4xx / 5xx)."""
    body = json.dumps({"host": urllib.parse.urlsplit(site_url).netloc, "key": key,
                       "urlList": urls}).encode("utf-8")
    req = urllib.request.Request(ENDPOINT, data=body, method="POST", headers={
        "Content-Type": "application/json; charset=utf-8", "User-Agent": USER_AGENT})
    try:
        with _open(req) as resp:
            return resp.status
    except urllib.error.HTTPError as e:
        return e.code


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Повідомити пошуковикам адреси з sitemap.xml (IndexNow)")
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true",
                      help="нічого не слати, надрукувати адреси (так і без опцій)")
    mode.add_argument("--send", action="store_true", help="надіслати адреси одним запитом")
    args = ap.parse_args(argv)

    site_url = Config.SITE_URL.rstrip("/")
    key = indexnow_key()
    try:
        urls = sitemap_urls(site_url)
    except (OSError, ET.ParseError) as e:
        print(f"помилка: карта сайту {site_url}/sitemap.xml не читається ({type(e).__name__})")
        return 2
    print(f"адрес у карті сайту: {len(urls)}")
    if not urls:
        print("помилка: у карті нема адрес цього хоста — слати нічого")
        return 2

    if not args.send:
        for url in urls:
            print(url)
        print("ключ: " + ("заданий" if key else "не заданий або не за форматом (INDEXNOW_KEY)"))
        print("нічого не надіслано; надіслати — з опцією --send")
        return 0

    if not key:
        print("помилка: INDEXNOW_KEY не заданий або не за форматом — нічого не надіслано")
        return 2
    if len(urls) > MAX_URLS:
        print(f"помилка: адрес більше за межу протоколу {MAX_URLS} — нічого не надіслано")
        return 2
    try:
        code = send(site_url, key, urls)
    except OSError as e:
        print(f"помилка: {ENDPOINT} не відповів ({type(e).__name__})")
        return 1
    print(f"код відповіді: {code}")
    return 0 if code in (200, 202) else 1


if __name__ == "__main__":
    sys.exit(main())
