"""Persistent manga-series progress and Gemini-generated original illustrations."""
import base64
import json
import re
import sqlite3
import urllib.error
import urllib.request
from pathlib import Path

def key_for(title):
    return re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:80] or "manga"

def init(db_path):
    with sqlite3.connect(db_path) as con:
        con.execute("""CREATE TABLE IF NOT EXISTS manga_series (
            user_id INTEGER NOT NULL, manga_key TEXT NOT NULL, title TEXT NOT NULL,
            part INTEGER NOT NULL DEFAULT 0, checkpoint TEXT NOT NULL DEFAULT '',
            updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY(user_id, manga_key))""")

def get_series(db_path, user_id, title):
    init(db_path)
    with sqlite3.connect(db_path) as con:
        row = con.execute("SELECT title,part,checkpoint FROM manga_series WHERE user_id=? AND manga_key=?",
                          (int(user_id), key_for(title))).fetchone()
    return {"title":row[0],"part":row[1],"checkpoint":row[2]} if row else None

def latest_series(db_path, user_id):
    init(db_path)
    with sqlite3.connect(db_path) as con:
        row = con.execute("SELECT title,part,checkpoint FROM manga_series WHERE user_id=? ORDER BY updated_at DESC LIMIT 1",
                          (int(user_id),)).fetchone()
    return {"title":row[0],"part":row[1],"checkpoint":row[2]} if row else None

def save_series(db_path, user_id, title, part, checkpoint):
    init(db_path)
    with sqlite3.connect(db_path) as con:
        con.execute("""INSERT INTO manga_series(user_id,manga_key,title,part,checkpoint,updated_at)
            VALUES(?,?,?,?,?,CURRENT_TIMESTAMP)
            ON CONFLICT(user_id,manga_key) DO UPDATE SET title=excluded.title,
            part=excluded.part,checkpoint=excluded.checkpoint,updated_at=CURRENT_TIMESTAMP""",
            (int(user_id),key_for(title),title,int(part),checkpoint[:4000]))


def list_series(db_path, user_id):
    init(db_path)
    with sqlite3.connect(db_path) as con:
        rows = con.execute("SELECT title,part FROM manga_series WHERE user_id=? ORDER BY updated_at DESC",
                           (int(user_id),)).fetchall()
    return rows

def _post(url, key, payload, timeout):
    req=urllib.request.Request(url+"?key="+key,data=json.dumps(payload).encode(),
        headers={"Content-Type":"application/json"},method="POST")
    try:
        with urllib.request.urlopen(req,timeout=timeout) as response:
            return json.loads(response.read())
    except urllib.error.HTTPError as exc:
        detail=exc.read().decode("utf-8",errors="replace")
        try: detail=json.loads(detail).get("error",{}).get("message",detail)
        except Exception: pass
        raise RuntimeError(f"Gemini HTTP {exc.code}: {str(detail)[:450]}") from None

def _reference_image_parts(paths, limit=8):
    """Prepare ordered manga-page references as compact JPEG parts for Gemini."""
    from PIL import Image
    parts = []
    ordered = list(paths or [])
    if len(ordered) > limit:
        indexes = sorted({round(i * (len(ordered) - 1) / max(1, limit - 1)) for i in range(limit)})
        ordered = [ordered[i] for i in indexes]
    for source in ordered:
        try:
            with Image.open(source) as image:
                image = image.convert("RGB")
                image.thumbnail((1024, 1024))
                import io
                buffer = io.BytesIO()
                image.save(buffer, format="JPEG", quality=82, optimize=True)
                parts.append({"inlineData": {"mimeType": "image/jpeg",
                                             "data": base64.b64encode(buffer.getvalue()).decode("ascii")}})
        except Exception:
            continue
    return parts



def identify_manga(api_key, model, reference_images=None):
    """Identify the manga from the user's uploaded pages before creating an illustrated recap."""
    prompt = (
        "Identify the exact manga or anime franchise shown in the attached page images. "
        "Use visible character designs, names, symbols, uniforms, settings and any readable title clues. "
        "Do not guess from a single generic feature. If the series cannot be identified confidently, "
        "return manga_title as 'UNKNOWN'. Return only valid JSON: "
        '{"manga_title":"exact official title or UNKNOWN","confidence":"high|medium|low"}'
    )
    parts = [{"text": prompt}] + _reference_image_parts(reference_images, limit=8)
    data = _post(
        f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
        api_key,
        {"contents": [{"parts": parts}],
         "generationConfig": {"responseMimeType": "application/json", "temperature": 0.1}},
        120
    )
    try:
        obj = json.loads(data["candidates"][0]["content"]["parts"][0]["text"])
        title = str(obj.get("manga_title", "UNKNOWN")).strip()
        confidence = str(obj.get("confidence", "low")).lower()
        if not title or title.upper() == "UNKNOWN" or confidence == "low":
            raise ValueError("manga non identifié avec assez de certitude")
        return title
    except Exception as exc:
        raise RuntimeError("Identification du manga impossible : " + str(exc)[:180]) from None

def validate_segment_payload(obj):
    """Validate the model response before it can become saved series progress."""
    if not isinstance(obj, dict):
        raise ValueError("la réponse doit être un objet JSON")
    narration = obj.get("narration")
    scenes = obj.get("scenes")
    checkpoint = obj.get("checkpoint")
    if not isinstance(narration, str) or not narration.strip():
        raise ValueError("narration absente ou invalide")
    word_count = len(narration.split())
    if word_count < 60 or word_count > 260:
        raise ValueError(f"longueur de narration incohérente ({word_count} mots)")
    if not isinstance(scenes, list) or len(scenes) != 4:
        raise ValueError("exactement 4 scènes sont requises")
    clean_scenes = []
    for index, scene in enumerate(scenes, start=1):
        if not isinstance(scene, str) or len(scene.strip()) < 12:
            raise ValueError(f"description de scène {index} absente ou trop courte")
        clean_scenes.append(scene.strip())
    if not isinstance(checkpoint, str) or not checkpoint.strip():
        raise ValueError("point de reprise absent ou invalide")
    if len(checkpoint.strip()) > 4000:
        raise ValueError("point de reprise trop long")
    return {"narration": narration.strip(), "scenes": clean_scenes, "checkpoint": checkpoint.strip()}


def create_segment(api_key, model, title, checkpoint, part, reference_images=None):
    continuity=("Continue exactement après ce dernier point validé, sans le répéter : "+checkpoint) if checkpoint else "Commence au début de l'histoire visible dans les pages fournies."
    prompt=f"""Crée un récap narratif fidèle en français pour {title}, partie {part}.
{continuity}
Les images jointes sont les pages du manga envoyées par l'utilisateur, dans l'ordre. Lis-les pour identifier les personnages, leurs vêtements, leurs traits distinctifs, leurs pouvoirs, le lieu et les événements. Raconte uniquement les événements que les pages permettent de comprendre; n'invente pas la suite. Si les pages ne suffisent pas, limite le récit à ce qui est visible et indique clairement ce qui manque.
Narration de 140 à 180 mots, naturelle et dynamique, sans présenter le narrateur et sans décrire les images.
RÈGLE PRIORITAIRE DES PERSONNAGES : cite explicitement le nom de chaque personnage identifié dans chaque passage où il agit ou réagit de façon importante. Quand une action commence, nomme son auteur clairement (ex. « Boruto comprend… ») au lieu d'écrire seulement « il comprend… ». Si plusieurs personnages interagissent, nomme clairement chacun et précise qui agit sur qui. Les pronoms sont autorisés après que l'identité est clairement établie, mais ne doivent jamais rendre l'action ambiguë. Garde les mêmes noms dans tout le récit. Si l'identité n'est pas certaine, ne devine pas : utilise une désignation neutre cohérente.
Fournis exactement 4 descriptions de scènes dans l'ordre du récit. Chaque scène doit être une nouvelle illustration verticale 9:16 en couleur, avec rendu anime/manga cinématographique : cadrages variés, gros plans expressifs, plans larges, éclairage dramatique, décors détaillés et action lisible. Respecte l'apparence reconnaissable des personnages visibles dans les pages de référence (visage, coiffure, vêtements, signes distinctifs et pouvoirs) et garde la même apparence d'une scène à l'autre. Crée de nouvelles compositions cinématographiques qui illustrent les événements; ne reproduis pas exactement une page ou une case, et n'ajoute ni bulle, ni texte, ni logo.
Le checkpoint doit décrire précisément le dernier événement raconté, pour reprendre ensuite sans répétition.
Retourne uniquement un JSON valide : {{ "narration": "...", "scenes": ["...","...","...","..."], "checkpoint": "..." }}"""
    parts = [{"text": prompt}] + _reference_image_parts(reference_images, limit=8)
    data=_post(f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",api_key,
        {"contents":[{"parts":parts}],"generationConfig":{"responseMimeType":"application/json","temperature":0.3}},120)
    try:
        obj=json.loads(data["candidates"][0]["content"]["parts"][0]["text"])
        return validate_segment_payload(obj)
    except Exception as exc:
        raise RuntimeError("Scénario V4 invalide : "+str(exc)[:200]) from None





def generate_scene(api_key, model, description, output, reference_images=None):
    prompt=("Crée une nouvelle illustration verticale 9:16 en couleur, comme un plan d'un anime japonais cinématographique haut de gamme. "+
        "Les images jointes sont les références visuelles originales fournies par l'utilisateur. Respecte fidèlement l'identité visuelle des personnages qui y apparaissent : visage, coiffure, vêtements, proportions, signes distinctifs et pouvoirs. Garde ces caractéristiques cohérentes dans toutes les scènes. "+
        "Ne recopie pas la page ou la case : réinterprète l'événement en une nouvelle composition de cinéma, avec cadrage rapproché ou large adapté à l'action, expressions fortes, éclairage soigné, profondeur et décor détaillé. "+
        description+" Image propre et lisible, sans bulle, texte, sous-titre, logo ni filigrane.")
    parts = [{"text": prompt}] + _reference_image_parts(reference_images, limit=6)
    data=_post(f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",api_key,{
        "contents":[{"parts":parts}],
        "generationConfig":{"responseModalities":["TEXT","IMAGE"],"imageConfig":{"aspectRatio":"9:16","imageSize":"1K"}}
    },240)
    for candidate in data.get("candidates",[]):
        for part in candidate.get("content",{}).get("parts",[]):
            inline=part.get("inlineData") or part.get("inline_data")
            if inline and inline.get("data"):
                path=Path(output); path.parent.mkdir(parents=True,exist_ok=True)
                path.write_bytes(base64.b64decode(inline["data"]))
                if path.stat().st_size<10000: raise RuntimeError("Image générée incomplète.")
                return path
    raise RuntimeError("Gemini n'a renvoyé aucune illustration. Vérifie le modèle image et les quotas.")
