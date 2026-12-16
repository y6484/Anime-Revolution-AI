import asyncio
import logging
import os
import shutil
import sys
import tempfile
import time
from collections import deque
from pathlib import Path

import edge_tts
from gtts import gTTS
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import Application, CallbackQueryHandler, CommandHandler, ContextTypes, MessageHandler, filters

TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
VOICE = "fr-FR-HenriNeural"

# Ton identifiant Telegram est ajouté comme administrateur principal.
# Les administrateurs supplémentaires peuvent être définis via ADMIN_IDS.
ADMIN_IDS = {9280166313} | {
    int(value.strip())
    for value in os.getenv("ADMIN_IDS", "").split(",")
    if value.strip().isdigit()
}
STARTED_AT = time.monotonic()
RECENT_LOGS = deque(maxlen=80)

class MemoryLogHandler(logging.Handler):
    def emit(self, record):
        try:
            RECENT_LOGS.append(self.format(record))
        except Exception:
            self.handleError(record)

_root_logger = logging.getLogger()
_root_logger.setLevel(logging.INFO)
if not any(isinstance(handler, MemoryLogHandler) for handler in _root_logger.handlers):
    _memory_handler = MemoryLogHandler()
    _memory_handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    _root_logger.addHandler(_memory_handler)

def is_admin(user_id):
    return user_id is not None and user_id in ADMIN_IDS

async def maintenance_blocked(update, context):
    user = update.effective_user
    if context.application.bot_data.get("maintenance", False) and not is_admin(user.id if user else None):
        if update.message:
            await update.message.reply_text("🛠️ Anime Révolution AI est temporairement en maintenance. Réessaie plus tard.")
        return True
    return False

def admin_keyboard(maintenance):
    maintenance_label = "🟢 Désactiver maintenance" if maintenance else "🟠 Activer maintenance"
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("📊 État du bot", callback_data="admin:status"),
            InlineKeyboardButton(maintenance_label, callback_data="admin:maintenance"),
        ],
        [
            InlineKeyboardButton("📜 Journaux récents", callback_data="admin:logs"),
            InlineKeyboardButton("🔄 Redémarrer", callback_data="admin:restart"),
        ],
        [
            InlineKeyboardButton("🚀 Mise à jour", callback_data="admin:update_info"),
        ],
    ])

async def admin_menu(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    if not is_admin(user.id if user else None):
        await update.message.reply_text("⛔ Accès réservé à l'administrateur.")
        return
    maintenance = context.application.bot_data.get("maintenance", False)
    await update.message.reply_text(
        "⚙️ **ANIME RÉVOLUTION AI — ADMIN**\nChoisis une action :",
        reply_markup=admin_keyboard(maintenance),
        parse_mode="Markdown",
    )

async def show_admin_menu(query, context):
    maintenance = context.application.bot_data.get("maintenance", False)
    await query.edit_message_text(
        "⚙️ **ANIME RÉVOLUTION AI — ADMIN**\nChoisis une action :",
        reply_markup=admin_keyboard(maintenance),
        parse_mode="Markdown",
    )

async def admin_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if not is_admin(query.from_user.id):
        await query.answer("Accès refusé.", show_alert=True)
        return
    await query.answer()
    action = query.data.split(":", 1)[1]

    if action == "menu":
        await show_admin_menu(query, context)
    elif action == "status":
        uptime = max(0, int(time.monotonic() - STARTED_AT))
        hours, remainder = divmod(uptime, 3600)
        minutes, seconds = divmod(remainder, 60)
        maintenance = "activée" if context.application.bot_data.get("maintenance", False) else "désactivée"
        message = (
            "📊 **ÉTAT DU BOT**\n"
            f"• Processus : actif\n"
            f"• Temps depuis démarrage : {hours} h {minutes} min {seconds} s\n"
            f"• Sessions en mémoire : {len(SESSIONS)}\n"
            f"• Maintenance : {maintenance}\n"
            f"• Administrateurs configurés : {len(ADMIN_IDS)}"
        )
        await query.edit_message_text(message, reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("⬅️ Retour", callback_data="admin:menu")]
        ]), parse_mode="Markdown")
    elif action == "maintenance":
        new_value = not context.application.bot_data.get("maintenance", False)
        context.application.bot_data["maintenance"] = new_value
        logging.info("Maintenance %s par admin %s", "activée" if new_value else "désactivée", query.from_user.id)
        await show_admin_menu(query, context)
    elif action == "logs":
        lines = list(RECENT_LOGS)[-12:]
        body = "\n".join(lines) if lines else "Aucun journal récent en mémoire."
        await query.edit_message_text(
            "📜 **JOURNAUX RÉCENTS**\n\n" + body[-3500:],
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("⬅️ Retour", callback_data="admin:menu")]]),
        )
    elif action == "restart":
        await query.edit_message_text(
            "⚠️ Confirmer le redémarrage du bot ?",
            reply_markup=InlineKeyboardMarkup([[
                InlineKeyboardButton("Oui, redémarrer", callback_data="admin:restart_yes"),
                InlineKeyboardButton("Annuler", callback_data="admin:menu"),
            ]]),
        )
    elif action == "restart_yes":
        logging.warning("Redémarrage demandé par admin %s", query.from_user.id)
        await query.edit_message_text("🔄 Redémarrage en cours…")
        os.execv(sys.executable, [sys.executable] + sys.argv)
    elif action == "update_info":
        await query.edit_message_text(
            "🚀 **MISE À JOUR**\n\n"
            "Le bot ne possède pas encore les accès sécurisés à l'API de ton hébergeur. "
            "Pour appliquer une nouvelle version, ton ami doit redéployer le dépôt depuis son serveur. "
            "Le bouton de mise à jour automatique pourra être ajouté quand l'hébergeur sera connu.",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("⬅️ Retour", callback_data="admin:menu")]]),
            parse_mode="Markdown",
        )

async def show_id(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(f"Ton identifiant Telegram est : {update.effective_user.id}")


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
    if await maintenance_blocked(update, context):
        return
    SESSIONS.pop(update.effective_user.id, None)
    context.user_data["awaiting_script"] = False
    await update.message.reply_text("Session réinitialisée. Envoie de nouvelles images.")

async def set_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if await maintenance_blocked(update, context):
        return
    text = " ".join(context.args).strip()
    if text:
        session_for(update.effective_user.id)["script"] = text
        await update.message.reply_text("Narration enregistrée. Envoie /creer quand tes images sont prêtes.")
    else:
        context.user_data["awaiting_script"] = True
        await update.message.reply_text("Envoie maintenant ta narration originale en français dans un seul message.")

async def receive_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if await maintenance_blocked(update, context):
        return
    if context.user_data.get("awaiting_script"):
        session_for(update.effective_user.id)["script"] = update.message.text.strip()
        context.user_data["awaiting_script"] = False
        await update.message.reply_text("Narration enregistrée ! Envoie /creer pour générer la vidéo.")

async def receive_photo(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if await maintenance_blocked(update, context):
        return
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
    if await maintenance_blocked(update, context):
        return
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
    app.bot_data["maintenance"] = False
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("id", show_id))
    app.add_handler(CommandHandler("admin", admin_menu))
    app.add_handler(CallbackQueryHandler(admin_callback, pattern=r"^admin:"))
    app.add_handler(CommandHandler("aide", start))
    app.add_handler(CommandHandler("reset", reset))
    app.add_handler(CommandHandler("texte", set_text))
    app.add_handler(CommandHandler("creer", create_video))
    app.add_handler(MessageHandler(filters.PHOTO, receive_photo))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, receive_text))
    app.run_polling()

if __name__ == "__main__":
    main()
