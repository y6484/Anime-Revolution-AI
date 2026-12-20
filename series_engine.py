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

def create_segment(api_key, model, title, checkpoint, part):
    continuity=("Continue exactement après ce dernier point validé, sans le répéter : "+checkpoint) if checkpoint else "Commence au début de l'histoire."
    prompt=f"""Crée un récap narratif original en français pour {title}, partie {part}.
{continuity}
Raconte une portion consécutive connue de l'histoire, sans inventer d'événements et sans recopier de dialogues. Si tu n'es pas sûr de la suite canonique, dis-le clairement au lieu d'inventer. Narration 140 à 180 mots, accroche naturelle, pas de commentaire sur les images.
Fournis exactement 4 descriptions de scènes dans l'ordre, pour des illustrations verticales 9:16 de style animation japonaise cinématographique. Les personnages visuels doivent être des designs originaux non copiés des designs officiels; aucune page manga, bulle, lettre ou logo.
Le checkpoint doit décrire précisément le dernier événement raconté.
Retourne uniquement un JSON valide : {{ "narration": "...", "scenes": ["...","...","...","..."], "checkpoint": "..." }}"""
    data=_post(f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",api_key,
        {"contents":[{"parts":[{"text":prompt}]}],"generationConfig":{"responseMimeType":"application/json","temperature":0.4}},120)
    try:
        obj=json.loads(data["candidates"][0]["content"]["parts"][0]["text"])
        if len(obj["scenes"])!=4 or not obj["narration"] or not obj["checkpoint"]: raise ValueError("champs incomplets")
        return obj
    except Exception as exc:
        raise RuntimeError("Scénario V4 invalide : "+str(exc)[:200]) from None

def generate_scene(api_key, model, description, output):
    prompt=("Illustration verticale 9:16 originale, style animation japonaise cinématographique. "+
        description+" Personnages aux designs originaux non identifiables, sans copier un manga existant. "+
        "Composition claire, sujet lisible, décor détaillé, aucune écriture, bulle, logo ou filigrane.")
    data=_post(f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",api_key,{
        "contents":[{"parts":[{"text":prompt}]}],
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
