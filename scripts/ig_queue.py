#!/usr/bin/env python3
"""Черга публікацій в Instagram: один файл, один крок «опублікуй наступне».

ЧОМУ ЦЕ ІСНУЄ. Розклад публікацій не може жити в пам'яті сесії чи в чиємусь cron: він мовчки
зникає. Тут розклад — це файл, а публікує таймер: кожен запуск бере ОДИН запис, строк якого
настав, публікує його через scripts/ig_publish.py і пише підсумок назад у той самий файл.

    python3 scripts/ig_queue.py next --dry-run   # перевірити чергу й токен, нічого не створити й не записати
    python3 scripts/ig_queue.py next             # опублікувати один запис, строк якого настав

Файл черги — поза репозиторієм, шлях зі змінної SITE_IG_QUEUE (або --queue), типового значення нема.
Формат — JSON-рядки (один запис на рядок, UTF-8):

    {"at": "2027-01-15T19:00", "type": "reel", "url": "https://…/reels/01.mp4", "caption": "Текст…",
     "cover": "https://…/reels/01-cover.jpg", "ai": false, "status": "wait"}

    at        дата й час; без зсуву — київський час
    type      post (JPEG + підпис) | story (JPEG або MP4, без підпису) | reel (MP4 + підпис)
    url       публічна https-адреса файла — Meta забирає його сама
    caption   підпис (post і reel); в історії має бути порожній
    cover     обкладинка reel, https://….jpg — необов'язково
    ai        true — позначка «створено ШІ»
    tag       рубрика, необов'язково: на публікацію не впливає, за нею зводить scripts/ig_review.py
    status    wait → sending → done | error      (пише скрипт; руками — лише wait)
    permalink, media_id, done_at, error           (пише скрипт)

Правила, заради яких це написано:
  * один запис за запуск; беремо перший у файлі зі status=wait і at ≤ зараз, майбутні пропускаємо;
  * запис, що чекає й прострочений більше ніж на OVERDUE_HOURS годин, не публікується: після простою
    (мертвий токен, лежала машина) вчорашні історії й дописи не виходять підряд невпопад. Усі такі
    за один запуск стають error; далі, як завжди, виходить один запис, строк якого настав;
  * перед першим запитом на запис статус стає sending і файл зберігається — тож той самий запис
    вдруге не піде ні за яких обставин; запис, що лишився sending після обриву, стає error
    із проханням перевірити Instagram руками;
  * ролик чекаємо до 5 хвилин і НЕ повторюємо: повтор дає дубль. Не встиг — error, далі людина;
  * error не повторюється сам: виправити запис і поставити status=wait може лише людина;
  * токен недійсний (помилка Meta 190) — зрозумілий рядок і код 2; файл не змінюється: запис
    лишається wait, бо до публікації не дійшло, і вийде сам після нового токена (якщо не прострочиться).

Коди виходу: 0 — опубліковано або нема чого публікувати; 1 — помилка; 2 — токен недійсний.
"""

from __future__ import annotations

import argparse
import datetime
import fcntl
import json
import os
import pathlib
import sys
import tempfile
import time
import zoneinfo

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import ig_publish  # noqa: E402

LOCAL_TZ = zoneinfo.ZoneInfo("Europe/Kyiv")
TYPES = ("post", "story", "reel")
STATUSES = ("wait", "sending", "done", "error")
WAIT_IMAGE = 60
WAIT_VIDEO = ig_publish.STORY_WAIT_VIDEO   # 300 с: ролик чекаємо, а не повторюємо
EXIT_TOKEN = 2
ERROR_CLIP = 300
OVERDUE_HOURS = 24
OVERDUE = f"прострочено більше ніж на {OVERDUE_HOURS} год — не опубліковано"
TOKEN_LINE = ("токен Instagram недійсний (помилка Meta 190): новий видає лише власник акаунта "
              "в налаштуваннях застосунку Meta; до того публікацій не буде")
INTERRUPTED = "обірвано під час публікації: перевірити Instagram руками; сам не повторюється, щоб не було дубля"


class QueueError(Exception):
    """Чергу не можна читати або запис у ній хибний."""


def parse_at(value) -> datetime.datetime:
    if not isinstance(value, str):
        raise QueueError("at: потрібен рядок дати й часу")
    try:
        when = datetime.datetime.fromisoformat(value)
    except ValueError:
        raise QueueError(f"at: не дата й час: {value!r}") from None
    return when if when.tzinfo else when.replace(tzinfo=LOCAL_TZ)


def is_video(record: dict) -> bool:
    return record["type"] == "reel" or record["url"].lower().split("?", 1)[0].endswith(".mp4")


def check_record(record: dict) -> None:
    """Усе, що можна перевірити без мережі. Хибний запис — QueueError / IgError з причиною."""
    kind = record.get("type")
    if kind not in TYPES:
        raise QueueError(f"type: {kind!r}, потрібен один із {', '.join(TYPES)}")
    if record.get("status") not in STATUSES:
        raise QueueError(f"status: {record.get('status')!r}, потрібен один із {', '.join(STATUSES)}")
    parse_at(record.get("at"))
    url = record.get("url")
    if not isinstance(url, str) or not url:
        raise QueueError("url: потрібна публічна https-адреса файла")
    caption = record.get("caption") or ""
    if not isinstance(caption, str):
        raise QueueError("caption: потрібен рядок")
    if not isinstance(record.get("ai", False), bool):
        raise QueueError("ai: потрібне true або false")
    cover = record.get("cover") or ""
    if kind == "post":
        ig_publish.check_image_url(url)
        ig_publish.check_caption(caption)
    elif kind == "story":
        ig_publish.check_story_url(url, is_video(record))
        if caption:
            raise QueueError("caption: історія підпису не приймає — текст має бути на кадрі")
    else:
        ig_publish.check_story_url(url, True)
        ig_publish.check_caption(caption)
    if cover:
        if kind != "reel":
            raise QueueError("cover: обкладинка буває лише в reel")
        ig_publish.check_image_url(cover)


def load(path: pathlib.Path) -> list[dict]:
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise QueueError(f"чергу не прочитано: {exc}") from None
    records = []
    for number, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        try:
            record = json.loads(line)
        except ValueError:
            raise QueueError(f"рядок {number}: не JSON") from None
        if not isinstance(record, dict):
            raise QueueError(f"рядок {number}: потрібен об'єкт")
        try:
            check_record(record)
        except (QueueError, ig_publish.IgError) as exc:
            # готові й помилкові записи не чіпаємо: хибний рядок заважає лише тоді, коли йому ще виходити
            if record.get("status") in ("done", "error"):
                records.append(record)
                continue
            raise QueueError(f"рядок {number}: {exc}") from None
        records.append(record)
    return records


def save(path: pathlib.Path, records: list[dict]) -> None:
    """Атомарно: тимчасовий файл поруч (0600) + os.replace."""
    fd, tmp = tempfile.mkstemp(prefix=".ig-queue.", dir=str(path.parent))
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            for record in records:
                fh.write(json.dumps(record, ensure_ascii=False) + "\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass
        raise


def is_overdue(record: dict, now: datetime.datetime) -> bool:
    """Чекає, а строк минув більше ніж OVERDUE_HOURS годин тому — такий уже не виходить."""
    return record["status"] == "wait" and now - parse_at(record["at"]) > datetime.timedelta(hours=OVERDUE_HOURS)


def pick(records: list[dict], now: datetime.datetime) -> dict | None:
    """Перший у файлі запис зі status=wait, строк якого настав і ще не прострочений."""
    for record in records:
        if record["status"] == "wait" and parse_at(record["at"]) <= now and not is_overdue(record, now):
            return record
    return None


def label(record: dict) -> str:
    return f"{record['type']} {record['at']} {record['url'].rsplit('/', 1)[-1]}"


def publish_record(client, record: dict, sleep) -> tuple[str, str, str]:
    """Один запис → (media_id, permalink, зауваження). Рівно одна спроба."""
    kind, ai = record["type"], bool(record.get("ai", False))
    caption = record.get("caption") or ""
    if kind == "post":
        media_id, link = ig_publish.publish(client, record["url"], caption, WAIT_IMAGE, sleep=sleep, ai=ai)
        return media_id, link, ""
    if kind == "story":
        video = is_video(record)
        media_id, product, link = ig_publish.publish_story(
            client, record["url"], video, WAIT_VIDEO if video else WAIT_IMAGE, sleep=sleep, ai=ai)
        expected = "STORY"
    else:
        media_id, product, link = ig_publish.publish_reel(
            client, record["url"], caption, WAIT_VIDEO, sleep=sleep, cover_url=record.get("cover") or None, ai=ai)
        expected = "REELS"
    # уже опубліковано: розбіжність типу — зауваження в записі, а не привід публікувати ще раз
    note = "" if product == expected else f"опубліковано, але тип {product or '—'}, а не {expected}"
    return media_id, link, note


def dry_run(client, records: list[dict], now: datetime.datetime) -> int:
    overdue = [r for r in records if is_overdue(r, now)]
    waiting = [r for r in records if r["status"] == "wait" and not is_overdue(r, now)]
    due = pick(records, now)
    target = due or (min(waiting, key=lambda r: parse_at(r["at"])) if waiting else None)
    notes = []
    if target:
        video = is_video(target)
        limit = ig_publish.REEL_VIDEO_MAX if target["type"] == "reel" else ig_publish.STORY_VIDEO_MAX
        notes.append(ig_publish.check_story_remote(target["url"], video, video_max=limit))
        if target.get("cover"):
            notes.append("обкладинка: " + ig_publish.check_story_remote(target["cover"], False))
    me = client.call("GET", "me", {"fields": "username"})
    stuck = sum(1 for r in records if r["status"] == "sending")
    print(f"dry-run ok: @{me.get('username', '?')}, записів {len(records)}, чекає {len(waiting)}"
          + (f", обірваних {stuck}" if stuck else ""))
    for record in overdue:
        print(f"не вийде: {label(record)}: {OVERDUE}")
    if target:
        print(f"{'зараз вийшов би' if due else 'наступний'}: {label(target)}: {'; '.join(notes)}")
    else:
        print("черга порожня: записів зі status=wait нема")
    print("нічого не створено й не записано")
    return 0


def run_next(queue: pathlib.Path, env: str | None, dry: bool, now: datetime.datetime | None = None,
             sleep=time.sleep) -> int:
    now = now or datetime.datetime.now(datetime.timezone.utc)
    with open(queue, "r", encoding="utf-8") as lock:
        # один запуск за раз: таймер і ручний запуск не візьмуть той самий запис
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise QueueError("черга зайнята іншим запуском — цей нічого не робив") from None
        records = load(queue)
        _, client = ig_publish.load_client(env)
        if dry:
            return dry_run(client, records, now)

        # під замком sending означає одне: попередній запуск обірвався посеред публікації
        stuck = [r for r in records if r["status"] == "sending"]
        if stuck:
            for record in stuck:
                record["status"], record["error"] = "error", INTERRUPTED
            save(queue, records)
            for record in stuck:
                print(f"ig_queue: {label(record)}: {INTERRUPTED}", file=sys.stderr)
            return 1

        overdue = [r for r in records if is_overdue(r, now)]
        record = pick(records, now)
        if record is None and not overdue:
            print("ig_queue: нема чого публікувати")
            return 0

        # читання перед записом: мертвий токен ловимо тут, поки нічого не створено й файл не змінено
        client.call("GET", "me", {"fields": "username"})

        if overdue:
            for item in overdue:
                item["status"], item["error"] = "error", OVERDUE
            save(queue, records)
            for item in overdue:
                print(f"ig_queue: {label(item)}: {OVERDUE}", file=sys.stderr)
        if record is None:
            print("ig_queue: нема чого публікувати")
            return 0

        record["status"] = "sending"
        record.pop("error", None)
        save(queue, records)
        try:
            media_id, link, note = publish_record(client, record, sleep)
        except ig_publish.IgError as exc:
            record["status"], record["error"] = "error", str(exc)[:ERROR_CLIP]
            save(queue, records)
            raise
        except BaseException:
            record["status"], record["error"] = "error", INTERRUPTED
            save(queue, records)
            raise
        record["status"] = "done"
        record["media_id"], record["permalink"] = media_id, link
        record["done_at"] = now.astimezone(LOCAL_TZ).isoformat(timespec="seconds")
        if note:
            record["error"] = note
        save(queue, records)
        print(f"ig_queue: опубліковано {label(record)}: {link}" + (f" ({note})" if note else ""))
        return 0


def main(argv=None, now: datetime.datetime | None = None, sleep=time.sleep) -> int:
    ap = argparse.ArgumentParser(description="Черга публікацій в Instagram (див. docstring).")
    sub = ap.add_subparsers(dest="command", required=True)
    nxt = sub.add_parser("next", help="опублікувати один запис, строк якого настав")
    nxt.add_argument("--queue", default=os.environ.get("SITE_IG_QUEUE"),
                     help="файл черги, JSON-рядки (типово — зі змінної SITE_IG_QUEUE)")
    nxt.add_argument("--env", default=os.environ.get("SITE_IG_ENV"),
                     help="файл з IG_USER_ID і IG_ACCESS_TOKEN (типово — зі змінної SITE_IG_ENV)")
    nxt.add_argument("--dry-run", action="store_true", help="лише перевірки й читання; нічого не створює й не пише")
    args = ap.parse_args(argv)
    try:
        if not args.queue:
            raise QueueError("не задано файл черги: змінна SITE_IG_QUEUE або --queue")
        queue = pathlib.Path(args.queue).expanduser()
        if not queue.is_file():
            raise QueueError(f"файла черги нема: {queue}")
        return run_next(queue, args.env, args.dry_run, now=now, sleep=sleep)
    except ig_publish.IgError as exc:
        if exc.code == ig_publish.TOKEN_ERROR_CODE:
            print(f"ig_queue: {TOKEN_LINE}", file=sys.stderr)
            return EXIT_TOKEN
        print(f"ig_queue: {exc}", file=sys.stderr)
        return 1
    except QueueError as exc:
        print(f"ig_queue: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
