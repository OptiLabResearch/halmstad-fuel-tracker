FROM python:3.12-slim

LABEL org.opencontainers.image.title="TankKoll" \
      org.opencontainers.image.description="Self-hosted Swedish fuel price tracker, history explorer, fuel log, and vehicle cost dashboard" \
      org.opencontainers.image.licenses="MIT"

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app/backend \
    FUEL_DATA_DIR=/app/data

WORKDIR /app

COPY backend/requirements.txt /app/backend/requirements.txt
RUN pip install --no-cache-dir -r /app/backend/requirements.txt

COPY backend /app/backend
COPY frontend /app/frontend
COPY LICENSE THIRD_PARTY_NOTICES.md /app/

RUN mkdir -p /app/data \
    && useradd -m -u 1000 -s /usr/sbin/nologin appuser \
    && chown -R appuser:appuser /app

USER appuser

EXPOSE 8792

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8792/api/health/ready', timeout=3)" || exit 1

CMD ["uvicorn", "app.main:app", "--app-dir", "/app/backend", "--host", "0.0.0.0", "--port", "8792", "--no-access-log"]
