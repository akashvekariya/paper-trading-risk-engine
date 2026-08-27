# syntax=docker/dockerfile:1.7
# One image for every Python service (gateway, exchange, marketsim, strategy, recorder, tools).
# The service is chosen by the compose `command`.

ARG PYTHON_IMAGE=python:3.12-slim
ARG UV_IMAGE=ghcr.io/astral-sh/uv:0.11.25

FROM ${UV_IMAGE} AS uv

FROM ${PYTHON_IMAGE} AS base
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/app/.venv
WORKDIR /app

FROM base AS builder
COPY --from=uv /uv /bin/uv
COPY pyproject.toml uv.lock README.md ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-default-groups --no-install-project
COPY src ./src
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-default-groups --no-editable

FROM base AS runtime
RUN useradd --create-home --uid 10001 desk
COPY --from=builder /app/.venv /app/.venv
COPY alembic.ini ./
COPY migrations ./migrations
COPY config ./config
ENV PATH="/app/.venv/bin:${PATH}"
USER desk
CMD ["python", "-m", "desk.gateway"]

# Optional JupyterLab image (compose profile "notebook"); not built unless that profile is used.
FROM builder AS notebook-builder
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-default-groups --group analysis --group notebook --no-editable

FROM base AS notebook
RUN useradd --create-home --uid 10001 desk
COPY --from=notebook-builder /app/.venv /app/.venv
COPY config ./config
ENV PATH="/app/.venv/bin:${PATH}"
USER desk
WORKDIR /home/desk/work
CMD ["jupyter", "lab", "--ip=0.0.0.0", "--port=8888", "--no-browser", "--ServerApp.root_dir=/home/desk/work"]
