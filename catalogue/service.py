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
      startDate { year }
      staff(perPage: 3, sort: RELEVANCE) { edges { node { name { full } } role } }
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
        "volumes": item.get("volumes"),
        "year": (item.get("startDate") or {}).get("year"),
        "authors": list(dict.fromkeys(
            edge.get("node", {}).get("name", {}).get("full", "")
            for edge in (item.get("staff") or {}).get("edges", [])
            if edge.get("role") and any(word in edge["role"].casefold() for word in ("story", "art", "author", "original"))
            and edge.get("node", {}).get("name", {}).get("full")
        )),
    }

def search(title, limit=8):
    title = (title or "").strip()
    if len(title) < 2:
        raise ValueError("Écris au moins deux caractères pour rechercher un titre.")
    if len(title) > 80:
        raise ValueError("Le titre est trop long (80 caractères maximum).")

    results = [normalize(item) for item in _request_anilist(title)]
    wanted = re.sub(r"[^a-z0-9]+", "", title.casefold())

    def rank(work):
        candidates = [work.get("title", ""), work.get("native_title", "")]
        exact = any(
            re.sub(r"[^a-z0-9]+", "", candidate.casefold()) == wanted
            for candidate in candidates if candidate
        )
        fmt = str(work.get("format", "")).upper()
        # Put the main serialized manga ahead of prototypes, novels and spin-offs.
        format_rank = {
            "MANGA": 0,
            "ONE_SHOT": 2,
            "NOVEL": 3,
        }.get(fmt, 4)
        return (0 if exact else 1, format_rank,
                0 if work.get("origin") == "JP" else 1)

    results.sort(key=rank)

    # For an exact title search, show the canonical serialized manga first
    # instead of mixing its prototype, novels, and spin-offs into the main list.
    exact_main = [
        work for work in results
        if str(work.get("format", "")).upper() == "MANGA"
        and any(
            re.sub(r"[^a-z0-9]+", "", candidate.casefold()) == wanted
            for candidate in (work.get("title", ""), work.get("native_title", ""))
            if candidate
        )
    ]
    if exact_main:
        results = exact_main

    return results[:max(1, min(int(limit), 8))]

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

def official_search_links(title, media_type=""):
    """Build official platform entry/search links without claiming availability."""
    from urllib.parse import quote_plus

    kind = (media_type or "").casefold()
    query = quote_plus((title or "").strip())
    if kind == "manga":
        # MANGA Plus exposes title search in its official site UI; avoid
        # inventing an undocumented query route.
        return [("Ouvrir MANGA Plus — rechercher le titre", "https://mangaplus.shueisha.co.jp/")]
    if kind == "manhwa/webtoon":
        return [("Rechercher sur WEBTOON", f"https://www.webtoons.com/en/search?keyword={query}")]
    return []

def format_results(results):
    if not results:
        return "Aucun titre correspondant trouvé dans le catalogue de métadonnées."
    lines = [
        "🔎 <b>Résultats du catalogue</b>",
        "Fiches informatives : les chapitres et la disponibilité doivent être vérifiés sur la plateforme officielle."
    ]
    for i, work in enumerate(results, 1):
        title = escape(work["title"])
        kind = escape(work["media_type"])
        fmt = escape(str(work["format"]))
        origin = escape(work.get("origin") or "Non précisée")
        status = escape(str(work.get("status") or "Non précisé").replace("_", " ").title())
        year = escape(str(work.get("year") or "Non précisée"))
        chapters = escape(str(work.get("chapters") or "Non précisé"))
        authors = escape(", ".join(work.get("authors") or []) or "Non précisés")
        genres = escape(", ".join(work.get("genres") or []) or "Non précisés")
        desc = escape(work["description"] or "Aucun synopsis disponible.")
        lines.append(
            f'\\n<b>{i}. {title}</b> — {kind}\\n'
            f'Format : {fmt}\\nOrigine : {origin}\\n'
            f'Statut : {status}\\nAnnée : {year}\\n'
            f'Auteur(s) : {authors}\\nChapitres annoncés : {chapters}\\n'
            f'Genres : {genres}\\n{desc}\\n'
            f'<a href="{escape(work["url"], quote=True)}">Fiche AniList</a>\\n'
            f'Disponibilité officielle : non vérifiée'
        )
    return "\\n".join(lines)


def list_progress(db_path, user_id):
    init(db_path)
    with sqlite3.connect(db_path) as con:
        return con.execute(
            """SELECT anilist_id,title,last_chapter,updated_at
               FROM catalogue_progress WHERE user_id=? ORDER BY updated_at DESC""",
            (int(user_id),)
        ).fetchall()
