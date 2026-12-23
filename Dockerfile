# ResearchPilot as one container: used by Render (render.yaml) and Hugging Face Spaces, and works the same on Railway or Fly.io.
#   docker build -t researchpilot . && docker run -p 8000:8000 --env-file .env -v pilot-data:/data researchpilot
FROM python:3.12-slim

COPY --from=ghcr.io/astral-sh/uv:0.13.6 /uv /uvx /bin/

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    PATH="/opt/venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    FASTEMBED_CACHE_PATH=/opt/fastembed \
    DATA_DIR=/data

WORKDIR /app

# Dependencies first, so a code change does not reinstall them.
COPY pyproject.toml uv.lock .python-version ./
RUN uv sync --frozen --no-dev --no-install-project

COPY . .

# Bake the embedding model into the image: no download (and no slow first request) when the server starts.
RUN python -c "from fastembed import TextEmbedding; TextEmbedding('BAAI/bge-small-en-v1.5')"

# Everything the app writes (accounts, reports, chats, checkpoints, vector index) goes under DATA_DIR.
# Mount a persistent disk there, or it is lost on every deploy.
# Hugging Face Spaces runs the container as user 1000, not root: let any user write the data, the model cache
# and a home folder (some libraries keep caches under ~). On Render it still runs as root and nothing changes.
ENV HOME=/home/user
RUN mkdir -p /data /home/user && chmod -R a+rwX /data /home/user /opt/fastembed
VOLUME ["/data"]
EXPOSE 8000

# One process on purpose: running reports are tracked in memory, so a second worker would not see them.
# --proxy-headers: behind the host's proxy, see the visitor's real address (guest rate limit) and https (secure cookie).
CMD ["sh", "-c", "uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000} --proxy-headers --forwarded-allow-ips='*'"]
