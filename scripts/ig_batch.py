#!/usr/bin/env python3
"""Чернетка пачки публікацій для Instagram: історії, дописи й ролики зі справжніх фото квартир.

ЧОМУ ЦЕ ІСНУЄ. Черга (scripts/ig_queue.py) і таймер готові, але сторінку треба наповнювати щодня,
а фото мало. Цей скрипт складає план на два тижні: фото з бібліотеки (scripts/ig_library.py)
стають фірмовими картками, між ними — картки про місто, дорогу, зручності та бронювання
(тексти — scripts/ig_rubrics.json), двічі на тиждень — ролик-монтаж (scripts/ig_reel.py).
Сам скрипт НІЧОГО не публікує і до Instagram / Meta не звертається взагалі.

    python3 scripts/ig_batch.py library --library <тека>              # фото й факти із сайту → бібліотека
    python3 scripts/ig_batch.py build --library <тека> --out <тека>   # зібрати чернетку (без мережі)
    python3 scripts/ig_batch.py check --out <тека>                    # лише перевірити готову чернетку

library — єдина команда з мережею: звичайні GET публічних сторінок сайту (головна, сторінки квартир,
фото галереї), не частіше 1 запиту на секунду; форм, /api/ і /book Fetcher не відкриває.
Нова зйомка: покласти файли в теку квартири в бібліотеці й ще раз запустити build — їх буде взято.

Розклад (київський час, як у черзі): історії щодня о 09:00, 13:00 і 19:00; о 11:00 — допис із фото
у вівторок і суботу, ролик у четвер і неділю. Між сусідніми записами не менше 30 хвилин.

Рубрики історій чергуються: квартира, зручності, Чернівці, як дістатися, бронювання — тож за день
виходять три різні. Те саме фото не береться частіше, ніж раз на три дні, і ніколи двічі на день;
у день ролика історії беруть фото іншої квартири. Коли фото не вистачає, рубрика поступається
текстовій картці — краще менше кадрів із фото, ніж слабкі.

Один стиль на всю стрічку: картка в кольорах і шрифтах сайту (токени static/styles.css,
Cormorant Garamond та Inter). Фото стоїть у вікні картки цілим, без обрізаних предметів і без
розтягування понад MAX_STILL_SCALE; текст ніколи не лежить на фото. Картку малює Playwright із e2e
(e2e/tools/ig-story-shot.mjs), фото у вікно вставляє Pillow. Зображення не генеруються й не
домальовуються; ролик — монтаж справжніх фото, тож позначка ai завжди false.

Що виходить у теці чернетки (права 700, файли 600; імена плоскі — під маршрут /ig-media/<імʼя>):

    2026-12-11-story-1.jpg     історія 1080×1920 (і .txt — текст, що стоїть на кадрі)
    2026-12-12-post.jpg        допис 1080×1350 (і .txt — підпис: 2–5 рядків, заклик, хештеги)
    2026-12-13-reel.mp4        ролик 1080×1920, h264, yuv420p, 30 кадр/с, 12–18 с, тиха AAC
    2026-12-13-reel-cover.jpg  обкладинка ролика (і 2026-12-13-reel.txt — підпис)
    queue-draft.jsonl          чернетка черги у форматі scripts/ig_queue.py, усі записи status=wait
    plan.json                  хто, коли, з якого фото — за ним check перевіряє повтори
    preview.html               один файл-показ: кадри (зменшені, base64), час, підпис, розкадрування роликів

Коди виходу: 0 — готово й перевірку пройдено; 1 — помилка або перевірка не пройшла.
Потрібні Pillow, Node з Playwright у e2e (npm ci, npm run browsers), а для роликів — ffmpeg і ffprobe.
"""

from __future__ import annotations

import argparse
import base64
import datetime
import hashlib
import html
import html.parser
import io
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.parse
import urllib.request
import zoneinfo

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import ig_library  # noqa: E402
import ig_publish  # noqa: E402
import ig_queue  # noqa: E402
import ig_reel  # noqa: E402

ROOT = pathlib.Path(__file__).resolve().parent.parent
SITE_URL = "https://central-aparts.store"
SITE_LABEL = "central-aparts.store"
BRAND = "Central Square Apartments"
LOCAL_TZ = zoneinfo.ZoneInfo("Europe/Kyiv")
USER_AGENT = "central-aparts-ig-batch/2.0"

POST_SIZE = (1080, 1350)
STORY_SIZE = (1080, 1920)
SIZES = {"post": POST_SIZE, "story": STORY_SIZE, "reel": STORY_SIZE}
STORY_TIMES = ("09:00", "13:00", "19:00")
POST_TIME = "11:00"
PHOTO_POST_DAYS = (1, 5)       # вівторок, субота
REEL_DAYS = (3, 6)             # четвер, неділя
MIN_GAP_MINUTES = 30
PHOTO_GAP_DAYS = 3             # те саме фото — не частіше, ніж раз на три дні
TAGS = ("apartment", "amenity", "city", "route", "booking")
THEMES = {"apartment": "light", "amenity": "light", "booking": "light", "city": "dark", "route": "dark"}
MAX_BYTES = 1_000_000          # наша межа на кадр (Instagram приймає до 8 МБ)
SAFE_MARGIN = 250              # px згори й знизу історії, де інтерфейс Instagram перекриває кадр
SIDE_MARGIN = 56               # px від бічних країв
POST_MARGIN = 40
MIN_CONTRAST = 4.5             # WCAG AA для звичайного тексту
MAX_STILL_SCALE = 1.25         # фото у вікні картки: більше не розтягуємо
CAPTION_LINES = (2, 5)
CAPTION_LINE_MAX = 140         # «короткий рядок»: довший — це вже абзац
HASHTAGS_MAX = 8
STORY_TEXT_MAX = 90            # головна думка на кадрі
STORY_NOTE_MAX = 70
PREVIEW_MAX = 8 * 1024 * 1024
FETCH_INTERVAL = 1.0
REEL_SHOTS = ig_reel.SHOTS[0]
# те саме правило, що в маршруті /ig-media/<імʼя> (app.py); тест звіряє обидва
MEDIA_NAME_RE = re.compile(r"[A-Za-z0-9_-][A-Za-z0-9_.-]*\.(jpg|jpeg|mp4)")
FORBIDDEN_PATHS = ("/api/", "/book", "/coupon", "/lang/")
TOKENS = ("--espresso-deep", "--espresso", "--cream-text", "--cream", "--greige", "--oak", "--clay", "--stone",
          "--on-dark-muted")
PALETTES = {
    "light": {"bg": "--cream", "fg": "--espresso", "accent": "--clay", "muted": "--stone", "hole": "--greige"},
    "dark": {"bg": "--espresso-deep", "fg": "--cream-text", "accent": "--oak", "muted": "--on-dark-muted",
             "hole": "--espresso"},
}
TEXT_COLORS = {"eyebrow": "accent", "line": "fg", "note": "muted", "sub": "fg", "site": "fg"}
QUEUE_NAME = "queue-draft.jsonl"
PLAN_NAME = "plan.json"
PREVIEW_NAME = "preview.html"
RUBRICS_FILE = pathlib.Path(__file__).resolve().parent / "ig_rubrics.json"
SHOT_TOOL = ROOT / "e2e" / "tools" / "ig-story-shot.mjs"
WEEKDAYS = ("пн", "вт", "ср", "чт", "пт", "сб", "нд")
WINDOW_RADIUS = 28
# вікно під фото: (найбільша ширина, найбільша висота) у картці кожного виду
WINDOW_MAX = {"story": (936, 940), "post": (960, 700)}
REEL_WINDOW = (936, 1040)


class BatchError(Exception):
    """Чернетку не можна зібрати або вона не пройшла перевірку."""


# ---------------------------------------------------------------- сторінки сайту

class Fetcher:
    """Лише GET, лише https, не частіше одного запиту на interval секунд; форми й API — ні."""

    def __init__(self, interval: float = FETCH_INTERVAL, opener=None, clock=time.monotonic, sleep=time.sleep):
        self.interval, self.clock, self.sleep = interval, clock, sleep
        self.opener = opener or self._open
        self.last = None
        self.count = 0

    @staticmethod
    def _open(url: str) -> bytes:
        request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT}, method="GET")
        with urllib.request.urlopen(request, timeout=30) as response:   # noqa: S310 — лише https, див. check_url
            return response.read()

    @staticmethod
    def check_url(url: str) -> None:
        parts = urllib.parse.urlsplit(url)
        if parts.scheme != "https" or not parts.netloc:
            raise BatchError(f"не https-адреса: {url}")
        if parts.query or any(mark in parts.path for mark in FORBIDDEN_PATHS):
            raise BatchError(f"таку адресу скрипт не відкриває (форма, API або запит із параметрами): {parts.path}")

    def get(self, url: str) -> bytes:
        self.check_url(url)
        if self.last is not None:
            wait = self.interval - (self.clock() - self.last)
            if wait > 0:
                self.sleep(wait)
        try:
            body = self.opener(url)
        except OSError as exc:
            raise BatchError(f"не вдалося прочитати {url}: {exc}") from None
        finally:
            self.last = self.clock()
            self.count += 1
        return body


def parse_home(page: str) -> list[str]:
    """Головна → шляхи сторінок квартир у порядку показу, без повторів і без параметрів."""
    paths = []
    for path in re.findall(r'href="(/apartment/[A-Za-z0-9-]+)', page):
        if path not in paths:
            paths.append(path)
    return paths


class _ApartmentParser(html.parser.HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.name, self.amenities, self.photos, self.guests, self.ld = "", [], [], None, []
        self._grab = None     # (ім'я поля, тег, глибина вкладення)
        self._buf = []

    def handle_starttag(self, tag, attrs):
        attr = dict(attrs)
        classes = (attr.get("class") or "").split()
        if self._grab:
            if tag == self._grab[1]:
                self._grab[2] += 1
            return
        if tag == "h1" and "apt-detail-name" in classes:
            self._grab, self._buf = ["name", tag, 1], []
        elif tag == "span" and "amenity-chip" in classes:
            self._grab, self._buf = ["amenity", tag, 1], []
        elif tag == "script" and attr.get("type") == "application/ld+json":
            self._grab, self._buf = ["ld", tag, 1], []
        elif tag == "img" and "gallery-photo" in classes:
            src = attr.get("src") or attr.get("data-src") or ""
            if src and src not in self.photos:
                self.photos.append(src)
        elif "guest-counter" in classes and (attr.get("data-max") or "").isdigit():
            self.guests = int(attr["data-max"])

    def handle_endtag(self, tag):
        if not self._grab or tag != self._grab[1]:
            return
        self._grab[2] -= 1
        if self._grab[2]:
            return
        text = "".join(self._buf)
        field = self._grab[0]
        self._grab = None
        if field == "ld":
            self.ld.append(text)
            return
        text = " ".join(text.split())
        if field == "name":
            self.name = text
        elif text and text not in self.amenities:
            self.amenities.append(text)

    def handle_data(self, data):
        if self._grab:
            self._buf.append(data)


def parse_apartment(page: str) -> dict:
    """Сторінка квартири → факти для підписів і адреси фото. Нічого, крім того, що на сторінці."""
    parser = _ApartmentParser()
    parser.feed(page)
    street = city = description = ""
    for raw in parser.ld:
        try:
            graph = json.loads(raw)
        except ValueError:
            continue
        nodes = graph.get("@graph", [graph]) if isinstance(graph, dict) else []
        for node in nodes:
            if isinstance(node, dict) and node.get("@type") == "Apartment":
                address = node.get("address") or {}
                street = str(address.get("streetAddress") or "").strip()
                city = str(address.get("addressLocality") or "").strip()
                description = str(node.get("description") or "").strip()
    if not parser.name:
        raise BatchError("на сторінці квартири нема назви (h1.apt-detail-name)")
    if not parser.photos:
        raise BatchError(f"{parser.name}: на сторінці нема фото галереї")
    return {"name": parser.name, "amenities": parser.amenities, "guests": parser.guests,
            "street": street, "city": city, "description": description, "photo_urls": parser.photos}


def photo_stem(url: str) -> str:
    return pathlib.PurePosixPath(urllib.parse.urlsplit(url).path).stem

# ---------------------------------------------------------------- кадрування й розклад (чисті функції)

def crop_box(src_w: int, src_h: int, out_w: int, out_h: int, focus: float = 0.5) -> tuple[int, int, int, int]:
    """Найбільший прямокутник із пропорцією out_w:out_h усередині фото. Без розтягування:
    одна сторона береться цілком, уздовж іншої (вільної осі) кадр ставиться за focus (0…1)."""
    if min(src_w, src_h, out_w, out_h) <= 0:
        raise BatchError("розміри мають бути додатні")
    focus = min(1.0, max(0.0, focus))
    if src_w * out_h >= src_h * out_w:            # фото ширше за кадр: вільна вісь — горизонталь
        width = max(1, round(src_h * out_w / out_h))
        left = round((src_w - width) * focus)
        return left, 0, left + width, src_h
    height = max(1, round(src_w * out_h / out_w))
    top = round((src_h - height) * focus)
    return 0, top, src_w, top + height


def upscale_factor(src_w: int, src_h: int, out_w: int, out_h: int) -> float:
    """У скільки разів кадр доведеться збільшити (1.0 і менше — фото вистачає)."""
    left, top, right, bottom = crop_box(src_w, src_h, out_w, out_h)
    return max(out_w / (right - left), out_h / (bottom - top))


def window_size(src_w: int, src_h: int, max_w: int, max_h: int, max_scale: float = MAX_STILL_SCALE) -> tuple[int, int]:
    """Вікно під ціле фото: пропорція як у фото, не більше max_w×max_h і не більше max_scale від оригіналу.
    Розміри парні — щоб картка не мала півпіксельних країв."""
    if min(src_w, src_h, max_w, max_h) <= 0:
        raise BatchError("розміри мають бути додатні")
    scale = min(max_w / src_w, max_h / src_h, max_scale)
    return max(2, int(src_w * scale) // 2 * 2), max(2, int(src_h * scale) // 2 * 2)


def build_schedule(start: datetime.date, days: int) -> list[dict]:
    """days днів підряд від start. Щодня три історії; об 11:00 — допис (вт, сб) або ролик (чт, нд)."""
    if days < 1:
        raise BatchError("днів має бути не менше одного")
    slots = []
    for offset in range(days):
        day = start + datetime.timedelta(days=offset)
        date = day.isoformat()
        today = [{"kind": "story", "time": moment, "name": f"{date}-story-{number}.jpg"}
                 for number, moment in enumerate(STORY_TIMES, 1)]
        if day.weekday() in PHOTO_POST_DAYS:
            today.append({"kind": "post", "time": POST_TIME, "name": f"{date}-post.jpg"})
        elif day.weekday() in REEL_DAYS:
            today.append({"kind": "reel", "time": POST_TIME, "name": f"{date}-reel.mp4",
                          "cover": f"{date}-reel-cover.jpg"})
        for slot in sorted(today, key=lambda item: item["time"]):
            slots.append({**slot, "date": date, "at": f"{date}T{slot['time']}"})
    return slots


def check_gaps(moments: list[datetime.datetime], minutes: int = MIN_GAP_MINUTES) -> list[str]:
    """Між сусідніми записами черги має бути не менше minutes хвилин."""
    ordered = sorted(moments)
    return [f"{later:%Y-%m-%d %H:%M}: до попереднього запису менше {minutes} хв"
            for earlier, later in zip(ordered, ordered[1:], strict=False)
            if later - earlier < datetime.timedelta(minutes=minutes)]


def first_day(now: datetime.datetime | None = None) -> datetime.date:
    """Наступний день після запуску — за київським календарем."""
    now = now or datetime.datetime.now(LOCAL_TZ)
    return now.astimezone(LOCAL_TZ).date() + datetime.timedelta(days=1)


# ---------------------------------------------------------------- рубрики й план

def load_rubrics(path: pathlib.Path = RUBRICS_FILE) -> dict:
    try:
        data = json.loads(pathlib.Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise BatchError(f"тексти рубрик не прочитано: {exc}") from None
    problems = check_rubrics(data)
    if problems:
        raise BatchError("тексти рубрик хибні:\n  " + "\n  ".join(problems))
    return data


def check_rubrics(data: dict) -> list[str]:
    """Правила файла текстів: рубрики на місці, у фактів про місто й дорогу — по два незалежні джерела."""
    problems = []
    if tuple(sorted(data.get("cycle") or [])) != tuple(sorted(TAGS)):
        problems.append(f"cycle: потрібні рівно {', '.join(TAGS)}")
    for tag in TAGS:
        if not (data.get("labels") or {}).get(tag):
            problems.append(f"labels: нема назви рубрики {tag}")
    for tag in ("amenity", "city", "route", "booking"):
        for number, entry in enumerate(data.get(tag) or [], 1):
            where = f"{tag} №{number}"
            text, note = str(entry.get("text") or ""), str(entry.get("note") or "")
            if not text or len(text) > STORY_TEXT_MAX or len(note) > STORY_NOTE_MAX:
                problems.append(f"{where}: text порожній або довший за {STORY_TEXT_MAX}, note — за {STORY_NOTE_MAX}")
            if "!" in text + note:
                problems.append(f"{where}: без знаків оклику")
            if re.search(r"\d\s*(грн|₴|%|uah|хв|год|км)\b|знижк|відгук|рейтинг", text + " " + note, re.I):
                problems.append(f"{where}: ціна, знижка, оцінка або час у дорозі — так не можна")
            if tag in ("city", "route") and not entry.get("site"):
                hosts = {urllib.parse.urlsplit(str(url)).netloc.removeprefix("www.") for url in entry.get("sources") or []
                         if str(url).startswith("https://")}
                if len(hosts) < 2:
                    problems.append(f"{where}: потрібні два незалежні джерела (https, різні сайти)")
            if tag == "amenity" and not entry.get("fixed") and not entry.get("amenity"):
                problems.append(f"{where}: потрібна назва зручності із сайту (amenity) або fixed")
    for tag in ("city", "route", "booking", "amenity"):
        texts = [entry.get("text") for entry in data.get(tag) or []]
        if len(set(texts)) != len(texts):
            problems.append(f"{tag}: тексти повторюються")
    if not (data.get("posts") or {}).get("cta") or not (data.get("posts") or {}).get("generic"):
        problems.append("posts: потрібні generic і cta")
    if not data.get("reels") or not data.get("hashtags"):
        problems.append("потрібні reels і hashtags")
    return problems


def fill(text: str, context: dict) -> str:
    try:
        return text.format(**context)
    except (KeyError, IndexError, ValueError):
        raise BatchError(f"у тексті невідома підстановка: {text}") from None


def reel_shots(photos: list[dict], turn: int, count: int = REEL_SHOTS) -> list[dict] | None:
    """Плани ролика з фото однієї квартири: спершу перший вид кожного фото, далі другі види.
    turn — котрий це ролик квартири: зсуває порядок фото й міняє рух. Мало видів — None."""
    if not photos:
        return None
    shift = turn % len(photos)
    ordered = photos[shift:] + photos[:shift]
    pool = [(photo, view) for layer in range(max(len(photo["views"]) for photo in ordered))
            for photo in ordered if layer < len(photo["views"]) for view in [photo["views"][layer]]]
    if len(pool) < count:
        return None
    shots = []
    for index, (photo, view) in enumerate(pool[:count]):
        focus = min(1.0, max(0.0, float(view.get("focus", 0.5))))
        if (index + turn) % 2 == 0:
            motion = {"type": "zoom", "focus": focus, "from": 1.0, "to": 1.08}
        else:                      # панорама закінчується на найкращій частині кадру
            start = min(1.0, max(0.0, focus + (0.3 if focus < 0.5 else -0.3)))
            motion = {"type": "pan", "from": start, "to": focus, "zoom": 1.04}
        shots.append({"file": photo["file"], "motion": motion})
    return shots


class _Planner:
    """Стан плану: хто коли показаний і які тексти вже пішли."""

    def __init__(self, photos, apartments, rubrics, history, gap):
        self.photos, self.apartments, self.rubrics, self.gap = photos, apartments, rubrics, gap
        self.uses = {photo["file"]: [datetime.date.fromisoformat(day) for day in (history or {}).get(photo["file"], [])]
                     for photo in photos}
        self.reel_apartment = {}        # дата → квартира ролика
        self.subject_turn, self.line_turn, self.used_lines = {}, {}, set()
        self.last_apartment = {"post": None, "story": None}
        guests = [facts.get("guests") for facts in apartments.values() if facts.get("guests")]
        first = next(iter(apartments.values()))
        self.common = {"name": BRAND, "guests": min(guests) if guests else "", "street": first.get("street", ""),
                       "city": first.get("city", "")}
        shared = None
        for facts in apartments.values():
            listed = set(facts.get("amenities") or [])
            shared = listed if shared is None else shared & listed
        self.pools = {tag: list(rubrics.get(tag) or []) for tag in ("city", "route", "booking")}
        self.pools["amenity"] = [entry for entry in rubrics.get("amenity") or []
                                 if entry.get("fixed") or entry.get("amenity") in (shared or set())]

    def context(self, photo: dict) -> dict:
        facts = self.apartments[photo["apartment"]]
        return {"name": facts["name"], "guests": facts.get("guests") or self.common["guests"],
                "street": facts.get("street") or "", "city": facts.get("city") or ""}

    def free(self, photo: dict, day: datetime.date) -> bool:
        return (self.reel_apartment.get(day) != photo["apartment"]
                and all(abs((day - used).days) >= self.gap for used in self.uses[photo["file"]]))

    def pick(self, day: datetime.date, lane: str, wanted=None) -> dict | None:
        """Найменш показане вільне фото; квартири чергуються. wanted — додаткова умова."""
        options = [photo for photo in self.photos if self.free(photo, day) and (wanted is None or wanted(photo))]
        if not options:
            return None
        photo = min(options, key=lambda item: (item["apartment"] == self.last_apartment[lane],
                                               len(self.uses[item["file"]]), self.photos.index(item)))
        self.uses[photo["file"]].append(day)
        self.last_apartment[lane] = photo["apartment"]
        return photo

    def subject(self, photo: dict) -> str:
        subjects = [view["subject"] for view in photo["views"] if view.get("subject")] or [""]
        turn = self.subject_turn.get(photo["file"], 0)
        self.subject_turn[photo["file"]] = turn + 1
        return subjects[turn % len(subjects)]

    def apartment_line(self, photo: dict) -> str | None:
        """Наступна ще не показана думка про цей кадр; спершу — про те, що на ньому видно."""
        book = self.rubrics.get("apartment") or {}
        context = self.context(photo)
        options = list((book.get("subjects") or {}).get(self.subject(photo)) or []) + list(book.get("generic") or [])
        for text in options:
            line = fill(text, context)
            if line not in self.used_lines:
                self.used_lines.add(line)
                return line
        return None

    def story(self, tag: str, day: datetime.date) -> dict | None:
        label = self.rubrics["labels"][tag]
        base = {"tag": tag, "theme": THEMES[tag], "label": label, "photos": [], "apartment": "", "note": ""}
        if tag == "apartment":
            photo = self.pick(day, "story")
            if not photo:
                return None
            line = self.apartment_line(photo)
            if not line:
                self.uses[photo["file"]].remove(day)
                return None
            context = self.context(photo)
            note = context["city"] if context["name"] in line or context["street"] in line else \
                " · ".join(part for part in (context["name"], context["street"]) if part)
            return {**base, "line": line, "note": note, "photos": [photo["file"]], "apartment": context["name"]}
        while self.pools[tag]:
            entry = self.pools[tag].pop(0)
            line = fill(entry["text"], self.common)
            if line in self.used_lines:
                continue
            self.used_lines.add(line)
            result = {**base, "line": line, "note": fill(entry.get("note") or "", self.common)}
            amenity = entry.get("amenity")
            if amenity:         # фото — лише коли зручність на ньому справді видно
                photo = self.pick(day, "story", lambda item: any(view.get("amenity") == amenity for view in item["views"]))
                if photo:
                    result.update(photos=[photo["file"]], apartment=self.apartments[photo["apartment"]]["name"])
            return result
        return None


def plan_batch(slots: list[dict], photos: list[dict], apartments: dict, rubrics: dict,
               history: dict | None = None, gap: int = PHOTO_GAP_DAYS) -> list[dict]:
    """Розклад → що саме виходить у кожному слоті.

    photos: [{"file", "apartment", "views", "width", "height"}] — лише ті, що можна показувати;
    apartments: {тека: {"name", "amenities", "guests", "street", "city"}}; history: {файл: [дати]}.
    Спершу ролики (вони займають квартиру на день), далі дописи, далі історії за колом рубрик."""
    if not photos or not apartments:
        raise BatchError("у бібліотеці нема фото, які можна показувати")
    planner = _Planner(photos, apartments, rubrics, history, gap)
    by_apartment = {}
    for photo in photos:
        by_apartment.setdefault(photo["apartment"], []).append(photo)
    order = sorted(by_apartment, key=lambda key: -len(by_apartment[key]))
    entries, made = {}, {}
    # ролики
    for turn, slot in enumerate(slot for slot in slots if slot["kind"] == "reel"):
        for step in range(len(order)):
            key = order[(turn + step) % len(order)]
            shots = reel_shots(by_apartment[key], made.get(key, 0))
            if shots:
                break
        else:
            raise BatchError(f"{slot['name']}: на ролик не вистачає фото (потрібно {REEL_SHOTS} планів однієї квартири)")
        made[key] = made.get(key, 0) + 1
        facts = apartments[key]
        texts = rubrics["reels"][turn % len(rubrics["reels"])]
        context = planner.context(by_apartment[key][0])
        lines = [fill(line, context) for line in texts["caption"]] + [rubrics["posts"]["cta"][turn % len(rubrics["posts"]["cta"])]]
        planner.reel_apartment[datetime.date.fromisoformat(slot["date"])] = key
        entries[slot["name"]] = {
            **slot, "tag": "apartment", "theme": "dark", "apartment": facts["name"], "shots": shots,
            "photos": list(dict.fromkeys(shot["file"] for shot in shots)), "line": facts["name"],
            "label": " · ".join(part for part in (context["street"], context["city"]) if part), "note": texts["end"],
            "caption": "\n".join(lines) + "\n\n" + " ".join(rubrics["hashtags"])}
    # дописи з фото
    for turn, slot in enumerate(slot for slot in slots if slot["kind"] == "post"):
        photo = planner.pick(datetime.date.fromisoformat(slot["date"]), "post")
        if not photo:
            raise BatchError(f"{slot['name']}: нема вільного фото на допис")
        context = planner.context(photo)
        subject = planner.subject(photo)
        book = rubrics["posts"]
        options = list((book.get("subjects") or {}).get(subject) or []) or list(book["generic"])
        count = planner.line_turn.get(subject, 0)
        planner.line_turn[subject] = count + 1
        lines = [fill(line, context) for line in options[count % len(options)]] + [book["cta"][turn % len(book["cta"])]]
        # під фото — думка про кадр, якої ще не було; історії потім її не повторять
        thoughts = [fill(text, context) for text in ((rubrics.get("apartment") or {}).get("subjects") or {}).get(subject) or []]
        thought = next((text for text in thoughts if text not in planner.used_lines), "")
        planner.used_lines.add(thought)
        entries[slot["name"]] = {
            **slot, "tag": "apartment", "theme": "light", "apartment": context["name"], "photos": [photo["file"]],
            "label": " · ".join(part for part in (context["street"], context["city"]) if part),
            "line": context["name"], "note": thought,
            "caption": "\n".join(lines) + "\n\n" + " ".join(rubrics["hashtags"])}
    # історії: рубрики по колу; порожня рубрика поступається наступній, якої сьогодні ще не було
    cycle = list(rubrics["cycle"])
    today = {}
    for number, slot in enumerate(slot for slot in slots if slot["kind"] == "story"):
        day = datetime.date.fromisoformat(slot["date"])
        tags = today.setdefault(slot["date"], set())
        first = cycle[number % len(cycle)]
        story = None
        for tag in [tag for tag in [first] + [tag for tag in cycle if tag != first] if tag not in tags]:
            story = planner.story(tag, day)
            if story:
                break
        if not story:
            raise BatchError(f"{slot['name']}: скінчилися і фото, і тексти рубрик")
        tags.add(story["tag"])
        entries[slot["name"]] = {**slot, **story, "caption": ""}
    return [entries[slot["name"]] for slot in slots]


# ---------------------------------------------------------------- підписи й запис черги

def split_caption(caption: str) -> tuple[list[str], list[str]]:
    """Підпис → (рядки тексту, хештеги). Хештеги — останній блок після порожнього рядка."""
    body, _, tail = caption.rstrip("\n").rpartition("\n\n")
    if not body:
        body, tail = tail, ""
    tags = re.findall(r"#\w+", tail)
    return [line for line in body.split("\n") if line.strip()], tags


def check_caption(caption: str) -> list[str]:
    problems = []
    lines, tags = split_caption(caption)
    low, high = CAPTION_LINES
    if not low <= len(lines) <= high:
        problems.append(f"рядків у підписі {len(lines)}, потрібно {low}–{high}")
    for line in lines:
        if len(line) > CAPTION_LINE_MAX:
            problems.append(f"рядок довший за {CAPTION_LINE_MAX} знаків: {line[:40]}…")
        if "#" in line:
            problems.append("хештег посеред тексту — хештеги лише останнім блоком")
    if not tags or len(tags) > HASHTAGS_MAX:
        problems.append(f"хештегів {len(tags)}, потрібно 1–{HASHTAGS_MAX}")
    if not lines or "профіл" not in lines[-1]:
        problems.append("останній рядок тексту має кликати бронювати за посиланням у профілі")
    # гроші, знижки й оцінки в підписах заборонені: жодної цифри з валютою, відсотка чи «оцінки»
    if re.search(r"\d\s*(грн|₴|%|uah)|знижк|відгук|рейтинг|booking", caption, re.I):
        problems.append("у підписі ціна, знижка, оцінка або відгук — так не можна")
    try:
        ig_publish.check_caption(caption)
    except ig_publish.IgError as exc:
        problems.append(str(exc))
    return problems


def check_story_text(line: str, note: str) -> list[str]:
    problems = []
    if not line or "\n" in line or len(line) > STORY_TEXT_MAX:
        problems.append(f"на кадрі має бути одна думка до {STORY_TEXT_MAX} знаків")
    if "\n" in note or len(note) > STORY_NOTE_MAX:
        problems.append(f"уточнення довше за {STORY_NOTE_MAX} знаків")
    if "!" in line + note:
        problems.append("знак оклику на кадрі")
    return problems


def queue_record(entry: dict, media_url: str) -> dict:
    """Запис чернетки черги у форматі scripts/ig_queue.py; історія підпису не має, ролик має обкладинку."""
    base = media_url.rstrip("/")
    record = {"at": entry["at"], "type": entry["kind"], "url": f"{base}/{entry['name']}",
              "caption": "" if entry["kind"] == "story" else entry["caption"], "ai": False, "tag": entry["tag"],
              "status": "wait"}
    if entry["kind"] == "reel":
        record["cover"] = f"{base}/{entry['cover']}"
    return record


# ---------------------------------------------------------------- контраст і безпечні поля

def parse_hex(value: str) -> tuple[int, int, int]:
    value = value.strip().lstrip("#")
    if len(value) == 3:
        value = "".join(char * 2 for char in value)
    if not re.fullmatch(r"[0-9A-Fa-f]{6}", value):
        raise BatchError(f"не колір: {value!r}")
    return int(value[0:2], 16), int(value[2:4], 16), int(value[4:6], 16)


def luminance(rgb) -> float:
    def channel(value):
        value = value / 255
        return value / 12.92 if value <= 0.03928 else ((value + 0.055) / 1.055) ** 2.4
    red, green, blue = rgb[:3]
    return 0.2126 * channel(red) + 0.7152 * channel(green) + 0.0722 * channel(blue)


def contrast_ratio(first, second) -> float:
    """Контраст WCAG двох кольорів RGB: від 1 (однакові) до 21 (чорний на білому)."""
    high, low = sorted((luminance(first), luminance(second)), reverse=True)
    return (high + 0.05) / (low + 0.05)


def worst_contrast(text_rgb, background_pixels, share: float = 0.99) -> float:
    """Контраст тексту до майже найгіршого пікселя фону під ним: беремо піксель на межі share
    за близькістю яскравості до тексту (1 % викидів — відблиски в один піксель — не рахуємо)."""
    ratios = sorted((contrast_ratio(text_rgb, pixel) for pixel in background_pixels), reverse=True)
    if not ratios:
        raise BatchError("під текстом нема жодного пікселя фону")
    return ratios[min(len(ratios) - 1, int(len(ratios) * share))]


def check_safe_box(box: dict, size=STORY_SIZE, margin: int = SAFE_MARGIN, side: int = SIDE_MARGIN) -> list[str]:
    """Прямокутник тексту {"x","y","w","h"} має лежати в безпечних полях кадру."""
    problems = []
    width, height = size
    if box["w"] <= 0 or box["h"] <= 0:
        problems.append("текст порожній або невидимий")
    if box["y"] < margin:
        problems.append(f"текст заходить у верхні {margin} px")
    if box["y"] + box["h"] > height - margin:
        problems.append(f"текст заходить у нижні {margin} px")
    if box["x"] < side or box["x"] + box["w"] > width - side:
        problems.append(f"текст ближче ніж {side} px до бічного краю")
    return problems


def read_tokens(css: str, names=TOKENS) -> dict:
    """Кольори з :root static/styles.css — щоб кадр історії жив у тих самих токенах, що й сайт."""
    tokens = {}
    for name in names:
        match = re.search(rf"{re.escape(name)}\s*:\s*(#[0-9A-Fa-f]{{3,6}})\s*;", css)
        if not match:
            raise BatchError(f"у styles.css нема токена {name}")
        tokens[name] = match.group(1)
    return tokens


# ---------------------------------------------------------------- зображення (Pillow)

def _pillow():
    try:
        from PIL import Image
    except ImportError:
        raise BatchError("потрібен Pillow (pip install -r requirements-dev.txt)") from None
    return Image


def save_jpeg(image, path: pathlib.Path, limit: int = MAX_BYTES) -> int:
    """JPEG не більший за limit: якість знижується кроками, доки файл не вміститься."""
    for quality in range(92, 39, -4):
        buffer = io.BytesIO()
        image.save(buffer, "JPEG", quality=quality, optimize=True)
        if buffer.tell() <= limit:
            write_private(path, buffer.getvalue())
            return buffer.tell()
    raise BatchError(f"{path.name}: не вміщається в {limit} байтів навіть на найнижчій якості")


def write_private(path: pathlib.Path, data: bytes | str) -> None:
    if isinstance(data, str):
        data = data.encode("utf-8")
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "wb") as handle:
        handle.write(data)
    os.chmod(path, 0o600)


def image_info(path: pathlib.Path) -> tuple[str, tuple[int, int]]:
    with _pillow().open(path) as image:
        return image.format, image.size


# ---------------------------------------------------------------- картка: HTML + знімок

def card_html(spec: dict, tokens: dict, fonts_dir: str = "") -> str:
    """Одна картка у стилі сайту. spec: {"kind": story|post|reel|end, "theme", "label", "line", "note",
    "window": (ширина, висота) або None}. Фото в картці нема — лише порожнє вікно під нього."""
    kind = spec["kind"]
    width, height = POST_SIZE if kind == "post" else STORY_SIZE
    palette = {name: tokens[token] for name, token in PALETTES[spec["theme"]].items()}
    faces = ""
    if fonts_dir:
        base = pathlib.Path(fonts_dir).resolve().as_uri()
        faces = "".join(f"@font-face{{font-family:'{family}';font-weight:{weight};src:url('{base}/{file}')}}"
                        for family, weight, file in (("Cormorant Garamond", 600, "CormorantGaramond-SemiBold.ttf"),
                                                     ("Inter", 400, "Inter-Regular.ttf"), ("Inter", 500, "Inter-Medium.ttf"),
                                                     ("Inter", 600, "Inter-SemiBold.ttf")))
    window = spec.get("window")
    side = (width - (REEL_WINDOW[0] if kind in ("reel", "end") else WINDOW_MAX.get(kind, (936, 0))[0])) // 2
    top, bottom = (84, 84) if kind == "post" else (SAFE_MARGIN + 20, SAFE_MARGIN + 20)
    line_size = {"story": 84 if window else 104, "post": 88, "reel": 88, "end": 92}[kind]
    justify = "flex-start" if kind == "reel" else "center"
    hole = (f'<div class="window" id="window" style="width:{window[0]}px;height:{window[1]}px"></div>' if window else "")
    note = spec.get("note") or ""
    below = ""
    if note:
        below = (f'<div class="sub text" id="sub">{html.escape(note)}</div>' if kind == "post"
                 else f'<div class="note text" id="note">{html.escape(note)}</div>')
    site = "" if kind in ("reel", "end") else f'<div class="site text" id="site">{html.escape(SITE_LABEL)}</div>'
    head = (f'<div class="eyebrow text" id="eyebrow">{html.escape(spec["label"])}</div><div class="rule text"></div>'
            f'<div class="line text" id="line">{html.escape(spec["line"])}</div>')
    return f"""<!doctype html>
<html lang="uk"><head><meta charset="utf-8"><style>
{faces}
:root{{--bg:{palette['bg']};--fg:{palette['fg']};--accent:{palette['accent']};--muted:{palette['muted']};--hole:{palette['hole']};--oak:{tokens['--oak']};}}
*{{margin:0;padding:0;box-sizing:border-box}}
html,body{{width:{width}px;height:{height}px;overflow:hidden;background:var(--bg);color:var(--fg)}}
.card{{position:absolute;inset:0;padding:{top}px {side}px {bottom + (0 if kind in ('reel', 'end') else 80)}px;display:flex;flex-direction:column;justify-content:{justify}}}
.eyebrow{{font-family:'Inter',sans-serif;font-weight:600;font-size:28px;line-height:1.3;letter-spacing:0.16em;text-transform:uppercase;color:var(--accent)}}
.rule{{width:96px;height:3px;background:var(--oak);margin:28px 0 34px}}
.line{{font-family:'Cormorant Garamond',serif;font-weight:600;font-size:{line_size}px;line-height:1.08;overflow-wrap:normal}}
.note{{font-family:'Inter',sans-serif;font-weight:400;font-size:38px;line-height:1.35;color:var(--muted);margin-top:36px}}
.sub{{font-family:'Cormorant Garamond',serif;font-weight:600;font-size:54px;line-height:1.15;margin-top:36px}}
.window{{flex:none;align-self:center;border-radius:{WINDOW_RADIUS}px;background:var(--hole);margin-top:48px}}
.site{{position:absolute;left:{side}px;bottom:{bottom}px;font-family:'Inter',sans-serif;font-weight:500;font-size:32px;line-height:1.2;letter-spacing:0.08em}}
body.bare .text{{visibility:hidden}}
</style></head><body>
<div class="card">{head}{hole}{below}{site}</div>
</body></html>
"""


def card_job(spec: dict) -> dict:
    """Що просити в знімача для цієї картки: розміри кадру, які тексти міряти, як підганяти шрифт."""
    kind = spec["kind"]
    width, height = POST_SIZE if kind == "post" else STORY_SIZE
    windowed = bool(spec.get("window"))
    limit = {"story": 300 if windowed else 640, "post": 110, "reel": 110, "end": 220}[kind]
    return {"width": width, "height": height, "ids": ["eyebrow", "line", "note", "sub", "site", "window"],
            "fit": {"id": "line", "maxHeight": limit, "minFont": 56}}


def shoot_cards(jobs: list[dict], work: pathlib.Path, runner=subprocess.run) -> list[dict]:
    """Знімки карток через Playwright із e2e. jobs: [{"html", "png", "bare", …}] → розміри текстів і шрифти."""
    if not jobs:
        return []
    if not (SHOT_TOOL.parent.parent / "node_modules").exists():
        raise BatchError("нема e2e/node_modules: cd e2e && npm ci && npm run browsers")
    job_file = work / "card-jobs.json"
    job_file.write_text(json.dumps(jobs), encoding="utf-8")
    result = runner(["node", str(SHOT_TOOL), str(job_file)], cwd=str(SHOT_TOOL.parent.parent),
                    capture_output=True, text=True, timeout=900)
    if result.returncode != 0:
        raise BatchError(f"знімок карток не вдався: {(result.stderr or result.stdout).strip()[-400:]}")
    try:
        return json.loads(result.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        raise BatchError("знімок карток вернув не JSON") from None


def check_card_shot(report: dict, bare_png: pathlib.Path, spec: dict, tokens: dict) -> tuple[list[str], float]:
    """Перевірка одного знімка: шрифти, поля, контраст кожного тексту до фону без тексту, вікно на місці."""
    problems = []
    kind = spec["kind"]
    size = POST_SIZE if kind == "post" else STORY_SIZE
    margin = POST_MARGIN if kind == "post" else SAFE_MARGIN
    side = POST_MARGIN if kind == "post" else SIDE_MARGIN
    for family, found in (report.get("fonts") or {}).items():
        if not found:
            problems.append(f"шрифт {family} не знайдено — текст намальовано запасним")
    boxes = report.get("boxes") or {}
    expected = ["eyebrow", "line"] + (["sub" if kind == "post" else "note"] if spec.get("note") else []) \
        + ([] if kind in ("reel", "end") else ["site"])
    worst = None
    with _pillow().open(bare_png) as image:
        image = image.convert("RGB")
        if image.size != size:
            problems.append(f"знімок {image.width}×{image.height}, потрібен {size[0]}×{size[1]}")
        for key in expected:
            box = boxes.get(key)
            if not box:
                problems.append(f"нема розмірів тексту {key}")
                continue
            problems.extend(f"{key}: {problem}" for problem in check_safe_box(box, size, margin, side))
            left, top = max(0, int(box["x"])), max(0, int(box["y"]))
            right, bottom = min(image.width, int(box["x"] + box["w"]) + 1), min(image.height, int(box["y"] + box["h"]) + 1)
            if right <= left or bottom <= top:
                continue
            region = image.crop((left, top, right, bottom))
            region.thumbnail((160, 160))        # досить для оцінки фону, а рахується миттєво
            raw = region.tobytes()
            color = parse_hex(tokens[PALETTES[spec["theme"]][TEXT_COLORS[key]]])
            ratio = worst_contrast(color, [tuple(raw[index:index + 3]) for index in range(0, len(raw), 3)])
            worst = ratio if worst is None else min(worst, ratio)
            if ratio < MIN_CONTRAST:
                problems.append(f"{key}: контраст {ratio:.1f} < {MIN_CONTRAST}")
    window = boxes.get("window")
    if spec.get("window"):
        if not window or (round(window["w"]), round(window["h"])) != tuple(spec["window"]):
            problems.append("вікно під фото не того розміру")
        elif window["x"] < 0 or window["y"] < margin or window["x"] + window["w"] > size[0] \
                or window["y"] + window["h"] > size[1] - (0 if kind == "reel" else margin):
            problems.append("вікно під фото виходить за поля")
        for key in expected:
            box = boxes.get(key)
            if box and window and box["y"] < window["y"] + window["h"] and window["y"] < box["y"] + box["h"]:
                problems.append(f"{key}: текст перетинає фото")
    return problems, worst or 0.0


def window_box(report: dict) -> tuple[int, int, int, int]:
    box = report["boxes"]["window"]
    return round(box["x"]), round(box["y"]), round(box["w"]), round(box["h"])


def place_photo(card, photo_path: pathlib.Path, box: tuple[int, int, int, int]):
    """Справжнє фото → у вікно картки: ціле, лише масштабування (Lanczos), кути заокруглені."""
    image_module = _pillow()
    left, top, width, height = box
    with image_module.open(photo_path) as photo:
        photo = photo.convert("RGB")
        view = photo.resize((width, height), image_module.Resampling.LANCZOS,
                            box=crop_box(photo.width, photo.height, width, height))
    card = card.convert("RGB")
    card.paste(view, (left, top), ig_reel.window_mask(width, height, WINDOW_RADIUS))
    return card


# ---------------------------------------------------------------- ролик

def make_reel(shots: list[dict], card_png: pathlib.Path, end_png: pathlib.Path, window: tuple[int, int, int, int],
              out: pathlib.Path) -> dict:
    """Монтаж через scripts/ig_reel.py → файл out. Вертає обкладинку (перший кадр) і три кадри розкадрування."""
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise BatchError("нема ffmpeg — ролик не зібрати")
    try:
        montage = ig_reel.Montage([{"photo": shot["photo"], "card": card_png, "motion": shot["motion"]} for shot in shots],
                                  end_png, (*window, WINDOW_RADIUS), shot=ig_reel.fit_shot_seconds(len(shots)))
        montage.render(out, ffmpeg)
    except ig_reel.ReelError as exc:
        raise BatchError(f"{out.name}: {exc}") from None
    os.chmod(out, 0o600)
    middle = montage.segments[len(shots) // 2]
    return {"cover": montage.frame(0.0), "seconds": montage.seconds,
            "board": [montage.frame(0.0), montage.frame((middle["start"] + middle["end"]) / 2),
                      montage.frame(montage.seconds - 0.05)]}


def probe_reel(path: pathlib.Path) -> list[str]:
    """Готовий ролик очима ffprobe: розмір, тривалість, кодек. Порожній список — годиться."""
    ffprobe = shutil.which("ffprobe")
    if not ffprobe:
        return ["нема ffprobe — ролик не перевірено"]
    try:
        return ig_reel.check_probe(ig_reel.probe(path, ffprobe))
    except ig_reel.ReelError as exc:
        return [str(exc)]


# ---------------------------------------------------------------- файл-показ

def _thumb(path: pathlib.Path, width: int) -> str:
    with _pillow().open(path) as image:
        image = image.convert("RGB")
        image.thumbnail((width, width * 3))
        buffer = io.BytesIO()
        image.save(buffer, "JPEG", quality=72, optimize=True)
    return "data:image/jpeg;base64," + base64.b64encode(buffer.getvalue()).decode("ascii")


def _data_uri(image, width: int) -> str:
    image = image.convert("RGB")
    image.thumbnail((width, width * 3))
    buffer = io.BytesIO()
    image.save(buffer, "JPEG", quality=72, optimize=True)
    return "data:image/jpeg;base64," + base64.b64encode(buffer.getvalue()).decode("ascii")


def build_preview(out: pathlib.Path, entries: list[dict], summary: list[str], tokens: dict, boards: dict | None = None) -> str:
    """Один самодостатній HTML: кадри вставлено зменшеними, зовнішніх адрес нема; ролик — посиланням на файл поруч.
    Написи службові — російською: файл читає власник (тексти публікацій — як вийдуть, українською)."""
    titles = {"story": "История", "post": "Пост в ленту", "reel": "Рилс"}
    days = {}
    for entry in entries:
        days.setdefault(entry["date"], []).append(entry)
    blocks = []
    for number, (date, items) in enumerate(sorted(days.items()), 1):
        day = datetime.date.fromisoformat(date)
        cells = []
        for entry in sorted(items, key=lambda item: item["time"]):
            kind = entry["kind"]
            label = html.escape(str(entry.get("rubric") or entry["tag"]))
            meta = " · ".join(part for part in (entry.get("apartment"), entry["name"]) if part)
            if kind == "reel":
                frames = "".join(f'<img src="{uri}" alt="кадр {index}" width="150">'
                                 for index, uri in enumerate((boards or {}).get(entry["name"], []), 1))
                body = (f'<img src="{_thumb(out / entry["cover"], 260)}" alt="обложка" width="260">'
                        f'<p class="meta">Обложка: {html.escape(entry["cover"])}</p><div class="board">{frames}</div>'
                        f'<p><a href="{html.escape(entry["name"])}">Открыть ролик: {html.escape(entry["name"])}</a>'
                        f' — {entry.get("seconds", 0):.1f} с, без звука</p><pre>{html.escape(entry["caption"])}</pre>')
            else:
                text = entry["caption"] if kind == "post" else \
                    "На кадре: " + " / ".join(part for part in (entry["line"], entry.get("note")) if part)
                body = (f'<img src="{_thumb(out / entry["name"], 300 if kind == "post" else 220)}" '
                        f'alt="{html.escape(entry["name"])}" width="{300 if kind == "post" else 220}"><pre>{html.escape(text)}</pre>')
            cells.append(f'<section class="card {kind}"><h3>{titles[kind]} · {entry["time"]} · {label}</h3>{body}'
                         f'<p class="meta">{html.escape(meta)}</p></section>')
        blocks.append(f'<article class="day"><h2>День {number} · {day.strftime("%d.%m.%Y")}, {WEEKDAYS[day.weekday()]}</h2>'
                      f'<div class="row">{"".join(cells)}</div></article>')
    items = "".join(f"<li>{html.escape(line)}</li>" for line in summary)
    return f"""<!doctype html>
<html lang="ru"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex"><title>Instagram — черновик на показ</title><style>
:root{{--espresso:{tokens['--espresso-deep']};--cream:{tokens['--cream-text']};--oak:{tokens['--oak']};}}
*{{box-sizing:border-box}}
body{{margin:0;padding:24px 16px 64px;background:var(--cream);color:var(--espresso);font:16px/1.5 Inter,system-ui,-apple-system,'Segoe UI',sans-serif}}
main{{max-width:1180px;margin:0 auto}}
h1{{font:600 34px/1.15 'Cormorant Garamond',Georgia,serif;margin:0 0 8px}}
h2{{font:600 24px/1.2 'Cormorant Garamond',Georgia,serif;margin:0 0 14px;padding-top:18px;border-top:2px solid var(--oak)}}
h3{{font-size:13px;letter-spacing:.06em;text-transform:uppercase;margin:0 0 10px}}
ul{{padding-left:20px;margin:8px 0 28px}}
.day{{margin-bottom:34px}}
.row{{display:flex;flex-wrap:wrap;gap:16px;align-items:flex-start}}
.card{{background:#fff;border-radius:16px;padding:14px;flex:1 1 240px;min-width:0;max-width:360px}}
.card img{{display:block;max-width:100%;height:auto;border-radius:10px;margin-bottom:10px}}
.board{{display:flex;gap:6px;flex-wrap:wrap}}
.board img{{width:31%;margin-bottom:8px}}
pre{{white-space:pre-wrap;word-break:break-word;font:inherit;margin:0 0 8px}}
.meta{{font-size:13px;opacity:.65;margin:0 0 6px}}
</style></head><body><main>
<h1>Instagram: черновик на показ</h1>
<p>Ничего не опубликовано. Ниже — все публикации такими, какими они выйдут: кадр, дата и время по Киеву, подпись.</p>
<ul>{items}</ul>
{"".join(blocks)}
</main></body></html>
"""


# ---------------------------------------------------------------- перевірка готової чернетки

def _file_hash(path: pathlib.Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def check_plan(plan: list[dict], gap: int = PHOTO_GAP_DAYS) -> list[str]:
    """Повтори за планом: фото двічі на день, частіше ніж раз на gap днів, однакові думки на кадрах."""
    problems, stills, lines = [], {}, {}
    by_day = {}
    for entry in plan:
        by_day.setdefault(entry["date"], []).append(entry)
        if entry["kind"] == "story":
            lines.setdefault(entry.get("line"), []).append(entry["name"])
        if entry["kind"] != "reel":
            for file in entry.get("photos") or []:
                stills.setdefault(file, []).append(entry)
    for date, items in sorted(by_day.items()):
        seen = {}
        for entry in items:
            for file in entry.get("photos") or []:
                if file in seen:
                    problems.append(f"{date}: фото {file} двічі на день ({seen[file]} і {entry['name']})")
                seen[file] = entry["name"]
        tags = [entry["tag"] for entry in items if entry["kind"] == "story"]
        if len(set(tags)) != len(tags):
            problems.append(f"{date}: рубрика історій повторюється в один день")
    for file, items in stills.items():
        days = sorted(datetime.date.fromisoformat(entry["date"]) for entry in items)
        for earlier, later in zip(days, days[1:], strict=False):
            if (later - earlier).days < gap:
                problems.append(f"{file}: показано {earlier} і {later} — частіше, ніж раз на {gap} дні")
    for line, names in lines.items():
        if len(names) > 1:
            problems.append(f"та сама думка на кількох кадрах: {', '.join(names)}")
    captions = {}
    for entry in plan:
        if entry["kind"] != "story":
            captions.setdefault(entry.get("caption"), []).append(entry["name"])
    for names in captions.values():
        if len(names) > 1:
            problems.append(f"той самий підпис у кількох публікацій: {', '.join(names)}")
    return problems


def verify_draft(out: pathlib.Path, media_url: str = SITE_URL + "/ig-media", days: int | None = None,
                 probe=None) -> list[str]:
    """Усе, що можна сказати про чернетку без мережі. Порожній список — чернетка годиться."""
    probe = probe or probe_reel
    problems = []
    if not out.is_dir():
        return [f"нема теки {out}"]
    if out.stat().st_mode & 0o077:
        problems.append("тека чернетки відкрита іншим користувачам — потрібні права 700")
    try:
        records = ig_queue.load(out / QUEUE_NAME)
    except ig_queue.QueueError as exc:
        return problems + [f"{QUEUE_NAME}: {exc}"]
    if not records:
        return problems + [f"{QUEUE_NAME}: порожньо"]
    try:
        plan = json.loads((out / PLAN_NAME).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return problems + [f"{PLAN_NAME}: {exc}"]
    planned = {entry["name"]: entry for entry in plan}
    dates = sorted({ig_queue.parse_at(record["at"]).date() for record in records})
    span = (dates[-1] - dates[0]).days + 1
    if days is not None and span != days:
        problems.append(f"у черзі {span} днів, потрібно {days}")
    expected = {slot["name"]: slot for slot in build_schedule(dates[0], span)}
    names = [record["url"].rsplit("/", 1)[-1] for record in records]
    for name in sorted(set(expected) - set(names)):
        problems.append(f"{name}: за розкладом має бути, а в черзі нема")
    if set(names) != set(planned):
        problems.append(f"{PLAN_NAME} і {QUEUE_NAME} описують різні файли")
    prefix = media_url.rstrip("/") + "/"
    seen, previous, moments, hashes = set(), None, [], {}
    for record, name in zip(records, names, strict=True):
        try:
            ig_queue.check_record(record)
        except (ig_queue.QueueError, ig_publish.IgError) as exc:
            problems.append(f"{name}: {exc}")
            continue
        kind, when = record["type"], ig_queue.parse_at(record["at"])
        moments.append(when)
        slot = expected.get(name)
        if not slot or slot["kind"] != kind or slot["at"] != record["at"]:
            problems.append(f"{name}: такого запису в розкладі нема ({kind}, {record['at']})")
        if record["status"] != "wait":
            problems.append(f"{name}: status={record['status']}, у чернетці має бути wait")
        if record.get("ai") is not False:
            problems.append(f"{name}: ai має бути false — це справжні фото")
        if record.get("tag") not in TAGS:
            problems.append(f"{name}: tag={record.get('tag')!r}, потрібен один із {', '.join(TAGS)}")
        if name in seen:
            problems.append(f"{name}: повтор у черзі")
        seen.add(name)
        if previous and when < previous:
            problems.append(f"{name}: черга не за часом")
        previous = when
        files = [(record["url"], name)] + ([(record.get("cover") or "", name.replace(".mp4", "-cover.jpg"))] if kind == "reel" else [])
        for url, file in files:
            if url != prefix + file or not MEDIA_NAME_RE.fullmatch(file):
                problems.append(f"{file}: адреса не {prefix}{file} або ім'я не пройде маршрут /ig-media/")
        path = out / name
        if not path.is_file():
            problems.append(f"{name}: файла нема")
            continue
        digest = _file_hash(path)
        if digest in hashes.setdefault(when.date(), {}):
            problems.append(f"{name}: той самий кадр, що й {hashes[when.date()][digest]}, в один день")
        hashes[when.date()][digest] = name
        images = [name]
        if kind == "reel":
            images = [files[1][1]]
            problems.extend(f"{name}: {problem}" for problem in probe(path))
        for image_name in images:
            image_path = out / image_name
            if not image_path.is_file():
                problems.append(f"{image_name}: файла нема")
                continue
            if image_path.stat().st_size > MAX_BYTES:
                problems.append(f"{image_name}: {image_path.stat().st_size} байтів > {MAX_BYTES}")
            try:
                image_format, dimensions = image_info(image_path)
            except OSError as exc:
                problems.append(f"{image_name}: не читається як зображення ({exc})")
                continue
            if image_format != "JPEG" or dimensions != SIZES[kind]:
                problems.append(f"{image_name}: {image_format} {dimensions[0]}×{dimensions[1]}, потрібен JPEG "
                                f"{SIZES[kind][0]}×{SIZES[kind][1]}")
        text_file = path.with_suffix(".txt")
        if not text_file.is_file():
            problems.append(f"{text_file.name}: файла нема")
            continue
        text = text_file.read_text(encoding="utf-8").rstrip("\n")
        if kind == "story":
            line, _, note = text.partition("\n")
            problems.extend(f"{text_file.name}: {problem}" for problem in check_story_text(line, note))
        else:
            if text != record["caption"].rstrip("\n"):
                problems.append(f"{name}: підпис у черзі не збігається з {text_file.name}")
            problems.extend(f"{name}: {problem}" for problem in check_caption(record["caption"]))
    problems.extend(check_gaps(moments))
    problems.extend(check_plan(plan))
    preview = out / PREVIEW_NAME
    if not preview.is_file():
        problems.append(f"нема {PREVIEW_NAME}")
    else:
        if preview.stat().st_size > PREVIEW_MAX:
            problems.append(f"{PREVIEW_NAME}: {preview.stat().st_size} байтів > {PREVIEW_MAX}")
        if re.search(r'(src|href)="(https?:|//)', preview.read_text(encoding="utf-8")):
            problems.append(f"{PREVIEW_NAME}: є зовнішні адреси — файл має бути самодостатній")
    return problems


def count_kinds(out: pathlib.Path) -> dict:
    counts = {"story": 0, "post": 0, "reel": 0}
    for record in ig_queue.load(out / QUEUE_NAME):
        counts[record["type"]] = counts.get(record["type"], 0) + 1
    return counts


# ---------------------------------------------------------------- бібліотека: фото й факти із сайту

def sync_library(root: pathlib.Path, site: str = SITE_URL, fetcher: Fetcher | None = None,
                 today: datetime.date | None = None) -> list[str]:
    """Сайт → бібліотека: факти квартир і всі фото галерей як є. Уже завантажене не качається вдруге."""
    fetcher = fetcher or Fetcher()
    site = site.rstrip("/")
    root.mkdir(parents=True, exist_ok=True)
    os.chmod(root, 0o700)
    library = ig_library.Library(root).load()
    paths = parse_home(fetcher.get(site + "/").decode("utf-8", "replace"))
    if not paths:
        raise BatchError("на головній нема жодної квартири")
    apartments, fresh, seen = dict(library.apartments), set(), set()
    for path in paths:
        facts = parse_apartment(fetcher.get(site + path).decode("utf-8", "replace"))
        key = ig_library.slug(facts["name"])
        folder = root / key
        folder.mkdir(exist_ok=True)
        os.chmod(folder, 0o700)
        for url in facts.pop("photo_urls"):
            name = pathlib.PurePosixPath(urllib.parse.urlsplit(url).path).name
            if not name or name in seen:           # те саме фото у двох квартир — беремо один раз
                continue
            seen.add(name)
            fresh.add(f"{key}/{name}")
            if not (folder / name).exists():
                write_private(folder / name, fetcher.get(urllib.parse.urljoin(site + "/", url)))
        apartments[key] = {field: facts[field] for field in ("name", "amenities", "guests", "street", "city")}
    library.save_apartments(apartments)
    added = library.scan(today)
    for file in fresh:                             # усе, що стоїть у галереї сайту, — із сайту
        record = library.find(file)
        if record:
            record["source"] = "site"
    library.save()
    return added


def apply_notes(root: pathlib.Path, notes_file: pathlib.Path) -> list[str]:
    """Підсумок перегляду очима (JSON: {кадр: {"what", "quality", "views", "used"}}) → опис бібліотеки."""
    try:
        notes = json.loads(notes_file.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise BatchError(f"--notes: {exc}") from None
    library = ig_library.Library(root).load()
    missing = library.apply_notes(notes)
    library.save()
    return missing


# ---------------------------------------------------------------- збирання

def build(out: pathlib.Path, library_root: pathlib.Path, media_url: str, start: datetime.date, days: int,
          fonts_dir: str = "") -> list[str]:
    """Зібрати чернетку з бібліотеки, без мережі. Вертає рядки підсумку; невдала перевірка — BatchError."""
    tokens = read_tokens((ROOT / "static" / "styles.css").read_text(encoding="utf-8"))
    rubrics = load_rubrics()
    try:
        library = ig_library.Library(library_root).load()
        new_files = library.scan()
    except ig_library.LibraryError as exc:
        raise BatchError(f"бібліотека: {exc}") from None
    draft = out.name
    photos = [{"file": record["file"], "apartment": record["apartment"], "views": record["views"],
               "width": record["width"], "height": record["height"]} for record in library.photos()]
    history = {record["file"]: [use["date"] for use in record.get("used") or []
                                if use.get("draft") != draft and use.get("kind") != "reel" and use.get("date")]
               for record in library.records}
    slots = build_schedule(start, days)
    entries = plan_batch(slots, photos, library.apartments, rubrics, history)
    sizes = {photo["file"]: (photo["width"], photo["height"]) for photo in photos}
    out.mkdir(parents=True, exist_ok=True)
    os.chmod(out, 0o700)
    problems, contrasts, boards = [], [], {}
    with tempfile.TemporaryDirectory(prefix="ig-batch-") as temporary:
        work = pathlib.Path(temporary)
        jobs = []

        def add_job(key: str, spec: dict) -> None:
            page = work / f"{key}.html"
            page.write_text(card_html(spec, tokens, fonts_dir), encoding="utf-8")
            jobs.append({**card_job(spec), "html": str(page), "png": str(work / f"{key}.png"),
                         "bare": str(work / f"{key}-bare.png"), "key": key, "spec": spec})

        for entry in entries:
            stem = entry["name"].rsplit(".", 1)[0]
            if entry["kind"] == "reel":
                add_job(stem, {"kind": "reel", "theme": "dark", "label": entry["label"], "line": entry["line"],
                               "note": "", "window": REEL_WINDOW})
                add_job(stem + "-end", {"kind": "end", "theme": "dark", "label": entry["note"], "line": SITE_LABEL,
                                        "note": entry["label"], "window": None})
                continue
            window = None
            if entry["photos"]:
                window = window_size(*sizes[entry["photos"][0]], *WINDOW_MAX[entry["kind"]])
            add_job(stem, {"kind": entry["kind"], "theme": entry["theme"], "label": entry["label"], "line": entry["line"],
                           "note": entry["note"], "window": window})
        reports = {}
        for job, report in zip(jobs, shoot_cards([{key: value for key, value in job.items() if key != "spec"} for job in jobs], work),
                               strict=True):
            found, worst = check_card_shot(report, pathlib.Path(job["bare"]), job["spec"], tokens)
            problems.extend(f"{job['key']}: {problem}" for problem in found)
            contrasts.append(worst)
            reports[job["key"]] = report
        if problems:
            raise BatchError("картки не пройшли перевірку:\n  " + "\n  ".join(problems))
        image_module = _pillow()
        for entry in entries:
            stem = entry["name"].rsplit(".", 1)[0]
            if entry["kind"] == "reel":
                shots = [{"photo": library_root / shot["file"], "motion": shot["motion"]} for shot in entry["shots"]]
                made = make_reel(shots, work / f"{stem}.png", work / f"{stem}-end.png", window_box(reports[stem]),
                                 out / entry["name"])
                entry["seconds"] = round(made["seconds"], 2)
                save_jpeg(made["cover"], out / entry["cover"])
                boards[entry["name"]] = [_data_uri(frame, 300) for frame in made["board"]]
                write_private(out / f"{stem}.txt", entry["caption"] + "\n")
                continue
            with image_module.open(work / f"{stem}.png") as card:
                card = card.convert("RGB")
            if entry["photos"]:
                card = place_photo(card, library_root / entry["photos"][0], window_box(reports[stem]))
            save_jpeg(card, out / entry["name"])
            text = entry["caption"] if entry["kind"] == "post" else "\n".join(part for part in (entry["line"], entry["note"]) if part)
            write_private(out / f"{stem}.txt", text + "\n")
        for entry in entries:
            entry["rubric"] = rubrics["labels"][entry["tag"]]
        write_private(out / QUEUE_NAME, "".join(json.dumps(queue_record(entry, media_url), ensure_ascii=False) + "\n"
                                                for entry in entries))
        write_private(out / PLAN_NAME, json.dumps(entries, ensure_ascii=False, indent=1) + "\n")
        counts = count_kinds(out)
        with_photo = sum(1 for entry in entries if entry["kind"] == "story" and entry["photos"])
        summary = [
            f"Публикаций: {len(entries)} — историй {counts['story']}, постов с фото {counts['post']}, рилсов {counts['reel']}; "
            f"с {slots[0]['date']} по {slots[-1]['date']}.",
            f"Истории в {', '.join(STORY_TIMES)}; в {POST_TIME} — пост (вт, сб) или рилс (чт, вс). Время киевское.",
            f"Фото в библиотеке, годных к показу: {len(photos)}. Историй с фото: {with_photo}, карточек с текстом: "
            f"{counts['story'] - with_photo}. Одно фото — не чаще раза в {PHOTO_GAP_DAYS} дня и не дважды в день.",
            "Фото стоят в карточке целиком и без растягивания; текст на фото не лежит. "
            f"Худший контраст текста к фону {min(contrasts):.1f} (нужно не меньше {MIN_CONTRAST}).",
            "Рилсы — монтаж настоящих фото (плавный наезд и панорама), без звука; ничего не дорисовано.",
        ]
        if new_files:
            summary.append(f"Новых файлов в библиотеке: {len(new_files)} — взяты в работу.")
        write_private(out / PREVIEW_NAME, build_preview(out, entries, summary, tokens, boards))
    problems.extend(verify_draft(out, media_url, days))
    if problems:
        raise BatchError("чернетка не пройшла перевірку:\n  " + "\n  ".join(problems))
    uses = [{"file": file, "date": entry["date"], "kind": entry["kind"], "name": entry["name"]}
            for entry in entries for file in entry["photos"]]
    library.mark_used(draft, uses)
    library.save()
    summary.append(f"Файл-показ: {PREVIEW_NAME} в папке черновика.")
    return summary


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Чернетка пачки публікацій Instagram (нічого не публікує)")
    commands = parser.add_subparsers(dest="command", required=True)
    command = commands.add_parser("library", help="фото й факти із сайту → бібліотека")
    command.add_argument("--library", required=True, help="тека бібліотеки (поза репозиторієм)")
    command.add_argument("--site", default=SITE_URL)
    command.add_argument("--notes", default="", help="JSON з оцінками й видами кадрів (підсумок перегляду очима)")
    command.add_argument("--offline", action="store_true", help="сайт не читати: лише нові файли й --notes")
    for name in ("build", "check"):
        command = commands.add_parser(name)
        command.add_argument("--out", required=True, help="тека чернетки (поза репозиторієм)")
        command.add_argument("--media-url", default=SITE_URL + "/ig-media", help="публічна адреса каталогу файлів")
        command.add_argument("--days", type=int, default=14)
        if name == "build":
            command.add_argument("--library", required=True, help="тека бібліотеки")
            command.add_argument("--start", help="перший день РРРР-ММ-ДД (типово — завтра за Києвом)")
            command.add_argument("--fonts-dir", default="", help="тека з TTF, якщо шрифтів сайту нема в системі")
    args = parser.parse_args(argv)
    try:
        if args.command == "library":
            root = pathlib.Path(args.library)
            if args.offline:
                library = ig_library.Library(root).load()
                added = library.scan()
                library.save()
            else:
                added = sync_library(root, args.site)
            print(f"бібліотека: нових файлів {len(added)}")
            if args.notes:
                missing = apply_notes(root, pathlib.Path(args.notes))
                print(f"опис застосовано; без файла лишилися: {', '.join(missing) or 'нема'}")
            return 0
        out = pathlib.Path(args.out)
        if args.command == "check":
            problems = verify_draft(out, args.media_url, args.days)
            if problems:
                raise BatchError("чернетка не пройшла перевірку:\n  " + "\n  ".join(problems))
            counts = count_kinds(out)
            print(f"чернетка годиться: історій {counts['story']}, дописів {counts['post']}, роликів {counts['reel']}")
            return 0
        start = datetime.date.fromisoformat(args.start) if args.start else first_day()
        for line in build(out, pathlib.Path(args.library), args.media_url, start, args.days, args.fonts_dir):
            print(line)
        return 0
    except (BatchError, ig_queue.QueueError, ig_library.LibraryError, ValueError) as exc:
        print(f"ig_batch: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
