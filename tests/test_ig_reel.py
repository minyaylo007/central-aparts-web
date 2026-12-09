"""scripts/ig_reel.py — розклад часу ролика, рух кадру й перевірка готового файла. Без ffmpeg:
ffprobe підмінено, кодування не запускається."""

from __future__ import annotations

import json
import pathlib
import sys
import types

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "scripts"))
import ig_reel  # noqa: E402

GOOD = {"codec": "h264", "pix_fmt": "yuv420p", "width": 1080, "height": 1920, "fps": 30.0, "seconds": 14.1,
        "audio": ["aac"], "bytes": 3_000_000}


@pytest.mark.parametrize("shots", [5, 6, 7])
def test_timeline_fits_reels_limits(shots):
    """5–7 планів і фінальна картка вкладаються у 12–18 секунд."""
    segments = ig_reel.timeline(shots, ig_reel.fit_shot_seconds(shots))
    assert len(segments) == shots + 1 and segments[-1]["final"] and not segments[0]["final"]
    seconds = ig_reel.total_seconds(segments)
    assert ig_reel.SECONDS[0] <= seconds <= ig_reel.SECONDS[1]
    assert ig_reel.frame_count(segments) == round(seconds * 30)
    for earlier, later in zip(segments, segments[1:]):
        assert earlier["end"] - later["start"] == pytest.approx(ig_reel.FADE)      # плавний перехід, без стрибка


def test_timeline_refuses_nonsense():
    with pytest.raises(ig_reel.ReelError):
        ig_reel.timeline(0)
    with pytest.raises(ig_reel.ReelError):
        ig_reel.timeline(5, shot=1.0, fade=0.6)


def test_mix_weights_always_sum_to_one():
    segments = ig_reel.timeline(5)
    assert ig_reel.mix_at(segments, 0.0) == [(0, 1.0, 0.0)]                        # перший кадр — перший план
    last = ig_reel.mix_at(segments, ig_reel.total_seconds(segments) + 1)
    assert [(index, weight) for index, weight, _progress in last] == [(5, 1.0)]    # останній — картка з адресою
    moment = segments[1]["start"] + ig_reel.FADE / 2
    mixed = ig_reel.mix_at(segments, moment)
    assert [index for index, _weight, _progress in mixed] == [0, 1]
    assert sum(weight for _index, weight, _progress in mixed) == pytest.approx(1.0)
    assert ig_reel.ease(0) == 0 and ig_reel.ease(1) == 1 and ig_reel.ease(0.5) == pytest.approx(0.5)
    assert ig_reel.ease(-3) == 0 and ig_reel.ease(7) == 1


@pytest.mark.parametrize("motion", [
    {"type": "zoom", "focus": 0.5, "from": 1.0, "to": 1.08},
    {"type": "zoom", "focus": 1.0, "from": 1.0, "to": 1.08},
    {"type": "pan", "from": 0.0, "to": 1.0, "zoom": 1.04},
])
@pytest.mark.parametrize("source", [(1024, 683), (683, 1024), (6000, 4000)])
def test_photo_box_stays_inside_photo_and_keeps_window_ratio(motion, source):
    for progress in (0.0, 0.3, 1.0):
        left, top, right, bottom = ig_reel.photo_box(*source, 936, 1040, motion, progress)
        assert -1e-6 <= left < right <= source[0] + 1e-6 and -1e-6 <= top < bottom <= source[1] + 1e-6
        assert (right - left) / (bottom - top) == pytest.approx(936 / 1040)        # нічого не розтягується


def test_photo_box_moves_and_refuses_bad_motion():
    zoom = {"type": "zoom", "focus": 0.5, "from": 1.0, "to": 1.08}
    start, end = (ig_reel.photo_box(1024, 683, 936, 1040, zoom, progress) for progress in (0.0, 1.0))
    assert end[2] - end[0] < start[2] - start[0]                                   # наїзд: видно менше
    pan = {"type": "pan", "from": 0.0, "to": 1.0, "zoom": 1.04}
    assert ig_reel.photo_box(1024, 683, 936, 1040, pan, 1.0)[0] > ig_reel.photo_box(1024, 683, 936, 1040, pan, 0.0)[0]
    for bad in ({"type": "spin"}, {"type": "zoom", "from": 0.9, "to": 1.0}):
        with pytest.raises(ig_reel.ReelError):
            ig_reel.photo_box(1024, 683, 936, 1040, bad, 0.0)
    with pytest.raises(ig_reel.ReelError):
        ig_reel.photo_box(0, 683, 936, 1040, zoom, 0.0)


def test_site_photo_in_reel_window_is_not_upscaled_more_than_twice():
    """Фото сайту 1024×683 у вікні ролика з найбільшим наїздом — у межах дозволених 2×."""
    from ig_batch import REEL_WINDOW
    for motion in ({"type": "zoom", "focus": 0.5, "from": 1.0, "to": 1.08}, {"type": "pan", "from": 0.2, "to": 0.5, "zoom": 1.04}):
        assert ig_reel.max_upscale(1024, 683, *REEL_WINDOW, motion) <= ig_reel.MAX_UPSCALE
    assert ig_reel.max_upscale(300, 200, *REEL_WINDOW, {"type": "zoom", "from": 1.0, "to": 1.08}) > ig_reel.MAX_UPSCALE


def test_encode_command_is_h264_yuv420p_30fps_with_silent_aac():
    command = ig_reel.encode_command("ffmpeg", "out.mp4")
    text = " ".join(command)
    assert command[0] == "ffmpeg" and command[-1] == "out.mp4"
    for part in ("-s 1080x1920", "-r 30", "-c:v libx264", "-pix_fmt yuv420p", "anullsrc", "-c:a aac", "-shortest",
                 "+faststart"):
        assert part in text
    assert "http" not in text and command.count("-i") == 2                         # вхід — лише кадри зі stdin і тиша


def test_check_probe_accepts_a_good_reel():
    assert ig_reel.check_probe(GOOD) == []
    assert ig_reel.check_probe({**GOOD, "audio": []}) == []                        # без звуку — теж годиться


@pytest.mark.parametrize("change, word", [
    ({"codec": "vp9"}, "кодек"),
    ({"pix_fmt": "yuv444p"}, "формат пікселів"),
    ({"width": 1920, "height": 1080}, "розмір"),
    ({"fps": 25.0}, "кадр/с"),
    ({"seconds": 11.9}, "тривалість"),
    ({"seconds": 18.1}, "тривалість"),
    ({"audio": ["mp3"]}, "звук"),
    ({"bytes": 30 * 1024 * 1024 + 1}, "байтів"),
])
def test_check_probe_can_say_no(change, word):
    problems = ig_reel.check_probe({**GOOD, **change})
    assert len(problems) == 1 and word in problems[0]


def test_probe_reads_ffprobe_json_without_running_it():
    answer = {"streams": [{"codec_type": "audio", "codec_name": "aac"},
                          {"codec_type": "video", "codec_name": "h264", "pix_fmt": "yuv420p", "width": 1080,
                           "height": 1920, "avg_frame_rate": "30/1"}],
              "format": {"duration": "14.100000", "size": "3000000"}}
    calls = []

    def runner(command, **kwargs):
        calls.append(command)
        return types.SimpleNamespace(stdout=json.dumps(answer), returncode=0)

    assert ig_reel.probe(pathlib.Path("reel.mp4"), "ffprobe", runner) == GOOD
    assert calls[0][0] == "ffprobe" and calls[0][-1] == "reel.mp4"
    for broken in ("", "{}", json.dumps({"streams": [], "format": {}})):
        with pytest.raises(ig_reel.ReelError, match="reel.mp4"):
            ig_reel.probe(pathlib.Path("reel.mp4"), "ffprobe",
                          lambda command, **kwargs: types.SimpleNamespace(stdout=broken, returncode=1))


def test_window_mask_has_round_corners():
    pytest.importorskip("PIL")
    mask = ig_reel.window_mask(200, 120, 28)
    assert mask.size == (200, 120) and mask.mode == "L"
    assert mask.getpixel((0, 0)) < 40 and mask.getpixel((100, 60)) == 255
