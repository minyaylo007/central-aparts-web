#!/usr/bin/env python3
"""Зведення продажів сайту за джерелами: звідки прийшов гість → скільки броней створено,
оплачено, скасовано і на яку суму. Лише читання статистики бек-офісу
(GET /api/public/bookings/stats), нічого не зберігає і нікуди не шле.

Запуск:
    python scripts/sales_report.py                    # усі броні з міткою conv_id
    python scripts/sales_report.py --since 2026-12-01 # створені з цієї дати (Київ)
    python scripts/sales_report.py --json
Адреса й ключ — лише з оточення через Config (BACKOFFICE_URL, PUBLIC_API_KEY).
У вивід не потрапляють ключ, адреса, visit_id, fbclid і fbp — лише utm_source,
utm_campaign, utm_content і числа.

Код виходу: 0 — таблиця зійшлася; 1 — сума рядків не дорівнює числу броней;
2 — статистику не вдалося прочитати.
"""
import argparse
import json
import os
import sys
from datetime import date, datetime, time, timezone
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

PAGE_LIMIT = 500      # найбільша сторінка за договором бек-офісу
MAX_PAGES = 200       # запобіжник від зациклення: 200 × 500 рядків сайту ще довго не буде
KYIV = ZoneInfo("Europe/Kyiv")

NO_LABEL = "без метки"
FBCLID_ONLY = "meta (fbclid)"
DASH = "—"
UTM_KEYS = ("utm_source", "utm_medium", "utm_campaign", "utm_content")
STATUSES = ("created", "paid", "cancelled")


class ReportError(Exception):
    """Статистику не вдалося прочитати; текст — без адреси й ключа."""


def fetch_all(client, max_pages: int = MAX_PAGES) -> list:
    """Усі рядки статистики з порожнього since, сторінка за сторінкою."""
    rows, since = [], ""
    for _ in range(max_pages):
        page = client.get_bookings_stats(since=since, limit=PAGE_LIMIT)
        if not isinstance(page, dict) or not isinstance(page.get("bookings"), list):
            raise ReportError("неожиданный ответ бек-офиса: нет списка bookings")
        rows.extend(page["bookings"])
        if not page.get("has_more"):
            return rows
        next_since = page.get("next_since")
        if not next_since or next_since == since:
            raise ReportError("бек-офис обещает продолжение, но next_since не сдвинулся")
        since = next_since
    raise ReportError(f"больше {max_pages} страниц — похоже на зацикливание")


def latest_by_conv(rows: list) -> tuple[dict, int]:
    """conv_id → останній рядок (рядок приходить знову при зміні статусу; порядок —
    за зростанням changed_at, тож пізніший перекриває). Другий елемент — скільки
    рядків без conv_id пропущено."""
    latest, skipped = {}, 0
    for row in rows:
        conv_id = row.get("conv_id") if isinstance(row, dict) else None
        if not isinstance(conv_id, str) or not conv_id:
            skipped += 1
            continue
        latest[conv_id] = row
    return latest, skipped


def _parse_ts(value):
    """ISO-мітка бек-офісу → aware datetime; без зони — UTC; сміття → None."""
    if not isinstance(value, str) or not value:
        return None
    try:
        ts = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return ts if ts.tzinfo else ts.replace(tzinfo=timezone.utc)


def filter_since(latest: dict, since_day: date) -> tuple[dict, int]:
    """Броні, створені від початку since_day за Києвом. Другий елемент — скільки
    броней без дати створення не увійшли."""
    start = datetime.combine(since_day, time.min, tzinfo=KYIV)
    kept, undated = {}, 0
    for conv_id, row in latest.items():
        created = _parse_ts(row.get("created_at"))
        if created is None:
            undated += 1
        elif created >= start:
            kept[conv_id] = row
    return kept, undated


def _clean(value) -> str:
    """Значення мітки приходить від гостя: без керівних символів і роздільника таблиці."""
    if not isinstance(value, str):
        return ""
    text = "".join(ch if ch.isprintable() else " " for ch in value).replace("|", "/")
    return " ".join(text.split())


def source_key(row: dict) -> tuple:
    """(utm_source, utm_campaign, utm_content) для рядка таблиці."""
    attribution = row.get("attribution")
    if not isinstance(attribution, dict):
        attribution = {}
    utm = {k: _clean(attribution.get(k)) for k in UTM_KEYS}
    if any(utm.values()):
        return (utm["utm_source"] or DASH, utm["utm_campaign"] or DASH,
                utm["utm_content"] or DASH)
    if _clean(attribution.get("fbclid")):
        return (FBCLID_ONLY, DASH, DASH)
    return (NO_LABEL, DASH, DASH)


def _empty_line() -> dict:
    return {"created": 0, "paid": 0, "cancelled": 0, "paid_total": {}}


def _add(line: dict, row: dict) -> None:
    line["created"] += 1
    status = row.get("status")
    if status == "cancelled":
        line["cancelled"] += 1
    elif status == "paid":
        line["paid"] += 1
        total = row.get("total")
        if isinstance(total, (int, float)) and not isinstance(total, bool):
            currency = _clean(row.get("currency")) or "?"
            line["paid_total"][currency] = line["paid_total"].get(currency, 0) + total


def summarize(latest: dict) -> dict:
    """{"rows": [...], "total": {...}, "bookings": N}. «created» — усі броні джерела
    в будь-якому статусі; «paid» і «cancelled» — з них."""
    groups, total = {}, _empty_line()
    for row in latest.values():
        _add(groups.setdefault(source_key(row), _empty_line()), row)
        _add(total, row)
    rows = [{"utm_source": k[0], "utm_campaign": k[1], "utm_content": k[2], **line}
            for k, line in groups.items()]
    rows.sort(key=lambda r: (-sum(r["paid_total"].values()), -r["paid"], -r["created"],
                             r["utm_source"], r["utm_campaign"], r["utm_content"]))
    return {"rows": rows, "total": total, "bookings": len(latest)}


def is_consistent(summary: dict) -> bool:
    """Сума «створено» по рядках = число унікальних conv_id = підсумок."""
    by_rows = sum(r["created"] for r in summary["rows"])
    return by_rows == summary["bookings"] == summary["total"]["created"]


def _num(value) -> str:
    return str(int(value)) if float(value).is_integer() else f"{value:.2f}"


def _money(paid_total: dict) -> tuple[str, str]:
    if not paid_total:
        return "0", DASH
    currencies = sorted(paid_total)
    return (" + ".join(_num(paid_total[c]) for c in currencies), " + ".join(currencies))


def render_table(summary: dict) -> str:
    head = ["Источник", "Кампания", "Объявление", "Создано", "Оплачено", "Отменено",
            "Сумма оплаченных", "Валюта"]
    lines = []
    for r in summary["rows"] + [{"utm_source": "Итого", "utm_campaign": "", "utm_content": "",
                                 **summary["total"]}]:
        lines.append([r["utm_source"], r["utm_campaign"], r["utm_content"], str(r["created"]),
                      str(r["paid"]), str(r["cancelled"]), *_money(r["paid_total"])])
    widths = [max(len(row[i]) for row in [head] + lines) for i in range(len(head))]

    def fmt(cells):
        return "| " + " | ".join(c.ljust(w) for c, w in zip(cells, widths)) + " |"

    out = [fmt(head), "|" + "|".join("-" * (w + 2) for w in widths) + "|"]
    out += [fmt(cells) for cells in lines]
    return "\n".join(out)


def _failure_text(e: Exception) -> str:
    """Причина без тексту винятку: у requests він несе адресу з query."""
    status = getattr(e, "status", None)
    if not isinstance(status, int):
        status = getattr(getattr(e, "response", None), "status_code", None)
    code = str(e) if type(e).__name__ == "BackofficeError" else ""
    parts = [type(e).__name__] + ([f"status={status}"] if isinstance(status, int) else []) \
        + ([f"error={code}"] if code else [])
    return " ".join(parts)


def main(argv=None, client=None) -> int:
    ap = argparse.ArgumentParser(description="Продажи сайта по источникам (только чтение).")
    ap.add_argument("--since", type=date.fromisoformat, metavar="ГГГГ-ММ-ДД",
                    help="только брони, созданные с этой даты (киевское время)")
    ap.add_argument("--json", action="store_true", help="вывод в JSON вместо таблицы")
    args = ap.parse_args(argv)

    try:
        if client is None:
            from api_client import get_client
            from config import Config
            if not Config.PUBLIC_API_KEY:
                print("PUBLIC_API_KEY не задан в окружении", file=sys.stderr)
                return 2
            client = get_client()
        rows = fetch_all(client)
    except ReportError as e:
        print(f"Статистику прочитать не удалось: {e}", file=sys.stderr)
        return 2
    except Exception as e:  # noqa: BLE001 — текст винятку не друкуємо: у ньому адреса
        print(f"Статистику прочитать не удалось: {_failure_text(e)}", file=sys.stderr)
        return 2

    latest, skipped = latest_by_conv(rows)
    undated = 0
    if args.since:
        latest, undated = filter_since(latest, args.since)
    summary = summarize(latest)
    ok = is_consistent(summary)
    unknown = sum(1 for r in latest.values() if r.get("status") not in STATUSES)

    if args.json:
        print(json.dumps({**summary, "consistent": ok}, ensure_ascii=False, indent=2))
    else:
        print(render_table(summary))
        period = f", созданных с {args.since.isoformat()}" if args.since else ""
        print(f"\nБроней{period}: {summary['bookings']} (строк статистики прочитано: {len(rows)}).")
        if not summary["bookings"]:
            print("Броней с меткой пока нет.")
    if skipped:
        print(f"Пропущено строк без conv_id: {skipped}", file=sys.stderr)
    if undated:
        print(f"Не вошли брони без даты создания: {undated}", file=sys.stderr)
    if unknown:
        print(f"Броней с неизвестным статусом (посчитаны только в «Создано»): {unknown}",
              file=sys.stderr)
    if not ok:
        print("ПРОВЕРКА НЕ СОШЛАСЬ: сумма «Создано» по строкам не равна числу броней",
              file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
