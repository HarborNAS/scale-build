#!/bin/bash
set -euo pipefail

repo=$(git rev-parse --show-toplevel)
base=$(realpath -e "${1:?verified RC4 update}")
inputs=$(realpath -e "${2:?component input directory}")
output=${3:?new output directory}

mkdir -p "$output"
output=$(realpath "$output")
test -z "$(find "$output" -mindepth 1 -maxdepth 1 -print -quit)"

image=sha256:982bd35b040bdb17f5c18c9ed2db623bc99ed8082b6d8ff08edd50e4e2f9f567
docker run --rm --network none \
  -v "$repo:/src:ro" \
  -v "$base:/base/rc4.update:ro" \
  -v "$inputs:/inputs:ro" \
  -v "$output:/build" \
  -e PYTHONPATH=/src \
  -e PYTHONDONTWRITEBYTECODE=1 \
  -e SOURCE_DATE_EPOCH=1796011660 \
  -w /src \
  "$image" \
  python3 /src/releases/recipes/p0-overlay-20261130/build.py

