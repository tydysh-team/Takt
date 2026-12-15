FROM python:3.12-slim@sha256:5e2bdb1b0d542d5039cffb8181c65930093949194a65c365dfb1b0fe13a4fa5b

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

