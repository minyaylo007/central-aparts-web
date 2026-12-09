"""scripts/ig_library.py — бібліотека вихідних фото: опис, нові файли, що показано. Лише тимчасова тека."""

from __future__ import annotations

import datetime
import json
import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "scripts"))
import ig_library  # noqa: E402

TODAY = datetime.date(2026, 12, 9)


def put(root: pathlib.Path, file: str, size=(1024, 683), colour=(60, 50, 40)) -> None:
    from PIL import Image
    path = root / file
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", size, colour).save(path)


@pytest.fixture
def library(tmp_path):
    pytest.importorskip("PIL")
    put(tmp_path, "kvartyra-a/IMG_0247_1024_683.webp")
    put(tmp_path, "kvartyra-a/IMG_0262-Enhanced-NR_1024_683.webp", colour=(90, 50, 40))
    put(tmp_path, "kvartyra-b/IMG_0408_1024_683.webp", colour=(60, 90, 40))
    (tmp_path / "kvartyra-b" / "walk.mp4").write_bytes(b"video")
    (tmp_path / "kvartyra-b" / "readme.txt").write_text("не фото", encoding="utf-8")
    lib = ig_library.Library(tmp_path).load()
    lib.save_apartments({"kvartyra-a": {"name": "Квартира A"}, "kvartyra-b": {"name": "Квартира B"}})
    return lib


def test_names():
    assert ig_library.slug("Квартира A") == "kvartyra-a"
    assert ig_library.slug("***") == "apartment"
    assert ig_library.base_key("kvartyra-a/IMG_0262-Enhanced-NR-2_6000_4000.webp") == "img_0262"
    assert ig_library.base_key("IMG_0247_1024_683.webp") == ig_library.base_key("IMG_0247.jpg") == "img_0247"


def test_scan_describes_every_new_file_once(library):
    added = library.scan(TODAY)
    assert added == ["kvartyra-a/IMG_0247_1024_683.webp", "kvartyra-a/IMG_0262-Enhanced-NR_1024_683.webp",
                     "kvartyra-b/IMG_0408_1024_683.webp", "kvartyra-b/walk.mp4"]
    record = library.find("kvartyra-a/IMG_0247_1024_683.webp")
    path = library.root / record["file"]
    assert record["apartment"] == "kvartyra-a" and (record["width"], record["height"]) == (1024, 683)
    assert record["sha256"] == ig_library.sha256(path) and record["bytes"] == path.stat().st_size
    assert record["added"] == "2026-12-09" and record["used"] == [] and record["quality"] == "good"
    assert record["views"] == [ig_library.DEFAULT_VIEW]
    assert library.find("kvartyra-b/walk.mp4")["media"] == "video"
    assert library.scan(TODAY) == []                                   # удруге нового нема
    library.save()
    manifest = library.root / ig_library.MANIFEST
    assert manifest.stat().st_mode & 0o777 == 0o600
    lines = [json.loads(line) for line in manifest.read_text(encoding="utf-8").splitlines()]
    assert [line["file"] for line in lines] == added
    assert ig_library.Library(library.root).load().records == library.records


def test_photos_gives_only_good_known_photos(library):
    library.scan(TODAY)
    assert library.apply_notes({"img_0262": {"quality": "weak", "what": "Чайник крупним планом"},
                                "img_9999": {"quality": "good"}}) == ["img_9999"]
    files = [record["file"] for record in library.photos()]
    assert files == ["kvartyra-a/IMG_0247_1024_683.webp", "kvartyra-b/IMG_0408_1024_683.webp"]   # слабке й відео — ні
    library.save_apartments({"kvartyra-a": {"name": "Квартира A"}})
    assert [record["apartment"] for record in library.photos()] == ["kvartyra-a"]    # тека без фактів із сайту — ні
    with pytest.raises(ig_library.LibraryError, match="quality"):
        library.apply_notes({"img_0247": {"quality": "чудове"}})


def test_notes_set_views_and_do_not_duplicate_usage(library):
    library.scan(TODAY)
    use = {"date": "2026-12-09", "kind": "post", "name": "", "draft": "2026-12"}
    note = {"img_0408": {"what": "Стіл біля вікна", "views": [{"id": "table", "focus": 0.3, "subject": "table"}],
                         "used": [use]}}
    library.apply_notes(note)
    library.apply_notes(note)
    record = library.find("kvartyra-b/IMG_0408_1024_683.webp")
    assert record["used"] == [use] and record["what"] == "Стіл біля вікна"
    assert record["views"] == [{"id": "table", "focus": 0.3, "subject": "table", "amenity": "", "what": ""}]


def test_full_size_original_replaces_the_site_copy_and_inherits_its_notes(library):
    """Знімання оригіналів: більший файл того самого кадру бере опис, види й історію меншого."""
    library.scan(TODAY)
    library.apply_notes({"img_0247": {"what": "Спальня", "views": [{"id": "bed", "focus": 1.0, "subject": "bed"}],
                                      "used": [{"date": "2026-12-12", "kind": "post", "name": "x", "draft": "d"}]}})
    put(library.root, "kvartyra-a/IMG_0247.jpg", size=(3000, 2000))
    put(library.root, "kvartyra-a/IMG_0262-Enhanced-NR_512_341.webp", size=(512, 341))
    assert library.scan(TODAY) == ["kvartyra-a/IMG_0247.jpg", "kvartyra-a/IMG_0262-Enhanced-NR_512_341.webp"]
    fresh, old = library.find("kvartyra-a/IMG_0247.jpg"), library.find("kvartyra-a/IMG_0247_1024_683.webp")
    assert old["replaced_by"] == fresh["file"] and fresh["source"] == "shoot"
    assert fresh["what"] == "Спальня" and fresh["views"][0]["subject"] == "bed" and len(fresh["used"]) == 1
    assert library.find("kvartyra-a/IMG_0262-Enhanced-NR_512_341.webp")["replaced_by"].endswith("_1024_683.webp")
    files = [record["file"] for record in library.photos()]
    assert "kvartyra-a/IMG_0247.jpg" in files and "kvartyra-a/IMG_0247_1024_683.webp" not in files
    assert not any(file.endswith("_512_341.webp") for file in files)


def test_mark_used_replaces_the_same_draft_and_keeps_others(library):
    library.scan(TODAY)
    file = "kvartyra-a/IMG_0247_1024_683.webp"
    library.mark_used("2026-12", [{"file": file, "date": "2026-12-10", "kind": "post", "name": "old.jpg"}])
    uses = [{"file": file, "date": "2026-12-15", "kind": "story", "name": "b.jpg"},
            {"file": file, "date": "2026-12-12", "kind": "post", "name": "a.jpg"}]
    library.mark_used("2026-12b", uses)
    library.mark_used("2026-12b", uses)
    assert [(use["date"], use["draft"]) for use in library.find(file)["used"]] == [
        ("2026-12-10", "2026-12"), ("2026-12-12", "2026-12b"), ("2026-12-15", "2026-12b")]
    with pytest.raises(ig_library.LibraryError, match="нема"):
        library.mark_used("2026-12b", [{"file": "kvartyra-a/nope.jpg", "date": "2026-12-12", "kind": "post", "name": "a"}])


def test_broken_files_are_reported_not_swallowed(tmp_path):
    with pytest.raises(ig_library.LibraryError, match="нема теки"):
        ig_library.Library(tmp_path / "nope").load()
    (tmp_path / ig_library.MANIFEST).write_text('{"file": "a/b.jpg"}\n[1]\n', encoding="utf-8")
    with pytest.raises(ig_library.LibraryError, match="рядок 2"):
        ig_library.Library(tmp_path).load()
    (tmp_path / ig_library.MANIFEST).write_text("", encoding="utf-8")
    (tmp_path / "kvartyra-a").mkdir()
    (tmp_path / "kvartyra-a" / "broken.jpg").write_bytes(b"not an image")
    with pytest.raises(ig_library.LibraryError, match="broken.jpg"):
        ig_library.Library(tmp_path).load().scan(TODAY)
