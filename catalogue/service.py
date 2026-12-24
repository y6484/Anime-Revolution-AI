"""Metadata-only manga/manhwa catalogue.

AniList is used only for work metadata. Chapter reading and media retrieval are
never scraped or downloaded here; official platform links are provided for the
user to open themselves.
"""
import json
import re
import sqlite3
import urllib.error
import urllib.request
from html import escape
from pathlib import Path

ANILIST_URL = "https://graphql.anilist.co"
QUERY = """
query ($search: String!) {
  Page(page: 1, perPage: 8) {
    media(search: $search, type: MANGA, sort: SEARCH_MATCH) {
      id
      title { romaji english native }
      description(asHtml: false)
      format
      status
      genres
      siteUrl
      coverImage { large }
      countryOfOrigin
      chapters
      volumes
    }
  }
}
"""

OFFICIAL_PLATFORMS = [
    ("MANGA Plus", "https://mangaplus.shueisha.co.jp/"),
    ("WEBTOON", "https://www.webtoons.com/"),
    ("Tapas", "https://tapas.io/"),
]

def _request_anilist(title, timeout=12):
    payload = json.dumps({
        "query": QUERY,
        "variables": {"search": title}
    }).encode("utf-8")
    req = urllib.request.Request(
        ANILIST_URL, data=payload,
        headers={"Content-Type": "application/json", "Accept": "application/json",
                 "User-Agent": "AnimeRevolutionCatalogue/1.0"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as response:
            data = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raise RuntimeError(f"Catalogue fournisseur indisponible (HTTP {exc.code}).") from None
    except (urllib.error.URLError, TimeoutError):
        raise RuntimeError("Connexion au catalogue impossible. Réessaie dans quelques instants.") from None
    except (ValueError, OSError):
        raise RuntimeError("Réponse invalide du catalogue.") from None
    if data.get("errors"):
        raise RuntimeError("Le fournisseur a refusé la recherche ou applique une limite temporaire.")
    return data.get("data", {}).get("Page", {}).get("media", [])

def init(db_path):
    with sqlite3.connect(db_path) as con:
        con.execute("""CREATE TABLE IF NOT EXISTS catalogue_favourites (
            user_id INTEGER NOT NULL,
            anilist_id INTEGER NOT NULL,
            title TEXT NOT NULL,
            media_type TEXT NOT NULL DEFAULT 'manga',
            official_url TEXT NOT NULL DEFAULT '',
            updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY(user_id, anilist_id)
        )""")
        con.execute("""CREATE TABLE IF NOT EXISTS catalogue_progress (
            user_id INTEGER NOT NULL,
            anilist_id INTEGER NOT NULL,
            title TEXT NOT NULL,
            last_chapter TEXT NOT NULL DEFAULT '',
            updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY(user_id, anilist_id)
        )""")

def _clean_description(value, limit=380):
    text = re.sub(r"<[^>]+>", " ", value or "")
    text = re.sub(r"\s+", " ", text).strip()
    return text[:limit] + ("…" if len(text) > limit else "")

def normalize(item):
    title_obj = item.get("title") or {}
    title = title_obj.get("english") or title_obj.get("romaji") or title_obj.get("native") or "Titre inconnu"
    origin = (item.get("countryOfOrigin") or "").upper()
    media_type = "manhwa/webtoon" if origin == "KR" else "manga" if origin == "JP" else "œuvre"
    return {
        "id": int(item["id"]),
        "title": title,
        "native_title": title_obj.get("native") or "",
        "description": _clean_description(item.get("description")),
        "format": item.get("format") or "Non précisé",
        "status": item.get("status") or "Non précisé",
        "genres": item.get("genres") or [],
        "url": item.get("siteUrl") or "https://anilist.co/",
        "cover": (item.get("coverImage") or {}).get("large") or "",
        "origin": origin,
        "media_type": media_type,
        "chapters": item.get("chapters"),
    }

def search(title, limit=8):
    title = (title or "").strip()
    if len(title) < 2:
        raise ValueError("Écris au moins deux caractères pour rechercher un titre.")
    if len(title) > 80:
        raise ValueError("Le titre est trop long (80 caractères maximum).")
    results = [_ for _ in (_normalize for _normalize in map(normalize, _request_anilist(title)))][:limit]
    return results

def save_favourite(db_path, user_id, work):
    init(db_path)
    with sqlite3.connect(db_path) as con:
        con.execute("""INSERT INTO catalogue_favourites(user_id,anilist_id,title,media_type,official_url,updated_at)
            VALUES(?,?,?,?,?,CURRENT_TIMESTAMP)
            ON CONFLICT(user_id,anilist_id) DO UPDATE SET title=excluded.title,
            media_type=excluded.media_type,official_url=excluded.official_url,updated_at=CURRENT_TIMESTAMP""",
            (int(user_id), int(work["id"]), work["title"], work["media_type"], work["url"]))

def list_favourites(db_path, user_id):
    init(db_path)
    with sqlite3.connect(db_path) as con:
        return con.execute("""SELECT anilist_id,title,media_type,official_url
            FROM catalogue_favourites WHERE user_id=? ORDER BY updated_at DESC""",
            (int(user_id),)).fetchall()

def set_progress(db_path, user_id, work_id, title, chapter):
    init(db_path)
    with sqlite3.connect(db_path) as con:
        con.execute("""INSERT INTO catalogue_progress(user_id,anilist_id,title,last_chapter,updated_at)
            VALUES(?,?,?,?,CURRENT_TIMESTAMP)
            ON CONFLICT(user_id,anilist_id) DO UPDATE SET title=excluded.title,
            last_chapter=excluded.last_chapter,updated_at=CURRENT_TIMESTAMP""",
            (int(user_id), int(work_id), title, str(chapter)[:80]))

def official_search_links(title):
    # Search landing pages only. No claim is made that a title/chapter is present.
    from urllib.parse import quote_plus
    q = quote_plus(title)
    return [
        ("MANGA Plus — rechercher", f"https://mangaplus.shueisha.co.jp/search?title={q}"),
        ("WEBTOON — rechercher", f"https://www.webtoons.com/en/search?keyword={q}"),
        ("Tapas — rechercher", f"https://tapas.io/search?q={q}"),
    ]

def format_results(results):
    if not results:
        return "Aucun titre correspondant trouvé dans le catalogue de métadonnées."
    lines = ["🔎 <b>Résultats du catalogue</b>", "Les résultats décrivent les œuvres ; ils ne garantissent pas l'accès aux chapitres."]
    for i, work in enumerate(results, 1):
        title = escape(work["title"])
        kind = escape(work["media_type"])
        fmt = escape(str(work["format"]))
        desc = escape(work["description"] or "Aucun synopsis disponible.")
        lines.append(f"\n<b>{i}. {title}</b> — {kind}\nFormat : {fmt}\n{desc}\n<a href=\"{escape(work['url'], quote=True)}\">Fiche AniList</a>")
    return "\n".join(lines)
