"""Low-memory video assembly helpers for Anime Revolution AI.

This module keeps FFmpeg as the codec engine while preparing oversized
manga pages with Pillow before FFmpeg decodes them.
"""
import asyncio
from pathlib import Path

from PIL import Image


class VideoEngine:
    def __init__(self, work_dir, width=720, height=1280, fps=24, zoom=0.12):
        self.work_dir = Path(work_dir)
        self.width = int(width)
        self.height = int(height)
        self.fps = int(fps)
        self.zoom = float(zoom)
        # Give zoompan extra source pixels so its centered crop can move
        # smoothly instead of rounding against an input exactly the output size.
        self.motion_width = max(900, round(self.width * 1.25))
        self.motion_height = max(1600, round(self.height * 1.25))

    def prepare_image(self, source, index):
        """Create a small RGB JPEG to cap FFmpeg's input memory use."""
        source = Path(source)
        prepared = self.work_dir / f"prepared_{index:03d}.jpg"
        try:
            with Image.open(source) as image:
                # Downsample before RGB conversion to reduce peak RAM on large pages.
                image.thumbnail((self.motion_width, self.motion_height), Image.Resampling.BILINEAR)
                image = image.convert("RGB")
                image.save(prepared, "JPEG", quality=84, optimize=False)
            return prepared
        except Exception:
            # Keep compatibility with unusual formats Pillow cannot decode.
            return source

    def image_command(self, source, index, seconds, output):
        source = self.prepare_image(source, index)
        frames = max(2, round(float(seconds) * self.fps))
        progress = f"min(on/{frames - 1},1)"
        eased = f"(({progress})*({progress})*(3-2*({progress})))"
        zoom_expr = f"1+{self.zoom}*{eased}"
        x_expr = "iw/2-(iw/zoom/2)"
        y_expr = "ih/2-(ih/zoom/2)"
        vf = (
            f"scale={self.motion_width}:{self.motion_height}:"
            "force_original_aspect_ratio=increase:flags=bilinear,"
            f"crop={self.motion_width}:{self.motion_height},setsar=1,"
            f"zoompan=z='{zoom_expr}':x='{x_expr}':y='{y_expr}':"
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
            detail = stderr.decode(errors="ignore")[-900:].strip()
            reason = (
                " — processus tué (SIGKILL), limite mémoire/ressources probable"
                if code == -9 else ""
            )
            raise RuntimeError(
                f"FFmpeg {label} — code {code}{reason}: "
                + (detail or "aucun détail FFmpeg")
            )
        return True
