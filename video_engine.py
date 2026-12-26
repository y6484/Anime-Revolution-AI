"""Low-memory video assembly helpers for Anime Revolution AI.

This module keeps FFmpeg as the codec engine while preparing oversized
manga pages with Pillow before FFmpeg decodes them.
"""
import asyncio
from pathlib import Path

from PIL import Image, ImageEnhance, ImageOps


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
        """Create a small RGB JPEG to cap FFmpeg's input memory use."""
        source = Path(source)
        prepared = self.work_dir / f"prepared_{index:03d}.jpg"
        try:
            with Image.open(source) as image:
                # Réduire l'image avant les corrections pour limiter la mémoire.
                image.thumbnail((self.motion_width, self.motion_height), Image.Resampling.LANCZOS)
                image = ImageOps.exif_transpose(image).convert("RGB")
                # Améliorations automatiques douces pour préserver les traits du dessin.
                image = ImageOps.autocontrast(image, cutoff=0.8)
                image = ImageEnhance.Brightness(image).enhance(1.025)
                image = ImageEnhance.Contrast(image).enhance(1.045)
                image = ImageEnhance.Color(image).enhance(1.035)
                image = ImageEnhance.Sharpness(image).enhance(1.08)
                image.save(prepared, "JPEG", quality=88, optimize=False)
            return prepared
        except Exception:
            # Keep compatibility with unusual formats Pillow cannot decode.
            return source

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
        """Render a manga page with a slow, centered Cloud-style zoompan."""
        source = self.prepare_image(source, index)
        frames = max(2, round(float(seconds) * self.fps))
        # Prepare a modest 1.5x canvas, not Cloud's 4320x7680 intermediate:
        # this keeps memory use suitable for a small 2 GB hosting plan.
        base_w = max(self.width, round(self.width * 1.5))
        base_h = max(self.height, round(self.height * 1.5))
        zoom_expr = f"1+{self.zoom:.4f}*min(on/{max(1, frames - 1)},1)"
        vf = (
            f"scale={base_w}:{base_h}:"
            "force_original_aspect_ratio=increase:flags=lanczos,"
            f"crop={base_w}:{base_h},"
            f"zoompan=z='{zoom_expr}':"
            "x='iw/2-(iw/zoom/2)':"
            "y='ih/2-(ih/zoom/2)':"
            f"d={frames}:s={self.width}x{self.height}:fps={self.fps},"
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
