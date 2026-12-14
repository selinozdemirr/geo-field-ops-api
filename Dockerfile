# Production image of the API. Fails closed: ENV=production disables dev auth and the dashboard,
# and the app refuses to start without FIREBASE_CREDENTIALS_PATH (mount the service account file).
FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    ENV=production

WORKDIR /app

COPY requirements.txt .
RUN pip install -r requirements.txt

COPY alembic.ini ./
COPY migrations ./migrations
COPY scripts ./scripts
COPY app ./app

RUN useradd --system --uid 10001 --no-create-home app
USER app

EXPOSE 8000

# /health answers 200 only when the database responds to SELECT 1.
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=4)"]

# Migrations are a separate release step: docker run --rm <image> alembic upgrade head
# The app logs every request as JSON (app.main.log_requests), so uvicorn's text access log is off.
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--no-access-log"]
