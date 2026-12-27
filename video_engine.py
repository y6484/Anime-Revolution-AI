"""Low-memory video assembly helpers for Anime Revolution AI.

This module keeps FFmpeg as the codec engine while preparing oversized
manga pages with Pillow before FFmpeg decodes them.
"""
import asyncio
from pathlib import Path

from PIL import Image, ImageEnhance, ImageFilter, ImageOps


class VideoEngine:
    def __init__(self, work_dir, width=720, height=1280, fps=24, zoom=0.06):
        self.work_dir = Path(work_dir)
        self.width = int(width)
        self.height = int(height)
        self.fps = int(fps)
        self.zoom = float(zoom)
        # Keep a modest oversampled source and render the motion above the
        # delivery resolution before downscaling. This softens crop-coordinate
        # rounding without creating oversized intermediate video files.
        self.motion_width = max(1080, round(self.width * 1.5))
        self.motion_height = max(1920, round(self.height * 1.5))
        self.motion_output_width = max(self.width, round(self.width * 1.5))
        self.motion_output_height = max(self.height, round(self.height * 1.5))

    def prepare_image(self, source, index):
        """Prepare a full-panel 9:16 still with a blurred fill, avoiding crop loss and jitter."""
        source = Path(source)
        prepared = self.work_dir / f"prepared_{index:03d}.jpg"
        try:
            with Image.open(source) as original:
                image = ImageOps.exif_transpose(original).convert("RGB")
                image.thumbnail((self.motion_width, self.motion_height), Image.Resampling.LANCZOS)
                target_ratio = self.width / self.height
                source_ratio = image.width / image.height
                ratio = source_ratio / target_ratio

                if min(ratio, 1 / ratio) >= 0.65:
                    # Image déjà proche du vertical : plein écran, recadrage centré modéré.
                    scale = max(self.width / image.width, self.height / image.height)
                    resized = image.resize(
                        (max(self.width, round(image.width * scale)),
                         max(self.height, round(image.height * scale))),
                        Image.Resampling.LANCZOS
                    )
                    left = (resized.width - self.width) // 2
                    top = (resized.height - self.height) // 2
                    canvas = resized.crop((left, top, left + self.width, top + self.height))
                else:
                    # Page large : garder toute la case au premier plan sur un fond flou.
                    scale = max(self.width / image.width, self.height / image.height)
                    background = image.resize(
                        (max(self.width, round(image.width * scale)),
                         max(self.height, round(image.height * scale))),
                        Image.Resampling.LANCZOS
                    )
                    left = (background.width - self.width) // 2
                    top = (background.height - self.height) // 2
                    canvas = background.crop((left, top, left + self.width, top + self.height))
                    canvas = canvas.filter(ImageFilter.GaussianBlur(24))
                    canvas = ImageEnhance.Brightness(canvas).enhance(0.58)
                    contain = min(self.width * 0.96 / image.width, self.height * 0.92 / image.height)
                    foreground = image.resize(
                        (max(1, round(image.width * contain)), max(1, round(image.height * contain))),
                        Image.Resampling.LANCZOS
                    )
                    canvas.paste(
                        foreground,
                        ((self.width - foreground.width) // 2,
                         (self.height - foreground.height) // 2)
                    )

                canvas = ImageOps.autocontrast(canvas, cutoff=0.5)
                canvas = ImageEnhance.Brightness(canvas).enhance(1.015)
                canvas = ImageEnhance.Contrast(canvas).enhance(1.035)
                canvas = ImageEnhance.Color(canvas).enhance(1.08)
                canvas = ImageEnhance.Sharpness(canvas).enhance(1.08)
                canvas.save(prepared, "JPEG", quality=88, optimize=False)
            return prepared
        except Exception as exc:
            raise ValueError(f"préparation de l'image impossible ({type(exc).__name__})") from exc

    async def validate_video(self, source):
        """Reject incomplete or unreadable video containers before starting the montage."""
        source = Path(source)
        process = await asyncio.create_subprocess_exec(
            "ffprobe", "-v", "error", "-select_streams", "v:0",
            "-show_entries", "stream=codec_type,width,height",
            "-show_entries", "format=duration", "-of", "json", str(source),
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        )
        stdout, stderr = await process.communicate()
        if process.returncode:
            detail = stderr.decode(errors="ignore").strip()
            raise ValueError(detail[-500:] or "conteneur vidéo illisible")
        try:
            info = __import__("json").loads(stdout.decode("utf-8", errors="replace"))
            streams = info.get("streams") or []
            duration = float((info.get("format") or {}).get("duration") or 0)
        except (ValueError, TypeError):
            raise ValueError("métadonnées vidéo invalides")
        if not streams or duration <= 0:
            raise ValueError("aucune piste vidéo exploitable ou durée nulle")
        return True

    def validate_image(self, source):
        """Check that an image is complete and decodable by Pillow."""
        source = Path(source)
        try:
            with Image.open(source) as image:
                image.verify()
            with Image.open(source) as image:
                image.load()
            return True
        except Exception as exc:
            raise ValueError(f"image illisible ({type(exc).__name__})") from exc

    def image_command(self, source, index, seconds, output):
        """Render a centered, smooth zoom for each manga panel without moving crop jitter."""
        source = self.prepare_image(source, index)
        frames = max(2, round(float(seconds) * self.fps))
        zoom_amount = max(0.0, min(self.zoom, 0.20))
        # Slightly oversize the still first so zoompan has room to crop while
        # keeping the delivered frame at the exact 9:16 output dimensions.
        scaled_width = round(self.width * (1.0 + zoom_amount))
        scaled_height = round(self.height * (1.0 + zoom_amount))
        vf = (
            f"scale={scaled_width}:{scaled_height}:flags=lanczos,"
            f"zoompan=z='1+{zoom_amount:.4f}*on/{max(1, frames - 1)}':"
            "x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':"
            f"d=1:s={self.width}x{self.height}:fps={self.fps},"
            "setsar=1,format=yuv420p"
        )
        return [
            "ffmpeg", "-y", "-threads", "1", "-filter_threads", "1",
            "-loop", "1", "-framerate", str(self.fps), "-i", str(source),
            "-vf", vf, "-frames:v", str(frames), "-an", "-r", str(self.fps),
            "-c:v", "libx264", "-preset", "ultrafast", "-tune", "stillimage",
            "-threads:v", "1", "-x264-params", "threads=1:lookahead-threads=0:sync-lookahead=0:bframes=0:ref=1:rc-lookahead=0",
            "-crf", "30", "-pix_fmt", "yuv420p", str(output),
        ]

    def video_command(self, source, seconds, output):
        vf = (
            f"scale={self.width}:{self.height}:"
            "force_original_aspect_ratio=increase:flags=fast_bilinear,"
            f"crop={self.width}:{self.height},setsar=1,format=yuv420p"
        )
        return [
            "ffmpeg", "-y", "-threads", "1", "-filter_threads", "1",
            "-i", str(source), "-t", str(float(seconds)), "-vf", vf,
            "-an", "-r", str(self.fps), "-c:v", "libx264",
            "-preset", "ultrafast", "-threads:v", "1",
            "-x264-params", "threads=1:lookahead-threads=0:sync-lookahead=0:bframes=0:ref=1:rc-lookahead=0",
            "-crf", "30", "-pix_fmt", "yuv420p", str(output),
        ]

    async def run(self, command, label):
        process = await asyncio.create_subprocess_exec(
            *command,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.PIPE,
        )
        _, stderr = await process.communicate()
        if process.returncode:
            code = process.returncode
            # FFmpeg place parfois l'erreur utile après sa bannière de configuration.
            detail = stderr.decode(errors="ignore")[-1800:].strip()
            reason = (
                " — processus tué (SIGKILL), limite mémoire/ressources probable"
                if code == -9 else ""
            )
            raise RuntimeError(
                f"FFmpeg {label} — code {code}{reason}: "
                + (detail or "aucun détail FFmpeg")
            )
        return True


    async def validate_output(self, source, expected_duration=None):
        """Quality gate for the final MP4: readable container, vertical dimensions, audio and video."""
        source = Path(source)
        if not source.is_file() or source.stat().st_size < 16_384:
            raise ValueError("export MP4 absent ou trop petit pour être valide")
        process = await asyncio.create_subprocess_exec(
            "ffprobe", "-v", "error", "-show_streams", "-show_format",
            "-of", "json", str(source),
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        )
        stdout, stderr = await process.communicate()
        if process.returncode:
            detail = stderr.decode(errors="ignore").strip()
            raise ValueError("MP4 final illisible : " + (detail[-500:] or "ffprobe a échoué"))
        try:
            info = __import__("json").loads(stdout.decode("utf-8", errors="replace"))
            streams = info.get("streams") or []
            fmt = info.get("format") or {}
            video = next((item for item in streams if item.get("codec_type") == "video"), None)
            audio = next((item for item in streams if item.get("codec_type") == "audio"), None)
            seconds = float(fmt.get("duration") or 0)
        except (ValueError, TypeError, StopIteration):
            raise ValueError("métadonnées du MP4 final invalides")
        if video is None or audio is None or seconds <= 0:
            raise ValueError("export incomplet : piste vidéo, piste audio ou durée manquante")
        width, height = int(video.get("width") or 0), int(video.get("height") or 0)
        if width != self.width or height != self.height:
            raise ValueError(
                f"format export incorrect : {width}x{height}, attendu {self.width}x{self.height}"
            )
        if expected_duration and abs(seconds - float(expected_duration)) > max(3.0, expected_duration * 0.08):
            raise ValueError(
                f"durée export incohérente : {seconds:.1f}s pour {expected_duration:.1f}s attendues"
            )
        return {
            "width": width, "height": height, "duration": seconds,
            "video_codec": video.get("codec_name", "inconnu"),
            "audio_codec": audio.get("codec_name", "inconnu"),
            "size_bytes": source.stat().st_size,
        }
