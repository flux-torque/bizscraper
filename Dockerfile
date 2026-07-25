# bizscraper production image — Flask + gunicorn on Python 3.11
FROM python:3.11-slim

WORKDIR /app

# Install deps first so this layer caches across code-only changes
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

# SQLite lives on a mounted volume in production (persists across redeploys)
ENV DB_PATH=/data/businesses.db \
    FLASK_DEBUG=0 \
    PORT=5000
EXPOSE 5000

# 2 workers + threads works well with SQLite (WAL + busy_timeout handle locks).
CMD ["sh", "-c", "gunicorn -w 2 -k gthread --threads 4 -b 0.0.0.0:${PORT} --timeout 120 app:app"]
