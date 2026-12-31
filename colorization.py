"""Colorisation facultative des pages manga noir et blanc avec Agnes Image.

Les pages déjà colorées sont conservées. En cas d'absence de clé, de quota ou
d'erreur API, la page originale est utilisée : le récapitulatif continue.
"""
import base64
import json
import os
import urllib.error
import urllib.request

import cv2
import numpy as np

BASE = os.getenv("AGNES_API_BASE", "https://apihub.agnes-ai.com").rstrip("/")
MODEL = "agnes-image-2.1-flash"


def _est_noir_et_blanc(path):
    image = cv2.imread(path, cv2.IMREAD_COLOR)
    if image is None:
        return False
    hsv = cv2.cvtColor(image, cv2.COLOR_BGR2HSV)
    saturation = hsv[:, :, 1]
    # Évite de recoloriser une page qui possède déjà des couleurs.
    proportion_couleurs = float(np.mean(saturation > 35))
    percentile = float(np.percentile(saturation, 95))
    del image, hsv, saturation
    return proportion_couleurs < 0.02 and percentile < 22


def _image_data_uri(path):
    image = cv2.imread(path, cv2.IMREAD_COLOR)
    if image is None:
        raise RuntimeError("Image manga illisible.")
    h, w = image.shape[:2]
    scale = min(1.0, 1024.0 / max(w, h))
    if scale < 1.0:
        image = cv2.resize(image, (max(1, int(w * scale)), max(1, int(h * scale))),
                           interpolation=cv2.INTER_AREA)
    ok, encoded = cv2.imencode(".jpg", image, [cv2.IMWRITE_JPEG_QUALITY, 92])
    del image
    if not ok:
        raise RuntimeError("Impossible de préparer l'image pour Agnes.")
    return "data:image/jpeg;base64," + base64.b64encode(encoded.tobytes()).decode("ascii")


def coloriser_page(source, destination):
    """Retourne destination si colorisée, sinon source sans interrompre le récap."""
    key = os.getenv("AGNES_API_KEY", "").strip()
    if not key or not _est_noir_et_blanc(source):
        return source

    image = cv2.imread(source, cv2.IMREAD_COLOR)
    if image is None:
        return source
    height, width = image.shape[:2]
    scale = min(1.0, 1024.0 / max(width, height))
    out_w = max(1, int(width * scale))
    out_h = max(1, int(height * scale))
    del image

    payload = {
        "model": MODEL,
        "prompt": (
            "Colorize this black-and-white manga page with tasteful, coherent anime colors. "
            "Preserve the exact original panel composition, characters, faces, clothing, "
            "line art, speech bubbles, lettering, Japanese text, and all written content. "
            "Do not redraw, crop, translate, erase, add objects, or change any character design. "
            "Keep ink lines crisp and make only the uncolored artwork areas colored."
        ),
        "size": f"{out_w}x{out_h}",
        "extra_body": {
            "image": [_image_data_uri(source)],
            "response_format": "b64_json"
        }
    }
    request = urllib.request.Request(
        BASE + "/v1/images/generations",
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Authorization": "Bearer " + key,
            "Content-Type": "application/json"
        },
        method="POST"
    )
    try:
        with urllib.request.urlopen(request, timeout=240) as response:
            result = json.loads(response.read(24_000_000).decode("utf-8"))
        item = (result.get("data") or [{}])[0]
        encoded = item.get("b64_json")
        if encoded:
            raw = base64.b64decode(encoded)
            decoded = cv2.imdecode(np.frombuffer(raw, dtype=np.uint8), cv2.IMREAD_COLOR)
            if decoded is None:
                return source
            if decoded.shape[1] > 2048 or decoded.shape[0] > 2048:
                decoded = cv2.resize(decoded, (out_w, out_h), interpolation=cv2.INTER_AREA)
            if not cv2.imwrite(destination, decoded):
                return source
            return destination
        url = item.get("url")
        if url:
            req = urllib.request.Request(url, headers={"User-Agent": "MiniStorm/1.0"})
            with urllib.request.urlopen(req, timeout=120) as response:
                raw = response.read(24_000_000)
            decoded = cv2.imdecode(np.frombuffer(raw, dtype=np.uint8), cv2.IMREAD_COLOR)
            if decoded is not None and cv2.imwrite(destination, decoded):
                return destination
    except urllib.error.HTTPError as exc:
        detail = exc.read(700).decode("utf-8", "replace")
        print("AGNES COLORISATION HTTP", exc.code, detail[:300], flush=True)
    except Exception as exc:
        print("AGNES COLORISATION IGNORÉE:", repr(exc), flush=True)
    return source
