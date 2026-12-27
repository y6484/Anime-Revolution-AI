"""Small OpenAI-compatible FreeModel client for image-to-script narration.

The configured model must support image inputs (vision) through Chat Completions.
No API key is ever logged or embedded in repository files.
"""
import base64
import io
import json
import urllib.error
import urllib.request
from functools import lru_cache

from PIL import Image, ImageOps


class FreeModelError(RuntimeError):
    """A provider/API error safe to display without exposing credentials."""


def _image_data_url(path, max_side=1024, quality=76):
    with Image.open(path) as source:
        image = ImageOps.exif_transpose(source).convert("RGB")
        image.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)
        buffer = io.BytesIO()
        image.save(buffer, format="JPEG", quality=quality, optimize=True)
    encoded = base64.b64encode(buffer.getvalue()).decode("ascii")
    return "data:image/jpeg;base64," + encoded



@lru_cache(maxsize=8)
def _catalogue(base_url, api_key):
    """Read the account-visible model list once and keep only its metadata in memory."""
    request = urllib.request.Request(
        base_url.rstrip("/") + "/models",
        headers={"Authorization": "Bearer " + api_key, "Accept": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            payload = json.loads(response.read().decode("utf-8"))
        return payload.get("data", [])
    except urllib.error.HTTPError as exc:
        if exc.code == 403:
            raise FreeModelError(
                "La clé FreeModel doit avoir le droit models:read pour choisir automatiquement un modèle vision."
            ) from None
        raise FreeModelError(f"Lecture du catalogue FreeModel impossible (HTTP {exc.code}).") from None
    except Exception as exc:
        raise FreeModelError(f"Lecture du catalogue FreeModel impossible ({type(exc).__name__}).") from None


def resolve_vision_model(base_url, api_key, preferred=None):
    """Choose an account-visible model whose capabilities include vision."""
    models = _catalogue(base_url, api_key)
    vision = [
        item for item in models
        if item.get("type", "chat") == "chat"
        and "vision" in (item.get("capabilities") or [])
        and item.get("id")
    ]
    if preferred:
        match = next((item for item in vision if item.get("id") == preferred), None)
        if match:
            return preferred
        raise FreeModelError(
            f"Le modèle '{preferred}' n'est pas disponible avec la capacité vision. "
            "Choisis un identifiant marqué vision dans le catalogue FreeModel."
        )
    if not vision:
        raise FreeModelError("Aucun modèle compatible vision n'est disponible pour cette clé FreeModel.")
    vision.sort(key=lambda item: (
        (item.get("pricing") or {}).get("input_per_1k", float("inf")),
        (item.get("pricing") or {}).get("output_per_1k", float("inf")),
    ))
    return vision[0]["id"]


def analyze_images(base_url, api_key, model, prompt, numbered_paths, timeout=300):
    """Send ordered manga panels to an OpenAI-compatible vision chat endpoint."""
    if not api_key:
        raise FreeModelError("FREEMODEL_API_KEY n'est pas configurée.")
    model = resolve_vision_model(base_url, api_key, model or None)
    print(f"[FREEMODEL] Modèle vision sélectionné: {model}; endpoint={base_url.rstrip('/')}", flush=True)

    content = [{"type": "text", "text": prompt}]
    for number, path in numbered_paths:
        content.append({"type": "text", "text": f"Image {number}, dans l'ordre de lecture :"})
        content.append({
            "type": "image_url",
            "image_url": {"url": _image_data_url(path)},
        })

    endpoint = base_url.rstrip("/") + "/chat/completions"
    print(
        f"[FREEMODEL] Envoi de {len(numbered_paths)} image(s) à {model}; délai maximal=300s",
        flush=True,
    )
    payload = {
        "model": model,
        "messages": [{"role": "user", "content": content}],
        "temperature": 0.35,
        "max_tokens": 1800,
    }
    request = urllib.request.Request(
        endpoint,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Authorization": "Bearer " + api_key,
            "Content-Type": "application/json",
            "Accept": "application/json",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            result = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        try:
            detail = json.loads(raw).get("error", {}).get("message", raw)
        except Exception:
            detail = raw
        raise FreeModelError(f"FreeModel HTTP {exc.code}: {str(detail)[:450]}") from None
    except urllib.error.URLError as exc:
        raise FreeModelError(f"Connexion FreeModel impossible : {str(exc.reason)[:250]}") from None
    except (TimeoutError, json.JSONDecodeError) as exc:
        raise FreeModelError(f"Réponse FreeModel invalide ou délai dépassé ({type(exc).__name__}).") from None

    try:
        message = result["choices"][0]["message"]["content"]
        if isinstance(message, list):
            message = "".join(
                part.get("text", "") for part in message if isinstance(part, dict)
            )
        text = str(message).strip()
    except (KeyError, IndexError, TypeError):
        raise FreeModelError("FreeModel a renvoyé une réponse sans texte exploitable.") from None
    if not text:
        raise FreeModelError("FreeModel a renvoyé un texte vide.")
    print(
        f"[FREEMODEL] Réponse reçue: modèle={model}; images={len(numbered_paths)}; caractères={len(text)}",
        flush=True,
    )
    return text
