"""MCP лише на читання (mcp_server.py): вхід, протокол, інструменти на фікстурній базі, чистота відповідей."""
import datetime
import json
import logging
import time

import pytest

from analytics import store
from config import Config

SECRET = "t" * 48
SID_PEOPLE = "sidpeople0001"
SID_IG = "sidinstagram01"
SID_BOT = "sidbot000001"
ALL_SIDS = (SID_PEOPLE, SID_IG, SID_BOT)
FBCLID = "IwAR0fbclidvalue"


@pytest.fixture
def mcp_env(tmp_path, monkeypatch):
    db = tmp_path / "analytics.db"
    monkeypatch.setattr(Config, "ANALYTICS_DB", str(db))
    monkeypatch.setattr(Config, "MCP_SECRET", SECRET)
    monkeypatch.delenv("SITE_IG_QUEUE", raising=False)
    monkeypatch.delenv("SITE_IG_STATS", raising=False)
    con = store.connect()
    now = int(time.time() * 1000)
    day = store.day_of(time.time())
    with con:
        for sid, dev, src, bot in ((SID_PEOPLE, "m", None, 0), (SID_IG, "d", "instagram", 0),
                                   (SID_BOT, "d", None, 1)):
            con.execute("INSERT INTO sessions(sid, day, first_ts, last_ts, device, width, lang, ref, landing, "
                        "utm_source, pages, interacted, bot) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (sid, day, now, now, dev, 400, "uk", "", "/", src, 2, 1, bot))
        ev = [(SID_PEOPLE, "pv", "/", None, None, None), (SID_PEOPLE, "fd", "/", "hs-dates", None, None),
              (SID_PEOPLE, "pv", "/apartment/a", None, None, None), (SID_PEOPLE, "f", "/apartment/a", "price", None, None),
              (SID_PEOPLE, "f", "/apartment/a", "form", None, None), (SID_IG, "pv", "/", None, None, None),
              (SID_IG, "je", "/apartment/a", None, "TypeError: x is null " + "y" * 300, "main.js"),
              (SID_IG, "ap", "/", "/api/quote/a", None, None)]
        for sid, kind, path, str1, txt, sel in ev:
            con.execute("INSERT INTO events(ts, day, sid, pv, kind, path, device, str1, txt, sel, n) "
                        "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                        (now, day, sid, "pv1", kind, path, "m", str1, txt, sel, 503 if kind == "ap" else 1))
        con.execute("INSERT INTO ai_hits(day, bot, kind, n) VALUES (?,?,?,?)", (day, "GPTBot", "page", 3))
    con.close()
    kyiv = datetime.timezone(datetime.timedelta(hours=2))
    t = datetime.datetime.now(kyiv)
    queue = [{"at": (t - datetime.timedelta(days=1)).isoformat(), "type": "reel", "status": "done",
              "media_id": "m1", "caption": "Вчора", "url": f"https://x/a.mp4?fbclid={FBCLID}"},
             {"at": (t + datetime.timedelta(days=2)).isoformat(timespec="minutes"), "type": "story",
              "status": "wait", "caption": ""},
             {"at": (t + datetime.timedelta(days=5)).isoformat(timespec="minutes"), "type": "post",
              "status": "wait", "caption": "Довгий підпис " * 20}]
    (tmp_path / "ig-queue.jsonl").write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in queue))
    snaps = [{"ts": (t - datetime.timedelta(days=d)).isoformat(), "followers_count": f,
              "media": [{"media_id": "m1", "kind": "reel", "tag": "", "at": (t - datetime.timedelta(days=1)).isoformat(),
                         "values": {"reach": 120, "views": 300}}]} for d, f in ((1, 100), (0, 104))]
    (tmp_path / "ig-stats.jsonl").write_text("\n".join(json.dumps(s) for s in snaps))
    return tmp_path


def _rpc(client, method, params=None, *, headers=None, mid=1, url="/mcp"):
    msg = {"jsonrpc": "2.0", "method": method}
    if mid is not None:
        msg["id"] = mid
    if params is not None:
        msg["params"] = params
    h = {"Authorization": f"Bearer {SECRET}"} if headers is None else headers
    return client.post(url, data=json.dumps(msg), headers=dict(h, **{"Content-Type": "application/json"}))


def _call(client, name, args=None):
    r = _rpc(client, "tools/call", {"name": name, "arguments": args or {}})
    assert r.status_code == 200
    res = r.get_json()["result"]
    assert res["isError"] is False, res
    return res


@pytest.mark.critical
@pytest.mark.parametrize("headers", [{}, {"Authorization": "Bearer " + "x" * 48}, {"X-Api-Key": "wrong"}])
def test_refused_without_or_with_wrong_secret(client, mcp_env, headers):
    assert _rpc(client, "tools/list", headers=headers).status_code == 404
    assert _rpc(client, "initialize", {}, headers=headers).status_code == 404


@pytest.mark.critical
def test_refused_when_secret_not_configured_or_short(client, mcp_env, monkeypatch):
    monkeypatch.setattr(Config, "MCP_SECRET", "")
    assert _rpc(client, "tools/list").status_code == 404
    monkeypatch.setattr(Config, "MCP_SECRET", "short")
    assert _rpc(client, "tools/list", headers={"Authorization": "Bearer short"}).status_code == 404


def test_query_key_and_api_key_header_accepted(client, mcp_env):
    assert _rpc(client, "ping", headers={}, url=f"/mcp?key={SECRET}").status_code == 200
    assert _rpc(client, "ping", headers={"X-Api-Key": SECRET}).status_code == 200


def test_get_is_405_with_secret(client, mcp_env):
    assert client.get("/mcp", headers={"Authorization": f"Bearer {SECRET}"}).status_code == 405
    assert client.get("/mcp").status_code == 404


@pytest.mark.critical
def test_initialize_and_notification(client, mcp_env):
    r = _rpc(client, "initialize", {"protocolVersion": "2025-03-26", "capabilities": {},
                                    "clientInfo": {"name": "t", "version": "1"}})
    assert r.status_code == 200 and r.mimetype == "application/json"
    res = r.get_json()["result"]
    assert res["protocolVersion"] == "2025-03-26" and "tools" in res["capabilities"]
    assert _rpc(client, "notifications/initialized", mid=None).status_code == 202


@pytest.mark.critical
def test_tools_list_names(client, mcp_env):
    tools = _rpc(client, "tools/list").get_json()["result"]["tools"]
    assert [t["name"] for t in tools] == ["site_visits", "booking_funnel", "page_errors",
                                          "instagram_summary", "instagram_queue", "ai_bots"]
    assert all(t["inputSchema"]["type"] == "object" and t["description"] for t in tools)


def test_unknown_method_and_tool(client, mcp_env):
    assert _rpc(client, "resources/list").get_json()["error"]["code"] == -32601
    r = _rpc(client, "tools/call", {"name": "drop_tables", "arguments": {}})
    assert r.get_json()["error"]["code"] == -32602


def test_site_visits(client, mcp_env):
    d = _call(client, "site_visits", {"days": 7})["structuredContent"]
    assert (d["people"], d["mobile"], d["desktop"], d["bots"], d["views"]) == (2, 1, 1, 1, 4)
    assert {s["source"]: s["people"] for s in d["sources"]} == {"прямые / закладки": 1, "Instagram": 1}
    assert d["by_day"][-1]["people"] == 2


def test_booking_funnel(client, mcp_env):
    d = _call(client, "booking_funnel")["structuredContent"]
    steps = {s["step"]: s["sessions"] for s in d["steps"]}
    assert steps == {"home": 2, "home_calendar": 1, "home_dates": 0, "apt": 1, "dates": 0,
                     "price": 1, "form": 1, "submit": 0}


def test_page_errors_clipped(client, mcp_env):
    d = _call(client, "page_errors")["structuredContent"]
    assert len(d["js"]) == 1 and len(d["js"][0]["message"]) <= 120
    assert d["js"][0]["page"] == "/apartment/a"
    assert d["api"] == [{"type": "api", "request": "/api/quote/a", "status": 503, "count": 1}]


def test_instagram_summary(client, mcp_env):
    d = _call(client, "instagram_summary")["structuredContent"]
    assert d["publications"] == 1 and d["by_kind"][0]["avg_reach"] == 120
    assert d["followers"] == {"from": 100, "to": 104, "delta": 4}
    assert d["site_visits_from_instagram"] == 1


def test_instagram_queue(client, mcp_env):
    d = _call(client, "instagram_queue")["structuredContent"]
    assert [u["type"] for u in d["upcoming"]] == ["story", "post"]
    assert d["ends_at"] == d["upcoming"][-1]["at"]
    assert all(len(u["caption"]) <= 60 for u in d["upcoming"])


def test_ai_bots(client, mcp_env):
    d = _call(client, "ai_bots")["structuredContent"]
    assert d["bots"][0]["bot"] == "GPTBot" and d["bots"][0]["hits"] == 3


def test_missing_data_is_tool_error_not_500(client, mcp_env, monkeypatch):
    monkeypatch.setattr(Config, "ANALYTICS_DB", str(mcp_env / "nope.db"))
    r = _rpc(client, "tools/call", {"name": "site_visits", "arguments": {}})
    assert r.status_code == 200 and r.get_json()["result"]["isError"] is True
    assert not (mcp_env / "nope.db").exists()       # лише читання: файла не створено


@pytest.mark.critical
def test_no_identifiers_in_any_answer_and_log_line(client, mcp_env, caplog):
    caplog.set_level(logging.INFO, logger="mcp_server")
    for name in ("site_visits", "booking_funnel", "page_errors", "instagram_summary",
                 "instagram_queue", "ai_bots"):
        body = _rpc(client, "tools/call", {"name": name, "arguments": {"days": 7}}).get_data(as_text=True)
        for bad in ALL_SIDS + ("pv1", FBCLID, "fbclid", "visit_id", "fbp", "?"):
            assert bad not in body, (name, bad)
    lines = [r.getMessage() for r in caplog.records if r.name == "mcp_server"]
    assert lines and all(line.startswith("mcp_call tool=") and " ok=1 ms=" in line for line in lines)
    assert all(SECRET not in r.getMessage() for r in caplog.records)


@pytest.mark.critical
def test_refused_request_logs_path_without_key(client, mcp_env, caplog):
    caplog.set_level(logging.INFO)
    wrong = "w" * 48
    assert _rpc(client, "tools/list", headers={}, url=f"/mcp?key={wrong}").status_code == 404
    msgs = [r.getMessage() for r in caplog.records]
    assert "http_404 method=POST path=/mcp" in msgs
    assert not any(wrong in m for m in msgs)
