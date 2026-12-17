# Supabase media storage — phase 1

This branch adds a **private cloud copy** of incoming and generated media. It does not yet move FFmpeg, TTS, Gemini analysis, PDF rendering, or video editing to a separate worker. Those operations still execute in the current bot process and temporary/local working folders.

## Required host secrets

Set these values in the bot host's private environment/secrets panel:

- `SUPABASE_URL`: project URL for project ref `doexcyohawlpmcunxhlm` (format: `https://doexcyohawlpmcunxhlm.supabase.co`).
- `SUPABASE_SERVICE_ROLE_KEY`: service-role secret from the Supabase project's API keys page. Never put this value in GitHub, source files, Telegram, or screenshots.
- Optional: `SUPABASE_INPUT_BUCKET=anime-inputs`
- Optional: `SUPABASE_OUTPUT_BUCKET=anime-outputs`

Do not use the publishable/anon key for this server-side integration. Rotate any service-role key that is ever exposed.

## What this branch does

- Mirrors uploaded Telegram photos, videos, and audio into the private `anime-inputs` bucket.
- Mirrors completed video, PDF, edited-video and trimmed-video files into private `anime-outputs`.
- Registers each uploaded object in `public.media_assets` and upserts the Telegram user in `public.bot_users`.
- Streams uploads in bounded 1 MiB chunks to avoid loading an entire video/PDF into the bot process RAM.
- Keeps local copies for the current processing pipeline, so existing features are not broken if Supabase is unavailable.
- Does not delete local files, create signed download links, or claim that cloud-only processing is ready.

## Deployment and verification

1. Review and merge this branch only after code review.
2. Add the two required secrets to the host; do not commit them.
3. Deploy the branch to a test instance or during a controlled test window.
4. Send one small image and create one short output.
5. In Supabase Storage, verify that the input appears in `anime-inputs`, the output appears in `anime-outputs`, and matching rows appear in `media_assets`.
6. Confirm the Telegram bot still sends the resulting media.

## Phase 2 required before the server becomes a coordinator only

- Persist conversation/session state in Postgres rather than process RAM.
- Create durable jobs from bot commands and media references.
- Build and deploy a separate worker with FFmpeg, TTS, Gemini access, PDF generation, job heartbeats and retry handling.
- Have the worker claim jobs through the restricted `claim_next_job` RPC, download private inputs, process them, upload outputs, then call the completion/failure RPCs.
- Have the Telegram bot poll job state and deliver output from private storage (using short-lived signed URLs or bounded downloads).
- Only after successful end-to-end tests, remove local long-term media retention and SQLite project history.

Supabase is storage/database, not compute. A worker still needs CPU/RAM and its own storage for temporary FFmpeg files. Keep output size and Supabase quotas in mind.
