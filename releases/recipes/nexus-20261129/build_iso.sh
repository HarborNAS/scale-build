#!/bin/bash
set -euo pipefail
upstream=${1:?prior installer ISO}
version=$(python3 -c 'import json; print(json.load(open("inputs/parameters.json"))["version"])')
release=assembly/release
update=$(realpath -e "$release/TrueNAS-SCALE-$version.update")
image="$release/TrueNAS-SCALE-$version-HarborOS.iso"
test -f "$update" && test ! -e "$image"
echo "d88f23e10bd140f343ec5ba5fb196627a69e69172719e153aafd04cc5b2fc093  $upstream" | sha256sum -c -
work=$(mktemp -d iso-work/rc4-medium.XXXXXXXX)
tree="$work/tree"
mkdir "$tree"
extract=(xorriso -abort_on FAILURE -osirrox on -indev "$upstream")
for entry in .disk boot EFI efi efi.img initrd.img vmlinuz; do
    extract+=(-extract "/$entry" "$tree/$entry")
done
"${extract[@]}"
# Preserve both reviewed bootloaders. The optical EFI image differs from the
# FAT system partition read by firmware when the ISO is written to a USB stick.
esp=$(sfdisk --json "$upstream" | python3 -c '
import json,sys
t=json.load(sys.stdin)["partitiontable"]
p, = (p for p in t["partitions"] if p["type"].upper()=="C12A7328-F81F-11D2-BA4B-00A0C93EC93B")
assert t["sectorsize"]==512
print(p["start"],p["size"])')
read -r start size <<< "$esp"
dd if="$upstream" of="$work/esp.img" bs=512 skip="$start" count="$size" status=none
dd if="$upstream" of="$work/grub.mbr" bs=1 count=432 status=none
xorriso -as mkisofs -iso-level 3 -R -V ISOIMAGE -o "$work/candidate.iso" \
    --grub2-mbr "$work/grub.mbr" -partition_offset 16 \
    -append_partition 2 0xef "$work/esp.img" -appended_part_as_gpt \
    -c /boot.catalog -b /boot/grub/i386-pc/eltorito.img -no-emul-boot \
    -boot-load-size 4 -boot-info-table --grub2-boot-info \
    -eltorito-alt-boot -e /efi.img -no-emul-boot \
    -graft-points "/=$tree" "/TrueNAS.update=$update" "/live/filesystem.squashfs=iso-work/rc4-live.squashfs"
xorriso -osirrox on -indev "$work/candidate.iso" -extract /TrueNAS.update "$work/readback.update" \
    -extract /live/filesystem.squashfs "$work/readback-live.squashfs"
for member in "$work/readback.update" "$work/readback-live.squashfs"; do
    test -f "$member" && test ! -L "$member" || { echo "Expected an embedded regular file: $member" >&2; exit 1; }
done
test "$(stat -c %s "$work/candidate.iso")" -gt "$(stat -c %s "$update")"
cmp "$update" "$work/readback.update"
cmp iso-work/rc4-live.squashfs "$work/readback-live.squashfs"
test "$(unsquashfs -cat "$work/readback-live.squashfs" etc/version)" = "$version"
xorriso -indev "$work/candidate.iso" -report_el_torito plain > "$work/boot-info.txt"
grep -q BIOS "$work/boot-info.txt"
grep -q UEFI "$work/boot-info.txt"
sfdisk --json "$work/candidate.iso" > "$work/gpt.json"
python3 - "$work" <<'PY'
import json, pathlib, sys
work = pathlib.Path(sys.argv[1])
table = json.loads((work/'gpt.json').read_bytes())['partitiontable']
parts = sorted(table['partitions'], key=lambda part: part['start'])
assert table['label'] == 'gpt' and table['sectorsize'] == 512
assert all(left['start']+left['size'] <= right['start'] for left,right in zip(parts,parts[1:]))
esp, = (part for part in parts if part['type'].upper() == 'C12A7328-F81F-11D2-BA4B-00A0C93EC93B')
with (work/'candidate.iso').open('rb') as image:
    image.seek(esp['start'] * 512)
    assert image.read(esp['size'] * 512) == (work/'esp.img').read_bytes()
PY
ln "$work/candidate.iso" "$image"
(cd "$release" && sha256sum "$(basename "$image")" > "$(basename "$image").sha256")
cat "$image.sha256"
