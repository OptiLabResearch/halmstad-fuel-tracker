FROM python:3.12-slim@sha256:d348349087e79cfc52b4a3eda389c62ff9cee8f71f01cafb9e0f4e3e7eb70c14 AS app

LABEL org.opencontainers.image.title="TankKoll" \
      org.opencontainers.image.description="Self-hosted Swedish fuel price tracker, history explorer, fuel log, and vehicle cost dashboard" \
      org.opencontainers.image.licenses="MIT"

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app/backend \
    FUEL_DATA_DIR=/app/data

WORKDIR /app

COPY backend/requirements.lock /app/backend/requirements.lock
RUN pip install --no-cache-dir -r /app/backend/requirements.lock

COPY backend/app /app/backend/app
COPY backend/data /app/backend/data
COPY backend/mcp_server.py /app/backend/mcp_server.py
COPY frontend /app/frontend
COPY LICENSE THIRD_PARTY_NOTICES.md /app/

RUN mkdir -p /app/data \
    && useradd -m -u 1000 -s /usr/sbin/nologin appuser \
    && chmod -R a+rX /app/backend /app/frontend /app/LICENSE /app/THIRD_PARTY_NOTICES.md \
    && chown appuser:appuser /app/data

USER appuser

EXPOSE 8792

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8792/api/health/ready', timeout=3)" || exit 1

CMD ["uvicorn", "app.main:app", "--app-dir", "/app/backend", "--host", "0.0.0.0", "--port", "8792", "--no-access-log"]

FROM app AS test
USER root
COPY backend/requirements-test.txt /app/backend/requirements-test.txt
RUN pip install --no-cache-dir -r /app/backend/requirements-test.txt
COPY backend/tests /app/backend/tests
RUN chmod -R a+rX /app/backend/tests
USER appuser
CMD ["pytest", "-p", "no:cacheprovider", "/app/backend/tests", "-q"]

FROM app AS runtime
