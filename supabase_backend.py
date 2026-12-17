"""Small, dependency-free Supabase Storage/PostgREST adapter.

The service-role key must exist only in the trusted bot/worker environment.
This module mirrors media to private buckets; it does not make FFmpeg run remotely.
"""
import json
import mimetypes
import os
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

SUPABASE_URL = os.getenv("SUPABASE_URL", "").rstrip("/")
SUPABASE_SERVICE_ROLE_KEY = os.getenv("SUPABASE_SERVICE_ROLE_KEY", "")
INPUT_BUCKET = os.getenv("SUPABASE_INPUT_BUCKET", "anime-inputs")
OUTPUT_BUCKET = os.getenv("SUPABASE_OUTPUT_BUCKET", "anime-outputs")


class SupabaseNotConfigured(RuntimeError):
    pass


def is_configured():
    return bool(SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY)


def _request(method, path, *, body=None, headers=None, timeout=60):
    if not is_configured():
        raise SupabaseNotConfigured(
            "Définis SUPABASE_URL et SUPABASE_SERVICE_ROLE_KEY dans les secrets de l'hébergeur."
        )
    # Keep file-like upload bodies streaming: never read a large video/PDF
    # entirely into RAM on the 2 GB bot host.
    is_stream = body is not None and hasattr(body, "read")
    data = None if body is None else (
        iter(lambda: body.read(1024 * 1024), b"") if is_stream
        else body if isinstance(body, bytes)
        else json.dumps(body).encode("utf-8")
    )
    request_headers = {
        "apikey": SUPABASE_SERVICE_ROLE_KEY,
        "Authorization": "Bearer " + SUPABASE_SERVICE_ROLE_KEY,
    }
    if data is not None and not isinstance(body, bytes) and not is_stream:
        request_headers["Content-Type"] = "application/json"
    if headers:
        request_headers.update(headers)
    req = urllib.request.Request(
        SUPABASE_URL + path, data=data, headers=request_headers, method=method
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as response:
            raw = response.read()
            return json.loads(raw) if raw else None
    except urllib.error.HTTPError as exc:
        # Do not include request headers or credentials in error messages.
        detail = exc.read().decode("utf-8", errors="replace")[:500]
        raise RuntimeError(f"Supabase HTTP {exc.code}: {detail}") from None


def upload_media(telegram_user_id, file_path, *, role="input", project_id=None):
    """Upload one file to the correct private bucket and register its metadata."""
    path = Path(file_path)
    if not path.is_file():
        raise FileNotFoundError(str(path))
    bucket = OUTPUT_BUCKET if role == "output" else INPUT_BUCKET
    mime = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    object_path = f"{int(telegram_user_id)}/{uuid.uuid4().hex}_{path.name}"
    encoded_path = urllib.parse.quote(object_path, safe="/")
    file_size = path.stat().st_size
    with path.open("rb") as media_file:
        _request(
            "POST",
            f"/storage/v1/object/{urllib.parse.quote(bucket, safe='')}/{encoded_path}",
            body=media_file,
            headers={
                "Content-Type": mime,
                "Content-Length": str(file_size),
                "x-upsert": "false",
            },
            timeout=180,
        )

    _request(
        "POST",
        "/rest/v1/bot_users?on_conflict=telegram_user_id",
        body={"telegram_user_id": int(telegram_user_id)},
        headers={"Prefer": "resolution=merge-duplicates,return=minimal"},
    )
    _request(
        "POST",
        "/rest/v1/media_assets",
        body={
            "telegram_user_id": int(telegram_user_id),
            "project_id": project_id,
            "bucket_id": bucket,
            "object_path": object_path,
            "media_type": (
                "image" if mime.startswith("image/") else
                "video" if mime.startswith("video/") else
                "audio" if mime.startswith("audio/") else
                "pdf" if mime == "application/pdf" else "other"
            ),
            "role": role,
            "mime_type": mime,
            "size_bytes": file_size,
            "metadata": {"original_name": path.name},
        },
        headers={"Prefer": "return=minimal"},
    )
    return {"bucket": bucket, "object_path": object_path, "size_bytes": file_size}
