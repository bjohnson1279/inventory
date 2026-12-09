# Multi-runtime non-root sandbox image for bjohnson1279/inventory conformance targets.
# Base target: Node 22 + Python 3.12 + PHP 8.2 (pdo_pgsql, mbstring) + git
FROM ubuntu:24.04 AS sandbox-base

ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    NODE_ENV=test

RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates \
    curl \
    git \
    gnupg \
    python3 \
    python3-pip \
    python3-venv \
    php-cli \
    php-mbstring \
    php-pgsql \
    php-xml \
    php-curl \
    php-zip \
    unzip \
    postgresql-client \
    && curl -fsSL https://deb.nodesource.com/setup_22.x | bash - \
    && apt-get install -y --no-install-recommends nodejs \
    && curl -sS https://getcomposer.org/installer | php -- --install-dir=/usr/local/bin --filename=composer \
    && python3 -m pip install --break-system-packages PyYAML pytest pytest-asyncio flake8 \
    && rm -rf /var/lib/apt/lists/*

# Create unprivileged sandbox user (uid 10001) and mount points
RUN groupadd --gid 10001 sandbox \
    && useradd --uid 10001 --gid 10001 --create-home --shell /bin/bash sandbox \
    && mkdir -p /workspace /artifacts /tmp \
    && chown -R 10001:10001 /workspace /artifacts /home/sandbox

WORKDIR /workspace
USER 10001:10001

# Optional target with Playwright Chromium for live PG16 browser E2E
FROM sandbox-base AS sandbox-e2e
USER root
RUN npx --yes playwright install chromium --with-deps \
    && rm -rf /var/lib/apt/lists/*
USER 10001:10001
