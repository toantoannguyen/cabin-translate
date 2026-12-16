# Multi-platform 24/7 Cloud Dockerfile (Hugging Face Spaces, Render, Railway, Fly.io)
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    ASR_PROVIDER=gemini \
    TTS_DEFAULT_VOICE=gtts:auto \
    PORT=7860

WORKDIR /app

# Install lightweight Cloud dependencies (no 2.5GB CUDA/Whisper bloat)
COPY backend/requirements-cloud.txt /app/backend/requirements-cloud.txt
RUN pip install --no-cache-dir --upgrade pip && \
    pip install --no-cache-dir -r /app/backend/requirements-cloud.txt

# Copy backend application & Web Tester UI
COPY backend/app /app/backend/app
COPY web_tester /app/web_tester

WORKDIR /app/backend

EXPOSE 7860

# Respect platform-injected $PORT (Render/Railway/Fly) or default 7860 (Hugging Face Spaces)
CMD ["sh", "-c", "uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-7860} --ws-ping-interval 20 --ws-ping-timeout 30"]
