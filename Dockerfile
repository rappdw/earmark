# earmark: one image for the API (`earmark serve`) and the worker (`earmark worker`).
# Built and checked by .github/workflows/container.yml on linux/arm64; never run in the
# build sandbox. See docs/deploy.md.

FROM ghcr.io/astral-sh/uv:0.13.14@sha256:c27ad011934a5ce853963fef628d402706dac38f6621bf9ccdae416e8fb225e8 AS uv

FROM python:3.13.18-slim-trixie@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7 AS build
COPY --from=uv /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/app/.venv
WORKDIR /src
# Optional extras, space-separated: "transcribe youtube" (default), one of them, or "".
ARG EXTRAS="transcribe youtube"
COPY pyproject.toml uv.lock .python-version README.md ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --no-dev --no-install-project \
      $(for e in $EXTRAS; do printf -- '--extra %s ' "$e"; done)
COPY src ./src
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --no-dev --no-editable \
      $(for e in $EXTRAS; do printf -- '--extra %s ' "$e"; done)

FROM python:3.13.18-slim-trixie@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7 AS runtime
# The user that owns /data.
ARG UID=1000
ARG GID=1000
RUN test "$UID" -ne 0 && test "$GID" -ne 0 \
 && apt-get update \
 && apt-get install -y --no-install-recommends ca-certificates \
 && rm -rf /var/lib/apt/lists/* \
 && groupadd --gid "$GID" --non-unique earmark \
 && useradd --uid "$UID" --gid "$GID" --non-unique --create-home \
      --home-dir /home/earmark --shell /usr/sbin/nologin earmark \
 && install -d -o earmark -g earmark -m 0750 /data
COPY --from=build /app/.venv /app/.venv
ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    EARMARK_HOST=0.0.0.0 \
    EARMARK_DATA_DIR=/data \
    HF_HOME=/data/huggingface \
    HF_HUB_DISABLE_TELEMETRY=1
WORKDIR /home/earmark
USER earmark:earmark
EXPOSE 8787
ENTRYPOINT ["earmark"]
CMD ["serve"]
