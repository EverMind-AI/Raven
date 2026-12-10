#!/bin/sh
# Prepare a dedicated Linux source checkout for both the web UI and its AppWorld worker.
set -eu
cd "$(dirname "$0")/.."
if [ "$(uname -s)" != Linux ] || [ "$(id -u)" != 0 ]; then
    echo 'Use the Docker workbench, or run this on a dedicated Linux worker as root.' >&2
    exit 1
fi
for tool in git uv npm setpriv flock; do
    command -v "$tool" >/dev/null || { echo "Required command missing: $tool" >&2; exit 1; }
done
worker_home=${RAVEN_HOME:-"$HOME/.raven"}
mkdir -p -m 700 "$worker_home"
default_data="$PWD/appworld_env"
[ -d "$default_data" ] || default_data="$worker_home/harness/appworld"
data=${RAVEN_HARNESS_APPWORLD:-"$default_data"}
mkdir -p -m 700 "$data"
exec 9>"$data/.prepare.lock"
flock 9
uv sync --frozen --no-dev --python 3.13
if ! setpriv --reuid=65534 --regid=65534 --clear-groups -- test -r "$PWD/caho/run_caho.py"; then
    echo 'The isolated editor needs a traversable source checkout. Use the Docker workbench or a dedicated path such as /opt/raven.' >&2
    exit 1
fi
if [ "${RAVEN_HARNESS_PREPARE_APPWORLD:-1}" = 1 ]; then
    if [ ! -x "$data/appworld-venv/bin/python" ]; then
        uv venv --allow-existing --python 3.11 "$data/appworld-venv"
    fi
    uv --no-config pip install --python "$data/appworld-venv/bin/python" 'appworld==0.1.3.post1'
    .venv/bin/python -m raven.ops.harness_setup "$data"
fi
npm ci --prefix ui-web --no-audit --no-fund
npm run --prefix ui-web build
.venv/bin/python ui-web/build.py
