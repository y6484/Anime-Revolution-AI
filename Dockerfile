FROM python:3.11-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 DATA_DIR=/app/data DEFAULT_QUALITY=720
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates curl ffmpeg espeak-ng fonts-dejavu-core && curl -fsSL https://deb.nodesource.com/setup_20.x | bash - && apt-get install -y --no-install-recommends nodejs && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY bot.py supabase_backend.py series_engine.py video_engine.py .
RUN mkdir -p /app/data
VOLUME ["/app/data"]
CMD ["python", "bot.py"]
