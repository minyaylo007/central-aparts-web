"""
Мережевий збій бек-офісу в читанні (09.12.2026: ~20 с перезапуску дали гостю 500 і ERROR
unhandled_exception). Таймаут і обрив зв'язку — та сама очікувана недоступність, що 503:
BackofficeUnavailable, сторінка без кешу — public_error 503 «спробуйте за хвилину»,
JSON-ручки — 503 busy, у журналі один WARNING backoffice_unavailable без URL і параметрів
з тим самим підписом у сторожа журналів, що й 503. Записи (/book) — без змін.
"""
import importlib.util
import logging
from pathlib import Path

import pytest
import requests

import api_client
from app import app as flask_app
from conftest import StubResponse, default_route
from translations import get_t

# critical: доступність сторінок, коли бек-офіс не відповідає
pytestmark = pytest.mark.critical

_SPEC = importlib.util.spec_from_file_location(
    "log_watch_net", Path(__file__).resolve().parent.parent / "scripts" / "log_watch.py")
lw = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(lw)

SECRET_URL = "https://backoffice.invalid/api/public/quote/x?coupon_phone=%2B380000000000"
ERRORS = [requests.ConnectionError, requests.ReadTimeout, requests.ConnectTimeout]
QUOTE_URL = "/api/quote/apt-uuid-a?check_in=2030-06-01&check_out=2030-06-03&guests=2"


@pytest.fixture(params=ERRORS, ids=lambda c: c.__name__)
def down(request, real_client, monkeypatch, caplog):
    """Бек-офіс не відповідає на жодне звернення; текст винятку несе URL із query."""
    exc = request.param

    def route(method, path, params, headers, body):
        raise exc(f"HTTPSConnectionPool: Max retries exceeded with url: {SECRET_URL}")
    real_client.session.route = route
    # як на проді: необроблений виняток — це 500, а не проброс у тест
    monkeypatch.setitem(flask_app.config, "PROPAGATE_EXCEPTIONS", False)
    api_client._unavailable_log._last.clear()          # ліміт 1 рядок/с — з чистого аркуша
    caplog.set_level(logging.INFO)
    return exc


def _alerts(caplog):
    return [r for r in caplog.records if r.levelno >= logging.WARNING]


def _assert_one_warning(caplog, exc, call):
    alerts = _alerts(caplog)
    assert [r.levelname for r in alerts] == ["WARNING"]
    msg = alerts[0].getMessage()
    assert msg == (f"backoffice_unavailable status=none cause={exc.__name__} "
                   f"retry_after=none call={call} suppressed=0")
    text = "\n".join(r.getMessage() for r in caplog.records)
    assert "unhandled_exception" not in text
    assert "http" not in text and "coupon_phone" not in text and "000000" not in text
    assert all(r.exc_info is None for r in caplog.records)


def test_apartment_page_is_503_not_500(client, down, caplog):
    r = client.get("/apartment/apt-uuid-a")
    assert r.status_code == 503
    assert r.headers["Retry-After"] == "5"
    html = r.get_data(as_text=True)
    assert 'data-error-code="503"' in html
    assert get_t("ua")("error_unavailable_try_minute") in html
    assert get_t("ua")("error_server_title") not in html
    _assert_one_warning(caplog, down, "apartment")


def test_apartment_page_en(client, down):
    client.get("/lang/en")
    html = client.get("/apartment/apt-uuid-a").get_data(as_text=True)
    assert get_t("en")("error_unavailable_try_minute") in html


def test_apartment_page_serves_stale(client, down, real_client):
    """Є значення в кеші — гість бачить квартиру, як і при 503."""
    real_client.session.route = default_route
    assert client.get("/apartment/apt-uuid-a").status_code == 200
    for key, (_, value) in list(api_client._ttl_cache.items()):
        api_client._ttl_cache[key] = (0, value)

    def route(method, path, params, headers, body):
        raise down("boom")
    real_client.session.route = route
    r = client.get("/apartment/apt-uuid-a")
    assert r.status_code == 200
    assert "Апартаменти A" in r.get_data(as_text=True)


def test_home_stays_200_with_empty_catalog(client, down, caplog):
    """Головна читає каталог через кеш; без кешу — порожній список, не 500."""
    r = client.get("/")
    assert r.status_code == 200
    assert "unhandled_exception" not in "\n".join(m.getMessage() for m in caplog.records)
    assert any(m.getMessage().startswith("backoffice_unavailable ") for m in _alerts(caplog))


def test_json_endpoint_is_503_busy(client, down, real_client, caplog):
    r = client.get(QUOTE_URL)
    assert r.status_code == 503
    assert r.get_json() == {"error": "busy"}
    assert r.headers["Retry-After"] == "5"
    assert real_client.session.total() == 1                # без повтору
    _assert_one_warning(caplog, down, "quote")


def test_other_exception_is_not_swallowed(real_client):
    """Не мережа (тут — зламаний JSON-кодек) лишається собою: ловимо лише два класи."""
    def route(method, path, params, headers, body):
        raise ValueError("boom")
    real_client.session.route = route
    with pytest.raises(ValueError):
        real_client.client.get_rates("apt-uuid-a")


def test_watchdog_signature_same_as_503(client, down, real_client, caplog):
    """Сторож журналів рахує рядок за підписом «рівень + подія + call=»: мережевий збій і
    503 — один підпис, тож будять однаково (одне повідомлення на годину)."""
    client.get("/api/availability/apt-uuid-a")
    net = _alerts(caplog)[0].getMessage()
    caplog.clear()
    api_client._unavailable_log._last.clear()
    real_client.session.route = lambda *a: StubResponse(503, "x", {"Retry-After": "30"},
                                                        content_type="text/html")
    client.get("/api/availability/apt-uuid-a")
    http = _alerts(caplog)[0].getMessage()
    assert net != http

    def sig(msg):
        return lw.parse_journal_line(f"[2026-12-09 19:42:00 +0200] [123] [WARNING] {msg}")
    assert sig(net) == sig(http) == ("WARNING backoffice_unavailable call=availability", False)
