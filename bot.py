import asyncio
import base64
import json
import os
import re
import shutil
import subprocess
import tempfile
import urllib.error
import urllib.request
from pathlib import Path

import edge_tts
from gtts import gTTS
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, ReplyKeyboardMarkup, Update
from telegram.ext import (
    Application, CallbackQueryHandler, CommandHandler, ContextTypes,
    MessageHandler, filters,
)

TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
VOICE = os.getenv("TTS_VOICE", "fr-FR-HenriNeural")
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY")
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-2.5-flash")
MAX_IMAGES = 8
MAX_SCRIPT_CHARS = 12000
MAX_MUSIC_BYTES = 15 * 1024 * 1024
SESSIONS = {}

HELP = (
    "🎬 Bienvenue sur Anime Révolution AI — Version 2 !\n\n"
    "1. Envoie jusqu'à 8 images.\n"
    "2. Envoie /texte puis ta narration française, ou /ia pour une proposition par IA.\n"
    "3. Facultatif : envoie un fichier audio comme musique de fond.\n"
    "4. Appuie sur Créer la vidéo ou utilise /creer.\n\n"
    "Commandes : /texte, /ia, /musique, /creer, /reset, /aide"
)

def main_keyboard():
    # Clavier Telegram permanent : les boutons restent visibles sous la zone de saisie.
    return ReplyKeyboardMarkup(
        [
            ["🤖 ANALYSE IA", "✍️ NARRATION"],
            ["🎵 MUSIQUE", "🎬 CRÉER VIDÉO"],
            ["📸 MES IMAGES", "♻️ RÉINITIALISER"],
            ["❓ AIDE"],
        ],
        resize_keyboard=True,
        is_persistent=True,
        input_field_placeholder="Choisis une action…",
    )

def session_for(user_id):
    return SESSIONS.setdefault(user_id, {"images": [], "script": "", "music": None})

def run_process(*args):
    return subprocess.run(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True)

async def generate_voice(text, audio_path):
    errors = []
    try:
        await asyncio.to_thread(
            lambda: gTTS(text=text, lang="fr", slow=False).save(str(audio_path))
        )
        if audio_path.exists() and audio_path.stat().st_size:
            return
        errors.append("Google TTS n'a produit aucun fichier.")
    except Exception as exc:
        errors.append(f"Google TTS: {str(exc)[:160]}")
    try:
        await edge_tts.Communicate(text, VOICE).save(str(audio_path))
        if audio_path.exists() and audio_path.stat().st_size:
            return
        errors.append("Edge TTS n'a produit aucun fichier.")
    except Exception as exc:
        errors.append(f"Edge TTS: {str(exc)[:160]}")
    wav_path = audio_path.with_suffix(".wav")
    try:
        proc = await asyncio.create_subprocess_exec(
            "espeak-ng", "-v", "fr", "-s", "150", "-w", str(wav_path), text,
            stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE,
        )
        _, err = await proc.communicate()
        if proc.returncode or not wav_path.exists() or not wav_path.stat().st_size:
            raise RuntimeError(err.decode(errors="ignore")[-250:])
        proc = await asyncio.create_subprocess_exec(
            "ffmpeg", "-y", "-i", str(wav_path), "-codec:a", "libmp3lame",
            "-q:a", "4", str(audio_path),
            stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE,
        )
        _, err = await proc.communicate()
        if proc.returncode or not audio_path.exists() or not audio_path.stat().st_size:
            raise RuntimeError(err.decode(errors="ignore")[-250:])
    except Exception as exc:
        errors.append(f"Voix hors ligne: {str(exc)[:160]}")
        raise RuntimeError("Impossible de créer la narration. " + " | ".join(errors)) from exc
    finally:
        wav_path.unlink(missing_ok=True)

def media_duration(path):
    result = run_process(
        "ffprobe", "-v", "error", "-show_entries", "format=duration",
        "-of", "default=noprint_wrappers=1:nokey=1", str(path),
    )
    return max(1.0, float(result.stdout.decode().strip()))

def split_caption_text(text, max_chars=76):
    words = text.split()
    lines, current = [], ""
    for word in words:
        candidate = f"{current} {word}".strip()
        if len(candidate) > max_chars and current:
            lines.append(current)
            current = word
        else:
            current = candidate
    if current:
        lines.append(current)
    return lines or [text]

def make_srt(text, duration, path):
    chunks = split_caption_text(text)
    weights = [max(1, len(chunk.split())) for chunk in chunks]
    total = sum(weights)
    cursor = 0.0
    entries = []
    for index, (chunk, weight) in enumerate(zip(chunks, weights), 1):
        start = cursor
        cursor += duration * weight / total
        end = min(duration, cursor)
        def stamp(value):
            millis = int(value * 1000)
            hours, millis = divmod(millis, 3600000)
            minutes, millis = divmod(millis, 60000)
            seconds, millis = divmod(millis, 1000)
            return f"{hours:02d}:{minutes:02d}:{seconds:02d},{millis:03d}"
        entries.append(f"{index}\n{stamp(start)} --> {stamp(end)}\n{chunk}\n")
    path.write_text("\n".join(entries), encoding="utf-8")

async def ask_gemini_for_script(image_paths):
    if not GEMINI_API_KEY:
        raise RuntimeError(
            "La fonction IA nécessite la variable GEMINI_API_KEY dans les variables "
            "d'environnement de ton hébergeur. Le bot continue de fonctionner sans elle."
        )
    parts = [{
        "text": (
            "Tu aides à créer une vidéo de commentaire anime en français. "
            "Observe uniquement les images fournies, ne prétends pas connaître les "
            "événements non visibles. Rédige une narration originale de 120 à 180 mots, "
            "dynamique et claire, sans reproduire de dialogue ou de texte protégé. "
            "Si le personnage ou la scène est incertain, indique-le prudemment. "
            "Réponds uniquement avec la narration."
        )
    }]
    for image_path in image_paths[:MAX_IMAGES]:
        data = base64.b64encode(Path(image_path).read_bytes()).decode("ascii")
        parts.append({
            "inline_data": {"mime_type": "image/jpeg", "data": data}
        })
    payload = json.dumps({"contents": [{"parts": parts}]}, ensure_ascii=False).encode("utf-8")
    url = (
        f"https://generativelanguage.googleapis.com/v1beta/models/"
        f"{GEMINI_MODEL}:generateContent?key={GEMINI_API_KEY}"
    )
    request = urllib.request.Request(
        url, data=payload, headers={"Content-Type": "application/json"}, method="POST"
    )
    def send():
        with urllib.request.urlopen(request, timeout=90) as response:
            return json.loads(response.read().decode("utf-8"))
    try:
        result = await asyncio.to_thread(send)
        return result["candidates"][0]["content"]["parts"][0]["text"].strip()
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="ignore")[:300]
        raise RuntimeError(f"Erreur du service IA ({exc.code}) : {detail}") from exc
    except Exception as exc:
        raise RuntimeError(f"Analyse IA impossible : {str(exc)[:250]}") from exc

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.effective_message.reply_text(HELP, reply_markup=main_keyboard())

async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await start(update, context)

async def ask_for_script(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data["awaiting_script"] = True
    await update.effective_message.reply_text(
        "✍️ Envoie maintenant ta narration originale en français dans un seul message.",
        reply_markup=main_keyboard(),
    )

async def ask_for_music(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.effective_message.reply_text(
        "🎵 Envoie un fichier audio (MP3, M4A, WAV ou OGG) comme musique de fond. "
        "Utilise uniquement un son que tu as le droit d'utiliser.",
        reply_markup=main_keyboard(),
    )

async def show_images(update: Update, context: ContextTypes.DEFAULT_TYPE):
    images = session_for(update.effective_user.id)["images"]
    await update.effective_message.reply_text(
        f"📸 Tu as envoyé {len(images)}/{MAX_IMAGES} images.",
        reply_markup=main_keyboard(),
    )

async def reset_session(update: Update, context: ContextTypes.DEFAULT_TYPE, answer=True):
    user_id = update.effective_user.id
    SESSIONS.pop(user_id, None)
    context.user_data["awaiting_script"] = False
    folder = Path(tempfile.gettempdir()) / f"anime_revo_{user_id}"
    shutil.rmtree(folder, ignore_errors=True)
    if answer and update.effective_message:
        await update.effective_message.reply_text(
            "Session réinitialisée. Envoie de nouvelles images !", reply_markup=main_keyboard()
        )

async def reset(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await reset_session(update, context)

async def set_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = " ".join(context.args).strip()
    if text:
        if len(text) > MAX_SCRIPT_CHARS:
            await update.message.reply_text("Narration trop longue : limite de 12 000 caractères.")
            return
        session_for(update.effective_user.id)["script"] = text
        context.user_data["awaiting_script"] = False
        await update.message.reply_text("✅ Narration enregistrée. Appuie sur Créer la vidéo.")
    else:
        context.user_data["awaiting_script"] = True
        await update.message.reply_text("Envoie ta narration originale en français dans un seul message.")

async def receive_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = update.message.text.strip()

    # Si le bot attend une narration, le message est traité comme du texte libre.
    if context.user_data.get("awaiting_script"):
        if len(text) > MAX_SCRIPT_CHARS:
            await update.message.reply_text("Narration trop longue : limite de 12 000 caractères.")
            return
        session_for(update.effective_user.id)["script"] = text
        context.user_data["awaiting_script"] = False
        await update.message.reply_text("✅ Narration enregistrée !", reply_markup=main_keyboard())
        return

    # Les boutons du clavier permanent sont reçus comme des messages texte.
    actions = {
        "🤖 ANALYSE IA": ai_script,
        "✍️ NARRATION": ask_for_script,
        "🎵 MUSIQUE": ask_for_music,
        "🎬 CRÉER VIDÉO": create_video,
        "📸 MES IMAGES": show_images,
        "♻️ RÉINITIALISER": reset,
        "❓ AIDE": help_command,
    }
    action = actions.get(text)
    if action:
        await action(update, context)

async def receive_photo(update: Update, context: ContextTypes.DEFAULT_TYPE):
    session = session_for(update.effective_user.id)
    if len(session["images"]) >= MAX_IMAGES:
        await update.message.reply_text(f"Maximum {MAX_IMAGES} images. Appuie sur Créer la vidéo.")
        return
    photo = update.message.photo[-1]
    remote = await context.bot.get_file(photo.file_id)
    folder = Path(tempfile.gettempdir()) / f"anime_revo_{update.effective_user.id}"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"image_{len(session['images']) + 1:02d}.jpg"
    await remote.download_to_drive(path)
    session["images"].append(str(path))
    await update.message.reply_text(
        f"🖼️ Image {len(session['images'])}/{MAX_IMAGES} reçue.", reply_markup=main_keyboard()
    )

async def receive_music(update: Update, context: ContextTypes.DEFAULT_TYPE):
    audio = update.message.audio or update.message.voice
    if not audio:
        return
    if audio.file_size and audio.file_size > MAX_MUSIC_BYTES:
        await update.message.reply_text("Fichier trop volumineux. Limite : 15 Mo.")
        return
    remote = await context.bot.get_file(audio.file_id)
    folder = Path(tempfile.gettempdir()) / f"anime_revo_{update.effective_user.id}"
    folder.mkdir(parents=True, exist_ok=True)
    suffix = Path(audio.file_name or "background.mp3").suffix.lower()
    if suffix not in {".mp3", ".m4a", ".ogg", ".wav", ".aac", ".mp4"}:
        suffix = ".audio"
    path = folder / f"background{suffix}"
    await remote.download_to_drive(path)
    session_for(update.effective_user.id)["music"] = str(path)
    await update.message.reply_text(
        "🎵 Musique de fond enregistrée. Elle sera mixée doucement avec la narration.",
        reply_markup=main_keyboard()
    )

async def ai_script(update: Update, context: ContextTypes.DEFAULT_TYPE):
    session = session_for(update.effective_user.id)
    if not session["images"]:
        await update.effective_message.reply_text("Envoie d'abord au moins une image.")
        return
    status = await update.effective_message.reply_text("🤖 Analyse des images en cours…")
    try:
        script = await ask_gemini_for_script(session["images"])
        session["script"] = script[:MAX_SCRIPT_CHARS]
        context.user_data["awaiting_script"] = False
        await status.edit_text(
            "✅ Proposition de narration créée ! Vérifie-la, puis envoie /creer.\n\n" + session["script"][:3500],
            reply_markup=main_keyboard()
        )
    except Exception as exc:
        await status.edit_text(str(exc))

async def create_video(update: Update, context: ContextTypes.DEFAULT_TYPE):
    session = session_for(update.effective_user.id)
    message = update.effective_message
    if not session["images"]:
        await message.reply_text("Envoie d'abord au moins une image.")
        return
    if not session["script"]:
        await message.reply_text("Il manque la narration. Envoie /texte ou utilise le bouton de narration.")
        return
    status = await message.reply_text("⏳ Préparation de la voix, des sous-titres et du montage…")
    work = Path(tempfile.mkdtemp(prefix="anime_revo_"))
    try:
        audio = work / "voice.mp3"
        output = work / "anime_revolution.mp4"
        await generate_voice(session["script"], audio)
        voice_duration = media_duration(audio)
        total_duration = max(voice_duration, len(session["images"]) * 2.5)
        per_image = total_duration / len(session["images"])
        clips = []
        for index, source in enumerate(session["images"]):
            clip = work / f"clip_{index:02d}.mp4"
            frames = max(25, int(per_image * 25))
            cmd = [
                "ffmpeg", "-y", "-loop", "1", "-i", source, "-t", f"{per_image:.3f}",
                "-vf",
                "scale=1080:1920:force_original_aspect_ratio=increase,"
                "crop=1080:1920,zoompan=z='min(zoom+0.0007,1.08)':"
                f"d={frames}:s=1080x1920:fps=25,format=yuv420p",
                "-an", "-c:v", "libx264", "-preset", "ultrafast",
                "-pix_fmt", "yuv420p", str(clip)
            ]
            proc = await asyncio.create_subprocess_exec(
                *cmd, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE
            )
            _, err = await proc.communicate()
            if proc.returncode:
                raise RuntimeError(err.decode(errors="ignore")[-700:])
            clips.append(clip)
        concat = work / "clips.txt"
        concat.write_text("".join(f"file '{p.as_posix()}'\n" for p in clips), encoding="utf-8")
        joined = work / "joined.mp4"
        proc = await asyncio.create_subprocess_exec(
            "ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(concat),
            "-c", "copy", str(joined),
            stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE
        )
        _, err = await proc.communicate()
        if proc.returncode:
            raise RuntimeError(err.decode(errors="ignore")[-700:])

        subtitle = work / "captions.srt"
        make_srt(session["script"], voice_duration, subtitle)
        subtitle_filter = (
            f"subtitles={subtitle.as_posix()}:"
            "force_style='FontName=DejaVu Sans,FontSize=20,"
            "PrimaryColour=&H00FFFFFF,OutlineColour=&H00101010,"
            "BorderStyle=1,Outline=2,Shadow=1,Alignment=2,MarginV=100'"
        )
        final = [
            "ffmpeg", "-y", "-i", str(joined), "-i", str(audio),
            "-vf", subtitle_filter, "-c:v", "libx264", "-preset", "veryfast",
            "-crf", "23", "-pix_fmt", "yuv420p",
        ]
        music = session.get("music")
        if music and Path(music).exists():
            final += [
                "-stream_loop", "-1", "-i", music,
                "-filter_complex",
                "[1:a]volume=1.0[voice];[2:a]volume=0.13[music];"
                "[voice][music]amix=inputs=2:duration=first:dropout_transition=2[a]",
                "-map", "0:v:0", "-map", "[a]",
            ]
        else:
            final += ["-map", "0:v:0", "-map", "1:a:0"]
        final += [
            "-c:a", "aac", "-b:a", "160k", "-shortest",
            "-movflags", "+faststart", str(output)
        ]
        proc = await asyncio.create_subprocess_exec(
            *final, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE
        )
        _, err = await proc.communicate()
        if proc.returncode:
            raise RuntimeError(err.decode(errors="ignore")[-1000:])
        await status.edit_text("📤 Envoi de ta vidéo…")
        with output.open("rb") as video:
            await message.reply_video(
                video=video, caption="🎬 Anime Révolution AI — Version 2.0"
            )
        await status.delete()
    except Exception as exc:
        await status.edit_text(f"Le montage a échoué : {str(exc)[:700]}")
    finally:
        shutil.rmtree(work, ignore_errors=True)

async def callback_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    if query.data == "text":
        context.user_data["awaiting_script"] = True
        await query.message.reply_text("Envoie maintenant ta narration originale en français.")
    elif query.data == "music":
        await query.message.reply_text("🎵 Envoie un fichier audio (MP3, M4A, WAV ou OGG) comme musique de fond. Utilise un son que tu as le droit d'utiliser.")
    elif query.data == "ai":
        await ai_script(update, context)
    elif query.data == "create":
        await create_video(update, context)
    elif query.data == "reset":
        await reset_session(update, context, answer=False)
        await query.message.reply_text("Session réinitialisée.", reply_markup=main_keyboard())
    elif query.data == "help":
        await query.message.reply_text(HELP, reply_markup=main_keyboard())

def main():
    if not TOKEN:
        raise RuntimeError("La variable TELEGRAM_BOT_TOKEN est absente.")
    app = Application.builder().token(TOKEN).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("aide", help_command))
    app.add_handler(CommandHandler("reset", reset))
    app.add_handler(CommandHandler("texte", set_text))
    app.add_handler(CommandHandler("ia", ai_script))
    app.add_handler(CommandHandler("musique", lambda u, c: u.effective_message.reply_text(
        "Envoie un fichier audio pour l'utiliser comme musique de fond."
    )))
    app.add_handler(CommandHandler("creer", create_video))
    app.add_handler(CallbackQueryHandler(callback_handler))
    app.add_handler(MessageHandler(filters.PHOTO, receive_photo))
    app.add_handler(MessageHandler(filters.AUDIO | filters.VOICE, receive_music))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, receive_text))
    app.run_polling()

if __name__ == "__main__":
    main()
