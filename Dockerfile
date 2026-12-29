# syntax=docker/dockerfile:1
# ---------------------------------------------------------------------------
# cake-pricing — multi-arch (linux/amd64 + linux/arm64 for rPi5) image.
# Build with uv; run as non-root. See PLANNING.md §5.
# ---------------------------------------------------------------------------

# ---- builder: resolve & install deps into a venv with uv --------------------
# Same Python image as the final stage: the venv links to the builder's
# interpreter, so the two must match. Renovate bumps both FROM lines together.
FROM python:3.15-slim-trixie AS builder
COPY --from=ghcr.io/astral-sh/uv:0.14.0 /uv /uvx /bin/

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=0

WORKDIR /app

# Install dependencies first (cached layer), using only the lock + manifest.
COPY pyproject.toml uv.lock ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-install-project --no-dev

# Now add the application source and install the project itself.
COPY . .
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev

# ---- final: slim runtime, non-root ----------------------------------------
FROM python:3.15-slim-trixie AS final
LABEL name="cake-pricing"

ARG USERNAME=app
ARG USER_UID=1000
ARG USER_GID=1000

ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    LANG=C.UTF-8 \
    LC_ALL=C.UTF-8

# WeasyPrint (Címke / Gyártmánylap PDFs) renders through Pango, and needs a font
# with the Hungarian accents (ő, ű). Runtime libraries only — no compiler.
#
# The font cache is built here, because the container's file system is read-only.
# It is only valid while the font folders keep the time it recorded. Image layers
# drop fractions of a second, so the folders get a whole-second time first. Keep it
# all in ONE step: BuildKit does not save a folder's new time in a later layer.
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        libpango-1.0-0 libpangoft2-1.0-0 libharfbuzz-subset0 fonts-dejavu-core \
    && rm -rf /var/lib/apt/lists/* \
    && find /usr/share/fonts /usr/local/share/fonts -type d \
        -exec touch -d "$(date '+%Y-%m-%d %H:%M:%S')" {} + \
    && fc-cache -f

RUN groupadd -g $USER_GID $USERNAME \
    && useradd -m -u $USER_UID -g $USER_GID -s /usr/sbin/nologin $USERNAME

WORKDIR /app
COPY --from=builder --chown=$USER_UID:$USER_GID /app /app

USER $USERNAME
EXPOSE 8000 8001

# :8000 = the whole app, :8001 = the intake API only (see app/serve.py).
CMD ["python", "-m", "app.serve"]
