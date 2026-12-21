# Meridian — Free Hugging Face 16 GB CPU Space (2 vCPU, 16 GB RAM, $0/mo)
FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    ENV=production \
    PORT=7860 \
    MERIDIAN_DB_PATH=/app/data/meridian.db

# Create non-root user (required by Hugging Face Spaces)
RUN useradd -m -u 1000 user
WORKDIR /app

# Minimal OS deps (for optional llama-cpp-python wheel / TLS certs)
RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates \
    curl \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir --upgrade pip && \
    pip install --no-cache-dir -r /app/requirements.txt

# Optional: install CPU wheel of llama-cpp-python if available; app falls back cleanly if absent
RUN pip install --no-cache-dir llama-cpp-python \
    --extra-index-url https://abetlen.github.io/llama-cpp-python/whl/cpu || true

COPY --chown=user:user . /app
RUN mkdir -p /app/data /app/data/models /app/data/backups && chown -R user:user /app/data

USER user
EXPOSE 7860

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD curl -fsS http://127.0.0.1:7860/health || exit 1

# Single Uvicorn worker so SQLite WAL + background MeridianWorker never duplicate threads
CMD ["uvicorn", "app:app", "--host", "0.0.0.0", "--port", "7860", "--workers", "1"]
