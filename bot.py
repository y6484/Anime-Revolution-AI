import asyncio
import os
import shutil
import tempfile
from pathlib import Path

import edge_tts
from gtts import gTTS
from telegram import Update
from telegram.ext import Application, CommandHandler, ContextTypes, MessageHandler, filters

TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
VOICE = "fr-FR-HenriNeural"

async def generate_voice(text, audio_path):
    """Use Google TTS first, Edge TTS second, then an offline French voice."""
    errors = []

    try:
        await asyncio.to_thread(
            lambda: gTTS(text=text, lang="fr", slow=False, timeout=(15, 45)).save(str(audio_path))
        )
        if audio_path.exists() and audio_path.stat().st_size > 0:
            return
        errors.append("Google TTS n'a produit aucun fichier audio.")
    except Exception as exc:
        errors.append(f"Google TTS: {str(exc)[:180]}")

    try:
        await edge_tts.Communicate(text, VOICE).save(str(audio_path))
        if audio_path.exists() and audio_path.stat().st_size > 0:
            return
        errors.append("Edge TTS n'a produit aucun fichier audio.")
    except Exception as exc:
        errors.append(f"Edge TTS: {str(exc)[:180]}")

    # Final offline fallback: eSpeak NG (installed in the Docker image).
    wav_path = audio_path.with_suffix(".wav")
    try:
        proc = await asyncio.create_subprocess_exec(
            "espeak-ng", "-v", "fr", "-s", "150", "-w", str(wav_path), text,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.PIPE,
        )
        _, err = await proc.communicate()
        if proc.returncode != 0 or not wav_path.exists() or wav_path.stat().st_size == 0:
            raise RuntimeError(err.decode(errors="ignore")[-300:])
        proc = await asyncio.create_subprocess_exec(
            "ffmpeg", "-y", "-i", str(wav_path), "-codec:a", "libmp3lame",
            "-q:a", "4", str(audio_path),
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.PIPE,
        )
        _, err = await proc.communicate()
        if proc.returncode != 0 or not audio_path.exists() or audio_path.stat().st_size == 0:
            raise RuntimeError(err.decode(errors="ignore")[-300:])
        return
    except Exception as exc:
        errors.append(f"Voix hors ligne: {str(exc)[:180]}")
        raise RuntimeError("Impossible de créer la narration. " + " | ".join(errors)) from exc
    finally:
        try:
            wav_path.unlink(missing_ok=True)
        except OSError:
            pass
SESSIONS = {}

HELP = (
    "🎬 Bienvenue sur Anime Révolution AI !\n\n"
    "1. Envoie jusqu'à 8 images.\n"
    "2. Envoie /texte puis ta narration française originale.\n"
    "3. Envoie /creer pour fabriquer le MP4 vertical.\n\n"
    "Commandes : /texte, /creer, /reset, /aide"
)

def session_for(user_id):
    return SESSIONS.setdefault(user_id, {"images": [], "script": ""})

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(HELP)

async def reset(update: Update, context: ContextTypes.DEFAULT_TYPE):
    SESSIONS.pop(update.effective_user.id, None)
    context.user_data["awaiting_script"] = False
    await update.message.reply_text("Session réinitialisée. Envoie de nouvelles images.")

async def set_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = " ".join(context.args).strip()
    if text:
        session_for(update.effective_user.id)["script"] = text
        await update.message.reply_text("Narration enregistrée. Envoie /creer quand tes images sont prêtes.")
    else:
        context.user_data["awaiting_script"] = True
        await update.message.reply_text("Envoie maintenant ta narration originale en français dans un seul message.")

async def receive_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if context.user_data.get("awaiting_script"):
        session_for(update.effective_user.id)["script"] = update.message.text.strip()
        context.user_data["awaiting_script"] = False
        await update.message.reply_text("Narration enregistrée ! Envoie /creer pour générer la vidéo.")

async def receive_photo(update: Update, context: ContextTypes.DEFAULT_TYPE):
    session = session_for(update.effective_user.id)
    if len(session["images"]) >= 8:
        await update.message.reply_text("Maximum 8 images pour cette première version. Envoie /creer.")
        return
    photo = update.message.photo[-1]
    remote = await context.bot.get_file(photo.file_id)
    folder = Path(tempfile.gettempdir()) / f"anime_revo_{update.effective_user.id}"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"image_{len(session['images']) + 1:02d}.jpg"
    await remote.download_to_drive(path)
    session["images"].append(str(path))
    await update.message.reply_text(f"Image {len(session['images'])}/8 reçue.")

async def create_video(update: Update, context: ContextTypes.DEFAULT_TYPE):
    session = session_for(update.effective_user.id)
    if not session["images"]:
        await update.message.reply_text("Envoie d'abord au moins une image.")
        return
    if not session["script"]:
        await update.message.reply_text("Il manque la narration. Envoie /texte puis ton texte.")
        return

    await update.message.reply_text("⏳ Je prépare la voix et le montage. Cela peut prendre quelques minutes.")
    work = Path(tempfile.mkdtemp(prefix="anime_revo_"))
    try:
        audio = work / "voice.mp3"
        output = work / "anime_revolution.mp4"
        await generate_voice(session["script"], audio)

        clips = []
        for index, source in enumerate(session["images"]):
            clip = work / f"clip_{index:02d}.mp4"
            cmd = [
                "ffmpeg", "-y", "-loop", "1", "-i", source, "-t", "4",
                "-vf", "scale=1080:1920:force_original_aspect_ratio=increase,"
                "crop=1080:1920,zoompan=z='min(zoom+0.0008,1.08)':"
                "d=100:s=1080x1920:fps=25,format=yuv420p",
                "-an", "-c:v", "libx264", "-preset", "ultrafast", str(clip)
            ]
            proc = await asyncio.create_subprocess_exec(*cmd, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE)
            _, err = await proc.communicate()
            if proc.returncode:
                raise RuntimeError(err.decode(errors="ignore")[-900:])
            clips.append(clip)

        concat = work / "clips.txt"
        concat.write_text("".join(f"file '{p.as_posix()}'\n" for p in clips))
        joined = work / "joined.mp4"
        cmd = ["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(concat), "-c", "copy", str(joined)]
        proc = await asyncio.create_subprocess_exec(*cmd, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE)
        _, err = await proc.communicate()
        if proc.returncode:
            raise RuntimeError(err.decode(errors="ignore")[-900:])

        final = ["ffmpeg", "-y", "-i", str(joined), "-i", str(audio), "-c:v", "copy",
                 "-c:a", "aac", "-shortest", "-movflags", "+faststart", str(output)]
        proc = await asyncio.create_subprocess_exec(*final, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE)
        _, err = await proc.communicate()
        if proc.returncode:
            raise RuntimeError(err.decode(errors="ignore")[-900:])

        with output.open("rb") as video:
            await update.message.reply_video(video=video, caption="🎬 Anime Révolution — première version")
    except Exception as exc:
        await update.message.reply_text(f"Le montage a échoué : {str(exc)[:600]}")
    finally:
        shutil.rmtree(work, ignore_errors=True)

def main():
    if not TOKEN:
        raise RuntimeError("La variable TELEGRAM_BOT_TOKEN est absente.")
    app = Application.builder().token(TOKEN).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("aide", start))
    app.add_handler(CommandHandler("reset", reset))
    app.add_handler(CommandHandler("texte", set_text))
    app.add_handler(CommandHandler("creer", create_video))
    app.add_handler(MessageHandler(filters.PHOTO, receive_photo))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, receive_text))
    app.run_polling()

if __name__ == "__main__":
    main()
