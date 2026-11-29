#!/bin/bash
set -euo pipefail
venv=$(mktemp -d "${RUNNER_TEMP:-/tmp}/harboros-publish.XXXXXXXX")
trap 'rm -rf -- "$venv"' EXIT
python3 -m venv "$venv"
"$venv/bin/pip" --disable-pip-version-check install -q -r updateserver/requirements.txt
PATH="$venv/bin:$PATH" "$venv/bin/python" -m scale_build.release_mirrors "$@"
