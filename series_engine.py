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

def create_segment(api_key, model, title, checkpoint, part, reference_images=None):
    continuity=("Continue exactement après ce dernier point validé, sans le répéter : "+checkpoint) if checkpoint else "Commence au début de l'histoire visible dans les pages fournies."
    prompt=f"""Crée un récap narratif fidèle en français pour {title}, partie {part}.
{continuity}
Les images jointes sont les pages du manga envoyées par l'utilisateur, dans l'ordre. Lis-les pour identifier les personnages, leurs vêtements, leurs traits distinctifs, leurs pouvoirs, le lieu et les événements. Raconte uniquement les événements que les pages permettent de comprendre; n'invente pas la suite. Si les pages ne suffisent pas, limite le récit à ce qui est visible et indique clairement ce qui manque.
Narration de 140 à 180 mots, naturelle et dynamique, sans présenter le narrateur et sans décrire les images.
Fournis exactement 4 descriptions de scènes dans l'ordre du récit. Chaque scène doit être une nouvelle illustration verticale 9:16 en couleur, avec rendu anime/manga cinématographique : cadrages variés, gros plans expressifs, plans larges, éclairage dramatique, décors détaillés et action lisible. Respecte l'apparence reconnaissable des personnages visibles dans les pages de référence (visage, coiffure, vêtements, signes distinctifs et pouvoirs) et garde la même apparence d'une scène à l'autre. Crée de nouvelles compositions cinématographiques qui illustrent les événements; ne reproduis pas exactement une page ou une case, et n'ajoute ni bulle, ni texte, ni logo.
Le checkpoint doit décrire précisément le dernier événement raconté, pour reprendre ensuite sans répétition.
Retourne uniquement un JSON valide : {{ "narration": "...", "scenes": ["...","...","...","..."], "checkpoint": "..." }}"""
    parts = [{"text": prompt}] + _reference_image_parts(reference_images, limit=8)
    data=_post(f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",api_key,
        {"contents":[{"parts":parts}],"generationConfig":{"responseMimeType":"application/json","temperature":0.3}},120)
    try:
        obj=json.loads(data["candidates"][0]["content"]["parts"][0]["text"])
        if len(obj["scenes"])!=4 or not obj["narration"] or not obj["checkpoint"]: raise ValueError("champs incomplets")
        return obj
    except Exception as exc:
        raise RuntimeError("Scénario V4 invalide : "+str(exc)[:200]) from None



def _generate_cloudinary_scene(description, output, reference_images):
    """Generate a vertical scene guided by up to four uploaded manga references."""
    import os
    import urllib.request
    import urllib.error
    import cloudinary
    import cloudinary.uploader

    cloud_name = os.getenv("CLOUDINARY_CLOUD_NAME", "").strip()
    api_key = os.getenv("CLOUDINARY_API_KEY", "").strip()
    api_secret = os.getenv("CLOUDINARY_API_SECRET", "").strip()
    if not (cloud_name and api_key and api_secret):
        raise RuntimeError("Cloudinary non configuré : renseigne CLOUDINARY_CLOUD_NAME, CLOUDINARY_API_KEY et CLOUDINARY_API_SECRET dans l'hébergeur.")

    cloudinary.config(cloud_name=cloud_name, api_key=api_key, api_secret=api_secret, secure=True)
    sources = list(reference_images or [])
    if len(sources) > 4:
        indexes = sorted({round(i * (len(sources) - 1) / 3) for i in range(4)})
        sources = [sources[i] for i in indexes]

    uploaded = []
    try:
        refs = []
        for source in sources:
            result = cloudinary.uploader.upload(
                str(source), resource_type="image",
                folder="anime-revolution/manga-references"
            )
            uploaded.append(result.get("public_id"))
            refs.append({"source_type": "managed_asset", "asset_id": result["asset_id"]})

        if not refs:
            raise RuntimeError("Aucune page de manga utilisable comme référence.")

        prompt = (
            "Create a brand-new cinematic Japanese anime illustration in vertical 9:16. "
            "Use reference [1] as the primary guide for the exact character identity, face, hair, "
            "clothes, colors and distinctive traits; use the other references for continuity and story context. "
            "Do not copy a manga panel or page. Re-stage the described event as a polished colored anime frame, "
            "with expressive close-up composition, detailed environment, dramatic but readable lighting, "
            "consistent character design, clean line art and rich color. No speech bubbles, no lettering, "
            "no subtitles, no logo, no watermark. Scene: " + description
        )
        payload = {
            "prompt": prompt,
            "reference_images": refs,
            "model": {"mode": "auto", "preference": "economy"},
            "image_size": {"aspect_ratio": "9:16", "resolution": "1K"},
            "format": "jpg",
            "target": {"target_type": "temporary"}
        }
        auth = base64.b64encode((api_key + ":" + api_secret).encode("utf-8")).decode("ascii")
        request = urllib.request.Request(
            f"https://api.cloudinary.com/v2/generate/{cloud_name}/image_to_image",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Authorization": "Basic " + auth, "Content-Type": "application/json"},
            method="POST"
        )
        try:
            with urllib.request.urlopen(request, timeout=300) as response:
                data = json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")
            try:
                detail = json.loads(detail).get("error", {}).get("message", detail)
            except Exception:
                pass
            raise RuntimeError(f"Cloudinary HTTP {exc.code}: {str(detail)[:350]}") from None

        assets = data.get("data", {}).get("assets", [])
        image_url = next((item.get("secure_url") for item in assets if item.get("secure_url")), None)
        if not image_url:
            raise RuntimeError("Cloudinary n'a renvoyé aucune URL d'illustration.")
        with urllib.request.urlopen(image_url, timeout=180) as response:
            image_bytes = response.read()
        if len(image_bytes) < 10000:
            raise RuntimeError("Cloudinary a renvoyé une image incomplète.")
        path = Path(output)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(image_bytes)
        return path
    finally:
        for public_id in uploaded:
            if public_id:
                try:
                    cloudinary.uploader.destroy(public_id, resource_type="image", invalidate=True)
                except Exception:
                    pass


def generate_scene(api_key, model, description, output, reference_images=None):
    import os
    if (os.getenv("CLOUDINARY_CLOUD_NAME") and os.getenv("CLOUDINARY_API_KEY")
            and os.getenv("CLOUDINARY_API_SECRET")):
        return _generate_cloudinary_scene(description, output, reference_images)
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
