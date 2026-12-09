#!/bin/sh
# Clone the selected revision into a writable worker and start the Raven Web UI.
set -eu
mkdir -p -m 700 "$RAVEN_HOME"
repo=/opt/raven
if [ ! -d "$repo/.git" ]; then
    git init -q "$repo"
fi
GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=safe.directory GIT_CONFIG_VALUE_0=/root/seed.git git -C "$repo" fetch -q --no-tags --depth=1 file:///root/seed.git HEAD
git -C "$repo" checkout -q --detach FETCH_HEAD
cd "$repo"
if [ ! -f scripts/prepare-harness.sh ]; then
    echo 'The checked-out Git revision does not contain the Harness workbench.' >&2
    exit 1
fi
sh scripts/prepare-harness.sh
cp docker/nginx/nginx.conf docker/nginx/proxy.conf /etc/nginx/
mkdir -p /etc/nginx/templates
cp docker/nginx/raven.conf.template /etc/nginx/templates/
exec sh docker/entrypoint.sh run
