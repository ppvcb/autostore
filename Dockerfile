FROM node:22-bookworm-slim

ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PORT=3000 \
    AUTOSTORE_WEB_PORT=8091 \
    PYTHON_BIN=/opt/venv/bin/python

WORKDIR /app

# System packages required for Python runtime, psutil C extensions, and healthchecks
RUN apt-get update && apt-get install -y --no-install-recommends \
    python3 \
    python3-pip \
    python3-venv \
    gcc \
    python3-dev \
    curl \
    ca-certificates \
    && rm -rf /var/lib/apt/lists/*

# Pre-build isolated Python virtual environment for AutoStore
COPY autoshops/requirements.txt ./autoshops/requirements.txt
RUN python3 -m venv /opt/venv \
    && /opt/venv/bin/pip install --no-cache-dir --upgrade pip \
    && /opt/venv/bin/pip install --no-cache-dir -r ./autoshops/requirements.txt

# Install Node dependencies first for optimal Docker layer caching
COPY package.json package-lock.json* ./
RUN if [ -f package-lock.json ]; then npm ci; else npm install; fi

# Copy application source
COPY . .

# Build frontend assets (if present) and ensure runtime permissions for non-root hosts
RUN npm run build \
    && mkdir -p /app/autoshops/data \
    && chmod -R a+rX /opt/venv \
    && chmod -R a+rwX /app/autoshops/data

EXPOSE 3000

HEALTHCHECK --interval=30s --timeout=10s --start-period=25s --retries=3 \
    CMD curl -fsS "http://127.0.0.1:${PORT:-3000}/health" || exit 1

CMD ["npm", "start"]
