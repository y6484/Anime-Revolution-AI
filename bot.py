import os, re, json, asyncio, subprocess, tempfile, shutil, threading, io
from http.server import BaseHTTPRequestHandler, HTTPServer
from PIL import Image

W, H, FPS = 720, 1280, 30
MODEL = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite")
VOICE = os.getenv("VOICE", "fr-FR-HenriNeural")   # voix d'homme

PROMPT = """Tu écris la narration d'un récap manga/manhwa professionnel en français.
Titre et noms éventuellement fournis par l'utilisateur : {infos}
Récapitulatif des événements précédents (pour garder la continuité) : {avant}

MISSION :
1. Analyse visuellement la page et repère chaque case dans l'ordre de lecture.
2. Pour CHAQUE case, écris une narration qui décrit UNIQUEMENT ce que cette case montre.
3. La narration sera lue immédiatement pendant l'affichage de cette case : elle doit donc correspondre exactement à l'image affichée.

RÈGLES STRICTES DE NARRATION :
- Une seule phrase courte, naturelle et dynamique par case (environ 8 à 20 mots).
- Cite le NOM du personnage dans la phrase dès qu'il est identifiable. Répète son nom au lieu d'utiliser « il », « elle », « le garçon », « la fille », « le jeune homme », « celui-ci » ou une description de cheveux/vêtements.
- Utilise les noms donnés par l'utilisateur et ceux lisibles dans les bulles. Ne déduis jamais un nom uniquement à partir de la couleur des cheveux ou des vêtements.
- Si le nom ne peut vraiment pas être confirmé, décris sobrement l'action sans inventer de nom ni d'événement.
- Ne raconte pas une action d'une case voisine, ne prends pas d'avance sur la suite et ne mélange pas plusieurs moments.
- Respecte strictement l'ordre de lecture et la continuité de l'histoire.
- N'invente aucun dialogue, pouvoir, émotion, personnage ou événement absent de l'image.
- Ne recopie pas les bulles mot à mot : résume leur sens en français naturel.
- Si une case est trop petite ou illisible, ignore-la plutôt que d'inventer.
- Ignore les pages de crédits ou de publicité.

FORMAT OBLIGATOIRE : réponds UNIQUEMENT en JSON valide :
{{"cases":[{{"box":[ymin,xmin,ymax,xmax],"focus":[y,x],"textes":[[ymin,xmin,ymax,xmax]],"narration":"Une phrase courte qui nomme le personnage identifiable et décrit l'action visible."}}]}}
Coordonnées de 0 à 1000 sur la page entière. focus = visage ou action principale de cette case.
textes = zones des bulles et cadres de texte.
Si la page ne contient aucune case narrative, réponds {{"cases":[]}}."""

def analyser(path, infos, avant):
    from google import genai
    from google.genai import types
    client = genai.Client(api_key=os.environ["GEMINI_API_KEY"])
    with Image.open(path) as source:
        image = source.convert("RGB")
        image.thumbnail((1600, 1600), Image.Resampling.LANCZOS)
        buffer = io.BytesIO()
        image.save(buffer, format="JPEG", quality=88, optimize=True)
        img_data = buffer.getvalue()
    img = types.Part.from_bytes(data=img_data, mime_type="image/jpeg")
    r = client.models.generate_content(model=MODEL,
        contents=[img, PROMPT.format(infos=infos or "aucune", avant=avant[-1500:] or "début")],
        config=types.GenerateContentConfig(response_mime_type="application/json"))
    return json.loads(r.text)["cases"]

def px(box, w, h):
    y0, x0, y1, x1 = box
    return (max(0, int(x0*w/1000)), max(0, int(y0*h/1000)),
            min(w, int(x1*w/1000)), min(h, int(y1*h/1000)))

def preparer(page, case):
    """Recadre une case avec Pillow, sans dépendance OpenCV/NumPy."""
    w, h = page.size
    x0, y0, x1, y1 = px(case["box"], w, h)
    if x1 - x0 < 40 or y1 - y0 < 40:
        x0, y0, x1, y1 = 0, 0, w, h
    fy, fx = case.get("focus", [500, 500])
    focus = (fx * w / 1000 - x0, fy * h / 1000 - y0)
    # Conserver les bulles originales : pas d'effacement artificiel du texte.
    return page.crop((x0, y0, x1, y1)), focus


def cadre(img, focus, z):
    """Image RGB 1080x1920, plein écran, zoom doux centré sur le sujet."""
    img = img.convert("RGB")
    w, h = img.size
    scale = max(W / w, H / h) * z
    nw, nh = max(W, int(round(w * scale))), max(H, int(round(h * scale)))
    resized = img.resize((nw, nh), Image.Resampling.LANCZOS)
    fx = float(focus[0]) * nw / w
    fy = float(focus[1]) * nh / h
    left = int(round(fx - W / 2))
    top = int(round(fy - H / 2))
    left = max(0, min(left, nw - W))
    top = max(0, min(top, nh - H))
    return resized.crop((left, top, left + W, top + H))

async def voix(texte, mp3):
    """Essaie Edge TTS, puis gTTS si Edge échoue ou ne fournit pas les marqueurs."""
    import edge_tts
    mots = []
    try:
        com = edge_tts.Communicate(texte, VOICE, rate="+5%", boundary="WordBoundary")
        with open(mp3, "wb") as f:
            async for c in com.stream():
                if c["type"] == "audio":
                    f.write(c["data"])
                elif c["type"] == "WordBoundary":
                    mots.append((c["offset"]/1e7, (c["offset"]+c["duration"])/1e7, c["text"]))
        if mots and os.path.getsize(mp3) > 1000:
            return mots
    except Exception as exc:
        print("Edge TTS indisponible, secours gTTS :", repr(exc))
    from gtts import gTTS
    await asyncio.to_thread(gTTS(text=texte, lang="fr").save, mp3)
    duree_audio = duree(mp3)
    tokens = texte.split()
    if not tokens:
        return []
    poids = [max(1, len(t)) for t in tokens]
    total = sum(poids)
    curseur = 0.0
    resultat = []
    for mot, poids_mot in zip(tokens, poids):
        fin = curseur + duree_audio * poids_mot / total
        resultat.append((curseur, fin, mot))
        curseur = fin
    return resultat

def ts(t):
    c = int(round(t*100))
    return f"{c//360000}:{c//6000%60:02}:{c//100%60:02}.{c%100:02}"

def ass(mots, path):
    """Gros sous-titres : 3 mots, le mot prononcé en jaune."""
    out = """[Script Info]
ScriptType: v4.00+
PlayResX: 720
PlayResY: 1280

[V4+ Styles]
Format: Name,Fontname,Fontsize,PrimaryColour,OutlineColour,BackColour,Bold,BorderStyle,Outline,Shadow,Alignment,MarginL,MarginR,MarginV
Style: S,DejaVu Sans,54,&H00FFFFFF,&H00000000,&H80000000,-1,1,5,2,2,35,35,300

[Events]
Format: Layer,Start,End,Style,Text
"""
    groupes = [mots[i:i+3] for i in range(0, len(mots), 3)]
    for g in groupes:
        for i, (deb, fin, _) in enumerate(g):
            suite = g[i+1][0] if i+1 < len(g) else fin
            ligne = " ".join(("{\\c&H00FFFF&}%s{\\c&HFFFFFF&}" if j == i else "%s")
                             % re.sub(r"[{}\\]", "", m[2]).upper() for j, m in enumerate(g))
            out += f"Dialogue: 0,{ts(deb)},{ts(suite)},S,{ligne}\n"
    open(path, "w", encoding="utf-8").write(out)

def duree(f):
    return float(subprocess.check_output(["ffprobe", "-v", "error", "-show_entries",
                 "format=duration", "-of", "csv=p=0", f]))

def clip(img, focus, mp3, mots, n, d):
    """Un clip = une case + sa phrase; diagnostic propre si FFmpeg s'arrête."""
    ass_path = f"{d}/{n}.ass"
    ass(mots, ass_path)
    frames = int((duree(mp3) + 0.15) * FPS) + 1
    out = f"{d}/{n}.mp4"

    # Le fichier temporaire évite de perdre le vrai message d'erreur de FFmpeg.
    with tempfile.TemporaryFile(mode="w+b") as journal:
        p = subprocess.Popen([
            "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
            "-filter_threads", "1",
            "-f", "rawvideo", "-pix_fmt", "rgb24",
            "-s", f"{W}x{H}", "-r", str(FPS), "-i", "-",
            "-i", mp3, "-vf", f"ass={ass_path}",
            "-af", "apad", "-c:v", "libx264", "-preset", "ultrafast",
            "-threads", "1", "-crf", "28", "-maxrate", "1500k",
            "-bufsize", "3M", "-pix_fmt", "yuv420p", "-c:a", "aac",
            "-threads:a", "1", "-ar", "44100", "-t", str(frames/FPS), out
        ], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=journal)

        erreur_ecriture = None
        try:
            for i in range(frames):
                k = i / max(1, frames-1)
                z = 1.0 + 0.14*k if n % 2 == 0 else 1.14 - 0.14*k
                frame = cadre(img, focus, z)
                p.stdin.write(frame.tobytes())
        except (BrokenPipeError, OSError) as exc:
            erreur_ecriture = exc
        finally:
            try:
                if p.stdin and not p.stdin.closed:
                    p.stdin.close()
            except OSError as exc:
                if erreur_ecriture is None:
                    erreur_ecriture = exc

        code = p.wait()
        journal.seek(0)
        details = journal.read().decode("utf-8", errors="replace").strip()

    if code != 0 or not os.path.exists(out) or os.path.getsize(out) == 0:
        raison = details[-1200:] if details else "FFmpeg s'est arrêté sans fournir de détail."
        if erreur_ecriture:
            raison = f"Flux fermé ({erreur_ecriture}). " + raison
        raise RuntimeError(f"Échec FFmpeg sur le clip {n} (code {code}) : {raison}")

    return out

def assembler(clips, d):
    with open(f"{d}/liste.txt", "w") as f:
        f.writelines(f"file '{os.path.abspath(c)}'\n" for c in clips)
    out = f"{d}/video.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "concat", "-safe", "0",
                    "-i", f"{d}/liste.txt", "-c", "copy", out], check=True)
    if os.path.getsize(out) > 49e6:  # limite Telegram : 50 Mo
        kb = int(45e6*8/duree(out)/1000) - 100
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", out, "-b:v", f"{kb}k",
                        "-b:a", "96k", f"{d}/petit.mp4"], check=True)
        out = f"{d}/petit.mp4"
    return out

async def creer(pages, infos, d):
    clips, histoire = [], ""
    derniere_image, dernier_focus = None, (W / 2, H / 2)
    for path in pages:
        try:
            page = Image.open(path).convert("RGB")
            page.thumbnail((2400, 2400), Image.Resampling.LANCZOS)
        except Exception as exc:
            raise RuntimeError(f"Image illisible : {os.path.basename(path)}") from exc
        for essai in range(4):
            try:
                cases = await asyncio.to_thread(analyser, path, infos, histoire)
                break
            except Exception:
                if essai == 3: raise
                await asyncio.sleep(20*(essai+1))   # quota gratuit Gemini
        for case in cases:
            texte = case.get("narration", "").strip()
            if not texte: continue
            n = len(clips)
            mp3 = f"{d}/{n}.mp3"
            mots = await voix(texte, mp3)
            img, focus = preparer(page, case)
            clips.append(await asyncio.to_thread(clip, img, focus, mp3, mots, n, d))
            derniere_image, dernier_focus = img.copy(), focus
            histoire += " " + texte
    if not clips:
        raise RuntimeError("Aucune case trouvée dans ces images.")
    # Signature Mini Storm ajoutée à la fin de chaque récap.
    cta = "Abonne-toi pour la suite sur Mini Storm."
    mp3 = f"{d}/mini_storm.mp3"
    mots = await voix(cta, mp3)
    clips.append(await asyncio.to_thread(clip, derniere_image, dernier_focus, mp3, mots, len(clips), d))
    return await asyncio.to_thread(assembler, clips, d)

# ---------- Diagnostic des variables d'environnement ----------
def detecter_environnement():
    """Affiche les noms et la présence des variables, jamais leurs valeurs."""
    candidats = {
        "TOKEN TELEGRAM": ("TELEGRAM_TOKEN", "BOT_TOKEN"),
        "CLE GEMINI": ("GEMINI_API_KEY", "GOOGLE_API_KEY"),
    }
    print("\\n========== DIAGNOSTIC ENVIRONNEMENT ==========", flush=True)
    for categorie, noms in candidats.items():
        trouve = next((nom for nom in noms if os.getenv(nom, "").strip()), None)
        print(f"{categorie}: " + (f"PRESENT ({trouve})" if trouve else "ABSENT"), flush=True)
        for nom in noms:
            print(f"  - {nom}: {'PRESENT' if os.getenv(nom, '').strip() else 'ABSENT'}", flush=True)
    print("=============================================\\n", flush=True)
    return os.getenv("TELEGRAM_TOKEN", "").strip() or os.getenv("BOT_TOKEN", "").strip()


# ---------- Telegram ----------
def main():
    from telegram import Update, InlineKeyboardButton as B, InlineKeyboardMarkup as K
    from telegram.ext import (Application, CommandHandler, CallbackQueryHandler,
                              MessageHandler, filters)
    # Accès privé : seul le propriétaire autorisé peut utiliser le bot.
    owner = "6597636223"  # identifiant Telegram du propriétaire, verrouillé dans le code
    verrou = asyncio.Lock()
    def ok(u):
        utilisateur = getattr(u, "effective_user", None)
        return bool(owner) and utilisateur is not None and str(utilisateur.id) == owner
    menu = K([[B("🎬 Créer une vidéo", callback_data="new")]])
    fin = K([[B("✅ Terminé, créer la vidéo", callback_data="go")]])

    async def start(u: Update, c):
        if not ok(u):
            await u.message.reply_text("⛔ Accès privé : ce bot est réservé à son propriétaire.")
            return
        await u.message.reply_text("Bienvenue dans ANIME RÉVOLUTION AI 👑", reply_markup=menu)

    async def bouton(u, c):
        q = u.callback_query
        await q.answer()
        if not ok(u): return
        if q.data == "new":
            vider(c)
            c.user_data.update(dir=tempfile.mkdtemp(), pages=[], infos="")
            await q.message.reply_text(
                "📸 Envoie les pages dans l'ordre de lecture.\n"
                "✍️ Puis indique simplement le titre du manga/manhwa et, si tu les connais, les noms des personnages.\n"
                "Exemple : Boruto — personnages : Boruto, Kawaki.\n"
                "Pas besoin de décrire les cheveux ou les vêtements : le narrateur doit utiliser les noms, pas des descriptions physiques.\n"
                "🎙️ La narration sera synchronisée case par case avec l'image affichée.", reply_markup=fin)
            return
        pages, d = c.user_data.get("pages"), c.user_data.get("dir")
        if not pages:
            await q.message.reply_text("Envoie d'abord des images 📸")
            return
        infos = c.user_data["infos"]
        c.user_data.clear()
        await q.message.reply_text(f"⏳ Création avec {len(pages)} images... ça peut être long.")
        succes = False
        try:
            async with verrou:
                video = await creer([p for _, p in sorted(pages)], infos, d)
            with open(video, "rb") as f:
                await q.message.reply_video(f, width=W, height=H, supports_streaming=True,
                    reply_markup=menu, read_timeout=600, write_timeout=600)
            succes = True
            # Garder la vidéo et ses fichiers de travail sur le serveur pendant 2 heures.
            asyncio.create_task(supprimer_apres_deux_heures(d))
        except Exception as e:
            print("ERREUR:", repr(e))
            await q.message.reply_text(f"❌ {str(e)[:300]}", reply_markup=menu)
        finally:
            if not succes:
                shutil.rmtree(d, ignore_errors=True)

    def vider(c):
        if c.user_data.get("dir"): shutil.rmtree(c.user_data["dir"], ignore_errors=True)
        c.user_data.clear()

    async def supprimer_apres_deux_heures(dossier):
        """Conserve le rendu sur le serveur pendant 2 h, puis supprime tout le dossier."""
        try:
            await asyncio.sleep(2 * 60 * 60)
            shutil.rmtree(dossier, ignore_errors=True)
            print(f"NETTOYAGE: dossier temporaire supprimé après 2 h: {dossier}", flush=True)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            print("ERREUR NETTOYAGE:", repr(exc), flush=True)

    async def image(u, c):
        if not ok(u): return
        if "dir" not in c.user_data:
            await u.message.reply_text("Clique d'abord ici :", reply_markup=menu)
            return
        m = u.message
        f = await (m.document or m.photo[-1]).get_file()
        path = f"{c.user_data['dir']}/page{m.message_id}.img"
        await f.download_to_drive(path)
        try:
            with Image.open(path) as check:
                check.verify()
        except Exception:
            os.remove(path)
            await m.reply_text("❌ Image illisible (JPG ou PNG).")
            return
        c.user_data["pages"].append((m.message_id, path))
        await m.reply_text(f"✅ Image {len(c.user_data['pages'])} reçue", reply_markup=fin)

    async def texte(u, c):
        if ok(u) and "dir" in c.user_data:
            c.user_data["infos"] += u.message.text + "\n"
            await u.message.reply_text("✅ Noms notés", reply_markup=fin)

    token_telegram = detecter_environnement()
    if not token_telegram:
        raise RuntimeError(
            "TOKEN TELEGRAM ABSENT : ajoute TELEGRAM_TOKEN (ou BOT_TOKEN) "
            "dans les variables d'environnement de Bot-Hosting."
        )
    app = Application.builder().token(token_telegram).concurrent_updates(False).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CallbackQueryHandler(bouton))
    app.add_handler(MessageHandler(filters.PHOTO | filters.Document.IMAGE, image))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, texte))

    if os.getenv("PORT"):  # Render "Web Service" exige un port ouvert
        class Ping(BaseHTTPRequestHandler):
            def do_GET(self): self.send_response(200); self.end_headers(); self.wfile.write(b"ok")
            def log_message(self, *a): pass
        srv = HTTPServer(("0.0.0.0", int(os.environ["PORT"])), Ping)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
    app.run_polling()

if __name__ == "__main__":
    main()
