# Self-Hosting

Run Raven from a local source checkout or deploy it as a Docker Compose service.
The Compose deployment serves the WebUI through nginx, runs the Raven engine
and its child services in one container, and stores persistent data in a named
volume.

## <span class="em-section-icon em-section-icon--prerequisites" aria-hidden="true"></span>Prerequisites

Docker deployment requires Docker Engine and Docker Compose v2. To run from
source, install Python 3.12, `uv`, Node.js, and npm, then install the project
dependencies before starting the engine.

## <span class="em-section-icon em-section-icon--compose" aria-hidden="true"></span>Start with Docker Compose { #compose }

Build and run the current checkout with Compose. It builds the WebUI and Python
environment into the image, so neither needs a separate host-side build:

```bash
cd docker
docker compose up --build
```

To run the configured image without building the checkout, use
`docker compose up --no-build`. Plain `docker compose up` does not guarantee
that local source changes are rebuilt.

Open <http://127.0.0.1:18793>. The container runs the full `gateway` engine.
Model providers added under **Settings > Model providers** are available on the
next turn without a restart.

See [Docker Deployment](docker.md) for container services, sign-in, provider
setup, and operational guidance.

## <span class="em-section-icon em-section-icon--configuration" aria-hidden="true"></span>Configuration

Compose uses the shell environment and `docker/.env` to interpolate the image,
published port, and build arguments. The service's optional `docker/.env.local`
file overrides container runtime variables, such as provider credentials; it is
not automatically used for Compose interpolation. Store credentials there,
and set build or port overrides in the shell or via explicit `--env-file`
options. See [Docker Deployment](docker.md#configure-environment-values) for examples.

Raven stores configuration, sessions, workspace files, logs, and memory under
`RAVEN_HOME`. In the Compose deployment, this directory is `/data/.raven`, inside
the `raven-data` volume mounted at `/data`. Preserve the volume during upgrades
and restarts.
`docker compose down -v` deletes the volume and all data it contains.

Model request timeouts live under `agents.defaults` in `config.json`:

- `llmCallTimeout` (default 600 seconds) is the wall-clock budget for one
  model request, including a streaming response that keeps producing chunks
  and the time the consumer spends handling each chunk between pulls. It is
  not only model generation time. Increase it if a legitimate generation needs
  longer; receiving another chunk does not reset this budget. A reply that has
  already delivered `finish_reason` gets one additional idle window (at most
  `streamIdleTimeout`, capped at `llmCallTimeout`) to finish its stream, so a
  completed answer is not reported as cut; a call can therefore take that
  window longer than the budget.
- `llmFirstByteTimeout` (default 120 seconds) limits the wait for the first
  response, and `streamIdleTimeout` (default 180 seconds) limits silence after
  streaming starts. These may end a request before its total budget expires.

The call deadline applies to the native Chat Completions, Anthropic Messages,
OpenAI Responses and Codex transports. A timeout closes the request; it does
not guarantee that a remote model server stops its computation. Retry and
partial-answer recovery follow the caller's existing policy, so this is a
per-request limit rather than a limit on the whole multi-agent workflow.

## <span class="em-section-icon em-section-icon--build" aria-hidden="true"></span>Build a Docker image

Build the image using the Makefile target:

```bash
make docker-build
```

The image builds the Rune page when its Rust wasm toolchain is available and
falls back to the legacy React page otherwise. Pass `RAVEN_UI=react` to force
the legacy page or `RAVEN_UI=rune` to require Rune.

The default image tag is `raven:local`. You can set the tag explicitly or choose
which optional dependencies to include:

```bash
make docker-build DOCKER_IMAGE=raven:local
docker build -t raven:local --build-arg RAVEN_EXTRAS="channels,tools,sandbox" .
docker build -t raven:local --build-arg RAVEN_UI=react .
```

To run the local image without rebuilding it, set `RAVEN_IMAGE=raven:local` and
run `docker compose up --no-build` from `docker/`. You can export the variable
or prefix the command with the assignment. To rebuild and start the checkout
through the Makefile instead, use `RAVEN_IMAGE=raven:local make docker-up`.
Stop the services with `make docker-down`.

## <span class="em-section-icon em-section-icon--source" aria-hidden="true"></span>Start the server from source { #from-source }

From the repository root:

```bash
make install-deps
make build-page
uv run raven web
```

`make build-page` (also run by `make build`) builds the Rune browser bundle when the Rust wasm toolchain (Rust
1.99.1, `wasm32-unknown-unknown` and `wasm-bindgen-cli` 0.2.130) is available
and falls back to the legacy React page otherwise. Set `RAVEN_UI=react` to
force the legacy page, or `RAVEN_UI=rune` to require Rune.

`raven web` opens the WebUI and keeps the engine running after the
terminal exits. It defaults to `http://127.0.0.1:18792`. Use
`uv run raven web --foreground` when debugging, or `uv run raven web --stop` to
stop the background engine. Raven can start before a model is configured;
add a provider under **Settings > Model providers** or run `uv run raven onboard`.

To start the engine without opening a browser, use
`uv run raven gateway`.
