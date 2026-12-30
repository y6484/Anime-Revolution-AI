import asyncio
import base64
import json
import re
import os
import random
import shutil
import sqlite3
import subprocess
import signal
import tempfile
import time
from datetime import datetime, timezone
import urllib.error
import urllib.request
from pathlib import Path

from telegram import BotCommand, ReplyKeyboardMarkup, ReplyKeyboardRemove, Update, InlineKeyboardMarkup, InlineKeyboardButton
from telegram.ext import Application, CommandHandler, ContextTypes, MessageHandler, CallbackQueryHandler, filters
from telegram.request import HTTPXRequest
from PIL import Image, ImageStat
import supabase_backend as cloud
import series_engine
import video_engine
import freemodel_client
import animation_engine
import music_engine
import audio_engine
import promo_engine
import studio_quality

TOKEN = (os.getenv("TELEGRAM_BOT_TOKEN") or os.getenv("TELEGRAM_TOKEN") or os.getenv("BOT_TOKEN") or "").strip()
GEMINI_KEY = os.getenv("GEMINI_API_KEY")
GEMINI_TTS_ENABLED = os.getenv("ENABLE_GEMINI_TTS", "false").strip().lower() in {"1", "true", "yes", "on"}
FREEMODEL_KEY = os.getenv("FREEMODEL_API_KEY")
FREEMODEL_BASE_URL = os.getenv("FREEMODEL_BASE_URL", "https://freemodel.in/v1")
FREEMODEL_MODEL = os.getenv("FREEMODEL_VISION_MODEL", os.getenv("FREEMODEL_MODEL"))
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite")
GEMINI_IMAGE_MODEL = os.getenv("GEMINI_IMAGE_MODEL", "gemini-3.1-flash-image")
DATA = Path(os.getenv("DATA_DIR", "./data"))
MAX_PHOTOS = int(os.getenv("MAX_PHOTOS", "30"))
MAX_MEDIA_MB = int(os.getenv("MAX_MEDIA_MB", "45"))
MAX_SCRIPT = 12000
MAX_VIDEO_SECONDS = int(os.getenv("MAX_VIDEO_SECONDS", "600"))
DAILY_VIDEO_LIMIT = max(1, int(os.getenv("DAILY_VIDEO_LIMIT", "2")))
ADMIN_USER_IDS = {value.strip() for value in os.getenv("ADMIN_USER_IDS", "").split(",") if value.strip().isdigit()}
# The project owner keeps admin access even when ADMIN_USER_IDS is not configured.
ADMIN_USER_IDS.add("6597636223")
DEFAULT_QUALITY = os.getenv("DEFAULT_QUALITY", "720")
VOICE_MALE = os.getenv("TTS_VOICE_MALE", "fr-FR-HenriNeural")
VOICE_FEMALE = os.getenv("TTS_VOICE_FEMALE", "fr-FR-DeniseNeural")
DATA.mkdir(parents=True, exist_ok=True)

(DB := DATA / "projects.sqlite3").touch(exist_ok=True)
SESSIONS = {}
ACTIVE_JOBS = set()
ANALYSIS_JOBS = set()
PHOTO_ANALYSIS_TASKS = {}
# Providers already known to be unavailable during this process (quota/403).
TTS_UNAVAILABLE = set()
AUTO_ANALYSIS_DELAY = float(os.getenv("AUTO_ANALYSIS_DELAY", "5"))

KEYBOARD = ReplyKeyboardMarkup([
    ["🎬 CRÉER LA VIDÉO"],
    ["📣 PROMOUVOIR MA PAGE"],
    ["♻️ NOUVEAU RÉCAP", "🗑️ SUPPRIMER SESSION"],
    ["📤 DERNIÈRE VIDÉO", "❓ AIDE"]
], resize_keyboard=True, is_persistent=True)

def db_init():
    with sqlite3.connect(DB) as con:
        con.execute("""CREATE TABLE IF NOT EXISTS projects(
            id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, created_at TEXT DEFAULT CURRENT_TIMESTAMP,
            title TEXT, output_path TEXT, status TEXT DEFAULT 'created')""")

        con.execute("""CREATE TABLE IF NOT EXISTS video_usage(
            user_id INTEGER NOT NULL, usage_date TEXT NOT NULL, videos INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY(user_id, usage_date))""")

def _usage_date():
    # Mali uses UTC+0, so this date also matches the user's local calendar day.
    return datetime.now(timezone.utc).date().isoformat()

def daily_video_count(uid):
    with sqlite3.connect(DB) as con:
        row = con.execute(
            "SELECT videos FROM video_usage WHERE user_id=? AND usage_date=?",
            (int(uid), _usage_date())
        ).fetchone()
    return int(row[0]) if row else 0

def is_admin(uid):
    return str(uid) in ADMIN_USER_IDS

def has_admin_test_bypass(uid, context):
    expires_at = context.user_data.get("admin_test_bypass_until", 0)
    return is_admin(uid) and isinstance(expires_at, (int, float)) and expires_at > time.time()

def daily_limit_reached(uid, context):
    return daily_video_count(uid) >= DAILY_VIDEO_LIMIT and not has_admin_test_bypass(uid, context)

def record_video_creation(uid):
    with sqlite3.connect(DB) as con:
        con.execute("""INSERT INTO video_usage(user_id,usage_date,videos) VALUES(?,?,1)
            ON CONFLICT(user_id,usage_date) DO UPDATE SET videos=videos+1""",
            (int(uid), _usage_date()))

def session(uid):
    if uid not in SESSIONS:
        folder = DATA / "users" / str(uid)
        folder.mkdir(parents=True, exist_ok=True)
        # Recharger les médias locaux après un redémarrage du processus.
        photos = sorted(folder.glob("photo_*.jpg"))
        videos = sorted(
            p for p in folder.glob("video_*")
            if p.suffix.lower() in {".mp4", ".mov", ".mkv", ".webm"}
        )
        music_file = folder / "background_audio"
        script_file = folder / "narration.txt"
        SESSIONS[uid] = {
            "folder": folder, "photos": photos, "source_photos": list(photos),
            "panels_ready": False, "videos": videos,
            "music": music_file if music_file.is_file() else None,
            "script": script_file.read_text(encoding="utf-8") if script_file.is_file() else "",
            "analysis_version": 0,
            "voice": "female", "quality": DEFAULT_QUALITY,
            "edit": {"brightness": 0, "contrast": 1, "saturation": 1}
        }
    return SESSIONS[uid]


def persist_script(s):
    """Keep the narration available after a bot restart."""
    script_file = s["folder"] / "narration.txt"
    script_file.write_text(s.get("script", ""), encoding="utf-8")


def split_page_panels(image):
    """Split a tall manga page at clear horizontal gutters, preserving reading order."""
    image = image.convert("RGB")
    width, height = image.size
    if height / max(1, width) < 1.6:
        return [image]

    gray = image.convert("L")
    blank_rows = []
    for y in range(height):
        row = gray.crop((0, y, width, y + 1))
        stats = ImageStat.Stat(row)
        blank_rows.append(
            stats.stddev[0] < 6 and (stats.mean[0] > 235 or stats.mean[0] < 20)
        )

    min_gap = max(12, int(width * 0.02))
    panels, start, y = [], 0, 0
    while y < height:
        if blank_rows[y]:
            end = y
            while end < height and blank_rows[end]:
                end += 1
            if end - y >= min_gap:
                if y - start > width * 0.25:
                    panels.append(image.crop((0, start, width, y)))
                    start = end
                elif y == start:
                    start = end
            y = end
        else:
            y += 1

    if height - start > width * 0.25:
        panels.append(image.crop((0, start, width, height)))
    return panels or [image]


def prepare_manga_panels(session_data):
    """Create ordered panel files once per upload batch; originals remain available for recovery."""
    if session_data.get("panels_ready"):
        return
    source_photos = list(session_data.get("source_photos") or session_data.get("photos") or [])
    panel_paths = []
    panel_count = 0
    for page_index, source in enumerate(source_photos, 1):
        with Image.open(source) as original:
            panels = split_page_panels(original)
            for panel_index, panel in enumerate(panels, 1):
                panel_count += 1
                if panel_count > 60:
                    raise RuntimeError("Plus de 60 cases après découpage. Envoie moins de pages.")
                if len(panels) == 1:
                    panel_paths.append(Path(source))
                else:
                    target = session_data["folder"] / f"panel_{page_index:02d}_{panel_index:02d}.jpg"
                    panel.save(target, "JPEG", quality=92, optimize=True)
                    panel_paths.append(target)
    session_data["photos"] = panel_paths
    session_data["panels_ready"] = True


def run(*args):
    return subprocess.run(args, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)

async def mirror_to_supabase(uid, path, role="input"):
    """Mirror media to private Supabase storage without blocking Telegram updates."""
    if not cloud.is_configured():
        return None
    try:
        result = await asyncio.to_thread(
            cloud.upload_media, uid, path, role=role
        )
        print(f"Supabase media saved: {result['bucket']}/{result['object_path']}")
        return result
    except Exception as exc:
        # Keep the existing local workflow alive if cloud storage is unavailable.
        print(f"Supabase media mirror failed: {type(exc).__name__}: {exc}")
        return None


async def reply(update, text):
    await update.effective_message.reply_text(text)

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.effective_message.reply_text(
        "╭━━ 🎬 ANIME RÉVOLUTION AI ━━╮\n"
        "       ULTIMATE STUDIO\n"
        "╰━━━━━━━━━━━━━━━━━━━━━━╯\n\n"
        "📥  ENVOI DES PAGES\n"
        "Envoie les images de ton manga/manhwa dans l'ordre de lecture.\n\n"
        "🎞️  CRÉATION AUTOMATIQUE\n"
        "Le studio prépare le récit français, la voix, les sous-titres et le montage vidéo.\n\n"
        "👇  Utilise les boutons ci-dessous pour piloter ton studio.",
        reply_markup=KEYBOARD
    )

async def promo_menu(update, context):
    await reply(update, "📣 ANIME RÉVOLUTION — PROMOTION\n\n" + promo_engine.status_text() + "\n\nPage : " + promo_engine.PAGE_URL)

async def dashboard(update, context):
    await update.effective_message.reply_text("🎬 ANIME RÉVOLUTION AI", reply_markup=KEYBOARD)

async def more_menu(update, context):
    await update.effective_message.reply_text("Le bot est consacré à la création de récapitulatifs à partir de tes images.", reply_markup=KEYBOARD)

async def main_menu(update, context):
    await update.effective_message.reply_text("🎬 ANIME RÉVOLUTION AI", reply_markup=KEYBOARD)

async def help_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.effective_message.reply_text(
        "╭━━ 📚 GUIDE DU STUDIO ━━╮\n"
        "1️⃣  ENVOIE TES PAGES\n"
        "   Jusqu'à 30 images, dans l'ordre de lecture.\n\n"
        "2️⃣  LANCE LE MONTAGE\n"
        "   Appuie sur 🎬 CRÉER LA VIDÉO.\n\n"
        "3️⃣  RÉCUPÈRE TON MP4\n"
        "   Voix française, sous-titres et mouvements fluides sont assemblés automatiquement.\n\n"
        "♻️  NOUVEAU RÉCAP : démarre un autre manga.\n"
        "📤  DERNIÈRE VIDÉO : renvoie ton dernier export.\n"
        "🗑️  SUPPRIMER SESSION : efface les fichiers temporaires.\n\n"
        "⚙️ Une seule création à la fois pour protéger le serveur.",
        reply_markup=KEYBOARD
    )

async def show_telegram_id(update, context):
    await reply(update, f"Ton identifiant Telegram : {update.effective_user.id}\nAjoute cet ID dans ADMIN_USER_IDS sur Bot-Hosting pour activer les tests administrateur.")

async def quota_command(update, context):
    uid = update.effective_user.id
    await reply(update, f"📊 Quota du jour : {daily_video_count(uid)}/{DAILY_VIDEO_LIMIT} vidéo(s).")

async def admin_test_video(update, context):
    uid = update.effective_user.id
    if not is_admin(uid):
        await reply(update, "⛔ Commande réservée à l'administrateur.")
        return
    s = session(uid)
    if ACTIVE_JOBS:
        await reply(update, "⏳ Une création est déjà en cours sur le serveur.")
        return
    if not s["photos"] and not s["videos"]:
        await reply(update, "📸 Envoie d'abord les pages ou la vidéo, puis lance /testvideo.")
        return
    context.user_data["admin_test_bypass_until"] = time.time() + 900
    await reply(update, "🧪 Test administrateur activé pour ce rendu uniquement. Le quota public reste inchangé.")
    await video_command(update, context)

async def set_script(update, context):
    text = " ".join(context.args).strip()
    s = session(update.effective_user.id)
    if not text:
        context.user_data["awaiting_script"] = True
        await reply(update, "✍️ Envoie maintenant ta narration française.")
        return
    if len(text) > MAX_SCRIPT:
        await reply(update, f"Texte trop long (maximum {MAX_SCRIPT} caractères).")
        return
    s["script"] = text
    persist_script(s)
    context.user_data["awaiting_script"] = False
    context.user_data["custom_script"] = True
    await reply(update, "✅ Narration enregistrée.")


async def series_request(update, context, request_text, force_continue=False):
    uid = update.effective_user.id
    if daily_limit_reached(uid, context):
        await reply(update, f"⏳ Limite quotidienne atteinte : {DAILY_VIDEO_LIMIT} vidéos par jour. Reviens demain.")
        return
    if not GEMINI_KEY:
        await reply(update, "La V4 nécessite GEMINI_API_KEY pour le récit et les illustrations.")
        return
    s = session(uid)
    raw = (request_text or "").strip()
    title = re.sub(r"(?i)^\s*(crée|cree|fais|faire|commence|démarre|demarre|continue|continuer|reprends|reprendre)\s+(un\s+)?(manga\s+)?(récapitulatif|recapitulatif|récap|recap|vidéo|video)?\s*(de|du|sur)?\s*", "", raw).strip(" .,:;!?")
    title = re.sub(r"(?i)^manga\s+", "", title).strip()
    if not title or title.lower() in {"dernier", "mon dernier manga"}:
        saved = series_engine.latest_series(DB, uid)
        if not saved:
            await reply(update, "Aucun manga sauvegardé. Écris : Crée un récap de Black Clover.")
            return
        title = saved["title"]
    wants_continue = force_continue or bool(re.search(r"\b(continue|continuer|reprends|reprendre)\b", raw, re.I))
    previous = series_engine.get_series(DB, uid, title)
    # Pour une série déjà commencée, réutiliser les illustrations de la dernière partie
    # si les pages originales ne sont plus présentes dans la session.
    if not s["photos"] and previous:
        series_root = s["folder"] / "series" / series_engine.key_for(title)
        previous_dir = series_root / f"part_{previous['part']:03d}"
        saved_refs = sorted(previous_dir.glob("scene_*.png")) if previous_dir.is_dir() else []
        if saved_refs:
            s["photos"] = saved_refs
    if not s["photos"]:
        await reply(update, "📸 Envoie d'abord les pages du manga dans l'ordre. Pour une série déjà commencée, les illustrations de la dernière partie seront réutilisées automatiquement.")
        return
    next_part = (previous["part"] + 1) if previous else 1
    checkpoint = previous["checkpoint"] if previous else ""
    status = await update.effective_message.reply_text(
        f"🎬 ANIME RÉVOLUTION V5\n{title} — partie {next_part}\nPréparation du récit…"
    )
    old_photos, old_script = list(s["photos"]), s["script"]
    try:
        segment = await asyncio.to_thread(
            series_engine.create_segment, GEMINI_KEY, GEMINI_MODEL, title, checkpoint, next_part, old_photos
        )
        folder = s["folder"] / "series" / series_engine.key_for(title) / f"part_{next_part:03d}"
        generated = []
        for index, scene in enumerate(segment["scenes"], 1):
            await status.edit_text(f"🎨 {title} — illustration {index}/4…")
            path = folder / f"scene_{index:02d}.png"
            await asyncio.to_thread(series_engine.generate_scene, GEMINI_KEY, GEMINI_IMAGE_MODEL, scene, path, old_photos)
            generated.append(path)
        s["photos"] = generated
        s["script"] = segment["narration"]
        persist_script(s)
        s["series_pending"] = {"title":title,"part":next_part,"checkpoint":segment["checkpoint"],
                               "old_photos":old_photos,"old_script":old_script}
        await status.edit_text(f"🎞️ Illustrations prêtes. Montage de {title}, partie {next_part}…")
        await create_video(update, context)
    except Exception as exc:
        s["photos"], s["script"] = old_photos, old_script
        s.pop("series_pending", None)
        await status.edit_text("❌ V4 : " + str(exc)[:600])



async def series_list_command(update, context):
    rows = series_engine.list_series(DB, update.effective_user.id)
    if not rows:
        await reply(update, "📚 Aucun manga enregistré pour le moment. Écris : Crée un récap de Black Clover.")
        return
    lines = ["📚 TES MANGAS — PROGRESSION V5"]
    lines.extend(f"• {title} — dernière partie terminée : {part}" for title, part in rows)
    lines.append("\nPour continuer : /continue Nom du manga")
    await reply(update, "\n".join(lines))

async def manga_command(update, context):
    await series_request(update, context, " ".join(context.args).strip())


async def continue_command(update, context):
    await series_request(update, context, " ".join(context.args).strip(), True)


async def animation_command(update, context):
    """Create a local illustrated motion-comic without a paid video API."""
    prompt = " ".join(context.args).strip()
    if prompt:
        await create_animation_video(update, context, prompt)
        return
    context.user_data["awaiting_animation_prompt"] = True
    await reply(
        update,
        "🎞️ STUDIO ANIMATION — MODE GRATUIT\n\n"
        "Décris ton histoire en quelques phrases : personnages, lieu, action et ambiance.\n"
        "Le serveur fabrique une courte vidéo illustrée verticale avec mouvements de caméra doux.\n\n"
        "Important : c'est un motion-comic 2D (scènes illustrées animées), pas une vraie vidéo 3D générée par IA. "
        "Aucune clé Gemini vidéo n'est nécessaire.\n\n"
        "Envoie maintenant ton idée."
    )


async def create_animation_video(update, context, prompt):
    prompt = (prompt or "").strip()
    if not prompt:
        await reply(update, "Décris l'histoire à animer.")
        return
    if len(prompt) > 1800:
        await reply(update, "Ton idée est trop longue. Résume-la en moins de 1 800 caractères.")
        return
    if ACTIVE_JOBS:
        await reply(update, "⏳ Une création est déjà en cours sur le serveur. Attends sa fin.")
        return

    uid = update.effective_user.id
    s = session(uid)
    ACTIVE_JOBS.add(uid)
    output = s["folder"] / f"animation_locale_{int(time.time())}.mp4"
    status = await update.effective_message.reply_text(
        "🎞️ Studio Animation : création de 4 scènes illustrées…\n"
        "Rendu local FFmpeg, sans appel à Gemini vidéo."
    )
    try:
        await asyncio.to_thread(animation_engine.generate_video, prompt, output)
        if not output.is_file() or output.stat().st_size < 20_000:
            raise RuntimeError("Le moteur local n'a pas créé un MP4 valide.")

        send_path = output
        if output.stat().st_size > 48 * 1024 * 1024:
            compressed = output.with_name(output.stem + "_telegram.mp4")
            await asyncio.to_thread(
                run, "ffmpeg", "-y", "-threads", "1", "-i", str(output),
                "-vf", "scale=360:640:flags=fast_bilinear",
                "-c:v", "libx264", "-preset", "ultrafast", "-crf", "31",
                "-an", "-movflags", "+faststart", str(compressed)
            )
            if compressed.is_file() and compressed.stat().st_size < 49 * 1024 * 1024:
                send_path = compressed

        await mirror_to_supabase(uid, output, "output")
        with sqlite3.connect(DB) as con:
            con.execute(
                "INSERT INTO projects(user_id,title,output_path,status) VALUES(?,?,?,?)",
                (uid, "Animation illustrée locale", str(output), "animation_done")
            )
        if send_path.stat().st_size >= 49 * 1024 * 1024:
            await status.edit_text(
                "✅ L'animation est créée et conservée sur le serveur, mais elle dépasse la limite d'envoi Telegram."
            )
            return
        await status.edit_text("📤 Animation terminée. Envoi sur Telegram…")
        with send_path.open("rb") as video_file:
            await update.effective_message.reply_video(
                video_file, supports_streaming=True,
                caption="🎞️ Anime Révolution AI — Animation illustrée locale",
                read_timeout=300, write_timeout=1800, connect_timeout=60, pool_timeout=90
            )
        await status.edit_text("✅ Ton animation illustrée est prête !")
    except Exception as exc:
        await status.edit_text("❌ Studio Animation : " + str(exc)[:650])
    finally:
        ACTIVE_JOBS.discard(uid)


async def receive_text(update, context):
    text = (update.message.text or "").strip()
    if not text:
        return

    # Complete conversational steps opened by /texte, /animation or the trim menu.
    if context.user_data.pop("awaiting_script", False):
        if len(text) > MAX_SCRIPT:
            context.user_data["awaiting_script"] = True
            await reply(update, f"Texte trop long (maximum {MAX_SCRIPT} caractères). Envoie une version plus courte.")
            return
        s = session(update.effective_user.id)
        s["script"] = text
        persist_script(s)
        context.user_data["custom_script"] = True
        await reply(update, "✅ Narration enregistrée. Appuie sur 🎬 CRÉER LA VIDÉO.")
        return

    if context.user_data.pop("awaiting_animation_prompt", False):
        await create_animation_video(update, context, text)
        return

    if context.user_data.get("awaiting_music", False):
        await reply(update, "🎵 Envoie un fichier audio MP3, M4A, WAV ou OGG pour l’ajouter à la vidéo.")
        return

    if context.user_data.pop("awaiting_trim", False):
        await trim_video(update, context, text)
        return

    # Natural-language entry point for the saved manga-series workflow.
    if re.match(r"(?i)^(crée|cree|fais|faire|commence|démarre|demarre|continue|continuer|reprends|reprendre)\b", text) or text.lower() in {"mon dernier manga", "dernier manga"}:
        await series_request(update, context, text)
        return

    actions = {
        "🎬 CRÉER LA VIDÉO": video_command,
        "♻️ NOUVEAU RÉCAP": reset,
        "🗑️ SUPPRIMER SESSION": delete_session,
        "📤 DERNIÈRE VIDÉO": resend_last_video,
        "❓ AIDE": help_cmd,
        "📣 PROMOUVOIR MA PAGE": promo_menu,
    }
    fn = actions.get(text)
    if fn:
        await fn(update, context)
    elif text in {
        "✨ Luminosité +", "🎨 Contraste +", "🌈 Saturation +", "🐢 Ralentir",
        "⚡ Accélérer", "🔇 Sans son", "🔄 Rotation", "📱 Format vertical",
        "✂️ Couper début/fin", "↩️ Retour"
    }:
        if text == "↩️ Retour":
            await update.effective_message.reply_text("🎬 Menu principal.", reply_markup=KEYBOARD)
        else:
            await select_edit_action(update, context)
    else:
        await reply(update, "📸 Envoie les pages dans l'ordre, puis appuie sur 🎬 CRÉER LA VIDÉO. Pour une série, écris : Crée un récap de Black Clover.")

async def download_media(update, context, file_id, name, kind):
    s = session(update.effective_user.id)
    folder = s["folder"]
    tgfile = await context.bot.get_file(file_id)
    path = folder / name
    await tgfile.download_to_drive(path)
    await mirror_to_supabase(update.effective_user.id, path, "input")
    if kind == "photo":
        s.setdefault("source_photos", []).append(path)
        s["photos"] = list(s["source_photos"])
        s["panels_ready"] = False
        s["analysis_version"] = s.get("analysis_version", 0) + 1
        s["script"] = ""  # Une nouvelle page invalide l’ancienne narration.
        persist_script(s)
        context.user_data.pop("custom_script", None)
    elif kind == "video":
        s["videos"].append(path)
    else:
        s["music"] = path
    await reply(update, f"✅ Fichier reçu : {name}")

async def receive_photo(update, context):
    s = session(update.effective_user.id)
    if len(s.get("source_photos", s["photos"])) >= MAX_PHOTOS:
        await reply(update, f"Limite de {MAX_PHOTOS} photos atteinte.")
        return
    p = update.message.photo[-1]
    await download_media(update, context, p.file_id, f"photo_{len(s.get('source_photos', s['photos']))+1:02d}.jpg", "photo")
    await reply(
        update,
        f"📸 Image reçue ({len(s['photos'])}/{MAX_PHOTOS}). "
        "Continue à envoyer les pages dans l'ordre. Quand tu as terminé, appuie sur 🎬 CRÉER LA VIDÉO."
    )
    uid = update.effective_user.id
    previous = PHOTO_ANALYSIS_TASKS.get(uid)
    if previous and not previous.done():
        previous.cancel()
    PHOTO_ANALYSIS_TASKS[uid] = context.application.create_task(
        auto_analyse_after_upload(update, context), name=f"auto-analysis-{uid}"
    )

async def auto_analyse_after_upload(update, context):
    uid = update.effective_user.id
    current = asyncio.current_task()
    try:
        await asyncio.sleep(AUTO_ANALYSIS_DELAY)
        if PHOTO_ANALYSIS_TASKS.get(uid) is not current:
            return
        PHOTO_ANALYSIS_TASKS.pop(uid, None)
        await ai_script(update, context, automatic=True)
    except asyncio.CancelledError:
        return
    finally:
        if PHOTO_ANALYSIS_TASKS.get(uid) is current:
            PHOTO_ANALYSIS_TASKS.pop(uid, None)

async def receive_video(update, context):
    v = update.message.video or update.message.document
    if not v:
        return
    if v.file_size and v.file_size > MAX_MEDIA_MB * 1024 * 1024:
        await reply(update, f"Vidéo trop volumineuse. Limite : {MAX_MEDIA_MB} Mo.")
        return
    ext = Path(getattr(v, "file_name", None) or "source.mp4").suffix.lower()
    if ext not in {".mp4", ".mov", ".mkv", ".webm"}:
        ext = ".mp4"
    s = session(update.effective_user.id)
    await download_media(update, context, v.file_id, f"video_{len(s['videos'])+1:02d}{ext}", "video")
    await reply(update, "✅ Vidéo source ajoutée au projet. Le Studio de montage sera appliqué automatiquement quand tu appuieras sur 🎬 CRÉER LA VIDÉO.")

async def receive_audio(update, context):
    a = update.message.audio or update.message.voice or update.message.document
    if not a:
        return
    if a.file_size and a.file_size > 15 * 1024 * 1024:
        await reply(update, "Audio trop volumineux : maximum 15 Mo.")
        return
    await download_media(update, context, a.file_id, "background_audio", "audio")
    context.user_data["awaiting_music"] = False

async def media_count(update, context):
    s = session(update.effective_user.id)
    await reply(update, f"📸 Photos : {len(s['photos'])}/{MAX_PHOTOS}\n🎞️ Vidéos : {len(s['videos'])}\n🎵 Musique : {'oui' if s['music'] else 'non'}")

async def music_menu(update, context):
    context.user_data["awaiting_music"] = True
    await reply(update, "🎵 Envoie un fichier audio MP3, M4A, WAV ou OGG.")

async def voice_menu(update, context):
    s = session(update.effective_user.id)
    s["voice"] = "female"
    await reply(update, "🎙️ Voix féminine française activée : fr-FR-DeniseNeural.")

async def quality_menu(update, context):
    s = session(update.effective_user.id)
    s["quality"] = "1080" if s["quality"] == "720" else "720"
    await reply(update, f"⚙️ Qualité choisie : {s['quality']}p. Sur un serveur 2 Go, 720p est recommandé.")

async def ai_script(update, context, automatic=False, create_after=False):
    uid = update.effective_user.id
    if not automatic:
        pending = PHOTO_ANALYSIS_TASKS.pop(uid, None)
        if pending and not pending.done():
            pending.cancel()
    s = session(uid)
    try:
        await asyncio.to_thread(prepare_manga_panels, s)
    except Exception as panel_error:
        await reply(update, "❌ Découpage des cases impossible : " + str(panel_error)[:350])
        return
    images = list(s["photos"])
    analysis_version = s.get("analysis_version", 0)
    if not images:
        await reply(update, "Envoie d'abord des photos.")
        return
    if not FREEMODEL_KEY and not GEMINI_KEY:
        await reply(update, "Configure FREEMODEL_API_KEY (recommandé) ou GEMINI_API_KEY dans les variables secrètes de l'hébergeur.")
        return

    if uid in ANALYSIS_JOBS:
        await reply(update, "⏳ Une analyse est déjà en cours pour tes images. Attends son résultat.")
        return
    ANALYSIS_JOBS.add(uid)
    status = await update.effective_message.reply_text("🤖 Analyse visuelle des cases en cours…")
    batch_size = 10
    batch_scripts = []
    previous_story = ""
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{GEMINI_MODEL}:generateContent?key={GEMINI_KEY}" if GEMINI_KEY else None

    def ask(payload):
        if not url:
            raise RuntimeError("Gemini indisponible : GEMINI_API_KEY n'est pas configurée.")
        req = urllib.request.Request(
            url, data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"}
        )
        with urllib.request.urlopen(req, timeout=120) as response:
            return json.loads(response.read())

    def build_gemini_payload(group, prompt, first_number):
        # Ne charger les originaux que si FreeModel échoue réellement.
        parts = [{"text": prompt}]
        for image_number, path in enumerate(group, first_number):
            raw = path.read_bytes()
            parts.append({"text": f"Image {image_number}, dans l'ordre de lecture :"})
            parts.append({"inline_data": {
                "mime_type": "image/jpeg",
                "data": base64.b64encode(raw).decode("ascii")
            }})
        return {"contents": [{"parts": parts}]}

    try:
        for batch_start in range(0, len(images), batch_size):
            group = images[batch_start:batch_start + batch_size]
            first_number = batch_start + 1
            last_number = batch_start + len(group)
            min_words = max(25, len(group) * 18)
            max_words = max(45, len(group) * 28)
            marker_list = ", ".join("[IMAGE " + str(first_number + i) + "]" for i in range(len(group)))
            prompt = f"""Tu es un analyste visuel de manga/manhwa et un scénariste-narrateur professionnel.
Tu reçois les images successives {first_number} à {last_number}, dans l'ordre de lecture.
Histoire racontée dans les lots précédents (ne la répète pas) : {previous_story[-1200:] or "(début du récit)"}.

MISSION — COMPRENDRE LES SCÈNES PAR L'IMAGE :
1. Analyse chaque image même si elle ne contient aucun texte, aucune bulle ou aucun dialogue.
2. Avant d'écrire, établis mentalement une fiche d'identité des personnages récurrents à partir de leurs traits visibles : visage, coiffure, vêtements distinctifs, accessoires, emblèmes et continuité entre les cases.
3. Identifie les personnages par leur vrai nom uniquement lorsque l'identité est suffisamment confirmée par l'image et le contexte visuel du manga. Ne déduis jamais un nom sur la seule base d'une supposition.
4. RÈGLE ABSOLUE D'IDENTIFICATION : recherche d'abord les noms propres dans les dialogues, bulles, inscriptions, indices narratifs et la continuité des images. Si le manga ou les personnages sont reconnaissables avec une confiance raisonnable, utilise leurs vrais noms, jamais une description physique.
5. INTERDICTION DES DESCRIPTIONS À LA PLACE DES NOMS : n'écris JAMAIS « le garçon aux cheveux noirs », « le garçon aux cheveux blancs », « la fille », « l'homme masqué », « le jeune homme », « le type », ni une description de coiffure/vêtement/couleur pour désigner quelqu'un.
6. Si le nom ne peut réellement pas être confirmé, reformule autour de l'action ou du rôle déjà établi (« son adversaire », « son allié ») ou omets le sujet si la phrase reste claire. N'invente jamais de nom et ne remplace jamais le nom par une description physique.
7. Dans CHAQUE segment [IMAGE], nomme explicitement par leur vrai nom les personnages identifiés qui agissent ou réagissent. Réutilise exactement les mêmes noms d'un segment à l'autre. Si plusieurs personnages interagissent, nomme clairement qui fait quoi et à qui.
5. Distingue soigneusement les personnages qui se ressemblent. Ne confonds pas deux personnages et ne transforme pas un personnage secondaire en personnage principal.
6. Identifie les actions réellement visibles : gestes, déplacements, affrontements, esquives, réactions, arrivées, départs et changements de situation.
7. Reconstitue la continuité entre les images : qui agit, dans quel ordre, sur qui ou quoi, et quelles conséquences sont réellement montrées.
8. Les bulles et effets sonores sont des indices complémentaires, jamais la seule source. Une image silencieuse doit aussi être analysée visuellement.
9. Sépare les faits des hypothèses. N'invente aucun nom, pouvoir, événement, intention ou lien. Si un détail est incertain, reste neutre.
10. Utilise toutes les images de ce lot dans l'ordre, sans sauter les transitions ni mélanger les personnages.

FORMAT OBLIGATOIRE :
- Écris exactement {len(group)} segments, un par image.
- Les marqueurs doivent être exactement et dans l'ordre : {marker_list}.
- Place chaque marqueur seul sur sa ligne, puis écris le passage correspondant à cette image.
- Ne fusionne pas deux images dans un seul segment et n'oublie aucun marqueur.

NARRATION :
- Français naturel, captivant et fluide ; raconte l'histoire, pas une liste de descriptions.
- Explique les actions, leurs conséquences et les enjeux avec des transitions naturelles.
- Cite les vrais noms des personnages dès qu'ils sont identifiables, dans chaque segment où ils agissent ou réagissent.
- INTERDIT : « le garçon aux cheveux noirs », « la fille », « l'homme masqué », « le jeune homme » ou toute désignation fondée sur l'apparence.
- Si le nom est incertain, reformule autour de l'action ou du rôle déjà établi ; ne remplace jamais le nom par une description physique et n'invente aucun nom.
- Vérifie la cohérence des noms entre toutes les images et tous les lots.
- Ne recopie pas les dialogues. Ne dis jamais « on voit » ou « sur cette image ».
- Évite les descriptions inutiles de vêtements, couleurs, cadrages et décors.
- Chaque segment doit être assez court pour être synchronisé avec son image.
- {"La première phrase doit accrocher le spectateur à partir d'un événement réellement visible." if batch_start == 0 else "Continue directement le récit sans refaire l'introduction."}
- {"Termine sur une conséquence ou un suspense soutenu par les images." if batch_start + len(group) >= len(images) else "Ne conclus pas l'histoire : le récit continue dans le lot suivant."}
- Écris entre {min_words} et {max_words} mots pour ce lot.
- Retourne uniquement les segments, sans titre, analyse interne ni commentaire."""

            result = None
            used_provider = "gemini" if not FREEMODEL_KEY else "freemodel"
            if FREEMODEL_KEY:
                image_labels = [(first_number + i, path) for i, path in enumerate(group)]
                try:
                    batch_text = await asyncio.to_thread(
                        freemodel_client.analyze_images,
                        FREEMODEL_BASE_URL,
                        FREEMODEL_KEY,
                        FREEMODEL_MODEL,
                        prompt,
                        image_labels,
                    )
                    result = {"freemodel_text": batch_text}
                except Exception as free_error:
                    if not GEMINI_KEY:
                        raise
                    print(
                        f"[AI_FALLBACK] FreeModel indisponible ({type(free_error).__name__}); "
                        "bascule automatique vers Gemini.",
                        flush=True,
                    )
                    await status.edit_text(
                        f"⚠️ FreeModel ne répond pas pour les cases {first_number}–{last_number}. "
                        "Gemini prend automatiquement le relais…"
                    )
                    payload = await asyncio.to_thread(build_gemini_payload, group, prompt, first_number)
                    result = await asyncio.to_thread(ask, payload)
                    used_provider = "gemini"
            else:
                payload = await asyncio.to_thread(build_gemini_payload, group, prompt, first_number)
                result = await asyncio.to_thread(ask, payload)

            if result is None:
                raise RuntimeError("Aucun fournisseur IA n'a répondu.")

            if used_provider == "freemodel":
                batch_text = str(result.get("freemodel_text", "")).strip()
            else:
                batch_text = "".join(
                    part.get("text", "")
                    for part in result["candidates"][0]["content"]["parts"]
                ).strip()
            print(
                f"[AI] Lot {first_number}-{last_number} analysé avec {used_provider}.",
                flush=True,
            )
            if not batch_text:
                raise RuntimeError(f"Le fournisseur IA a renvoyé un lot vide ({first_number}–{last_number}).")
            batch_scripts.append(batch_text)
            previous_story = (previous_story + "\n" + batch_text).strip()
            await status.edit_text(
                f"🤖 Analyse visuelle terminée : {last_number}/{len(images)} cases."
            )

        if s.get("analysis_version", 0) != analysis_version:
            await status.edit_text("⚠️ De nouvelles images sont arrivées pendant l’analyse. Le résultat précédent est ignoré ; l’analyse sera relancée après le dernier envoi.")
            return
        s["script"] = "\n\n".join(batch_scripts).strip()[:MAX_SCRIPT]
        persist_script(s)
        if create_after:
            await status.edit_text("✅ Analyse terminée. Préparation de la voix et du montage…")
            await create_video(update, context)
            return
        await status.edit_text(
            "✅ Analyse et narration prêtes ! Relis le texte.\n\n"
            + s["script"][:3500]
            + "\n\nTu peux modifier le texte avec ✍️ NARRATION.",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("🎬 CRÉER LA VIDÉO", callback_data="make_video")],
                [InlineKeyboardButton("✍️ MODIFIER LA NARRATION", callback_data="edit_story")]
            ])
        )
    except urllib.error.HTTPError as e:
        try:
            raw_error = e.read().decode("utf-8", errors="replace")
            parsed_error = json.loads(raw_error)
            detail = parsed_error.get("error", {}).get("message", raw_error)
        except Exception:
            detail = "Réponse du fournisseur IA illisible."
        await status.edit_text(f"Erreur IA (HTTP {e.code}) : {str(detail)[:500]}")
    except Exception as e:
        await status.edit_text(f"Erreur IA : {type(e).__name__} — {str(e)[:400]}")
    finally:
        ANALYSIS_JOBS.discard(uid)

def make_ass(script, total_seconds, output):
    """Sous-titres karaoke lisibles, bas d'écran, avec surbrillance mot par mot."""
    clean_script = re.sub(r"(?im)^\s*\[IMAGE\s+\d+\]\s*", "", script or "")
    words = re.findall(r"\S+", clean_script.upper()) or ["ANIME RÉVOLUTION"]
    groups = [words[i:i+3] for i in range(0, len(words), 3)]
    weights = [sum(max(2, len(word.strip(".,!?;:"))) for word in group) for group in groups]
    total_weight = max(1, sum(weights))
    cursor = 0.0

    def stamp(value):
        cs = int(max(0, value) * 100)
        h, cs = divmod(cs, 360000)
        m, cs = divmod(cs, 6000)
        sec, cs = divmod(cs, 100)
        return f"{h}:{m:02d}:{sec:02d}.{cs:02d}"

    header = """[Script Info]
ScriptType: v4.00+
PlayResX: 720
PlayResY: 1280
WrapStyle: 2
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,DejaVu Sans,34,&H0000D7FF,&H0000D7FF,&H00000000,&H80000000,-1,0,0,0,100,100,0,0,1,3,1,2,42,42,250,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    rows = []
    for group, weight in zip(groups, weights):
        start = cursor
        span = total_seconds * weight / total_weight
        cursor += span
        karaoke = []
        for word in group:
            clean = word.strip(".,!?;:")
            word_weight = max(2, len(clean))
            word_span = max(0.08, span * word_weight / max(1, weight))
            safe_word = word.replace("{", "").replace("}", "")
            karaoke.append(f"{{\\kf{max(1, int(word_span * 100))}}}{safe_word}")
        rows.append(
            f"Dialogue: 0,{stamp(start)},{stamp(min(total_seconds, cursor))},Default,,0,0,0,,"
            + " ".join(karaoke)
        )
    output.write_text(header + "\n".join(rows) + "\n", encoding="utf-8")


def make_ass_word_timed(word_events, total_seconds, output):
    """Create one subtitle event per spoken word using Edge TTS WordBoundary timestamps."""
    def stamp(value):
        cs = int(max(0, value) * 100)
        h, cs = divmod(cs, 360000)
        m, cs = divmod(cs, 6000)
        sec, cs = divmod(cs, 100)
        return f"{h}:{m:02d}:{sec:02d}.{cs:02d}"

    header = """[Script Info]
ScriptType: v4.00+
PlayResX: 720
PlayResY: 1280
WrapStyle: 2
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,DejaVu Sans,38,&H0000D7FF,&H0000D7FF,&H00000000,&H80000000,-1,0,0,0,100,100,0,0,1,4,1,2,42,42,250,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    rows = []
    for start, end, word in word_events:
        start = max(0.0, min(float(start), total_seconds))
        end = max(start + 0.06, min(float(end), total_seconds))
        clean = re.sub(r"[{}\\\\]", "", str(word)).strip()
        if not clean:
            continue
        rows.append(
            f"Dialogue: 0,{stamp(start)},{stamp(end)},Default,,0,0,0,,"
            + clean.upper()
        )
    if not rows:
        raise RuntimeError("Aucun horodatage de sous-titre exploitable.")
    output.write_text(header + "\n".join(rows) + "\n", encoding="utf-8")


async def make_voice_with_word_boundaries(text, output, voice):
    """Prefer Edge TTS because it returns real word timestamps; fall back safely to existing TTS."""
    import edge_tts

    # Respect the selected gender-specific voice; a generic TTS_EDGE_VOICE
    # environment variable must not silently force every user to a female voice.
    edge_voice = VOICE_FEMALE if voice == "female" else VOICE_MALE
    mp3_path = output.with_name(output.stem + ".boundary.mp3")
    boundaries = []
    try:
        communicator = edge_tts.Communicate(text, edge_voice, rate="+0%", boundary="WordBoundary")
        with mp3_path.open("wb") as handle:
            async for chunk in communicator.stream():
                if chunk["type"] == "audio":
                    handle.write(chunk["data"])
                elif chunk["type"] == "WordBoundary":
                    start = float(chunk.get("offset", 0)) / 10_000_000
                    span = float(chunk.get("duration", 0)) / 10_000_000
                    word = str(chunk.get("text", "")).strip()
                    if word:
                        boundaries.append((start, start + max(0.06, span), word))
        if not boundaries or not mp3_path.is_file() or mp3_path.stat().st_size < 1000:
            raise RuntimeError("Edge TTS n'a pas fourni de repères mot par mot.")
        proc = await asyncio.create_subprocess_exec(
            "ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-threads", "1",
            "-i", str(mp3_path), "-ac", "1", "-ar", "24000", "-c:a", "pcm_s16le",
            str(output), stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE
        )
        _, err = await proc.communicate()
        if proc.returncode or not output.is_file() or output.stat().st_size < 1000:
            raise RuntimeError(err.decode(errors="ignore")[-350:] or "Conversion audio Edge TTS impossible.")
        return boundaries
    finally:
        mp3_path.unlink(missing_ok=True)


async def video_command(update, context):
    """Narrate uploaded manga pages, then render them with cinematic motion."""
    pending = PHOTO_ANALYSIS_TASKS.pop(update.effective_user.id, None)
    if pending and not pending.done():
        pending.cancel()
    if daily_limit_reached(update.effective_user.id, context):
        await reply(update, f"⏳ Limite quotidienne atteinte : {DAILY_VIDEO_LIMIT} vidéos par jour. Reviens demain.")
        return
    s = session(update.effective_user.id)
    if not s["photos"] and not s["videos"]:
        await reply(update, "📸 Envoie d’abord les pages du manga dans l’ordre, puis appuie sur CRÉER VIDÉO.")
        return
    if s["script"]:
        await create_video(update, context)
    else:
        await ai_script(update, context, create_after=True)


async def dashboard_action(update, context):
    query = update.callback_query
    await query.answer()
    action = query.data
    if action == "dash_home":
        await query.message.edit_text(
            "🎬 ANIME RÉVOLUTION AI\nChoisis une fonction :",
            reply_markup=KEYBOARD
        )
        return
    routes = {
        "dash_series": series_list_command, "dash_video": video_command,
        "dash_ai": ai_script, "dash_script": set_script,
        "dash_voice": voice_menu, "dash_music": music_menu,
        "dash_media": media_count, "dash_edit": edit_menu,
        "dash_pdf": create_manga_pdf, "dash_quality": quality_menu,
        "dash_projects": projects, "dash_reset": reset,
        "dash_animation": animation_command,
        "dash_version": version, "dash_help": help_cmd
    }
    fn = routes.get(action)
    if fn:
        await fn(update, context)

async def on_video_choice(update, context):
    query = update.callback_query
    await query.answer()
    if query.data == "edit_story":
        context.user_data["awaiting_script"] = True
        await query.message.reply_text("✍️ Envoie ta narration corrigée, puis appuie sur CRÉER VIDÉO.")
        return
    if context.user_data.pop("custom_script", False) or session(update.effective_user.id)["script"]:
        await create_video(update, context)
    else:
        await ai_script(update, context, create_after=True)

async def make_voice(text, output, voice):
    """Gemini first, then Edge TTS, gTTS, and finally offline espeak-ng."""
    narration = (text or "").strip()
    if not narration:
        raise RuntimeError("La narration est vide : impossible de générer la voix.")

    selected = "Kore" if voice == "female" else "Alnilam"
    failures = []

    # 1) Gemini TTS. Do not retry quota errors: switch immediately to a fallback.
    if GEMINI_KEY and GEMINI_TTS_ENABLED and "gemini" not in TTS_UNAVAILABLE:
        payload = {
            "contents": [{"parts": [{"text": narration}]}],
            "generationConfig": {
                "responseModalities": ["AUDIO"],
                "speechConfig": {"voiceConfig": {"prebuiltVoiceConfig": {"voiceName": selected}}}
            }
        }
        req = urllib.request.Request(
            "https://generativelanguage.googleapis.com/v1beta/models/"
            + os.getenv("GEMINI_TTS_MODEL", "gemini-3.8-flash-tts") + ":generateContent",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json", "x-goog-api-key": GEMINI_KEY},
            method="POST"
        )

        def synthesize():
            try:
                with urllib.request.urlopen(req, timeout=120) as response:
                    return json.loads(response.read().decode("utf-8"))
            except urllib.error.HTTPError as exc:
                raw = exc.read().decode("utf-8", errors="replace")
                try:
                    detail = json.loads(raw).get("error", {}).get("message", raw)
                except Exception:
                    detail = raw
                raise RuntimeError(f"Gemini TTS HTTP {exc.code}: {str(detail)[:350]}") from exc

        try:
            result = await asyncio.to_thread(synthesize)
            parts = result["candidates"][0]["content"]["parts"]
            audio = next(part["inlineData"]["data"] for part in parts if "inlineData" in part)
            audio_bytes = base64.b64decode(audio, validate=True)
            if len(audio_bytes) < 1000:
                raise RuntimeError("Le fichier audio Gemini est vide ou incomplet.")
            output.write_bytes(audio_bytes)
            print(f"[TTS] Gemini voice={selected}, bytes={output.stat().st_size}", flush=True)
            return
        except Exception as exc:
            failures.append("Gemini: " + str(exc)[:220])
            if "429" in str(exc) or "quota" in str(exc).lower():
                TTS_UNAVAILABLE.add("gemini")
                print("[TTS] Quota Gemini épuisé : moteur désactivé pour le reste de cette exécution.", flush=True)
            print(f"[TTS] Gemini indisponible, passage au secours: {str(exc)[:220]}", flush=True)

    async def convert_mp3(mp3_path, label):
        proc = await asyncio.create_subprocess_exec(
            "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
            "-i", str(mp3_path), "-ac", "1", "-ar", "24000",
            "-c:a", "pcm_s16le", str(output),
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.PIPE
        )
        _, err = await proc.communicate()
        if proc.returncode != 0 or not output.exists() or output.stat().st_size < 1000:
            raise RuntimeError(err.decode(errors="ignore")[-300:] or "Conversion audio invalide.")
        print(f"[TTS] {label}, WAV={output.stat().st_size} bytes", flush=True)

    # 2) Edge TTS: natural French voices, independent from the Gemini quota.
    edge_path = output.with_name(output.stem + ".edge.mp3")
    try:
        if "edge" in TTS_UNAVAILABLE:
            raise RuntimeError("Edge TTS déjà indisponible pour cette exécution.")
        import edge_tts
        # Use the explicit male/female setting, not a global override that
        # could force the female voice even when the session is set to male.
        edge_voice = VOICE_FEMALE if voice == "female" else VOICE_MALE
        await edge_tts.Communicate(narration, edge_voice, rate="+0%").save(str(edge_path))
        await convert_mp3(edge_path, "Edge TTS " + edge_voice)
        return
    except Exception as exc:
        failures.append("Edge TTS: " + str(exc)[:180])
        if "403" in str(exc) or "WSServerHandshakeError" in type(exc).__name__:
            TTS_UNAVAILABLE.add("edge")
            print("[TTS] Edge TTS 403 : moteur désactivé pour le reste de cette exécution.", flush=True)
        print(f"[TTS] Edge TTS indisponible: {str(exc)[:180]}", flush=True)
    finally:
        edge_path.unlink(missing_ok=True)

    # 3) gTTS is the network fallback even for female sessions.
    # Its French voice gender is not selectable, so log the limitation instead
    # of aborting the whole video when Gemini quota and Edge are unavailable.
    gtts_path = output.with_name(output.stem + ".gtts.mp3")
    try:
        from gtts import gTTS
        await asyncio.to_thread(gTTS(text=narration, lang="fr", slow=False).save, str(gtts_path))
        await convert_mp3(
            gtts_path,
            "gTTS français (genre non garanti)" if voice == "female" else "gTTS français"
        )
        if voice == "female":
            print("[TTS] Secours gTTS utilisé : voix française disponible, genre féminin non garanti.", flush=True)
        return
    except Exception as exc:
        failures.append("gTTS: " + str(exc)[:180])
        print(f"[TTS] gTTS indisponible: {str(exc)[:180]}", flush=True)
    finally:
        gtts_path.unlink(missing_ok=True)

    # 4) Offline fallback: works without internet or API quota.
    try:
        if shutil.which("espeak-ng") is None:
            raise RuntimeError("espeak-ng introuvable sur le serveur.")
        local_voice = "fr+f3" if voice == "female" else "fr+m3"
        proc = await asyncio.create_subprocess_exec(
            "espeak-ng", "-v", local_voice, "-s", "145", "-p", "38",
            "-a", "170", "-w", str(output), narration,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.PIPE
        )
        _, err = await proc.communicate()
        if proc.returncode or not output.exists() or output.stat().st_size < 1000:
            raise RuntimeError(err.decode(errors="ignore")[-300:] or "espeak-ng n'a pas produit de WAV valide.")
        print(f"[TTS] Secours hors ligne espeak-ng={local_voice}, WAV={output.stat().st_size} bytes", flush=True)
        return
    except Exception as exc:
        failures.append("espeak-ng: " + str(exc)[:180])

    raise RuntimeError(
        "Toutes les voix de secours ont échoué. " + " | ".join(failures)
    )

def split_narration_for_media(script, count):
    """Split the story into ordered voice segments, one per visual."""
    count = max(1, int(count))
    text = (script or "").strip()
    marked = re.split(r"(?im)^\s*\[IMAGE\s+\d+\]\s*", text)
    if len(marked) > 1:
        segments = [part.strip() for part in marked if part.strip()]
        if len(segments) == count:
            return segments
        if segments:
            text = " ".join(segments)
    sentences = [part.strip() for part in re.split(r"(?<=[.!?])\s+", text) if part.strip()]
    if len(sentences) >= count:
        groups, cursor = [], 0
        for index in range(count):
            remaining_groups = count - index
            remaining = len(sentences) - cursor
            if remaining_groups == 1:
                take = remaining
            else:
                target = sum(len(x.split()) for x in sentences[cursor:]) / remaining_groups
                take, words = 0, 0
                while take < remaining - (remaining_groups - 1):
                    words += len(sentences[cursor + take].split())
                    take += 1
                    if words >= target:
                        break
            groups.append(" ".join(sentences[cursor:cursor + take]))
            cursor += take
        return groups
    words = text.split()
    if not words:
        raise RuntimeError("La narration est vide.")
    return [" ".join(words[round(i * len(words) / count):round((i + 1) * len(words) / count)]) or words[-1]
            for i in range(count)]


def with_call_to_action(script):
    """Append the exact Mini Storm subscription outro once, for voice and subtitles."""
    narration = (script or "").strip()
    outro = "Abonne-toi pour la suite sur Mini Storm."
    if re.search(r"\babonne-toi pour la suite sur mini storm[.!]?\s*$", narration, re.IGNORECASE):
        return narration
    # Replace any previous channel outro, including older Mini Storm wording.
    narration = re.sub(
        r"(?:\n\s*){1,2}Abonne[- ]toi\b[^\n]*$",
        "",
        narration,
        flags=re.IGNORECASE,
    ).strip()
    narration = re.sub(
        r"\s+Abonne[- ]toi\b[^.!?\n]*(?:[.!?])?\s*$",
        "",
        narration,
        flags=re.IGNORECASE,
    ).strip()
    return (narration + "\n\n" + outro).strip()

def duration(path):
    out = run("ffprobe","-v","error","-show_entries","format=duration","-of","csv=p=0",str(path))
    return float(out.stdout.decode().strip())


def _format_eta(seconds):
    seconds = max(0, int(seconds))
    minutes, secs = divmod(seconds, 60)
    return f"{minutes} min {secs:02d} s" if minutes else f"{secs} s"


async def run_ffmpeg_with_progress(args, total_seconds, status):
    """Run FFmpeg and report real encoded-time progress to Telegram."""
    command = list(args)
    command[-1:-1] = ["-progress", "pipe:1", "-nostats"]
    started = time.monotonic()
    last_update = 0.0
    last_percent = -5
    encoded_seconds = 0.0
    process = await asyncio.create_subprocess_exec(
        *command, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
    )

    async def collect_stderr():
        return await process.stderr.read()

    stderr_task = asyncio.create_task(collect_stderr())
    try:
        while True:
            raw_line = await process.stdout.readline()
            if not raw_line:
                break
            line = raw_line.decode("utf-8", errors="ignore").strip()
            if line.startswith("out_time_ms="):
                try:
                    # FFmpeg progress protocol reports out_time_ms in microseconds.
                    encoded_seconds = max(0.0, int(line.split("=", 1)[1]) / 1_000_000)
                except (TypeError, ValueError):
                    continue
                percent = min(99, max(0, int(encoded_seconds / max(total_seconds, 0.001) * 100)))
                now = time.monotonic()
                if percent >= last_percent + 5 or now - last_update >= 4:
                    elapsed = now - started
                    remaining = elapsed / (percent / 100) - elapsed if percent > 0 else 0
                    filled = min(10, percent // 10)
                    bar = "█" * filled + "░" * (10 - filled)
                    eta = f"\n⏱️ Temps restant estimé : {_format_eta(remaining)}" if percent >= 3 else "\n⏱️ Calcul du temps restant…"
                    try:
                        await status.edit_text(f"🎥 Export MP4 final…\n[{bar}] {percent}%{eta}")
                        last_update, last_percent = now, percent
                    except Exception as status_error:
                        print(f"[FFMPEG_PROGRESS] Mise à jour Telegram ignorée: {status_error}", flush=True)
            elif line == "progress=end":
                break
        return_code = await process.wait()
        stderr = await stderr_task
        return return_code, stderr.decode("utf-8", errors="ignore"), encoded_seconds
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()
        if not stderr_task.done():
            stderr_task.cancel()
            await asyncio.gather(stderr_task, return_exceptions=True)


async def create_video(update, context):
    uid = update.effective_user.id
    s = session(uid)
    if daily_limit_reached(uid, context):
        await reply(update, f"⏳ Limite quotidienne atteinte : {DAILY_VIDEO_LIMIT} vidéos par jour. Reviens demain.")
        return
    if ACTIVE_JOBS:
        await reply(update, "⏳ Une création est déjà en cours sur le serveur. Attends sa fin.")
        return
    if not s["photos"] and not s["videos"]:
        await reply(update, "Envoie des photos ou une vidéo avant de créer.")
        return
    if not s["script"]:
        await reply(update, "Il manque la narration. Utilise /texte ou 🤖 ANALYSE IA.")
        return
    vague_labels = studio_quality.find_appearance_labels(s["script"])
    if vague_labels:
        examples = ", ".join(vague_labels[:3])
        await reply(
            update,
            "⚠️ La narration contient encore des descriptions vagues de personnages : "
            + examples
            + ". Remplace-les par leurs vrais noms dans ✍️ NARRATION, ou reformule sans décrire leur apparence, puis relance la vidéo."
        )
        return
    admin_test_render = has_admin_test_bypass(uid, context)
    if admin_test_render:
        context.user_data.pop("admin_test_bypass_until", None)
        print("[ADMIN_TEST] Test rendu : quota quotidien non consommé.", flush=True)
    ACTIVE_JOBS.add(uid)
    TTS_UNAVAILABLE.clear()  # Réévaluer les moteurs au début de chaque nouvelle vidéo.
    status = None
    work = None
    stage = "initialisation"
    try:
        # Le verrou est toujours libéré, même si Telegram refuse le message initial
        # ou si la création du dossier temporaire échoue.
        status = await update.effective_message.reply_text(
            "🎬 ANIME RÉVOLUTION — ULTIMATE STUDIO\n"
            "⏳ Démarrage du montage automatique…\n"
            "Analyse, narration, voix, sous-titres, effets visuels, musique et export MP4.\n"
            "Une seule tâche à la fois pour protéger la mémoire du serveur."
        )
        work = Path(tempfile.mkdtemp(prefix="animev3_"))
        inputs = []
        clips = []
        # Moteur de montage dédié : préparation des images + encodage FFmpeg léger.
        target_w, target_h = (720,1280) if s["quality"] == "720" else (1080,1920)
        engine = video_engine.VideoEngine(work, width=target_w, height=target_h, fps=30, zoom=0.025)
        await asyncio.to_thread(prepare_manga_panels, s)
        media = s["photos"] + s["videos"]
        # Contrôler tous les fichiers avant de générer les clips : un MP4 sans
        # index moov (upload interrompu) ne doit plus faire échouer tout le rendu.
        valid_media = []
        rejected_media = []
        for src in media:
            try:
                if src.suffix.lower() in {".mp4", ".mov", ".mkv", ".webm"}:
                    await engine.validate_video(src)
                else:
                    engine.validate_image(src)
                valid_media.append(src)
            except Exception as media_error:
                rejected_media.append((src, str(media_error)[:180]))
                print(
                    f"[MEDIA_CHECK] Média ignoré: {src} — {type(media_error).__name__}: {media_error}",
                    flush=True
                )
        if rejected_media:
            names = "\n".join(f"• {path.name}" for path, _ in rejected_media[:8])
            extra = f"\n… et {len(rejected_media)-8} autre(s)" if len(rejected_media) > 8 else ""
            await status.edit_text(
                "⚠️ Certains fichiers sont incomplets ou illisibles et seront ignorés :\n"
                + names + extra + "\n\nRenvoyez ces fichiers si vous souhaitez les inclure. "
                "Les originaux restent conservés sur le serveur."
            )
        media = valid_media
        if not media:
            raise RuntimeError(
                "Aucune image ou vidéo valide à monter. Renvoyez les médias : "
                "le fichier endommagé n'a pas été supprimé."
            )
        # Ne consommer la synthèse vocale qu'après validation des fichiers.
        voice = work / "voice.wav"
        stage = "synchronisation de la narration par image"
        spoken_script = with_call_to_action(s["script"])
        narration_segments = split_narration_for_media(spoken_script, len(media))
        voice_parts, media_durations = [], []
        word_events, subtitle_offset = [], 0.0
        use_word_boundaries = True
        for segment_index, segment_text in enumerate(narration_segments):
            if segment_index % 3 == 0 or segment_index == len(narration_segments) - 1:
                await status.edit_text(f"🎙️ Génération de la narration : {segment_index+1}/{len(narration_segments)} segments…")
            raw_voice = work / f"voice_raw_{segment_index:03d}.wav"
            clean_voice = work / f"voice_{segment_index:03d}.wav"
            boundaries = []
            if use_word_boundaries:
                try:
                    boundaries = await make_voice_with_word_boundaries(segment_text, raw_voice, s["voice"])
                except Exception as boundary_error:
                    use_word_boundaries = False
                    if "403" in str(boundary_error) or "WSServerHandshakeError" in type(boundary_error).__name__:
                        TTS_UNAVAILABLE.add("edge")
                    print(f"[TTS_BOUNDARIES] Repères Edge TTS indisponibles, retour au moteur vocal existant : {type(boundary_error).__name__}: {boundary_error}", flush=True)
                    await make_voice(segment_text, raw_voice, s["voice"])
            else:
                await make_voice(segment_text, raw_voice, s["voice"])
            normalize = await asyncio.create_subprocess_exec(
                "ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-threads", "1",
                "-i", str(raw_voice), "-ac", "1", "-ar", "24000", "-c:a", "pcm_s16le",
                str(clean_voice), stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE
            )
            _, normalize_error = await normalize.communicate()
            if normalize.returncode or not clean_voice.is_file():
                raise RuntimeError("Normalisation audio impossible : " + normalize_error.decode(errors="ignore")[-350:])
            segment_duration = duration(clean_voice)
            media_durations.append(segment_duration)
            voice_parts.append(clean_voice)
            if boundaries:
                for word_start, word_end, word in boundaries:
                    word_events.append((
                        subtitle_offset + word_start,
                        subtitle_offset + word_end,
                        word
                    ))
            subtitle_offset += segment_duration
        voice_concat = work / "voice_list.txt"
        voice_concat.write_text("".join(f"file '{part.as_posix()}'\n" for part in voice_parts), encoding="utf-8")
        concat_voice = await asyncio.create_subprocess_exec(
            "ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-threads", "1",
            "-f", "concat", "-safe", "0", "-i", str(voice_concat), "-c:a", "pcm_s16le",
            str(voice), stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE
        )
        _, concat_error = await concat_voice.communicate()
        if concat_voice.returncode or not voice.is_file():
            raise RuntimeError("Assemblage de la voix impossible : " + concat_error.decode(errors="ignore")[-350:])
        voice_seconds = duration(voice)
        if voice_seconds > MAX_VIDEO_SECONDS:
            raise RuntimeError(f"narration trop longue ({voice_seconds/60:.1f} min). Limite : {MAX_VIDEO_SECONDS/60:.0f} min.")
        for i, src in enumerate(media):
            per = max(0.1, media_durations[i])
            stage = f"encodage du média {i+1}/{len(media)}"
            clip = work / f"part_{i:03d}.mp4"
            if src.suffix.lower() in {".mp4",".mov",".mkv",".webm"}:
                cmd = engine.video_command(src, per, clip)
            else:
                cmd = engine.image_command(src, i, per, clip, motion_hint=narration_segments[i])
            await engine.run(cmd, f"média {i+1}/{len(media)}")
            clips.append(clip)
            await status.edit_text(f"🎞️ Montage : {i+1}/{len(media)} éléments traités…")
        stage = "assemblage des séquences"
        await status.edit_text("🎞️ Narration prête. Assemblage des séquences vidéo…")
        concat = work / "list.txt"
        concat.write_text("".join(f"file '{p.as_posix()}'\n" for p in clips))
        joined = work / "joined.mp4"
        p = await asyncio.create_subprocess_exec("ffmpeg","-y","-threads","1","-f","concat","-safe","0","-i",str(concat),"-c","copy",str(joined),stdout=asyncio.subprocess.DEVNULL,stderr=asyncio.subprocess.PIPE)
        _, err = await p.communicate()
        if p.returncode:
            code = p.returncode
            detail = err.decode(errors="ignore")[-900:].strip()
            reason = " — processus tué (SIGKILL), possible limite mémoire/ressources de l'hébergeur" if code == -9 else ""
            raise RuntimeError(f"FFmpeg assemblage — code {code}{reason}: " + (detail or "aucun détail FFmpeg"))
        stage = "préparation des sous-titres et de la vidéo finale"
        await status.edit_text("🎬 Séquences assemblées. Préparation des sous-titres et de la musique…")
        output = work / "anime_revolution_v5.mp4"
        subtitle_file = work / "captions.ass"
        if use_word_boundaries and word_events:
            make_ass_word_timed(word_events, voice_seconds, subtitle_file)
        else:
            make_ass(spoken_script, voice_seconds, subtitle_file)
        outro_start = max(0.0, voice_seconds - 3.8)
        enable_outro = f"gte(t,{outro_start:.3f})"
        # Reference-inspired end card: black background, red subscribe pill and Mini Storm identity.
        end_card = (
            f"drawbox=x=0:y=0:w=iw:h=ih:color=black:t=fill:enable='{enable_outro}',"
            f"drawtext=font='DejaVu Sans':text='MINI STORM':fontcolor=white:fontsize=58:"
            f"borderw=2:bordercolor=black:x=(w-text_w)/2:y=h*0.34:enable='{enable_outro}',"
            f"drawbox=x=(w-430)/2:y=h*0.49:w=430:h=92:color=0xE62117:t=fill:enable='{enable_outro}',"
            f"drawtext=font='DejaVu Sans':text='ABONNE-TOI':fontcolor=white:fontsize=40:"
            f"x=(w-text_w)/2:y=h*0.49+20:enable='{enable_outro}',"
            f"drawtext=font='DejaVu Sans':text='LIKE  •  PARTAGE':fontcolor=white:fontsize=30:"
            f"borderw=1:bordercolor=black:x=(w-text_w)/2:y=h*0.66:enable='{enable_outro}'"
        )
        subtitle_filter = end_card + ",ass=" + str(subtitle_file).replace("\\", "/").replace(":", "\\:")
        # Small Mini Storm creator mark remains visible over manga panels, not over the end card.
        subtitle_filter += (
            f",drawtext=font='DejaVu Sans':text='MINI STORM':fontcolor=white:fontsize=27:"
            f"borderw=3:bordercolor=black:shadowcolor=black@0.65:shadowx=2:shadowy=2:"
            f"x=24:y=h-112:enable='lt(t,{outro_start:.3f})'"
        )
        # Une musique importée par l'utilisateur reste prioritaire.
        # Sinon, le moteur compose une piste originale selon l'ambiance du récit.
        if s["music"] and Path(s["music"]).is_file():
            music_path = Path(s["music"])
            music_mood = "piste personnelle"
        else:
            music_path = work / "background_music.wav"
            scene_boundaries = []
            scene_cursor = 0.0
            for scene_seconds in media_durations[:-1]:
                scene_cursor += float(scene_seconds)
                scene_boundaries.append(scene_cursor)
            music_mood, music_cmd = music_engine.build_music_command(
                spoken_script, voice_seconds, music_path, scene_boundaries
            )
            made = await asyncio.create_subprocess_exec(
                *music_cmd, stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.PIPE
            )
            _, music_err = await made.communicate()
            if made.returncode or not music_path.is_file():
                raise RuntimeError(
                    "Création de la musique automatique impossible : "
                    + music_err.decode(errors="ignore")[-500:]
                )
        print(
            f"[MUSIC_ENGINE] Ambiance sélectionnée : {music_mood}; "
            f"durée={voice_seconds:.2f}s; musique synchronisée à la narration.",
            flush=True,
        )
        # La musique est calée sur la durée de la narration et automatiquement
        # atténuée dès que la voix parle (sidechain), puis remontée dans les pauses.
        audio_mix = audio_engine.build_audio_filter(voice_seconds, sidechain=True)
        args = ["ffmpeg","-y","-threads","1","-filter_threads","1","-filter_complex_threads","1","-i",str(joined),"-i",str(voice),"-i",str(music_path)]
        args += ["-filter_complex",audio_mix,"-map","0:v","-map","[a]"]
        # Les clips couvrent déjà la durée de la narration : éviter tpad, inutile et coûteux en ressources.
        args += ["-vf", subtitle_filter, "-t", f"{voice_seconds:.3f}", "-r", "30", "-shortest", "-c:v", "libx264", "-threads", "1", "-preset", "ultrafast", "-x264-params", "threads=1:lookahead-threads=0:sync-lookahead=0:bframes=0:ref=1:rc-lookahead=0", "-crf", "30", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "96k", "-movflags", "+faststart", str(output)]
        await status.edit_text("🎥 Export MP4 final…\n[░░░░░░░░░░] 0%\n⏱️ Calcul du temps restant…")
        final_returncode, details, encoded_seconds = await run_ffmpeg_with_progress(
            args, voice_seconds, status
        )
        if final_returncode:
            lowered = details.lower()
            audio_graph_failed = any(marker in lowered for marker in (
                "sidechaincompress", "stream specifier", "matches no streams",
                "error initializing filter", "cannot find a matching stream"
            ))
            if audio_graph_failed:
                print("[FFMPEG_FINAL] Échec du mixage avec sidechain ; nouvel essai avec mixage simple.", flush=True)
                fallback_mix = audio_engine.build_audio_filter(voice_seconds, sidechain=False)
                fallback_args = list(args)
                fallback_args[fallback_args.index(audio_mix)] = fallback_mix
                retry_code, retry_details, encoded_seconds = await run_ffmpeg_with_progress(
                    fallback_args, voice_seconds, status
                )
                if retry_code:
                    details = retry_details
                    print("[FFMPEG_FINAL_ERROR] " + details[-6000:], flush=True)
                    raise RuntimeError(
                        f"FFmpeg final + mixage de secours (code {retry_code}) : "
                        + (details[-2200:].strip() or "aucun détail FFmpeg")
                    )
                print("[FFMPEG_FINAL] Export de secours réussi avec voix + musique.", flush=True)
            else:
                print("[FFMPEG_FINAL_ERROR] " + details[-6000:], flush=True)
                excerpt = details[:900] + ("\\n...\\n" if len(details) > 1500 else "") + details[-1200:]
                reason = " — processus tué (SIGKILL), possible limite mémoire/ressources de l'hébergeur" if final_returncode == -9 else ""
                raise RuntimeError(f"FFmpeg final (code {final_returncode}){reason} : " + (excerpt[-1500:] or "aucun détail FFmpeg"))
        stage = "contrôle qualité du MP4 final"
        quality = await engine.validate_output(output, expected_duration=voice_seconds)
        await status.edit_text("🎥 Export MP4 terminé : 100%\n✅ Contrôle qualité réussi. Préparation de l’envoi…")
        print(
            f"[STUDIO_QC] MP4 validé : {quality['width']}x{quality['height']} "
            f"| {quality['duration']:.1f}s | vidéo={quality['video_codec']} "
            f"| audio={quality['audio_codec']} | {quality['size_bytes'] / (1024 * 1024):.2f} Mo",
            flush=True,
        )
        # Count a completed render even if Telegram later has an upload problem.
        if not admin_test_render:
            record_video_creation(uid)
        stage = "enregistrement et envoi de la vidéo"
        final = s["folder"] / output.name
        shutil.copy2(output, final)
        await mirror_to_supabase(uid, final, "output")
        with sqlite3.connect(DB) as con:
            con.execute("INSERT INTO projects(user_id,title,output_path,status) VALUES(?,?,?,?)",(uid,output.name,str(final),"done"))
        pending_series = s.pop("series_pending", None)
        if pending_series:
            series_engine.save_series(DB, uid, pending_series["title"], pending_series["part"], pending_series["checkpoint"])
            s["photos"] = pending_series["old_photos"]
            s["script"] = pending_series["old_script"]
            persist_script(s)

        if final.stat().st_size > 49 * 1024 * 1024:
            await status.edit_text("Vidéo créée, mais trop volumineuse pour l'envoi Telegram. Elle est enregistrée dans tes projets sur le serveur.")
            return
        stage = "envoi de la vidéo sur Telegram"
        size_mb = final.stat().st_size / (1024 * 1024)
        print(f"[TELEGRAM_UPLOAD] Début envoi: {final.name}, {size_mb:.2f} Mo", flush=True)
        # Envoi direct : ne pas afficher de message intermédiaire « vidéo créée ».
        try:
            # L'envoi d'un MP4 de 30–49 Mo peut être lent sur un hébergement mutualisé.
            # Ne pas envelopper l'upload dans asyncio.wait_for : l'annulation peut
            # attendre la fermeture du flux HTTP et laisser le statut bloqué.
            with final.open("rb") as video_file:
                await update.effective_message.reply_video(
                    video_file, supports_streaming=True,
                    caption="🎬 Mini Storm" + (
                        f" — {len(rejected_media)} média(s) illisible(s) ignoré(s)"
                        if rejected_media else ""
                    ),
                    read_timeout=300, write_timeout=1800, connect_timeout=60, pool_timeout=90
                )
        except Exception as upload_error:
            print(
                f"[TELEGRAM_UPLOAD] Échec après tentative: {type(upload_error).__name__}: {upload_error}",
                flush=True
            )
            raise RuntimeError(
                "Échec de l'envoi Telegram. La vidéo reste sauvegardée sur le serveur. "
                f"Détail : {type(upload_error).__name__}: {str(upload_error)[:350]}"
            ) from upload_error
        print(f"[TELEGRAM_UPLOAD] Envoi terminé: {final.name}", flush=True)

        # Après un envoi réussi, effacer les médias et le texte de la session.
        # L'export final reste dans le dossier utilisateur pour « DERNIÈRE VIDÉO ».
        cleanup_media = list(dict.fromkeys(
            list(s.get("source_photos", [])) + list(s.get("photos", [])) + list(s.get("videos", []))
        ))
        for source_file in cleanup_media:
            try:
                Path(source_file).unlink(missing_ok=True)
            except OSError as cleanup_error:
                print(f"[SESSION_CLEANUP] {source_file}: {cleanup_error}", flush=True)
        music_file = s.get("music")
        if music_file:
            try:
                Path(music_file).unlink(missing_ok=True)
            except OSError as cleanup_error:
                print(f"[SESSION_CLEANUP] musique: {cleanup_error}", flush=True)
        try:
            (s["folder"] / "narration.txt").unlink(missing_ok=True)
        except OSError as cleanup_error:
            print(f"[SESSION_CLEANUP] narration: {cleanup_error}", flush=True)
        s["photos"] = []
        s["source_photos"] = []
        s["panels_ready"] = False
        s["videos"] = []
        s["music"] = None
        s["script"] = ""
        s.pop("series_pending", None)

        if rejected_media:
            skipped = ", ".join(path.name for path, _ in rejected_media[:5])
            await status.edit_text(
                f"✅ Vidéo terminée et envoyée !\n⚠️ Médias ignorés : {skipped}. "
                "Renvoyez-les si vous souhaitez les inclure."
            )
        else:
            await status.edit_text("✅ Vidéo terminée et envoyée !")
    except Exception as e:
        pending_series = s.pop("series_pending", None)
        if pending_series:
            s["photos"] = pending_series.get("old_photos", [])
            s["script"] = pending_series.get("old_script", "")
            persist_script(s)
        print(f"[VIDEO] Échec à l’étape {stage}: {type(e).__name__}: {e}", flush=True)
        if status is not None:
            try:
                await status.edit_text("❌ Échec du montage : " + str(e)[:700])
            except Exception:
                pass
    finally:
        if work is not None:
            shutil.rmtree(work, ignore_errors=True)
        ACTIVE_JOBS.discard(uid)

EDIT_KEYBOARD = ReplyKeyboardMarkup(
    [["✨ Luminosité +", "🎨 Contraste +"], ["🌈 Saturation +", "🐢 Ralentir"],
     ["⚡ Accélérer", "🔇 Sans son"], ["🔄 Rotation", "📱 Format vertical"],
     ["✂️ Couper début/fin", "↩️ Retour"]], resize_keyboard=True, is_persistent=True)

async def edit_menu(update, context):
    if not session(update.effective_user.id)["videos"]:
        await reply(update, "Envoie d’abord une vidéo pour ouvrir le studio de montage.")
        return
    await update.effective_message.reply_text("✂️ STUDIO DE MONTAGE — choisis une modification. La vidéo originale reste intacte.", reply_markup=EDIT_KEYBOARD)

async def select_edit_action(update, context):
    choice = (update.message.text or "").strip()
    s = session(update.effective_user.id)
    if not s["videos"]:
        await reply(update, "Envoie d’abord une vidéo.")
        return
    if choice == "✂️ Couper début/fin":
        context.user_data["awaiting_trim"] = True
        await reply(update, "Envoie le début et la fin en secondes. Exemple : 5 32")
        return
    specs = {
        "✨ Luminosité +": ("eq=brightness=0.08", "luminosite", None),
        "🎨 Contraste +": ("eq=contrast=1.20", "contraste", None),
        "🌈 Saturation +": ("eq=saturation=1.35", "saturation", None),
        "🐢 Ralentir": ("setpts=1.5*PTS", "ralenti", "atempo=0.6667"),
        "⚡ Accélérer": ("setpts=0.75*PTS", "accelere", "atempo=1.3333"),
        "🔄 Rotation": ("transpose=1", "rotation", None),
        "📱 Format vertical": ("crop=ih*9/16:ih,scale=720:1280", "vertical", None),
        "🔇 Sans son": (None, "sans_son", None),
    }
    if choice not in specs:
        await edit_menu(update, context)
        return
    vf, tag, af = specs[choice]
    uid = update.effective_user.id
    if ACTIVE_JOBS:
        await reply(update, "Un traitement est déjà en cours sur le serveur.")
        return
    ACTIVE_JOBS.add(uid)
    status = await update.effective_message.reply_text("⏳ Modification vidéo en cours…")
    out = s["folder"] / ("video_" + tag + ".mp4")
    try:
        args = ["ffmpeg", "-y", "-i", str(s["videos"][-1])]
        if vf: args += ["-vf", vf]
        if choice == "🔇 Sans son": args += ["-an"]
        else: args += ["-af", af or "anull", "-c:a", "aac", "-b:a", "96k"]
        args += ["-c:v", "libx264", "-preset", "ultrafast", "-crf", "29", "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(out)]
        p = await asyncio.create_subprocess_exec(*args, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE)
        _, err = await p.communicate()
        if p.returncode: raise RuntimeError(err.decode(errors="ignore")[-450:])
        await mirror_to_supabase(uid, out, "output")
        await status.edit_text("✅ Vidéo modifiée !")
        if out.stat().st_size < 49 * 1024 * 1024:
            with out.open("rb") as vf: await update.effective_message.reply_video(vf, supports_streaming=True, caption="Anime Révolution AI — " + tag)
        else: await status.edit_text("Vidéo modifiée et enregistrée sur le serveur, mais trop volumineuse pour Telegram.")
    except Exception as e: await status.edit_text("❌ Erreur montage : " + str(e)[:450])
    finally: ACTIVE_JOBS.discard(uid)

async def trim_video(update, context, value):
    s = session(update.effective_user.id)
    try:
        start_s, end_s = [float(x.replace(",", ".")) for x in value.split()[:2]]
        if start_s < 0 or end_s <= start_s: raise ValueError()
    except Exception:
        await reply(update, "Valeurs invalides. Exemple : 5 32")
        return
    uid = update.effective_user.id
    if ACTIVE_JOBS: await reply(update, "Un traitement est déjà en cours sur le serveur."); return
    ACTIVE_JOBS.add(uid)
    status = await update.effective_message.reply_text("✂️ Découpage en cours…")
    out = s["folder"] / "video_decoupee.mp4"
    try:
        p = await asyncio.create_subprocess_exec("ffmpeg", "-y", "-ss", str(start_s), "-to", str(end_s), "-i", str(s["videos"][-1]), "-c:v", "libx264", "-preset", "ultrafast", "-crf", "29", "-c:a", "aac", "-b:a", "96k", str(out), stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE)
        _, err = await p.communicate()
        if p.returncode: raise RuntimeError(err.decode(errors="ignore")[-450:])
        await mirror_to_supabase(uid, out, "output")
        await status.edit_text("✅ Découpage terminé !")
        if out.stat().st_size < 49 * 1024 * 1024:
            with out.open("rb") as vf: await update.effective_message.reply_video(vf, supports_streaming=True, caption="Vidéo découpée — Anime Révolution AI")
        else: await status.edit_text("Vidéo découpée et enregistrée sur le serveur.")
    except Exception as e: await status.edit_text("❌ Erreur découpage : " + str(e)[:450])
    finally: ACTIVE_JOBS.discard(uid)
async def resend_last_video(update, context):
    """Resend the latest completed MP4 without rebuilding it."""
    uid = update.effective_user.id
    with sqlite3.connect(DB) as con:
        row = con.execute(
            "SELECT output_path,title FROM projects WHERE user_id=? AND status='done' ORDER BY id DESC LIMIT 1",
            (uid,)
        ).fetchone()
    if not row:
        await reply(update, "Aucune vidéo terminée à renvoyer. Crée d'abord une vidéo avec /video.")
        return
    path = Path(row[0])
    if not path.is_file():
        await reply(update, "La dernière vidéo n'est plus présente sur le serveur. Il faudra la recréer.")
        return
    size_mb = path.stat().st_size / (1024 * 1024)
    if size_mb > 49:
        await reply(update, f"Cette vidéo fait {size_mb:.1f} Mo, au-dessus de la limite Telegram de 49 Mo.")
        return
    status = await update.effective_message.reply_text(f"📤 Renvoi de la vidéo ({size_mb:.1f} Mo)…")
    try:
        with path.open("rb") as video_file:
            # Même délai long que l'envoi principal : ne pas annuler un upload lent.
            await update.effective_message.reply_video(
                video_file, supports_streaming=True,
                caption="🎬 Anime Révolution AI — vidéo renvoyée",
                read_timeout=300, write_timeout=1800, connect_timeout=60, pool_timeout=90
            )
        await status.edit_text("✅ Vidéo renvoyée avec succès !")
    except Exception as exc:
        await status.edit_text("❌ Renvoi impossible : " + str(exc)[:450])


async def projects(update, context):
    with sqlite3.connect(DB) as con:
        rows = con.execute("SELECT id,title,status FROM projects WHERE user_id=? ORDER BY id DESC LIMIT 10",(update.effective_user.id,)).fetchall()
    await reply(update, "📁 Tes derniers projets :\n" + ("\n".join(f"#{r[0]} — {r[1]} ({r[2]})" for r in rows) if rows else "Aucun projet terminé."))

async def delete_session(update, context):
    """Delete the user's temporary working session without touching completed exports."""
    uid = update.effective_user.id
    if uid in ACTIVE_JOBS:
        await reply(update, "⏳ Une création est en cours. Attends sa fin avant de supprimer la session.")
        return

    old = SESSIONS.pop(uid, None)
    folder = (old or {}).get("folder", DATA / "users" / str(uid))
    removed = 0

    # Remove only temporary inputs and intermediate files. Keep completed MP4 exports.
    patterns = ("photo_*.jpg", "panel_*.jpg", "video_*.mp4", "video_*.mov",
                "video_*.mkv", "video_*.webm", "background_audio", "narration.txt")
    candidates = set()
    if old:
        candidates.update(old.get("source_photos", []))
        candidates.update(old.get("photos", []))
        candidates.update(old.get("videos", []))
        if old.get("music"):
            candidates.add(old["music"])
    for pattern in patterns:
        candidates.update(folder.glob(pattern))

    for item in candidates:
        try:
            path = Path(item)
            if path.is_file():
                path.unlink()
                removed += 1
        except OSError as exc:
            print(f"[SESSION_DELETE] Suppression impossible: {type(exc).__name__}", flush=True)

    await reply(
        update,
        f"🗑️ Session supprimée : {removed} fichier(s) temporaire(s) effacé(s). "
        "Les vidéos finales déjà exportées et les sauvegardes Supabase ne sont pas supprimées."
    )


async def reset(update, context):
    # Le bouton « nouveau récap » réutilise la même suppression de session.
    await delete_session(update, context)

async def version(update, context):
    await reply(update, "Anime Révolution AI — Ultimate Studio\nMontage automatique intégré à 🎬 CRÉER LA VIDÉO : FFmpeg, cadrage vertical, zoom fluide, voix, sous-titres, musique et contrôle qualité.")

def cleanup_expired_videos():
    """Delete local completed MP4 exports two hours after their creation."""
    cutoff_rows = []
    with sqlite3.connect(DB) as con:
        cutoff_rows = con.execute(
            "SELECT id, output_path FROM projects "
            "WHERE status='done' AND datetime(created_at) <= datetime('now', '-2 hours')"
        ).fetchall()
        for project_id, output_path in cutoff_rows:
            try:
                path = Path(output_path)
                # Only remove exports stored inside this bot's data directory.
                if path.is_file() and path.resolve().is_relative_to(DATA.resolve()):
                    path.unlink()
            except (OSError, ValueError) as exc:
                print(f"[AUTO_CLEANUP] Export #{project_id}: {type(exc).__name__}", flush=True)
            con.execute("DELETE FROM projects WHERE id=?", (project_id,))
    if cutoff_rows:
        print(f"[AUTO_CLEANUP] {len(cutoff_rows)} export(s) local(aux) expiré(s) supprimé(s) après 2 h.", flush=True)
    return len(cutoff_rows)


async def expired_video_cleanup_loop():
    """Run a lightweight local-export cleanup every ten minutes."""
    while True:
        await asyncio.sleep(600)
        try:
            await asyncio.to_thread(cleanup_expired_videos)
        except Exception as exc:
            print(f"[AUTO_CLEANUP] Erreur: {type(exc).__name__}: {exc}", flush=True)


async def post_init(app):
    db_init()
    # Supprimer immédiatement les exports déjà expirés, puis vérifier toutes les 10 minutes.
    await asyncio.to_thread(cleanup_expired_videos)
    app.create_task(expired_video_cleanup_loop(), name="expired-video-cleanup")
    # Initialiser les tables de progression des séries et les limites quotidiennes.
    series_engine.init(DB)
    commands = [
        ("start", "🎬 Ouvrir le studio"),
        ("aide", "📚 Guide et commandes"),
        ("video", "🎞️ Lancer le rendu vidéo"),
        ("quota", "📊 Consulter le quota du jour"),
        ("renvoyer", "📤 Renvoyer le dernier MP4"),
        ("reset", "♻️ Préparer un nouveau récap"),
        ("supprimer_session", "🗑️ Effacer les fichiers temporaires"),
        ("manga", "📖 Créer un récap manga"),
        ("continue", "⏩ Continuer le dernier manga"),
        ("series", "📚 Voir les séries suivies"),
        ("analyse", "🧠 Analyser les pages"),
        ("texte", "✍️ Modifier la narration"),
        ("voix", "🎙️ Choisir la voix"),
        ("qualite", "⚙️ Régler la qualité vidéo"),
        ("musique", "🎵 Ajouter ta musique"),
        ("animation", "✨ Créer un motion-comic"),
        ("medias", "🖼️ Voir les médias reçus"),
        ("projets", "🗂️ Historique des projets"),
        ("promo", "📣 Outils de promotion"),
        ("id", "🆔 Afficher ton identifiant"),
        ("testvideo", "🧪 Test admin uniquement"),
    ]
    await app.bot.set_my_commands([BotCommand(name, description) for name, description in commands])
    if promo_engine.is_configured():
        app.create_task(promo_engine.daily_loop(app.bot), name="promo-daily-loop")

def main():
    if not TOKEN:
        raise SystemExit("TELEGRAM_BOT_TOKEN manquant dans les variables d'environnement.")
    for binary in ("ffmpeg","ffprobe"):
        if shutil.which(binary) is None:
            raise SystemExit(f"{binary} introuvable : installe FFmpeg sur l'hébergement.")
    # Les délais par défaut de Telegram sont trop courts pour téléverser une vidéo.
    # On garde un délai normal pour le polling et un délai long pour les médias.
    telegram_request = HTTPXRequest(
        connection_pool_size=8, connect_timeout=30, read_timeout=180,
        write_timeout=1800, media_write_timeout=1800, pool_timeout=60
    )
    polling_request = HTTPXRequest(
        connection_pool_size=2, connect_timeout=30, read_timeout=60,
        write_timeout=30, pool_timeout=30
    )
    app = (
        Application.builder().token(TOKEN)
        .request(telegram_request).get_updates_request(polling_request)
        .post_init(post_init).build()
    )
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("aide", help_cmd))
    app.add_handler(CommandHandler("video", video_command))
    app.add_handler(CommandHandler("id", show_telegram_id))
    app.add_handler(CommandHandler("quota", quota_command))
    app.add_handler(CommandHandler("testvideo", admin_test_video))
    app.add_handler(CommandHandler("renvoyer", resend_last_video))
    app.add_handler(CommandHandler("reset", reset))
    app.add_handler(CommandHandler("supprimer_session", delete_session))
    app.add_handler(CommandHandler("promo", promo_menu))
    app.add_handler(CommandHandler("manga", manga_command))
    app.add_handler(CommandHandler("continue", continue_command))
    app.add_handler(CommandHandler("series", series_list_command))
    app.add_handler(CommandHandler("animation", animation_command))
    app.add_handler(CommandHandler("analyse", ai_script))
    app.add_handler(CommandHandler("texte", set_script))
    app.add_handler(CommandHandler("voix", voice_menu))
    app.add_handler(CommandHandler("qualite", quality_menu))
    app.add_handler(CommandHandler("musique", music_menu))
    app.add_handler(CommandHandler("medias", media_count))
    app.add_handler(CommandHandler("projets", projects))
    app.add_handler(CallbackQueryHandler(on_video_choice, pattern="^(make_video|edit_story)$"))
    app.add_handler(MessageHandler(filters.PHOTO, receive_photo))
    app.add_handler(MessageHandler(filters.VIDEO, receive_video))
    app.add_handler(MessageHandler(filters.AUDIO | filters.VOICE, receive_audio))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, receive_text))
    print("Anime Révolution AI — analyse FreeModel/Gemini, narration et montage démarrés.")
    # Python 3.14 no longer creates a default event loop implicitly.
    # python-telegram-bot 21.10 expects one when run_polling() starts.
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        app.run_polling(drop_pending_updates=True)
    finally:
        if not loop.is_closed():
            loop.close()

if __name__ == "__main__":
    main()
