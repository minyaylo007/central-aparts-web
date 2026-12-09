#!/usr/bin/env python3
"""Видимість у ШІ-помічниках за N днів: заходи ШІ-роботів за іменами і гості, що прийшли з
chatgpt.com, perplexity.ai, gemini.google.com, claude.ai, grok.com, copilot.microsoft.com
(реферер або utm_source).

Запуск:
    .venv/bin/python scripts/ai_report.py --days 7 --db <шлях до бази статистики>
База — --db або ANALYTICS_DB. Відкривається ЛИШЕ на читання (SQLite mode=ro): скрипт нічого не
пише й таблиць не створює. Імена роботів і сайтів — analytics/ai.py.
"""
import argparse
import os
import sqlite3
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from analytics.ai import AI_BOTS, AI_REFERRERS, referrer_name  # noqa: E402

KINDS = ("page", "city", "llms", "service", "other")


def _since(days: int) -> str:
    return time.strftime("%Y-%m-%d", time.localtime(time.time() - (max(1, days) - 1) * 86400))


def _table(head: list, rows: list) -> list:
    out = ["| " + " | ".join(head) + " |", "|" + "---|" * len(head)]
    return out + ["| " + " | ".join(str(c) for c in r) + " |" for r in rows] + [""]


def bot_hits(con, d0: str) -> dict | None:
    """{робот: {вид: n}}; None — таблиці лічильника ще нема (код не викочено)."""
    try:
        rows = con.execute("SELECT bot, kind, SUM(n) FROM ai_hits WHERE day >= ? GROUP BY bot, kind",
                           (d0,)).fetchall()
    except sqlite3.OperationalError:
        return None
    out: dict = {}
    for bot, kind, n in rows:
        out.setdefault(bot, {})[kind] = n or 0
    return out


def guests(con, d0: str) -> dict:
    """{джерело: [сесій, з них з дією]} — без ботів (sessions.bot=0)."""
    out = {name: [0, 0] for name, _, _ in AI_REFERRERS}
    for ref, src, interacted in con.execute(
            "SELECT ref, utm_source, interacted FROM sessions WHERE day >= ? AND bot = 0", (d0,)):
        name = referrer_name(ref, src)
        if name:
            out[name][0] += 1
            out[name][1] += int(bool(interacted))
    return out


def build(con, days: int) -> str:
    d0 = _since(days)
    L = [f"# Видимость в ИИ-помощниках за {days} дн. ({d0} — {time.strftime('%Y-%m-%d')})", "",
         "## Заходы ИИ-роботов", ""]
    hits = bot_hits(con, d0)
    if hits is None:
        L += ["_счётчика в базе ещё нет: он появляется после выката кода с таблицей ai_hits_", ""]
    else:
        L += ["Страницы — главная и квартиры; город — /chernivtsi; llms — /llms.txt и /llms-full.txt; служебные — robots.txt "
              "и sitemap.xml. Считаются только ответы 200.", ""]
        names = [n for n, _ in AI_BOTS] + sorted(set(hits) - {n for n, _ in AI_BOTS})
        rows = [[n] + [hits.get(n, {}).get(k, 0) for k in KINDS] + [sum(hits.get(n, {}).values())]
                for n in names]
        L += _table(["Робот", "Страницы", "Город", "llms", "Служебные", "Прочее", "Всего"], rows)
        L += [f"Всего заходов: {sum(r[-1] for r in rows)}", ""]
    L += ["## Гости от ИИ-помощников", "",
          "Сессия — заход с реферером этого сайта или с его utm_source; «с действием» — клик, "
          "прокрутка, поле или шаг брони. Боты исключены.", ""]
    g = guests(con, d0)
    L += _table(["Источник", "Сайт", "Сессий", "С действием"],
                [[name, domain, g[name][0], g[name][1]] for name, domain, _ in AI_REFERRERS])
    L += [f"Всего гостей от ИИ: {sum(v[0] for v in g.values())}"]
    return "\n".join(L)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Заходы ИИ-роботов и гости от ИИ-помощников за N дней")
    ap.add_argument("--days", type=int, default=7)
    ap.add_argument("--db", default=os.environ.get("ANALYTICS_DB", ""))
    a = ap.parse_args(argv)
    if not a.db or not os.path.exists(a.db):
        print("нет базы: задайте --db или ANALYTICS_DB", file=sys.stderr)
        return 2
    con = sqlite3.connect(f"file:{os.path.abspath(a.db)}?mode=ro", uri=True, timeout=3)
    try:
        print(build(con, max(1, min(365, a.days))))
    finally:
        con.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
