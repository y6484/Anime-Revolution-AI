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




def _generate_cloudflare_scene(description, output, reference_images):
    """Generate a new anime scene with Cloudflare FLUX.2 Klein and up to four manga references."""
    import os
    import io
    import uuid
    from PIL import Image

    account_id = os.getenv("CLOUDFLARE_ACCOUNT_ID", "").strip()
    api_token = os.getenv("CLOUDFLARE_API_TOKEN", "").strip()
    if not (account_id and api_token):
        raise RuntimeError(
            "Générateur d'illustrations non configuré. Il faut CLOUDFLARE_ACCOUNT_ID "
            "et CLOUDFLARE_API_TOKEN dans KELVHOST. Aucun paiement ne doit être activé."
        )

    # Select pages spread across the chapter, then shrink references below 512x512 as required.
    sources = list(reference_images or [])
    if len(sources) > 4:
        indexes = sorted({round(i * (len(sources) - 1) / 3) for i in range(4)})
        sources = [sources[i] for i in indexes]

    boundary = "----AnimeRevolution" + uuid.uuid4().hex
    chunks = []

    def add_field(name, value, filename=None, content_type=None):
        chunks.append(("--" + boundary + "\r\n").encode("ascii"))
        disposition = f'Content-Disposition: form-data; name="{name}"'
        if filename:
            disposition += f'; filename="{filename}"'
        chunks.append((disposition + "\r\n").encode("utf-8"))
        if content_type:
            chunks.append((f"Content-Type: {content_type}\r\n").encode("ascii"))
        chunks.append(b"\r\n")
        chunks.append(value if isinstance(value, bytes) else str(value).encode("utf-8"))
        chunks.append(b"\r\n")

    prompt = (
        "Create a brand-new polished 2D Japanese anime illustration in vertical portrait composition. "
        "The attached manga images are identity references, not optional inspiration. Preserve the exact "
        "recognizable character identities from the references: face shape, hairstyle, hair color, outfit, "
        "body proportions, symbols, accessories and powers. Keep the same characters visually consistent. "
        "The scene must belong to the same manga universe as the references; do not introduce unrelated "
        "fantasy characters, random armor, or a different anime style. Re-stage the described event as a "
        "new cinematic anime shot, not a copied manga panel. Use expressive close-up framing where suitable, "
        "clear action, detailed setting, clean line art and rich coherent color. No text, speech bubbles, "
        "captions, logo or watermark. Scene description: " + str(description)
    )
    add_field("prompt", prompt)
    add_field("width", "720")
    add_field("height", "1280")
    add_field("guidance", "4")

    added = 0
    for index, source in enumerate(sources):
        try:
            with Image.open(source) as image:
                image = image.convert("RGB")
                image.thumbnail((500, 500))
                buffer = io.BytesIO()
                image.save(buffer, format="JPEG", quality=82, optimize=True)
                add_field(f"input_image_{added}", buffer.getvalue(),
                          f"reference_{added}.jpg", "image/jpeg")
                added += 1
        except Exception:
            continue

    if added == 0:
        raise RuntimeError("Aucune page de manga exploitable pour guider l'illustration.")

    chunks.append(("--" + boundary + "--\r\n").encode("ascii"))
    body = b"".join(chunks)
    url = (
        "https://api.cloudflare.com/client/v4/accounts/" + account_id
        + "/ai/run/@cf/black-forest-labs/flux-2-klein-4b"
    )
    request = urllib.request.Request(
        url, data=body,
        headers={
            "Authorization": "Bearer " + api_token,
            "Content-Type": "multipart/form-data; boundary=" + boundary,
            "Accept": "image/*, application/json"
        },
        method="POST"
    )
    try:
        with urllib.request.urlopen(request, timeout=300) as response:
            result_bytes = response.read()
            content_type = response.headers.get("Content-Type", "")
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        try:
            parsed = json.loads(detail)
            detail = parsed.get("errors", [{}])[0].get("message") or parsed.get("result", {}).get("error") or detail
        except Exception:
            pass
        raise RuntimeError(f"Cloudflare image HTTP {exc.code}: {str(detail)[:400]}") from None

    # Workers AI image endpoints may return image bytes directly or a JSON result with base64.
    image_bytes = result_bytes
    if "json" in content_type.lower() or result_bytes[:1] in (b"{", b"["):
        try:
            parsed = json.loads(result_bytes.decode("utf-8"))
            result = parsed.get("result", parsed)
            encoded = result.get("image") or result.get("data") or result.get("output")
            if isinstance(encoded, list):
                encoded = "".join(chr(x) for x in encoded)
            if isinstance(encoded, str):
                image_bytes = base64.b64decode(encoded)
            else:
                raise ValueError("champ image absent")
        except Exception as exc:
            raise RuntimeError("Cloudflare n'a pas renvoyé une image exploitable : " + str(exc)[:180]) from None

    if len(image_bytes) < 10000:
        raise RuntimeError("Cloudflare a renvoyé une image vide ou incomplète.")
    path = Path(output)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(image_bytes)
    return path


def generate_scene(api_key, model, description, output, reference_images=None):
    import os
    if os.getenv("CLOUDFLARE_ACCOUNT_ID") and os.getenv("CLOUDFLARE_API_TOKEN"):
        return _generate_cloudflare_scene(description, output, reference_images)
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
