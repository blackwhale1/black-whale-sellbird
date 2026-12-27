# Linux/amd64, Python 3.12: matches the hash-locked Python dependencies.
# A reviewed immutable digest is mandatory; no floating tag fallback.
ARG PYTHON_BASE_IMAGE
FROM ${PYTHON_BASE_IMAGE}
ARG PYTHON_BASE_IMAGE
RUN printf '%s' "$PYTHON_BASE_IMAGE" | grep -Eq '^python:3\.12-slim-bookworm@sha256:[a-f0-9]{64}$'

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PLAYWRIGHT_BROWSERS_PATH=/ms-playwright \
    SELLBIRD_HOME=/state \
    SELLBIRD_DOCKER_IMAGE=1 \
    PYTHONPATH=/app \
    PYTHONSAFEPATH=1

RUN apt-get update && apt-get install -y --no-install-recommends \
    curl ca-certificates \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements-linux-py312.lock .
RUN python -m pip install --require-hashes --only-binary=:all: -r requirements-linux-py312.lock \
    && python -m pip check \
    && python -m playwright install --with-deps chromium \
    && rm -rf /var/lib/apt/lists/* /root/.cache

ARG SELLBIRD_UID=1000
ARG SELLBIRD_GID=1000
RUN test "$SELLBIRD_UID" -gt 0 && test "$SELLBIRD_GID" -gt 0 \
    && groupadd --gid "$SELLBIRD_GID" sellbird \
    && useradd --create-home --uid "$SELLBIRD_UID" --gid "$SELLBIRD_GID" sellbird \
    && chmod 0700 /home/sellbird \
    && install -d -m 0700 -o sellbird -g sellbird /state

# Immutable application and immutable defaults; seed_home copies defaults to
# the separate writable state mount on first run. No business data in image.
COPY sellbird/ sellbird/
COPY sellbird.yaml .env.example /usr/local/share/sellbird/
COPY prompts/ /usr/local/share/sellbird/prompts/
COPY skills/ /usr/local/share/sellbird/skills/

# Require reviewed, exact installer bytes and a chosen exact CLI release.
# Never execute a mutable remote shell script without checking it first.
ARG CLAUDE_CODE_VERSION
ARG CLAUDE_INSTALLER_SHA256
USER sellbird
ENV HOME=/home/sellbird
RUN test -n "$CLAUDE_CODE_VERSION" \
    && printf '%s' "$CLAUDE_CODE_VERSION" | grep -Eq '^[0-9]+\.[0-9]+\.[0-9]+$' \
    && printf '%s' "$CLAUDE_INSTALLER_SHA256" | grep -Eq '^[a-f0-9]{64}$' \
    && installer="$(mktemp)" \
    && curl -fsSL https://claude.ai/install.sh -o "$installer" \
    && printf '%s  %s\n' "$CLAUDE_INSTALLER_SHA256" "$installer" | sha256sum -c - \
    && bash "$installer" "$CLAUDE_CODE_VERSION" \
    && rm "$installer" \
    && test "$("$HOME/.local/bin/claude" --version | cut -d ' ' -f1)" = "$CLAUDE_CODE_VERSION"

# Keep the executable outside the runtime user's writable home / login mount.
USER root
RUN install -m 0755 /home/sellbird/.local/bin/claude /usr/local/bin/claude \
    && rm -rf /home/sellbird/.local
USER sellbird
ENV DISABLE_UPDATES=1
RUN python -c "from sellbird.claude_runtime import check_cli; print(check_cli())"

HEALTHCHECK --interval=1m --timeout=10s --start-period=1m --retries=3 \
  CMD python -c "import socket; socket.create_connection(('127.0.0.1', 5555), timeout=5).close()"

# Without Compose's explicit container-published flag, remain loopback-only.
ENTRYPOINT ["python", "-m", "sellbird"]
CMD ["dashboard"]
