"""MCP-сервер сайту лише на читання (P-2026-12-21-01): власник у застосунку Claude питає
«скільки людей було на сайті, чи дійшли до форми, що з Instagram» і отримує відповідь сам.

Транспорт — MCP Streamable HTTP без стану: POST /mcp з одним повідомленням JSON-RPC 2.0,
відповідь application/json; повідомлення без id (сповіщення) — 202 без тіла; GET і DELETE — 405.

ВХІД. Секрет — Config.MCP_SECRET (змінна SITE_MCP_SECRET, ≥ 32 знаки). Приймаємо його в заголовку
`Authorization: Bearer <секрет>` (або `X-Api-Key`), а якщо клієнт заголовків не вміє — у параметрі
адреси `?key=<секрет>`. НЕ в шляху: журнал доступу зворотного проксі пише шлях запиту, а query і
заголовки ріже; журнали самого сайту пишуть лише шлях без query. Секрету нема, він коротший за
32 знаки або не збігся (hmac.compare_digest) — 404 на все, включно з tools/list: адреса для
стороннього не існує.

ДАНІ — лише читання: база статистики (Config.ANALYTICS_DB) відкривається з mode=ro, файли черги й
знімків Instagram — SITE_IG_QUEUE / SITE_IG_STATS, а не задано — ig-queue.jsonl і ig-stats.jsonl у
тій самій теці, що й база. Жодного запису, жодного звернення до бек-офісу: броні й гроші — у
MCP бек-офісу. У відповідях нема sid, fbclid, fbp, visit_id, телефонів, адрес, URL з query.

ЖУРНАЛ: на кожен виклик інструмента — рядок `mcp_call tool=<імʼя> ok=<1|0> ms=<час>`, без
аргументів і значень.
"""
import datetime
import hmac
import json
import logging
import os
import pathlib
import sqlite3
import time
from zoneinfo import ZoneInfo

from flask import Blueprint, Response, abort, jsonify, request

from config import Config

logger = logging.getLogger(__name__)

bp = Blueprint("mcp", __name__)

SERVER_NAME = "central-aparts-site"
SERVER_VERSION = "1.0"
PROTOCOL_VERSIONS = ("2025-06-18", "2025-03-26", "2024-11-05")
MIN_SECRET_LEN = 32
MAX_BODY = 64 * 1024
MAX_DAYS = 90
MSG_CLIP = 120
CAPTION_CLIP = 60
KYIV = ZoneInfo("Europe/Kyiv")
_SCRIPTS = pathlib.Path(__file__).resolve().parent / "scripts"


# --------------------------------------------------------------------------- вхід

def _secret() -> str:
    s = Config.MCP_SECRET
    return s if len(s) >= MIN_SECRET_LEN else ""


def _offered() -> str:
    auth = request.headers.get("Authorization", "")
    if auth[:7].lower() == "bearer ":
        return auth[7:].strip()
    return request.headers.get("X-Api-Key", "").strip() or request.args.get("key", "")


def _authorized() -> bool:
    secret = _secret()
    offered = _offered()
    if not secret or not offered:
        return False
    return hmac.compare_digest(offered.encode("utf-8"), secret.encode("utf-8"))


# --------------------------------------------------------------------------- дані

def _days(args: dict) -> int:
    v = args.get("days", 7)
    if isinstance(v, bool) or not isinstance(v, (int, float, str)):
        raise ValueError("days — число дней")
    try:
        v = int(v)
    except ValueError:
        raise ValueError("days — число дней") from None
    return max(1, min(MAX_DAYS, v))


def _db():
    """База статистики лише на читання; не задана або нема файла — ValueError (текст для відповіді)."""
    path = Config.ANALYTICS_DB
    if not path or not os.path.exists(path):
        raise ValueError("статистика сайта не включена: базы нет")
    con = sqlite3.connect(pathlib.Path(path).resolve().as_uri() + "?mode=ro", uri=True, timeout=3)
    con.row_factory = sqlite3.Row
    return con


def _data_file(env_name: str, default_name: str) -> pathlib.Path | None:
    v = os.environ.get(env_name, "").strip()
    if v:
        return pathlib.Path(v)
    if Config.ANALYTICS_DB:
        return pathlib.Path(Config.ANALYTICS_DB).resolve().parent / default_name
    return None


def _script(name: str):
    """Модуль зі scripts/ (ig_review, ig_queue, ai_report) — та сама логіка, що в звітах, без копії."""
    import importlib
    import sys
    if str(_SCRIPTS) not in sys.path:
        sys.path.insert(0, str(_SCRIPTS))
    return importlib.import_module(name)


def _source_group(src: str) -> str:
    from analytics.ai import referrer_name
    s = (src or "").lower()
    if s.startswith("(") or not s:
        return "прямые / закладки"
    if "instagram" in s or s in ("ig", "l.instagram.com"):
        return "Instagram"
    if "facebook" in s or s in ("fb", "m.facebook.com", "l.facebook.com"):
        return "Facebook"
    if referrer_name(s, s):
        return "ИИ-помощники"
    if any(k in s for k in ("google", "bing", "yandex", "duckduckgo", "yahoo", "ecosia")):
        return "поиск"
    return "другие сайты"


def _short(text, n: int) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= n else text[: n - 1] + "…"


# --------------------------------------------------------------------------- інструменти

def site_visits(args: dict) -> tuple[str, dict]:
    from analytics import queries
    days = _days(args)
    con = _db()
    try:
        ov = queries.overview(con, days)
        by_day = queries.visitors_by_day(con, days)
        views = queries.views_by_day(con, days)
        devices = queries.devices_estimate(con, days)
        groups: dict = {}
        for r in queries.sources(con, days, limit=1000):
            g = _source_group(r["src"])
            groups[g] = groups.get(g, 0) + r["n"]
    finally:
        con.close()
    daily = [{"day": d["day"], "people": d["people"], "views": views.get(d["day"], 0),
              "left_without_action": d["passive"]} for d in by_day]
    sources = sorted(({"source": k, "people": v} for k, v in groups.items()),
                     key=lambda x: -x["people"])
    data = {"days": days, "people": ov["people"], "devices_estimate": devices,
            "views": ov["pages"], "mobile": ov["mobile"], "desktop": ov["people"] - ov["mobile"],
            "bots": ov["bots"], "by_day": daily, "sources": sources}
    lines = [f"Сайт за {days} дн.: людей {ov['people']} (устройств, оценка: {devices}), "
             f"просмотров {ov['pages']}; телефон {ov['mobile']}, компьютер {data['desktop']}; ботов {ov['bots']}.",
             "«Люди» — сессии с действием (клик, прокрутка, поле), без ботов.",
             "По дням (людей / просмотров): " + ", ".join(
                 f"{d['day'][5:]} {d['people']}/{d['views']}" for d in daily) + ".",
             "Откуда: " + (", ".join(f"{s['source']} {s['people']}" for s in sources) or "нет данных") + "."]
    return "\n".join(lines), data


def booking_funnel(args: dict) -> tuple[str, dict]:
    from analytics import queries
    days = _days(args)
    con = _db()
    try:
        fun = queries.funnel(con, days)
        calendar = queries.field_sessions(con, days, "hs-dates")
    finally:
        con.close()
    keep = ("home", "home_dates", "apt", "dates", "price", "form", "submit")
    steps = [{"step": s["key"], "label": s["label"], "sessions": s["n"], "of_first_pct": s["of_first_pct"]}
             for s in fun["steps"] if s["key"] in keep]
    steps.insert(1, {"step": "home_calendar", "label": "Открыли поле дат на главной (input#hs-dates)",
                     "sessions": calendar, "of_first_pct": None})
    side = [{"step": s["key"], "label": s["label"], "sessions": s["n"]} for s in fun["side"]]
    data = {"days": days, "steps": steps, "side": side}
    text = [f"Воронка брони за {days} дн. (сессии людей, без ботов):"]
    text += [f"- {s['label']}: {s['sessions']}"
             + (f" ({s['of_first_pct']} % от главной)" if s["of_first_pct"] is not None else "") for s in steps]
    text.append("Рядом: " + ", ".join(f"{s['label'].lower()} {s['sessions']}" for s in side) + ".")
    text.append("Брони и деньги — в коннекторе бек-офиса.")
    return "\n".join(text), data


def page_errors(args: dict) -> tuple[str, dict]:
    from analytics import queries
    days = _days(args)
    con = _db()
    try:
        e = queries.errors(con, days)
    finally:
        con.close()
    js = [{"type": "js", "message": _short(r["msg"], MSG_CLIP), "source": _short(r["src"], 60),
           "page": (r["path"] or "").split("?", 1)[0][:80], "count": r["n"], "sessions": r["sessions"]}
          for r in e["js"]]
    api = [{"type": "api", "request": r["api"], "status": r["status"], "count": r["n"]}
           for r in e["api"] if (r["status"] or 0) >= 400 or r["status"] == 0]
    data = {"days": days, "js": js, "api": api}
    text = [f"Ошибки страниц за {days} дн.: JavaScript — {len(js)} видов, ответы /api с ошибкой — {len(api)} видов."]
    text += [f"- JS «{r['message']}» на {r['page'] or '?'}: {r['count']} раз, сессий {r['sessions']}" for r in js[:10]]
    text += [f"- {r['request']} → {r['status'] or 'сеть'}: {r['count']} раз" for r in api[:10]]
    if not js and not api:
        text.append("Ошибок нет.")
    return "\n".join(text), data


def instagram_summary(args: dict) -> tuple[str, dict]:
    days = _days(args)
    stats = _data_file("SITE_IG_STATS", "ig-stats.jsonl")
    if stats is None or not stats.exists():
        raise ValueError("файла снимков Instagram нет")
    review = _script("ig_review")
    snapshots, _ = review._read_lines(stats, "файл снимков")
    now = datetime.datetime.now(datetime.timezone.utc)
    s = review.summarize(snapshots, days, now)
    by_kind = [{"kind": r["group"], "publications": r["n"], "avg_reach": r["avg"]["reach"],
                "avg_views": r["avg"]["views"]} for r in s["by_kind"]]
    visits = None
    if Config.ANALYTICS_DB and os.path.exists(Config.ANALYTICS_DB):
        visits = review.instagram_visits(Config.ANALYTICS_DB, days)
    f = s["followers"]
    followers = {"from": f["from"], "to": f["to"], "delta": f["delta"]} if f else None
    data = {"days": days, "publications": s["publications"], "by_kind": by_kind,
            "followers": followers, "site_visits_from_instagram": visits}
    kinds = ", ".join(f"{r['kind']} {r['publications']} (охват ср. {_n(r['avg_reach'])}, "
                      f"просмотры ср. {_n(r['avg_views'])})" for r in by_kind) or "нет"
    text = [f"Instagram за {days} дн.: публикаций {s['publications']} — {kinds}.",
            "Подписчики: " + (f"{f['from']} → {f['to']} ({f['delta']:+d})." if f else "нет данных (нужно два снимка)."),
            "Переходы на сайт из Instagram (люди): " + ("нет данных" if visits is None else str(visits)) + "."]
    return "\n".join(text), data


def _n(v) -> str:
    return "—" if v is None else (str(int(v)) if float(v).is_integer() else f"{v:.1f}")


def instagram_queue(args: dict) -> tuple[str, dict]:
    path = _data_file("SITE_IG_QUEUE", "ig-queue.jsonl")
    if path is None or not path.exists():
        raise ValueError("файла очереди Instagram нет")
    review = _script("ig_review")
    records, _ = review._read_lines(path, "файл очереди")
    now = datetime.datetime.now(KYIV)
    upcoming, errors = [], 0
    for r in records:
        when = review._when(r.get("at"))
        status = r.get("status")
        if status == "error":
            errors += 1
        if status not in ("wait", "sending") or when is None:
            continue
        upcoming.append({"at": when.astimezone(KYIV).isoformat(timespec="minutes"),
                         "type": r.get("type") if r.get("type") in ("post", "story", "reel") else "?",
                         "status": status, "overdue": when < now,
                         "caption": _short(r.get("caption"), CAPTION_CLIP)})
    upcoming.sort(key=lambda x: x["at"])
    ends = upcoming[-1]["at"] if upcoming else None
    data = {"upcoming": upcoming, "ends_at": ends, "errors": errors}
    if not upcoming:
        text = ["Очередь Instagram пуста: запланированных публикаций нет."]
    else:
        text = [f"В очереди {len(upcoming)}; последняя выйдет {ends[:16].replace('T', ' ')} — после этого очередь пуста."]
        text += [f"- {u['at'][:16].replace('T', ' ')} {u['type']}" + (" (просрочена)" if u["overdue"] else "")
                 + (f": {u['caption']}" if u["caption"] else "") for u in upcoming[:15]]
    if errors:
        text.append(f"Записей с ошибкой публикации: {errors}.")
    return "\n".join(text), data


def ai_bots(args: dict) -> tuple[str, dict]:
    days = _days(args)
    report = _script("ai_report")
    con = _db()
    try:
        d0 = report._since(days)
        hits = report.bot_hits(con, d0)
        guests = report.guests(con, d0)
    finally:
        con.close()
    bots = sorted(({"bot": b, "hits": sum(k.values()), "by_kind": k} for b, k in (hits or {}).items()),
                  key=lambda x: -x["hits"])
    from_ai = [{"source": k, "sessions": v[0], "with_action": v[1]} for k, v in guests.items() if v[0]]
    data = {"days": days, "bots": bots, "guests_from_ai": from_ai}
    text = [f"ИИ-роботы за {days} дн.: " + (", ".join(f"{b['bot']} {b['hits']}" for b in bots) or "заходов нет") + ".",
            "Гости от ИИ-помощников: " + (", ".join(f"{g['source']} {g['sessions']}" for g in from_ai) or "нет") + "."]
    return "\n".join(text), data


_DAYS_SCHEMA = {"type": "object", "properties": {"days": {
    "type": "integer", "minimum": 1, "maximum": MAX_DAYS, "default": 7,
    "description": "За сколько последних дней (по умолчанию 7)"}}, "additionalProperties": False}

TOOLS = {
    "site_visits": (site_visits, "Посещения сайта: люди и просмотры по дням, телефон/компьютер, "
                                 "откуда пришли (Instagram, поиск, прямые и т. д.).", _DAYS_SCHEMA),
    "booking_funnel": (booking_funnel, "Воронка брони: главная → поле дат → квартира → цена → форма → "
                                       "отправка формы. Только счётчики шагов, без броней и денег.", _DAYS_SCHEMA),
    "page_errors": (page_errors, "Ошибки страниц: ошибки JavaScript и ответы /api с ошибкой — "
                                 "что, на какой странице, сколько раз.", _DAYS_SCHEMA),
    "instagram_summary": (instagram_summary, "Instagram: публикации по видам, средний охват и просмотры, "
                                             "подписчики было → стало, переходы на сайт из Instagram.",
                          _DAYS_SCHEMA),
    "instagram_queue": (instagram_queue, "Очередь Instagram: что и когда выйдет дальше и когда очередь "
                                         "кончается.", {"type": "object", "properties": {},
                                                        "additionalProperties": False}),
    "ai_bots": (ai_bots, "ИИ-роботы: заходы по именам (GPTBot, ClaudeBot, Googlebot…) и гости, "
                         "пришедшие от ИИ-помощников.", _DAYS_SCHEMA),
}


# --------------------------------------------------------------------------- JSON-RPC

def _error(mid, code: int, message: str):
    return jsonify({"jsonrpc": "2.0", "id": mid, "error": {"code": code, "message": message}})


def _result(mid, result: dict):
    return jsonify({"jsonrpc": "2.0", "id": mid, "result": result})


def _call_tool(mid, params: dict):
    name = params.get("name")
    args = params.get("arguments") or {}
    if name not in TOOLS or not isinstance(args, dict):
        return _error(mid, -32602, "неизвестный инструмент или неверные аргументы")
    fn = TOOLS[name][0]
    t0 = time.monotonic()
    ok = 0
    try:
        text, data = fn(args)
        ok = 1
        result = {"content": [{"type": "text", "text": text}], "structuredContent": data, "isError": False}
    except ValueError as e:
        result = {"content": [{"type": "text", "text": f"Нет данных: {e}"}], "isError": True}
    except Exception as e:  # noqa: BLE001 — ответ без трейсбека; в журнал лишь тип
        logger.warning("mcp_tool_error tool=%s err=%s", name, type(e).__name__)
        result = {"content": [{"type": "text", "text": "Не удалось прочитать данные."}], "isError": True}
    finally:
        logger.info("mcp_call tool=%s ok=%d ms=%d", name, ok, int((time.monotonic() - t0) * 1000))
    return _result(mid, result)


def _dispatch(msg: dict):
    method = msg.get("method")
    mid = msg.get("id")
    params = msg.get("params") if isinstance(msg.get("params"), dict) else {}
    if "id" not in msg:                         # сповіщення (notifications/initialized тощо)
        return Response(status=202)
    if method == "initialize":
        asked = params.get("protocolVersion")
        version = asked if asked in PROTOCOL_VERSIONS else PROTOCOL_VERSIONS[0]
        return _result(mid, {
            "protocolVersion": version,
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": SERVER_NAME, "title": "Сайт апартаментов — посещения и Instagram",
                           "version": SERVER_VERSION},
            "instructions": "Только чтение: посещения сайта, воронка брони, ошибки страниц, Instagram, "
                            "ИИ-роботы. Брони и деньги — в коннекторе бек-офиса."})
    if method == "ping":
        return _result(mid, {})
    if method == "tools/list":
        return _result(mid, {"tools": [{"name": n, "description": d, "inputSchema": s}
                                       for n, (_, d, s) in TOOLS.items()]})
    if method == "tools/call":
        return _call_tool(mid, params)
    return _error(mid, -32601, "метод не поддерживается")


@bp.route("/mcp", methods=["GET", "POST", "DELETE"])
def mcp_endpoint():
    if not _authorized():
        abort(404)
    if request.method != "POST":
        return Response(status=405, headers={"Allow": "POST"})
    if (request.content_length or 0) > MAX_BODY:
        return _error(None, -32600, "слишком большой запрос"), 413
    try:
        msg = json.loads(request.get_data(cache=False, as_text=True) or "null")
    except ValueError:
        return _error(None, -32700, "неверный JSON"), 400
    if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0" or not isinstance(msg.get("method"), str):
        return _error(None, -32600, "ожидается одно сообщение JSON-RPC 2.0"), 400
    return _dispatch(msg)


@bp.after_request
def _no_store(response):
    response.headers["Cache-Control"] = "no-store"
    return response
