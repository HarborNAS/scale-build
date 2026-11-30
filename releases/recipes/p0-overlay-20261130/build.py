from __future__ import annotations

import hashlib
import json
import os
import shutil
import stat
import subprocess
import tarfile
from datetime import datetime, timezone
from pathlib import Path

from scale_build.image import mtree


BASE_UPDATE_SHA256 = "201e186f652e0279e898344ed64b4e9a36de97ba7748946e65a53f1ebd01042e"
BASE_ROOTFS_SHA256 = "a4b53fa9e58c773a9b0c9e2cc701836b55a198f45d81070f46204ee5e2784aad"
SYSTEM_VERSION = "26.04.0-20261129-045133"
SOURCE_DATE_EPOCH = 1796011660
COMPONENTS = {
    "middlewared": {
        "filename": "middlewared_20261130115238~truenas+1_all.deb",
        "sha256": "c67bac98ed4dd46fba2972d977a76e70b34d7dbb4f9f2c19e3870db55afc3444",
        "version": "20261130115238~truenas+1",
        "commit": "f4d1c24a7c59be515f91f552545767aaa59b34cf",
        "repository": "https://github.com/HarborNAS/middleware",
        "receipt": "middlewared.build-receipt.json",
        "receipt_sha256": "0bc278cccafafed2d72e2cf11095145b7b79f4c2bee6d0937daf22a2c96d4a46",
    },
    "truenas-webui": {
        "filename": "truenas-webui_20261130114858~truenas+1_all.deb",
        "sha256": "18e9772358202746c0d3f2b4f3668f45879a1233a8eaf8ab05c773ec5f67ba7c",
        "version": "20261130114858~truenas+1",
        "commit": "0b5ede8d9c5b659e2db8ccd054a6aa29aab40985",
        "repository": "https://github.com/HarborNAS/webui",
        "receipt": "truenas_webui.build-receipt.json",
        "receipt_sha256": "2136b25a26cb00b2a91b5134405aca35fa3d7167481b7f5865e8549df6ce4f23",
    },
}
GITMANIFEST_SHA256 = "c381b511054dae9e9232d4b66e0e56ae35be866772898d3b713178e1f9963875"
BUILDER_COMMIT = "9aec4e5be0c11f87ee5e9b0ed5188678c41559d0"

base = Path("/base/rc4.update")
inputs = Path("/inputs")
work = Path("/build")
envelope = work / "envelope"
root = work / "rootfs"
new_rootfs = work / "rootfs.squashfs"
output = work / "HarborOS-26.04.0-20261129-045133-p0-20261130.update"


def require(condition: bool, message: str) -> None:
    if not condition:
        raise RuntimeError(message)


def sha256(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def sha1(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha1").hexdigest()


def read_json(path: Path):
    return json.loads(path.read_bytes())


def write_json(path: Path, value) -> None:
    path.write_bytes((json.dumps(value, sort_keys=True, indent=2) + "\n").encode())


def run(*command: str, **kwargs) -> None:
    subprocess.run(command, check=True, **kwargs)


def output_of(*command: str) -> str:
    return subprocess.check_output(command, text=True).strip()


def package_fields(path: Path) -> dict[str, str]:
    fields = output_of(
        "dpkg-deb", "-f", path,
        "Package", "Version", "Architecture", "Depends", "Pre-Depends", "Source", "Built-Using",
    ).splitlines()
    result = {}
    for line in fields:
        if ": " in line:
            key, value = line.split(": ", 1)
            result[key.lower().replace("-", "_")] = value
    for key in ("depends", "pre_depends", "source", "built_using"):
        result.setdefault(key, "")
    return result


def package_payload(path: Path) -> dict:
    files = {}
    with subprocess.Popen(["dpkg-deb", "--fsys-tarfile", path], stdout=subprocess.PIPE) as dpkg:
        with tarfile.open(fileobj=dpkg.stdout, mode="r|") as archive:
            for member in archive:
                relative = member.name.removeprefix("./")
                if (
                    not member.isfile()
                    or not relative.startswith(("usr/", "lib/"))
                    or relative.startswith("usr/share/doc/")
                ):
                    continue
                digest = hashlib.sha256()
                source = archive.extractfile(member)
                while chunk := source.read(1 << 20):
                    digest.update(chunk)
                target = root / relative
                require(target.is_file(), f"installed payload missing: {relative}")
                require(sha256(target) == digest.hexdigest(), f"installed payload mismatch: {relative}")
                files[relative] = digest.hexdigest()
        require(dpkg.wait() == 0, f"cannot read package payload: {path.name}")
    return {
        "fields": package_fields(path),
        "deb_sha256": sha256(path),
        "checked_files": len(files),
        "checked_paths_sha256": hashlib.sha256(
            json.dumps(files, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest(),
    }


require(sha256(base) == BASE_UPDATE_SHA256, "unexpected RC4 base update")
require(sha256(inputs / "GITMANIFEST") == GITMANIFEST_SHA256, "unexpected component Git manifest")
git_manifest = (inputs / "GITMANIFEST").read_text().splitlines()
require(
    f"https://github.com/HarborNAS/scale-build {BUILDER_COMMIT}" in git_manifest,
    "builder commit missing from Git manifest",
)
for name, component in COMPONENTS.items():
    package = inputs / component["filename"]
    receipt_path = inputs / component["receipt"]
    require(sha256(package) == component["sha256"], f"unexpected {name} package")
    require(sha256(receipt_path) == component["receipt_sha256"], f"unexpected {name} receipt")
    receipt = read_json(receipt_path)
    artifact, = receipt["artifacts"]
    require(receipt["source"]["commit"] == component["commit"], f"wrong {name} source commit")
    require(artifact["sha256"] == component["sha256"], f"wrong {name} receipt artifact")
    require(artifact["fields"]["version"] == component["version"], f"wrong {name} receipt version")
    require(
        f"{component['repository']} {component['commit']}" in git_manifest,
        f"{name} commit missing from Git manifest",
    )

run("unsquashfs", "-processors", "8", "-no-progress", "-d", envelope, base)
old_rootfs = envelope / "rootfs.squashfs"
require(sha256(old_rootfs) == BASE_ROOTFS_SHA256, "unexpected RC4 inner rootfs")
run("unsquashfs", "-processors", "10", "-no-progress", "-d", root, old_rootfs)

tools = [root / "usr/bin/dpkg", root / "usr/bin/dpkg-query"]
original_modes = {path: stat.S_IMODE(path.stat().st_mode) for path in tools}
staging = root / "tmp/p0-overlay-20261130"
staging.mkdir()
try:
    for path, mode in original_modes.items():
        path.chmod(mode | 0o111)
    staged = []
    for component in COMPONENTS.values():
        source = inputs / component["filename"]
        target = staging / source.name
        shutil.copyfile(source, target)
        staged.append("/tmp/p0-overlay-20261130/" + source.name)
    environment = {
        **os.environ,
        "PATH": "/usr/sbin:/usr/bin:/sbin:/bin",
        "LANG": "C",
        "LC_ALL": "C",
        "DEBIAN_FRONTEND": "noninteractive",
        "SYSTEMD_OFFLINE": "1",
        "SOURCE_DATE_EPOCH": str(SOURCE_DATE_EPOCH),
    }
    run("chroot", root, "/usr/bin/dpkg", "--force-confnew", "--install", *staged, env=environment)
    run("chroot", root, "/usr/bin/dpkg", "--audit", env=environment)
finally:
    for path, mode in original_modes.items():
        path.chmod(mode)
    if staging.exists():
        shutil.rmtree(staging)

for name, component in COMPONENTS.items():
    installed = output_of(
        "chroot", root, "/usr/bin/dpkg-query", "-W", "-f=${db:Status-Abbrev} ${Version}", name
    )
    require(installed == f"ii  {component['version']}", f"wrong installed {name}: {installed}")

metadata_dir = root / "usr/share/harboros"
release_lock_path = metadata_dir / "release-manifest.json"
release_lock = read_json(release_lock_path)
require(release_lock["system_version"] == SYSTEM_VERSION, "base release identity mismatch")
base_lock_sha256 = hashlib.sha256(
    json.dumps(release_lock, sort_keys=True, separators=(",", ":")).encode()
).hexdigest()
release_lock["status"] = "internal_p0_candidate"
release_lock["source_date_epoch"] = SOURCE_DATE_EPOCH
for name, key in (("middlewared", "middleware"), ("truenas-webui", "webui")):
    component = COMPONENTS[name]
    release_lock["components"][key].update(
        repository=component["repository"], commit=component["commit"], ref="p0-candidate"
    )
    native = release_lock["native_debian_inputs"][name]
    native.update(
        source_commit=component["commit"],
        version=component["version"],
        sha256=component["sha256"],
        method="GitHub Actions component package with build receipt and immutable Git manifest",
    )
    native.pop("dist_sha256", None)
release_lock["acceptance"] = {
    "new_install": "pending",
    "native_upgrade": "pending",
    "boot_environment_rollback": "pending",
    "reboot": "pending",
}
release_lock["scope"].update(
    kind="internal-p0-overlay-upgrade",
    external_publication=False,
    ota_index_update=False,
    base_candidate_update_sha256=BASE_UPDATE_SHA256,
)
release_lock["overlay"] = {
    "schema_version": 1,
    "builder_commit": BUILDER_COMMIT,
    "git_manifest_sha256": GITMANIFEST_SHA256,
    "base_release_lock_sha256": base_lock_sha256,
    "excluded_features": ["TrueNAS Connect"],
}
write_json(release_lock_path, release_lock)
release_lock_sha256 = hashlib.sha256(
    json.dumps(release_lock, sort_keys=True, separators=(",", ":")).encode()
).hexdigest()

receipt_path = metadata_dir / "build-receipt.json"
receipt = read_json(receipt_path)
base_receipt_sha256 = sha256(receipt_path)
payloads = {}
component_receipts = {}
for name, component in COMPONENTS.items():
    payload = package_payload(inputs / component["filename"])
    require(payload["fields"]["package"] == name, f"wrong package identity for {name}")
    require(payload["fields"]["version"] == component["version"], f"wrong package version for {name}")
    payloads[name] = payload
    component_receipts[name] = read_json(inputs / component["receipt"])
receipt.update(
    build_kind="internal-p0-overlay-upgrade-candidate",
    source_date_epoch=SOURCE_DATE_EPOCH,
    release_lock_sha256=release_lock_sha256,
    base_release_lock_sha256=base_lock_sha256,
    overlay_parent_update_sha256=BASE_UPDATE_SHA256,
    overlay_parent_rootfs_sha256=BASE_ROOTFS_SHA256,
    overlay_parent_receipt_sha256=base_receipt_sha256,
    overlay_package_version_changes=sorted(COMPONENTS),
    component_git_manifest_sha256=GITMANIFEST_SHA256,
)
receipt["incremental_package_verification"].update(payloads)
receipt["source_builds"]["middlewared"] = component_receipts["middlewared"]
receipt["source_builds"]["truenas-webui"] = component_receipts["truenas-webui"]
write_json(receipt_path, receipt)
(metadata_dir / "build-receipt.json.sha256").write_text(sha256(receipt_path) + "\n")

mtree.MTREE_UPDATE_FILE = str(work / "rootfs.mtree")
generated_mtree = Path(mtree.generate_mtree(str(root), SYSTEM_VERSION))
shutil.copyfile(generated_mtree, root / "conf/rootfs.mtree")

run(
    "nice", "-n", "8", "mksquashfs", root, new_rootfs,
    "-comp", "xz", "-processors", "12", "-mem", "2048M", "-noappend", "-no-progress",
    env={**os.environ, "SOURCE_DATE_EPOCH": str(SOURCE_DATE_EPOCH)},
)

old_rootfs.unlink()
os.link(new_rootfs, old_rootfs)
shutil.copyfile(receipt_path, envelope / "build-receipt.json")
shutil.copyfile(metadata_dir / "build-receipt.json.sha256", envelope / "build-receipt.json.sha256")

assembly_path = envelope / "assembly-receipt.json"
assembly = read_json(assembly_path)
assembly.update(
    native_receipt_sha256=sha256(receipt_path),
    packaging_mode="offline-p0-overlay-package-assembly",
    intended_channel="internal-manual-candidate",
    acceptance_at_build="pending",
    base_candidate_update_sha256=BASE_UPDATE_SHA256,
    overlay_packages={name: component["sha256"] for name, component in COMPONENTS.items()},
    overlay_builder_commit=BUILDER_COMMIT,
)
write_json(assembly_path, assembly)
(envelope / "assembly-receipt.json.sha256").write_text(sha256(assembly_path) + "\n")

manifest_path = envelope / "manifest.json"
manifest = read_json(manifest_path)
require(manifest["version"] == SYSTEM_VERSION, "outer version mismatch")
manifest["date"] = datetime.fromtimestamp(SOURCE_DATE_EPOCH, timezone.utc).isoformat()
manifest["size"] = int(
    int(output_of("du", "--block-size", "1", "-d", "0", "-x", root).split()[0]) * 1.1
)
for name in (
    "rootfs.squashfs",
    "build-receipt.json",
    "build-receipt.json.sha256",
    "assembly-receipt.json",
    "assembly-receipt.json.sha256",
):
    manifest["checksums"][name] = sha1(envelope / name)
write_json(manifest_path, manifest)

run(
    "mksquashfs", envelope, output,
    "-all-root", "-noD", "-processors", "6", "-mem", "1024M", "-no-progress", "-noappend",
    env={**os.environ, "SOURCE_DATE_EPOCH": str(SOURCE_DATE_EPOCH)},
)

readback = work / "readback"
run("unsquashfs", "-processors", "6", "-no-progress", "-d", readback, output)
readback_manifest = read_json(readback / "manifest.json")
require(readback_manifest == manifest, "outer manifest readback mismatch")
for name, expected in manifest["checksums"].items():
    require(sha1(readback / name) == expected, f"outer member checksum mismatch: {name}")
require(sha256(readback / "rootfs.squashfs") == sha256(new_rootfs), "rootfs readback mismatch")
for name, component in COMPONENTS.items():
    installed = output_of(
        "unsquashfs", "-cat", "-processors", "4", readback / "rootfs.squashfs",
        "var/lib/dpkg/status",
    )
    require(f"Package: {name}\n" in installed, f"readback package missing: {name}")
    require(f"Version: {component['version']}\n" in installed, f"readback package version missing: {name}")

evidence = {
    "schema_version": 1,
    "artifact": output.name,
    "artifact_sha256": sha256(output),
    "artifact_size_bytes": output.stat().st_size,
    "system_version": SYSTEM_VERSION,
    "rootfs_sha256": sha256(new_rootfs),
    "rootfs_size_bytes": new_rootfs.stat().st_size,
    "base_update_sha256": BASE_UPDATE_SHA256,
    "release_lock_sha256": release_lock_sha256,
    "build_receipt_sha256": sha256(receipt_path),
    "components": {
        name: {
            "version": component["version"],
            "sha256": component["sha256"],
            "source_commit": component["commit"],
            "verified_payload_files": payloads[name]["checked_files"],
        }
        for name, component in COMPONENTS.items()
    },
    "acceptance": {
        "upgrade": "pending",
        "reboot": "pending",
        "rollback": "pending",
    },
}
write_json(work / "artifact-readback.json", evidence)
(work / (output.name + ".sha256")).write_text(evidence["artifact_sha256"] + "  " + output.name + "\n")
print(json.dumps(evidence, sort_keys=True, indent=2), flush=True)
