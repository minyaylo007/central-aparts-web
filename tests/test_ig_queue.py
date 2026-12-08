"""scripts/ig_queue.py — черга публікацій без мережі: HTTP підмінено, токен вигаданий."""

from __future__ import annotations

import contextlib
import datetime
import io
import json
import os
import pathlib
import sys
import urllib.parse
from unittest import mock

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "scripts"))
import ig_publish  # noqa: E402
import ig_queue  # noqa: E402

TOKEN = "IGAAfakeTOKEN1234567890abc"
USER = "17841400000000000"
BASE = "https://media.example.com/ig/"
NOW = datetime.datetime(2027, 1, 15, 18, 0, tzinfo=datetime.timezone.utc)   # 20:00 за Києвом
ERR_190 = json.dumps({"error": {"message": "Error validating access token: Session has expired",
                                "type": "OAuthException", "code": 190, "fbtrace_id": "x"}})


class FakeGraph:
    """Відповіді Meta за (метод, шлях); кожен виклик записано."""

    def __init__(self, statuses=("FINISHED",), product="FEED", fail=None):
        self.calls = []
        self.statuses = list(statuses)
        self.product = product
        self.fail = fail  # (метод, хвіст шляху, статус, тіло)

    def __call__(self, method, url, data):
        parts = urllib.parse.urlsplit(url)
        params = dict(urllib.parse.parse_qsl(parts.query if method == "GET" else data.decode("ascii")))
        path = parts.path
        self.calls.append((method, path.rsplit("/", 1)[-1], params))
        if self.fail and method == self.fail[0] and path.endswith(self.fail[1]):
            return self.fail[2], self.fail[3].encode()
        if path.endswith("/me"):
            return 200, b'{"username": "aparts.test", "id": "1"}'
        if method == "POST" and path.endswith("/media"):
            return 200, b'{"id": "C1"}'
        if method == "GET" and path.endswith("/C1"):
            code = self.statuses.pop(0) if len(self.statuses) > 1 else self.statuses[0]
            return 200, json.dumps({"status_code": code, "id": "C1"}).encode()
        if method == "POST" and path.endswith("/media_publish"):
            return 200, b'{"id": "M1"}'
        if method == "GET" and path.endswith("/M1"):
            return 200, json.dumps({"permalink": "https://www.instagram.com/p/XYZ/", "id": "M1",
                                    "media_product_type": self.product}).encode()
        return 404, b'{"error": {"message": "unknown"}}'

    @property
    def posts(self):
        return [c for c in self.calls if c[0] == "POST"]


def rec(at, kind="post", status="wait", **extra):
    url = {"post": BASE + "01.jpg", "story": BASE + "stories/01.jpg", "reel": BASE + "reels/01.mp4"}[kind]
    out = {"at": at, "type": kind, "url": url, "status": status}
    if kind != "story":
        out["caption"] = "Ранок на площі. #чернівці"
    out.update(extra)
    return out


@pytest.fixture
def box(tmp_path, monkeypatch):
    """Файл ключів, файл черги і запуск main() з підміненим HTTP."""
    env = tmp_path / "ig.env"
    env.write_text(f"IG_USER_ID={USER}\nIG_ACCESS_TOKEN={TOKEN}\n", encoding="utf-8")
    queue = tmp_path / "queue.jsonl"
    monkeypatch.delenv("SITE_IG_ENV", raising=False)
    monkeypatch.delenv("SITE_IG_QUEUE", raising=False)

    class Box:
        path = queue
        heads = []

        @staticmethod
        def write(*records):
            queue.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in records), encoding="utf-8")

        @staticmethod
        def read():
            return [json.loads(line) for line in queue.read_text(encoding="utf-8").splitlines()]

        @staticmethod
        def run(graph, *args, head=(200, {"content-length": "200000"}), clock=None):
            out, err = io.StringIO(), io.StringIO()
            sleeps = []

            def fake_head(url):
                Box.heads.append(url)
                return head

            patches = [mock.patch.object(ig_publish, "_http", graph), mock.patch.object(ig_publish, "_head", fake_head)]
            if clock:
                patches.append(mock.patch.object(ig_publish.time, "monotonic", clock))
            with contextlib.ExitStack() as stack:
                for p in patches:
                    stack.enter_context(p)
                stack.enter_context(contextlib.redirect_stdout(out))
                stack.enter_context(contextlib.redirect_stderr(err))
                code = ig_queue.main(["next", "--queue", str(queue), "--env", str(env), *args],
                                     now=NOW, sleep=sleeps.append)
            return code, out.getvalue(), err.getvalue()

    Box.heads = []
    return Box


@pytest.mark.critical
def test_takes_first_due_and_skips_future(box):
    box.write(rec("2027-01-10T19:00", status="done", permalink="https://www.instagram.com/p/OLD/"),
              rec("2027-02-01T19:00"),                       # майбутній — пропустити
              rec("2027-01-15T19:00", url=BASE + "02.jpg"),  # 19:00 за Києвом ≤ 20:00 — цей
              rec("2027-01-15T19:30", url=BASE + "03.jpg"))  # теж настав, але один запис за запуск
    g = FakeGraph()
    code, out, err = box.run(g)
    assert code == 0, err
    assert [p[2].get("image_url") for p in g.posts if p[1] == "media"] == [BASE + "02.jpg"]
    assert len([p for p in g.posts if p[1] == "media_publish"]) == 1
    rows = box.read()
    assert [r["status"] for r in rows] == ["done", "wait", "done", "wait"]
    assert rows[2]["permalink"] == "https://www.instagram.com/p/XYZ/"
    assert rows[2]["media_id"] == "M1"
    assert rows[2]["done_at"].startswith("2027-01-15T20:00")
    assert rows[0]["permalink"] == "https://www.instagram.com/p/OLD/"   # чужих записів не чіпаємо
    assert TOKEN not in out + err + box.path.read_text(encoding="utf-8")


@pytest.mark.critical
def test_not_published_twice(box):
    box.write(rec("2027-01-15T19:00"))
    first = FakeGraph()
    assert box.run(first)[0] == 0
    second = FakeGraph()
    code, out, _ = box.run(second)
    assert code == 0
    assert second.calls == []
    assert "нема чого публікувати" in out


def test_nothing_due_no_requests(box):
    box.write(rec("2027-03-01T10:00"))
    g = FakeGraph()
    code, out, _ = box.run(g)
    assert code == 0
    assert g.calls == []
    assert box.read()[0]["status"] == "wait"


def test_offset_in_at_is_respected(box):
    box.write(rec("2027-01-15T19:30+00:00"))   # 19:30 UTC > 18:00 UTC — ще не час
    g = FakeGraph()
    assert box.run(g)[0] == 0
    assert g.calls == []


@pytest.mark.critical
def test_status_is_sending_before_first_write_request(box):
    """Обрив посеред публікації не дає повтору: на момент POST запис у файлі вже не wait."""
    box.write(rec("2027-01-15T19:00"))
    seen = []
    inner = FakeGraph()

    def graph(method, url, data):
        if method == "POST":
            seen.append(box.read()[0]["status"])
        return inner(method, url, data)

    assert box.run(graph)[0] == 0
    assert seen == ["sending", "sending"]


@pytest.mark.critical
def test_error_is_written_and_not_retried(box):
    box.write(rec("2027-01-15T19:00"), rec("2027-01-15T19:30", url=BASE + "02.jpg"))
    g = FakeGraph(statuses=("ERROR",))
    code, _, err = box.run(g)
    assert code == 1
    assert [p[1] for p in g.posts] == ["media"]           # до media_publish не дійшло
    rows = box.read()
    assert rows[0]["status"] == "error" and "ERROR" in rows[0]["error"]
    assert rows[1]["status"] == "wait"
    # наступний запуск бере наступний запис, а помилковий не повторює
    g2 = FakeGraph()
    assert box.run(g2)[0] == 0
    assert [p[2].get("image_url") for p in g2.posts if p[1] == "media"] == [BASE + "02.jpg"]
    assert [r["status"] for r in box.read()] == ["error", "done"]


@pytest.mark.critical
def test_video_waits_five_minutes_then_error_without_repeat(box):
    box.write(rec("2027-01-15T19:00", kind="reel"))
    ticks = iter(range(0, 100000, 100))   # кожне звернення до годинника — +100 с
    g = FakeGraph(statuses=("IN_PROGRESS",), product="REELS")
    code, _, err = box.run(g, clock=lambda: next(ticks))
    assert code == 1
    assert "300" in err
    assert [p[1] for p in g.posts] == ["media"]           # один контейнер, жодної публікації
    row = box.read()[0]
    assert row["status"] == "error" and "300" in row["error"]
    g2 = FakeGraph(product="REELS")
    assert box.run(g2)[0] == 0
    assert g2.calls == []


def test_reel_params_cover_and_ai(box):
    box.write(rec("2027-01-15T19:00", kind="reel", cover=BASE + "reels/01-cover.jpg", ai=True))
    g = FakeGraph(product="REELS")
    code, _, err = box.run(g)
    assert code == 0, err
    params = g.posts[0][2]
    assert params["media_type"] == "REELS"
    assert params["cover_url"] == BASE + "reels/01-cover.jpg"
    assert params["is_ai_generated"] == "true"
    assert params["share_to_feed"] == "true"
    assert box.read()[0]["status"] == "done"


def test_story_without_caption(box):
    box.write(rec("2027-01-15T12:00", kind="story"))
    g = FakeGraph(product="STORY")
    code, _, err = box.run(g)
    assert code == 0, err
    assert g.posts[0][2]["media_type"] == "STORIES"
    assert "caption" not in g.posts[0][2]


def test_wrong_product_is_done_with_note(box):
    """Уже опубліковане не стає помилкою, яку хтось захоче повторити: done + зауваження."""
    box.write(rec("2027-01-15T12:00", kind="story"))
    code, out, _ = box.run(FakeGraph(product="FEED"))
    assert code == 0
    row = box.read()[0]
    assert row["status"] == "done" and "STORY" in row["error"]


@pytest.mark.critical
def test_token_190_clear_line_nonzero_and_record_waits(box):
    box.write(rec("2027-01-15T19:00"))
    g = FakeGraph(fail=("GET", "/me", 400, ERR_190))
    code, _, err = box.run(g)
    assert code == ig_queue.EXIT_TOKEN
    assert "токен Instagram недійсний" in err and "190" in err
    assert g.posts == []
    assert box.read()[0]["status"] == "wait"              # до публікації не дійшло — вийде після нового токена
    assert TOKEN not in err


@pytest.mark.critical
def test_overdue_marked_not_published_then_one_due_goes(box):
    """Після простою старе не виходить підряд: усе прострочене > 24 год — error, далі один запис у строк."""
    box.write(rec("2027-01-12T19:00", url=BASE + "old1.jpg"),                # три доби тому
              rec("2027-01-14T19:59", kind="story"),                         # 24 год 1 хв тому
              rec("2027-01-14T21:00", url=BASE + "fresh.jpg"),               # 23 год тому — виходить
              rec("2027-01-15T19:30", url=BASE + "later.jpg"))
    g = FakeGraph()
    code, out, err = box.run(g)
    assert code == 0, err
    assert [p[2].get("image_url") for p in g.posts if p[1] == "media"] == [BASE + "fresh.jpg"]
    assert len([p for p in g.posts if p[1] == "media_publish"]) == 1
    rows = box.read()
    assert [r["status"] for r in rows] == ["error", "error", "done", "wait"]
    assert rows[0]["error"] == rows[1]["error"] == "прострочено більше ніж на 24 год — не опубліковано"
    assert "old1.jpg" in err and "прострочено" in err
    assert "media_id" not in rows[0] and "permalink" not in rows[1]


def test_overdue_alone_is_marked_without_publishing(box):
    box.write(rec("2027-01-10T19:00"), rec("2027-03-01T10:00", url=BASE + "02.jpg"))
    g = FakeGraph()
    code, out, _ = box.run(g)
    assert code == 0
    assert g.posts == []
    assert [r["status"] for r in box.read()] == ["error", "wait"]
    assert "нема чого публікувати" in out
    g2 = FakeGraph()                                   # error сам не повторюється і більше не тривожить
    assert box.run(g2)[0] == 0
    assert g2.calls == []


def test_exactly_24_hours_ago_still_goes(box):
    box.write(rec("2027-01-14T20:00"))                 # рівно 24 год: «більше ніж» ще не настало
    g = FakeGraph()
    assert box.run(g)[0] == 0
    assert box.read()[0]["status"] == "done"


@pytest.mark.critical
def test_overdue_dry_run_names_it_and_writes_nothing(box):
    box.write(rec("2027-01-12T19:00", url=BASE + "old1.jpg"), rec("2027-01-15T19:00", url=BASE + "02.jpg"))
    before = box.path.read_bytes()
    mtime = os.stat(box.path).st_mtime_ns
    g = FakeGraph()
    code, out, err = box.run(g, "--dry-run")
    assert code == 0, err
    assert g.posts == []
    assert "не вийде: post 2027-01-12T19:00 old1.jpg: прострочено більше ніж на 24 год" in out
    assert "зараз вийшов би: post 2027-01-15T19:00 02.jpg" in out
    assert "чекає 1" in out
    assert box.heads == [BASE + "02.jpg"]              # прострочений файл не перевіряємо — він не вийде
    assert box.path.read_bytes() == before
    assert os.stat(box.path).st_mtime_ns == mtime


@pytest.mark.critical
def test_token_190_leaves_overdue_untouched(box):
    box.write(rec("2027-01-12T19:00"), rec("2027-01-15T19:00", url=BASE + "02.jpg"))
    before = box.path.read_bytes()
    g = FakeGraph(fail=("GET", "/me", 400, ERR_190))
    code, _, err = box.run(g)
    assert code == ig_queue.EXIT_TOKEN
    assert g.posts == []
    assert box.path.read_bytes() == before


def test_token_190_in_dry_run(box):
    box.write(rec("2027-01-15T19:00"))
    code, _, err = box.run(FakeGraph(fail=("GET", "/me", 400, ERR_190)), "--dry-run")
    assert code == ig_queue.EXIT_TOKEN
    assert "190" in err


@pytest.mark.critical
def test_dry_run_sends_nothing_and_writes_nothing(box):
    box.write(rec("2027-01-15T19:00", kind="reel", cover=BASE + "reels/01-cover.jpg"), rec("2027-02-01T19:00"))
    before = box.path.read_bytes()
    mtime = os.stat(box.path).st_mtime_ns
    g = FakeGraph()
    code, out, err = box.run(g, "--dry-run")
    assert code == 0, err
    assert g.calls == [("GET", "me", mock.ANY)]            # рівно одне читання, жодного POST
    assert box.heads == [BASE + "reels/01.mp4", BASE + "reels/01-cover.jpg"]
    assert box.path.read_bytes() == before
    assert os.stat(box.path).st_mtime_ns == mtime
    assert sorted(p.name for p in box.path.parent.iterdir()) == ["ig.env", "queue.jsonl"]
    assert "зараз вийшов би" in out and "нічого не створено" in out
    assert TOKEN not in out + err


def test_dry_run_shows_next_when_nothing_due(box):
    box.write(rec("2027-03-01T10:00"), rec("2027-02-01T19:00", url=BASE + "02.jpg"))
    code, out, _ = box.run(FakeGraph(), "--dry-run")
    assert code == 0
    assert "наступний: post 2027-02-01T19:00 02.jpg" in out


def test_dry_run_file_not_published_yet(box):
    box.write(rec("2027-01-15T19:00"))
    g = FakeGraph()
    code, _, err = box.run(g, "--dry-run", head=(404, {}))
    assert code == 1
    assert "HTTP 404" in err
    assert g.calls == []


def test_interrupted_record_becomes_error_once(box):
    box.write(rec("2027-01-15T19:00", status="sending"), rec("2027-01-15T19:30", url=BASE + "02.jpg"))
    g = FakeGraph()
    code, _, err = box.run(g)
    assert code == 1
    assert g.calls == []
    assert "обірвано" in err
    assert [r["status"] for r in box.read()] == ["error", "wait"]
    assert box.run(FakeGraph())[0] == 0                    # далі черга йде сама
    assert [r["status"] for r in box.read()] == ["error", "done"]


@pytest.mark.parametrize("bad, text", [
    ({"type": "carousel"}, "type"),
    ({"at": "завтра"}, "at"),
    ({"url": "http://media.example.com/01.jpg"}, "https"),
    ({"url": BASE + "01.png"}, ".jpg"),
    ({"caption": ""}, "підпис порожній"),
    ({"status": "ждёт"}, "status"),
    ({"ai": "так"}, "ai"),
    ({"cover": BASE + "c.jpg"}, "cover"),
])
def test_bad_waiting_record_stops_the_run(box, bad, text):
    box.write({**rec("2027-01-15T19:00"), **bad})
    before = box.path.read_bytes()
    g = FakeGraph()
    code, _, err = box.run(g)
    assert code == 1
    assert "рядок 1" in err and text in err
    assert g.calls == []
    assert box.path.read_bytes() == before


def test_story_with_caption_refused(box):
    box.write(rec("2027-01-15T12:00", kind="story", caption="текст"))
    code, _, err = box.run(FakeGraph())
    assert code == 1 and "історія" in err


def test_not_json_line(box):
    box.path.write_text("{oops\n", encoding="utf-8")
    code, _, err = box.run(FakeGraph())
    assert code == 1 and "не JSON" in err


def test_no_queue_path_no_default(box, capsys):
    code = ig_queue.main(["next"])
    assert code == 1
    assert "SITE_IG_QUEUE" in capsys.readouterr().err


def test_no_env_path_no_default(box, capsys):
    box.write(rec("2027-01-15T19:00"))
    code = ig_queue.main(["next", "--queue", str(box.path)], now=NOW)
    assert code == 1
    assert "SITE_IG_ENV" in capsys.readouterr().err
    assert box.read()[0]["status"] == "wait"


def test_queue_file_keeps_private_mode_and_cyrillic(box):
    box.write(rec("2027-01-15T19:00"))
    assert box.run(FakeGraph())[0] == 0
    assert (os.stat(box.path).st_mode & 0o777) == 0o600
    assert "Ранок на площі" in box.path.read_text(encoding="utf-8")
