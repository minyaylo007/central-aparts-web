#!/usr/bin/env python3
"""Розбір охоплень Instagram: щодня зберегти цифри публікацій, раз на тиждень — одна таблиця
«що зайшло, що ні» за рубрикою, видом і годиною виходу.

ЧОМУ ЦЕ ІСНУЄ. Цифри історій Instagram віддає лише поки історія жива (добу), а звіт
ig_publish.py --insights ніде не зберігається й не знає ні рубрики, ні часу виходу. Тут знімок
пише цифри у файл, а звіт зводить останні відомі цифри кожної публікації.

    python3 scripts/ig_review.py snapshot              # таймер, двічі на день: рядок-знімок у файл
    python3 scripts/ig_review.py report [--days 7]     # таблиця в stdout
    python3 scripts/ig_review.py report --json

snapshot читає чергу (scripts/ig_queue.py; ЛИШЕ читання, файл черги не змінюється): записи done з
media_id, що вийшли за останні 30 днів. Вид — поле type (post | story | reel), рубрика — необов'язкове
поле tag запису черги (нема — «без рубрики»), час виходу — done_at (нема — at). По кожній публікації
GET /{media}/insights: reach, views, likes, comments, saved, shares; для історій — reach, views,
replies, navigation. По акаунту — followers_count. Метрику, якої API не віддав, знімок пропускає й
записує в missing — не падає. Історії, старші за 48 год, не запитуємо: API їх уже не віддає, їхні
цифри лишаються з попередніх знімків. Лише агрегати: ні імен, ні текстів коментарів, ні підписів.
Токен не друкується (клієнт ig_publish ріже його з текстів помилок).

report бере з файла знімків останнє відоме значення кожної метрики кожної публікації, що вийшла
за --days днів: середні за рубрикою, видом і годиною виходу (Київ), три найкращі й три найгірші за
reach, приріст підписників між першим і останнім знімком періоду. Група, де публікацій менше 5,
має позначку «мало данных» — за нею висновків не робити. Поруч — переходи на сайт і броні з
utm_source=instagram: переходи — зі своєї статистики сайту (ANALYTICS_DB), броні — зі статистики
бек-офісу (як scripts/sales_report.py; BACKOFFICE_URL, PUBLIC_API_KEY). Не задано — «нет данных».

Шляхи — лише з оточення або прапорців, типових значень нема: SITE_IG_STATS (файл знімків,
JSON-рядки), SITE_IG_QUEUE (черга), SITE_IG_ENV (файл ключів).

Код виходу: 0 — знімок записано / таблиця зійшлася; 1 — сума публікацій по групах не дорівнює
числу публікацій; 2 — не вдалося прочитати (черга, ключі, токен, файл знімків) або знімок порожній.
"""
import argparse
import datetime
import json
import os
import pathlib
import sqlite3
import sys
import urllib.parse
from zoneinfo import ZoneInfo

_HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(_HERE))
sys.path.insert(1, str(_HERE.parent))
import ig_publish  # noqa: E402
import sales_report  # noqa: E402

KYIV = ZoneInfo("Europe/Kyiv")
KINDS = ("post", "story", "reel")
POST_METRICS = ("reach", "views", "likes", "comments", "saved", "shares")
STORY_METRICS = ("reach", "views", "replies", "navigation")
ALL_METRICS = ("reach", "views", "likes", "comments", "saved", "shares", "replies", "navigation")
TABLE_METRICS = (("reach", "Охват"), ("views", "Просмотры"), ("likes", "Лайки"),
                 ("comments", "Комментарии"), ("saved", "Сохранения"), ("shares", "Репосты"),
                 ("replies", "Ответы"))
SNAPSHOT_DAYS = 30      # знімаємо публікації, що вийшли не раніше
STORY_LIVE_HOURS = 48   # історія живе добу; із запасом — потім API цифр не віддає
MIN_GROUP = 5           # менше публікацій у групі — «мало данных»
TOP = 3
TAG_CLIP = 40
NO_TAG = "без рубрики"
FEW = "мало данных"
DASH = "—"
NO_DATA = "нет данных"
SOURCE = "instagram"


class ReviewError(Exception):
    """Не вдалося прочитати чергу або файл знімків; текст — без значень ключів."""


def _when(value):
    """Рядок дати й часу → aware datetime; без зсуву — київський час; сміття → None."""
    if not isinstance(value, str) or not value:
        return None
    try:
        when = datetime.datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return when if when.tzinfo else when.replace(tzinfo=KYIV)


def _clean(value) -> str:
    """Рубрика йде в таблицю: без керівних символів і роздільника колонок, коротка."""
    if not isinstance(value, str):
        return ""
    text = "".join(ch if ch.isprintable() else " " for ch in value).replace("|", "/")
    return " ".join(text.split())[:TAG_CLIP]


def _number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _read_lines(path: pathlib.Path, what: str) -> tuple[list, int]:
    """JSON-рядки → (об'єкти, скільки рядків пропущено як не JSON-об'єкт)."""
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        reason = exc.strerror if isinstance(exc, OSError) else "не UTF-8"
        raise ReviewError(f"{what} не прочитан: {reason}") from None
    rows, bad = [], 0
    for line in text.splitlines():
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except ValueError:
            row = None
        if isinstance(row, dict):
            rows.append(row)
        else:
            bad += 1
    return rows, bad


def published(records: list, now: datetime.datetime, days: int = SNAPSHOT_DAYS) -> list:
    """Записи черги, що вийшли (done + media_id) за останні days днів → публікації для знімка.
    Підпис і сама адреса файла сюди не потрапляють — лише ім'я файла."""
    since = now - datetime.timedelta(days=days)
    out = []
    for record in records:
        media_id = record.get("media_id")
        kind = record.get("type")
        when = _when(record.get("done_at")) or _when(record.get("at"))
        if record.get("status") != "done" or not isinstance(media_id, str) or not media_id:
            continue
        if kind not in KINDS or when is None or when < since or when > now:
            continue
        url = record.get("url") if isinstance(record.get("url"), str) else ""
        link = record.get("permalink") if isinstance(record.get("permalink"), str) else ""
        out.append({"media_id": media_id, "kind": kind, "tag": _clean(record.get("tag")) or NO_TAG,
                    "at": when.astimezone(KYIV).isoformat(timespec="minutes"),
                    "file": urllib.parse.urlsplit(url).path.rsplit("/", 1)[-1][:80],
                    "permalink": link})
    return out


def take_snapshot(client, publications: list, now: datetime.datetime) -> dict:
    """Один знімок: followers_count і метрики кожної публікації. Мертвий токен (Meta 190) — IgError."""
    snap = {"ts": now.astimezone(KYIV).isoformat(timespec="seconds"), "followers_count": None,
            "media": [], "stories_expired": 0}
    try:
        count = client.call("GET", client.user_id, {"fields": "followers_count"}).get("followers_count")
        snap["followers_count"] = count if _number(count) else None
    except ig_publish.IgError as exc:
        if exc.code == ig_publish.TOKEN_ERROR_CODE:
            raise
    story_since = now - datetime.timedelta(hours=STORY_LIVE_HOURS)
    for item in publications:
        story = item["kind"] == "story"
        if story and _when(item["at"]) < story_since:
            snap["stories_expired"] += 1
            continue
        values, missing = ig_publish.fetch_metrics(
            client, f"{item['media_id']}/insights", STORY_METRICS if story else POST_METRICS)
        snap["media"].append(dict(item, values=values, missing=missing))
    return snap


def is_empty(snap: dict) -> bool:
    """Запитували — і не отримали жодного числа: такий знімок у файл не пишемо."""
    return snap["followers_count"] is None and not any(m["values"] for m in snap["media"])


def append_line(path: pathlib.Path, row: dict) -> None:
    """Дописати один рядок; новий файл — з правами 600."""
    data = (json.dumps(row, ensure_ascii=False) + "\n").encode("utf-8")
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
    try:
        os.write(fd, data)
    finally:
        os.close(fd)


def merge(snapshots: list) -> dict:
    """media_id → публікація з останнім відомим значенням кожної метрики. Пізніший знімок без
    метрики (історія згасла, API відмовив) раніше збережене число не затирає."""
    out = {}
    for snap in snapshots:
        for item in snap.get("media") or []:
            if not isinstance(item, dict) or not isinstance(item.get("media_id"), str):
                continue
            values = {k: v for k, v in (item.get("values") or {}).items() if k in ALL_METRICS and _number(v)}
            entry = out.setdefault(item["media_id"], {"values": {}})
            entry.update({k: item.get(k) for k in ("media_id", "kind", "tag", "at", "file", "permalink")})
            entry["values"].update(values)
    return out


def _avg(items: list, metric: str):
    got = [p["values"][metric] for p in items if metric in p["values"]]
    return round(sum(got) / len(got), 1) if got else None


def _groups(items: list, key) -> list:
    """Групи за key: число публікацій, середні за метриками, позначка «мало данных»."""
    buckets = {}
    for item in items:
        buckets.setdefault(key(item), []).append(item)
    rows = [{"group": name, "n": len(group), "few": len(group) < MIN_GROUP,
             "avg": {m: _avg(group, m) for m in ALL_METRICS}} for name, group in buckets.items()]
    rows.sort(key=lambda r: (r["avg"]["reach"] is None, -(r["avg"]["reach"] or 0), str(r["group"])))
    return rows


def _brief(item: dict) -> dict:
    return {"at": item["at"], "kind": item["kind"], "tag": item["tag"], "file": item.get("file") or "",
            "permalink": item.get("permalink") or "", "values": item["values"]}


def followers_growth(snapshots: list, since: datetime.datetime):
    """Перший і останній знімок періоду з числом підписників; менше двох — None."""
    points = []
    for snap in snapshots:
        ts = _when(snap.get("ts"))
        if ts is not None and ts >= since and _number(snap.get("followers_count")):
            points.append((ts, snap["followers_count"]))
    if len(points) < 2:
        return None
    points.sort(key=lambda p: p[0])
    (t0, first), (t1, last) = points[0], points[-1]
    return {"from": first, "to": last, "delta": last - first,
            "first_ts": t0.astimezone(KYIV).isoformat(timespec="minutes"),
            "last_ts": t1.astimezone(KYIV).isoformat(timespec="minutes")}


def summarize(snapshots: list, days: int, now: datetime.datetime) -> dict:
    since = now - datetime.timedelta(days=days)
    items = []
    for item in merge(snapshots).values():
        when = _when(item.get("at"))
        if when is None or when < since or item.get("kind") not in KINDS:
            continue
        item["tag"] = _clean(item.get("tag")) or NO_TAG
        item["hour"] = when.astimezone(KYIV).hour
        items.append(item)
    ranked = sorted((p for p in items if "reach" in p["values"]),
                    key=lambda p: (-p["values"]["reach"], p["at"]))
    by_hour = _groups(items, lambda p: p["hour"])
    by_hour.sort(key=lambda r: r["group"])
    summary = {"days": days, "publications": len(items), "with_reach": len(ranked),
               "by_tag": _groups(items, lambda p: p["tag"]),
               "by_kind": _groups(items, lambda p: p["kind"]),
               "by_hour": by_hour,
               "best": [_brief(p) for p in ranked[:TOP]],
               "worst": [_brief(p) for p in reversed(ranked[TOP:][-TOP:])],
               "followers": followers_growth(snapshots, since)}
    summary["consistent"] = all(sum(r["n"] for r in summary[k]) == len(items)
                                for k in ("by_tag", "by_kind", "by_hour"))
    return summary


def instagram_bookings(client, since_day: datetime.date) -> dict:
    """Броні сайту з utm_source=instagram, створені від since_day: створено, оплачено, скасовано, сума."""
    latest, _ = sales_report.latest_by_conv(sales_report.fetch_all(client))
    latest, _ = sales_report.filter_since(latest, since_day)
    own = {k: row for k, row in latest.items() if sales_report.source_key(row)[0].lower() == SOURCE}
    return sales_report.summarize(own)["total"]


def instagram_visits(db_path: str, days: int) -> int:
    """Сесії людей (не боти, з дією) з джерелом instagram за days днів; база — лише читання."""
    from analytics import queries
    con = sqlite3.connect(pathlib.Path(db_path).resolve().as_uri() + "?mode=ro", uri=True, timeout=3)
    try:
        con.row_factory = sqlite3.Row
        return sum(row["n"] for row in queries.sources(con, days, limit=100000)
                   if str(row["src"]).lower() == SOURCE)
    finally:
        con.close()


def site_side(days: int, since_day: datetime.date, sales_client=None, visits_db=None) -> dict:
    """Переходи й броні з Instagram. Чого не задано або не прочиталося — None і причина словами."""
    out = {"visits": None, "visits_note": NO_DATA, "bookings": None, "bookings_note": NO_DATA}
    try:
        if visits_db is None:
            from config import Config
            visits_db = Config.ANALYTICS_DB
        if visits_db:
            out["visits"], out["visits_note"] = instagram_visits(visits_db, days), ""
    except Exception as e:  # noqa: BLE001 — звіт не падає через сусідню статистику
        out["visits_note"] = f"{NO_DATA} (не прочитано: {type(e).__name__})"
    try:
        if sales_client is None:
            from config import Config
            if Config.PUBLIC_API_KEY:
                from api_client import get_client
                sales_client = get_client()
        if sales_client is not None:
            out["bookings"], out["bookings_note"] = instagram_bookings(sales_client, since_day), ""
    except sales_report.ReportError as e:
        out["bookings_note"] = f"{NO_DATA} (не прочитано: {e})"
    except Exception as e:  # noqa: BLE001 — текст винятку не друкуємо: у ньому адреса
        out["bookings_note"] = f"{NO_DATA} (не прочитано: {sales_report._failure_text(e)})"
    return out


def _table(head: list, lines: list) -> str:
    widths = [max(len(row[i]) for row in [head] + lines) for i in range(len(head))]

    def fmt(cells):
        return "| " + " | ".join(c.ljust(w) for c, w in zip(cells, widths)) + " |"

    return "\n".join([fmt(head), "|" + "|".join("-" * (w + 2) for w in widths) + "|"]
                     + [fmt(cells) for cells in lines])


def _shown(value) -> str:
    if value is None:
        return DASH
    return str(int(value)) if float(value).is_integer() else f"{value:.1f}"


def _group_table(title: str, rows: list, name=str) -> str:
    head = [title, "Публикаций"] + [label for _, label in TABLE_METRICS] + ["Пометка"]
    lines = [[name(r["group"]), str(r["n"])] + [_shown(r["avg"][m]) for m, _ in TABLE_METRICS]
             + [FEW if r["few"] else ""] for r in rows]
    return _table(head, lines)


def _pub_line(item: dict) -> str:
    v = item["values"]
    numbers = ", ".join(f"{label.lower()} {_shown(v[m])}" for m, label in TABLE_METRICS if m in v)
    where = item["permalink"] or item["file"] or DASH
    return f"  {item['at'][:16].replace('T', ' ')}  {item['kind']:<5}  {item['tag']}  —  {numbers}  ({where})"


def render(summary: dict, side: dict) -> str:
    days = summary["days"]
    out = [f"Instagram — разбор за {days} дн.: публикаций {summary['publications']}, "
           f"из них с охватом {summary['with_reach']}. Средние — на одну публикацию; прочерк — цифры нет."]
    if not summary["publications"]:
        out.append("Публикаций со снимками за период нет.")
    else:
        out += ["", "По рубрике:", _group_table("Рубрика", summary["by_tag"]),
                "", "По виду:", _group_table("Вид", summary["by_kind"]),
                "", "По часу выхода (Киев):", _group_table("Час", summary["by_hour"], lambda h: f"{h:02d}:00")]
        if any(r["few"] for k in ("by_tag", "by_kind", "by_hour") for r in summary[k]):
            out += ["", f"«{FEW}» — в группе меньше {MIN_GROUP} публикаций: по ней выводов не делать."]
        out += ["", "Лучшие по охвату:"] + ([_pub_line(p) for p in summary["best"]] or [f"  {NO_DATA}"])
        out += ["Худшие по охвату:"] + ([_pub_line(p) for p in summary["worst"]] or [f"  {NO_DATA}"])
        if summary["with_reach"] < 2 * TOP:
            out.append(f"  публикаций с охватом меньше {2 * TOP} — списки неполные.")
    grow = summary["followers"]
    if grow:
        out += ["", f"Подписчики: {grow['from']} → {grow['to']} ({grow['delta']:+d}), снимки "
                    f"{grow['first_ts'][:16].replace('T', ' ')} — {grow['last_ts'][:16].replace('T', ' ')}."]
    else:
        out += ["", f"Подписчики: {NO_DATA} (нужно два снимка в периоде)."]
    visits = side["visits_note"] if side["visits"] is None else str(side["visits"])
    out.append(f"Переходы на сайт из Instagram (люди, не боты): {visits}.")
    b = side["bookings"]
    if b is None:
        out.append(f"Брони из Instagram: {side['bookings_note']}.")
    else:
        total, currency = sales_report._money(b["paid_total"])
        out.append(f"Брони из Instagram: создано {b['created']}, оплачено {b['paid']}, "
                   f"отменено {b['cancelled']}, сумма оплаченных {total} {currency}.")
    return "\n".join(out)


def run_snapshot(args, now: datetime.datetime) -> int:
    if not args.stats:
        raise ReviewError("не задан файл снимков: переменная SITE_IG_STATS или --stats")
    if not args.queue:
        raise ReviewError("не задан файл очереди: переменная SITE_IG_QUEUE или --queue")
    stats = pathlib.Path(args.stats).expanduser()
    if not stats.parent.is_dir():
        raise ReviewError("каталога для файла снимков нет")
    records, bad = _read_lines(pathlib.Path(args.queue).expanduser(), "файл очереди")
    _, client = ig_publish.load_client(args.env)
    snap = take_snapshot(client, published(records, now), now)
    asked = len(snap["media"])
    if is_empty(snap):
        print("Снимок пуст: Instagram не отдал ни одной цифры — в файл ничего не записано", file=sys.stderr)
        return 2
    try:
        append_line(stats, snap)
    except OSError as exc:
        raise ReviewError(f"файл снимков не записан: {exc.strerror}") from None
    gaps = sorted({m for item in snap["media"] for m in item["missing"]})
    followers = NO_DATA if snap["followers_count"] is None else snap["followers_count"]
    print(f"ig_review: снимок записан — публикаций {asked}, подписчиков {followers}"
          + (f", историй старше {STORY_LIVE_HOURS} ч пропущено {snap['stories_expired']}"
             if snap["stories_expired"] else ""))
    if gaps:
        print("Метрики, которых API не отдал (пропущены): " + ", ".join(gaps), file=sys.stderr)
    if bad:
        print(f"Пропущено строк очереди не в формате JSON: {bad}", file=sys.stderr)
    return 0


def run_report(args, now: datetime.datetime, sales_client=None, visits_db=None) -> int:
    if not args.stats:
        raise ReviewError("не задан файл снимков: переменная SITE_IG_STATS или --stats")
    if args.days < 1:
        raise ReviewError("--days должен быть ≥ 1")
    snapshots, bad = _read_lines(pathlib.Path(args.stats).expanduser(), "файл снимков")
    summary = summarize(snapshots, args.days, now)
    since_day = (now - datetime.timedelta(days=args.days)).astimezone(KYIV).date()
    side = site_side(args.days, since_day, sales_client=sales_client, visits_db=visits_db)
    if args.json:
        print(json.dumps({**summary, "instagram_site": side}, ensure_ascii=False, indent=2))
    else:
        print(render(summary, side))
    if bad:
        print(f"Пропущено строк файла снимков не в формате JSON: {bad}", file=sys.stderr)
    if not summary["consistent"]:
        print("ПРОВЕРКА НЕ СОШЛАСЬ: сумма публикаций по группам не равна числу публикаций", file=sys.stderr)
        return 1
    return 0


def main(argv=None, now: datetime.datetime | None = None, sales_client=None, visits_db=None) -> int:
    ap = argparse.ArgumentParser(description="Разбор охватов Instagram: снимок цифр и недельная таблица.")
    sub = ap.add_subparsers(dest="command", required=True)
    snap = sub.add_parser("snapshot", help="дописать снимок цифр публикаций в файл")
    snap.add_argument("--queue", default=os.environ.get("SITE_IG_QUEUE"),
                      help="файл очереди, только чтение (по умолчанию — из SITE_IG_QUEUE)")
    snap.add_argument("--env", default=os.environ.get("SITE_IG_ENV"),
                      help="файл с IG_USER_ID и IG_ACCESS_TOKEN (по умолчанию — из SITE_IG_ENV)")
    rep = sub.add_parser("report", help="таблица «что зашло, что нет» по снимкам")
    rep.add_argument("--days", type=int, default=7, help="период в днях (по умолчанию 7)")
    rep.add_argument("--json", action="store_true", help="вывод в JSON вместо таблицы")
    for parser in (snap, rep):
        parser.add_argument("--stats", default=os.environ.get("SITE_IG_STATS"),
                            help="файл снимков, JSON-строки (по умолчанию — из SITE_IG_STATS)")
    args = ap.parse_args(argv)
    now = now or datetime.datetime.now(datetime.timezone.utc)
    try:
        if args.command == "snapshot":
            return run_snapshot(args, now)
        return run_report(args, now, sales_client=sales_client, visits_db=visits_db)
    except ReviewError as exc:
        print(f"ig_review: {exc}", file=sys.stderr)
        return 2
    except ig_publish.IgError as exc:
        if exc.code == ig_publish.TOKEN_ERROR_CODE:
            print("ig_review: токен Instagram недействителен (ошибка Meta 190) — снимок не сделан", file=sys.stderr)
        else:
            print(f"ig_review: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
