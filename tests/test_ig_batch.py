"""scripts/ig_batch.py — чернетка пачки для Instagram без мережі, без браузера й без ffmpeg:
сторінки сайту вигадані, фото намальовані Pillow, знімок карток і монтаж ролика підмінено."""

from __future__ import annotations

import copy
import datetime
import io
import json
import pathlib
import hashlib
import re
import shutil
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "scripts"))
import ig_batch  # noqa: E402
import ig_library  # noqa: E402
import ig_queue  # noqa: E402

SITE = "https://site.example.com"
MEDIA = SITE + "/ig-media"
START = datetime.date(2026, 12, 11)          # п'ятниця
BACKUP_POWER = "Резервне живлення — до 10 годин без світла"
HOME = ('<a href="/apartment/aaa-111?book=1">A</a><a href="/apartment/bbb-222?book=1">B</a>'
        '<a href="/apartment/aaa-111">ще раз</a>')
AMENITIES = ["Wi-Fi", "Великий Smart TV", "Кондиціонер", "Чай та кава", "Self check-in 24/7"]
APARTMENTS = {key: {"name": name, "amenities": AMENITIES, "guests": 4, "street": "вул. Головна, 51", "city": "Чернівці"}
              for key, name in (("kvartyra-a", "Квартира A"), ("kvartyra-b", "Квартира B"))}
# що видно на фото: як у справжній бібліотеці — мало фото, по кілька видів на кожному
VIEWS = {
    "kvartyra-a/a1.jpg": [("bed", "Великий Smart TV"), ("room", ""), ("tv", "")],
    "kvartyra-a/a2.jpg": [("table", ""), ("room", "")],
    "kvartyra-b/b1.jpg": [("table", ""), ("tv", "Великий Smart TV")],
    "kvartyra-b/b2.jpg": [("room", "")],
    "kvartyra-b/b3.jpg": [("tv", "Великий Smart TV"), ("tv", "Чай та кава")],
    "kvartyra-b/b4.jpg": [("bed", ""), ("armchair", ""), ("room", "Кондиціонер")],
}


def views(file: str) -> list[dict]:
    return [{"id": f"v{index}", "focus": 0.2 + 0.3 * index, "subject": subject, "amenity": amenity, "what": ""}
            for index, (subject, amenity) in enumerate(VIEWS[file])]


def photos() -> list[dict]:
    return [{"file": file, "apartment": file.split("/")[0], "views": views(file), "width": 1024, "height": 683}
            for file in VIEWS]


@pytest.fixture(scope="module")
def rubrics() -> dict:
    return ig_batch.load_rubrics()


@pytest.fixture
def plan(rubrics) -> list[dict]:
    return ig_batch.plan_batch(ig_batch.build_schedule(START, 14), photos(), APARTMENTS, rubrics)


def apartment_page(name: str, names: list[str]) -> str:
    images = "".join(f'<img src="https://img.example.com/static/img/apt/{photo}.webp" class="gallery-photo">'
                     for photo in names)
    ld = json.dumps({"@graph": [{"@type": "Apartment", "name": name, "description": "Опис.",
                                 "address": {"streetAddress": "вул. Головна, 51", "addressLocality": "Чернівці"}}]},
                    ensure_ascii=False)
    return (f'<h1 class="apt-detail-name">{name}</h1><span class="apt-price">1 999 грн</span>'
            f'<span class="amenity-chip"><i class="bi"></i> Wi-Fi</span><span class="amenity-chip">Фен</span>'
            f'<div class="guest-counter" data-max="4"></div>{images}'
            f'<script type="application/ld+json">{ld}</script>')


# ---------------------------------------------------------------- кадрування

@pytest.mark.parametrize("source, target, focus, expected", [
    ((1024, 683), (1080, 1350), 0.5, (239, 0, 785, 683)),      # широке фото → вертикальний кадр, центр
    ((1024, 683), (1080, 1350), 0.0, (0, 0, 546, 683)),
    ((683, 1024), (1080, 1350), 0.5, (0, 85, 683, 939)),       # вертикальне фото: вільна вісь — висота
])
def test_crop_box_keeps_ratio_and_stays_inside(source, target, focus, expected):
    box = ig_batch.crop_box(*source, *target, focus)
    assert box == expected
    left, top, right, bottom = box
    assert abs((right - left) / (bottom - top) - target[0] / target[1]) < 0.01     # без розтягування
    assert ig_batch.crop_box(*source, *target, 7) == ig_batch.crop_box(*source, *target, 1.0)
    with pytest.raises(ig_batch.BatchError):
        ig_batch.crop_box(0, 683, 1080, 1350)


@pytest.mark.parametrize("source, kind", [((1024, 683), "story"), ((683, 1024), "story"), ((1024, 683), "post"),
                                          ((6000, 4000), "story")])
def test_window_keeps_whole_photo_and_never_stretches_it_much(source, kind):
    """М'яке фото з сайту стоїть у картці цілим і майже у свій розмір, а не розтягнуте на весь кадр."""
    width, height = ig_batch.window_size(*source, *ig_batch.WINDOW_MAX[kind])
    assert width <= ig_batch.WINDOW_MAX[kind][0] and height <= ig_batch.WINDOW_MAX[kind][1]
    assert width % 2 == 0 and height % 2 == 0
    assert abs(width / height - source[0] / source[1]) < 0.01
    assert width / source[0] <= ig_batch.MAX_STILL_SCALE <= 2
    with pytest.raises(ig_batch.BatchError):
        ig_batch.window_size(0, 683, 936, 940)


# ---------------------------------------------------------------- розклад

@pytest.mark.critical
def test_schedule_for_two_weeks_is_42_stories_4_posts_4_reels():
    slots = ig_batch.build_schedule(START, 14)
    kinds = [slot["kind"] for slot in slots]
    assert (kinds.count("story"), kinds.count("post"), kinds.count("reel")) == (42, 4, 4)
    for offset in range(14):
        date = (START + datetime.timedelta(days=offset)).isoformat()
        assert [slot["time"] for slot in slots if slot["date"] == date and slot["kind"] == "story"] == \
            ["09:00", "13:00", "19:00"]
    weekdays = {"post": set(), "reel": set()}
    for slot in slots:
        if slot["kind"] != "story":
            assert slot["time"] == "11:00"
            weekdays[slot["kind"]].add(datetime.date.fromisoformat(slot["date"]).weekday())
    assert weekdays == {"post": {1, 5}, "reel": {3, 6}}          # допис — вт і сб, ролик — чт і нд
    assert [slot["at"] for slot in slots] == sorted(slot["at"] for slot in slots)
    names = [slot["name"] for slot in slots] + [slot["cover"] for slot in slots if slot["kind"] == "reel"]
    assert len(set(names)) == len(names) and all(ig_batch.MEDIA_NAME_RE.fullmatch(name) for name in names)
    assert ig_batch.check_gaps([ig_queue.parse_at(slot["at"]) for slot in slots]) == []
    with pytest.raises(ig_batch.BatchError):
        ig_batch.build_schedule(START, 0)


def test_gap_check_can_say_no():
    day = datetime.datetime(2026, 12, 11, 9, 0)
    assert ig_batch.check_gaps([day, day + datetime.timedelta(minutes=30)]) == []
    problems = ig_batch.check_gaps([day + datetime.timedelta(minutes=29), day])
    assert len(problems) == 1 and "09:29" in problems[0]


def test_first_day_is_tomorrow_in_kyiv():
    late = datetime.datetime(2026, 12, 9, 22, 30, tzinfo=datetime.timezone.utc)   # у Києві вже 10.12, 00:30
    assert ig_batch.first_day(late) == datetime.date(2026, 12, 11)
    assert ig_batch.first_day(late.replace(hour=12)) == datetime.date(2026, 12, 10)


# ---------------------------------------------------------------- тексти рубрик

def test_rubrics_file_passes_its_own_rules(rubrics):
    assert ig_batch.check_rubrics(rubrics) == []
    assert set(rubrics["cycle"]) == set(ig_batch.TAGS)
    fixed = [entry["text"] for entry in rubrics["amenity"] if entry.get("fixed")]
    assert fixed == [BACKUP_POWER]                                # формулювання власника, слово в слово
    for tag in ("city", "route"):
        assert len(rubrics[tag]) >= 9                             # на 14 днів кола рубрик вистачає
    texts = json.dumps({tag: rubrics[tag] for tag in ("apartment", "amenity", "city", "route", "booking", "posts",
                                                      "reels")}, ensure_ascii=False)
    assert "!" not in re.sub(r'"https://[^"]+"', "", texts)
    for entry in rubrics["city"] + rubrics["route"]:
        assert not re.search(r"\d\s*(хв|год|км|грн)", entry["text"] + entry.get("note", ""))


@pytest.mark.parametrize("change, word", [
    (lambda data: data["city"][0].update(sources=data["city"][0]["sources"][:1]), "два незалежні джерела"),
    (lambda data: data["route"][1].update(sources=["https://a.example/1", "https://www.a.example/2"]),
     "два незалежні джерела"),
    (lambda data: data["city"][0].update(sources=["http://a.example/1", "http://b.example/2"]), "два незалежні джерела"),
    (lambda data: data["city"][1].update(text="Найкраще місто!"), "без знаків оклику"),
    (lambda data: data["booking"][0].update(note="Від 1500 грн за ніч"), "ціна"),
    (lambda data: data["route"][0].update(note="До вокзалу 15 хв"), "час у дорозі"),
    (lambda data: data["city"][0].update(text="довго " * 20), "довший"),
    (lambda data: data["amenity"][0].pop("amenity"), "назва зручності"),
    (lambda data: data["booking"].append(dict(data["booking"][0])), "повторюються"),
    (lambda data: data["cycle"].remove("route"), "cycle"),
    (lambda data: data["labels"].pop("city"), "labels"),
    (lambda data: data["posts"].pop("cta"), "posts"),
    (lambda data: data.pop("hashtags"), "hashtags"),
])
def test_rubrics_check_can_say_no(rubrics, change, word):
    data = copy.deepcopy(rubrics)
    change(data)
    assert any(word in problem for problem in ig_batch.check_rubrics(data))


def test_broken_rubrics_file_stops_the_build(tmp_path, rubrics):
    data = copy.deepcopy(rubrics)
    data["city"][0]["sources"] = []
    broken = tmp_path / "rubrics.json"
    broken.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(ig_batch.BatchError, match="джерела"):
        ig_batch.load_rubrics(broken)
    with pytest.raises(ig_batch.BatchError):
        ig_batch.load_rubrics(tmp_path / "nope.json")
    with pytest.raises(ig_batch.BatchError, match="підстановка"):
        ig_batch.fill("{price} грн", {"name": "A"})


# ---------------------------------------------------------------- план

@pytest.mark.critical
def test_plan_for_two_weeks_has_no_repeats(plan, rubrics):
    assert ig_batch.check_plan(plan) == []
    stories = [entry for entry in plan if entry["kind"] == "story"]
    assert len(stories) == 42 and len(plan) == 50
    assert {entry["tag"] for entry in stories} == set(ig_batch.TAGS)            # усі п'ять рубрик у ділі
    for date in {entry["date"] for entry in plan}:
        today = [entry for entry in plan if entry["date"] == date]
        tags = [entry["tag"] for entry in today if entry["kind"] == "story"]
        assert len(set(tags)) == 3                                             # за день — три різні рубрики
        shown = [file for entry in today for file in entry["photos"]]
        assert len(set(shown)) == len(shown)                                   # жодне фото двічі на день
    lines = [entry["line"] for entry in stories]
    assert len(set(lines)) == len(lines)                                       # жодна думка не повторюється
    captions = [entry["caption"] for entry in plan if entry["kind"] != "story"]
    assert len(set(captions)) == 8 and all(ig_batch.check_caption(caption) == [] for caption in captions)
    assert all(entry["caption"] == "" and ig_batch.check_story_text(entry["line"], entry["note"]) == []
               for entry in stories)
    assert BACKUP_POWER in lines
    labels = rubrics["labels"]
    assert all(entry["label"] == labels[entry["tag"]] for entry in stories)


def test_plan_rests_a_photo_three_days_and_keeps_others_photos_out(plan):
    shown = {}
    for entry in plan:
        if entry["kind"] != "reel":
            for file in entry["photos"]:
                shown.setdefault(file, []).append(datetime.date.fromisoformat(entry["date"]))
    assert shown and all((later - earlier).days >= ig_batch.PHOTO_GAP_DAYS
                         for days in shown.values() for earlier, later in zip(sorted(days), sorted(days)[1:]))
    for entry in plan:
        if entry["tag"] in ("city", "route", "booking"):
            assert entry["photos"] == []            # місто й дорога — лише фірмова картка, чужих фото нема
            assert entry["theme"] == ig_batch.THEMES[entry["tag"]]
        if entry["tag"] == "amenity" and entry["photos"]:
            amenity = [view["amenity"] for view in views(entry["photos"][0])]
            assert any(amenity)                     # фото під зручністю — лише там, де її справді видно


def test_plan_reels_take_five_shots_of_one_apartment(plan):
    reels = [entry for entry in plan if entry["kind"] == "reel"]
    assert [entry["apartment"] for entry in reels] == ["Квартира B", "Квартира A", "Квартира B", "Квартира A"]
    for entry in reels:
        assert ig_batch.REEL_SHOTS <= len(entry["shots"]) <= 7
        assert len({shot["file"].split("/")[0] for shot in entry["shots"]}) == 1
        assert all(shot["motion"]["type"] in ("zoom", "pan") for shot in entry["shots"])
        assert entry["line"] == entry["apartment"] and entry["cover"].endswith("-reel-cover.jpg")
        same_day = [other for other in plan if other["date"] == entry["date"] and other is not entry]
        assert not any(set(other["photos"]) & set(entry["photos"]) for other in same_day)


def test_plan_respects_what_was_already_published(rubrics):
    slots = ig_batch.build_schedule(START, 2)
    history = {file: ["2026-12-10"] for file in VIEWS if file != "kvartyra-b/b2.jpg"}
    plan = ig_batch.plan_batch(slots, photos(), APARTMENTS, rubrics, history)
    assert {file for entry in plan for file in entry["photos"]} <= {"kvartyra-b/b2.jpg"}


def test_plan_fails_loudly_when_material_runs_out(rubrics):
    slots = ig_batch.build_schedule(START, 14)
    with pytest.raises(ig_batch.BatchError, match="нема фото"):
        ig_batch.plan_batch(slots, [], APARTMENTS, rubrics)
    with pytest.raises(ig_batch.BatchError, match="на ролик не вистачає"):
        ig_batch.plan_batch(slots, photos()[:1], APARTMENTS, rubrics)
    short = copy.deepcopy(rubrics)
    for tag in ("city", "route", "booking", "amenity"):
        short[tag] = short[tag][:1]
    with pytest.raises(ig_batch.BatchError, match="скінчилися"):
        ig_batch.plan_batch(slots, photos(), APARTMENTS, short)


def test_reel_shots_need_enough_views():
    one = [photo for photo in photos() if photo["apartment"] == "kvartyra-a"]
    assert len(ig_batch.reel_shots(one, 0)) == 5
    assert ig_batch.reel_shots(one, 0) != ig_batch.reel_shots(one, 1)          # другий ролик — інший порядок і рух
    assert ig_batch.reel_shots(one[:1], 0) is None and ig_batch.reel_shots([], 0) is None


@pytest.mark.parametrize("change, word", [
    (lambda plan: plan[1].update(photos=list(plan[0]["photos"]) or ["x.jpg"], kind="story") or plan[0].update(photos=plan[1]["photos"]),
     "двічі на день"),
    (lambda plan: plan[1].update(tag=plan[0]["tag"]), "рубрика історій повторюється"),
    (lambda plan: plan[5].update(line=plan[0]["line"]), "та сама думка"),
    (lambda plan: [entry.update(caption="Однаковий підпис") for entry in plan if entry["kind"] != "story"],
     "той самий підпис"),
    (lambda plan: [entry.update(photos=["kvartyra-a/a1.jpg"]) for entry in (plan[0], plan[4])], "частіше"),
])
def test_plan_check_can_say_no(plan, change, word):
    change(plan)
    assert any(word in problem for problem in ig_batch.check_plan(plan))


# ---------------------------------------------------------------- підписи й запис черги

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


@pytest.mark.parametrize("line, note, word", [
    ("Стіл біля вікна", "", None),
    ("", "", "одна думка"),
    ("перший\nдругий", "", "одна думка"),
    ("Заходьте!", "", "оклику"),
    ("Стіл", "дуже " * 20, "уточнення"),
])
def test_story_text_check(line, note, word):
    problems = ig_batch.check_story_text(line, note)
    assert (problems == []) if word is None else any(word in problem for problem in problems)


@pytest.mark.critical
def test_queue_records_are_accepted_by_the_queue(plan):
    for entry in plan:
        record = ig_batch.queue_record(entry, MEDIA + "/")
        ig_queue.check_record(record)                                   # офлайн-перевірка живої черги
        assert record["status"] == "wait" and record["ai"] is False and record["tag"] in ig_batch.TAGS
        assert record["url"] == f"{MEDIA}/{entry['name']}" and record["at"] == entry["at"]
        if entry["kind"] == "story":
            assert record["caption"] == "" and "cover" not in record
        elif entry["kind"] == "reel":
            assert record["url"].endswith("-reel.mp4") and record["cover"] == f"{MEDIA}/{entry['cover']}"
        else:
            assert "cover" not in record and record["caption"] == entry["caption"]


# ---------------------------------------------------------------- контраст, поля, картка

def test_contrast_ratio_matches_wcag():
    assert ig_batch.contrast_ratio((0, 0, 0), (255, 255, 255)) == pytest.approx(21, abs=0.01)
    assert ig_batch.contrast_ratio((120, 120, 120), (120, 120, 120)) == pytest.approx(1)
    cream, dark, white = ig_batch.parse_hex("#EDE6D9"), (34, 30, 27), (250, 250, 250)
    assert ig_batch.worst_contrast(cream, [dark] * 100) > ig_batch.MIN_CONTRAST
    assert ig_batch.worst_contrast(cream, [dark] * 80 + [white] * 20) < ig_batch.MIN_CONTRAST   # гірше, а не середнє
    assert ig_batch.worst_contrast(cream, [dark] * 999 + [white]) > ig_batch.MIN_CONTRAST       # один піксель — не фон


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


@pytest.fixture(scope="module")
def tokens() -> dict:
    return ig_batch.read_tokens((ig_batch.ROOT / "static" / "styles.css").read_text(encoding="utf-8"))


def test_tokens_come_from_site_styles_and_every_text_colour_is_readable(tokens):
    assert set(tokens) == set(ig_batch.TOKENS)
    for theme, palette in ig_batch.PALETTES.items():
        background = ig_batch.parse_hex(tokens[palette["bg"]])
        for role in set(ig_batch.TEXT_COLORS.values()):
            ratio = ig_batch.contrast_ratio(ig_batch.parse_hex(tokens[palette[role]]), background)
            assert ratio >= ig_batch.MIN_CONTRAST, (theme, role)
    with pytest.raises(ig_batch.BatchError):
        ig_batch.read_tokens(":root{--oak:#C9A26B;}")


@pytest.mark.parametrize("kind, window", [("story", None), ("story", (936, 624)), ("post", (960, 640)),
                                          ("reel", ig_batch.REEL_WINDOW), ("end", None)])
def test_card_html_uses_site_fonts_escapes_text_and_has_no_outside_address(tokens, kind, window):
    spec = {"kind": kind, "theme": "dark", "label": "Чернівці", "line": "Чай <та> кава", "note": "Уточнення",
            "window": window}
    page = ig_batch.card_html(spec, tokens)
    assert "Cormorant Garamond" in page and "'Inter'" in page
    assert "Чай &lt;та&gt; кава" in page and "<img" not in page                # фото в картку ставить Pillow, не HTML
    assert "http" not in page
    assert (ig_batch.SITE_LABEL in page) == (kind in ("story", "post"))
    assert ('id="window"' in page) == bool(window)
    job = ig_batch.card_job(spec)
    assert (job["width"], job["height"]) == ((1080, 1350) if kind == "post" else (1080, 1920))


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


# ---------------------------------------------------------------- збирання цілком (Pillow; без мережі, браузера, ffmpeg)

def picture(width: int, height: int, colour, kind: str = "WEBP") -> bytes:
    from PIL import Image
    buffer = io.BytesIO()
    Image.new("RGB", (width, height), colour).save(buffer, kind)
    return buffer.getvalue()


def fake_site(url: str) -> bytes:
    if url == SITE + "/":
        return HOME.encode()
    if url.endswith("/apartment/aaa-111"):
        return apartment_page("Квартира A", ["a1", "a2"]).encode()
    if url.endswith("/apartment/bbb-222"):
        return apartment_page("Квартира B", ["b1", "b2", "b3", "b4"]).encode()
    if "/static/img/apt/" in url:
        shade = sum(url.encode()) % 120
        return picture(1024, 683, (60 + shade, 50, 40))
    raise AssertionError(f"несподіваний запит: {url}")


def fake_shots(jobs, work, runner=None):
    """Замість браузера: кадр кольору фону картки, тексти в безпечних полях, вікно — де його просили."""
    from PIL import Image
    reports = []
    for job in jobs:
        page = pathlib.Path(job["html"]).read_text(encoding="utf-8")
        background = ig_batch.parse_hex(re.search(r"--bg:(#[0-9A-Fa-f]+)", page).group(1))
        frame = Image.new("RGB", (job["width"], job["height"]), background)
        mark = tuple(hashlib.sha256(page.encode()).digest()[:3])               # кожна картка — свій кадр
        frame.paste(mark, (72, job["height"] - 90, 372, job["height"] - 30))   # осторонь від текстів
        for key in ("png", "bare"):
            frame.save(job[key], "PNG")
        tall = job["height"] == 1920
        rows = {"eyebrow": (280, 36), "line": (340, 100), "note": (1440, 50), "sub": (1440, 60), "site": (1600, 40)} if tall \
            else {"eyebrow": (90, 36), "line": (140, 90), "note": (1000, 50), "sub": (1000, 60), "site": (1220, 40)}
        boxes = {key: {"x": 72, "y": top, "w": 600, "h": height} for key, (top, height) in rows.items()
                 if f'id="{key}"' in page}
        window = re.search(r'id="window" style="width:(\d+)px;height:(\d+)px"', page)
        if window:
            width, height = int(window.group(1)), int(window.group(2))
            boxes["window"] = {"x": (job["width"] - width) / 2, "y": 480 if tall else 260, "w": width, "h": height}
        reports.append({"boxes": boxes, "fonts": {"Cormorant Garamond": True, "Inter": True}})
    return reports


def fake_reel(shots, card_png, end_png, window, out):
    from PIL import Image
    assert ig_batch.REEL_SHOTS <= len(shots) <= 7 and all(pathlib.Path(shot["photo"]).is_file() for shot in shots)
    ig_batch.write_private(pathlib.Path(out), b"mp4 " + pathlib.Path(out).name.encode())
    with Image.open(card_png) as card:
        cover = card.convert("RGB")
    return {"cover": cover, "seconds": 14.1, "board": [cover, cover, cover]}


def make_library(root: pathlib.Path) -> pathlib.Path:
    """Бібліотека, як після команди library: фото з вигаданого сайту й підсумок перегляду очима."""
    fetcher = ig_batch.Fetcher(opener=fake_site, sleep=lambda seconds: None)
    added = ig_batch.sync_library(root, SITE, fetcher, today=datetime.date(2026, 12, 9))
    assert len(added) == 6 and fetcher.count == 1 + 2 + 6
    notes = {pathlib.PurePosixPath(file).stem: {"what": "кімната", "quality": "good", "views": views(file)}
             for file in VIEWS}
    notes_file = root / "notes.json"
    notes_file.write_text(json.dumps(notes, ensure_ascii=False), encoding="utf-8")
    assert ig_batch.apply_notes(root, notes_file) == []
    library = ig_library.Library(root).load()
    for key, facts in library.apartments.items():
        facts["amenities"] = AMENITIES
    library.save_apartments(library.apartments)
    return root


DAYS = 7          # тиждень: 21 історія, 2 дописи, 2 ролики — усі гілки збирання, а тест не тягнеться


def fakes(patch) -> None:
    patch.setattr(ig_batch, "shoot_cards", fake_shots)
    patch.setattr(ig_batch, "make_reel", fake_reel)
    patch.setattr(ig_batch, "probe_reel", lambda path: [])


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    """Чернетку збираємо один раз; кожен тест дістає власну копію."""
    pytest.importorskip("PIL")
    root = tmp_path_factory.mktemp("built")
    with pytest.MonkeyPatch.context() as patch:
        fakes(patch)
        library = make_library(root / "library")
        summary = ig_batch.build(root / "2026-12b", library, MEDIA, START, DAYS)
    return root, summary


@pytest.fixture
def draft(built, tmp_path, monkeypatch):
    fakes(monkeypatch)
    root, summary = built
    for name in ("library", "2026-12b"):
        shutil.copytree(root / name, tmp_path / name)
    return tmp_path / "2026-12b", summary, tmp_path / "library"


@pytest.mark.critical
def test_build_makes_a_draft_the_queue_accepts(draft):
    out, summary, library = draft
    assert out.stat().st_mode & 0o777 == 0o700
    assert all(path.stat().st_mode & 0o777 == 0o600 for path in out.iterdir())
    records = ig_queue.load(out / "queue-draft.jsonl")
    assert ig_batch.count_kinds(out) == {"story": 21, "post": 2, "reel": 2}
    assert all(record["status"] == "wait" and record["ai"] is False and record["tag"] in ig_batch.TAGS
               for record in records)
    reel = next(record for record in records if record["type"] == "reel")
    assert reel["url"] == MEDIA + "/2026-12-13-reel.mp4" and reel["cover"] == MEDIA + "/2026-12-13-reel-cover.jpg"
    assert ig_batch.image_info(out / "2026-12-12-post.jpg") == ("JPEG", (1080, 1350))
    assert ig_batch.image_info(out / "2026-12-11-story-1.jpg") == ("JPEG", (1080, 1920))
    assert ig_batch.image_info(out / "2026-12-13-reel-cover.jpg") == ("JPEG", (1080, 1920))
    preview = (out / "preview.html").read_text(encoding="utf-8")
    assert 'href="2026-12-13-reel.mp4"' in preview and preview.count('alt="кадр ') == 6   # три кадри на ролик
    assert not re.search(r'(src|href)="(https?:|//)', preview)
    assert ig_batch.verify_draft(out, MEDIA, DAYS) == []
    assert ig_batch.main(["check", "--out", str(out), "--media-url", MEDIA, "--days", str(DAYS)]) == 0
    assert any("историй 21, постов с фото 2, рилсов 2" in line for line in summary)


def test_build_marks_usage_in_library_and_rebuild_does_not_double_it(draft, monkeypatch):
    out, _summary, library = draft
    plan = json.loads((out / "plan.json").read_text(encoding="utf-8"))
    expected = sum(len(entry["photos"]) for entry in plan)
    used = [use for record in ig_library.Library(library).load().records for use in record["used"]]
    assert len(used) == expected and {use["draft"] for use in used} == {"2026-12b"}
    assert all(use["kind"] in ("story", "post", "reel") and use["name"] for use in used)
    ig_batch.build(out, library, MEDIA, START, DAYS)                          # те саме збирання ще раз
    again = [use for record in ig_library.Library(library).load().records for use in record["used"]]
    assert len(again) == expected
    assert json.loads((out / "plan.json").read_text(encoding="utf-8")) == plan     # і план той самий


def test_new_shoot_in_library_is_picked_up_by_rebuild_alone(draft):
    """Знімання оригіналів: файл покладено в теку квартири — наступне збирання бере його без правки коду."""
    out, _summary, library = draft
    (library / "kvartyra-a" / "IMG_9001.jpg").write_bytes(picture(3000, 2000, (90, 80, 70), "JPEG"))
    summary = ig_batch.build(out, library, MEDIA, START, DAYS)
    assert any("Новых файлов в библиотеке: 1" in line for line in summary)
    record = ig_library.Library(library).load().find("kvartyra-a/IMG_9001.jpg")
    assert record["source"] == "shoot" and (record["width"], record["height"]) == (3000, 2000)
    assert record["used"]                                                   # новий кадр уже стоїть у плані


def test_verify_can_say_no(draft):
    """Перевірка чернетки ловить кожну зіпсовану річ, а не лише мовчить на справній."""
    from PIL import Image
    out = draft[0]
    Image.new("RGB", (1080, 1080), (0, 0, 0)).save(out / "2026-12-12-post.jpg", "JPEG")       # не той розмір
    (out / "2026-12-15-post.txt").write_text("Зовсім інший підпис\n", encoding="utf-8")       # розійшовся з чергою
    (out / "2026-12-12-story-2.jpg").unlink()                                                  # файла нема
    (out / "2026-12-13-story-1.txt").write_text("Купуйте!\n", encoding="utf-8")                # оклик на кадрі
    (out / "2026-12-14-story-2.jpg").write_bytes((out / "2026-12-14-story-1.jpg").read_bytes())  # той самий кадр
    (out / "2026-12-17-reel-cover.jpg").unlink()
    out.chmod(0o755)
    problems = "\n".join(ig_batch.verify_draft(out, MEDIA, DAYS, probe=lambda path: ["кодек vp9, потрібен h264"]))
    for expected in ("2026-12-12-post.jpg: JPEG 1080×1080", "2026-12-15-post.jpg: підпис у черзі не збігається",
                     "2026-12-12-story-2.jpg: файла нема", "2026-12-13-story-1.txt: знак оклику",
                     "2026-12-14-story-2.jpg: той самий кадр", "2026-12-17-reel-cover.jpg: файла нема",
                     "2026-12-13-reel.mp4: кодек vp9", "права 700"):
        assert expected in problems
    assert "адреса не" in "\n".join(ig_batch.verify_draft(out, "https://other.example.com/ig-media"))
    assert "у черзі 7 днів, потрібно 14" in "\n".join(ig_batch.verify_draft(out, MEDIA, 14))


@pytest.mark.parametrize("change, word", [
    (lambda record: record.update(status="done"), "має бути wait"),
    (lambda record: record.update(ai=True), "ai має бути false"),
    (lambda record: record.update(tag="promo"), "tag="),
    (lambda record: record.update(at="2026-12-11T09:10"), "такого запису в розкладі нема"),
    (lambda record: record.update(caption="Підпис"), "історія підпису не приймає"),
])
def test_verify_checks_every_queue_record(draft, change, word):
    out = draft[0]
    queue = out / "queue-draft.jsonl"
    records = [json.loads(line) for line in queue.read_text(encoding="utf-8").splitlines()]
    change(records[0])
    queue.write_text("".join(json.dumps(record, ensure_ascii=False) + "\n" for record in records), encoding="utf-8")
    assert word in "\n".join(ig_batch.verify_draft(out, MEDIA, DAYS))


def test_verify_notices_a_record_missing_from_the_schedule_and_too_close_records(draft):
    out = draft[0]
    queue = out / "queue-draft.jsonl"
    lines = queue.read_text(encoding="utf-8").splitlines()
    queue.write_text("\n".join(lines[1:]) + "\n", encoding="utf-8")
    problems = "\n".join(ig_batch.verify_draft(out, MEDIA))
    assert "2026-12-11-story-1.jpg: за розкладом має бути" in problems and "описують різні файли" in problems


def test_build_refuses_low_contrast_and_text_over_photo(tmp_path, monkeypatch):
    pytest.importorskip("PIL")
    library = make_library(tmp_path / "library")
    monkeypatch.setattr(ig_batch, "make_reel", fake_reel)
    monkeypatch.setattr(ig_batch, "probe_reel", lambda path: [])

    def grey_shots(jobs, work, runner=None):
        from PIL import Image
        reports = fake_shots(jobs, work)
        for job in jobs:
            Image.new("RGB", (job["width"], job["height"]), (128, 128, 128)).save(job["bare"], "PNG")
        return reports

    monkeypatch.setattr(ig_batch, "shoot_cards", grey_shots)
    with pytest.raises(ig_batch.BatchError, match="контраст"):
        ig_batch.build(tmp_path / "draft", library, MEDIA, START, 2)

    def overlapping_shots(jobs, work, runner=None):
        reports = fake_shots(jobs, work)
        for report in reports:
            if "window" in report["boxes"]:
                report["boxes"]["line"]["y"] = report["boxes"]["window"]["y"] + 10
        return reports

    monkeypatch.setattr(ig_batch, "shoot_cards", overlapping_shots)
    with pytest.raises(ig_batch.BatchError, match="текст перетинає фото"):
        ig_batch.build(tmp_path / "draft", library, MEDIA, START, 2)

    def no_font_shots(jobs, work, runner=None):
        reports = fake_shots(jobs, work)
        reports[0]["fonts"]["Inter"] = False
        return reports

    monkeypatch.setattr(ig_batch, "shoot_cards", no_font_shots)
    with pytest.raises(ig_batch.BatchError, match="шрифт Inter не знайдено"):
        ig_batch.build(tmp_path / "draft", library, MEDIA, START, 2)


def test_cli_reports_missing_draft_and_library(tmp_path, capsys):
    assert ig_batch.main(["check", "--out", str(tmp_path / "nope")]) == 1
    assert "нема теки" in capsys.readouterr().err
    assert ig_batch.main(["build", "--out", str(tmp_path / "out"), "--library", str(tmp_path / "nope"),
                          "--start", "2026-12-11"]) == 1
    assert "бібліотека" in capsys.readouterr().err
