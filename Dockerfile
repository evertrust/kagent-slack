FROM python:3.14-slim

ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=0 PYTHONUNBUFFERED=1
WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN --mount=from=ghcr.io/astral-sh/uv:0.13.13,source=/uv,target=/bin/uv uv sync --locked --no-dev --no-install-project
COPY main.py handlers.py ./

USER 65534:65534
CMD ["/app/.venv/bin/python", "main.py"]
