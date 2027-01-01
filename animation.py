import os, json, time, base64, asyncio, subprocess, urllib.request, urllib.error, urllib.parse
import cv2

BASE = os.getenv("AGNES_API_BASE", "https://apihub.agnes-ai.com").rstrip("/")
TEXT_MODEL = "agnes-2.5-flash"
VIDEO_MODEL = "agnes-video-2.5-flash"
SECONDS = 8
MAX_PAGES = 15

def headers():
    key = os.getenv("AGNES_API_KEY", "").strip()
    if not key:
        raise RuntimeError("Ajoute AGNES_API_KEY dans les variables d'environnement de Bot-Hosting.")
    return {"Authorization": "Bearer " + key, "Content-Type": "application/json"}

def api(url, payload=None, timeout=120):
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(url, data=data, headers=headers(), method="POST" if data else "GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read(8000000)
            text = raw.decode("utf-8", "replace").strip()
            if not text:
                raise RuntimeError("Réponse Agnes vide (HTTP %s, endpoint %s). Réessaie dans quelques instants." % (r.status, urllib.parse.urlsplit(url).path))
            try:
                result = json.loads(text)
            except json.JSONDecodeError:
                preview = " ".join(text[:300].split())
                raise RuntimeError("Réponse Agnes non-JSON (HTTP %s, type %s, endpoint %s): %s" % (
                    r.status, r.headers.get("Content-Type", "inconnu"),
                    urllib.parse.urlsplit(url).path, preview or "(vide)"))
            if not isinstance(result, dict):
                raise RuntimeError("Réponse Agnes inattendue (%s) sur %s." % (
                    type(result).__name__, urllib.parse.urlsplit(url).path))
            return result
    except urllib.error.HTTPError as e:
        detail = e.read(1500).decode("utf-8", "replace")
        if e.code == 401: raise RuntimeError("Clé Agnes refusée (401).")
        if e.code == 402: raise RuntimeError("Quota ou crédits Agnes insuffisants (402).")
        if e.code == 429: raise RuntimeError("Quota gratuit Agnes atteint (429). Attends avant de réessayer.")
        raise RuntimeError("Agnes HTTP " + str(e.code) + ": " + detail[:400])

def image_uri(path):
    im = cv2.imread(path)
    if im is None: raise RuntimeError("Une page manga est illisible.")
    h, w = im.shape[:2]
    if max(h, w) > 1280:
        s = 1280 / max(h, w)
        im = cv2.resize(im, (int(w*s), int(h*s)), interpolation=cv2.INTER_AREA)
    ok, enc = cv2.imencode(".jpg", im, [cv2.IMWRITE_JPEG_QUALITY, 82])
    del im
    if not ok: raise RuntimeError("Impossible de préparer la page.")
    return "data:image/jpeg;base64," + base64.b64encode(enc.tobytes()).decode("ascii")

def scene(path, infos, history):
    prompt = ("Analyse cette page de manga. Respecte ce qui est visible, sans inventer. Langue: " +
        (infos or "détecte la langue des bulles, sinon français") + ". Contexte: " + history[-400:] +
        ". Réponds en JSON uniquement: language, visual_prompt, narration, dialogues. "
        "visual_prompt en anglais: animation cinématographique de cette image, garde les mêmes personnages, "
        "vêtements, décor et style. narration: une phrase courte. dialogues: 0 à 2 objets "
        "{speaker,text,voice}, voice male ou female, fidèles aux bulles lisibles. "
        "Si aucune bulle lisible, dialogues vide. Tout doit être prononcé en moins de 7 secondes.")
    request = {"messages": [{"role":"user","content":[
        {"type":"text","text":prompt},{"type":"image_url","image_url":{"url":image_uri(path)}}]}],
        "temperature":0.3,"max_tokens":600}
    try:
        data = api(BASE + "/v1/chat/completions", {"model": TEXT_MODEL, **request})
    except RuntimeError as exc:
        # Si le canal Agnes 2.5 est indisponible, utiliser le modèle vision
        # 2.0 compatible. Ne basculer que sur cette erreur de disponibilité.
        message = str(exc).lower()
        unavailable = ("get_channel_failed" in message or
                       ("temporarily unavailable" in message and "agnes-2.5-flash" in message))
        if not unavailable:
            raise
        try:
            data = api(BASE + "/v1/chat/completions", {"model": "agnes-2.0-flash", **request})
        except RuntimeError as fallback_exc:
            raise RuntimeError("Agnes Vision 2.5 est indisponible et le modèle de secours 2.0 a également échoué : " + str(fallback_exc)[:260])
    try:
        raw = data["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError):
        raise RuntimeError("Agnes Vision n'a pas retourné de contenu exploitable.")
    if isinstance(raw, list): raw = "".join(x.get("text","") for x in raw if isinstance(x,dict))
    raw = str(raw or "").strip().strip(chr(96)).replace("json\n", "", 1)
    a, b = raw.find("{"), raw.rfind("}")
    if a < 0 or b <= a:
        raise RuntimeError("Agnes Vision a renvoyé une réponse vide ou sans JSON. Réessaie cette page.")
    try:
        result = json.loads(raw[a:b+1])
    except json.JSONDecodeError as exc:
        raise RuntimeError("JSON de scène Agnes invalide (position %s)." % exc.pos)
    if not result.get("visual_prompt"): raise RuntimeError("Agnes n'a pas décrit la scène.")
    dialogues = result.get("dialogues") or []
    result["dialogues"] = [x for x in dialogues[:2]
                           if isinstance(x, dict) and str(x.get("text", "")).strip()]
    return result

def generate(path, prompt, target):
    payload = {"model":VIDEO_MODEL,"prompt":prompt +
        ". Preserve original manga characters and art style; animate only visible action; no captions.",
        "mode":"keyframe","first_frame":image_uri(path),"seconds":str(SECONDS),
        "size":"720P","n":1}
    # La file gratuite Agnes peut rester saturée longtemps. Attendre progressivement,
    # sans renvoyer une demande qui aurait déjà été acceptée.
    job = None
    retry_delays = (0, 30, 60, 120, 180, 180, 180, 150)  # 15 minutes maximum
    for attempt, delay in enumerate(retry_delays):
        if delay:
            time.sleep(delay)
        try:
            job = api(BASE + "/v1/videos", payload, timeout=180)
            break
        except RuntimeError as exc:
            if "video_queue_full" not in str(exc):
                raise
            if attempt == len(retry_delays) - 1:
                raise RuntimeError("Agnes garde sa file vidéo saturée après 15 minutes d'attente. Aucune vidéo n'a été lancée. Réessaie plus tard, de préférence hors des heures de pointe.")
    if job is None:
        raise RuntimeError("Agnes n'a pas accepté la demande vidéo.")
    vid = job.get("video_id") or job.get("id") or job.get("task_id")
    if not vid: raise RuntimeError("Agnes n'a pas retourné de video_id.")
    deadline, wait = time.time()+1200, 15
    while time.time() < deadline:
        time.sleep(wait)
        poll = BASE + "/agnesapi?" + urllib.parse.urlencode({"video_id":vid,"model_name":VIDEO_MODEL})
        try:
            status = api(poll, timeout=60)
        except RuntimeError as exc:
            if "429" in str(exc):
                time.sleep(35)
                continue
            raise
        video_url = status.get("url") or (status.get("metadata") or {}).get("url")
        if status.get("status") == "completed" and video_url:
            status["url"] = video_url
            break
        if status.get("status") == "failed": raise RuntimeError("Agnes: " + str(status.get("error") or "animation échouée")[:250])
        wait = min(30, wait+3)
    else: raise RuntimeError("Agnes dépasse le délai de 20 minutes.")
    req = urllib.request.Request(status["url"], headers={"User-Agent":"MiniStorm/1.0"})
    with urllib.request.urlopen(req, timeout=180) as r, open(target,"wb") as f:
        total = 0
        while True:
            block = r.read(262144)
            if not block: break
            total += len(block)
            if total > 80000000: raise RuntimeError("Séquence Agnes trop volumineuse.")
            f.write(block)
    if os.path.getsize(target) < 20000: raise RuntimeError("Vidéo Agnes incomplète.")

def voice_name(language, gender):
    lang = str(language or "").lower()
    female = str(gender).lower() == "female"
    if lang.startswith("en"): return "en-US-JennyNeural" if female else "en-US-GuyNeural"
    if lang.startswith("es"): return "es-ES-ElviraNeural" if female else "es-ES-AlvaroNeural"
    if lang.startswith("pt"): return "pt-BR-FranciscaNeural" if female else "pt-BR-AntonioNeural"
    if lang.startswith("ar"): return "ar-EG-SalmaNeural" if female else "ar-EG-ShakirNeural"
    return "fr-FR-DeniseNeural" if female else "fr-FR-HenriNeural"

async def make_audio(s, folder, i):
    import edge_tts
    lines = []
    if s.get("narration"): lines.append((s["narration"], "male"))
    for d in s.get("dialogues",[]): lines.append((str(d.get("text",""))[:180], d.get("voice","female")))
    if not lines: raise RuntimeError("Aucun dialogue ni narration pour cette page.")
    files = []
    for n, (txt, gender) in enumerate(lines):
        p = os.path.join(folder, "voice_%d_%d.mp3" % (i,n))
        stream = edge_tts.Communicate(txt, voice_name(s.get("language"), gender), rate="+15%")
        with open(p,"wb") as f:
            async for part in stream.stream():
                if part.get("type") == "audio": f.write(part["data"])
        files.append(p)
    listing = os.path.join(folder, "voice_%d.txt" % i)
    with open(listing,"w") as f:
        for p in files: f.write("file '" + os.path.abspath(p).replace("'","'\\''") + "'\n")
    out = os.path.join(folder, "voice_%d.mp3" % i)
    subprocess.run(["ffmpeg","-v","error","-y","-f","concat","-safe","0","-i",listing,"-c:a","libmp3lame",out],check=True)
    return out

def attach(video, audio, target):
    subprocess.run(["ffmpeg","-v","error","-y","-i",video,"-i",audio,"-map","0:v:0","-map","1:a:0",
        "-vf","scale=720:1280:force_original_aspect_ratio=increase,crop=720:1280,fps=30",
        "-c:v","libx264","-preset","ultrafast","-crf","25","-threads","1",
        "-c:a","aac","-b:a","96k","-af","apad","-t",str(SECONDS),target],check=True)

def assemble(clips, folder, music):
    listing = os.path.join(folder, "clips.txt")
    with open(listing, "w") as f:
        for path in clips:
            f.write("file '" + os.path.abspath(path).replace("'", "'\\''") + "'\n")
    joined = os.path.join(folder, "animation_joined.mp4")
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "concat", "-safe", "0",
        "-i", listing, "-c:v", "libx264", "-preset", "ultrafast", "-crf", "25",
        "-threads", "1", "-c:a", "aac", "-b:a", "96k", joined], check=True)
    result = joined
    if music and os.path.isfile(music):
        final = os.path.join(folder, "animation_final.mp4")
        filt = "[1:a]volume=0.13[bg];[0:a][bg]amix=inputs=2:duration=first:normalize=0[a]"
        try:
            subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", joined, "-stream_loop", "-1",
                "-i", music, "-filter_complex", filt, "-map", "0:v:0", "-map", "[a]",
                "-c:v", "copy", "-c:a", "aac", "-shortest", final], check=True)
            result = final
        except subprocess.CalledProcessError:
            pass
    if os.path.getsize(result) > 46000000:
        compact = os.path.join(folder, "animation_telegram.mp4")
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", result, "-b:v", "2400k",
            "-maxrate", "2400k", "-bufsize", "4800k", "-b:a", "96k",
            "-c:v", "libx264", "-preset", "ultrafast", "-threads", "1", compact], check=True)
        result = compact
    return result

async def creer_animation(pages, infos, folder, progression=None, music=None):
    if not os.getenv("AGNES_API_KEY","").strip():
        raise RuntimeError("Ajoute AGNES_API_KEY dans Bot-Hosting.")
    if not pages: raise RuntimeError("Envoie au moins une page manga.")
    if len(pages) > MAX_PAGES: raise RuntimeError("Maximum 15 pages, soit 2 minutes d'animation.")
    clips, history = [], ""
    for i, page in enumerate(pages):
        base = int(i*88/len(pages))
        if progression: await progression(max(2,base+1),"Agnes analyse la page %d/%d"%(i+1,len(pages)))
        s = await asyncio.to_thread(scene,page,infos,history)
        if progression: await progression(base+max(2,int(20/len(pages))),"Agnes anime la scène %d/%d"%(i+1,len(pages)))
        raw = os.path.join(folder,"agnes_%d.mp4"%i)
        await asyncio.to_thread(generate,page,s["visual_prompt"],raw)
        if progression: await progression(base+max(3,int(70/len(pages))),"Création des voix et dialogues...")
        audio = await make_audio(s,folder,i)
        clip = os.path.join(folder,"scene_%d.mp4"%i)
        await asyncio.to_thread(attach,raw,audio,clip)
        clips.append(clip)
        history = (history+" "+s.get("narration",""))[-700:]
    if progression: await progression(93,"Assemblage des scènes et de la musique...")
    result = await asyncio.to_thread(assemble,clips,folder,music)
    if progression: await progression(97,"Animation prête, envoi Telegram...")
    return result
