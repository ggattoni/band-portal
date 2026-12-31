# syntax=docker/dockerfile:1

# Stage 1: Build
FROM python:3.15-alpine AS builder

# Install uv. Renovate updates the version.
COPY --from=ghcr.io/astral-sh/uv:0.14.0@sha256:63f073253f2826c7776cfd6072c08003422c4ada0ed87c7edc734ad2358f2c7f /uv /uvx /bin/

WORKDIR /app

# Copy dependency files
COPY pyproject.toml uv.lock* ./

# Install dependencies (without dev dependencies)
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --no-install-project

# Copy source code
COPY src/ src/
COPY tools/ tools/
COPY README.md LICENSE hatch_build.py ./

# Tailwind needs libstdc++
RUN apk add --no-cache libstdc++

# Install the project, which also builds the stylesheet. uv caches builds without
# noticing code changes, hence --reinstall-package.
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --no-editable --reinstall-package band_portal


# Stage 2: Runtime
FROM python:3.15-alpine AS runtime

# Install Alpine's security fixes, and what downloads from YouTube need: deno runs
# YouTube's scripts and ffmpeg repackages the sound. Drop pip, which nothing uses.
RUN apk upgrade --no-cache && \
    apk add --no-cache deno ffmpeg && \
    pip uninstall --yes --root-user-action=ignore pip

# Create non-root user for security
RUN addgroup -g 1000 appgroup && \
    adduser -u 1000 -G appgroup -D appuser

WORKDIR /app

# Copy virtual environment from builder
COPY --from=builder /app/.venv /app/.venv

# Set environment variables
ENV PATH="/app/.venv/bin:$PATH"
ENV PYTHONUNBUFFERED=1
ENV PYTHONDONTWRITEBYTECODE=1

ENV BAND_PORTAL_DATA=/data

RUN mkdir /data && chown appuser:appgroup /data
VOLUME /data
EXPOSE 8000

# Switch to non-root user
USER appuser

# Default command
ENTRYPOINT ["band_portal"]
CMD ["serve", "--host", "0.0.0.0"]
