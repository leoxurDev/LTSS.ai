FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    CHROME_BIN=/usr/bin/chromium \
    LTSS_DB_PATH=/app/data/ltss_tool.db \
    DJANGO_DEBUG=false

WORKDIR /app

# Install FFmpeg (media compression/transcoding) and Chromium + fonts (Mermaid PNG chart export)
RUN apt-get update && apt-get install -y --no-install-recommends \
    ffmpeg \
    chromium \
    fonts-liberation \
    fonts-dejavu-core \
    ca-certificates \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt /app/
RUN pip install --no-cache-dir --upgrade pip && \
    pip install --no-cache-dir -r requirements.txt

COPY . /app/

RUN mkdir -p /app/data /app/tmp_media/charts /app/staticfiles && \
    python manage.py collectstatic --noinput

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=8s --start-period=20s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/login/', timeout=5)" || exit 1

CMD ["sh", "-c", "python manage.py migrate --noinput && exec gunicorn ltss_project.wsgi:application --bind 0.0.0.0:8000 --workers 2 --threads 4 --timeout 360"]
