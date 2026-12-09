#!/usr/bin/env python3
"""Сторож журналу сайту: ошибка чи warning → рядок дирижеру.

Без моделі й без мережі. Раз на 10 хв (таймер <юніт>-logwatch.timer) читає:
- `journalctl --user -u <юніт>` з останнього курсора;
- стан юніта: не active або виріс NRestarts;
- базу статистики (лише читання): помилки JS (je; крім SyntaxError чужого скрипта в сесії
  без жодної дії — foreign_parse_error), відповіді /api/* з кодом 5xx або
  довші за 10 с (ap; фонові вкладки без часу, див. analytics/clean.py).

Маяк статистики (з 30.10): рядки INFO analytics_beacon_stats accepted=N (analytics/__init__.py,
раз на годину на процес і одразу на першу пачку після тиші). 24 год без жодної прийнятої
пачки — одне повідомлення, не частіше разу на добу: «гостей нема» і «запис зламався» тепер
розрізняє журнал, а не здогад. Відлік — з першого прогону сторожа (стан beacon_ok).

Ловить ERROR, CRITICAL, Traceback, WARNING. http_404 (і WARNING — наші адреси, і INFO —
чужі, з 30.10) — лише коли той самий шлях повторився 5+ разів за годину: поодинокі 404 від
ботів — шум, а битий зовнішній лінк, який гості відкривають, повторюється. http_404 scan=1 не
рахується зовсім (з 24.10): повтор сканера — не наша поломка, сканери й так видно в
журналі сайту як INFO.

Підпис = рівень + подія + шлях (або call=), цифри → N, підозрілі сегменти → :x.
Лічильник 404 — за ТОЧНИМ шляхом (без query, цифри як є): /.env.aws і /.boto обидва
показуються як /:x, але рахуються окремо, бо інакше сканер із 31 різним шляхом за
секунду виглядав би як «один шлях ×31». Сирого шляху в стані нема — лише його sha256
(перші 12 знаків) після « #» у ключі; у повідомлення хеш не йде.
Хвиля сканера (з 03.11): календарна хвилина журналу (мітка рядка, не час прогону), у якій
SWEEP_DISTINCT+ РІЗНИХ точних шляхів 404 без scan=1 або (з 06.12) SWEEP_SCAN_LINES+ рядків
404 зі scan=1. Її 404 не йдуть у лічильник REPEAT_404
ні для якого шляху: сканер, що перебирає /login, /register, /telescope… по кілька разів,
інакше виглядає як «повтор шляху», а дописувати кожну CMS у scan=1 — гра в доганялки.
Сама хвиля не сигнал і не рахується в повідомленні («сплеск не сигнал», 23.10). Битий лінк
від гостей (той самий шлях 5+ разів за годину у звичайних хвилинах) — як і раніше сигнал;
ERROR/WARNING/Traceback хвиля не глушить.
Межа прогонів: 404 поточної (незакритої) хвилини прогін не судить, а відкладає в стан
(p404) — наступний прогін бачить хвилину цілою, навіть коли хвиля впала на межу двох
прогонів; сигнал битого лінку через це може прийти на прогін пізніше. Хвилини-хвилі
пам'ятаються годину (sweeps): запізнілий рядок такої хвилини теж не рахується. Не ловиться:
хвиля на межі двох календарних хвилин, що в кожній дала менше SWEEP_DISTINCT шляхів (тоді її
шляхи рахуються як звичайні; у сканера вони по 1–4 рази за хвилину, нижче REPEAT_404).
--dry-run --since судить лише закриті хвилини: незакрита на момент прогону не друкується.
Один підпис — одне повідомлення на годину, поки лічильник за годину не виріс удвічі
(і щонайменше до 4).
Значень із запиту, телефонів, імен, ключів, IP у повідомленні нема: у підпис іде лише
ім'я події та очищений шлях. Усе знайдене за прогін — ОДИН рядок через
команду сповіщення `<NOTIFY> site <рядок>` (Enter у чаті дирижера = одне повідомлення).

Instagram (з 09.12): той самий прогін читає журнали юнітів черги публікацій і продовження
токена (SITE_IG_UNITS) зі своїм курсором. Будить рядок помилки скрипта (починається з
«ig_queue: » або «ig_publish: » і не є «нема чого публікувати» чи «опубліковано …»), Traceback
і рядок systemd «Failed with result …» про ці юніти. Успіх, порожня черга, ig_token_refreshed —
ні. У повідомленні — ім'я юніта й текст помилки: токени, query в адресах і довгі
ідентифікатори вирізано, текст обрізано. Та сама причина — один раз на добу (черга
запускається що 30 хв: мертвий токен інакше будив би щогодини), нова причина — одразу.

Місця беруться з середовища, типові значення виводяться з розташування чекауту:
  SITE_UNIT        юніт сайту (типово <користувач>-central-aparts-site)
  SITE_IG_UNITS    юніти Instagram через пробіл або кому (типово <SITE_UNIT>-ig-queue і
                   <SITE_UNIT>-ig-refresh); «-» — не читати жодного
  SITE_DATA_DIR    тека стану й бази статистики (типово <чекаут>-data поруч із чекаутом)
  SITE_NOTIFY_CMD  команда сповіщення, ОБОВ'ЯЗКОВА: типового значення нема; без неї сторож
                   пише помилку в stderr і виходить з кодом 2 (а не мовчить)

  scripts/log_watch.py [--dry-run] [--since ЧАС] [--state ФАЙЛ] [--db ФАЙЛ]

--dry-run: друкує рядок і нічого не надсилає й не зберігає.
--since: читати журнал з цього часу (формат journalctl, напр. "2026-10-30 08:00"), а не з
курсора — перевірка правки на вже записаному журналі; лише разом із --dry-run.
"""
import argparse
import getpass
import hashlib
import json
import os
import re
import sqlite3
import subprocess
import sys
import time

_CHECKOUT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
UNIT = os.environ.get("SITE_UNIT") or f"{getpass.getuser()}-central-aparts-site"
DATA_DIR = os.environ.get("SITE_DATA_DIR") or _CHECKOUT + "-data"
STATE_PATH = os.path.join(DATA_DIR, "logwatch-state.json")
DB_PATH = os.path.join(DATA_DIR, "analytics.db")
LEAD_SAY = os.environ.get("SITE_NOTIFY_CMD") or ""
WHERE = f"journalctl --user -u {UNIT}"


def _ig_units(raw, unit):
    if raw is None or not raw.strip():
        return (f"{unit}-ig-queue", f"{unit}-ig-refresh")
    return tuple(u.removesuffix(".service") for u in re.split(r"[\s,]+", raw.strip())
                 if u and u != "-")


IG_UNITS = _ig_units(os.environ.get("SITE_IG_UNITS"), UNIT)

HOUR = 3600
FIRST_RUN_LOOKBACK = 600      # перший запуск без курсора — останні 10 хв, не вся історія
REPEAT_404 = 5                # той самий 404-шлях стільки разів за годину — сигнал
# стільки різних 404-шляхів за хвилину — хвиля сканера (03.11 сканер давав 18–36 за хвилину;
# хвилини з повторами від гостей з 22.10 — до 11 різних)
SWEEP_DISTINCT = 15
# або стільки РЯДКІВ 404 зі scan=1 за хвилину — теж хвиля (з 06.12). 06.12 сканер Next.js дав
# три хвилини по 36 рядків scan=1 (9 шляхів × 4) і два шляхи без scan=1 по 4 рази: різних
# шляхів 11, менше SWEEP_DISTINCT, а за три хвилини — «повтор ×12». Журнал 19.11–06.12:
# з 849 хвилин із 404 у 548 рядків scan=1 не більше 4 (фон), у 187 — 20 і більше; гостьових
# повторів (шлях без scan=1 5+ за годину поза хвилями) за цей час не було жодного, тож
# «не зачіпає гостя» тут — запас від фону, а не замір на гостьовій хвилині.
SWEEP_SCAN_LINES = 20
SCAN_KEY = "scan"             # ключ рядка scan=1 у p404: рахується у хвилю, в лічильник — ніколи
MAX_PENDING_404 = 5000        # стеля відкладених 404 незакритої хвилини
SLOW_API_MS = 10_000
MAX_TS_PER_SIG = 2000         # стеля списку міток на підпис (потоп не роздуває стан)
MAX_ITEMS = 6                 # скільки підписів влазить у рядок, решта — «і ще K»
BEACON_QUIET_S = 24 * HOUR    # стільки без прийнятої пачки маяка — сигнал, раз на добу
IG_PREFIX = "IG "             # підписи юнітів Instagram
IG_REPEAT_S = 24 * HOUR       # та сама причина Instagram — не частіше разу на добу
IG_TEXT_CLIP = 140

_LINE_RE = re.compile(r"^\[[^\]]+\] \[\d+\] \[(?P<lvl>[A-Z]+)\] (?P<msg>.*)$")
_EVENT_RE = re.compile(r"[a-z][a-z0-9_]{2,40}")
_KV_RE = re.compile(r"\b(path|call)=(\S+)")
_SEG_OK_RE = re.compile(r"(?:[a-z][a-z_\-.]{0,23}|N(?:\.[a-z]{2,4})?)")
_ALERT_LEVELS = ("WARNING", "ERROR", "CRITICAL")
_BEACON_RE = re.compile(r"^analytics_beacon_stats accepted=(\d+)\b")


def _own_scripts():
    """Імена своїх скриптів — усі *.js під static/ чекауту. У базі sel у je — лише ім'я файлу
    без шляху (analytics/clean.py), тож «свій чи чужий» видно тільки за іменем."""
    names = set()
    for _dir, _sub, files in os.walk(os.path.join(_CHECKOUT, "static")):
        names.update(f for f in files if f.endswith(".js"))
    return frozenset(names)


OWN_SCRIPTS = _own_scripts()
_SYNTAX_ERR = ("Uncaught SyntaxError", "SyntaxError")


def foreign_parse_error(sel, txt, interacted) -> bool:
    """SyntaxError чужого скрипта (CDN) у сесії без жодної дії — обхід на старому рушії, що
    не розуміє синтаксису бібліотеки (07.12 і 09.12: swiper-bundle.min.js, «Unexpected
    token .»). Скрипт закріплено integrity, його текст не мінявся — лагодити нічого.
    Без джерела (вбудований скрипт сторінки), зі своїм файлом, з дією гостя або коли сесії
    в базі нема — не сюди: будить, як раніше."""
    src = (sel or "").strip()
    return (interacted == 0 and bool(src) and src not in OWN_SCRIPTS
            and (txt or "").strip().startswith(_SYNTAX_ERR))


def clean_segment(seg: str) -> str:
    seg = re.sub(r"\d+", "N", seg)
    seg = re.sub(r"N(?:[\-_.]?N)+", "N", seg)
    if seg == "" or _SEG_OK_RE.fullmatch(seg):
        return seg
    return ":x"


def clean_path(raw: str) -> str:
    """Шлях або call= → безпечний вигляд: без query, цифри → N, усе, що не схоже на
    коротке слово з малих літер (UUID, токен, ім'я в URL), → :x."""
    p = raw.split("?", 1)[0].split("#", 1)[0][:200]
    p = re.sub(r"%[0-9A-Fa-f]{2}", "", p)
    out = "/".join(clean_segment(s) for s in p.split("/"))
    return re.sub(r"(?:/:x){2,}", "/:x", out)[:80]


# Рядки без snake_case-події (gunicorn): лише відомі фрази. Слова з вільного тексту
# в підпис не беремо — там може бути ім'я або значення з запиту.
_KNOWN_FREE = (
    ("WORKER TIMEOUT", "gunicorn_worker_timeout"),
    ("SIGKILL", "gunicorn_worker_killed"),
    ("Error handling request", "gunicorn_error_handling_request"),
    ("Exception in worker", "gunicorn_exception_in_worker"),
    ("Socket error", "gunicorn_socket_error"),
    ("Worker exiting", "gunicorn_worker_exiting"),
)


def _free_text_event(msg: str) -> str:
    for needle, event in _KNOWN_FREE:
        if needle in msg:
            return event
    return "free_text"


_KEY_SEP = " #"


def path_key(raw: str) -> str:
    """Хеш точного шляху для лічильника 404: без query, решта як є — цифри НЕ
    згортаються (30.10: /2018/ … /2022/ від одного сканера за секунду склеїлись у «/N/ ×5»).
    Сам шлях у стан не пишемо."""
    p = raw.split("?", 1)[0].split("#", 1)[0][:200]
    return hashlib.sha256(p.encode("utf-8", "replace")).hexdigest()[:12]


def display_sig(key: str) -> str:
    """Ключ стану → те, що бачить дирижер (без хешу шляху)."""
    return key.split(_KEY_SEP, 1)[0]


def signature_of(level: str, msg: str):
    """(підпис, ключ 404-шляху або None) для рядка застосунку/gunicorn.
    Ключ 404 = підпис + хеш точного шляху: різні шляхи з однаковим очищеним виглядом
    (/.env.aws і /.boto → /:x) не склеюються в один лічильник."""
    first = msg.split(" ", 1)[0]
    event = first if _EVENT_RE.fullmatch(first) else _free_text_event(msg)
    m = _KV_RE.search(msg)
    where = f" {m.group(1)}={clean_path(m.group(2))}" if m else ""
    sig = f"{level} {event}{where}"
    if event == "http_404":
        return sig, (f"{sig}{_KEY_SEP}{path_key(m.group(2))}" if m else sig)
    return sig, None


def parse_journal_line(message: str):
    """Повертає (підпис, is_404) або None, якщо рядок нецікавий."""
    if message.startswith("Traceback"):
        return "TRACEBACK", False
    m = _LINE_RE.match(message)
    if not m:
        return None
    lvl, msg = m.group("lvl"), m.group("msg")
    sig, k404 = signature_of(lvl, msg)
    if k404:
        if " scan=1 " in f" {msg} ":
            return None
        return k404, True
    if lvl in _ALERT_LEVELS:
        return sig, False
    return None


def is_scan_404(message: str) -> bool:
    """Рядок http_404 зі scan=1: сам не сигнал, але рахується у хвилю сканера."""
    m = _LINE_RE.match(message)
    return bool(m) and m.group("msg").startswith("http_404 ") and " scan=1 " in f" {m.group('msg')} "


def beacon_accepted(message: str):
    """Число прийнятих пачок із рядка analytics_beacon_stats або None."""
    m = _LINE_RE.match(message)
    if not m or m.group("lvl") != "INFO":
        return None
    b = _BEACON_RE.match(m.group("msg"))
    return int(b.group(1)) if b else None


def beacon_quiet(st, entries, now):
    """Оновлює st["beacon_ok"] (остання мітка з accepted>0) і повертає рядок сигналу або None.
    Сигнал — коли з beacon_ok минуло 24 год і з попереднього сигналу теж 24 год."""
    for ts, msg, _ in entries:
        n = beacon_accepted(msg)
        if n:
            st["beacon_ok"] = max(int(ts), int(st.get("beacon_ok") or 0))
    ok = st.setdefault("beacon_ok", now)      # перший прогін — відлік з цього моменту
    if now - ok < BEACON_QUIET_S or now - int(st.get("beacon_sent") or 0) < BEACON_QUIET_S:
        return None
    st["beacon_sent"] = now
    hours = (now - ok) // HOUR
    return (f"маяк статистики: 0 прийнятих пачок за {hours} год — гостей нема чи запис зламався? "
            f"дивись {WHERE} | grep analytics_")


# ---------- Instagram ----------

_IG_LINE_RE = re.compile(r"^(ig_queue|ig_publish): (.+)$", re.S)
_IG_QUIET = ("нема чого публікувати", "опубліковано ")
_IG_FAILED_RE = re.compile(r": Failed with result '([a-z\-]{1,30})'")
_IG_SECRET_KV_RE = re.compile(
    r"(?i)(access_token|token|secret|key|password)(\"?\s*[=:]\s*\"?)[^&\s\"',}]+")
_IG_URL_QUERY_RE = re.compile(r"(https?://[^\s?#\"']+)[?#][^\s\"']*")
# довгий суцільний рядок із літер і цифр (токен, id трасування): слова й дати сюди не потрапляють
_IG_LONG_RE = re.compile(
    r"(?=[A-Za-z0-9_\-|]*[A-Za-z])(?=[A-Za-z0-9_\-|]*\d)[A-Za-z0-9_\-|]{20,}")
_IG_DIGITS_RE = re.compile(r"\d{9,}")
_IG_UNIT_RE = re.compile(r"[A-Za-z0-9@_.\-]{1,80}")


def ig_clean(text: str) -> str:
    """Текст помилки скрипта → те, що можна показати дирижеру: один рядок, без токенів,
    без query в адресах, без довгих ідентифікаторів; обрізано до IG_TEXT_CLIP."""
    t = " ".join(text.split())
    t = _IG_SECRET_KV_RE.sub(r"\1\2[redacted]", t)
    t = _IG_URL_QUERY_RE.sub(r"\1", t)
    t = _IG_LONG_RE.sub(":x", t)
    t = _IG_DIGITS_RE.sub("N", t)
    return t if len(t) <= IG_TEXT_CLIP else t[:IG_TEXT_CLIP - 1] + "…"


def clean_unit(unit: str) -> str:
    u = (unit or "").removesuffix(".service")
    return u if _IG_UNIT_RE.fullmatch(u) else "ig"


def parse_ig_line(unit: str, message: str):
    """Підпис для рядка журналу юніта Instagram або None, якщо рядок не будить.
    У підпис іде лише ім'я юніта (без .service) й очищений текст."""
    name = clean_unit(unit)
    if message.startswith("Traceback"):
        return f"{IG_PREFIX}{name}: TRACEBACK"
    m = _IG_LINE_RE.match(message)
    if m:
        if m.group(2).startswith(_IG_QUIET):
            return None
        return f"{IG_PREFIX}{name}: {ig_clean(m.group(2))}"
    f = _IG_FAILED_RE.search(message)
    if f:
        return f"{IG_PREFIX}{name}: юніт завершився невдало (systemd: {f.group(1)})"
    return None


def ig_hits(entries):
    """[(ts, повідомлення, курсор, юніт)] → [(ts, підпис, False)]."""
    out = []
    for ts, msg, _cur, unit in entries:
        sig = parse_ig_line(unit, msg)
        if sig:
            out.append((ts, sig, False))
    return out


# ---------- джерела ----------

def read_ig_journal(cursor, since=None):
    """Рядки журналів юнітів Instagram: [(ts, повідомлення, курсор, юніт)]. Юніт рядка —
    з поля журналу: _SYSTEMD_USER_UNIT у рядків скрипта, USER_UNIT у рядків systemd про юніт."""
    if not IG_UNITS:
        return []
    return _journal(IG_UNITS, cursor, since, with_unit=True)


def read_journal(cursor, since=None):
    return _journal((UNIT,), cursor, since)


def _journal(units, cursor, since=None, with_unit=False):
    cmd = ["journalctl", "--user", "-o", "json", "--no-pager",
           "--output-fields=MESSAGE" + (",_SYSTEMD_USER_UNIT,USER_UNIT" if with_unit else "")]
    for u in units:
        cmd += ["-u", u]
    if since:
        cmd += ["--since", since]
    elif cursor:
        cmd += ["--after-cursor", cursor]
    else:
        cmd += ["--since", f"@{int(time.time()) - FIRST_RUN_LOOKBACK}"]
    out = subprocess.run(cmd, capture_output=True, text=True, timeout=60, check=False).stdout
    entries = []
    for line in out.splitlines():
        try:
            e = json.loads(line)
        except ValueError:
            continue
        msg = e.get("MESSAGE")
        if isinstance(msg, list):          # не-UTF-8 журнал віддає масивом байтів
            msg = bytes(msg).decode("utf-8", "replace")
        if not isinstance(msg, str):
            continue
        ts = int(e.get("__REALTIME_TIMESTAMP", "0")) // 1_000_000 or int(time.time())
        if with_unit:
            unit = e.get("_SYSTEMD_USER_UNIT") or e.get("USER_UNIT") or ""
            entries.append((ts, msg, e.get("__CURSOR"), unit if isinstance(unit, str) else ""))
        else:
            entries.append((ts, msg, e.get("__CURSOR")))
    return entries


def read_unit():
    out = subprocess.run(["systemctl", "--user", "show", UNIT, "-p", "ActiveState", "-p", "NRestarts"],
                         capture_output=True, text=True, timeout=30, check=False).stdout
    kv = dict(line.split("=", 1) for line in out.splitlines() if "=" in line)
    try:
        restarts = int(kv.get("NRestarts", "0"))
    except ValueError:
        restarts = 0
    return kv.get("ActiveState", "unknown"), restarts


def read_analytics(db_path, last_id):
    """[(ts, підпис)] з бази статистики після last_id; база — лише читання."""
    if not db_path or not os.path.exists(db_path):
        return [], last_id
    con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=5)
    try:
        if last_id is None:           # ts у базі — мілісекунди (analytics/store.py)
            row = con.execute("SELECT COALESCE(MAX(id), 0) FROM events WHERE ts <= ?",
                              ((int(time.time()) - FIRST_RUN_LOOKBACK) * 1000,)).fetchone()
            last_id = row[0]
        # сесії ботів (headless, curl…) — не гість, їхні помилки не будять
        rows = con.execute(
            "SELECT e.id, e.ts, e.kind, e.path, e.sel, e.n, e.num1, e.str1, e.txt,"
            " s.interacted FROM events e"
            " LEFT JOIN sessions s ON s.sid = e.sid"
            " WHERE e.id > ? AND COALESCE(s.bot, 0) = 0 AND ("
            "  e.kind = 'je' OR (e.kind = 'ap' AND (e.n >= 500 OR e.num1 > ?)))"
            " ORDER BY e.id", (last_id, SLOW_API_MS)).fetchall()
        max_id = con.execute("SELECT COALESCE(MAX(id), ?) FROM events", (last_id,)).fetchone()[0]
    finally:
        con.close()
    found = []
    for _id, ts_ms, kind, path, sel, n, num1, str1, txt, interacted in rows:
        ts = int(ts_ms) // 1000
        if kind == "je":
            # «Script error.» без джерела — браузер сховав помилку чужого скрипта
            # (вставка застосунку, GTM, піксель): подробиць нема, лагодити нічого
            if not (sel or "").strip() and (txt or "").strip() in ("Script error.", "Script error"):
                continue
            if foreign_parse_error(sel, txt, interacted):
                continue
            src = clean_segment((sel or "").rsplit("/", 1)[-1])
            found.append((ts, f"JS je src={src or '-'} page={clean_path(path or '')}"))
        elif n is not None and n >= 500:
            found.append((ts, f"API ap_5xx api={clean_path(str1 or '')}"))
        else:
            found.append((ts, f"API ap_slow api={clean_path(str1 or '')}"))
    return found, max(max_id, last_id)


# ---------- стан і рішення ----------

def load_state(path):
    try:
        with open(path, encoding="utf-8") as f:
            st = json.load(f)
        return st if isinstance(st, dict) else {}
    except (OSError, ValueError):
        return {}


def save_state(path, st):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(st, f, ensure_ascii=False)
    os.replace(tmp, path)


def drop_sweeps(st, hits404, now):
    """hits404: [(ts, ключ 404)]; рядок scan=1 іде з ключем SCAN_KEY. Повертає 404 закритих
    хвилин, які НЕ з хвилі сканера (рядків scan=1 серед них нема ніколи).
    404 незакритої хвилини (now // 60) лишаються в st["p404"] до наступного прогону;
    st["sweeps"] — хвилини-хвилі за останню годину (запізнілий рядок теж відсіюється)."""
    open_min = now // 60
    pending = [(int(ts), k) for ts, k in st.get("p404", [])] + list(hits404)
    sweeps = {int(m): d for m, d in st.get("sweeps", {}).items() if int(m) * 60 > now - HOUR}
    keep, by_min = [], {}
    for ts, k in pending:
        if ts // 60 >= open_min:
            keep.append([ts, k])
        else:
            by_min.setdefault(ts // 60, []).append((ts, k))
    out = []
    for m, items in by_min.items():
        plain = [(ts, k) for ts, k in items if k != SCAN_KEY]
        distinct = len({k for _, k in plain})
        if (m in sweeps or distinct >= SWEEP_DISTINCT
                or len(items) - len(plain) >= SWEEP_SCAN_LINES):
            sweeps[m] = max(sweeps.get(m, 0), distinct)
        else:
            out += plain
    st["p404"] = keep[-MAX_PENDING_404:]
    st["sweeps"] = {str(m): d for m, d in sweeps.items()}
    return out


def decide(st, hits, now):
    """hits: [(ts, підпис, is_404)]. Оновлює st["sigs"], повертає [(підпис, n за годину)]
    для відправки. 404 — лише від REPEAT_404 за годину; решта — з першого разу."""
    sigs = st.setdefault("sigs", {})
    for ts, sig, _ in hits:
        rec = sigs.setdefault(sig, {"ts": [], "sent": 0, "sent_n": 0})
        rec["ts"].append(int(ts))
        if len(rec["ts"]) > MAX_TS_PER_SIG:
            del rec["ts"][:-MAX_TS_PER_SIG]
    out = []
    for sig, rec in list(sigs.items()):
        rec["ts"] = [t for t in rec["ts"] if t > now - HOUR]
        n = len(rec["ts"])
        repeat = IG_REPEAT_S if sig.startswith(IG_PREFIX) else HOUR
        if n == 0:
            if rec["sent"] <= now - repeat:
                del sigs[sig]
            continue
        need = REPEAT_404 if " http_404" in sig else 1
        if n < need:
            continue
        fresh = rec["sent"] <= now - repeat
        # «удвічі», але не 1 → 2: друга така сама помилка за годину — не нове повідомлення
        doubled = rec["sent_n"] and n >= max(2 * rec["sent_n"], 4)
        if fresh or doubled:
            out.append((sig, n))
            rec["sent"], rec["sent_n"] = now, n
    out.sort(key=lambda x: -x[1])
    return out


def format_line(alerts):
    parts = [f"{display_sig(sig)} ×{n}" for sig, n in alerts[:MAX_ITEMS]]
    more = len(alerts) - MAX_ITEMS
    tail = f"; і ще {more}" if more > 0 else ""
    where = WHERE
    if any(sig.startswith(IG_PREFIX) for sig, _ in alerts):
        where += "; Instagram — journalctl --user -u <юніт із рядка>"
    return f"сторож сайту: {'; '.join(parts)}{tail} — за годину; дивись {where}"


def run(state_path, db_path, dry_run, now=None, since=None):
    now = int(now or time.time())
    st = {} if since else load_state(state_path)
    hits = []

    entries = read_journal(st.get("cursor"), since)
    hits404 = []
    for ts, msg, cur in entries:
        parsed = parse_journal_line(msg)
        if is_scan_404(msg):
            hits404.append((ts, SCAN_KEY))
        elif parsed and parsed[1]:
            hits404.append((ts, parsed[0]))
        elif parsed:
            hits.append((ts, parsed[0], False))
    hits += [(ts, k, True) for ts, k in drop_sweeps(st, hits404, now)]
    if entries and entries[-1][2]:
        st["cursor"] = entries[-1][2]

    ig_entries = read_ig_journal(st.get("ig_cursor"), since)
    hits += ig_hits(ig_entries)
    if ig_entries and ig_entries[-1][2]:
        st["ig_cursor"] = ig_entries[-1][2]

    active, restarts = read_unit()
    if active != "active":
        hits.append((now, f"UNIT state={clean_segment(active)}", False))
    prev = st.get("restarts")
    if prev is not None and restarts > prev:
        for _ in range(restarts - prev):
            hits.append((now, "UNIT restart", False))
    st["restarts"] = restarts

    found, st["db_id"] = read_analytics(db_path, st.get("db_id"))
    hits += [(ts, sig, False) for ts, sig in found]

    alerts = decide(st, hits, now)
    quiet = beacon_quiet(st, entries, now)
    line = "; ".join(x for x in (format_line(alerts) if alerts else "", quiet or "") if x)
    if dry_run:
        print(line or f"сторож сайту: тихо (рядків журналу {len(entries)}, юніт {active}, "
                      f"рестартів {restarts}, подій бази {len(found)}, "
                      f"рядків Instagram {len(ig_entries)})")
        return 0
    rc = 0
    if line:
        r = subprocess.run([LEAD_SAY, "site", line], capture_output=True, text=True,
                           timeout=30, check=False)
        if r.returncode != 0:
            # дирижер не піднятий — позначки «надіслано» не ставимо, наступний прогін повторить
            for sig, _ in alerts:
                st["sigs"][sig]["sent"] = 0
                st["sigs"][sig]["sent_n"] = 0
            if quiet:
                st["beacon_sent"] = 0
            print("log_watch: команда сповіщення (SITE_NOTIFY_CMD) не вдалася", file=sys.stderr)
            rc = 1
        else:
            print(line)
    save_state(state_path, st)
    return rc


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--since", help="читати журнал з цього часу, а не з курсора (з --dry-run)")
    ap.add_argument("--state", default=STATE_PATH)
    ap.add_argument("--db", default=DB_PATH)
    a = ap.parse_args(argv)
    if a.since and not a.dry_run:
        ap.error("--since — лише з --dry-run: інакше курсор стрибне назад")
    if not a.dry_run and not LEAD_SAY:
        # без команди сповіщення сторож не сміє мовчати: помилка видна в журналі юніта
        print("log_watch: SITE_NOTIFY_CMD не задано — нема куди слати сповіщення; задайте\n"
              "команду сповіщення в env юніта сторожа (перевірка без неї — --dry-run)",
              file=sys.stderr)
        return 2
    return run(a.state, a.db, a.dry_run, since=a.since)


if __name__ == "__main__":
    sys.exit(main())
