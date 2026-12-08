"""scripts/sales_report.py — зведення продажів за джерелами без мережі: сторінки
статистики бек-офісу підмінено, усі дані вигадані (договір — SITE_STATS_API бек-офісу)."""
import json
import pathlib
import sys

import pytest
import requests

import api_client
from conftest import StubResponse

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "scripts"))

import sales_report  # noqa: E402

META = {"visit_id": "v-secret-1", "utm_source": "meta", "utm_medium": "cpc",
        "utm_campaign": "winter", "utm_content": "video-1", "fbclid": "fb-click-secret",
        "fbp": "fb.1.secret.123", "landing": "/apartments/a",
        "first_seen": "2027-01-28T10:00:00Z"}


def row(conv_id, status="created", total=5200, attribution=None, changed="10:05:00",
        created="2027-01-28T10:04:11.512345+00:00", **over):
    base = {"conv_id": conv_id, "status": status, "created_at": created,
            "paid_at": None, "cancelled_at": None,
            "changed_at": f"2027-01-28T{changed}.000+00:00",
            "apartment_id": "a1b2c3d4", "check_in": "2027-02-10", "nights": 2,
            "guests": 2, "rooms": 1, "total": total, "currency": "UAH",
            "attribution": dict(attribution or {})}
    base.update(over)
    return base


class PagedClient:
    """get_bookings_stats за договором: сторінки по черзі, since = next_since попередньої."""

    def __init__(self, pages):
        self.pages = pages
        self.calls = []

    def get_bookings_stats(self, since="", limit=200):
        self.calls.append((since, limit))
        i = len(self.calls) - 1
        bookings = self.pages[i]
        return {"bookings": bookings, "count": len(bookings),
                "has_more": i < len(self.pages) - 1,
                "next_since": bookings[-1]["changed_at"] if bookings else since}


def run(capsys, pages, *argv):
    client = PagedClient(pages)
    code = sales_report.main(list(argv), client=client)
    out = capsys.readouterr()
    return code, out.out, out.err, client


def table_rows(out):
    """Рядки таблиці як списки клітинок, без шапки й роздільника."""
    lines = [ln for ln in out.splitlines() if ln.startswith("|")]
    return [[c.strip() for c in ln.strip("|").split("|")] for ln in lines[2:]]


# --- сторінки -----------------------------------------------------------------------

def test_reads_all_pages_from_empty_since(capsys):
    p1 = [row("c1", attribution=META, changed="10:05:00")]
    p2 = [row("c2", attribution=META, changed="10:06:00")]
    code, out, _, client = run(capsys, [p1, p2, []])
    assert code == 0
    assert client.calls == [("", 500), (p1[-1]["changed_at"], 500), (p2[-1]["changed_at"], 500)]
    assert table_rows(out)[-1][:4] == ["Итого", "", "", "2"]


def test_page_limit_stops_endless_has_more():
    class Endless:
        n = 0

        def get_bookings_stats(self, since="", limit=200):
            self.n += 1
            return {"bookings": [], "has_more": True, "next_since": f"t{self.n}"}

    client = Endless()
    with pytest.raises(sales_report.ReportError):
        sales_report.fetch_all(client, max_pages=5)
    assert client.n == 5


def test_stalled_next_since_is_an_error_not_a_loop(capsys):
    class Stalled:
        n = 0

        def get_bookings_stats(self, since="", limit=200):
            self.n += 1
            return {"bookings": [], "has_more": True, "next_since": "same"}

    client = Stalled()
    assert sales_report.main([], client=client) == 2
    assert client.n == 2
    assert "прочитать не удалось" in capsys.readouterr().err


# --- зведення -----------------------------------------------------------------------

def test_status_change_keeps_last_row_per_conv_id(capsys):
    pages = [[row("c1", "created", attribution=META, changed="10:05:00")],
             [row("c1", "paid", attribution=META, changed="10:07:00")]]
    code, out, _, _ = run(capsys, pages)
    assert code == 0
    assert table_rows(out) == [
        ["meta", "winter", "video-1", "1", "1", "0", "5200", "UAH"],
        ["Итого", "", "", "1", "1", "0", "5200", "UAH"],
    ]


def test_group_booking_is_one_row_with_group_total(capsys):
    group = row("g1", "paid", total=15600, attribution=META, rooms=3, guests=6)
    _, out, _, _ = run(capsys, [[group]])
    assert table_rows(out)[0] == ["meta", "winter", "video-1", "1", "1", "0", "15600", "UAH"]


def test_sources_no_label_and_fbclid_only(capsys):
    pages = [[
        row("c1", "paid", total=5200, attribution=META),
        row("c2", "created", attribution=META),
        row("c3", "cancelled", attribution={"utm_source": "instagram", "utm_campaign": "bio"}),
        row("c4", "paid", total=3000, attribution={"fbclid": "fb-click-secret", "fbp": "fb.1.x"}),
        row("c5", "created", attribution={"visit_id": "v-secret-2", "landing": "/"}),
        row("c6", "created", attribution=None),
    ]]
    code, out, _, _ = run(capsys, pages)
    assert code == 0
    assert table_rows(out) == [
        ["meta", "winter", "video-1", "2", "1", "0", "5200", "UAH"],
        ["meta (fbclid)", "—", "—", "1", "1", "0", "3000", "UAH"],
        ["без метки", "—", "—", "2", "0", "0", "0", "—"],
        ["instagram", "bio", "—", "1", "0", "1", "0", "—"],
        ["Итого", "", "", "6", "2", "1", "8200", "UAH"],
    ]


def test_deleted_request_with_null_fields_counts_as_cancelled(capsys):
    deleted = row("c1", "cancelled", total=None, attribution=META, apartment_id=None,
                  check_in=None, nights=None, guests=None, rooms=None,
                  cancelled_at="2027-01-29T08:00:00+00:00")
    all_null = {"conv_id": "c2", "status": "cancelled", "created_at": None, "total": None,
                "currency": None, "attribution": None, "changed_at": None}
    code, out, _, _ = run(capsys, [[deleted, all_null]])
    assert code == 0
    assert table_rows(out) == [
        ["meta", "winter", "video-1", "1", "0", "1", "0", "—"],
        ["без метки", "—", "—", "1", "0", "1", "0", "—"],
        ["Итого", "", "", "2", "0", "2", "0", "—"],
    ]


def test_empty_answer_prints_zero_total(capsys):
    code, out, err, client = run(capsys, [[]])
    assert code == 0
    assert client.calls == [("", 500)]
    assert table_rows(out) == [["Итого", "", "", "0", "0", "0", "0", "—"]]
    assert "Броней с меткой пока нет" in out
    assert err == ""


def test_rows_sum_equals_unique_conv_ids_else_exit_1(capsys, monkeypatch):
    pages = [[row("c1", "paid", attribution=META), row("c2", attribution=None)]]
    assert run(capsys, pages)[0] == 0
    real = sales_report.summarize

    def losing(latest):
        s = real(latest)
        s["rows"] = s["rows"][:-1]          # зведення «загубило» джерело
        return s
    monkeypatch.setattr(sales_report, "summarize", losing)
    code, _, err, _ = run(capsys, pages)
    assert code == 1
    assert "НЕ СОШЛАСЬ" in err


def test_row_without_conv_id_is_skipped_and_reported(capsys):
    code, out, err, _ = run(capsys, [["мусор", row(None), row("c1", attribution=META)]])
    assert code == 0
    assert table_rows(out)[-1][3] == "1"
    assert "без conv_id: 2" in err


# --- параметри ----------------------------------------------------------------------

def test_since_filters_by_created_at_in_kyiv_time(capsys):
    pages = [[
        row("old", "paid", attribution=META, created="2027-01-31T21:59:59+00:00"),  # 23:59 Київ
        row("new", "paid", total=4000, attribution=META, created="2027-01-31T22:00:00Z"),
        row("naive", attribution=META, created="2027-02-03T09:00:00"),
    ]]
    code, out, _, _ = run(capsys, pages, "--since", "2027-02-01")
    assert code == 0
    assert table_rows(out)[-1] == ["Итого", "", "", "2", "1", "0", "4000", "UAH"]


def test_json_output(capsys):
    pages = [[row("c1", "paid", attribution=META), row("c2", attribution=None)]]
    code, out, _, _ = run(capsys, pages, "--json")
    data = json.loads(out)
    assert code == 0
    assert data["bookings"] == 2 and data["consistent"] is True
    assert data["total"] == {"created": 2, "paid": 1, "cancelled": 0,
                             "paid_total": {"UAH": 5200}}
    assert data["rows"][0] == {"utm_source": "meta", "utm_campaign": "winter",
                               "utm_content": "video-1", "created": 1, "paid": 1,
                               "cancelled": 0, "paid_total": {"UAH": 5200}}


@pytest.mark.parametrize("argv", [[], ["--json"]], ids=["table", "json"])
def test_output_has_no_visit_ids_click_ids_or_fbp(capsys, argv):
    pages = [[row("conv-secret-1", "paid", attribution=META),
              row("conv-secret-2", attribution={"fbclid": "fb-click-secret"}),
              row("conv-secret-3", attribution={"visit_id": "v-secret-2"})]]
    _, out, err, _ = run(capsys, pages, *argv)
    for secret in ("secret", "fb.1.", "/apartments/a", "cpc"):
        assert secret not in out + err


def test_guest_supplied_label_cannot_break_the_table(capsys):
    nasty = {"utm_source": "a|b\x1b[31m\nc", "utm_campaign": "  x  "}
    _, out, _, _ = run(capsys, [[row("c1", attribution=nasty)]])
    assert table_rows(out)[0][:3] == ["a/b [31m c", "x", "—"]
    assert "\x1b" not in out


# --- api_client.get_bookings_stats ----------------------------------------------------

def stats_route(pages):
    def route(method, path, params, hdrs, body):
        assert (method, path) == ("GET", "bookings/stats")
        i = 0 if "since" not in params else int(params["since"])
        return StubResponse(200, {"bookings": pages[i], "count": len(pages[i]),
                                  "has_more": i < len(pages) - 1, "next_since": str(i + 1)})
    return route


def test_client_reads_pages_through_public_read_path(real_client, capsys):
    pages = [[row("c1", attribution=META)], [row("c1", "paid", attribution=META)]]
    real_client.session.route = stats_route(pages)
    assert sales_report.main([], client=real_client.client) == 0
    sent = [r[2] for r in real_client.session.requests]
    assert sent == [{"limit": 500}, {"limit": 500, "since": "1"}]     # порожній since не шлеться
    assert table_rows(capsys.readouterr().out)[-1][:5] == ["Итого", "", "", "1", "1"]


def test_client_retries_429_once_like_other_reads(real_client, monkeypatch):
    waited, seen = [], []
    monkeypatch.setattr(api_client, "_sleep", waited.append)

    def route(method, path, params, hdrs, body):
        seen.append(path)
        if len(seen) == 1:
            return StubResponse(429, {"error": "busy"}, {"Retry-After": "1"})
        return StubResponse(200, {"bookings": [], "count": 0, "has_more": False,
                                  "next_since": ""})
    real_client.session.route = route
    assert real_client.client.get_bookings_stats()["bookings"] == []
    assert waited == [1] and len(seen) == 2


def test_client_errors_match_other_reads(real_client):
    real_client.session.route = lambda *a: StubResponse(503, "<html>", {"Retry-After": "120"})
    with pytest.raises(api_client.BackofficeUnavailable):
        real_client.client.get_bookings_stats()
    real_client.session.route = lambda *a: StubResponse(400, {"error": "invalid_since"})
    with pytest.raises(api_client.BackofficeError, match="invalid_since"):
        real_client.client.get_bookings_stats(since="вчора")
    real_client.session.route = lambda *a: StubResponse(401, {"error": "unauthorized"})
    with pytest.raises(requests.HTTPError):
        real_client.client.get_bookings_stats()


def test_failure_message_has_no_url_or_key(real_client, capsys):
    def route(*a):
        resp = StubResponse(401, {"error": "unauthorized"})
        resp.raise_for_status = lambda: (_ for _ in ()).throw(requests.HTTPError(
            "401 Client Error for url: https://backoffice.invalid/api/public/bookings/stats"
            "?limit=500", response=resp))
        return resp
    real_client.session.route = route
    assert sales_report.main([], client=real_client.client) == 2
    out = capsys.readouterr()
    assert out.out == ""
    assert "HTTPError status=401" in out.err
    assert "http" not in out.err.replace("HTTPError", "") and "invalid" not in out.err
