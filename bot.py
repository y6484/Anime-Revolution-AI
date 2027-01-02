import os, re, json, asyncio, subprocess, tempfile, shutil, threading, gc, random, urllib.parse, urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer
import cv2, numpy as np

# Limite les threads internes OpenCV pour réduire les buffers RAM simultanés.
cv2.setNumThreads(1)

W, H, FPS = 720, 1280, 30
MODEL = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite")
VOICE = os.getenv("VOICE", "fr-FR-HenriNeural")   # voix d'homme

PROMPT = """Tu es un narrateur YouTube de récaps manga en français, vivant et captivant.
Infos données par l'utilisateur (titre, personnages) : {infos}
Histoire racontée jusqu'ici : {avant}
Analyse cette page. Découpe-la en cases, dans l'ordre de lecture.
Réponds UNIQUEMENT en JSON : {{"cases":[{{"box":[ymin,xmin,ymax,xmax],"focus":[y,x],
"textes":[[ymin,xmin,ymax,xmax]],"narration":"..."}}]}}
Coordonnées de 0 à 1000 sur la page entière. focus = visage ou action principale.
textes = toutes les bulles, cadres de texte et onomatopées.
narration = 1 ou 2 phrases courtes qui racontent l'action et le dialogue (sans les lire mot à mot).
RÈGLE PRIORITAIRE SUR LES PERSONNAGES :
- Dès qu'un personnage est identifiable par les informations de l'utilisateur, le manga ou un nom clairement lisible, utilise son NOM exact.
- Répète le nom du personnage dans CHAQUE phrase où il agit ou parle ; évite « il », « elle », « lui », « le héros » et les descriptions vagues.
- Si plusieurs personnages sont présents, distingue-les par leurs noms et attribue correctement chaque action et chaque dialogue.
- N'invente JAMAIS un nom. Si son identité reste incertaine, écris « le personnage » plutôt qu'un faux nom.
- Les noms fournis par l'utilisateur sont prioritaires ; conserve leur orthographe.
La narration doit rester fidèle aux cases : aucune action, émotion ou parole inventée.
Ignore les pages de crédits ou de publicité : {{"cases":[]}}."""

def analyser(page, infos, avant):
    from google import genai
    from google.genai import types
    client = genai.Client(api_key=os.environ["GEMINI_API_KEY"])
    # Réutilise l'image déjà chargée : évite une seconde copie pleine page en RAM.
    ok, encoded = cv2.imencode(".jpg", page)
    if not ok:
        raise RuntimeError("Impossible de préparer l'image pour l'analyse.")
    img_data = encoded.tobytes()
    del encoded
    img = types.Part.from_bytes(data=img_data, mime_type="image/jpeg")
    r = client.models.generate_content(model=MODEL,
        contents=[img, PROMPT.format(infos=infos or "aucune", avant=avant[-1500:] or "début")],
        config=types.GenerateContentConfig(response_mime_type="application/json"))
    data = json.loads(r.text)
    cases = data.get("cases", []) if isinstance(data, dict) else []
    # Certains retours du modèle contiennent des coordonnées incomplètes.
    # Les valider ici évite le crash « not enough values to unpack » dans px().
    propres = []
    for case in cases if isinstance(cases, list) else []:
        if not isinstance(case, dict):
            continue
        box = case.get("box")
        focus = case.get("focus", [500, 500])
        if (not isinstance(box, (list, tuple)) or len(box) != 4
                or not all(isinstance(v, (int, float)) for v in box)):
            continue
        if (not isinstance(focus, (list, tuple)) or len(focus) != 2
                or not all(isinstance(v, (int, float)) for v in focus)):
            focus = [500, 500]
        textes = case.get("textes", [])
        if not isinstance(textes, list):
            textes = []
        case["focus"] = focus
        case["textes"] = [b for b in textes
                          if isinstance(b, (list, tuple)) and len(b) == 4
                          and all(isinstance(v, (int, float)) for v in b)]
        propres.append(case)
    return propres

def px(box, w, h):
    y0, x0, y1, x1 = box
    return (max(0, int(x0*w/1000)), max(0, int(y0*h/1000)),
            min(w, int(x1*w/1000)), min(h, int(y1*h/1000)))

def preparer(page, case):
    """Recadre d'abord la case, puis efface ses textes dans ce petit extrait."""
    h, w = page.shape[:2]
    x0, y0, x1, y1 = px(case["box"], w, h)
    if x1-x0 < 40 or y1-y0 < 40:
        x0, y0, x1, y1 = 0, 0, w, h

    crop = page[y0:y1, x0:x1]
    ch, cw = crop.shape[:2]
    mask = np.zeros((ch, cw), np.uint8)
    for b in case.get("textes", []):
        bx0, by0, bx1, by1 = px(b, w, h)
        rx0, ry0 = max(0, bx0-x0), max(0, by0-y0)
        rx1, ry1 = min(cw, bx1-x0), min(ch, by1-y0)
        if rx1 > rx0 and ry1 > ry0:
            cv2.rectangle(mask, (rx0, ry0), (rx1, ry1), 255, -1)

    # Le masque et l'inpainting ne portent plus sur toute la page.
    clean = cv2.inpaint(crop, mask, 7, cv2.INPAINT_TELEA) if mask.any() else crop.copy()
    fy, fx = case.get("focus", [500, 500])
    return clean, (fx*w/1000 - x0, fy*h/1000 - y0)

def cadre(img, focus, z, fond_large=None):
    """Image 1080x1920 avec zoom z centré sur le point important."""
    h, w = img.shape[:2]
    if w/h > 1.1:  # case très large : fond flou, sans couper les visages
        left = max(0, int(w/2-h*0.28))
        right = min(w, int(w/2+h*0.28))
        center = img[:, left:right]
        if center.size == 0:
            center = img
        if fond_large is None:
            bg = cadre(center, (center.shape[1]/2, h/2), 1.0)
            bg = (cv2.GaussianBlur(bg, (0, 0), 25) * 0.5).astype(np.uint8)
        else:
            bg = fond_large.copy()
        # Les cases horizontales restent entièrement visibles : largeur pleine,
        # hauteur proportionnelle, centrées sur un fond flou plein écran.
        s = (W / max(1, w)) * z
        visible_h = h * s
        M = np.float32([[s, 0, 0],
                        [0, s, H/2 - visible_h/2]])
        m = cv2.warpAffine(np.full((h, w), 255, np.uint8), M, (W, H))
        fg = cv2.warpAffine(img, M, (W, H), flags=cv2.INTER_CUBIC)
        # Évite le gros tableau temporaire créé par np.where sur 1080x1920.
        cv2.copyTo(fg, m, bg)
        return bg
    s = max(W/w, H/h) * z
    cx = np.clip(focus[0], W/2/s, w - W/2/s)
    cy = np.clip(focus[1], H/2/s, h - H/2/s)
    M = np.float32([[s, 0, W/2 - s*cx], [0, s, H/2 - s*cy]])
    return cv2.warpAffine(img, M, (W, H), flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_REPLICATE)

async def voix(texte, mp3):
    """Voix + temps exact de chaque mot (pour la synchro)."""
    import edge_tts
    mots = []
    com = edge_tts.Communicate(texte, VOICE, rate="+10%", boundary="WordBoundary")
    with open(mp3, "wb") as f:
        async for c in com.stream():
            if c["type"] == "audio":
                f.write(c["data"])
            elif c["type"] == "WordBoundary":
                mots.append((c["offset"]/1e7, (c["offset"]+c["duration"])/1e7, c["text"]))
    return mots

def ts(t):
    c = int(round(t*100))
    return f"{c//360000}:{c//6000%60:02}:{c//100%60:02}.{c%100:02}"

def ass(mots, path):
    """Gros sous-titres : 3 mots, le mot prononcé en jaune."""
    out = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {W}
PlayResY: {H}

[V4+ Styles]
Format: Name,Fontname,Fontsize,PrimaryColour,OutlineColour,BackColour,Bold,BorderStyle,Outline,Shadow,Alignment,MarginL,MarginR,MarginV
Style: S,DejaVu Sans,42,&H00FFFFFF,&H00000000,&H80000000,-1,1,3,1,2,55,55,210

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

def clip(img, focus, mp3, mots, n, d, progress_callback=None):
    """Un clip = une case + sa phrase : l'image dure exactement autant que la voix."""
    ass(mots, f"{d}/{n}.ass")
    frames = int((duree(mp3) + 0.15) * FPS) + 1
    out = f"{d}/{n}.mp4"
    # Capturer l'erreur FFmpeg sans bloquer son flux de sortie.
    with tempfile.TemporaryFile() as ffmpeg_log:
        p = subprocess.Popen(["ffmpeg", "-v", "error", "-y", "-filter_threads", "1", "-f", "rawvideo", "-pix_fmt", "bgr24",
            "-s", f"{W}x{H}", "-r", str(FPS), "-i", "-", "-i", mp3, "-vf", f"ass={d}/{n}.ass",
            "-af", "apad", "-c:v", "libx264", "-threads", "1", "-preset", "ultrafast", "-tune", "zerolatency",
            "-x264-params", "rc-lookahead=0:sync-lookahead=0:bframes=0:ref=1:mbtree=0",
            "-crf", "24", "-maxrate", "3M",
            "-bufsize", "6M", "-pix_fmt", "yuv420p", "-c:a", "aac", "-ar", "44100", "-movflags", "+faststart", "-t",
            str(frames/FPS), out], stdin=subprocess.PIPE, stderr=ffmpeg_log)
        pipe_error = None
        depassement = [False]
        # Le watchdog tue FFmpeg s'il ne consomme plus les images et bloque l'écriture.
        watchdog = threading.Timer(360, lambda: (depassement.__setitem__(0, True), p.kill() if p.poll() is None else None))
        watchdog.daemon = True
        watchdog.start()
        fond_large = None
        if img.shape[1] / max(1, img.shape[0]) > 1.1:
            ih, iw = img.shape[:2]
            left = max(0, int(iw/2-ih*0.28))
            right = min(iw, int(iw/2+ih*0.28))
            center = img[:, left:right]
            if center.size:
                fond_large = cadre(center, (center.shape[1]/2, ih/2), 1.0)
                fond_large = (cv2.GaussianBlur(fond_large, (0, 0), 25) * 0.5).astype(np.uint8)
        try:
            for i in range(frames):
                k = i / max(1, frames-1)
                z = 1.0 + 0.08*k
                frame = cadre(img, focus, z, fond_large)
                # memoryview évite de dupliquer chaque image en bytes avant l'envoi à FFmpeg.
                p.stdin.write(memoryview(frame))
                del frame
                if progress_callback and (i == frames - 1 or i % max(1, frames // 20) == 0):
                    progress_callback(i + 1, frames)
        except BrokenPipeError as exc:
            pipe_error = exc
        finally:
            if p.stdin and not p.stdin.closed:
                try:
                    p.stdin.close()
                except (BrokenPipeError, OSError):
                    pass
        # Le watchdog reste actif jusqu'à la fin réelle de l'encodage,
        # y compris pendant p.wait(), et pas seulement pendant l'envoi des frames.
        try:
            code = p.wait()
        finally:
            watchdog.cancel()
        ffmpeg_log.seek(0)
        detail = ffmpeg_log.read().decode("utf-8", errors="replace").strip()
        if depassement[0]:
            raise RuntimeError("Montage interrompu : FFmpeg est resté bloqué plus de 6 minutes. Relance une création ; les fichiers temporaires seront nettoyés.")
        if code != 0 or pipe_error:
            cause = detail[-1800:] if detail else ("Le système a arrêté FFmpeg avec SIGKILL (-9). Cause probable : mémoire RAM insuffisante pendant l'encodage. La résolution et les buffers ont été réduits ; vérifie aussi la limite mémoire de l'hébergeur." if code == -9 else "FFmpeg s'est arrêté avant la fin du rendu (aucun détail fourni).")
            raise RuntimeError(f"Échec FFmpeg (code {code}) : {cause}")
    return out

def choisir_musique():
    """Choisit une piste instrumentale dynamique sous licence CC0/domaine public."""
    data_dir = os.getenv("DATA_DIR", os.path.join(os.path.dirname(os.path.abspath(__file__)), "data"))
    cache = os.getenv("MUSIC_CACHE_DIR", os.path.join(data_dir, "music"))
    os.makedirs(cache, exist_ok=True)
    # Ne plus réutiliser les anciennes pistes génériques qui donnaient un fond musical fade.
    pistes = [os.path.join(cache, n) for n in os.listdir(cache)
              if n.lower().endswith(".mp3") and n.startswith("epic_")
              and os.path.getsize(os.path.join(cache, n)) > 100_000]
    if len(pistes) < 8:
        try:
            query = ('mediatype:audio AND (licenseurl:http*publicdomain* OR licenseurl:http*zero*) '
                     'AND (title:epic OR title:cinematic OR title:orchestral OR title:trailer '
                     'OR title:action OR subject:cinematic OR subject:orchestral)')
            params = urllib.parse.urlencode({
                "q": query, "fl[]": ["identifier", "title", "licenseurl", "description"],
                "rows": "80", "output": "json"
            }, doseq=True)
            req = urllib.request.Request(
                "https://archive.org/advancedsearch.php?" + params,
                headers={"User-Agent": "MiniStormRecapBot/2.0 (music-library)"})
            with urllib.request.urlopen(req, timeout=15) as response:
                docs = json.loads(response.read(2_000_000).decode("utf-8")).get("response", {}).get("docs", [])
            random.shuffle(docs)
            mots_cles = ("epic", "cinematic", "orchestral", "trailer", "action",
                         "dramatic", "battle", "adventure", "hybrid", "intense")
            for doc in docs:
                ident = doc.get("identifier", "")
                licence = str(doc.get("licenseurl", "")).lower()
                texte_fiche = (str(doc.get("title", "")) + " " +
                               str(doc.get("description", ""))).lower()
                if not ident or not ("publicdomain" in licence or "zero" in licence):
                    continue
                if not any(m in texte_fiche for m in mots_cles):
                    continue
                meta_req = urllib.request.Request(
                    f"https://archive.org/metadata/{urllib.parse.quote(ident)}",
                    headers={"User-Agent": "MiniStormRecapBot/2.0"})
                with urllib.request.urlopen(meta_req, timeout=15) as response:
                    meta = json.loads(response.read(2_000_000).decode("utf-8"))
                meta_licence = str(meta.get("metadata", {}).get("licenseurl", "")).lower()
                if not ("publicdomain" in meta_licence or "zero" in meta_licence):
                    continue
                files = [x for x in meta.get("files", [])
                         if str(x.get("name", "")).lower().endswith(".mp3")
                         and int(x.get("size", 0) or 0) <= 25_000_000
                         and float(x.get("length", 0) or 0) >= 45]
                if not files:
                    continue
                track = random.choice(files)
                filename = os.path.basename(track["name"])
                safe_name = re.sub(r"[^A-Za-z0-9._-]", "_", ident + "_" + filename)
                destination = os.path.join(cache, "epic_" + safe_name)
                if os.path.exists(destination) and os.path.getsize(destination) > 100_000:
                    pistes.append(destination)
                    break
                url = "https://archive.org/download/" + urllib.parse.quote(ident) + "/" + urllib.parse.quote(track["name"])
                download_req = urllib.request.Request(url, headers={"User-Agent": "MiniStormRecapBot/2.0"})
                with urllib.request.urlopen(download_req, timeout=30) as response, open(destination + ".part", "wb") as output:
                    total = 0
                    while True:
                        chunk = response.read(256 * 1024)
                        if not chunk:
                            break
                        total += len(chunk)
                        if total > 25_000_000:
                            raise RuntimeError("Piste audio trop volumineuse")
                        output.write(chunk)
                os.replace(destination + ".part", destination)
                if os.path.getsize(destination) > 100_000:
                    pistes.append(destination)
                    print("MUSIQUE ÉPIQUE AJOUTÉE:", doc.get("title", ident), flush=True)
                    break
                os.remove(destination)
        except Exception as exc:
            print("BIBLIOTHÈQUE MUSICALE ÉPIQUE:", repr(exc), flush=True)
            try:
                for name in os.listdir(cache):
                    if name.endswith(".part"):
                        os.remove(os.path.join(cache, name))
            except OSError:
                pass
    pistes = [p for p in pistes if os.path.isfile(p) and os.path.getsize(p) > 100_000]
    return random.choice(pistes) if pistes else None


def assembler(clips, d, musique=None):
    with open(f"{d}/liste.txt", "w") as f:
        f.writelines(f"file '{os.path.abspath(c)}'\n" for c in clips)
    out = f"{d}/video.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "concat", "-safe", "0",
                    "-i", f"{d}/liste.txt", "-c", "copy", out], check=True)
    if os.path.getsize(out) > 46e6:  # réserve pour la musique sous la limite Telegram
        kb = max(450, int(42e6*8/duree(out)/1000) - 100)
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-filter_threads", "1", "-threads", "1", "-i", out, "-b:v", f"{kb}k",
                        "-b:a", "96k", f"{d}/petit.mp4"], check=True)
        out = f"{d}/petit.mp4"
    if musique:
        mix = f"{d}/video_musique.mp4"
        base = ["ffmpeg", "-v", "error", "-y", "-filter_complex_threads", "1", "-filter_threads", "1", "-threads", "1", "-i", out, "-stream_loop", "-1", "-i", musique]
        # Le sidechain baisse automatiquement la musique quand la narration parle.
        filtre = "[1:a]volume=0.22[bg];[bg][0:a]sidechaincompress=threshold=0.025:ratio=8:attack=20:release=350[duck];[0:a][duck]amix=inputs=2:duration=first:dropout_transition=2:normalize=0,alimiter=limit=0.95[a]"
        cmd = base + ["-filter_complex", filtre, "-map", "0:v:0", "-map", "[a]",
                      "-c:v", "copy", "-threads:a", "1", "-c:a", "aac", "-b:a", "96k", "-shortest", mix]
        try:
            subprocess.run(cmd, check=True)
        except subprocess.CalledProcessError:
            # Compatibilité avec les builds FFmpeg sans sidechaincompress.
            filtre_simple = "[1:a]volume=0.12[bg];[0:a][bg]amix=inputs=2:duration=first:dropout_transition=2:normalize=0[a]"
            subprocess.run(base + ["-filter_complex", filtre_simple, "-map", "0:v:0", "-map", "[a]",
                                   "-c:v", "copy", "-threads:a", "1", "-c:a", "aac", "-b:a", "96k", "-shortest", mix], check=True)
        out = mix
    return out

async def creer(pages, infos, d, progression=None):
    clips, histoire = [], ""
    total_pages = len(pages)
    for page_index, path in enumerate(pages):
        largeur_page = 77 / max(1, total_pages)
        debut_page = 8 + largeur_page * page_index
        fin_page = debut_page + largeur_page
        if progression:
            await progression(int(debut_page), f"Analyse de l'image {page_index+1}/{total_pages}")
        page = cv2.imread(path, cv2.IMREAD_COLOR)
        if page is None:
            raise RuntimeError(f"Image illisible : {os.path.basename(path)}")
        # Optimisation mémoire inspirée du nouveau moteur : réduire uniquement
        # les pages géantes avant analyse. 2200 px conserve assez de détails
        # pour reconnaître les cases, sans charger des images démesurées.
        ph, pw = page.shape[:2]
        max_side = 1800
        if max(ph, pw) > max_side:
            ratio = max_side / max(ph, pw)
            nw, nh = max(1, int(pw * ratio)), max(1, int(ph * ratio))
            reduced = cv2.resize(page, (nw, nh), interpolation=cv2.INTER_AREA)
            del page
            page = reduced
        gc.collect()
        for essai in range(4):
            try:
                cases = await asyncio.to_thread(analyser, page, infos, histoire)
                break
            except Exception:
                if essai == 3: raise
                if progression:
                    await progression(int(debut_page + 2), "Nouvelle tentative d'analyse...")
                await asyncio.sleep(20*(essai+1))   # quota gratuit Gemini
        if progression:
            await progression(int(debut_page + 4), f"{len(cases)} case(s) détectée(s) sur l'image {page_index+1}")
        total_cases = max(1, len(cases))
        for case_index, case in enumerate(cases):
            texte = case.get("narration", "").strip()
            if not texte: continue
            n = len(clips)
            mp3 = f"{d}/{n}.mp3"
            debut_case = debut_page + largeur_page * 0.12 + (largeur_page * 0.88) * (case_index / total_cases)
            fin_case = debut_page + largeur_page * 0.12 + (largeur_page * 0.88) * ((case_index + 1) / total_cases)
            avancement_case = debut_case
            if progression:
                await progression(int(avancement_case), f"Création de la voix — case {case_index+1}/{len(cases)}")
            mots = await voix(texte, mp3)
            img, focus = preparer(page, case)
            if progression:
                await progression(int(avancement_case + 2), f"Montage vidéo — case {case_index+1}/{len(cases)}")
            debut_rendu = int(avancement_case + 2)
            fin_rendu = int(fin_case)
            boucle = asyncio.get_running_loop()
            dernier_rendu_pct = [-1]
            def signaler_rendu(fait, total):
                pct = debut_rendu + int((fin_rendu - debut_rendu) * fait / max(1, total))
                if pct != dernier_rendu_pct[0] and (pct - dernier_rendu_pct[0] >= 2 or fait >= total):
                    dernier_rendu_pct[0] = pct
                    asyncio.run_coroutine_threadsafe(
                        progression(pct, f"🎞️ Encodage FFmpeg — case {case_index+1}/{len(cases)}"),
                        boucle
                    )
            clips.append(await asyncio.to_thread(clip, img, focus, mp3, mots, n, d, signaler_rendu))
            histoire += " " + texte
            del img, focus, mots, texte, case
            gc.collect()
            if progression:
                pct = fin_case
                await progression(int(pct), f"Montage terminé — image {page_index+1}/{total_pages}")
        del page, cases
        gc.collect()
        if progression:
            await progression(int(fin_page),
                               f"Image {page_index+1}/{total_pages} terminée")
    if not clips:
        raise RuntimeError("Aucune case trouvée dans ces images.")
    if progression:
        await progression(88, "Recherche d'une musique libre de droits...")
    musique = await asyncio.to_thread(choisir_musique)
    if progression:
        await progression(90, "Assemblage et mixage audio...")
    video = await asyncio.to_thread(assembler, clips, d, musique)
    if progression:
        await progression(95, "Vidéo prête — préparation de l'envoi Telegram")
    return video

# ---------- Telegram ----------
def main():
    from telegram import Update, InlineKeyboardButton as B, InlineKeyboardMarkup as K, ReplyKeyboardMarkup, BotCommand
    from telegram.ext import (Application, CommandHandler, CallbackQueryHandler,
                              MessageHandler, filters)
    owner = os.getenv("OWNER_ID")
    verrou = asyncio.Lock()
    def ok(u): return not owner or str(u.effective_user.id) == owner
    menu = ReplyKeyboardMarkup(
        [["🎬 CRÉER UN RÉCAP", "🎞️ ANIMER UN MANGA"],
         ["♻️ NOUVEAU PROJET", "ℹ️ AIDE"]],
        resize_keyboard=True, is_persistent=True,
        input_field_placeholder="Choisis une action Mini Storm..."
    )
    fin = K([
        [B("🚀  LANCER LA CRÉATION", callback_data="go")],
        [B("🗑️  SUPPRIMER LA SESSION", callback_data="delete")],
        [B("🏠  MENU PRINCIPAL", callback_data="home")]
    ])

    async def ouvrir_recap(message, c):
        vider(c)
        c.user_data.update(dir=tempfile.mkdtemp(prefix="anime_revolution_"),
                           pages=[], infos="", mode="recap")
        await message.reply_text(
            "📚 MINI STORM — STUDIO DE RÉCAPITULATIF\\n"
            "━━━━━━━━━━━━━━━━━━\\n"
            "📥 Envoie les pages dans l'ordre.\\n"
            "🎨 Les pages noir et blanc pourront être colorisées par Agnes si la clé est configurée.\\n"
            "🌈 Les pages déjà en couleur seront conservées.\\n"
            "🎙️ Ajoute le titre et les noms des personnages.\\n"
            "🎬 Le moteur crée ensuite le récapitulatif vidéo habituel.",
            reply_markup=fin
        )

    async def recap(u: Update, c):
        if ok(u):
            await ouvrir_recap(u.message, c)

    async def start(u: Update, c):
        if ok(u):
            await u.message.reply_text(
                "👑 ANIME RÉVOLUTION AI\\n"
                "━━━━━━━━━━━━━━━━━━\\n"
                "🎞️ Ton studio de récaps manga et manhwa\\n\\n"
                "📥 Envoie tes pages dans l'ordre.\\n"
                "🎙️ Ajoute les noms des personnages pour une narration précise.\\n"
                "⚡ Lance le rendu et reçois ton MP4 ici.\\n\\n"
                "🧹 Les fichiers du serveur sont supprimés après 2 heures.",
                reply_markup=menu
            )

    async def aide(u, c):
        if ok(u):
            await u.message.reply_text(
                "❓ AIDE — ANIME RÉVOLUTION AI\\n\\n"
                "1️⃣ Appuie sur CRÉER UN RÉCAP.\\n"
                "2️⃣ Envoie les pages dans le bon ordre.\\n"
                "3️⃣ Ajoute les noms des personnages si tu les connais.\\n"
                "4️⃣ Appuie sur LANCER LA CRÉATION.\\n\\n"
                "🎬 Le MP4 sera envoyé ici sur Telegram.\\n"
                "🧹 La copie du serveur est supprimée après 2 heures.",
                reply_markup=menu
            )

    async def bouton(u, c):
        q = u.callback_query
        await q.answer()
        if not ok(u): return
        if q.data == "home":
            await q.message.reply_text("👑 MINI STORM — MENU PRINCIPAL", reply_markup=menu)
            return
        if q.data == "anim_new":
            vider(c)
            c.user_data.update(dir=tempfile.mkdtemp(prefix="mini_storm_animation_"),
                               pages=[], infos="", mode="animation")
            await q.message.reply_text(
                "🌍 MINI STORM — STUDIO D'ANIMATION\\n"
                "━━━━━━━━━━━━━━━━━━\\n"
                "📥 Envoie jusqu'à 15 pages dans l'ordre.\\n"
                "🗣️ Tu peux préciser la langue (français, anglais, arabe...).\\n"
                "🎭 Agnes prépare les dialogues et la narration.\\n"
                "⏱️ Durée maximale : 2 minutes.\\n"
                "💡 Envoie les pages en fichier pour préserver la qualité.",
                reply_markup=K([[B("🎞️ CRÉER L'ANIMATION", callback_data="anim_go")],
                                [B("🗑️ SUPPRIMER LA SESSION", callback_data="anim_delete")],
                                [B("🏠 MENU PRINCIPAL", callback_data="home")]])
            )
            return
        if q.data == "anim_delete":
            vider(c)
            await q.message.reply_text("🗑️ Session d'animation supprimée.", reply_markup=menu)
            return
        if q.data == "anim_go":
            pages = c.user_data.get("pages", [])
            d = c.user_data.get("dir")
            if not pages or not d:
                await q.message.reply_text("Envoie d'abord les pages de ton manga 📸")
                return
            if len(pages) > 15:
                await q.message.reply_text("Maximum 15 pages par animation (2 minutes).")
                return
            infos = c.user_data.get("infos", "")
            c.user_data.clear()
            progress_msg = await q.message.reply_text("🌍 MINI STORM — ANIMATION\\n⏳ Préparation avec Agnes...")
            last_pct = [-1]
            async def anim_progress(pct, phase):
                pct = max(1, min(100, int(pct)))
                if pct == last_pct[0]:
                    return
                last_pct[0] = pct
                bar = "█" * (pct // 5) + "░" * (20 - pct // 5)
                try:
                    await progress_msg.edit_text(
                        "🌍 MINI STORM — ANIMATION\\n"
                        f"⚡ {pct}%\\n{bar}\\n🔄 {phase}"
                    )
                except Exception as exc:
                    print("ANIMATION PROGRESS:", repr(exc), flush=True)
            success = False
            try:
                async with verrou:
                    from animation import creer_animation
                    music = await asyncio.to_thread(choisir_musique)
                    video = await creer_animation([p for _, p in sorted(pages)], infos, d,
                                                  anim_progress, music)
                await anim_progress(97, "Envoi de la vidéo sur Telegram...")
                with open(video, "rb") as stream:
                    await q.message.reply_video(stream, width=720, height=1280,
                        supports_streaming=True, reply_markup=menu,
                        read_timeout=600, write_timeout=600)
                success = True
                await anim_progress(100, "Animation envoyée avec succès !")
                asyncio.create_task(supprimer_apres_deux_heures(d))
            except Exception as exc:
                print("ERREUR ANIMATION:", repr(exc), flush=True)
                await q.message.reply_text("❌ Animation impossible : " + str(exc)[:350], reply_markup=menu)
            finally:
                if not success:
                    shutil.rmtree(d, ignore_errors=True)
            return
        if q.data == "help":
            await q.message.reply_text(
                "❓ AIDE — ANIME RÉVOLUTION AI\\n\\n"
                "1. Appuie sur CRÉER UN RÉCAP.\\n"
                "2. Envoie les pages dans l'ordre, de préférence en fichier.\\n"
                "3. Ajoute le titre et les noms des personnages si tu les connais.\\n"
                "4. Appuie une seule fois sur LANCER LA CRÉATION.\\n\\n"
                "La vidéo est envoyée ici sur Telegram. La copie du serveur est supprimée après 2 heures.",
                reply_markup=menu
            )
            return
        if q.data == "delete":
            vider(c)
            await q.message.reply_text("🗑️ Session supprimée. Tu peux commencer un nouveau récap.", reply_markup=menu)
            return
        if q.data == "new":
            await ouvrir_recap(q.message, c)
            return
        pages, d = c.user_data.get("pages"), c.user_data.get("dir")
        if not pages:
            await q.message.reply_text("Envoie d'abord des images 📸")
            return
        infos = c.user_data["infos"]
        c.user_data.clear()
        progression_msg = await q.message.reply_text(
            "╭━━━━━━━━━━━━━━━━━━━━╮\n"
            "┃ 👑 ANIME RÉVOLUTION AI\n"
            "┃ 🎬 STUDIO DE RENDU\n"
            "╰━━━━━━━━━━━━━━━━━━━━╯\n"
            "⏳ DÉMARRAGE — 1%\n"
            "▱▱▱▱▱▱▱▱▱▱\n"
            "⚙️ Préparation du moteur vidéo..."
        )
        dernier_pct = -1
        async def progression(pct, phase):
            nonlocal dernier_pct
            pct = max(1, min(97, int(pct)))
            if pct == dernier_pct:
                return
            dernier_pct = pct
            remplis = pct // 5
            barre = "█" * remplis + "░" * (20-remplis)
            try:
                await progression_msg.edit_text(
                    "╭━━━━━━━━━━━━━━━━━━━━╮\n"
                    "┃ 👑 ANIME RÉVOLUTION AI\n"
                    "┃ 🎬 STUDIO DE RENDU\n"
                    "╰━━━━━━━━━━━━━━━━━━━━╯\n"
                    f"⚡ PROGRESSION — {pct}%\n"
                    f"{barre}\n"
                    f"🔄 {phase}"
                )
            except Exception as exc:
                print("PROGRESSION TELEGRAM:", repr(exc), flush=True)
        succes = False
        try:
            async with verrou:
                await progression(2, "Vérification des couleurs des pages...")
                pages_recap = [p for _, p in sorted(pages)]
                if os.getenv("AGNES_API_KEY", "").strip():
                    from colorization import coloriser_page
                    pages_preparees = []
                    for index, original in enumerate(pages_recap, 1):
                        await progression(3 + int(index * 6 / max(1, len(pages_recap))),
                                           f"Vérification / colorisation — page {index}/{len(pages_recap)}")
                        destination = os.path.join(d, f"page_colorisee_{index}.png")
                        prepared = await asyncio.to_thread(coloriser_page, original, destination)
                        pages_preparees.append(prepared or original)
                    pages_recap = pages_preparees
                else:
                    await progression(9, "Clé Agnes absente : pages originales conservées.")
                async def progression_rendu(pct, phase):
                    await progression(10 + int(max(0, min(97, pct)) * 0.88), phase)
                video = await creer(pages_recap, infos, d, progression_rendu)
            await progression(97, "Envoi de la vidéo dans Telegram...")
            with open(video, "rb") as f:
                await q.message.reply_video(f, width=W, height=H, supports_streaming=True,
                    reply_markup=menu, read_timeout=600, write_timeout=600)
            succes = True
            barre = "█" * 20
            try:
                await progression_msg.edit_text(
                    "╭━━━━━━━━━━━━━━━━━━━━╮\n"
                    "┃ 👑 ANIME RÉVOLUTION AI\n"
                    "┃ ✅ RENDU TERMINÉ\n"
                    "╰━━━━━━━━━━━━━━━━━━━━╯\n"
                    f"⚡ PROGRESSION — 100%\n{barre}\n"
                    "🎬 Vidéo envoyée avec succès sur Telegram !"
                )
            except Exception as exc:
                print("PROGRESSION FINALE TELEGRAM:", repr(exc), flush=True)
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

    def nettoyer_anciens_rendus():
        """Au redémarrage, supprime les anciens dossiers de rendu restés sur le disque."""
        racine = tempfile.gettempdir()
        for nom in os.listdir(racine):
            if not nom.startswith(("anime_revolution_", "mini_storm_animation_")):
                continue
            chemin = os.path.join(racine, nom)
            if os.path.isdir(chemin):
                shutil.rmtree(chemin, ignore_errors=True)
                print(f"NETTOYAGE DEMARRAGE: ancien rendu supprimé: {chemin}", flush=True)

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
        verification = cv2.imread(path)
        image_valide = verification is not None
        del verification
        gc.collect()
        if not image_valide:
            await m.reply_text("❌ Image illisible (JPG ou PNG).")
            return
        if c.user_data.get("mode") == "animation" and len(c.user_data["pages"]) >= 15:
            os.remove(path)
            await m.reply_text("⏱️ Limite de 15 pages atteinte (2 minutes maximum).")
            return
        c.user_data["pages"].append((m.message_id, path))
        # Un seul clavier d'action pour la session : pas de boutons répétés à chaque image.
        clavier = K([[B("🎞️ CRÉER L'ANIMATION", callback_data="anim_go")],
                     [B("🗑️ SUPPRIMER LA SESSION", callback_data="anim_delete")],
                     [B("🏠 MENU PRINCIPAL", callback_data="home")]]) if c.user_data.get("mode") == "animation" else fin
        if len(c.user_data["pages"]) == 1:
            await m.reply_text("✅ Première image reçue. Continue à envoyer les pages, puis lance la création.", reply_markup=clavier)
        else:
            await m.reply_text(f"✅ Image {len(c.user_data['pages'])} reçue.", reply_markup=clavier)

    async def bouton_menu(u, c):
        if not ok(u):
            return
        choix = (u.message.text or "").strip()
        if choix == "🎬 CRÉER UN RÉCAP":
            await recap(u, c)
        elif choix == "🎞️ ANIMER UN MANGA":
            await animer(u, c)
        elif choix == "♻️ NOUVEAU PROJET":
            await recap(u, c)
        elif choix == "ℹ️ AIDE":
            await aide(u, c)

    async def texte(u, c):
        if ok(u) and "dir" in c.user_data:
            c.user_data["infos"] += u.message.text + "\n"
            await u.message.reply_text("✅ Noms notés", reply_markup=fin)

    nettoyer_anciens_rendus()
    app = Application.builder().token(os.environ["TELEGRAM_TOKEN"]).concurrent_updates(False).build()
    # Menu natif Telegram : seuls /start et /aide sont publiés, dans cet ordre.
    async def configurer_commandes(application):
        await application.bot.set_my_commands([
            BotCommand("start", "Ouvrir Mini Storm"),
            BotCommand("recap", "Créer un manga récapitulatif"),
            BotCommand("animer", "Créer une animation manga"),
            BotCommand("aide", "Voir le guide d'utilisation"),
        ])
    app.post_init = configurer_commandes
    async def animer(u: Update, c):
        if not ok(u):
            return
        vider(c)
        c.user_data.update(dir=tempfile.mkdtemp(prefix="mini_storm_animation_"),
                           pages=[], infos="", mode="animation")
        await u.message.reply_text(
            "🌍 MINI STORM — STUDIO D'ANIMATION\\n"
            "━━━━━━━━━━━━━━━━━━\\n"
            "📥 Envoie jusqu'à 15 pages dans l'ordre.\\n"
            "🗣️ Précise la langue si tu le souhaites.\\n"
            "🎭 Agnes prépare dialogues et narration.\\n"
            "⏱️ Maximum 2 minutes par vidéo.\\n"
            "💡 Envoie les pages en fichier pour préserver la qualité.",
            reply_markup=K([[B("🎞️ CRÉER L'ANIMATION", callback_data="anim_go")],
                            [B("🗑️ SUPPRIMER LA SESSION", callback_data="anim_delete")],
                            [B("🏠 MENU PRINCIPAL", callback_data="home")]])
        )

    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("recap", recap))
    app.add_handler(CommandHandler("aide", aide))
    app.add_handler(CommandHandler("animer", animer))
    app.add_handler(CallbackQueryHandler(bouton, block=False))
    app.add_handler(MessageHandler(filters.PHOTO | filters.Document.IMAGE, image))
    app.add_handler(MessageHandler(filters.Regex(r"^(🎬 CRÉER UN RÉCAP|🎞️ ANIMER UN MANGA|♻️ NOUVEAU PROJET|ℹ️ AIDE)$"), bouton_menu))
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
