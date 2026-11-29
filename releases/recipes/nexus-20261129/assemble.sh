#!/bin/bash
# Assemble from the sealed RC1 binary base on an empty output filesystem.
set -euo pipefail
repo=$(git rev-parse --show-toplevel)
test -z "$(git -C "$repo" status --porcelain)"
recipe="$repo/releases/recipes/nexus-20261129"
inputs=$(realpath "${1:?read-only input directory}")
previous=$(realpath "${2:?verified RC1 build directory}")
output=$(realpath "${3:?candidate output directory}")
lock=releases/nexus-native-rc4-20261129.candidate.json
cmp "$repo/$lock" "$inputs/candidate.json"
test "$(git -C "$repo" rev-parse "HEAD:$lock")" = "$(git -C "$repo" rev-parse "$(cat "$inputs/lock-commit.txt"):$lock")"
image=sha256:982bd35b040bdb17f5c18c9ed2db623bc99ed8082b6d8ff08edd50e4e2f9f567
test ! -e "$output/rc" && test ! -e "$output/meta-package"
echo "3af1597b9f297de22736d8bdc56b63df607ce5aaf38f1165b8aeb78463b1b422  $previous/assembly/release/TrueNAS-SCALE-26.04.0-20261126-122046.update" | sha256sum -c -
echo "ec817d460376d51a13a80971fca1e17f41af28e66bf535113cb355ea016cf7ca  $previous/assembly/rc/rootfs.squashfs" | sha256sum -c -
echo "992f022aad38f618707969f28e0d8334bb167f2075c697f1293f08283e6885f8  $inputs/installer.tar" | sha256sum -c -
container=(docker run --rm --network none -v "$output:/build" -v "$inputs:/inputs:ro" -v "$repo:/src:ro"
  -v "$previous:/previous:ro" -v "$previous/middleware-work:/newmw:ro" -e PYTHONPATH=/src -e PYTHONDONTWRITEBYTECODE=1
  -e HARBOROS_PRODUCT=nexus -e HARBOROS_RELEASE_MANIFEST=/inputs/candidate.json -w /src "$image")
test ! -e "$output/rootfs"
"${container[@]}" unsquashfs -processors 10 -no-progress -d /build/rootfs /previous/assembly/rc/rootfs.squashfs
for stage in install_candidate.py seal_candidate.py build_outer.py; do
    "${container[@]}" python3 "/src/releases/recipes/nexus-20261129/$stage"
done
"${container[@]}" chown --reference=/build /build/release
