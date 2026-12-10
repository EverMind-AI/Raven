# Local Linux runtime for the CAHO workbench; the checkout is cloned at startup.
FROM node:22-bookworm-slim
COPY --from=ghcr.io/astral-sh/uv:0.11.19 /uv /usr/local/bin/uv
RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates curl gettext-base git nginx procps python3 util-linux gcc libc6-dev python3-dev \
    && rm -rf /var/lib/apt/lists/*
ENV PATH="/opt/raven/.venv/bin:${PATH}" \
    UV_PYTHON_INSTALL_DIR=/opt/python UV_LINK_MODE=copy HOME=/data RAVEN_HOME=/data/.raven \
    RAVEN_DIST_ROOT=/opt/raven/ui-web/dist \
    RAVEN_HARNESS_RUNS=/data/runs
WORKDIR /opt/raven
COPY start.sh /usr/local/bin/start-harness
ENTRYPOINT ["sh", "/usr/local/bin/start-harness"]
