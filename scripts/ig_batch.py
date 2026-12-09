#!/usr/bin/env python3
"""Чернетка пачки публікацій для Instagram із фото, які вже стоять на сайті.

ЧОМУ ЦЕ ІСНУЄ. Черга (scripts/ig_queue.py) і таймер готові, але публікувати нічого: нема кадрів
і підписів. Цей скрипт збирає їх із того, що гість і так бачить на сайті, і кладе поруч один
файл-показ, який власник відкриває й бачить усі публікації такими, якими вони вийдуть.
Сам скрипт НІЧОГО не публікує і до Instagram / Meta не звертається взагалі.

    python3 scripts/ig_batch.py build --out <тека чернетки>     # зібрати (типово 14 днів, із завтра)
    python3 scripts/ig_batch.py check --out <тека чернетки>     # лише перевірити готову чернетку

Звідки дані. Звичайні GET публічних сторінок сайту: головна (перелік квартир) і сторінка кожної
квартири (назва, зручності, число гостей, адреса, фото). Не частіше 1 запиту на секунду; жодних
форм, /api/ і /book — такі адреси Fetcher не відкриває. Фото беруться ті самі, що в галереї.
Якщо є оригінали зйомки більшого розміру — тека з ними задається --originals: файл із тим самим
іменем (без розширення) заміняє завантажений із сайту.

Що виходить у теці чернетки (права 700, файли 600; імена плоскі — під маршрут /ig-media/<імʼя>):

    2026-12-10-post.jpg    допис: JPEG 1080×1350, ≤ 1 МБ, чисте фото без тексту (лише кадрування)
    2026-12-10-post.txt    підпис: 2–5 коротких рядків, заклик бронювати, далі до 8 хештегів
    2026-12-10-story.jpg   історія: JPEG 1080×1920, фото на весь кадр, один рядок тексту й адреса сайту
    2026-12-10-story.txt   рядок, що стоїть на кадрі історії (сама історія підпису не має)
    queue-draft.jsonl      чернетка черги у форматі scripts/ig_queue.py, усі записи status=wait
    preview.html           один самодостатній файл: кадри (зменшені, base64), дата, час, підпис

Розклад: N днів підряд, починаючи з наступного дня після запуску (або --start); допис о 10:00,
історія о 18:00 за Києвом. Квартири чергуються; один і той самий кадр двічі не береться.
Коли фото менше, ніж публікацій, одне фото дає кілька РІЗНИХ кадрів (ліва / права частина
широкого знімка) — скрипт каже про це прямо, числом повторів у підсумку й у файлі-показі.

Кадр історії — це HTML у стилі сайту (шрифти Cormorant Garamond та Inter, кольори — токени
static/styles.css), знятий Playwright із e2e (e2e/tools/ig-story-shot.mjs). Після знімка перевіряємо:
текст у безпечних полях (згори й знизу по 250 px), контраст тексту до найсвітлішого фону під ним
(WCAG ≥ 4.5), обидва шрифти справді знайшлися. Зображення не генеруються й не домальовуються —
лише кадрування й масштабування справжніх фото.

Файл --focus (JSON, необов'язковий) — підсумок перегляду очима: які частини якого фото брати.

    {"IMG_0001": {"post": [0.5, [0.1, "Фен"]], "story": [0.3], "amenity": "Wi-Fi"}}

    post / story   точки кадрування вздовж вільної осі: 0 — лівий (верхній) край, 0.5 — центр,
                   1 — правий (нижній); порожній список — це фото для такого кадру не брати
                   точка може бути парою [число, "зручність"] — що саме видно в цьому кадрі
    amenity        зручність для точок без пари; усі зручності — лише з переліку на сторінці квартири

Підписи складаються лише з фактів зі сторінки квартири. Цін, знижок, оцінок і відгуків тут нема
й бути не може: скрипт їх зі сторінки не читає.

Коди виходу: 0 — чернетка зібрана й пройшла перевірку; 1 — помилка або перевірка не пройшла.
Потрібні Pillow (кадрування) і, для історій, Node з Playwright у e2e (npm ci, npm run browsers).
"""

from __future__ import annotations

import argparse
import base64
import datetime
import html
import html.parser
import io
import json
import os
import pathlib
import re
import subprocess
import sys
import tempfile
import time
import urllib.parse
import urllib.request
import zoneinfo

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import ig_publish  # noqa: E402
import ig_queue  # noqa: E402

ROOT = pathlib.Path(__file__).resolve().parent.parent
SITE_URL = "https://central-aparts.store"
SITE_LABEL = "central-aparts.store"
BRAND = "Central Square Apartments"
LOCAL_TZ = zoneinfo.ZoneInfo("Europe/Kyiv")
USER_AGENT = "central-aparts-ig-batch/1.0"

POST_SIZE = (1080, 1350)
STORY_SIZE = (1080, 1920)
SIZES = {"post": POST_SIZE, "story": STORY_SIZE}
TIMES = {"post": "10:00", "story": "18:00"}
KINDS = ("post", "story")
MAX_BYTES = 1_000_000          # наша межа на кадр (Instagram приймає до 8 МБ)
SAFE_MARGIN = 250              # px згори й знизу історії, де інтерфейс Instagram перекриває кадр
SIDE_MARGIN = 64               # px від бічних країв історії
MIN_CONTRAST = 4.5             # WCAG AA для звичайного тексту
CAPTION_LINES = (2, 5)
CAPTION_LINE_MAX = 140         # «короткий рядок»: довший — це вже абзац
HASHTAGS_MAX = 8
STORY_LINE_MAX = 40
PREVIEW_MAX = 8 * 1024 * 1024
UPSCALE_WARN = 1.25            # фото розтягнуте більше ніж на чверть — кажемо про це вголос
SIDE_CROP_MAX_SHARE = 0.7      # бічні кадри мають сенс, коли кадр бере не більше 70 % вільної осі
DEFAULT_FOCUSES = (0.5, 0.0, 1.0)
FETCH_INTERVAL = 1.0
# те саме правило, що в маршруті /ig-media/<імʼя> (app.py); тест звіряє обидва
MEDIA_NAME_RE = re.compile(r"[A-Za-z0-9_-][A-Za-z0-9_.-]*\.(jpg|jpeg|mp4)")
FORBIDDEN_PATHS = ("/api/", "/book", "/coupon", "/lang/")
HASHTAGS = ("#Чернівці", "#апартаментиЧернівці", "#житлоЧернівці", "#подобовоЧернівці",
            "#CentralSquareApartments")
CTA = ("Бронюйте за посиланням у профілі.", "Забронювати — посилання в профілі.")
TOKENS = ("--espresso-deep", "--cream-text", "--oak")
QUEUE_NAME = "queue-draft.jsonl"
PREVIEW_NAME = "preview.html"
SHOT_TOOL = ROOT / "e2e" / "tools" / "ig-story-shot.mjs"
WEEKDAYS = ("пн", "вт", "ср", "чт", "пт", "сб", "нд")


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


def default_focuses(src_w: int, src_h: int, out_w: int, out_h: int) -> tuple[float, ...]:
    """Центр — завжди. Лівий і правий (верхній і нижній) кадри — лише коли кадр займає не більше
    SIDE_CROP_MAX_SHARE вільної осі: інакше вони майже збігаються з центральним."""
    left, top, right, bottom = crop_box(src_w, src_h, out_w, out_h)
    share = min((right - left) / src_w, (bottom - top) / src_h)
    return DEFAULT_FOCUSES if share <= SIDE_CROP_MAX_SHARE else DEFAULT_FOCUSES[:1]


def build_schedule(start: datetime.date, days: int) -> list[dict]:
    """days днів підряд від start: допис о 10:00 і історія о 18:00 (київський час, як у черзі)."""
    if days < 1:
        raise BatchError("днів має бути не менше одного")
    slots = []
    for offset in range(days):
        day = start + datetime.timedelta(days=offset)
        for kind in KINDS:
            slots.append({"day": offset, "date": day.isoformat(), "kind": kind, "time": TIMES[kind],
                          "at": f"{day.isoformat()}T{TIMES[kind]}", "name": f"{day.isoformat()}-{kind}.jpg"})
    return slots


def first_day(now: datetime.datetime | None = None) -> datetime.date:
    """Наступний день після запуску — за київським календарем."""
    now = now or datetime.datetime.now(LOCAL_TZ)
    return now.astimezone(LOCAL_TZ).date() + datetime.timedelta(days=1)


def plan_frames(apartments: list[dict], days: int) -> list[dict]:
    """Хто виходить у який день. apartments: [{"name", "photos": [{"stem", "post": (фокуси), "story": (…)}]}].

    Правила: квартири чергуються (допис дня i — квартира i, історія — наступна, тож за день видно
    обидві); кадр (фото + вид + фокус) не повторюється ніколи; спершу всі фото по одному разу,
    і лише потім — другі кадри тих самих фото; допис та історія одного дня — з різних фото.
    Вертає по два записи на день: {"day", "kind", "apt", "stem", "focus", "repeat"}."""
    if not apartments:
        raise BatchError("нема жодної квартири")
    count = len(apartments)
    pools = {}
    for kind in KINDS:
        for index, apartment in enumerate(apartments):
            photos = apartment["photos"]
            if kind == "story" and len(photos) > 1:      # історії починають з іншого кінця галереї
                half = len(photos) // 2
                photos = photos[half:] + photos[:half]
            rounds = max((len(photo[kind]) for photo in photos), default=0)
            pools[kind, index] = [(photo["stem"], photo[kind][turn]) for turn in range(rounds)
                                  for photo in photos if turn < len(photo[kind])]
    plan, used = [], {}
    for day in range(days):
        today = set()
        for shift, kind in enumerate(KINDS):
            order = [(day + shift + step) % count for step in range(count)]
            pick = None
            for strict in (True, False):
                for index in order:
                    pool = pools[kind, index]
                    for position, (stem, _focus) in enumerate(pool):
                        if strict and stem in today:
                            continue
                        pick = (index, position)
                        break
                    if pick:
                        break
                if pick:
                    break
            if not pick:
                raise BatchError(f"не вистачає кадрів: день {day + 1}, {kind} — фото на сайті замало")
            index, position = pick
            stem, focus = pools[kind, index].pop(position)
            today.add(stem)
            plan.append({"day": day, "kind": kind, "apt": index, "stem": stem, "focus": focus,
                         "repeat": used.get(stem, 0)})
            used[stem] = used.get(stem, 0) + 1
    return plan


# ---------------------------------------------------------------- тексти (лише факти зі сторінки)

def first_sentence(text: str) -> str:
    match = re.match(r"(.+?[.!?])(\s|$)", text.strip())
    return match.group(1) if match else text.strip()


def build_caption(facts: dict, turn: int, amenity: str = "") -> str:
    """Підпис допису: назва, один факт, зручності, заклик; порожній рядок; хештеги.
    turn — котрий це допис квартири: від нього залежить, який факт і які зручності показати."""
    place = ", ".join(part for part in (BRAND, facts.get("city")) if part)
    lines = [f"{facts['name']} — {place}."]
    options = []
    if facts.get("guests"):
        options.append(f"До {facts['guests']} гостей.")
    if facts.get("street"):
        options.append(f"Адреса: {', '.join(part for part in (facts['street'], facts.get('city')) if part)}.")
    sentence = first_sentence(facts.get("description") or "")
    if sentence and len(sentence) <= CAPTION_LINE_MAX:
        options.append(sentence)
    if options:
        lines.append(options[turn % len(options)])
    amenities = list(facts.get("amenities") or [])
    if amenities:
        start = amenities.index(amenity) if amenity in amenities else (turn * 3) % len(amenities)
        chosen = [amenities[(start + step) % len(amenities)] for step in range(min(3, len(amenities)))]
        lines.append("У квартирі: " + " · ".join(chosen) + ".")
    lines.append(CTA[turn % len(CTA)])
    return "\n".join(lines) + "\n\n" + " ".join(HASHTAGS)


def build_story_line(facts: dict, turn: int, amenity: str = "") -> str:
    """Один короткий рядок на кадр історії."""
    if amenity:
        return amenity
    options = []
    if facts.get("guests"):
        options.append(f"{facts['name']} · до {facts['guests']} гостей")
    if facts.get("street"):
        options.append(", ".join(part for part in (facts["street"], facts.get("city")) if part))
    if not options:                 # зручність без підказки не ставимо: на кадрі її може не бути
        options.extend(facts.get("amenities") or [])
    options = [line for line in options if len(line) <= STORY_LINE_MAX] or [facts["name"]]
    return options[turn % len(options)]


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


def queue_record(slot: dict, caption: str, media_url: str) -> dict:
    """Запис чернетки черги у форматі scripts/ig_queue.py; історія підпису не має."""
    return {"at": slot["at"], "type": slot["kind"], "url": f"{media_url.rstrip('/')}/{slot['name']}",
            "caption": caption if slot["kind"] == "post" else "", "ai": False, "status": "wait"}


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
    """Прямокутник тексту {"x","y","w","h"} має лежати в безпечних полях кадру історії."""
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


def render_frame(source: pathlib.Path, size: tuple[int, int], focus: float):
    """Справжнє фото → кадр потрібного розміру: лише кадрування й масштабування (Lanczos)."""
    image_module = _pillow()
    with image_module.open(source) as image:
        image = image.convert("RGB")
        box = crop_box(image.width, image.height, size[0], size[1], focus)
        return image.resize(size, image_module.Resampling.LANCZOS, box=box)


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


# ---------------------------------------------------------------- кадр історії: HTML + знімок

def story_html(photo_name: str, line: str, tokens: dict, fonts_dir: str = "") -> str:
    """Сторінка 1080×1920: фото на весь кадр, затемнення знизу, рядок і адреса сайту."""
    red, green, blue = parse_hex(tokens["--espresso-deep"])
    faces = ""
    if fonts_dir:
        base = pathlib.Path(fonts_dir).resolve().as_uri()
        faces = (f"@font-face{{font-family:'Cormorant Garamond';font-weight:600;src:url('{base}/CormorantGaramond-SemiBold.ttf')}}"
                 f"@font-face{{font-family:'Inter';font-weight:500;src:url('{base}/Inter-Medium.ttf')}}")
    width, height = STORY_SIZE
    return f"""<!doctype html>
<html lang="uk"><head><meta charset="utf-8"><style>
{faces}
:root{{--espresso-deep:{tokens['--espresso-deep']};--cream-text:{tokens['--cream-text']};--oak:{tokens['--oak']};}}
*{{margin:0;padding:0;box-sizing:border-box}}
html,body{{width:{width}px;height:{height}px;overflow:hidden;background:var(--espresso-deep)}}
.frame{{position:relative;width:{width}px;height:{height}px;background:url('{html.escape(photo_name)}') center/cover no-repeat}}
.scrim{{position:absolute;inset:0;background:linear-gradient(to top,
  rgba({red},{green},{blue},0.92) 0%, rgba({red},{green},{blue},0.86) 22%, rgba({red},{green},{blue},0.55) 34%, rgba({red},{green},{blue},0) 48%)}}
.text{{position:absolute;left:84px;right:84px;bottom:{SAFE_MARGIN + 40}px;color:var(--cream-text)}}
.rule{{width:96px;height:3px;background:var(--oak);margin-bottom:34px}}
.line{{font-family:'Cormorant Garamond',serif;font-weight:600;font-size:96px;line-height:1.08;white-space:nowrap;display:inline-block}}
.site{{font-family:'Inter',sans-serif;font-weight:500;font-size:34px;letter-spacing:0.08em;margin-top:30px;display:table}}
body.bare .text{{visibility:hidden}}
</style></head><body>
<div class="frame"><div class="scrim"></div>
<div class="text"><div class="rule"></div><div><span class="line" id="line">{html.escape(line)}</span></div>
<span class="site" id="site">{html.escape(SITE_LABEL)}</span></div></div>
</body></html>
"""


def shoot_stories(jobs: list[dict], work: pathlib.Path, runner=subprocess.run) -> list[dict]:
    """Знімки історій через Playwright із e2e. jobs: [{"html", "png", "bare"}] → розміри тексту й шрифти."""
    if not jobs:
        return []
    if not (SHOT_TOOL.parent.parent / "node_modules").is_dir():
        raise BatchError("нема e2e/node_modules: cd e2e && npm ci && npm run browsers")
    job_file = work / "story-jobs.json"
    job_file.write_text(json.dumps(jobs), encoding="utf-8")
    result = runner(["node", str(SHOT_TOOL), str(job_file)], cwd=str(SHOT_TOOL.parent.parent),
                    capture_output=True, text=True, timeout=600)
    if result.returncode != 0:
        raise BatchError(f"знімок історій не вдався: {(result.stderr or result.stdout).strip()[-400:]}")
    try:
        return json.loads(result.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        raise BatchError("знімок історій вернув не JSON") from None


def check_story_shot(report: dict, bare_png: pathlib.Path, text_rgb) -> tuple[list[str], float]:
    """Перевірка одного знімка: шрифти, безпечні поля, контраст до фону без тексту."""
    problems = []
    for family, found in (report.get("fonts") or {}).items():
        if not found:
            problems.append(f"шрифт {family} не знайдено — текст намальовано запасним")
    worst = None
    with _pillow().open(bare_png) as image:
        image = image.convert("RGB")
        for key in ("line", "site"):
            box = (report.get("boxes") or {}).get(key)
            if not box:
                problems.append(f"нема розмірів тексту {key}")
                continue
            problems.extend(f"{key}: {problem}" for problem in check_safe_box(box))
            left, top = max(0, int(box["x"])), max(0, int(box["y"]))
            right, bottom = min(image.width, int(box["x"] + box["w"]) + 1), min(image.height, int(box["y"] + box["h"]) + 1)
            if right <= left or bottom <= top:
                continue
            region = image.crop((left, top, right, bottom))
            region.thumbnail((160, 160))        # досить для оцінки фону, а рахується миттєво
            raw = region.tobytes()
            ratio = worst_contrast(text_rgb, [tuple(raw[index:index + 3]) for index in range(0, len(raw), 3)])
            worst = ratio if worst is None else min(worst, ratio)
            if ratio < MIN_CONTRAST:
                problems.append(f"{key}: контраст {ratio:.1f} < {MIN_CONTRAST}")
    return problems, worst or 0.0


# ---------------------------------------------------------------- файл-показ

def _thumb(path: pathlib.Path, width: int) -> str:
    with _pillow().open(path) as image:
        image = image.convert("RGB")
        image.thumbnail((width, width * 3))
        buffer = io.BytesIO()
        image.save(buffer, "JPEG", quality=72, optimize=True)
    return "data:image/jpeg;base64," + base64.b64encode(buffer.getvalue()).decode("ascii")


def build_preview(out: pathlib.Path, entries: list[dict], summary: list[str], tokens: dict) -> str:
    """Один самодостатній HTML: кадри вставлено зменшеними, зовнішніх адрес нема.
    Написи службові — російською: файл читає власник (тексти публікацій — як вийдуть, українською)."""
    days = {}
    for entry in entries:
        days.setdefault(entry["date"], {})[entry["kind"]] = entry
    blocks = []
    for number, (date, pair) in enumerate(sorted(days.items()), 1):
        day = datetime.date.fromisoformat(date)
        cells = []
        for kind, title, width in (("post", "Пост в ленту", 400), ("story", "История", 280)):
            entry = pair.get(kind)
            if not entry:
                continue
            notes = "".join(f'<p class="note">{html.escape(note)}</p>' for note in entry.get("notes", []))
            text = entry["caption"] if kind == "post" else f"На кадре: {entry['line']}"
            cells.append(
                f'<section class="card {kind}"><h3>{title} · {entry["time"]}</h3>'
                f'<img src="{_thumb(out / entry["name"], width)}" alt="{html.escape(entry["name"])}" width="{width}">'
                f'<pre>{html.escape(text)}</pre><p class="meta">{html.escape(entry["apartment"])} · {html.escape(entry["name"])}</p>'
                f"{notes}</section>")
        blocks.append(f'<article class="day"><h2>День {number} · {day.strftime("%d.%m.%Y")}, {WEEKDAYS[day.weekday()]}</h2>'
                      f'<div class="pair">{"".join(cells)}</div></article>')
    items = "".join(f"<li>{html.escape(line)}</li>" for line in summary)
    return f"""<!doctype html>
<html lang="ru"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex"><title>Instagram — черновик на показ</title><style>
:root{{--espresso:{tokens['--espresso-deep']};--cream:{tokens['--cream-text']};--oak:{tokens['--oak']};}}
*{{box-sizing:border-box}}
body{{margin:0;padding:24px 16px 64px;background:var(--cream);color:var(--espresso);font:16px/1.5 Inter,system-ui,-apple-system,'Segoe UI',sans-serif}}
main{{max-width:860px;margin:0 auto}}
h1{{font:600 34px/1.15 'Cormorant Garamond',Georgia,serif;margin:0 0 8px}}
h2{{font:600 24px/1.2 'Cormorant Garamond',Georgia,serif;margin:0 0 14px;padding-top:18px;border-top:2px solid var(--oak)}}
h3{{font-size:14px;letter-spacing:.06em;text-transform:uppercase;margin:0 0 10px}}
ul{{padding-left:20px;margin:8px 0 28px}}
.day{{margin-bottom:34px}}
.pair{{display:flex;flex-wrap:wrap;gap:20px;align-items:flex-start}}
.card{{background:#fff;border-radius:16px;padding:16px;flex:1 1 300px;min-width:0}}
.card img{{display:block;max-width:100%;height:auto;border-radius:10px;margin-bottom:12px}}
pre{{white-space:pre-wrap;word-break:break-word;font:inherit;margin:0 0 8px}}
.meta{{font-size:13px;opacity:.65;margin:0}}
.note{{font-size:13px;margin:6px 0 0;padding:6px 10px;border-radius:8px;background:var(--cream)}}
</style></head><body><main>
<h1>Instagram: черновик на показ</h1>
<p>Ничего не опубликовано. Ниже — все публикации такими, какими они выйдут: кадр, дата и время по Киеву, подпись.</p>
<ul>{items}</ul>
{"".join(blocks)}
</main></body></html>
"""


# ---------------------------------------------------------------- перевірка готової чернетки

def verify_draft(out: pathlib.Path, media_url: str = SITE_URL + "/ig-media") -> list[str]:
    """Усе, що можна сказати про чернетку без мережі. Порожній список — чернетка годиться."""
    problems = []
    queue = out / QUEUE_NAME
    if not out.is_dir():
        return [f"нема теки {out}"]
    if out.stat().st_mode & 0o077:
        problems.append("тека чернетки відкрита іншим користувачам — потрібні права 700")
    try:
        records = ig_queue.load(queue)
    except ig_queue.QueueError as exc:
        return problems + [f"{QUEUE_NAME}: {exc}"]
    if not records:
        problems.append(f"{QUEUE_NAME}: порожньо")
    seen_urls, seen_at, previous = set(), set(), None
    prefix = media_url.rstrip("/") + "/"
    for record in records:
        name = record["url"].rsplit("/", 1)[-1]
        if record["status"] != "wait":
            problems.append(f"{name}: status={record['status']}, у чернетці має бути wait")
        if not record["url"].startswith(prefix) or "/" in record["url"][len(prefix):]:
            problems.append(f"{name}: адреса не під {prefix}")
        if not MEDIA_NAME_RE.fullmatch(name):
            problems.append(f"{name}: ім'я не пройде маршрут /ig-media/")
        if record["url"] in seen_urls or (record["at"], record["type"]) in seen_at:
            problems.append(f"{name}: повтор у черзі")
        seen_urls.add(record["url"])
        seen_at.add((record["at"], record["type"]))
        when = ig_queue.parse_at(record["at"])
        if previous and when < previous:
            problems.append(f"{name}: черга не за часом")
        previous = when
        kind = record["type"]
        if kind not in SIZES:
            problems.append(f"{name}: у пачці лише дописи й історії, а тут {kind}")
            continue
        if when.strftime("%H:%M") != TIMES[kind]:
            problems.append(f"{name}: час {when:%H:%M}, для {kind} має бути {TIMES[kind]}")
        path = out / name
        if not path.is_file():
            problems.append(f"{name}: файла нема")
            continue
        size = path.stat().st_size
        if size > MAX_BYTES:
            problems.append(f"{name}: {size} байтів > {MAX_BYTES}")
        try:
            image_format, dimensions = image_info(path)
        except OSError as exc:
            problems.append(f"{name}: не читається як зображення ({exc})")
            continue
        if image_format != "JPEG" or dimensions != SIZES[kind]:
            problems.append(f"{name}: {image_format} {dimensions[0]}×{dimensions[1]}, потрібен JPEG "
                            f"{SIZES[kind][0]}×{SIZES[kind][1]}")
        text_file = path.with_suffix(".txt")
        if not text_file.is_file():
            problems.append(f"{text_file.name}: файла нема")
            continue
        text = text_file.read_text(encoding="utf-8").rstrip("\n")
        if kind == "post":
            if text != record["caption"].rstrip("\n"):
                problems.append(f"{name}: підпис у черзі не збігається з {text_file.name}")
            problems.extend(f"{name}: {problem}" for problem in check_caption(record["caption"]))
        elif not text or "\n" in text or len(text) > STORY_LINE_MAX:
            problems.append(f"{text_file.name}: на кадрі історії має бути один рядок до {STORY_LINE_MAX} знаків")
    preview = out / PREVIEW_NAME
    if not preview.is_file():
        problems.append(f"нема {PREVIEW_NAME}")
    else:
        if preview.stat().st_size > PREVIEW_MAX:
            problems.append(f"{PREVIEW_NAME}: {preview.stat().st_size} байтів > {PREVIEW_MAX}")
        if re.search(r'(src|href)="https?:', preview.read_text(encoding="utf-8")):
            problems.append(f"{PREVIEW_NAME}: є зовнішні адреси — файл має бути самодостатній")
    return problems


# ---------------------------------------------------------------- збирання

def load_focus(path: str) -> dict:
    if not path:
        return {}
    try:
        data = json.loads(pathlib.Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise BatchError(f"--focus: {exc}") from None
    if not isinstance(data, dict):
        raise BatchError("--focus: потрібен об'єкт {ім'я фото: {...}}")
    return data


def focus_points(points, amenity: str, apartment: dict) -> tuple[tuple[float, str], ...]:
    """Точки кадрування одного фото → ((фокус, зручність на кадрі), …).
    Точка — число або пара [число, "зручність"]; зручність має бути на сторінці квартири."""
    result = []
    for point in points:
        value, hint = (point[0], point[1]) if isinstance(point, (list, tuple)) else (point, amenity)
        if hint and hint not in apartment["amenities"]:
            raise BatchError(f"--focus: «{hint}» нема серед зручностей на сторінці «{apartment['name']}»")
        result.append((float(value), hint))
    return tuple(result)


def collect(fetcher: Fetcher, site: str, work: pathlib.Path, originals: str = "") -> list[dict]:
    """Сайт → квартири з фактами й локальними файлами фото."""
    site = site.rstrip("/")
    paths = parse_home(fetcher.get(site + "/").decode("utf-8", "replace"))
    if not paths:
        raise BatchError("на головній нема жодної квартири")
    local = {}
    if originals:
        for candidate in sorted(pathlib.Path(originals).iterdir()):
            if candidate.suffix.lower() in (".jpg", ".jpeg", ".png", ".webp"):
                local.setdefault(candidate.stem, candidate)
    apartments, seen = [], set()
    for path in paths:
        facts = parse_apartment(fetcher.get(site + path).decode("utf-8", "replace"))
        facts["photos"] = []
        for url in facts.pop("photo_urls"):
            stem = photo_stem(url)
            if stem in seen:                     # те саме фото у двох квартир — беремо один раз
                continue
            seen.add(stem)
            if stem in local:
                source = local[stem]
            else:
                suffix = pathlib.PurePosixPath(urllib.parse.urlsplit(url).path).suffix or ".img"
                source = work / f"src-{len(seen):03d}{suffix}"
                source.write_bytes(fetcher.get(urllib.parse.urljoin(site + "/", url)))
            _format, (width, height) = image_info(source)
            facts["photos"].append({"stem": stem, "source": source, "width": width, "height": height})
        apartments.append(facts)
    return apartments


def build(out: pathlib.Path, site: str, media_url: str, start: datetime.date, days: int,
          focus_file: str = "", originals: str = "", fonts_dir: str = "", fetcher: Fetcher | None = None) -> list[str]:
    """Зібрати чернетку. Вертає рядки підсумку; будь-яка невдала перевірка — BatchError."""
    focus = load_focus(focus_file)
    tokens = read_tokens((ROOT / "static" / "styles.css").read_text(encoding="utf-8"))
    text_rgb = parse_hex(tokens["--cream-text"])
    fetcher = fetcher or Fetcher()
    out.mkdir(parents=True, exist_ok=True)
    os.chmod(out, 0o700)
    with tempfile.TemporaryDirectory(prefix="ig-batch-") as temporary:
        work = pathlib.Path(temporary)
        apartments = collect(fetcher, site, work, originals)
        for apartment in apartments:
            for photo in apartment["photos"]:
                rule = focus.get(photo["stem"]) or {}
                for kind in KINDS:
                    points = rule.get(kind)
                    if points is None:
                        points = default_focuses(photo["width"], photo["height"], *SIZES[kind])
                    photo[kind] = focus_points(points, rule.get("amenity") or "", apartment)
        unknown = sorted(set(focus) - {photo["stem"] for apartment in apartments for photo in apartment["photos"]})
        if unknown:
            raise BatchError(f"--focus: таких фото на сайті нема: {', '.join(unknown)}")
        sources = {photo["stem"]: photo for apartment in apartments for photo in apartment["photos"]}
        plan = plan_frames(apartments, days)
        slots = build_schedule(start, days)
        turns, entries, jobs, problems = {}, [], [], []
        for slot, frame in zip(slots, plan, strict=True):
            facts, photo, kind = apartments[frame["apt"]], sources[frame["stem"]], slot["kind"]
            point, hint = frame["focus"]
            turn = turns.get((kind, frame["apt"]), 0)
            turns[kind, frame["apt"]] = turn + 1
            entry = {**slot, "apartment": facts["name"], "stem": frame["stem"], "focus": point,
                     "notes": [], "caption": "", "line": ""}
            factor = upscale_factor(photo["width"], photo["height"], *SIZES[kind])
            if factor > UPSCALE_WARN:
                entry["notes"].append(f"Фото с сайта маленькое ({photo['width']}×{photo['height']}): "
                                      f"кадр увеличен в {factor:.1f} раза, будет мягким")
            if frame["repeat"]:
                entry["notes"].append("Это фото уже было в пачке — здесь другая его часть или другой формат")
            image = render_frame(photo["source"], SIZES[kind], point)
            if kind == "post":
                save_jpeg(image, out / slot["name"])
                entry["caption"] = build_caption(facts, turn, hint)
                write_private(out / slot["name"].replace(".jpg", ".txt"), entry["caption"] + "\n")
            else:
                plain = turns.get(("plain", frame["apt"]), 0)      # рядки без підказки чергуються окремо
                turns["plain", frame["apt"]] = plain + (0 if hint else 1)
                entry["line"] = build_story_line(facts, plain, hint)
                base = work / f"{slot['date']}-base.jpg"
                image.save(base, "JPEG", quality=95)
                page = work / f"{slot['date']}-story.html"
                page.write_text(story_html(base.name, entry["line"], tokens, fonts_dir), encoding="utf-8")
                jobs.append({"html": str(page), "png": str(work / f"{slot['date']}-story.png"),
                             "bare": str(work / f"{slot['date']}-bare.png"), "name": slot["name"]})
                write_private(out / slot["name"].replace(".jpg", ".txt"), entry["line"] + "\n")
            entries.append(entry)
        contrasts = []
        for job, report in zip(jobs, shoot_stories(jobs, work), strict=True):
            found, worst = check_story_shot(report, pathlib.Path(job["bare"]), text_rgb)
            problems.extend(f"{job['name']}: {problem}" for problem in found)
            contrasts.append(worst)
            with _pillow().open(job["png"]) as shot:
                if shot.size != STORY_SIZE:
                    problems.append(f"{job['name']}: знімок {shot.size[0]}×{shot.size[1]}")
                save_jpeg(shot.convert("RGB"), out / job["name"])
        records = [queue_record(entry, entry["caption"], media_url) for entry in entries]
        write_private(out / QUEUE_NAME, "".join(json.dumps(record, ensure_ascii=False) + "\n" for record in records))
        photos = sum(len(apartment["photos"]) for apartment in apartments)
        repeats = sum(1 for frame in plan if frame["repeat"])
        soft = sum(1 for entry in entries if any("увеличен" in note for note in entry["notes"]))
        summary = [
            f"Публикаций: {len(entries)} — {days} постов и {days} историй, с {slots[0]['date']} по {slots[-1]['date']}; "
            f"пост в {TIMES['post']}, история в {TIMES['story']} по Киеву.",
            f"Квартир на сайте: {len(apartments)}, фото: {photos}.",
        ]
        if repeats:
            summary.append(f"Фото меньше, чем публикаций: {repeats} кадров сделаны из фото, которое уже было в пачке "
                           f"(другая часть снимка или другой формат). Один и тот же кадр дважды не выходит.")
        if soft:
            summary.append(f"Мягких кадров: {soft} — фото на сайте меньше нужного размера и увеличены. "
                           f"С оригиналами съёмки будет резко.")
        if contrasts:
            summary.append(f"Истории: текст в безопасных полях, худший контраст текста к фону {min(contrasts):.1f} "
                           f"(нужно не меньше {MIN_CONTRAST}).")
        write_private(out / PREVIEW_NAME, build_preview(out, entries, summary, tokens))
    problems.extend(verify_draft(out, media_url))
    if problems:
        raise BatchError("чернетка не пройшла перевірку:\n  " + "\n  ".join(problems))
    summary.append(f"Запросов к сайту: {fetcher.count}. Файл-показ: {out / PREVIEW_NAME}")
    return summary


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Чернетка пачки публікацій Instagram із фото сайту (нічого не публікує)")
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("build", "check"):
        command = commands.add_parser(name)
        command.add_argument("--out", required=True, help="тека чернетки (поза репозиторієм)")
        command.add_argument("--media-url", default=SITE_URL + "/ig-media", help="публічна адреса каталогу файлів")
        if name == "build":
            command.add_argument("--site", default=SITE_URL)
            command.add_argument("--start", help="перший день РРРР-ММ-ДД (типово — завтра за Києвом)")
            command.add_argument("--days", type=int, default=14)
            command.add_argument("--focus", default="", help="JSON із точками кадрування (див. докстрінг)")
            command.add_argument("--originals", default="", help="тека з оригіналами фото більшого розміру")
            command.add_argument("--fonts-dir", default="", help="тека з TTF, якщо шрифтів сайту нема в системі")
    args = parser.parse_args(argv)
    out = pathlib.Path(args.out)
    try:
        if args.command == "check":
            problems = verify_draft(out, args.media_url)
            if problems:
                raise BatchError("чернетка не пройшла перевірку:\n  " + "\n  ".join(problems))
            print(f"чернетка годиться: {out}")
            return 0
        start = datetime.date.fromisoformat(args.start) if args.start else first_day()
        for line in build(out, args.site, args.media_url, start, args.days, args.focus, args.originals, args.fonts_dir):
            print(line)
        return 0
    except (BatchError, ig_queue.QueueError, ValueError) as exc:
        print(f"ig_batch: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
