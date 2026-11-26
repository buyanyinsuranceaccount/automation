# Backend image for Railway. The Playwright base image already contains
# Chromium and its system libraries; its version must match requirements.txt.
FROM mcr.microsoft.com/playwright/python:v1.49.1-jammy

ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    CHROMIUM_NO_SANDBOX=1 \
    PLAYWRIGHT_HEADLESS=true \
    DATA_DIR=/data

WORKDIR /app

COPY requirements.txt .
RUN pip install -r requirements.txt

COPY app ./app

# Railway injects PORT; mount the persistent volume at /data
CMD ["sh", "-c", "uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000}"]
