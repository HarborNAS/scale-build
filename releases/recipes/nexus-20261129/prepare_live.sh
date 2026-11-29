#!/bin/bash
set -euo pipefail
base=$(pwd -P)
iso=${1:?prior installer ISO}
version=$(python3 -c 'import json; print(json.load(open("inputs/parameters.json"))["version"])')
epoch=$(python3 -c 'import json; print(json.load(open("inputs/parameters.json"))["epoch"])')
echo "d88f23e10bd140f343ec5ba5fb196627a69e69172719e153aafd04cc5b2fc093  $iso" | sha256sum -c -
mkdir -p iso-work
xorriso -osirrox on -indev "$iso" -extract /live/filesystem.squashfs iso-work/original-live.squashfs
docker run --rm --network none -v "$base/iso-work:/work" -w /work -e VERSION="$version" -e SOURCE_DATE_EPOCH="$epoch" sha256:982bd35b040bdb17f5c18c9ed2db623bc99ed8082b6d8ff08edd50e4e2f9f567 bash -euc '
  unsquashfs -processors 6 -no-progress -d live original-live.squashfs
  test "$(cat live/etc/version)" = "26.04.0-20261122-074416"
  test -z "$(find live/root/.ssh live/etc/ssh -type f \( -name "authorized_keys" -size +0c -o -name "ssh_host_*_key" \) -print 2>/dev/null)"
  printf "%s" "$VERSION" > live/etc/version
  mksquashfs live rc4-live.squashfs -comp xz -processors 8 -mem 1024M -noappend -no-progress
  test "$(unsquashfs -cat rc4-live.squashfs etc/version)" = "$VERSION"'
sha256sum iso-work/{original-live,rc4-live}.squashfs
