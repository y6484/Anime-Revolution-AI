FROM python:3.12-slim
RUN apt-get update && apt-get install -y ffmpeg fonts-dejavu-core
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY bot.py .
CMD ["python","-u","bot.py"]
