import asyncio
import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from PIL import Image

import music_engine
import audio_engine
import scene_motion
import studio_quality
from video_engine import VideoEngine


FFMPEG = shutil.which("ffmpeg")
FFPROBE = shutil.which("ffprobe")


@unittest.skipUnless(FFMPEG and FFPROBE, "FFmpeg/ffprobe are required")
class MediaEngineTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.work = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def test_prepare_image_keeps_exact_vertical_canvas(self):
        source = self.work / "manga_page.png"
        Image.new("RGB", (1200, 800), (220, 220, 220)).save(source)
        engine = VideoEngine(self.work, width=360, height=640, fps=8, zoom=0.04)
        prepared = engine.prepare_image(source, 0)
        with Image.open(prepared) as result:
            self.assertEqual(result.size, (360, 640))

    def test_image_command_has_bounded_cpu_and_vertical_output(self):
        source = self.work / "page.png"
        Image.new("RGB", (500, 800), (30, 60, 90)).save(source)
        engine = VideoEngine(self.work, width=360, height=640, fps=8, zoom=0.04)
        command = engine.image_command(source, 0, 1.0, self.work / "clip.mp4")
        joined = " ".join(command)
        self.assertIn("360x640", joined)
        self.assertTrue(command[command.index("-vf") + 1].startswith("zoompan="))
        video_filter = command[command.index("-vf") + 1]
        self.assertIn("z='1+0.0400*on/", video_filter)
        self.assertIn("x='iw/2-(iw/zoom/2)'", video_filter)
        self.assertIn("y='ih/2-(ih/zoom/2)'", video_filter)
        self.assertNotIn("random", video_filter.lower())
        self.assertIn("threads=1", joined)
        self.assertIn("-frames:v", command)

    def test_narration_quality_flags_appearance_labels(self):
        self.assertEqual(
            studio_quality.find_appearance_labels("Le garçon aux cheveux noirs attaque."),
            ["le garcon aux cheveux noirs"],
        )
        self.assertEqual(
            studio_quality.find_appearance_labels("Boruto attaque son adversaire."),
            [],
        )

    def test_scene_motion_uses_story_cues_without_randomness(self):
        self.assertEqual(scene_motion.choose_motion("Un long silence s'installe."), "hold")
        self.assertEqual(scene_motion.choose_motion("Le héros découvre une nouvelle salle."), "pull_out")
        self.assertEqual(scene_motion.choose_motion("Il attaque son adversaire."), "push_in")
        hold = scene_motion.zoom_expression("hold", 0.04, 90)
        pull = scene_motion.zoom_expression("pull_out", 0.04, 90)
        push = scene_motion.zoom_expression("push_in", 0.04, 90)
        self.assertEqual(hold, "'1.0080'")
        self.assertIn("1.0400-0.0400", pull)
        self.assertIn("1+0.0400", push)
        self.assertNotIn("random", hold + pull + push)

    def test_image_command_accepts_scene_motion_hint(self):
        source = self.work / "page_hint.png"
        Image.new("RGB", (500, 800), (30, 60, 90)).save(source)
        engine = VideoEngine(self.work, width=360, height=640, fps=8, zoom=0.04)
        command = engine.image_command(
            source, 0, 1.0, self.work / "hold.mp4",
            motion_hint="Un silence s'installe pendant que le personnage observe."
        )
        video_filter = command[command.index("-vf") + 1]
        self.assertIn("z='1.0080'", video_filter)
        self.assertIn("x='iw/2-(iw/zoom/2)'", video_filter)
        self.assertNotIn("random", video_filter.lower())

    def test_music_engine_creates_a_valid_audio_file(self):
        output = self.work / "music.wav"
        mood, command = music_engine.build_music_command(
            "Un combat décisif commence", 2.0, output
        )
        self.assertEqual(mood, "action")
        self.assertNotIn("aevalsrc", " ".join(command))
        result = subprocess.run(command, capture_output=True, timeout=60)
        self.assertEqual(result.returncode, 0, result.stderr.decode(errors="replace")[-1500:])
        self.assertTrue(output.is_file())
        self.assertGreater(output.stat().st_size, 1000)

    def test_voice_and_music_audio_graphs_render(self):
        for output_name, sidechain in (("mixed_sidechain.wav", True), ("mixed_fallback.wav", False)):
            output = self.work / output_name
            graph = audio_engine.build_audio_filter(1.5, sidechain=sidechain)
            command = [
                FFMPEG, "-y", "-hide_banner", "-loglevel", "error",
                "-f", "lavfi", "-i", "color=c=black:s=16x16:r=1:d=1.5",
                "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=24000:duration=1.5",
                "-f", "lavfi", "-i", "sine=frequency=220:sample_rate=22050:duration=1.5",
                "-filter_complex", graph, "-map", "[a]", "-t", "1.5",
                "-c:a", "pcm_s16le", str(output),
            ]
            result = subprocess.run(command, capture_output=True, timeout=30)
            self.assertEqual(result.returncode, 0, result.stderr.decode(errors="replace")[-2000:])
            self.assertTrue(output.is_file())
            self.assertGreater(output.stat().st_size, 1000)

    def test_ffmpeg_renders_a_short_vertical_clip(self):
        source = self.work / "page.png"
        output = self.work / "clip.mp4"
        Image.new("RGB", (500, 800), (100, 80, 60)).save(source)
        engine = VideoEngine(self.work, width=360, height=640, fps=8, zoom=0.04)
        asyncio.run(engine.run(engine.image_command(source, 0, 1.0, output), "test"))
        probe = subprocess.run(
            [FFPROBE, "-v", "error", "-select_streams", "v:0",
             "-show_entries", "stream=width,height", "-of", "json", str(output)],
            capture_output=True, text=True, timeout=20
        )
        self.assertEqual(probe.returncode, 0, probe.stderr)
        stream = json.loads(probe.stdout)["streams"][0]
        self.assertEqual((stream["width"], stream["height"]), (360, 640))
        self.assertGreater(output.stat().st_size, 1000)


class BotWiringTests(unittest.TestCase):
    def test_core_commands_and_media_handlers_are_registered(self):
        source = (Path(__file__).resolve().parents[1] / "bot.py").read_text(encoding="utf-8")
        for expected in (
            'CommandHandler("manga", manga_command)',
            'CommandHandler("continue", continue_command)',
            'CommandHandler("series", series_list_command)',
            'CommandHandler("video", video_command)',
            'MessageHandler(filters.PHOTO, receive_photo)',
            'MessageHandler(filters.VIDEO, receive_video)',
            'MessageHandler(filters.AUDIO | filters.VOICE, receive_audio)',
            'CallbackQueryHandler(on_video_choice',
        ):
            with self.subTest(expected=expected):
                self.assertIn(expected, source)

    def test_daily_limit_and_female_default_are_configured(self):
        source = (Path(__file__).resolve().parents[1] / "bot.py").read_text(encoding="utf-8")
        self.assertIn('DAILY_VIDEO_LIMIT = max(1, int(os.getenv("DAILY_VIDEO_LIMIT", "2")))', source)
        self.assertIn("fps=30, zoom=0.025", source)
        self.assertIn("motion_hint=narration_segments[i]", source)
        self.assertIn('"voice": "female"', source)
        self.assertIn('s["voice"] = "female"', source)
        self.assertIn('GEMINI_TTS_ENABLED', source)
        self.assertIn('ENABLE_GEMINI_TTS', source)
        self.assertIn('studio_quality.find_appearance_labels', source)
        self.assertIn('gTTS français (genre non garanti)', source)
        self.assertIn('voix française disponible, genre féminin non garanti', source)
        self.assertIn('le garçon aux cheveux noirs', source)
        self.assertIn('INTERDIT', source)
        self.assertIn("record_video_creation(uid)", source)
        self.assertIn("audio_engine.build_audio_filter(voice_seconds, sidechain=True)", source)
        self.assertIn("PHOTO_ANALYSIS_TASKS[uid] = context.application.create_task(", source)
        self.assertIn('"analysis_version": 0', source)



class AdminQuotaWiringTests(unittest.TestCase):
    def test_admin_test_bypass_is_explicit_and_one_render_only(self):
        source = (Path(__file__).resolve().parents[1] / "bot.py").read_text(encoding="utf-8")
        self.assertIn('ADMIN_USER_IDS = {value.strip() for value in os.getenv("ADMIN_USER_IDS", "").split(",") if value.strip().isdigit()}', source)
        self.assertIn("def is_admin(uid):", source)
        self.assertIn("def has_admin_test_bypass(uid, context):", source)
        self.assertIn('CommandHandler("testvideo", admin_test_video)', source)
        self.assertIn('CommandHandler("id", show_telegram_id)', source)
        self.assertIn("if not admin_test_render:", source)

    def test_public_quota_remains_two_by_default(self):
        source = (Path(__file__).resolve().parents[1] / "bot.py").read_text(encoding="utf-8")
        self.assertIn('DAILY_VIDEO_LIMIT = max(1, int(os.getenv("DAILY_VIDEO_LIMIT", "2")))', source)
        self.assertIn("def daily_limit_reached(uid, context):", source)
if __name__ == "__main__":
    unittest.main()
