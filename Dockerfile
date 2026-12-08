# Start from an official minimal Linux image with Python 3.12 installed.
FROM python:3.12-slim

# Copy the uv binary from Astral's official image into our container.
COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv

# Set /app as the working folder for all commands below.
WORKDIR /app

# Copy dependency files first so Docker caches installed packages across code edits.
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --frozen --no-dev

# Copy application source code after dependencies are cached.
COPY src ./src

# Point Python to src/ and store SQLite data inside the persistent /app/data folder.
ENV PYTHONPATH=/app/src
ENV NWEN_DB=/app/data/nwen.db

# Start the nwen MCP server over stdio.
CMD ["/app/.venv/bin/python", "-m", "nwen.server"]
