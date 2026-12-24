"""Safe, opt-in promotion of the owner's Facebook Page through Meta Graph API."""
import asyncio
import json
import os
import urllib.parse
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

PAGE_ID = os.getenv("PROMO_PAGE_ID", "61598014620363").strip()
PAGE_URL = os.getenv(
    "PROMO_PAGE_URL",
    "https://www.facebook.com/profile.php?id=61598014620363"
).strip()
PAGE_ACCESS_TOKEN = os.getenv("PROMO_PAGE_ACCESS_TOKEN", "").strip()
GRAPH_VERSION = os.getenv("META_GRAPH_VERSION", "v27.0").strip()
TIMEZONE_NAME = os.getenv("PROMO_TIMEZONE", "Europe/Berlin").strip()
POST_HOUR = int(os.getenv("PROMO_POST_HOUR", "18"))
STATE_FILE = Path(os.getenv("DATA_DIR", "./data")) / "promo_last_post.txt"

POSTS = [
    "Tu aimes les mangas, les animes et les manhwa ? Rejoins Anime Révolution pour découvrir nos prochains récaps et vidéos !\n\nSuis la page ici : " + PAGE_URL,
    "Bienvenue dans l'univers Anime Révolution ! Des récaps manga et des vidéos arrivent régulièrement. Abonne-toi à la page pour ne rien manquer.\n\n" + PAGE_URL,
    "Fan d'anime et de manga ? Retrouve les prochaines histoires racontées en vidéo sur Anime Révolution. Suis la page et partage-la avec les personnes que cela peut intéresser !\n\n" + PAGE_URL,
    "Une nouvelle aventure manga t'attend ! Rejoins la communauté Anime Révolution pour suivre nos prochaines publications.\n\nAbonne-toi : " + PAGE_URL,
    "Anime Révolution rassemble les passionnés d'anime, de manga et de manhwa. Suis la page pour découvrir nos récaps vidéo !\n\n" + PAGE_URL,
    "Tu connais quelqu'un qui aime les mangas ? Partage-lui Anime Révolution ! Et si le contenu te plaît, pense à suivre la page.\n\n" + PAGE_URL,
    "Les histoires manga prennent vie en vidéo sur Anime Révolution. Abonne-toi pour retrouver les prochaines publications !\n\n" + PAGE_URL,
]


def is_configured():
    return bool(PAGE_ID and PAGE_ACCESS_TOKEN)


def status_text():
    if is_configured():
        return "✅ Connexion Meta configurée. Une publication promotionnelle est programmée chaque jour à " + str(POST_HOUR).zfill(2) + " h (" + TIMEZONE_NAME + ")."
    return (
        "⏳ La promotion automatique n'est pas encore activée. "
        "Il manque le jeton d'accès officiel de la Page Meta dans "
        "PROMO_PAGE_ACCESS_TOKEN sur l'hébergement."
    )


def _timezone():
    try:
        return ZoneInfo(TIMEZONE_NAME)
    except ZoneInfoNotFoundError:
        return ZoneInfo("UTC")


def _last_post_date():
    try:
        return STATE_FILE.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def _publish_sync():
    if not is_configured():
        raise RuntimeError("PROMO_PAGE_ACCESS_TOKEN manquant.")
    today = datetime.now(_timezone()).date()
    # Rotate copy by calendar day so consecutive posts are not identical.
    message = POSTS[today.toordinal() % len(POSTS)]
    endpoint = f"https://graph.facebook.com/{GRAPH_VERSION}/{PAGE_ID}/feed"
    data = urllib.parse.urlencode({
        "message": message,
        "access_token": PAGE_ACCESS_TOKEN,
    }).encode("utf-8")
    request = urllib.request.Request(endpoint, data=data, method="POST")
    with urllib.request.urlopen(request, timeout=30) as response:
        result = json.loads(response.read().decode("utf-8"))
    if not result.get("id"):
        raise RuntimeError("Meta n'a pas confirmé la création de la publication.")
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    STATE_FILE.write_text(today.isoformat(), encoding="utf-8")
    return result["id"]


async def daily_loop(bot):
    """Publish at most once per local calendar day, only to the configured Page."""
    while True:
        now = datetime.now(_timezone())
        target = now.replace(hour=POST_HOUR, minute=0, second=0, microsecond=0)
        if target <= now:
            target += timedelta(days=1)
        await asyncio.sleep(max(1, (target - now).total_seconds()))
        if not is_configured():
            continue
        today = datetime.now(_timezone()).date().isoformat()
        if _last_post_date() == today:
            continue
        try:
            post_id = await asyncio.to_thread(_publish_sync)
            print(f"[PROMO] Facebook Page post published: {post_id}", flush=True)
        except Exception as exc:
            print(f"[PROMO] Publication failed: {type(exc).__name__}: {exc}", flush=True)
