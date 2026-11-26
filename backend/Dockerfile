# Backend image for Railway. Python 3.11 matches the version the app is tested on.
FROM python:3.11-slim-bookworm

ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PLAYWRIGHT_BROWSERS_PATH=/ms-playwright \
    CHROMIUM_NO_SANDBOX=1 \
    PLAYWRIGHT_HEADLESS=true \
    DATA_DIR=/data

WORKDIR /app

COPY requirements.txt .
# xvfb + x11vnc are only used when LIVE_VIEW_ENABLED=true (live browser view).
RUN pip install -r requirements.txt \
    && playwright install --with-deps chromium \
    && apt-get install -y --no-install-recommends xvfb x11vnc \
    && rm -rf /var/lib/apt/lists/*

COPY app ./app
COPY start.sh ./start.sh
RUN sed -i 's/\r$//' start.sh && chmod +x start.sh

# Railway injects PORT; mount the persistent volume at /data
CMD ["sh", "./start.sh"]
