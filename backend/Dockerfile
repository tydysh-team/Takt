FROM python:3.12.16-slim-trixie@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

RUN groupadd --system takt && useradd --system --gid takt --create-home takt

COPY pyproject.toml constraints.txt ./
COPY alembic.ini ./
COPY app ./app
COPY alembic ./alembic
COPY scripts ./scripts

RUN python -m pip install --no-cache-dir -c constraints.txt . \
    && chmod +x /app/scripts/start.sh \
    && chown -R takt:takt /app

USER takt

ARG TAKT_SOURCE_SHA=unknown
LABEL org.opencontainers.image.revision=$TAKT_SOURCE_SHA

EXPOSE 8000

CMD ["/app/scripts/start.sh"]

