# syntax=docker/dockerfile:1
FROM python:3.12-slim AS base
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /app

FROM base AS deps
ARG INSTALL_AZURE=false
COPY requirements.txt requirements-azure.txt ./
RUN pip install -r requirements.txt && if [ "$INSTALL_AZURE" = "true" ]; then pip install -r requirements-azure.txt; fi

FROM deps AS runtime
RUN useradd --create-home --uid 10001 finflow && mkdir -p /data/blobstore && chown -R finflow /data
COPY --chown=finflow alembic.ini ./
COPY --chown=finflow migrations ./migrations
COPY --chown=finflow app ./app
COPY --chown=finflow docker-entrypoint.sh ./
RUN chmod +x docker-entrypoint.sh
USER finflow
EXPOSE 8000
ENTRYPOINT ["./docker-entrypoint.sh"]
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers"]
