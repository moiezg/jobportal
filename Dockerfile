FROM python:3.12-slim

# Chromium prints the resume and cover-letter PDFs; the fonts cover Arial metrics (Liberation) and ₦/→ glyphs (DejaVu)
RUN apt-get update \
 && apt-get install -y --no-install-recommends chromium fonts-liberation fonts-dejavu-core \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 REQUIRE_LOGIN=1 \
    CHROME_PATH=/usr/bin/chromium CHROME_NO_SANDBOX=1 \
    DATA_DIR=/data

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app
RUN useradd --create-home --uid 10001 app && mkdir -p /data && chown app:app /data
USER app
VOLUME ["/data"]

EXPOSE 8080
# --proxy-headers so the login rate limiter sees the real client address behind the host's proxy
CMD ["sh", "-c", "uvicorn app.main:create_app --factory --host 0.0.0.0 --port ${PORT:-8080} --proxy-headers --forwarded-allow-ips='*'"]
