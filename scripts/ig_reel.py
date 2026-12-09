#!/usr/bin/env python3
"""Ролик Reels зі справжніх фото: повільний наїзд або панорама, мʼякі переходи, кодування ffmpeg.

ЧОМУ ЦЕ ІСНУЄ. Відеозйомки ще нема, а стрічці потрібне відео. Чесний ролик із фото — це монтаж:
кожне фото стоїть у вікні фірмової картки, повільно рухається і перетікає в наступне. Нічого не
домальовується й не генерується: кадри рахує Pillow (кадрування й масштабування справжнього фото),
ffmpeg лише стискає їх у MP4. Тому позначка «створено ШІ» такому ролику не потрібна.

Модуль не знає про сайт, чергу й Instagram. Його кличе scripts/ig_batch.py:

    montage = Montage(shots, end_card, window)     # shots: [{"photo", "card", "motion"}]
    montage.render(out, ffmpeg)                    # MP4 1080×1920, h264, yuv420p, 30 кадр/с, тиха AAC
    check_probe(probe(out, ffprobe))               # розмір, тривалість, кодек — порожній список, якщо все гаразд

    photo    шлях до справжнього фото              card   PNG 1080×1920: картка з текстом і порожнім вікном
    motion   {"type": "zoom", "focus": 0.3, "from": 1.0, "to": 1.08}
             {"type": "pan", "from": 0.1, "to": 0.9, "zoom": 1.0}       focus — як у кадруванні, 0…1
    window   (ліворуч, згори, ширина, висота, радіус) — куди в картці стає фото

Розклад часу (timeline): кожен план триває SHOT_SECONDS, сусідні перекриваються на FADE секунд,
останнім іде фінальна картка з адресою сайту. Чисті функції (timeline, mix_at, photo_box,
max_upscale, encode_command, check_probe) перевіряються тестами без ffmpeg.
"""

from __future__ import annotations

import json
import pathlib
import subprocess

SIZE = (1080, 1920)
FPS = 30
SECONDS = (12.0, 18.0)          # межі тривалості ролика
MAX_BYTES = 30 * 1024 * 1024
SHOT_SECONDS = 2.8
END_SECONDS = 2.6
FADE = 0.5
SHOTS = (5, 7)                  # скільки планів із фото в ролику
MAX_UPSCALE = 2.0               # більше не розтягуємо: мильний кадр гірший за менший
SUPERSAMPLE = 4                 # згладжування заокруглених кутів вікна


class ReelError(Exception):
    """Ролик не можна зібрати або він не пройшов перевірку."""


# ---------------------------------------------------------------- розклад часу (чисті функції)

def timeline(shots: int, shot: float = SHOT_SECONDS, end: float = END_SECONDS, fade: float = FADE) -> list[dict]:
    """shots планів із фото і фінальна картка. Сусідні відрізки перекриваються на fade секунд."""
    if shots < 1:
        raise ReelError("у ролику має бути хоча б один план")
    if fade < 0 or fade * 2 >= min(shot, end):
        raise ReelError("перехід довший за половину плану")
    segments, start = [], 0.0
    for index in range(shots + 1):
        length = shot if index < shots else end
        segments.append({"index": index, "start": round(start, 6), "end": round(start + length, 6),
                         "final": index == shots})
        start += length - fade
    return segments


def total_seconds(segments: list[dict]) -> float:
    return segments[-1]["end"]


def frame_count(segments: list[dict], fps: int = FPS) -> int:
    return round(total_seconds(segments) * fps)


def fit_shot_seconds(shots: int, end: float = END_SECONDS, fade: float = FADE, limit: float = SECONDS[1] - 0.5) -> float:
    """Тривалість одного плану: звична SHOT_SECONDS, а коли планів багато — коротша, щоб ролик уклався в limit."""
    return round(min(SHOT_SECONDS, (limit - end + fade * shots) / shots), 3)


def ease(value: float) -> float:
    """Плавний початок і кінець руху (smoothstep)."""
    value = min(1.0, max(0.0, value))
    return value * value * (3 - 2 * value)


def mix_at(segments: list[dict], moment: float) -> list[tuple[int, float, float]]:
    """Що видно в момент moment: [(номер відрізка, вага, пройдена частка відрізка)].
    Поза переходом — один відрізок із вагою 1; у переході — два, ваги в сумі дають 1."""
    visible = [segment for segment in segments if segment["start"] <= moment < segment["end"]]
    if not visible:
        visible = [segments[-1]] if moment >= segments[-1]["end"] else [segments[0]]

    def progress(segment):
        return min(1.0, max(0.0, (moment - segment["start"]) / (segment["end"] - segment["start"])))

    if len(visible) == 1:
        return [(visible[0]["index"], 1.0, progress(visible[0]))]
    older, newer = visible[0], visible[1]
    weight = ease((moment - newer["start"]) / (older["end"] - newer["start"]))
    return [(older["index"], 1.0 - weight, progress(older)), (newer["index"], weight, progress(newer))]


def photo_box(src_w: int, src_h: int, win_w: int, win_h: int, motion: dict, progress: float) -> tuple[float, float, float, float]:
    """Яку частину фото видно у вікні в цей момент. Пропорція — як у вікна; нічого не розтягується."""
    if min(src_w, src_h, win_w, win_h) <= 0:
        raise ReelError("розміри мають бути додатні")
    kind = motion.get("type")
    if kind == "zoom":
        zoom = motion["from"] + (motion["to"] - motion["from"]) * progress
        focus = motion.get("focus", 0.5)
    elif kind == "pan":
        zoom = motion.get("zoom", 1.0)
        focus = motion["from"] + (motion["to"] - motion["from"]) * ease(progress)
    else:
        raise ReelError(f"рух {kind!r}: потрібен zoom або pan")
    if zoom < 1.0:
        raise ReelError("масштаб менший за 1 показав би край фото")
    if src_w * win_h >= src_h * win_w:                 # фото ширше за вікно: вільна вісь — горизонталь
        base_w, base_h = src_h * win_w / win_h, float(src_h)
    else:
        base_w, base_h = float(src_w), src_w * win_h / win_w
    width, height = base_w / zoom, base_h / zoom
    focus = min(1.0, max(0.0, focus))
    if src_w * win_h >= src_h * win_w:
        left = (src_w - base_w) * focus + (base_w - width) * focus
        top = (src_h - height) / 2
    else:
        left = (src_w - width) / 2
        top = (src_h - base_h) * focus + (base_h - height) * focus
    return left, top, left + width, top + height


def max_upscale(src_w: int, src_h: int, win_w: int, win_h: int, motion: dict) -> float:
    """Найбільше розтягування фото за час плану (на початку чи в кінці руху)."""
    worst = 0.0
    for progress in (0.0, 1.0):
        left, _top, right, _bottom = photo_box(src_w, src_h, win_w, win_h, motion, progress)
        worst = max(worst, win_w / (right - left))
    return worst


def encode_command(ffmpeg: str, out: pathlib.Path | str, size=SIZE, fps: int = FPS) -> list[str]:
    """ffmpeg читає сирі кадри RGB зі stdin і пише MP4: h264, yuv420p, тиха доріжка AAC."""
    return [ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
            "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{size[0]}x{size[1]}", "-r", str(fps), "-i", "-",
            "-f", "lavfi", "-i", "anullsrc=channel_layout=stereo:sample_rate=44100",
            "-shortest", "-c:v", "libx264", "-preset", "medium", "-crf", "18", "-profile:v", "high",
            "-pix_fmt", "yuv420p", "-r", str(fps), "-c:a", "aac", "-b:a", "96k",
            "-movflags", "+faststart", str(out)]


# ---------------------------------------------------------------- перевірка готового файла

def probe(path: pathlib.Path, ffprobe: str, runner=subprocess.run) -> dict:
    """ffprobe → {"codec", "pix_fmt", "width", "height", "fps", "seconds", "audio", "bytes"}."""
    result = runner([ffprobe, "-v", "error", "-show_entries",
                     "stream=codec_type,codec_name,pix_fmt,width,height,avg_frame_rate:format=duration,size",
                     "-of", "json", str(path)], capture_output=True, text=True, timeout=60, check=False)
    try:
        info = json.loads(result.stdout)
        video = next(stream for stream in info["streams"] if stream.get("codec_type") == "video")
        audio = [stream.get("codec_name") for stream in info["streams"] if stream.get("codec_type") == "audio"]
        rate, _, base = str(video.get("avg_frame_rate") or "0/1").partition("/")
        return {"codec": video.get("codec_name"), "pix_fmt": video.get("pix_fmt"),
                "width": int(video["width"]), "height": int(video["height"]),
                "fps": float(rate) / float(base or 1), "seconds": float(info["format"]["duration"]),
                "audio": audio, "bytes": int(info["format"]["size"])}
    except (ValueError, KeyError, StopIteration, ZeroDivisionError, TypeError):
        raise ReelError(f"{pathlib.Path(path).name}: ffprobe не прочитав ролик") from None


def check_probe(info: dict, size=SIZE, fps: int = FPS, seconds=SECONDS, max_bytes: int = MAX_BYTES) -> list[str]:
    """Чи годиться ролик для Reels за нашими межами. Порожній список — годиться."""
    problems = []
    if info["codec"] != "h264":
        problems.append(f"кодек {info['codec']}, потрібен h264")
    if info["pix_fmt"] != "yuv420p":
        problems.append(f"формат пікселів {info['pix_fmt']}, потрібен yuv420p")
    if (info["width"], info["height"]) != tuple(size):
        problems.append(f"розмір {info['width']}×{info['height']}, потрібен {size[0]}×{size[1]}")
    if abs(info["fps"] - fps) > 0.01:
        problems.append(f"{info['fps']:.2f} кадр/с, потрібно {fps}")
    if not seconds[0] <= info["seconds"] <= seconds[1]:
        problems.append(f"тривалість {info['seconds']:.1f} с, потрібно {seconds[0]:g}–{seconds[1]:g}")
    if any(codec != "aac" for codec in info["audio"]):
        problems.append(f"звук {', '.join(map(str, info['audio']))}: потрібна тиха доріжка AAC або жодної")
    if info["bytes"] > max_bytes:
        problems.append(f"{info['bytes']} байтів > {max_bytes}")
    return problems


# ---------------------------------------------------------------- кадри (Pillow) і кодування

def window_mask(width: int, height: int, radius: int):
    """Маска вікна із заокругленими кутами (згладжена)."""
    try:
        from PIL import Image, ImageDraw
    except ImportError:
        raise ReelError("потрібен Pillow (pip install -r requirements-dev.txt)") from None
    big = Image.new("L", (width * SUPERSAMPLE, height * SUPERSAMPLE), 0)
    ImageDraw.Draw(big).rounded_rectangle((0, 0, big.width - 1, big.height - 1), radius * SUPERSAMPLE, fill=255)
    return big.resize((width, height), Image.Resampling.LANCZOS)


class Montage:
    """Ролик як функція часу: frame(t) — готовий кадр у момент t."""

    def __init__(self, shots: list[dict], end_card: pathlib.Path, window: tuple[int, int, int, int, int],
                 shot: float = SHOT_SECONDS, end: float = END_SECONDS, fade: float = FADE):
        try:
            from PIL import Image
        except ImportError:
            raise ReelError("потрібен Pillow (pip install -r requirements-dev.txt)") from None
        if not SHOTS[0] <= len(shots) <= SHOTS[1]:
            raise ReelError(f"планів {len(shots)}, потрібно {SHOTS[0]}–{SHOTS[1]}")
        self._image = Image
        self.window = window
        self.segments = timeline(len(shots), shot, end, fade)
        left, top, width, height, radius = window
        self.shots = []
        for shot_spec in shots:
            with Image.open(shot_spec["photo"]) as photo:
                photo = photo.convert("RGB")
                photo.load()
            factor = max_upscale(photo.width, photo.height, width, height, shot_spec["motion"])
            if factor > MAX_UPSCALE:
                raise ReelError(f"{pathlib.Path(shot_spec['photo']).name}: розтягування {factor:.2f} > {MAX_UPSCALE:g}")
            self.shots.append({"photo": photo, "card": self._card(shot_spec["card"]), "motion": shot_spec["motion"]})
        self.end_card = self._card(end_card)
        self.mask = window_mask(width, height, radius)

    def _card(self, path):
        with self._image.open(path) as card:
            card = card.convert("RGB")
            card.load()
        if card.size != SIZE:
            raise ReelError(f"{pathlib.Path(path).name}: картка {card.size[0]}×{card.size[1]}, потрібна {SIZE[0]}×{SIZE[1]}")
        return card

    @property
    def seconds(self) -> float:
        return total_seconds(self.segments)

    def _segment(self, index: int, progress: float):
        if index >= len(self.shots):
            return self.end_card
        shot = self.shots[index]
        left, top, width, height, _radius = self.window
        box = photo_box(shot["photo"].width, shot["photo"].height, width, height, shot["motion"], progress)
        view = shot["photo"].resize((width, height), self._image.Resampling.LANCZOS, box=box)
        frame = shot["card"].copy()
        frame.paste(view, (left, top), self.mask)
        return frame

    def frame(self, moment: float):
        parts = mix_at(self.segments, moment)
        frame = self._segment(parts[0][0], parts[0][2])
        if len(parts) == 2:
            frame = self._image.blend(frame, self._segment(parts[1][0], parts[1][2]), parts[1][1])
        return frame

    def render(self, out: pathlib.Path, ffmpeg: str, popen=subprocess.Popen) -> int:
        """Усі кадри → ffmpeg. Вертає число кадрів."""
        frames = frame_count(self.segments)
        process = popen(encode_command(ffmpeg, out), stdin=subprocess.PIPE, stderr=subprocess.PIPE)
        try:
            for number in range(frames):
                process.stdin.write(self.frame(number / FPS).tobytes())
            process.stdin.close()
        except BrokenPipeError:
            pass
        errors = process.stderr.read() if process.stderr else b""
        if process.wait() != 0:
            raise ReelError(f"ffmpeg не зібрав ролик: {errors.decode('utf-8', 'replace').strip()[-400:]}")
        return frames
