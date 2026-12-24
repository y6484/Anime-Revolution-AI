import asyncio
import base64
import json
import re
import os
import shutil
import sqlite3
import subprocess
import signal
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

from telegram import BotCommand, ReplyKeyboardMarkup, ReplyKeyboardRemove, Update, InlineKeyboardMarkup, InlineKeyboardButton
from telegram.ext import Application, CommandHandler, ContextTypes, MessageHandler, CallbackQueryHandler, filters
from telegram.request import HTTPXRequest
import supabase_backend as cloud
import series_engine
import video_engine
import animation_engine

TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
GEMINI_KEY = os.getenv("GEMINI_API_KEY")
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite")
GEMINI_IMAGE_MODEL = os.getenv("GEMINI_IMAGE_MODEL", "gemini-3.1-flash-image")
DATA = Path(os.getenv("DATA_DIR", "./data"))
MAX_PHOTOS = int(os.getenv("MAX_PHOTOS", "30"))
MAX_MEDIA_MB = int(os.getenv("MAX_MEDIA_MB", "45"))
MAX_SCRIPT = 12000
MAX_VIDEO_SECONDS = int(os.getenv("MAX_VIDEO_SECONDS", "600"))
DEFAULT_QUALITY = os.getenv("DEFAULT_QUALITY", "720")
VOICE_MALE = os.getenv("TTS_VOICE_MALE", "fr-FR-HenriNeural")
VOICE_FEMALE = os.getenv("TTS_VOICE_FEMALE", "fr-FR-DeniseNeural")
DATA.mkdir(parents=True, exist_ok=True)

(DB := DATA / "projects.sqlite3").touch(exist_ok=True)
SESSIONS = {}
ACTIVE_JOBS = set()
PHOTO_ANALYSIS_TASKS = {}
AUTO_ANALYSIS_DELAY = float(os.getenv("AUTO_ANALYSIS_DELAY", "5"))

KEYBOARD = ReplyKeyboardMarkup([
    ["🎬 CRÉER UN RÉCAP", "📚 MES MANGAS"],
    ["🤖 ANALYSE IA", "✍️ NARRATION"],
    ["🎞️ STUDIO ANIMATION", "📸 MES MÉDIAS"],
    ["🎙️ VOIX", "🎵 MUSIQUE"],
    ["✂️ ÉDITER VIDÉO", "📖 MANGA PDF"],
    ["📁 MES PROJETS", "➕ PLUS"],
    ["🔎 CATALOGUE MANGA", "⭐ MES FAVORIS"]
], resize_keyboard=True, is_persistent=True)

MORE_KEYBOARD = ReplyKeyboardMarkup([
    ["⚙️ QUALITÉ", "❓ AIDE"],
    ["♻️ RÉINITIALISER", "🔄 VERSION"],
    ["⬅️ MENU PRINCIPAL"]
], resize_keyboard=True, is_persistent=True)

def db_init():
    with sqlite3.connect(DB) as con:
        con.execute("""CREATE TABLE IF NOT EXISTS projects(
            id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, created_at TEXT DEFAULT CURRENT_TIMESTAMP,
            title TEXT, output_path TEXT, status TEXT DEFAULT 'created')""")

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
            "folder": folder, "photos": photos, "videos": videos,
            "music": music_file if music_file.is_file() else None,
            "script": script_file.read_text(encoding="utf-8") if script_file.is_file() else "",
            "voice": "male", "quality": DEFAULT_QUALITY,
            "edit": {"brightness": 0, "contrast": 1, "saturation": 1}
        }
    return SESSIONS[uid]


def persist_script(s):
    """Keep the narration available after a bot restart."""
    script_file = s["folder"] / "narration.txt"
    script_file.write_text(s.get("script", ""), encoding="utf-8")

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
        "🎬 ANIME RÉVOLUTION AI\n\nBienvenue ! Utilise le menu simple en bas de l’écran. Pour lancer un récap, tu peux aussi écrire : « Crée un récap de Black Clover ».",
        reply_markup=KEYBOARD
    )

async def dashboard(update, context):
    await update.effective_message.reply_text("🎬 ANIME RÉVOLUTION AI\nMenu principal :", reply_markup=KEYBOARD)

async def more_menu(update, context):
    await update.effective_message.reply_text("➕ PLUS — réglages et outils :", reply_markup=MORE_KEYBOARD)

async def main_menu(update, context):
    await update.effective_message.reply_text("🎬 MENU PRINCIPAL :", reply_markup=KEYBOARD)

async def help_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await reply(update, "CATALOGUE : /catalogue Nom, /ajouter 1, /favoris, /progress 1 25, /lectures. Sources officielles et métadonnées ; aucun téléchargement non autorisé de pages.\nRÉCAP MANGA : /manga Nom, /continue Nom, /series, /video.\nSTUDIO ANIMATION : /animation puis décris ton histoire ; le bot crée localement une vidéo illustrée verticale d'environ 15 secondes. C'est un motion-comic 2D, pas une vraie vidéo 3D. Aucun quota Gemini vidéo.\n\nAutres commandes : /ia, /texte, /creer, /edit, /pdf, /qualite, /voix, /musique, /medias, /projets, /reset, /version.")

async def _run_catalogue_search(update, context, title):
    from catalogue import service as catalogue
    status = await update.effective_message.reply_text("🔎 Recherche dans le catalogue…")
    try:
        results = await asyncio.to_thread(catalogue.search, title)
        context.user_data["catalogue_last_results"] = results
        message = catalogue.format_results(results)
        if results:
            media_type = results[0].get("media_type", "")
            official_links = catalogue.official_search_links(title, media_type)
            if official_links:
                message += "\n\n<b>Plateforme officielle à consulter :</b>"
                for label, url in official_links:
                    message += f'\n<a href="{url}">{label}</a>'
            else:
                message += "\n\nAucune plateforme officielle vérifiée automatiquement pour cette origine."
            message += (
                "\n\n<b>Disponibilité :</b> non vérifiée automatiquement ; "
                "le catalogue AniList ne confirme ni les droits ni les chapitres accessibles dans ton pays."
                "\n\nPour ajouter aux favoris : /ajouter 1"
                "\nPour suivre ta lecture : /progress 1 25"
                "\nPour voir tes lectures : /lectures"
            )
        await status.edit_text(message, parse_mode="HTML", disable_web_page_preview=True)
    except Exception as exc:
        await status.edit_text("❌ Recherche impossible : " + str(exc)[:350])

async def catalogue_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Search work metadata; chapter media is never scraped or downloaded."""
    title = " ".join(context.args).strip()
    if not title:
        context.user_data["awaiting_catalogue_query"] = True
        await reply(update, "🔎 Écris le titre à rechercher : Black Clover, Solo Leveling, Tower of God…")
        return
    await _run_catalogue_search(update, context, title)

async def catalogue_add_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    from catalogue import service as catalogue
    results = context.user_data.get("catalogue_last_results") or []
    if not context.args or not context.args[0].isdigit():
        await reply(update, "Utilise /ajouter 1 après une recherche /catalogue.")
        return
    index = int(context.args[0]) - 1
    if index < 0 or index >= len(results):
        await reply(update, "Numéro de résultat invalide. Lance d'abord /catalogue.")
        return
    work = results[index]
    try:
        await asyncio.to_thread(catalogue.save_favourite, DB, update.effective_user.id, work)
        await reply(update, f"⭐ {work['title']} ajouté à tes favoris.")
    except Exception as exc:
        await reply(update, "❌ Impossible d'enregistrer ce favori : " + str(exc)[:250])

async def catalogue_favourites_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    from catalogue import service as catalogue
    rows = await asyncio.to_thread(catalogue.list_favourites, DB, update.effective_user.id)
    if not rows:
        await reply(update, "⭐ Aucun favori. Recherche un titre avec /catalogue Nom puis utilise /ajouter 1.")
        return
    lines = ["⭐ MES FAVORIS"]
    for index, (work_id, title, media_type, url) in enumerate(rows, 1):
        lines.append(f"{index}. {title} — {media_type}\n{url}")
    await reply(update, "\n\n".join(lines))


async def catalogue_progress_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    from catalogue import service as catalogue
    results = context.user_data.get("catalogue_last_results") or []
    if len(context.args) < 2 or not context.args[0].isdigit():
        await reply(update, "Utilise /progress numéro résultat chapitre. Exemple : /progress 1 25")
        return
    index = int(context.args[0]) - 1
    chapter = " ".join(context.args[1:]).strip()
    if index < 0 or index >= len(results):
        await reply(update, "Numéro invalide. Lance d'abord /catalogue Nom.")
        return
    work = results[index]
    await asyncio.to_thread(
        catalogue.set_progress, DB, update.effective_user.id,
        work["id"], work["title"], chapter
    )
    await reply(update, f"📖 Progression enregistrée : {work['title']} — chapitre {chapter}.")

async def catalogue_reading_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    from catalogue import service as catalogue
    rows = await asyncio.to_thread(catalogue.list_progress, DB, update.effective_user.id)
    if not rows:
        await reply(update, "📖 Aucune lecture suivie. Recherche un titre puis utilise /progress 1 25.")
        return
    lines = ["📖 MES LECTURES"]
    for index, (work_id, title, chapter, updated_at) in enumerate(rows, 1):
        lines.append(f"{index}. {title} — chapitre {chapter or 'non renseigné'}")
    await reply(update, "\\n\\n".join(lines))

async def create_manga_pdf(update, context):
    s = session(update.effective_user.id)
    if not s["photos"]:
        await reply(update, "📖 Envoie d’abord les pages de ton chapitre en images, dans l’ordre de lecture. Jusqu’à 30 images par projet.")
        return
    title = " ".join(context.args).strip()
    if not title:
        context.user_data["awaiting_pdf_title"] = True
        await reply(update, "📖 Envoie maintenant le titre de ton chapitre PDF.")
        return
    await build_manga_pdf(update, context, title)

async def build_manga_pdf(update, context, title):
    uid = update.effective_user.id
    s = session(uid)
    pages = list(s["photos"])
    if not pages:
        await reply(update, "Aucune page image trouvée. Envoie tes pages puis relance /pdf.")
        return
    if ACTIVE_JOBS:
        await reply(update, "⏳ Une création est déjà en cours sur le serveur. Attends sa fin.")
        return
    ACTIVE_JOBS.add(uid)
    status = await update.effective_message.reply_text("📚 Préparation de ton chapitre PDF…")
    safe_title = "".join(ch if ch.isalnum() or ch in " -_" else "_" for ch in title).strip()[:70] or "chapitre_manga"
    output = s["folder"] / (safe_title.replace(" ", "_") + ".pdf")
    def render_pdf():
        from reportlab.lib.pagesizes import A4
        from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
        from reportlab.lib import colors
        from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Image, PageBreak, KeepTogether
        from reportlab.lib.units import mm
        styles = getSampleStyleSheet()
        pdf_title = title.encode("cp1252", "ignore").decode("cp1252").strip() or "Chapitre manga"
        cover = ParagraphStyle("Cover", parent=styles["Title"], alignment=1, fontSize=25, leading=31, textColor=colors.HexColor("#35205c"), spaceAfter=18)
        subtitle = ParagraphStyle("Subtitle", parent=styles["Normal"], alignment=1, fontSize=11, textColor=colors.HexColor("#666666"))
        doc = SimpleDocTemplate(str(output), pagesize=A4, rightMargin=14*mm, leftMargin=14*mm, topMargin=17*mm, bottomMargin=18*mm, title=pdf_title[:200], author="Anime Révolution AI")
        escaped_title = pdf_title.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        story = [Spacer(1, 55*mm), Paragraph(escaped_title, cover), Spacer(1, 5*mm), Paragraph(f"Chapitre manga — {len(pages)} pages", subtitle), Spacer(1, 8*mm), Paragraph("Créé avec Anime Révolution AI", subtitle), PageBreak()]
        max_w, max_h = A4[0] - 28*mm, A4[1] - 39*mm
        for index, path in enumerate(pages):
            page_image = Image(str(path))
            page_image._restrictSize(max_w, max_h)
            story.append(KeepTogether([page_image, Spacer(1, 3*mm), Paragraph(f"Page {index+1}", subtitle)]))
            if index < len(pages)-1:
                story.append(PageBreak())
        def footer(canvas, document):
            canvas.saveState()
            canvas.setFont("Helvetica", 8)
            canvas.setFillColor(colors.HexColor("#777777"))
            canvas.drawCentredString(A4[0]/2, 8*mm, f"Anime Révolution AI  •  {document.page}")
            canvas.restoreState()
        doc.build(story, onFirstPage=footer, onLaterPages=footer)
    try:
        await asyncio.to_thread(render_pdf)
        if not output.exists() or output.stat().st_size == 0:
            raise RuntimeError("Le PDF n’a pas été créé.")
        await mirror_to_supabase(uid, output, "output")
        if output.stat().st_size > 49 * 1024 * 1024:
            await status.edit_text("Le PDF est créé et conservé sur le serveur, mais dépasse la limite d’envoi Telegram. Réduis le nombre ou la résolution des images.")
            return
        await status.edit_text("✅ Ton chapitre manga PDF est prêt !")
        with output.open("rb") as pdf_file:
            await update.effective_message.reply_document(pdf_file, filename=output.name, caption=f"📖 {title} — {len(pages)} pages")
        with sqlite3.connect(DB) as con:
            con.execute("INSERT INTO projects(user_id,title,output_path,status) VALUES(?,?,?,?)", (uid, output.name, str(output), "pdf_done"))
    except Exception as e:
        await status.edit_text("❌ Création PDF impossible : " + str(e)[:500])
    finally:
        ACTIVE_JOBS.discard(uid)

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
    if context.user_data.get("awaiting_catalogue_query"):
        context.user_data["awaiting_catalogue_query"] = False
        await _run_catalogue_search(update, context, text)
        return
    if context.user_data.get("awaiting_animation_prompt"):
        context.user_data["awaiting_animation_prompt"] = False
        await create_animation_video(update, context, text)
        return
    if context.user_data.get("awaiting_pdf_title"):
        context.user_data["awaiting_pdf_title"] = False
        await build_manga_pdf(update, context, text)
        return
    if context.user_data.get("awaiting_trim"):
        context.user_data["awaiting_trim"] = False
        await trim_video(update, context, text)
        return
    if context.user_data.get("awaiting_script"):
        if len(text) > MAX_SCRIPT:
            await reply(update, "Narration trop longue.")
            return
        current_session = session(update.effective_user.id)
        current_session["script"] = text
        persist_script(current_session)
        context.user_data["awaiting_script"] = False
        context.user_data["custom_script"] = True
        await reply(update, "✅ Narration enregistrée.")
        return
    if re.search(r"(?i)\b(crée|cree|commence|démarre|demarre)\b.*\b(manga|récap|recap|vidéo|video)\b", text):
        await series_request(update, context, text)
        return
    if re.match(r"(?i)^\s*(continue|continuer|reprends|reprendre)\s*$", text):
        await series_request(update, context, text, True)
        return
    actions = {
        "🤖 ANALYSE IA": ai_script, "✍️ NARRATION": set_script,
        "📚 MES MANGAS": series_list_command, "🔎 CATALOGUE MANGA": catalogue_command, "⭐ MES FAVORIS": catalogue_favourites_command, "➕ PLUS": more_menu, "⬅️ MENU PRINCIPAL": main_menu,
        "🎙️ VOIX": voice_menu, "🎵 MUSIQUE": music_menu,
        "📸 MES MÉDIAS": media_count, "🎬 CRÉER VIDÉO": video_command,
        "📖 CRÉER MANGA PDF": create_manga_pdf,
        "🎞️ STUDIO ANIMATION": animation_command,
        "✂️ ÉDITER VIDÉO": edit_menu, "⚙️ QUALITÉ": quality_menu,
        "✨ Luminosité +": select_edit_action, "🎨 Contraste +": select_edit_action,
        "🌈 Saturation +": select_edit_action, "🐢 Ralentir": select_edit_action,
        "⚡ Accélérer": select_edit_action, "🔇 Sans son": select_edit_action,
        "🔄 Rotation": select_edit_action, "📱 Format vertical": select_edit_action,
        "✂️ Couper début/fin": select_edit_action, "↩️ Retour": edit_menu,
        "📁 MES PROJETS": projects, "♻️ RÉINITIALISER": reset,
        "🔄 VERSION": version, "❓ AIDE": help_cmd
    }
    fn = actions.get(text)
    if fn:
        await fn(update, context)

async def download_media(update, context, file_id, name, kind):
    s = session(update.effective_user.id)
    folder = s["folder"]
    tgfile = await context.bot.get_file(file_id)
    path = folder / name
    await tgfile.download_to_drive(path)
    await mirror_to_supabase(update.effective_user.id, path, "input")
    if kind == "photo":
        s["photos"].append(path)
    elif kind == "video":
        s["videos"].append(path)
    else:
        s["music"] = path
    await reply(update, f"✅ Fichier reçu : {name}")

async def receive_photo(update, context):
    s = session(update.effective_user.id)
    if len(s["photos"]) >= MAX_PHOTOS:
        await reply(update, f"Limite de {MAX_PHOTOS} photos atteinte.")
        return
    p = update.message.photo[-1]
    await download_media(update, context, p.file_id, f"photo_{len(s['photos'])+1:02d}.jpg", "photo")
    # Les photos sont collectées sans démarrer plusieurs analyses concurrentes.
    # L'utilisateur déclenche le traitement complet avec /video.

async def auto_analyse_after_upload(update, context):
    try:
        await asyncio.sleep(AUTO_ANALYSIS_DELAY)
        await ai_script(update, context, automatic=True)
    except asyncio.CancelledError:
        return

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
    await edit_menu(update, context)

async def receive_audio(update, context):
    a = update.message.audio or update.message.voice or update.message.document
    if not a:
        return
    if a.file_size and a.file_size > 15 * 1024 * 1024:
        await reply(update, "Audio trop volumineux : maximum 15 Mo.")
        return
    await download_media(update, context, a.file_id, "background_audio", "audio")

async def media_count(update, context):
    s = session(update.effective_user.id)
    await reply(update, f"📸 Photos : {len(s['photos'])}/{MAX_PHOTOS}\n🎞️ Vidéos : {len(s['videos'])}\n🎵 Musique : {'oui' if s['music'] else 'non'}")

async def music_menu(update, context):
    context.user_data["awaiting_music"] = True
    await reply(update, "🎵 Envoie un fichier audio MP3, M4A, WAV ou OGG.")

async def voice_menu(update, context):
    s = session(update.effective_user.id)
    s["voice"] = "female" if s["voice"] == "male" else "male"
    await reply(update, f"🎙️ Voix sélectionnée : {'féminine' if s['voice']=='female' else 'masculine'}. Utilise /voix pour basculer.")

async def quality_menu(update, context):
    s = session(update.effective_user.id)
    s["quality"] = "1080" if s["quality"] == "720" else "720"
    await reply(update, f"⚙️ Qualité choisie : {s['quality']}p. Sur un serveur 2 Go, 720p est recommandé.")

async def ai_script(update, context, automatic=False, create_after=False):
    s = session(update.effective_user.id)
    images = s["photos"]
    if not images:
        await reply(update, "Envoie d'abord des photos.")
        return
    if not GEMINI_KEY:
        await reply(update, "La fonction IA nécessite GEMINI_API_KEY dans les variables secrètes de l'hébergeur.")
        return
    status = await update.effective_message.reply_text("🤖 Analyse IA en cours…")
    target_min_words = max(100, min(600, len(images) * 20))
    target_max_words = max(160, min(900, len(images) * 30))
    parts = [{"text": f"Tu es le scénariste-narrateur d'une excellente chaîne YouTube de résumés d'anime et de manga. Les images sont des scènes/cases successives dans leur ordre d'envoi. Tu dois reconstruire et raconter le fil de l'histoire, pas commenter les images.\n\nOBJECTIF : produire une narration française captivante, claire et facile à suivre, comme un vrai récit raconté par un narrateur humain.\n- Identifie d'abord mentalement qui agit, ce que chaque personnage cherche à faire, ce qui l'en empêche et ce qui change ensuite.\n- Raconte les actions et leurs conséquences dans le bon ordre. Fais comprendre les enjeux et les liens de cause à effet, sans transformer le texte en liste de scènes.\n- Utilise des transitions naturelles (« Mais la situation bascule… », « C'est alors que… », « Pourtant… ») seulement lorsqu'elles correspondent réellement à l'histoire.\n- Donne du rythme : phrases courtes pour les moments tendus, phrases plus développées pour expliquer le contexte. Évite les répétitions et les phrases vagues.\n- Ne décris jamais l'image : pas de « on voit », « sur cette image », ni de description des vêtements, couleurs, cadrages, expressions ou décors.\n- Utilise les bulles comme indices pour comprendre l'histoire, mais ne recopie pas les dialogues.\n- N'invente aucun nom, pouvoir, événement, intention ou relation. Si les images ne permettent pas de comprendre un détail, reste neutre plutôt que d'inventer.\n- Démarre directement par une accroche liée à l'événement important. Termine sur une conséquence ou un suspense réellement présent dans les scènes.\n- Écris entre {target_min_words} et {target_max_words} mots en français naturel (environ 10 à 16 mots par image). Raconte les actions et leurs conséquences dans l’ordre, avec des transitions naturelles. Retourne uniquement la narration, sans titre, puces, notes ni commentaire." }]
    for index, path in enumerate(images[:MAX_PHOTOS], 1):
        raw = await asyncio.to_thread(path.read_bytes)
        parts.append({"text": f"Image {index}, dans l'ordre d'envoi :" })
        parts.append({"inline_data": {"mime_type": "image/jpeg", "data": base64.b64encode(raw).decode()}})
    payload = json.dumps({"contents":[{"parts":parts}]}).encode()
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{GEMINI_MODEL}:generateContent?key={GEMINI_KEY}"
    def ask():
        req = urllib.request.Request(url, data=payload, headers={"Content-Type":"application/json"})
        with urllib.request.urlopen(req, timeout=75) as r:
            return json.loads(r.read())
    try:
        # Gemini peut renvoyer 503 lors d'un pic de trafic.
        # Réessayer progressivement, sans relancer les erreurs de quota 429.
        result = None
        for attempt, delay in enumerate((0, 4, 10, 20), 1):
            if delay:
                await status.edit_text(f"🤖 Serveur IA momentanément chargé. Nouvelle tentative {attempt}/4…")
                await asyncio.sleep(delay)
            try:
                result = await asyncio.to_thread(ask)
                break
            except urllib.error.HTTPError as retry_error:
                if retry_error.code not in (500, 502, 503, 504) or attempt == 4:
                    raise
        if result is None:
            raise RuntimeError("Gemini n'a pas renvoyé de réponse après plusieurs tentatives.")
        s["script"] = result["candidates"][0]["content"]["parts"][0]["text"].strip()[:MAX_SCRIPT]
        persist_script(s)
        if create_after:
            await status.edit_text("✅ Narration créée. Préparation de la voix et du montage…")
            await create_video(update, context)
            return
        await status.edit_text("✅ Résumé et narration prêts ! Relis le texte.\n\n" + s["script"][:3500] + "\n\nTu peux modifier le texte avec ✍️ NARRATION.", reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🎬 CRÉER LA VIDÉO", callback_data="make_video")], [InlineKeyboardButton("✍️ MODIFIER LA NARRATION", callback_data="edit_story")]]))
    except urllib.error.HTTPError as e:
        try:
            raw_error = e.read().decode("utf-8", errors="replace")
            parsed_error = json.loads(raw_error)
            detail = parsed_error.get("error", {}).get("message", raw_error)
        except Exception:
            detail = "Réponse du fournisseur IA illisible."
        await status.edit_text(f"Erreur IA Google (HTTP {e.code}) : {str(detail)[:500]}")
    except Exception as e:
        await status.edit_text(f"Erreur IA : {type(e).__name__} — {str(e)[:300]}")

def make_ass(script, total_seconds, output):
    """Sous-titres karaoke lisibles ; timing encore estimatif sur la durée totale."""
    import re
    words = re.findall(r"\S+", script.upper()) or ["ANIME REVOLUTION"]
    groups = [words[i:i+3] for i in range(0, len(words), 3)]
    total_weight = sum(max(1, len(word)) for group in groups for word in group)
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
Style: Default,DejaVu Sans,48,&H000000FF,&H00FFFFFF,&H00000000,&HA0000000,-1,0,0,0,100,100,0,0,1,4.5,2,2,42,42,285,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    rows = []
    for group in groups:
        start = cursor
        group_weight = sum(max(1, len(word)) for word in group)
        span = total_seconds * group_weight / max(1, total_weight)
        cursor += span
        karaoke = []
        for word in group:
            word_span = max(0.06, span * max(1, len(word)) / max(1, group_weight))
            karaoke.append(f"{{\\kf{max(1, int(word_span * 100))}}}{word}")
        rows.append(f"Dialogue: 0,{stamp(start)},{stamp(min(total_seconds, cursor))},Default,,0,0,0,,{' '.join(karaoke)}")
    output.write_text(header + "\n".join(rows) + "\n", encoding="utf-8")

async def video_command(update, context):
    """Temporary reliable workflow: narrate uploaded manga pages, then render them with cinematic motion."""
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
    if GEMINI_KEY:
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
        import edge_tts
        edge_voice = os.getenv(
            "TTS_EDGE_VOICE",
            "fr-FR-DeniseNeural" if voice == "female" else "fr-FR-HenriNeural"
        )
        await edge_tts.Communicate(narration, edge_voice, rate="+0%").save(str(edge_path))
        await convert_mp3(edge_path, "Edge TTS " + edge_voice)
        return
    except Exception as exc:
        failures.append("Edge TTS: " + str(exc)[:180])
        print(f"[TTS] Edge TTS indisponible: {str(exc)[:180]}", flush=True)
    finally:
        edge_path.unlink(missing_ok=True)

    # 3) gTTS: a second web fallback, also independent from Gemini.
    gtts_path = output.with_name(output.stem + ".gtts.mp3")
    try:
        from gtts import gTTS
        await asyncio.to_thread(gTTS(text=narration, lang="fr", slow=False).save, str(gtts_path))
        await convert_mp3(gtts_path, "gTTS français")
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

def duration(path):
    out = run("ffprobe","-v","error","-show_entries","format=duration","-of","csv=p=0",str(path))
    return float(out.stdout.decode().strip())

async def create_video(update, context):
    uid = update.effective_user.id
    s = session(uid)
    if ACTIVE_JOBS:
        await reply(update, "⏳ Une création est déjà en cours sur le serveur. Attends sa fin.")
        return
    if not s["photos"] and not s["videos"]:
        await reply(update, "Envoie des photos ou une vidéo avant de créer.")
        return
    if not s["script"]:
        await reply(update, "Il manque la narration. Utilise /texte ou 🤖 ANALYSE IA.")
        return
    ACTIVE_JOBS.add(uid)
    status = None
    work = None
    stage = "initialisation"
    try:
        # Le verrou est toujours libéré, même si Telegram refuse le message initial
        # ou si la création du dossier temporaire échoue.
        status = await update.effective_message.reply_text("⏳ Création en cours… une seule tâche à la fois pour protéger les 2 Go de RAM.")
        work = Path(tempfile.mkdtemp(prefix="animev3_"))
        inputs = []
        clips = []
        # Moteur de montage dédié : préparation des images + encodage FFmpeg léger.
        target_w, target_h = (720,1280) if s["quality"] == "720" else (1080,1920)
        engine = video_engine.VideoEngine(work, width=target_w, height=target_h, fps=24, zoom=0.12)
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
        stage = "génération de la voix"
        await make_voice(s["script"], voice, s["voice"])
        voice_seconds = duration(voice)
        if voice_seconds > MAX_VIDEO_SECONDS:
            raise RuntimeError(f"narration trop longue ({voice_seconds/60:.1f} min). Limite : {MAX_VIDEO_SECONDS/60:.0f} min.")
        per = max(0.1, voice_seconds / len(media))
        for i, src in enumerate(media):
            stage = f"encodage du média {i+1}/{len(media)}"
            clip = work / f"part_{i:03d}.mp4"
            if src.suffix.lower() in {".mp4",".mov",".mkv",".webm"}:
                cmd = engine.video_command(src, per, clip)
            else:
                cmd = engine.image_command(src, i, per, clip)
            await engine.run(cmd, f"média {i+1}/{len(media)}")
            clips.append(clip)
            await status.edit_text(f"🎞️ Montage : {i+1}/{len(media)} éléments traités…")
        stage = "assemblage des séquences"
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
        output = work / "anime_revolution_v5.mp4"
        subtitle_file = work / "captions.ass"
        make_ass(s["script"], voice_seconds, subtitle_file)
        subtitle_filter = "ass=" + str(subtitle_file).replace("\\", "/").replace(":", "\\:")
        # Musique instrumentale d'ambiance originale générée localement.
        # La narration reste la piste principale, sans modification de voix.
        music_path = s["music"] if s["music"] and Path(s["music"]).exists() else work / "ambient_music.wav"
        if music_path == work / "ambient_music.wav":
            music_seconds = max(1.0, duration(voice))
            fade_start = max(0.0, music_seconds - 2.0)
            # Bande-son instrumentale originale : accords, arpège mélodique et pulsation grave.
            music_expr = (
                "0.11*sin(2*PI*110*t)+0.075*sin(2*PI*164.81*t)+"
                "0.065*sin(2*PI*220*t)+0.045*sin(2*PI*329.63*t)+"
                "0.035*sin(2*PI*(392+18*sin(2*PI*0.08*t))*t)+"
                "0.028*sin(2*PI*(493.88+12*sin(2*PI*0.06*t))*t)+"
                "0.035*exp(-mod(t\\,1.0)*8)*sin(2*PI*55*t)"
            )
            music_src = f"aevalsrc={music_expr}:s=44100:d={music_seconds:.3f}"
            music_cmd = [
                "ffmpeg","-y","-threads","1","-f","lavfi","-i",music_src,
                "-af",f"lowpass=f=4200,volume=0.18,afade=t=out:st={fade_start:.3f}:d=2",
                "-c:a","pcm_s16le",str(music_path)
            ]
            made = await asyncio.create_subprocess_exec(*music_cmd,stdout=asyncio.subprocess.DEVNULL,stderr=asyncio.subprocess.PIPE)
            _, music_err = await made.communicate()
            if made.returncode:
                raise RuntimeError("Génération de la musique impossible : " + music_err.decode(errors="ignore")[-350:])
        # Mélange stable : la musique est prolongée si nécessaire puis coupée
        # exactement à la durée de la narration. Aucun bouclage infini d'entrée.
        audio_mix = (
            f"[1:a]anull[voice];"
            f"[2:a]volume=0.16,apad,atrim=0:{voice_seconds:.3f},asetpts=PTS-STARTPTS[music];"
            f"[voice][music]amix=inputs=2:duration=first:dropout_transition=2[a]"
        )
        args = ["ffmpeg","-y","-threads","1","-filter_threads","1","-i",str(joined),"-i",str(voice),"-i",str(music_path)]
        args += ["-filter_complex",audio_mix,"-map","0:v","-map","[a]"]
        # Les clips couvrent déjà la durée de la narration : éviter tpad, inutile et coûteux en ressources.
        args += ["-vf", subtitle_filter, "-t", f"{voice_seconds:.3f}", "-r", "24", "-shortest", "-c:v", "libx264", "-threads", "1", "-preset", "ultrafast", "-x264-params", "threads=1:lookahead-threads=0:sync-lookahead=0:bframes=0:ref=1:rc-lookahead=0", "-crf", "30", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "96k", "-movflags", "+faststart", str(output)]
        p = await asyncio.create_subprocess_exec(*args,stdout=asyncio.subprocess.DEVNULL,stderr=asyncio.subprocess.PIPE)
        _, err = await p.communicate()
        if p.returncode:
            details = err.decode(errors="ignore")
            # Conserver aussi le début du journal : FFmpeg place souvent la vraie erreur avant la progression.
            excerpt = details[:900] + ("\n...\n" if len(details) > 1500 else "") + details[-1200:]
            reason = " — processus tué (SIGKILL), possible limite mémoire/ressources de l'hébergeur" if p.returncode == -9 else ""
            raise RuntimeError(f"FFmpeg final (code {p.returncode}){reason} : " + (excerpt[-1500:] or "aucun détail FFmpeg"))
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
                    caption="🎬 Anime Révolution AI V5" + (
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

async def reset(update, context):
    uid = update.effective_user.id
    if uid in ACTIVE_JOBS:
        await reply(update, "Une création est en cours : attends sa fin avant de réinitialiser.")
        return
    old = SESSIONS.pop(uid, None)
    if old:
        for p in old["photos"] + old["videos"]:
            Path(p).unlink(missing_ok=True)
        if old["music"]:
            Path(old["music"]).unlink(missing_ok=True)
        (old["folder"] / "narration.txt").unlink(missing_ok=True)
    await reply(update, "♻️ Session réinitialisée. Les exports enregistrés ne sont pas supprimés.")

async def version(update, context):
    await reply(update, "Anime Révolution AI V5.1.0\nRécaps multi-mangas conservés + Studio Animation 3D Gemini Omni (clips verticaux originaux).")

async def post_init(app):
    db_init()
    series_engine.init(DB)
    from catalogue import service as catalogue
    catalogue.init(DB)
    commands = [
        ("start", "Ouvrir le menu"), ("aide", "Afficher l’aide"),
        ("manga", "Créer ou continuer un récap manga"), ("continue", "Continuer un manga sauvegardé"),
        ("catalogue", "Rechercher un manga ou manhwa"), ("ajouter", "Ajouter un résultat aux favoris"), ("favoris", "Voir les titres favoris"), ("progress", "Enregistrer le chapitre lu"), ("lectures", "Voir les lectures suivies"),
        ("animation", "Créer une courte animation illustrée"),
        ("video", "Créer automatiquement une vidéo depuis les photos"),
        ("texte", "Ajouter une narration"), ("ia", "Analyser les images"),
        ("creer", "Créer une vidéo"), ("edit", "Modifier une vidéo"),
        ("pdf", "Créer un chapitre manga PDF"), ("qualite", "Changer la qualité"),
        ("voix", "Changer la voix"), ("musique", "Ajouter une musique"),
        ("medias", "Voir les médias"), ("projets", "Voir les projets"),
        ("renvoyer", "Renvoyer la dernière vidéo"),
        ("reset", "Réinitialiser"), ("version", "Afficher la version")
    ]
    await app.bot.set_my_commands([BotCommand(name, description) for name, description in commands])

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
    app.add_handler(CommandHandler("manga", manga_command))
    app.add_handler(CommandHandler("continue", continue_command))
    app.add_handler(CommandHandler("animation", animation_command))
    app.add_handler(CommandHandler("series", series_list_command))
    app.add_handler(CommandHandler("catalogue", catalogue_command))
    app.add_handler(CommandHandler("ajouter", catalogue_add_command))
    app.add_handler(CommandHandler("favoris", catalogue_favourites_command))
    app.add_handler(CommandHandler("progress", catalogue_progress_command))
    app.add_handler(CommandHandler("lectures", catalogue_reading_command))
    app.add_handler(CommandHandler("video", video_command))
    app.add_handler(CommandHandler("texte", set_script))
    app.add_handler(CommandHandler("ia", ai_script))
    app.add_handler(CommandHandler("creer", create_video))
    app.add_handler(CommandHandler("edit", edit_menu))
    app.add_handler(CommandHandler("pdf", create_manga_pdf))
    app.add_handler(CommandHandler("qualite", quality_menu))
    app.add_handler(CommandHandler("voix", voice_menu))
    app.add_handler(CommandHandler("musique", music_menu))
    app.add_handler(CommandHandler("medias", media_count))
    app.add_handler(CommandHandler("projets", projects))
    app.add_handler(CommandHandler("renvoyer", resend_last_video))
    app.add_handler(CommandHandler("reset", reset))
    app.add_handler(CommandHandler("version", version))
    app.add_handler(CallbackQueryHandler(on_video_choice, pattern="^(make_video|edit_story)$"))
    app.add_handler(CallbackQueryHandler(dashboard_action, pattern="^dash_"))
    app.add_handler(MessageHandler(filters.PHOTO, receive_photo))
    app.add_handler(MessageHandler(filters.VIDEO | filters.Document.VIDEO, receive_video))
    app.add_handler(MessageHandler(filters.AUDIO | filters.VOICE, receive_audio))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, receive_text))
    print("Anime Révolution AI V5 + catalogue officiel démarré.")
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
