# syntax=docker/dockerfile:1.7

# Raven in one image: the Python engine, the built web page, and the nginx that
# serves it.
#
# Why one image and not two. The engine binds its HTTP surface to 127.0.0.1
# (raven/cli/_gateway_page.py and raven/cli/serve_commands.py both call
# `web.TCPSite(runner, "127.0.0.1", port)`), so a reverse proxy in a second
# container has no address to reach it on. nginx therefore shares the engine's
# network namespace by living beside it, which is the same answer ragflow's
# image gives to the same shape. Splitting the two into separate services needs
# a bind address the engine does not offer yet.
#
# Build:
#   docker build -t raven:local .
#   docker build -t raven:local --build-arg RAVEN_EXTRAS="channels,tools,sandbox" .
#   docker build -t raven:local --build-arg RAVEN_UI=react .
#
# Run: see docker/docker-compose.yml.

ARG PYTHON_VERSION=3.12
ARG NODE_VERSION=22
ARG RUST_VERSION=1.99.1

# --- the page ---------------------------------------------------------------
# Builds the served page through scripts/build_web_page.sh, the same policy as
# `make build`: auto (default) builds the Rune wasm bundle when its Rust
# toolchain is available and falls back to the legacy React page otherwise;
# rune requires Rune; react builds the legacy React page only. The Rune bundle
# is built here with the same Rust and wasm-bindgen versions as the release
# workflow.
FROM node:${NODE_VERSION}-bookworm-slim AS web

ARG RUST_VERSION
ARG RAVEN_UI=auto

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        build-essential \
        ca-certificates \
        curl \
        git \
        pkg-config \
        python3 \
    && rm -rf /var/lib/apt/lists/*

ENV RUSTUP_HOME=/usr/local/rustup \
    CARGO_HOME=/usr/local/cargo \
    PATH="/usr/local/cargo/bin:${PATH}"

RUN --mount=type=cache,target=/usr/local/cargo/registry \
    --mount=type=cache,target=/usr/local/cargo/git \
    set -eu; \
    if [ "${RAVEN_UI}" != "react" ]; then \
        if curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs -o /tmp/rustup.sh \
            && sh /tmp/rustup.sh -y --profile minimal \
                --default-toolchain "${RUST_VERSION}" --target wasm32-unknown-unknown \
            && cargo install wasm-bindgen-cli --version 0.2.130 --locked; then \
            rm -f /tmp/rustup.sh; \
        elif [ "${RAVEN_UI}" = "rune" ]; then \
            echo "Rune toolchain installation failed and RAVEN_UI=rune requires it." >&2; \
            exit 1; \
        else \
            rm -f /tmp/rustup.sh; \
            echo "Rune toolchain unavailable; falling back to the legacy React page." >&2; \
        fi; \
    fi

WORKDIR /build

# desktop/rune/web.sh reads ui-web/src/assets/raven-mark.svg and the Rune build
# embeds i18n/messages.json; ui-web also needs ui-shared for the React
# fallback.
COPY ui-web ./ui-web
COPY ui-shared ./ui-shared
COPY i18n ./i18n
COPY desktop/rune ./desktop/rune
COPY scripts/build_web_page.sh ./scripts/build_web_page.sh

RUN --mount=type=cache,target=/root/.npm \
    --mount=type=cache,target=/usr/local/cargo/registry \
    --mount=type=cache,target=/usr/local/cargo/git \
    RAVEN_UI="${RAVEN_UI}" sh scripts/build_web_page.sh --out /build/page-dist

# --- the engine's dependencies ----------------------------------------------
FROM python:${PYTHON_VERSION}-slim AS deps

COPY --from=ghcr.io/astral-sh/uv:0.9 /uv /uvx /bin/

# Most of the tree resolves to manylinux wheels, but a compiler keeps a missing
# one a slow build instead of a failed image. Dropped with this stage.
RUN apt-get update \
    && apt-get install -y --no-install-recommends build-essential \
    && rm -rf /var/lib/apt/lists/*

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never

WORKDIR /app

# Optional extras baked in. `channels` is what makes the gateway more than a
# web page; `tools` is the readability extractor. `sandbox`, `browser` and
# `eval` are opt-in -- each pulls a payload (the OpenShell SDK, a browser binary, the
# huggingface client) that a default deployment does not open.
ARG RAVEN_EXTRAS="channels,tools"

# Dependencies before the project, so editing raven/ does not re-resolve the
# tree. uv reads the workspace from the members' manifests, so those three
# files come first too -- copying the members' sources here would put them back
# in the cache key this layer exists to avoid.
COPY pyproject.toml uv.lock README.md hatch_build.py ./
COPY plugins-dist/everos-memory/pyproject.toml ./plugins-dist/everos-memory/
COPY plugins-dist/ppt-engine/pyproject.toml ./plugins-dist/ppt-engine/
COPY plugins-dist/design-engine/pyproject.toml ./plugins-dist/design-engine/
RUN --mount=type=cache,target=/root/.cache/uv \
    set -eu; \
    flags=""; \
    for extra in $(echo "${RAVEN_EXTRAS}" | tr ',' ' '); do flags="${flags} --extra ${extra}"; done; \
    uv sync --frozen --no-install-project --no-dev ${flags}

# The project itself, editable on purpose: `agents/` and the packaged page are
# discovered beside the package the way a checkout finds them (see
# raven/agent/subagent/vendored_agents.py), so the image needs no wheel-time
# git tree and behaves like the environment the tests run in.
COPY . /app
RUN --mount=type=cache,target=/root/.cache/uv \
    set -eu; \
    flags=""; \
    for extra in $(echo "${RAVEN_EXTRAS}" | tr ',' ' '); do flags="${flags} --extra ${extra}"; done; \
    uv sync --frozen --no-dev ${flags}

# The weights and dictionaries that cannot live in git: the word dictionary the
# tokenizer segments Chinese with, the nltk corpora beside it, and the deepdoc
# vision models the PDF parser runs -- about 160 MB, fetched into the package
# directories their readers look in. Done here rather than at first use so the
# image is self-contained: a container that had to reach huggingface the first
# time somebody uploaded a PDF is one that fails in a deployment with no egress,
# long after the build that could have said so.
#
# RAVEN_RESOURCES=0 builds a smaller image without them. What it costs is
# Chinese segmentation and PDF layout; both report their own absence.
#
# What it also costs is the licence question: one of the four models,
# layout.onnx, stamps AGPL-3.0 into its own metadata. Baking it in here is the
# operator's own fetch inside a container, but an image that is then pushed to
# a registry is redistribution. NOTICES.md, "deepdoc models", has the detail.
ARG RAVEN_RESOURCES="1"
RUN --mount=type=cache,target=/root/.cache/uv \
    set -eu; \
    if [ "${RAVEN_RESOURCES}" = "1" ]; then \
        uv run --frozen --no-dev python scripts/fetch_resources.py; \
    fi

# The distributables beside the host wheel, discovered through the
# `raven.plugins` entry-point group. Both memory backends by default: the
# gateway starts the everos memory server on boot, so without everos-memory
# memory is the one capability that silently does nothing, and
# everos-cloud-memory lets a container point at the hosted EverOS instead
# (raven and httpx only, and it costs nothing until memory.backend names it).
# ppt-engine and design-engine are opt-in -- between them they add
# matplotlib, pymupdf and cairo.
ARG RAVEN_PLUGINS="everos-memory,everos-cloud-memory"
RUN --mount=type=cache,target=/root/.cache/uv \
    set -eu; \
    if [ -n "${RAVEN_PLUGINS}" ]; then \
        paths=""; \
        for plugin in $(echo "${RAVEN_PLUGINS}" | tr ',' ' '); do paths="${paths} ./plugins-dist/${plugin}"; done; \
        uv pip install ${paths}; \
    fi

# --- runtime ----------------------------------------------------------------
FROM python:${PYTHON_VERSION}-slim AS runtime

LABEL org.opencontainers.image.title="Raven" \
      org.opencontainers.image.description="AI-native agent: web page, RPC gateway and IM channels in one container." \
      org.opencontainers.image.licenses="Apache-2.0"

# nginx serves the page and proxies the engine. curl is the health check and
# the sign-in mint. git and ca-certificates are for the agent itself: the
# in-container sandbox backend is the container, so agent commands run in this
# filesystem and a workspace is usually a repository.
#
# procps is not optional here. The slim base ships no `ps`, and the everos
# memory server identifies processes with `ps -ww -p <pid> -o command=`
# (raven_everos/server.py). A missing binary is caught and read as "no match",
# so both callers get a wrong answer that looks like a normal one: the lock
# holder reads as absent, so a running server is invisible and a second one is
# started onto a lock it then dies on; and a stop declares STOPPED on its first
# poll and unlinks the pidfile while the process is still draining. `top`,
# `kill` and `free` come with the package, which is what an operator in
# `docker exec` was reaching for.
#
# lsof is the same module's lock-holder probe. Its port lookup falls back to
# /proc/net; the holder lookup has no fallback. ripgrep is what the agent's
# file search runs when it is there -- without it the tool degrades to a Python
# scan of the tree.
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        ca-certificates \
        curl \
        gettext-base \
        git \
        lsof \
        nginx \
        procps \
        ripgrep \
        tini \
    && rm -rf /var/lib/apt/lists/* \
    && rm -f /etc/nginx/sites-enabled/default

# LibreOffice, because the page cannot draw a .docx, .xlsx or .pptx and the
# gateway converts those to PDF to show them (raven/rpc/pdf_preview.py through
# raven/utils/office.py). Without it every office file in a knowledge base --
# and every deck -- answers the viewer with "LibreOffice is not installed",
# which is a hosted image telling its user to go and install something on it.
#
# The three app packages rather than the `libreoffice` metapackage: the filters
# for Writer, Calc and Impress formats are what a conversion needs, and the
# metapackage adds Base, Draw, Math and a JRE that no conversion here opens.
# --no-install-recommends holds that line.
#
# Fonts are not optional decoration. A slim image ships none, and LibreOffice
# renders every glyph it cannot find as a box -- so a Chinese document, which
# this project expects, would convert to a PDF of tofu. Noto CJK covers those
# and DejaVu the Latin text beside them.
#
# It is the largest thing in this image (roughly 500 MB with the fonts). Build
# with --build-arg RAVEN_OFFICE=0 for a deployment that will never preview an
# office file; the viewer then says what is missing and how to add it, which is
# the same message a host without it gives today.
ARG RAVEN_OFFICE=1
RUN if [ "${RAVEN_OFFICE}" = "1" ]; then \
        apt-get update \
        && apt-get install -y --no-install-recommends \
            fonts-dejavu-core \
            fonts-noto-cjk \
            libreoffice-calc \
            libreoffice-impress \
            libreoffice-writer \
        && rm -rf /var/lib/apt/lists/*; \
    fi

# /data is the single persistence root: HOME and RAVEN_HOME both point into it,
# so config.json, the workspace, sessions, logs and the memory store land under
# one mountable volume.
ENV HOME=/data \
    RAVEN_HOME=/data/.raven \
    PATH="/app/.venv/bin:${PATH}" \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    RAVEN_PAGE_PORT=18792 \
    RAVEN_DIST_ROOT=/app/web-dist

WORKDIR /app

COPY --from=deps /app /app
COPY --from=web /build/page-dist /app/web-dist

COPY docker/nginx/nginx.conf docker/nginx/proxy.conf /etc/nginx/
COPY docker/nginx/raven.conf.template /etc/nginx/templates/raven.conf.template
COPY docker/entrypoint.sh /usr/local/bin/docker-entrypoint.sh
RUN chmod +x /usr/local/bin/docker-entrypoint.sh

# Root, deliberately: nginx as packaged writes its pid and logs under paths a
# non-root user cannot take, and the agent's own tools install into /data. The
# container is the isolation boundary here -- do not also publish the engine's
# port straight to a network you do not trust.
VOLUME ["/data"]
EXPOSE 80

# tini reaps what the agent spawns: the engine launches ACP agents and the
# everos memory server as children, and PID 1 in a shell would leave them.
ENTRYPOINT ["/usr/bin/tini", "--", "/usr/local/bin/docker-entrypoint.sh"]
CMD ["run"]
