# One image for every role (doc 25). Railway: ROLE=worker | dashboard picks the service (deploy/railway/start.sh).
FROM python:3.11-slim
RUN apt-get update && apt-get install -y --no-install-recommends \
      ffmpeg tesseract-ocr postgresql-client fonts-noto-color-emoji libsndfile1 \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY pyproject.toml ./
COPY clipping ./clipping
COPY config ./config
COPY sql ./sql
COPY assets ./assets
COPY deploy ./deploy
# CPU-only torch first (music removal / PANNs), then the app with transcription + audio extras and S3 for buckets
RUN pip install --no-cache-dir torch torchaudio --index-url https://download.pytorch.org/whl/cpu \
    && pip install --no-cache-dir -e ".[asr,audio]" boto3
ENV CLIPPING_DATA_DIR=/data PYTHONUNBUFFERED=1
CMD ["sh", "deploy/railway/start.sh"]
