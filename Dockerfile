# Python and uv manifest-list digests verified against the public registries.
FROM python:3.12.14-slim-bookworm@sha256:392307d22300de8b5986851a12d9176dfc0fc073e65bf6523ebd7dcbeb23564e AS base

# Freeze OS package resolution too. Refresh this snapshot with the base digest
# when applying security updates.
RUN printf '%s\n' \
    'Types: deb' \
    'URIs: https://snapshot.debian.org/archive/debian/20261101T000000Z/' \
    'Suites: bookworm bookworm-updates' \
    'Components: main' \
    'Signed-By: /usr/share/keyrings/debian-archive-keyring.gpg' \
    'Check-Valid-Until: no' \
    '' \
    'Types: deb' \
    'URIs: https://snapshot.debian.org/archive/debian-security/20261101T000000Z/' \
    'Suites: bookworm-security' \
    'Components: main' \
    'Signed-By: /usr/share/keyrings/debian-archive-keyring.gpg' \
    'Check-Valid-Until: no' \
    > /etc/apt/sources.list.d/debian.sources \
    && apt-get update \
    && apt-get install -y --no-install-recommends \
        fonts-dejavu-core libodbc2 libstdc++6 \
    && rm -rf /var/lib/apt/lists/*

FROM base AS builder
COPY --from=ghcr.io/astral-sh/uv:0.12.16@sha256:adc68cd785ca65ea25c0611043b0a00b4ea3a22e1b54102fc084406d888082ee /uv /usr/local/bin/uv
ENV UV_PYTHON_DOWNLOADS=0 \
    UV_LINK_MODE=copy
WORKDIR /app
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --locked --no-dev --no-install-project --no-editable --no-cache --python /usr/local/bin/python3.12
COPY src/ ./src/
RUN uv sync --locked --no-dev --no-editable --no-cache --python /usr/local/bin/python3.12

FROM base AS runtime
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH="/app/.venv/bin:$PATH" \
    IBD_WEB_ENV=production \
    IBD_WEB_DATA_MODE=demo \
    FORWARDED_ALLOW_IPS=""
# Operational non-privileged A1 identities matching deploy/i25/compose.json
RUN groupadd --gid 10001 ibd-web \
    && groupadd --gid 10002 ibd-import \
    && groupadd --gid 10003 ibd-inbox \
    && useradd --uid 10001 --gid 10001 --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin ibd-web \
    && useradd --uid 10002 --gid 10002 --groups 10001,10003 --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin ibd-import \
    && useradd --uid 10003 --gid 10003 --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin ibd-sftp
WORKDIR /app
# Root owns the installed code; runtime users can read but cannot rewrite it.
COPY --from=builder /app/.venv /app/.venv
USER 10001:10001
EXPOSE 8000
STOPSIGNAL SIGTERM
# TCP only: HTTP /health is deliberately subject to the application's HTTPS rule.
HEALTHCHECK --interval=30s --timeout=3s --start-period=30s --retries=3 \
    CMD ["/app/.venv/bin/python", "-c", "import socket; socket.create_connection(('127.0.0.1', 8000), timeout=2).close()"]
CMD ["/app/.venv/bin/python", "-m", "uvicorn", "integracao_bd_dominio.web:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000", "--no-access-log", "--no-proxy-headers"]
