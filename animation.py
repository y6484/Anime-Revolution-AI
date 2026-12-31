import os
import json
import time
import base64
import urllib.request
import urllib.parse

BASE = "https://apihub.agnes-ai.com"
MODEL = "agnes-video-2.5-flash"

def api_headers():
    key = os.getenv("AGNES_API_KEY", "").strip()
    if not key:
        raise RuntimeError("Ajoute AGNES_API_KEY dans Bot-Hosting.")
    return {"Authorization": "Bearer " + key, "Content-Type": "application/json"}
