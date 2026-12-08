"""
Мітка візиту (P-2026-12-08-01): звідки прийшов гість — у first-party cookie сайту, а при
броні одним необов'язковим полем `attribution` у бек-офіс (звʼязка «клік реклами → бронь»).

Cookie `cs_visit` — base64url(JSON), HttpOnly (JS її не читає), 90 днів від першого заходу:
visit_id (випадковий, не про людину), utm_source / utm_medium / utm_campaign / utm_content,
fbclid (регістр як прийшов), landing (шлях без query), first_seen (UTC). Поки жива — не
перезаписується; новий захід з ІНШИМИ utm або fbclid замінює весь набір міток (старі utm з
новим кліком не змішуємо), visit_id, landing і first_seen лишаються, строк не подовжується.

Значень міток у журнал не писати: fbclid — ідентифікатор кліку.
"""
import base64
import binascii
import json
import uuid
from datetime import datetime, timezone

COOKIE_NAME = "cs_visit"
MAX_AGE = 90 * 24 * 3600
VALUE_MAX = 120            # договір з бек-офісом: рядки до 120 знаків
TAG_KEYS = ("utm_source", "utm_medium", "utm_campaign", "utm_content", "fbclid")
_KEYS = ("visit_id",) + TAG_KEYS + ("landing", "first_seen")
_RAW_MAX = 4096            # більшої cookie сайт не ставить — чуже значення не розбираємо
_TIME_FMT = "%Y-%m-%dT%H:%M:%SZ"


def _clip(value) -> str:
    return value.strip()[:VALUE_MAX] if isinstance(value, str) else ""


def _now() -> datetime:
    return datetime.now(timezone.utc)


def load(raw: str | None) -> dict | None:
    """Cookie → dict лише відомих ключів з непорожніми рядками; сміття, чужий формат або
    cookie без visit_id / first_seen → None (тоді візит починається заново)."""
    if not raw or len(raw) > _RAW_MAX:
        return None
    try:
        data = json.loads(base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4)))
    except (ValueError, binascii.Error, UnicodeDecodeError):
        return None
    if not isinstance(data, dict):
        return None
    visit = {k: _clip(data.get(k)) for k in _KEYS}
    visit = {k: v for k, v in visit.items() if v}
    if "visit_id" not in visit or _age_seconds(visit.get("first_seen")) is None:
        return None
    return visit


def dump(visit: dict) -> str:
    raw = json.dumps(visit, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _age_seconds(first_seen: str | None) -> int | None:
    try:
        seen = datetime.strptime(first_seen or "", _TIME_FMT).replace(tzinfo=timezone.utc)
    except ValueError:
        return None
    return int((_now() - seen).total_seconds())


def tags_from_args(args) -> dict:
    """utm_* і fbclid з query заходу: обрізані до 120, порожні відкинуто."""
    tags = {k: _clip(args.get(k)) for k in TAG_KEYS}
    return {k: v for k, v in tags.items() if v}


def remember(raw_cookie: str | None, args, path: str) -> tuple[str, int] | None:
    """Що покласти в cookie після цього заходу: (значення, max_age) або None — не чіпати.
    Нема живої cookie → новий візит на 90 днів. Є і мітки заходу ті самі або їх нема →
    None. Є і мітки інші → ті самі visit_id / landing / first_seen з новими мітками на
    залишок строку."""
    tags = tags_from_args(args)
    visit = load(raw_cookie)
    left = MAX_AGE - (_age_seconds(visit["first_seen"]) or 0) if visit else 0
    if not visit or left <= 0:
        new = {"visit_id": uuid.uuid4().hex, **tags, "landing": _clip(path),
               "first_seen": _now().strftime(_TIME_FMT)}
        return dump({k: v for k, v in new.items() if v}), MAX_AGE
    if not tags or tags == {k: visit[k] for k in TAG_KEYS if k in visit}:
        return None
    merged = {**{k: v for k, v in visit.items() if k not in TAG_KEYS}, **tags}
    return dump({k: merged[k] for k in _KEYS if k in merged}), min(left, MAX_AGE)


def attribution(cookies) -> dict | None:
    """Поле `attribution` для /book і /book-group: мітки візиту плюс fbp (cookie _fbp
    пікселя Meta, якщо є). Кожне значення до 120 знаків, порожніх нема; нема жодного —
    None, і поля в тілі не буде взагалі."""
    out = dict(load(cookies.get(COOKIE_NAME)) or {})
    fbp = _clip(cookies.get("_fbp"))
    if fbp:
        out["fbp"] = fbp
    return out or None
