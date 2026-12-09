"""scripts/ig_review.py — знімок і зведення охоплень без мережі: HTTP підмінено, токен і цифри вигадані."""
import datetime
import json
import pathlib
import sqlite3
import sys
import urllib.parse

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "scripts"))
import ig_publish  # noqa: E402
import ig_review  # noqa: E402

TOKEN = "IGAAfakeTOKEN1234567890abc"
USER = "17841400000000000"
NOW = datetime.datetime(2027, 1, 15, 18, 0, tzinfo=datetime.timezone.utc)   # 20:00 за Києвом
ERR_190 = json.dumps({"error": {"message": "Session has expired", "code": 190}})


def done(media_id, kind="post", at="2027-01-14T19:00", tag="вид з вікна", **over):
    ext = "jpg" if kind != "reel" else "mp4"
    record = {"at": at, "type": kind, "url": f"https://media.example.com/ig/{media_id}.{ext}",
              "caption": "" if kind == "story" else "Секретний підпис", "status": "done",
              "media_id": media_id, "permalink": f"https://www.instagram.com/p/{media_id}/",
              "done_at": f"{at}:07+02:00", "tag": tag}
    record.update(over)
    return record


class Graph:
    """Відповіді Meta на GET: followers_count і /insights; кожен виклик записано."""

    def __init__(self, refuse=(), followers=120, dead=False, down=False):
        self.calls = []
        self.refuse = set(refuse)   # метрики, на які Meta відмовляє
        self.followers = followers
        self.dead = dead
        self.down = down

    def __call__(self, method, url, data):
        parts = urllib.parse.urlsplit(url)
        params = dict(urllib.parse.parse_qsl(parts.query))
        self.calls.append((method, parts.path, params))
        if self.dead:
            return 400, ERR_190.encode()
        if self.down or method != "GET":
            return 500, json.dumps({"error": {"message": f"down {TOKEN}"}}).encode()
        if parts.path.endswith(f"/{USER}"):
            return 200, json.dumps({"followers_count": self.followers, "id": USER}).encode()
        if parts.path.endswith("/insights"):
            metrics = params["metric"].split(",")
            if self.refuse & set(metrics):
                return 400, json.dumps({"error": {"message": f"unsupported {TOKEN}"}}).encode()
            return 200, json.dumps({"data": [{"name": m, "values": [{"value": 100 + i}]}
                                             for i, m in enumerate(metrics)]}).encode()
        return 404, b'{"error": {"message": "unknown"}}'


@pytest.fixture
def box(tmp_path, monkeypatch):
    """Каталог з чергою, файлом ключів і шляхом знімків; оточення сусідньої статистики вимкнено."""
    env = tmp_path / "ig.env"
    env.write_text(f"IG_USER_ID={USER}\nIG_ACCESS_TOKEN={TOKEN}\n", encoding="utf-8")
    from config import Config
    monkeypatch.setattr(Config, "PUBLIC_API_KEY", "")
    monkeypatch.setattr(Config, "ANALYTICS_DB", "")

    class Box:
        queue = tmp_path / "queue.jsonl"
        stats = tmp_path / "stats.jsonl"

        def write_queue(self, records):
            self.queue.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in records), encoding="utf-8")

        def snapshot(self, graph, now=NOW):
            monkeypatch.setattr(ig_publish, "_http", graph)
            return ig_review.main(["snapshot", "--queue", str(self.queue), "--env", str(env),
                                   "--stats", str(self.stats)], now=now)

        def lines(self):
            return [json.loads(x) for x in self.stats.read_text(encoding="utf-8").splitlines()]

        def report(self, *args, **kw):
            return ig_review.main(["report", "--stats", str(self.stats), *args], now=kw.pop("now", NOW), **kw)

    return Box()


def snap_line(ts, media, followers=100):
    return {"ts": ts, "followers_count": followers, "media": media, "stories_expired": 0}


def pub(media_id, reach, kind="post", tag="вид з вікна", at="2027-01-14T19:00+02:00", **values):
    return {"media_id": media_id, "kind": kind, "tag": tag, "at": at, "file": f"{media_id}.jpg",
            "permalink": f"https://www.instagram.com/p/{media_id}/", "values": dict(values, reach=reach),
            "missing": []}


def test_snapshot_writes_aggregates_only(box, capsys):
    box.write_queue([
        done("P1"),
        done("S1", kind="story", at="2027-01-15T09:00", tag="ранок"),
        done("S0", kind="story", at="2027-01-10T09:00"),                    # згасла: не запитуємо
        done("OLD", at="2026-12-01T19:00"),                                 # старша за 30 днів
        done("R1", kind="reel", at="2027-01-13T19:00", tag=None),
        {**done("W1"), "status": "wait", "media_id": ""},
        {**done("E1"), "status": "error"},
    ])
    before = box.queue.read_bytes()
    graph = Graph()
    assert box.snapshot(graph) == 0
    assert box.queue.read_bytes() == before                                # черга — лише читання
    assert all(method == "GET" for method, _, _ in graph.calls)
    asked = {path.rsplit("/", 2)[-2] for _, path, _ in graph.calls if path.endswith("/insights")}
    assert asked == {"P1", "S1", "R1"}
    (line,) = box.lines()
    assert line["followers_count"] == 120 and line["stories_expired"] == 1
    by_id = {m["media_id"]: m for m in line["media"]}
    assert by_id["P1"]["values"] == {"reach": 100, "views": 101, "likes": 102, "comments": 103,
                                     "saved": 104, "shares": 105}
    assert set(by_id["S1"]["values"]) == {"reach", "views", "replies", "navigation"}
    assert (by_id["S1"]["kind"], by_id["S1"]["tag"], by_id["S1"]["at"]) == ("story", "ранок", "2027-01-15T09:00+02:00")
    assert by_id["R1"]["tag"] == ig_review.NO_TAG
    raw = box.stats.read_text(encoding="utf-8")
    assert "Секретний підпис" not in raw and TOKEN not in raw and "media.example.com" not in raw
    assert box.stats.stat().st_mode & 0o777 == 0o600
    out, err = capsys.readouterr()
    assert "публикаций 3" in out and TOKEN not in out + err


def test_snapshot_missing_metric_is_noted_not_fatal(box, capsys):
    box.write_queue([done("P1")])
    assert box.snapshot(Graph(refuse={"shares"})) == 0
    (item,) = box.lines()[0]["media"]
    assert item["missing"] == ["shares"] and "shares" not in item["values"] and item["values"]["reach"] == 100
    out, err = capsys.readouterr()
    assert "shares" in err and TOKEN not in out + err


def test_snapshot_dead_token_and_empty_answer_write_nothing(box, capsys):
    box.write_queue([done("P1")])
    assert box.snapshot(Graph(dead=True)) == 2
    assert "190" in capsys.readouterr().err
    assert box.snapshot(Graph(down=True)) == 2
    assert not box.stats.exists()
    assert TOKEN not in "".join(capsys.readouterr())


def test_paths_have_no_defaults(box, monkeypatch, capsys):
    for name in ("SITE_IG_STATS", "SITE_IG_QUEUE", "SITE_IG_ENV"):
        monkeypatch.delenv(name, raising=False)
    assert ig_review.main(["snapshot"], now=NOW) == 2
    assert ig_review.main(["report"], now=NOW) == 2
    assert ig_review.main(["report", "--stats", str(box.stats)], now=NOW) == 2   # файла знімків нема
    assert "SITE_IG_STATS" in capsys.readouterr().err


def test_report_takes_last_known_numbers_and_marks_small_groups(box, capsys):
    posts = [pub(f"P{i}", 100 + i * 10, at=f"2027-01-{9 + i:02d}T19:00+02:00", likes=i) for i in range(6)]
    story_live = pub("S1", 40, kind="story", tag="ранок", at="2027-01-14T09:00+02:00", replies=2)
    story_gone = dict(story_live, values={}, missing=["reach"])            # згасла: цифр уже нема
    old = pub("OLD", 9999, at="2026-12-20T19:00+02:00")                     # поза періодом
    box.stats.write_text("".join(json.dumps(x, ensure_ascii=False) + "\n" for x in [
        snap_line("2027-01-09T08:30:00+02:00", [dict(posts[0], values={"reach": 1})], followers=100),
        snap_line("2027-01-14T20:30:00+02:00", posts[:3] + [story_live, old], followers=105),
        "не json",
        snap_line("2027-01-15T08:30:00+02:00", posts + [story_gone], followers=111),
    ]).replace('"не json"', "не json"), encoding="utf-8")
    assert box.report("--json") == 0
    out, err = capsys.readouterr()
    data = json.loads(out)
    assert data["publications"] == 7 and data["with_reach"] == 7 and data["consistent"] is True
    tags = {r["group"]: r for r in data["by_tag"]}
    assert tags["вид з вікна"]["n"] == 6 and tags["вид з вікна"]["few"] is False
    assert tags["вид з вікна"]["avg"]["reach"] == 125                       # останній знімок, не перший
    assert tags["ранок"]["n"] == 1 and tags["ранок"]["few"] is True
    assert tags["ранок"]["avg"]["reach"] == 40                              # порожній знімок числа не стер
    assert {r["group"]: r["n"] for r in data["by_kind"]} == {"post": 6, "story": 1}
    assert {r["group"]: r["n"] for r in data["by_hour"]} == {9: 1, 19: 6}
    assert [p["values"]["reach"] for p in data["best"]] == [150, 140, 130]
    assert [p["values"]["reach"] for p in data["worst"]] == [40, 100, 110]
    assert data["followers"]["from"] == 100 and data["followers"]["delta"] == 11
    assert data["instagram_site"]["visits"] is None and data["instagram_site"]["bookings"] is None
    assert "не в формате JSON: 1" in err

    assert box.report() == 0
    text = capsys.readouterr().out
    row = next(line for line in text.splitlines() if line.startswith("| ранок"))
    assert ig_review.FEW in row
    assert ig_review.FEW not in next(line for line in text.splitlines() if line.startswith("| вид з вікна"))
    assert "| 19:00" in text and "100 → 111 (+11)" in text
    assert "Переходы на сайт из Instagram (люди, не боты): нет данных." in text
    assert "Брони из Instagram: нет данных." in text


def test_report_without_publications_and_followers(box, capsys):
    box.stats.write_text(json.dumps(snap_line("2027-01-15T08:30:00+02:00", [])) + "\n", encoding="utf-8")
    assert box.report("--days", "7") == 0
    out = capsys.readouterr().out
    assert "Публикаций со снимками за период нет." in out
    assert "Подписчики: нет данных" in out
    assert box.report("--days", "0") == 2


def test_report_instagram_bookings_and_visits(box, tmp_path, capsys):
    box.stats.write_text(json.dumps(snap_line("2027-01-15T08:30:00+02:00", [pub("P1", 10)])) + "\n", encoding="utf-8")

    def booking(conv_id, source, status, created="2027-01-12T10:00:00+00:00"):
        return {"conv_id": conv_id, "status": status, "created_at": created, "total": 5200, "currency": "UAH",
                "attribution": {"utm_source": source, "visit_id": "v-secret-1"}}

    class Sales:
        def get_bookings_stats(self, since="", limit=200):
            return {"bookings": [booking("c1", "Instagram", "paid"), booking("c2", "instagram", "created"),
                                 booking("c3", "meta", "paid"),
                                 booking("c4", "instagram", "paid", created="2026-12-01T10:00:00+00:00")],
                    "has_more": False}

    db = tmp_path / "analytics.db"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE sessions (day TEXT, bot INT, interacted INT, utm_source TEXT, utm_medium TEXT,"
                " ref_param TEXT, ref TEXT)")
    con.executemany("INSERT INTO sessions VALUES (?,?,?,?,?,?,?)", [
        (NOW.strftime("%Y-%m-%d"), 0, 1, "instagram", "social", "", ""),
        (NOW.strftime("%Y-%m-%d"), 0, 1, "Instagram", "story", "", ""),
        (NOW.strftime("%Y-%m-%d"), 1, 1, "instagram", "social", "", ""),    # бот
        (NOW.strftime("%Y-%m-%d"), 0, 1, "google", "", "", "")])
    con.commit()
    con.close()
    from analytics import queries
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(queries, "since_day", lambda days: "2027-01-01")
        assert box.report(sales_client=Sales(), visits_db=str(db)) == 0
    out = capsys.readouterr().out
    assert "Переходы на сайт из Instagram (люди, не боты): 2." in out
    assert "Брони из Instagram: создано 2, оплачено 1, отменено 0, сумма оплаченных 5200 UAH." in out
    assert "v-secret-1" not in out

    class Broken:
        def get_bookings_stats(self, since="", limit=200):
            raise RuntimeError("https://backoffice.example/api?key=secret")

    assert box.report(sales_client=Broken(), visits_db=str(tmp_path / "nope.db")) == 0
    out = capsys.readouterr().out
    assert "Брони из Instagram: нет данных (не прочитано: RuntimeError)." in out and "secret" not in out
    assert "Переходы на сайт из Instagram (люди, не боты): нет данных (не прочитано" in out
