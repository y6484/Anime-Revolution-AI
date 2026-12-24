"""Local motion-comic renderer for Anime Révolution AI.

This is a free, offline fallback: it turns a French story prompt into a short
illustrated 2D motion-comic using Pillow and FFmpeg. It does NOT generate
photorealistic or true 3D character animation.
"""
import math
import re
import shutil
import subprocess
import textwrap
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

WIDTH, HEIGHT, FPS = 360, 640, 15
SCENE_SECONDS = 3.75
BG_TOP = (24, 34, 66)
BG_BOTTOM = (82, 62, 112)
CHAR_COLORS = [(244, 177, 91), (116, 190, 214), (188, 145, 207)]


def _font(size, bold=False):
    candidates = (
        ["/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
         "/usr/share/fonts/truetype/liberation2/LiberationSans-Bold.ttf"]
        if bold else
        ["/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
         "/usr/share/fonts/truetype/liberation2/LiberationSans-Regular.ttf"]
    )
    for candidate in candidates:
        if Path(candidate).is_file():
            return ImageFont.truetype(candidate, size)
    return ImageFont.load_default()


def _story_beats(prompt):
    clean = re.sub(r"\s+", " ", prompt).strip()
    pieces = [p.strip(" .!?;,:—-") for p in re.split(r"(?<=[.!?])\s+|\s*;\s*", clean) if p.strip()]
    if len(pieces) >= 4:
        return pieces[:4]
    words = clean.split()
    if not words:
        return ["Une nouvelle aventure commence."]
    chunks = []
    for i in range(4):
        a = round(i * len(words) / 4)
        b = round((i + 1) * len(words) / 4)
        chunks.append(" ".join(words[a:b]) or words[min(i, len(words)-1)])
    return chunks


def _gradient():
    image = Image.new("RGB", (WIDTH, HEIGHT))
    pixels = image.load()
    for y in range(HEIGHT):
        t = y / max(1, HEIGHT - 1)
        color = tuple(round(BG_TOP[c] * (1-t) + BG_BOTTOM[c] * t) for c in range(3))
        for x in range(WIDTH):
            pixels[x, y] = color
    return image


def _wrap(draw, text, font, max_width):
    words, lines, current = text.split(), [], ""
    for word in words:
        candidate = (current + " " + word).strip()
        if draw.textbbox((0, 0), candidate, font=font)[2] <= max_width:
            current = candidate
        else:
            if current:
                lines.append(current)
            current = word
    if current:
        lines.append(current)
    return lines[:4]


def _draw_character(draw, x, y, color, scale=1.0, facing=1):
    head = int(25 * scale)
    body_w, body_h = int(42 * scale), int(70 * scale)
    draw.ellipse((x-head, y-head*2, x+head, y), fill=(245, 205, 165), outline=(30, 28, 48), width=2)
    # Hair and eyes make the simple avatar readable at phone size.
    draw.pieslice((x-head, y-head*2-3, x+head, y+head//2), 180, 360, fill=(42, 32, 39))
    eye_x = x + (8 * facing * scale)
    draw.ellipse((int(eye_x-3), int(y-head), int(eye_x+3), int(y-head+6)), fill=(25, 25, 35))
    draw.rounded_rectangle((x-body_w//2, y+3, x+body_w//2, y+body_h), radius=12, fill=color, outline=(25, 25, 45), width=2)
    draw.line((x-body_w//3, y+body_h, x-body_w//2, y+body_h+35), fill=(25, 25, 45), width=7)
    draw.line((x+body_w//3, y+body_h, x+body_w//2, y+body_h+35), fill=(25, 25, 45), width=7)


def _render_scene(path, index, caption, prompt):
    image = _gradient()
    draw = ImageDraw.Draw(image)
    title_font, body_font = _font(19, True), _font(15)
    small_font = _font(12, True)

    # A lightweight classroom-like set; the story text remains the main cue.
    draw.rectangle((18, 105, 342, 360), fill=(42, 52, 83), outline=(147, 155, 194), width=3)
    draw.rectangle((35, 125, 325, 285), fill=(68, 100, 125), outline=(190, 194, 212), width=3)
    draw.line((180, 125, 180, 285), fill=(190, 194, 212), width=3)
    draw.line((35, 205, 325, 205), fill=(190, 194, 212), width=3)
    draw.rectangle((0, 420, WIDTH, HEIGHT), fill=(37, 31, 57))
    draw.polygon([(0, 420), (WIDTH, 420), (WIDTH, 460), (0, 460)], fill=(72, 57, 79))

    # Desk silhouettes.
    for dx in (45, 180, 300):
        draw.rounded_rectangle((dx-34, 390, dx+34, 410), radius=5, fill=(125, 83, 64))
        draw.line((dx-24, 410, dx-30, 465), fill=(34, 28, 43), width=5)
        draw.line((dx+24, 410, dx+30, 465), fill=(34, 28, 43), width=5)

    positions = [95, 180, 265] if index != 1 else [180, 265]
    for j, x in enumerate(positions):
        _draw_character(draw, x + (index % 2) * (j - 1) * 4, 350, CHAR_COLORS[(j + index) % len(CHAR_COLORS)], 0.82 if j else 0.9, 1 if j % 2 == 0 else -1)

    # New student spotlight in the opening beat.
    if index == 0:
        draw.ellipse((125, 250, 235, 365), outline=(255, 219, 130), width=4)
    elif index == 3:
        draw.ellipse((130, 260, 230, 370), outline=(141, 220, 195), width=4)

    draw.rounded_rectangle((14, 18, 346, 88), radius=14, fill=(14, 18, 38), outline=(255, 255, 255), width=1)
    draw.text((28, 31), f"SCÈNE {index + 1}/4", font=small_font, fill=(255, 215, 140))
    draw.text((28, 52), "ANIME RÉVOLUTION", font=title_font, fill=(255, 255, 255))

    draw.rounded_rectangle((14, 485, 346, 620), radius=16, fill=(12, 15, 32), outline=(154, 153, 190), width=2)
    lines = _wrap(draw, caption, body_font, 292)
    y = 505
    for line in lines:
        draw.text((30, y), line, font=body_font, fill=(255, 255, 255))
        y += 25
    draw.text((30, 595), "HISTOIRE ILLUSTRÉE • FORMAT VERTICAL", font=small_font, fill=(190, 196, 220))
    image.save(path, "PNG", optimize=True)


def generate_video(story_prompt: str, output_path: Path) -> Path:
    """Render a 15-second 2D motion-comic locally, one scene at a time."""
    prompt = (story_prompt or "").strip()
    if not prompt:
        raise ValueError("Le scénario est vide.")
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise RuntimeError("FFmpeg est absent du serveur. Installe-le puis redémarre le bot.")

    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    work = output_path.parent / (output_path.stem + "_frames")
    work.mkdir(parents=True, exist_ok=True)
    beats = _story_beats(prompt)
    concat_file = work / "segments.txt"
    segments = []

    # Render each scene in a separate FFmpeg process to keep peak RAM very low.
    frames_per_scene = round(SCENE_SECONDS * FPS)
    for index, beat in enumerate(beats):
        still = work / f"scene_{index+1:02d}.png"
        segment = work / f"segment_{index+1:02d}.mp4"
        _render_scene(still, index, beat, prompt)
        zoom_filter = (
            f"scale={WIDTH}:{HEIGHT}:force_original_aspect_ratio=increase,"
            f"crop={WIDTH}:{HEIGHT},"
            f"zoompan=z='min(zoom+0.0009,1.05)':"
            f"x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':"
            f"d={frames_per_scene}:s={WIDTH}x{HEIGHT}:fps={FPS},"
            "setsar=1,format=yuv420p"
        )
        command = [
            ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
            "-threads", "1", "-loop", "1", "-framerate", str(FPS),
            "-i", str(still), "-vf", zoom_filter,
            "-frames:v", str(frames_per_scene),
            "-an", "-c:v", "libx264", "-preset", "ultrafast",
            "-threads:v", "1", "-crf", "30", "-pix_fmt", "yuv420p",
            "-movflags", "+faststart", str(segment)
        ]
        try:
            result = subprocess.run(
                command, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                timeout=150, check=False
            )
        except subprocess.TimeoutExpired as exc:
            raise RuntimeError(f"Le rendu de la scène {index+1} a dépassé 150 secondes.") from exc
        if result.returncode != 0 or not segment.is_file() or segment.stat().st_size < 1000:
            detail = result.stderr.decode("utf-8", errors="replace")[-700:]
            raise RuntimeError(
                f"FFmpeg a échoué sur la scène {index+1} : "
                + (detail or f"code {result.returncode}")
            )
        segments.append(segment)

    # The segments share identical codec settings, so concat demuxer can join them without re-encoding.
    with concat_file.open("w", encoding="utf-8") as handle:
        for segment in segments:
            safe_path = str(segment.resolve()).replace("'", "'\\''")
            handle.write(f"file '{safe_path}'\\n")

    concat_command = [
        ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
        "-threads", "1", "-f", "concat", "-safe", "0",
        "-i", str(concat_file), "-c", "copy",
        "-movflags", "+faststart", str(output_path)
    ]
    try:
        result = subprocess.run(
            concat_command, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            timeout=90, check=False
        )
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError("L'assemblage final a dépassé 90 secondes.") from exc
    if result.returncode != 0:
        detail = result.stderr.decode("utf-8", errors="replace")[-700:]
        raise RuntimeError("FFmpeg n'a pas assemblé les scènes : " + (detail or f"code {result.returncode}"))
    if not output_path.is_file() or output_path.stat().st_size < 20_000:
        raise RuntimeError("Le rendu local n'a pas produit un MP4 valide.")
    return output_path
