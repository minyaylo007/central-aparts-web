#!/usr/bin/env python3
"""Бібліотека матеріалів для Instagram: справжні фото (і згодом відео) та облік, де їх уже показано.

ЧОМУ ЦЕ ІСНУЄ. Кадрів мало, публікацій багато. Без обліку те саме фото виходить тричі на тиждень,
а нова зйомка лежить окремо й до пачки не потрапляє. Тут одна тека і один файл-опис:

    <бібліотека>/<квартира>/<файл>        оригінал як є: jpg, jpeg, png, webp (відео mp4, mov — лише облік)
    <бібліотека>/apartments.json           факти квартир зі сторінок сайту (назва, адреса, зручності)
    <бібліотека>/manifest.jsonl            по рядку JSON на файл

Рядок manifest.jsonl:

    file        шлях від кореня бібліотеки            apartment   тека квартири (ключ в apartments.json)
    what        що на кадрі, одним рядком             width, height, bytes, sha256
    source      site | shoot                          added       дата, коли файл помічено
    quality     good — брати; weak — слабкий сюжет, не брати; skip — не показувати взагалі
    views       [{"id", "focus", "subject", "amenity", "what"}] — які частини кадру годяться:
                focus 0…1 уздовж вільної осі; subject — ключ тексту в scripts/ig_rubrics.json;
                amenity — зручність, яку справді видно (назва як на сайті)
    used        [{"date", "kind", "name", "draft"}] — де й коли показано
    replaced_by файл більшого розміру з тим самим кадром (менший більше не береться)

Новий матеріал: покласти файл у теку квартири — наступне збирання пачки саме його помітить
(scan). Якщо це той самий кадр, що вже є, але більший (імена збігаються до службових хвостів
на зразок _6000_4000), він успадковує опис і види меншого, а менший позначається replaced_by.
Нове фото без опису береться з центру кадру; оцінку й види дописує людина (apply_notes).
Скрипт нічого не видаляє й нікуди не звертається.
"""

from __future__ import annotations

import datetime
import hashlib
import json
import os
import pathlib
import re
import tempfile

MANIFEST = "manifest.jsonl"
APARTMENTS = "apartments.json"
PHOTO_SUFFIXES = (".jpg", ".jpeg", ".png", ".webp")
VIDEO_SUFFIXES = (".mp4", ".mov")
QUALITIES = ("good", "weak", "skip")
DEFAULT_VIEW = {"id": "center", "focus": 0.5, "subject": "", "amenity": "", "what": ""}
_TAIL = re.compile(r"(_\d{3,5}_\d{3,5}|-enhanced|-nr|-\d)+$")
_TRANSLIT = dict(zip("абвгґдеєжзиіїйклмнопрстуфхцчшщьюя",
                     ("a", "b", "v", "h", "g", "d", "e", "ye", "zh", "z", "y", "i", "yi", "y", "k", "l", "m", "n", "o",
                      "p", "r", "s", "t", "u", "f", "kh", "ts", "ch", "sh", "shch", "", "yu", "ya"), strict=True))


class LibraryError(Exception):
    """Бібліотеку не можна прочитати або запис у ній хибний."""


def slug(name: str) -> str:
    """«Квартира A» → kvartyra-a: назва теки квартири."""
    text = "".join(_TRANSLIT.get(char, char) for char in name.strip().lower())
    return re.sub(r"[^a-z0-9]+", "-", text).strip("-") or "apartment"


def base_key(file: str) -> str:
    """Ключ кадру без службових хвостів: IMG_0262-Enhanced-NR-2_6000_4000.webp → img_0262."""
    return _TAIL.sub("", pathlib.PurePosixPath(file).stem.lower())


def sha256(path: pathlib.Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def image_size(path: pathlib.Path) -> tuple[int, int]:
    try:
        from PIL import Image
    except ImportError:
        raise LibraryError("потрібен Pillow (pip install -r requirements-dev.txt)") from None
    try:
        with Image.open(path) as image:
            return image.size
    except OSError as exc:
        raise LibraryError(f"{path.name}: не читається як зображення ({exc})") from None


def _write(path: pathlib.Path, text: str) -> None:
    """Запис через тимчасовий файл поруч: обірваний запуск не лишає пів-файла."""
    descriptor, temporary = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".")
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.chmod(temporary, 0o600)
        os.replace(temporary, path)
    except BaseException:
        pathlib.Path(temporary).unlink(missing_ok=True)
        raise


class Library:
    def __init__(self, root: pathlib.Path | str):
        self.root = pathlib.Path(root)
        self.records: list[dict] = []
        self.apartments: dict[str, dict] = {}

    # ------------------------------------------------------------ читання й запис

    def load(self) -> "Library":
        if not self.root.is_dir():
            raise LibraryError(f"нема теки бібліотеки {self.root}")
        manifest = self.root / MANIFEST
        self.records = []
        if manifest.is_file():
            for number, line in enumerate(manifest.read_text(encoding="utf-8").splitlines(), 1):
                if not line.strip():
                    continue
                try:
                    record = json.loads(line)
                except ValueError as exc:
                    raise LibraryError(f"{MANIFEST}, рядок {number}: {exc}") from None
                if not isinstance(record, dict) or not isinstance(record.get("file"), str):
                    raise LibraryError(f"{MANIFEST}, рядок {number}: потрібен об'єкт із полем file")
                self.records.append(record)
        facts = self.root / APARTMENTS
        if facts.is_file():
            try:
                self.apartments = json.loads(facts.read_text(encoding="utf-8"))
            except ValueError as exc:
                raise LibraryError(f"{APARTMENTS}: {exc}") from None
        return self

    def save(self) -> None:
        self.records.sort(key=lambda record: record["file"])
        _write(self.root / MANIFEST, "".join(json.dumps(record, ensure_ascii=False) + "\n" for record in self.records))

    def save_apartments(self, apartments: dict) -> None:
        self.apartments = apartments
        _write(self.root / APARTMENTS, json.dumps(apartments, ensure_ascii=False, indent=1) + "\n")

    def find(self, file: str) -> dict | None:
        return next((record for record in self.records if record["file"] == file), None)

    # ------------------------------------------------------------ нові файли

    def scan(self, today: datetime.date | None = None) -> list[str]:
        """Файли в теках квартир, яких ще нема в описі, → нові рядки. Вертає їхні шляхи."""
        today = today or datetime.date.today()
        known = {record["file"] for record in self.records}
        added = []
        for folder in sorted(path for path in self.root.iterdir() if path.is_dir()):
            for path in sorted(folder.iterdir()):
                suffix = path.suffix.lower()
                file = f"{folder.name}/{path.name}"
                if file in known or not path.is_file() or suffix not in PHOTO_SUFFIXES + VIDEO_SUFFIXES:
                    continue
                record = {"file": file, "apartment": folder.name, "what": "", "bytes": path.stat().st_size,
                          "sha256": sha256(path), "source": "shoot", "added": today.isoformat(), "used": []}
                if suffix in VIDEO_SUFFIXES:
                    record.update(media="video", quality="good", views=[])
                else:
                    width, height = image_size(path)
                    record.update(media="photo", width=width, height=height, quality="good",
                                  views=[dict(DEFAULT_VIEW)])
                    self._inherit(record)
                self.records.append(record)
                added.append(file)
        return added

    def _inherit(self, record: dict) -> None:
        """Той самий кадр більшого розміру заступає менший і бере його опис, види й історію показів."""
        key = (record["apartment"], base_key(record["file"]))
        for other in self.records:
            if other.get("media") != "photo" or other.get("replaced_by"):
                continue
            if (other["apartment"], base_key(other["file"])) != key:
                continue
            if other["width"] * other["height"] >= record["width"] * record["height"]:
                record["replaced_by"] = other["file"]       # новий файл менший — лишається в обліку, не береться
                return
            for field in ("what", "quality", "views"):
                record[field] = json.loads(json.dumps(other.get(field, record[field])))
            record["used"] = list(other.get("used") or [])
            other["replaced_by"] = record["file"]

    def apply_notes(self, notes: dict) -> list[str]:
        """Підсумок перегляду очима: {ключ кадру або шлях: {"what", "quality", "views", "used"}}.
        Вертає ключі, яким не знайшлося файла."""
        missing = []
        for key, note in notes.items():
            targets = [record for record in self.records
                       if record["file"] == key or (base_key(record["file"]) == base_key(key) and "/" not in key)]
            if not targets:
                missing.append(key)
                continue
            for record in targets:
                if note.get("quality") is not None:
                    if note["quality"] not in QUALITIES:
                        raise LibraryError(f"{key}: quality {note['quality']!r}, потрібне одне з {', '.join(QUALITIES)}")
                    record["quality"] = note["quality"]
                if note.get("what") is not None:
                    record["what"] = str(note["what"])
                if note.get("views") is not None:
                    record["views"] = [{**DEFAULT_VIEW, **view} for view in note["views"]]
                for use in note.get("used") or []:
                    if use not in record["used"]:
                        record["used"].append(use)
        return missing

    # ------------------------------------------------------------ що брати й що вже показано

    def photos(self) -> list[dict]:
        """Фото, які можна показувати: добрі, не заступлені більшим файлом, з відомою квартирою."""
        return [record for record in self.records
                if record.get("media") == "photo" and record.get("quality") == "good"
                and not record.get("replaced_by") and record.get("views") and record["apartment"] in self.apartments]

    def mark_used(self, draft: str, uses: list[dict]) -> None:
        """Записати покази чернетки draft. Повторне збирання тієї самої чернетки заміняє її покази,
        а не дописує другі. uses: [{"file", "date", "kind", "name"}]."""
        for record in self.records:
            record["used"] = [use for use in record.get("used") or [] if use.get("draft") != draft]
        for use in uses:
            record = self.find(use["file"])
            if record is None:
                raise LibraryError(f"{use['file']}: такого файла в бібліотеці нема")
            record["used"].append({"date": use["date"], "kind": use["kind"], "name": use["name"], "draft": draft})
        for record in self.records:
            record["used"].sort(key=lambda use: (use.get("date", ""), use.get("name", "")))
