#!/bin/bash
set -euo pipefail
upstream=${1:?prior installer ISO}
version=$(python3 -c 'import json; print(json.load(open("inputs/parameters.json"))["version"])')
release=assembly/release
update="$release/TrueNAS-SCALE-$version.update"
image="$release/TrueNAS-SCALE-$version-HarborOS.iso"
test -f "$update" && test ! -e "$image"
echo "d88f23e10bd140f343ec5ba5fb196627a69e69172719e153aafd04cc5b2fc093  $upstream" | sha256sum -c -
xorriso -abort_on FAILURE -indev "$upstream" -outdev "$image" -map "$update" /TrueNAS.update -map iso-work/rc4-live.squashfs /live/filesystem.squashfs -boot_image any replay -commit -end
xorriso -osirrox on -indev "$image" -extract /TrueNAS.update iso-work/readback.update -extract /live/filesystem.squashfs iso-work/readback-live.squashfs
cmp "$update" iso-work/readback.update
cmp iso-work/rc4-live.squashfs iso-work/readback-live.squashfs
test "$(unsquashfs -cat iso-work/readback-live.squashfs etc/version)" = "$version"
xorriso -indev "$image" -report_el_torito plain > iso-work/boot-info.txt
grep -q BIOS iso-work/boot-info.txt && grep -q UEFI iso-work/boot-info.txt
(cd "$release" && sha256sum "$(basename "$image")" > "$(basename "$image").sha256")
cat "$image.sha256"
