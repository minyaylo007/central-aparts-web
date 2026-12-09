"""scripts/ig_batch.py — чернетка пачки для Instagram без мережі й без браузера:
сторінки сайту вигадані, фото намальовані Pillow, знімок історій підмінено."""

from __future__ import annotations

import datetime
import io
import json
import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "scripts"))
import ig_batch  # noqa: E402
import ig_queue  # noqa: E402

SITE = "https://site.example.com"
MEDIA = SITE + "/ig-media"
FACTS = {"name": "Квартира A", "guests": 4, "street": "вул. Головна, 51", "city": "Чернівці",
         "description": "Апартаменти в центрі міста. Друге речення.",
         "amenities": ["Wi-Fi", "Кондиціонер", "Фен", "Електрочайник"]}
HOME = ('<a href="/apartment/aaa-111?book=1">A</a><a href="/apartment/bbb-222?book=1">B</a>'
        '<a href="/apartment/aaa-111">ще раз</a>')


def apartment_page(name: str, photos: list[str]) -> str:
    images = "".join(f'<img src="https://img.example.com/static/img/apt/{photo}.webp" class="gallery-photo">'
                     for photo in photos)
    ld = json.dumps({"@graph": [{"@type": "Apartment", "name": name, "description": FACTS["description"],
                                 "address": {"streetAddress": FACTS["street"], "addressLocality": FACTS["city"]}}]},
                    ensure_ascii=False)
    return (f'<h1 class="apt-detail-name">{name}</h1><span class="apt-price">1 999 грн</span>'
            f'<span class="amenity-chip"><i class="bi"></i> Wi-Fi</span><span class="amenity-chip">Фен</span>'
            f'<div class="guest-counter" data-max="4"></div>{images}'
            f'<script type="application/ld+json">{ld}</script>')


# ---------------------------------------------------------------- кадрування

@pytest.mark.parametrize("source, target, focus, expected", [
    ((1024, 683), (1080, 1350), 0.5, (239, 0, 785, 683)),      # широке фото → вертикальний допис, центр
    ((1024, 683), (1080, 1350), 0.0, (0, 0, 546, 683)),
    ((1024, 683), (1080, 1350), 1.0, (478, 0, 1024, 683)),
    ((683, 1024), (1080, 1350), 0.5, (0, 85, 683, 939)),       # вертикальне фото: вільна вісь — висота
    ((1080, 1350), (1080, 1350), 0.5, (0, 0, 1080, 1350)),
])
def test_crop_box_keeps_ratio_and_stays_inside(source, target, focus, expected):
    box = ig_batch.crop_box(*source, *target, focus)
    assert box == expected
    left, top, right, bottom = box
    assert 0 <= left < right <= source[0] and 0 <= top < bottom <= source[1]
    assert abs((right - left) / (bottom - top) - target[0] / target[1]) < 0.01     # без розтягування


def test_crop_box_clamps_focus_and_rejects_empty():
    assert ig_batch.crop_box(1024, 683, 1080, 1350, 7) == ig_batch.crop_box(1024, 683, 1080, 1350, 1.0)
    with pytest.raises(ig_batch.BatchError):
        ig_batch.crop_box(0, 683, 1080, 1350)


def test_upscale_and_default_focuses():
    assert ig_batch.upscale_factor(1024, 683, 1080, 1350) == pytest.approx(1350 / 683, rel=0.01)
    assert ig_batch.upscale_factor(6000, 4000, 1080, 1350) < 1
    assert ig_batch.default_focuses(1024, 683, 1080, 1350) == (0.5, 0.0, 1.0)     # кадр бере половину ширини
    assert ig_batch.default_focuses(683, 1024, 1080, 1350) == (0.5,)              # кадр бере 83 % висоти


# ---------------------------------------------------------------- розклад і план

def test_schedule_is_post_at_ten_and_story_at_eighteen():
    slots = ig_batch.build_schedule(datetime.date(2026, 12, 30), 3)
    assert [slot["at"] for slot in slots] == [
        "2026-12-30T10:00", "2026-12-30T18:00", "2026-12-31T10:00", "2026-12-31T18:00",
        "2027-01-01T10:00", "2027-01-01T18:00"]
    assert slots[0]["name"] == "2026-12-30-post.jpg" and slots[5]["name"] == "2027-01-01-story.jpg"
    assert all(ig_batch.MEDIA_NAME_RE.fullmatch(slot["name"]) for slot in slots)
    with pytest.raises(ig_batch.BatchError):
        ig_batch.build_schedule(datetime.date(2026, 12, 30), 0)


def test_first_day_is_tomorrow_in_kyiv():
    late = datetime.datetime(2026, 12, 9, 22, 30, tzinfo=datetime.timezone.utc)   # у Києві вже 10.12, 00:30
    assert ig_batch.first_day(late) == datetime.date(2026, 12, 11)
    assert ig_batch.first_day(late.replace(hour=12)) == datetime.date(2026, 12, 10)


def make_apartments(count: int = 2, photos: int = 5, focuses=(0.5, 0.0, 1.0)) -> list[dict]:
    return [{"name": f"Квартира {index}",
             "photos": [{"stem": f"a{index}p{number}", "post": focuses, "story": focuses} for number in range(photos)]}
            for index in range(count)]


def test_plan_alternates_apartments_and_never_repeats_a_frame():
    plan = ig_batch.plan_frames(make_apartments(), 14)
    assert len(plan) == 28
    frames = [(frame["kind"], frame["stem"], frame["focus"]) for frame in plan]
    assert len(set(frames)) == 28                                   # жоден кадр не вийшов двічі
    posts = [frame for frame in plan if frame["kind"] == "post"]
    stories = [frame for frame in plan if frame["kind"] == "story"]
    assert [frame["apt"] for frame in posts] == [0, 1] * 7          # квартири чергуються
    assert [frame["apt"] for frame in stories] == [1, 0] * 7        # за день видно обидві
    for post, story in zip(posts, stories):
        assert post["stem"] != story["stem"]
    # спершу кожне фото по разу, і лише потім другі кадри тих самих фото
    assert len({frame["stem"] for frame in posts[:10]}) == 10
    assert sum(1 for frame in plan if frame["repeat"]) == 28 - 10


def test_plan_fails_loudly_when_frames_run_out():
    with pytest.raises(ig_batch.BatchError, match="не вистачає кадрів"):
        ig_batch.plan_frames(make_apartments(count=1, photos=2, focuses=(0.5,)), 3)
    with pytest.raises(ig_batch.BatchError):
        ig_batch.plan_frames([], 1)


def test_plan_skips_photo_excluded_by_focus():
    apartments = make_apartments(count=1, photos=3, focuses=(0.5,))
    apartments[0]["photos"][0]["post"] = ()                         # це фото в дописи не брати
    plan = ig_batch.plan_frames(apartments, 2)
    assert "a0p0" not in [frame["stem"] for frame in plan if frame["kind"] == "post"]


# ---------------------------------------------------------------- тексти

@pytest.mark.parametrize("turn", range(6))
def test_caption_passes_own_check_and_ends_with_call(turn):
    caption = ig_batch.build_caption(FACTS, turn)
    assert ig_batch.check_caption(caption) == []
    lines, tags = ig_batch.split_caption(caption)
    assert lines[0] == "Квартира A — Central Square Apartments, Чернівці."
    assert "профілі" in lines[-1]
    assert 1 <= len(tags) <= 8
    assert not any(char.isdigit() and "грн" in caption for char in caption)


def test_caption_rotates_facts_and_leads_with_visible_amenity():
    seconds = {ig_batch.split_caption(ig_batch.build_caption(FACTS, turn))[0][1] for turn in range(3)}
    assert seconds == {"До 4 гостей.", "Адреса: вул. Головна, 51, Чернівці.", "Апартаменти в центрі міста."}
    assert "У квартирі: Фен · Електрочайник · Wi-Fi." in ig_batch.build_caption(FACTS, 0, "Фен")


@pytest.mark.parametrize("caption, word", [
    ("Рядок.\nБронюйте за посиланням у профілі.\n\n" + " ".join(f"#т{n}" for n in range(9)), "хештегів 9"),
    ("Бронюйте за посиланням у профілі.\n\n#Чернівці", "рядків у підписі 1"),
    ("Квартира.\nВід 1500 грн за ніч.\nБронюйте за посиланням у профілі.\n\n#Чернівці", "ціна"),
    ("Квартира.\nОцінка 9,6 на Booking.\nБронюйте за посиланням у профілі.\n\n#Чернівці", "ціна"),
    ("Квартира.\nЗатишно.\n\n#Чернівці", "останній рядок"),
    ("Квартира.\n" + "довго " * 30 + "\nБронюйте за посиланням у профілі.\n\n#Чернівці", "довший"),
])
def test_caption_check_can_say_no(caption, word):
    assert any(word in problem for problem in ig_batch.check_caption(caption))


def test_story_line_is_short_and_prefers_what_is_on_the_photo():
    assert ig_batch.build_story_line(FACTS, 0, "Фен") == "Фен"
    lines = [ig_batch.build_story_line(FACTS, turn) for turn in range(6)]
    assert lines[0] == "Квартира A · до 4 гостей" and lines[1] == "вул. Головна, 51, Чернівці"
    assert all(len(line) <= ig_batch.STORY_LINE_MAX and "\n" not in line for line in lines)
    # без підказки зручність на кадр не ставимо: її на цьому фото може не бути
    assert not set(lines) & set(FACTS["amenities"])


def test_focus_points_tie_an_amenity_to_one_frame():
    apartment = {"name": "Квартира A", "amenities": ["Фен", "Wi-Fi"]}
    assert ig_batch.focus_points([0.5, [0.1, "Фен"]], "Wi-Fi", apartment) == ((0.5, "Wi-Fi"), (0.1, "Фен"))
    assert ig_batch.focus_points([], "", apartment) == ()
    with pytest.raises(ig_batch.BatchError, match="Басейн"):
        ig_batch.focus_points([[0.5, "Басейн"]], "", apartment)


def test_queue_record_is_accepted_by_the_queue():
    post, story = ig_batch.build_schedule(datetime.date(2026, 12, 10), 1)
    record = ig_batch.queue_record(post, "Підпис", MEDIA + "/")
    assert record == {"at": "2026-12-10T10:00", "type": "post", "url": MEDIA + "/2026-12-10-post.jpg",
                      "caption": "Підпис", "ai": False, "status": "wait"}
    ig_queue.check_record(record)
    story_record = ig_batch.queue_record(story, "Підпис", MEDIA)
    assert story_record["caption"] == "" and story_record["type"] == "story"
    ig_queue.check_record(story_record)


# ---------------------------------------------------------------- контраст і поля

def test_contrast_ratio_matches_wcag():
    assert ig_batch.contrast_ratio((0, 0, 0), (255, 255, 255)) == pytest.approx(21, abs=0.01)
    assert ig_batch.contrast_ratio((120, 120, 120), (120, 120, 120)) == pytest.approx(1)
    cream, dark = ig_batch.parse_hex("#EDE6D9"), ig_batch.parse_hex("#221E1B")
    assert ig_batch.contrast_ratio(cream, dark) > 12


def test_worst_contrast_looks_at_the_lightest_background_not_the_average():
    cream = ig_batch.parse_hex("#EDE6D9")
    dark, white = (34, 30, 27), (250, 250, 250)
    assert ig_batch.worst_contrast(cream, [dark] * 100) > ig_batch.MIN_CONTRAST
    assert ig_batch.worst_contrast(cream, [dark] * 80 + [white] * 20) < ig_batch.MIN_CONTRAST
    assert ig_batch.worst_contrast(cream, [dark] * 999 + [white]) > ig_batch.MIN_CONTRAST   # один піксель — не фон


@pytest.mark.parametrize("box, word", [
    ({"x": 84, "y": 1400, "w": 600, "h": 100}, None),
    ({"x": 84, "y": 200, "w": 600, "h": 100}, "верхні"),
    ({"x": 84, "y": 1600, "w": 600, "h": 100}, "нижні"),
    ({"x": 84, "y": 1400, "w": 1000, "h": 100}, "бічного"),
    ({"x": 84, "y": 1400, "w": 0, "h": 0}, "порожній"),
])
def test_safe_box(box, word):
    problems = ig_batch.check_safe_box(box)
    assert (problems == []) if word is None else any(word in problem for problem in problems)


def test_tokens_come_from_site_styles():
    css = (ig_batch.ROOT / "static" / "styles.css").read_text(encoding="utf-8")
    tokens = ig_batch.read_tokens(css)
    assert set(tokens) == set(ig_batch.TOKENS)
    assert all(ig_batch.parse_hex(value) for value in tokens.values())
    with pytest.raises(ig_batch.BatchError):
        ig_batch.read_tokens(":root{--oak:#C9A26B;}")


def test_story_html_uses_site_fonts_and_escapes_text():
    page = ig_batch.story_html("base.jpg", "Чай <та> кава", {"--espresso-deep": "#221E1B", "--cream-text": "#EDE6D9",
                                                           "--oak": "#C9A26B"})
    assert "Cormorant Garamond" in page and "'Inter'" in page
    assert "Чай &lt;та&gt; кава" in page and ig_batch.SITE_LABEL in page
    assert "http" not in page.replace(ig_batch.SITE_LABEL, "")       # жодної зовнішньої адреси


# ---------------------------------------------------------------- сторінки сайту

def test_media_name_rule_is_the_route_rule():
    import app
    assert ig_batch.MEDIA_NAME_RE.pattern == app._IG_MEDIA_NAME_RE.pattern


def test_parse_home_and_apartment_take_only_facts():
    assert ig_batch.parse_home(HOME) == ["/apartment/aaa-111", "/apartment/bbb-222"]
    facts = ig_batch.parse_apartment(apartment_page("Квартира A", ["IMG_1", "IMG_2", "IMG_1"]))
    assert facts["name"] == "Квартира A" and facts["guests"] == 4
    assert facts["amenities"] == ["Wi-Fi", "Фен"]
    assert (facts["street"], facts["city"]) == ("вул. Головна, 51", "Чернівці")
    assert [ig_batch.photo_stem(url) for url in facts["photo_urls"]] == ["IMG_1", "IMG_2"]
    assert "грн" not in json.dumps(facts, ensure_ascii=False)           # ціна зі сторінки не читається
    with pytest.raises(ig_batch.BatchError):
        ig_batch.parse_apartment("<h1>без назви</h1>")


def test_fetcher_is_get_only_slow_and_refuses_forms_and_api():
    clock = {"now": 100.0}
    naps, seen = [], []

    def sleep(seconds):
        naps.append(seconds)
        clock["now"] += seconds

    fetcher = ig_batch.Fetcher(opener=lambda url: seen.append(url) or b"ok", clock=lambda: clock["now"], sleep=sleep)
    assert fetcher.get(SITE + "/") == b"ok"
    fetcher.get(SITE + "/apartment/aaa-111")
    assert naps == [pytest.approx(1.0)] and fetcher.count == 2          # не частіше одного запиту на секунду
    for bad in ("/api/quote", "/book", "/apartment/aaa?book=1", "/coupon"):
        with pytest.raises(ig_batch.BatchError):
            fetcher.get(SITE + bad)
    with pytest.raises(ig_batch.BatchError):
        fetcher.get("http://site.example.com/")
    assert len(seen) == 2


# ---------------------------------------------------------------- збирання цілком (Pillow, без мережі й браузера)

def picture(width: int, height: int, colour) -> bytes:
    from PIL import Image
    buffer = io.BytesIO()
    Image.new("RGB", (width, height), colour).save(buffer, "WEBP")
    return buffer.getvalue()


def fake_site(url: str) -> bytes:
    if url == SITE + "/":
        return HOME.encode()
    if url.endswith("/apartment/aaa-111"):
        return apartment_page("Квартира A", ["A1", "A2", "A3"]).encode()
    if url.endswith("/apartment/bbb-222"):
        return apartment_page("Квартира B", ["B1", "B2", "B3"]).encode()
    if "/static/img/apt/" in url:
        return picture(1024, 683, (60, 50, 40))
    raise AssertionError(f"несподіваний запит: {url}")


def fake_shots(jobs, work, runner=None):
    """Замість браузера: темний кадр 1080×1920 і текст у безпечних полях."""
    from PIL import Image
    for job in jobs:
        for key in ("png", "bare"):
            Image.new("RGB", ig_batch.STORY_SIZE, (34, 30, 27)).save(job[key], "PNG")
    return [{"boxes": {"line": {"x": 84, "y": 1440, "w": 500, "h": 104}, "site": {"x": 84, "y": 1574, "w": 420, "h": 42}},
             "fonts": {"Cormorant Garamond": True, "Inter": True}} for _job in jobs]


@pytest.fixture
def draft(tmp_path, monkeypatch):
    pytest.importorskip("PIL")
    monkeypatch.setattr(ig_batch, "shoot_stories", fake_shots)
    out = tmp_path / "draft"
    fetcher = ig_batch.Fetcher(opener=fake_site, sleep=lambda seconds: None)
    summary = ig_batch.build(out, SITE, MEDIA, datetime.date(2026, 12, 10), 4, fetcher=fetcher)
    return out, summary, fetcher


def test_build_makes_a_draft_the_queue_accepts(draft):
    out, summary, fetcher = draft
    assert fetcher.count == 1 + 2 + 6                                    # головна, дві квартири, шість фото
    assert out.stat().st_mode & 0o777 == 0o700
    names = sorted(path.name for path in out.iterdir())
    assert names == sorted([f"2026-12-{day}-{kind}.{ext}" for day in (10, 11, 12, 13) for kind in ("post", "story")
                            for ext in ("jpg", "txt")] + ["queue-draft.jsonl", "preview.html"])
    assert all(path.stat().st_mode & 0o777 == 0o600 for path in out.iterdir())
    records = ig_queue.load(out / "queue-draft.jsonl")
    assert [record["type"] for record in records] == ["post", "story"] * 4
    assert all(record["status"] == "wait" and record["ai"] is False for record in records)
    assert records[0]["url"] == MEDIA + "/2026-12-10-post.jpg"
    assert ig_batch.image_info(out / "2026-12-10-post.jpg") == ("JPEG", (1080, 1350))
    assert ig_batch.image_info(out / "2026-12-10-story.jpg") == ("JPEG", (1080, 1920))
    preview = (out / "preview.html").read_text(encoding="utf-8")
    assert preview.count("data:image/jpeg;base64,") == 8 and "2026-12-13-story.jpg" in preview
    assert ig_batch.verify_draft(out, MEDIA) == []
    assert any("Квартир на сайте: 2, фото: 6" in line for line in summary)


def test_verify_can_say_no(draft):
    """Перевірка чернетки ловить кожну зіпсовану річ, а не лише мовчить на справній."""
    from PIL import Image
    out = draft[0]
    Image.new("RGB", (1080, 1080), (0, 0, 0)).save(out / "2026-12-10-post.jpg", "JPEG")       # не той розмір
    (out / "2026-12-11-post.txt").write_text("Зовсім інший підпис\n", encoding="utf-8")       # розійшовся з чергою
    (out / "2026-12-12-story.jpg").unlink()                                                    # файла нема
    (out / "2026-12-13-story.txt").write_text("перший\nдругий\n", encoding="utf-8")            # два рядки на кадрі
    out.chmod(0o755)
    problems = "\n".join(ig_batch.verify_draft(out, MEDIA))
    for expected in ("2026-12-10-post.jpg: JPEG 1080×1080", "2026-12-11-post.jpg: підпис у черзі не збігається",
                     "2026-12-12-story.jpg: файла нема", "2026-12-13-story.txt: на кадрі історії", "права 700"):
        assert expected in problems
    assert "адреса не під" in "\n".join(ig_batch.verify_draft(out, "https://other.example.com/ig-media"))


def test_build_refuses_low_contrast_story(tmp_path, monkeypatch):
    pytest.importorskip("PIL")

    def light_shots(jobs, work, runner=None):
        from PIL import Image
        reports = fake_shots(jobs, work)
        for job in jobs:
            Image.new("RGB", ig_batch.STORY_SIZE, (240, 238, 230)).save(job["bare"], "PNG")    # світлий фон під текстом
        return reports

    monkeypatch.setattr(ig_batch, "shoot_stories", light_shots)
    fetcher = ig_batch.Fetcher(opener=fake_site, sleep=lambda seconds: None)
    with pytest.raises(ig_batch.BatchError, match="контраст"):
        ig_batch.build(tmp_path / "draft", SITE, MEDIA, datetime.date(2026, 12, 10), 2, fetcher=fetcher)


def test_cli_check_reports_missing_draft(tmp_path, capsys):
    assert ig_batch.main(["check", "--out", str(tmp_path / "nope")]) == 1
    assert "нема теки" in capsys.readouterr().err
