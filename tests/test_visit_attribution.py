"""
Мітка візиту в броні (P-2026-12-08-01): перший захід кладе cookie cs_visit (visit_id, utm,
fbclid, landing, first_seen), /book і /book-group везуть її одним полем attribution у тому
самому тілі, що серіалізується один раз; conv_id з бек-офісу стає eventID події Purchase.
Справжній BackofficeClient над StubSession. Лише синтетика (телефон з кодом 00).
"""
import json
import logging
from datetime import datetime, timedelta, timezone

import pytest

import api_client
import visit
from conftest import StubResponse, default_route

# critical: звʼязка «клік реклами → оплачена бронь» і тіло запиту броні
pytestmark = pytest.mark.critical

PHONE = "+380000000120"
NAME = "Тест Мітка"
KEY = "2b3c4d5e-6f7a-4b1c-8d2e-3f4a5b6c7d8e"
A, B = "apt-uuid-a", "apt-uuid-b"
BOOK_FORM = {"check_in": "2030-06-01", "check_out": "2030-06-03", "guests": "2",
             "name": NAME, "phone": PHONE, "idempotency_key": KEY}
GROUP_FORM = {"check_in": "2030-06-01", "check_out": "2030-06-03", "name": NAME, "phone": PHONE,
              "idempotency_key": KEY, "room": [A, B], "room_guests": ["2", "3"]}
OK = {"booking_id": "test1234", "payment_url": "https://pay.monobank.ua/test", "total": 4492,
      "conv_id": "conv-abc"}
FBCLID = "IwAR0MixedCase_AbC-123"
LANDING = f"/?utm_source=facebook&utm_medium=paid&utm_campaign=winter&utm_content=ad1&fbclid={FBCLID}"


def _route(*answers):
    """POST book / book-group віддає answers по черзі (останній — далі назавжди)."""
    queue = list(answers) or [StubResponse(200, OK)]

    def route(method, path, params, headers, body):
        if method == "POST" and path in ("book", "book-group"):
            return queue.pop(0) if len(queue) > 1 else queue[0]
        return default_route(method, path, params, headers, body)
    return route


@pytest.fixture
def bo(real_client, monkeypatch):
    monkeypatch.setattr(api_client, "_sleep", lambda s: None)
    real_client.session.route = _route()
    return real_client.session


def _bodies(session):
    return [b for (m, p, _, _, b) in session.requests if m == "POST" and p in ("book", "book-group")]


def _visit_cookie(client):
    c = client.get_cookie(visit.COOKIE_NAME)
    return visit.load(c.value) if c else None


def _set_cookie_lines(r):
    return [h for h in r.headers.getlist("Set-Cookie") if h.startswith(visit.COOKIE_NAME + "=")]


# --- cookie -----------------------------------------------------------------------

def test_first_visit_sets_cookie_with_tags_landing_and_90_days(client, mock_client):
    r = client.get(LANDING)
    [line] = _set_cookie_lines(r)
    assert "HttpOnly" in line and "Max-Age=7776000" in line and "SameSite=Lax" in line
    v = _visit_cookie(client)
    assert v["utm_source"] == "facebook" and v["utm_medium"] == "paid"
    assert v["utm_campaign"] == "winter" and v["utm_content"] == "ad1"
    assert v["fbclid"] == FBCLID                                # регістр як прийшов
    assert v["landing"] == "/" and len(v["visit_id"]) == 32
    datetime.strptime(v["first_seen"], "%Y-%m-%dT%H:%M:%SZ")


def test_live_cookie_is_not_rewritten_without_new_tags(client, mock_client):
    client.get(LANDING)
    first = _visit_cookie(client)
    assert not _set_cookie_lines(client.get("/apartment/apt-uuid-a"))
    assert not _set_cookie_lines(client.get(LANDING))           # ті самі мітки — теж ні
    assert _visit_cookie(client) == first


def test_new_click_replaces_tags_keeps_visit_and_does_not_extend_life(client, mock_client, monkeypatch):
    client.get(LANDING)
    first = _visit_cookie(client)
    later = datetime.now(timezone.utc) + timedelta(days=10)
    monkeypatch.setattr(visit, "_now", lambda: later)
    [line] = _set_cookie_lines(client.get("/apartment/apt-uuid-a?utm_source=google&fbclid=NEWclick"))
    v = _visit_cookie(client)
    assert (v["visit_id"], v["landing"], v["first_seen"]) == (
        first["visit_id"], first["landing"], first["first_seen"])
    assert v["utm_source"] == "google" and v["fbclid"] == "NEWclick"
    assert "utm_campaign" not in v                              # старі utm з новим кліком не змішуємо
    max_age = int(line.split("Max-Age=")[1].split(";")[0])
    assert 79 * 86400 < max_age <= 80 * 86400


def test_garbage_or_expired_cookie_starts_a_new_visit(client, mock_client, monkeypatch):
    client.set_cookie(visit.COOKIE_NAME, "not-base64-json")
    client.get("/")
    first = _visit_cookie(client)
    assert first and "utm_source" not in first
    monkeypatch.setattr(visit, "_now", lambda: datetime.now(timezone.utc) + timedelta(days=91))
    client.get("/")
    assert _visit_cookie(client)["visit_id"] != first["visit_id"]


def test_cookie_only_on_guest_pages(client, mock_client):
    assert not _set_cookie_lines(client.get("/health"))
    assert not _set_cookie_lines(client.get("/static/styles.css"))
    assert not _set_cookie_lines(client.get("/api/availability/apt-uuid-a"))
    assert not _set_cookie_lines(client.get("/no-such-page"))


# --- тіло /book і /book-group -----------------------------------------------------

def test_book_body_carries_attribution_with_fbp(client, bo):
    client.get(LANDING)
    client.set_cookie("_fbp", "fb.1.1700000000000.123456789")
    r = client.post(f"/book/{A}", data=BOOK_FORM)
    assert r.headers["Location"] == OK["payment_url"]
    [body] = _bodies(bo)
    v = _visit_cookie(client)
    assert body["attribution"] == {
        "visit_id": v["visit_id"], "utm_source": "facebook", "utm_medium": "paid",
        "utm_campaign": "winter", "utm_content": "ad1", "fbclid": FBCLID, "landing": "/",
        "first_seen": v["first_seen"], "fbp": "fb.1.1700000000000.123456789"}
    assert all(isinstance(x, str) and x for x in body["attribution"].values())


def test_book_group_body_carries_attribution(client, bo):
    client.get(LANDING)
    client.post("/book-group", data=GROUP_FORM)
    [body] = _bodies(bo)
    assert body["attribution"]["fbclid"] == FBCLID
    assert body["attribution"]["visit_id"] == _visit_cookie(client)["visit_id"]
    assert "fbp" not in body["attribution"]                     # cookie _fbp нема — ключа нема


@pytest.mark.parametrize("path,form", [(f"/book/{A}", BOOK_FORM), ("/book-group", GROUP_FORM)])
def test_no_cookies_no_attribution_field(client, bo, path, form):
    client.post(path, data=form)
    [body] = _bodies(bo)
    assert "attribution" not in body


def test_long_values_are_cut_to_120_and_empty_dropped(client, bo):
    client.get("/?utm_source=" + "s" * 300 + "&utm_medium=&fbclid=" + "F" * 300)
    client.set_cookie("_fbp", "p" * 300)
    client.post(f"/book/{A}", data=BOOK_FORM)
    [body] = _bodies(bo)
    att = body["attribution"]
    assert att["utm_source"] == "s" * 120 and att["fbclid"] == "F" * 120 and att["fbp"] == "p" * 120
    assert "utm_medium" not in att
    assert max(len(x) for x in att.values()) <= 120 and len(att) <= 12


def test_idempotent_retry_carries_the_same_bytes(client, bo):
    bo.route = _route(StubResponse(409, {"error": "idempotency_in_progress"}, {"Retry-After": "1"}),
                      StubResponse(503, {"error": "busy"}, {"Retry-After": "1"}),
                      StubResponse(200, OK))
    client.get(LANDING)
    r = client.post(f"/book/{A}", data=BOOK_FORM)
    assert r.headers["Location"] == OK["payment_url"]
    assert len(bo.raw_bodies) == 3 and len(set(bo.raw_bodies)) == 1
    assert json.loads(bo.raw_bodies[0])["attribution"]["fbclid"] == FBCLID


def test_tag_values_never_reach_the_log(client, bo, caplog):
    caplog.set_level(logging.DEBUG)
    client.get(LANDING)
    visit_id = _visit_cookie(client)["visit_id"]
    client.post(f"/book/{A}", data=BOOK_FORM)
    text = "\n".join(r.getMessage() for r in caplog.records)
    assert FBCLID not in text and visit_id not in text and "winter" not in text


# --- conv_id → eventID Purchase ---------------------------------------------------

def test_conv_id_becomes_purchase_event_id(client, mock_client):
    mock_client.booking_status = dict(mock_client.booking_status, conv_id="conv-abc")
    html = client.get("/booking-confirmed?ref=test1234").get_data(as_text=True)
    assert 'eventId = "conv-abc"' in html and "{ eventID: eventId }" in html
    assert 'var id = "test1234"' in html                        # ключ «один раз» — за номером броні


def test_without_conv_id_event_id_is_booking_ref(client, mock_client):
    html = client.get("/booking-confirmed?ref=test1234").get_data(as_text=True)
    assert 'eventId = "test1234"' in html and "{ eventID: eventId }" in html
