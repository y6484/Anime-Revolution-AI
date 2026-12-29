FROM python:3.11-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 DATA_DIR=/app/data DEFAULT_QUALITY=720
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates ffmpeg espeak-ng fonts-dejavu-core && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY bot.py freemodel_client.py supabase_backend.py series_engine.py video_engine.py animation_engine.py music_engine.py audio_engine.py promo_engine.py scene_motion.py studio_quality.py .
COPY catalogue ./catalogue
RUN mkdir -p /app/data
VOLUME ["/app/data"]
CMD ["python", "bot.py"]
