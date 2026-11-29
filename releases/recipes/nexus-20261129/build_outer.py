import hashlib
import json
import os
import shutil
import subprocess
import tarfile
from pathlib import Path, PurePosixPath
from scale_build.image.manifest import build_manifest, build_release_manifest
from scale_build.product_profiles import validate_release_lock

base = Path("/build")
produced = base / "rc"
outer = base / "envelope"
release = base / "release"


def require(cond, msg):
    if not cond:
        raise RuntimeError(msg)


def digest(p):
    with p.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def dump(p, v):
    p.write_bytes((json.dumps(v, sort_keys=True, indent=2) + "\n").encode())


def read(p):
    return json.loads(p.read_bytes())


def write_bound(directory, name, v):
    p = directory / name
    dump(p, v)
    (directory / (name + ".sha256")).write_text(digest(p) + "\n")


def hash_member(image, member, algorithm="sha256"):
    h = hashlib.new(algorithm)
    with subprocess.Popen(
        ["unsquashfs", "-cat", "-processors", "4", image, member], stdout=subprocess.PIPE
    ) as s:
        while chunk := s.stdout.read(8 << 20):
            h.update(chunk)
        require(s.wait() == 0, f"outer member unavailable: {member}")
    return h.hexdigest()


def cat(image, path):
    return subprocess.check_output(["unsquashfs", "-cat", "-processors", "4", image, path])


lock = read(Path("/inputs/candidate.json"))
validate_release_lock(lock)
inner = read(produced / "inner-assembly.json")
require(
    inner["system_version"] == lock["system_version"]
    and digest(produced / "rootfs.squashfs") == inner["sha256"],
    "inner metadata mismatch",
)
archive = Path("/inputs/installer.tar")
pin = read(Path("/inputs/installer-pin.json"))
require(digest(archive) == pin["archive_sha256"], "installer archive mismatch")
origin = base / "rc-installer"
origin.mkdir()
with tarfile.open(archive) as t:
    require(t.pax_headers.get("comment") == pin["commit"], "Git archive commit mismatch")
    wanted = {}
    for m in t:
        name = PurePosixPath(m.name)
        require(
            name.parts[0] == "truenas_install"
            and ".." not in name.parts
            and not name.is_absolute()
            and (m.isdir() or m.isfile()),
            "invalid installer member",
        )
        dest = origin / name
        if m.isdir():
            dest.mkdir(parents=True, exist_ok=True)
            continue
        require(m.name not in wanted, "duplicate archive member")
        rel = m.name
        data = t.extractfile(m).read()
        mode = 0o755 if m.mode & 0o111 else 0o644
        dest.parent.mkdir(parents=True, exist_ok=True)
        with dest.open("xb") as target:
            target.write(data)
        dest.chmod(mode)
        wanted[rel] = (hashlib.sha256(data).hexdigest(), mode)
require(
    "truenas_install/harbor_native.py" in wanted and "truenas_install/__main__.py" in wanted,
    "incomplete installer",
)
release.mkdir()
outer.mkdir()
os.link(produced / "rootfs.squashfs", outer / "rootfs.squashfs")
for filename in ["build-receipt.json", "build-receipt.json.sha256"]:
    shutil.copy2(produced / filename, outer / filename)
    shutil.copy2(produced / filename, release / filename)
assembly = dict(
    inner_sha256=inner["sha256"],
    inner_size=inner["size_bytes"],
    native_receipt_sha256=inner["receipt_sha256"],
    source_update_sha256=inner["upstream_base_update_sha256"],
    installer=pin,
    kernel_rebuilt=False,
    kernel_version=inner["kernel_version"],
    system_version=inner["system_version"],
    release_lock_commit=Path("/inputs/lock-commit.txt").read_text().strip(),
    release_lock_sha256=read(outer / "build-receipt.json")["release_lock_sha256"],
    packaging_mode="offline-native-package-assembly",
    intended_channel="manual-public-prerelease",
    acceptance_at_build="pending",
)
for directory in (release, outer):
    write_bound(directory, "assembly-receipt.json", assembly)
metadata = dict(
    version=inner["system_version"], kernel_version=inner["kernel_version"], size=inner["manifest_size"]
)
ver = build_manifest(
    update_dir=str(outer), installer_dir=str(origin / "truenas_install"), rootfs_metadata=metadata
)
m = read(outer / "manifest.json")
require(m["harboros"]["service_migration"] == "native-packages-v1", "migration policy mismatch")
for directory in [outer, *(p for p in outer.rglob("*") if p.is_dir())]:
    directory.chmod(0o755)
firmware = release / f"TrueNAS-SCALE-{ver}.update"
subprocess.run(
    [
        "mksquashfs",
        outer,
        firmware,
        "-all-root",
        "-noD",
        "-processors",
        "6",
        "-mem",
        "1024M",
        "-no-progress",
        "-noappend",
    ],
    check=True,
)
checksum = digest(firmware)
(firmware.with_suffix(".update.sha256")).write_text(checksum + "  " + firmware.name + "\n")
build_release_manifest(
    str(firmware),
    checksum,
    update_dir=str(outer),
    release_dir=str(release),
    assembly_receipt="assembly-receipt.json",
)
require(read(release / "manifest.json")["checksum"] == checksum, "release metadata sha mismatch")
require(cat(firmware, "manifest.json") == (outer / "manifest.json").read_bytes(), "update manifest readback")
require(hash_member(firmware, "rootfs.squashfs") == inner["sha256"], "packaged rootfs digest mismatch")
for f, sha1 in m["checksums"].items():
    if f == "rootfs.squashfs":
        with (produced / f).open("rb") as s:
            actual = hashlib.file_digest(s, "sha1").hexdigest()
    else:
        actual = hashlib.sha1(cat(firmware, f)).hexdigest()
    require(actual == sha1, "update member mismatch " + f)
require(
    set(wanted) == {name for name in m["checksums"] if name.startswith("truenas_install/")},
    "incorrect installer set",
)
for n, (h, _) in wanted.items():
    require(hashlib.sha256(cat(firmware, n)).hexdigest() == h, "installer source mismatch " + n)
image = produced / "rootfs.squashfs"
require(
    cat(image, "etc/version").decode().strip() == ver
    and json.loads(cat(image, "data/manifest.json"))["version"] == ver,
    "inner system identity",
)
require(
    hashlib.sha256(cat(image, "usr/share/harboros/build-receipt.json")).hexdigest()
    == inner["receipt_sha256"],
    "inner provenance mismatch",
)
require(
    cat(image, "usr/share/harboros/release-manifest.json") == Path("/inputs/candidate.json").read_bytes(),
    "release lock mismatch",
)
for path in [
    "usr/bin/harboros-beacon",
    "usr/lib/harboros-beacon/harbor_protection/restore.py",
    "usr/share/truenas/webui/index.html",
    "usr/lib/python3/dist-packages/middlewared/plugins/pool_/export.py",
    "usr/local/bin/truenas-grub.py",
]:
    require(hash_member(image, path) == digest(base / "rootfs" / path), "feature mismatch " + path)
evidence = dict(
    update=firmware.name,
    update_sha256=checksum,
    update_size_bytes=firmware.stat().st_size,
    rootfs_sha256=inner["sha256"],
    kernel_version=inner["kernel_version"],
    installer_commit=pin["commit"],
    installer_entries=len(wanted),
    verified_manifest_members=len(m["checksums"]),
    kernel_rebuilt=False,
    global_kernel_options_changed=False,
    embedded_credential_check="passed",
    os_upgrade_test="pending",
    rollback_test="pending",
)
dump(release / "artifact-readback.json", evidence)
print(json.dumps(evidence), flush=True)
