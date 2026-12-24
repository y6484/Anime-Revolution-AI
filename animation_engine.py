"""Gemini Omni video generation for Anime Révolution AI.

Uses the Gemini Interactions REST API so the bot does not need a Node runtime
or an additional Python SDK. The API returns inline MP4 data in model_output.
"""
import base64
import json
import urllib.error
import urllib.request
from pathlib import Path

API_URL = "https://generativelanguage.googleapis.com/v1beta/interactions"
MODEL = "gemini-omni-1.2-flash"


def generate_video(api_key: str, story_prompt: str, output_path: Path) -> Path:
    """Generate one original 15-second vertical 3D animated clip."""
    prompt = (
        "Create an original, polished 3D animated short film, not a slideshow. "
        "Vertical smartphone video, portrait 9:16, cinematic game-quality 3D "
        "characters with expressive faces, detailed environment, believable "
        "body movement, natural physics, smooth stable camera work and several "
        "clear cinematic shot changes. Preserve each character's appearance "
        "throughout the clip. Tell a simple coherent story based on this brief: "
        + story_prompt.strip()
        + ". Use French spoken dialogue and synchronized natural sound where "
        "appropriate. Keep the scene family-friendly. Use original characters "
        "and locations. No subtitles, no captions, no watermark, no logos, "
        "no creator marks, no black bars."
    )
    payload = {
        "model": MODEL,
        "input": prompt,
        "response_format": {
            "type": "video",
            "duration": "15s",
            "resolution": "720p",
            "aspect_ratio": "9:16"
        }
    }
    request = urllib.request.Request(
        API_URL,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "x-goog-api-key": api_key
        },
        method="POST"
    )
    try:
        with urllib.request.urlopen(request, timeout=900) as response:
            result = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        try:
            detail = json.loads(raw).get("error", {}).get("message", raw)
        except Exception:
            detail = raw
        raise RuntimeError(f"Gemini vidéo HTTP {exc.code}: {str(detail)[:500]}") from exc
    except Exception as exc:
        raise RuntimeError(f"Connexion au service vidéo impossible : {exc}") from exc

    video_data = None
    for step in result.get("steps", []):
        if step.get("type") != "model_output":
            continue
        for item in step.get("content", []):
            if item.get("type") == "video" and item.get("data"):
                video_data = item["data"]
                break
        if video_data:
            break

    # Some SDK-shaped responses expose this convenience field.
    if not video_data:
        video_data = (result.get("output_video") or {}).get("data")
    if not video_data:
        status = result.get("status", "inconnu")
        raise RuntimeError(
            f"Le service n'a pas renvoyé de MP4 (état : {status}). "
            "Vérifie l'accès au modèle et les quotas de la clé Gemini."
        )

    try:
        video_bytes = base64.b64decode(video_data, validate=True)
    except Exception as exc:
        raise RuntimeError("Le MP4 reçu est illisible ou incomplet.") from exc
    if len(video_bytes) < 100_000:
        raise RuntimeError("Le MP4 généré est trop petit ou incomplet.")
    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_bytes(video_bytes)
    return output_path
