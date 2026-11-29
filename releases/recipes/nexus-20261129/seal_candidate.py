import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import tarfile
from pathlib import Path
from scale_build import build_receipts as br, product_profiles as profile
from scale_build.image import mtree

base = Path("/build")
root = base / "rootfs"
published = base / "rc"
published.mkdir(exist_ok=True)
manifest = Path("/inputs/candidate.json")
lock = json.loads(manifest.read_bytes())
ver = lock["system_version"]
epoch = lock["source_date_epoch"]


def require(v, m):
    if not v:
        raise RuntimeError(m)


def read(p):
    return json.loads(p.read_text())


def dump(p, v):
    p.write_bytes((json.dumps(v, sort_keys=True, indent=2) + "\n").encode())


def sha(p):
    return br.checksum(p)


def digest_buffer(data):
    return hashlib.sha256(data).hexdigest()


def ch(*cmd):
    return subprocess.check_output(["chroot", root, *cmd], text=True, stderr=subprocess.PIPE)


profile.validate_release_lock(lock)
profile.verify_unprovisioned_image(root)
require(
    (root / "etc/version").read_text().strip() == ver and read(root / "data/manifest.json")["version"] == ver,
    "OS identity",
)
require(f'VERSION_ID="{ver}"' in (root / "usr/lib/os-release").read_text(), "OS release")
require(
    ch("/usr/bin/dpkg-query", "-W", "-f=${db:Status-Abbrev}", "middlewared") == "ii ", "incomplete middleware"
)
base_meta = root / "usr/share/harboros"
prior = Path("/previous/assembly/release/build-receipt.json")
require(sha(prior) == "254d8a708b382f9b8f700bff39afbf01c57291fdeec6d0ca39f2c86af41d018a", "base receipt")
baseline = read(prior)
inventory = br.installed_packages(root)
byname = lambda xs: {(i["package"], i["architecture"]): i for i in xs}
before = byname(baseline["rootfs_packages"])
after = byname(inventory)
dependencies = lock["debian_dependencies"]["packages"]
new = {(item["name"], item["architecture"]): item["version"] for item in dependencies}
require(
    after.keys() - before.keys() == new.keys() and not (before.keys() - after.keys()),
    "Unexpected package set",
)
for identity, version in new.items():
    require(after[identity]["version"] == version, "Dependency version mismatch " + identity[0])
changes = {name for (name, arch), v in before.items() if v != after[(name, arch)]}
require(
    changes == {"harboros-beacon", "truenas", "harborlink", "harboros-ffmpeg"},
    "unexpected package differences " + str(changes),
)
packages = {
    p: next(iter(Path("/inputs").glob(p + "_*.deb")))
    for p in ("harboros-beacon", "harboros-im-gate", "harborlink", "harboros-ffmpeg")
}
packages["truenas"] = next((base / "packages").glob("truenas_*.deb"))
packages["truenas-webui"] = next(Path("/previous/assembly/packages").glob("truenas-webui_*.deb"))
packages["middlewared"] = next(iter(Path("/newmw").glob("middlewared_*.deb")))
digest_map = {}
for name, p in packages.items():
    pin = {**lock["native_debian_inputs"], **lock["packages"], **lock["runtime"]["packages"]}[name]
    if name == "harboros-ffmpeg":
        pin = {**pin, "version": pin["deb_version"], "source_commit": pin["materials"]["producer"]["commit"]}
    require(sha(p) == pin["sha256"], "unexpected locked input " + name)
    identity = br.package_fields(p)
    require(
        after[(name, identity["architecture"])]["version"] == identity["version"] == pin["version"],
        "wrong installed version",
    )
    if name in ("harboros-beacon", "harboros-im-gate", "harborlink", "harboros-ffmpeg"):
        profile.verify_debian_component(p, name, pin)
    files = {}
    with subprocess.Popen(["dpkg-deb", "--fsys-tarfile", p], stdout=subprocess.PIPE) as dpkg:
        with tarfile.open(fileobj=dpkg.stdout, mode="r|") as ar:
            for m in ar:
                path = m.name.removeprefix("./")
                if (
                    not m.isfile()
                    or not path.startswith(("usr/", "lib/"))
                    or path.startswith("usr/share/doc/")
                    or name == "truenas"
                ):
                    continue
                want = hashlib.sha256()
                f = ar.extractfile(m)
                while b := f.read(1 << 20):
                    want.update(b)
                target = root / path
                require(
                    target.is_file() and sha(target) == want.hexdigest(), "installed payload mismatch " + path
                )
                files[path] = want.hexdigest()
        require(dpkg.wait() == 0, "dpkg-deb tar extraction failed")
    digest_map[name] = {
        "fields": identity,
        "deb_sha256": pin["sha256"],
        "checked_files": len(files),
        "checked_paths_sha256": digest_buffer(json.dumps(files, sort_keys=True).encode()),
    }
require(
    digest_map["truenas-webui"]["checked_files"] > 900 and digest_map["middlewared"]["checked_files"] > 100,
    "incomplete package payload verification",
)
ref = root / "usr/local/bin/truenas-grub.py"
if not ref.exists():
    matches = list(root.glob("usr/**/truenas-grub.py"))
    require(len(matches) == 1, "cannot locate grub configuration generator")
    ref = matches[0]
require('advanced.get("kernel_extra_options")' in ref.read_text(), "missing device kernel args support")
with sqlite3.connect(f"file:{root / 'data/factory-v1.db'}?mode=ro&immutable=1", uri=True) as db:
    custom = db.execute("SELECT adv_kernel_extra_options FROM system_advanced").fetchall()
    require(all(not value for (value,) in custom), "unexpected globally enabled factory kernel options")
for label in ("harboros-beacon", "harboros-im-gate"):
    contract = read(base_meta / "component-contracts" / (label + ".json"))
    require(contract["source_commit"] == lock["packages"][label]["source_commit"], "contract mismatch")
for family in [".ssh", "secrets"]:
    for directory in [root / "root" / family, root / "var/lib/harborlink" / family]:
        require(
            not directory.is_symlink() and not any(p.is_file() for p in directory.rglob("*")),
            "unexpected preprovisioned file",
        )
for folder in ["root", "var/lib/harboros-beacon", "var/lib/harboros-im-gate", "var/lib/harborlink"]:
    for ext in ["*.gguf", "*.safetensors", "*.pdf", "*.jpeg", "*history"]:
        require(
            not any((root / folder).rglob(ext)), "unexpected private or model payload " + folder + " " + ext
        )
require(not list((root / "etc/ssh").glob("ssh_host_*_key")), "SSH host key present")
for family in ["sharing_cifs_share", "storage_volume", "system_initshutdown", "account_api_key"]:
    with sqlite3.connect(f"file:{root / 'data/freenas-v1.db'}?mode=ro&immutable=1", uri=True) as db:
        if db.execute(
            "SELECT count(*) FROM sqlite_master WHERE type='table' AND name=?", (family,)
        ).fetchone()[0]:
            require(
                db.execute("SELECT count(*) FROM " + family).fetchone()[0] == 0,
                "personal configuration " + family,
            )
source_records = baseline["unchanged_source_builds_from_base"]
native_receipt = {
    "schema_version": 2,
    "build_kind": "manual-prerelease-fresh-install-and-upgrade",
    "system_version": ver,
    "source_date_epoch": epoch,
    "product": "nexus",
    "architecture": "amd64",
    "release_lock_sha256": digest_buffer(json.dumps(lock, sort_keys=True, separators=(",", ":")).encode()),
    "rootfs_packages": inventory,
    "locked_external_packages": {**lock["packages"], **lock["runtime"]["packages"]},
    "base_update_sha256": lock["scope"]["base_update_sha256"],
    "base_receipt_sha256": sha(prior),
    "unchanged_source_builds_from_base": source_records,
    "incremental_package_verification": digest_map,
    "source_builds": {
        "middlewared": read(Path("/newmw/middlewared-source-build.json")),
        "platform_and_external_inputs": lock["native_debian_inputs"],
    },
    "cumulative_reference_update": baseline["base_update_sha256"],
    "installed_package_version_changes_from_parent": sorted(changes),
    "new_debian_packages": dependencies,
    "kernel_rebuilt": False,
    "kernel_version": "6.18.13-production+truenas",
    "kernel_extra_options_factory": custom,
    "kernel_extra_options_generator_sha256": sha(ref),
}
dump(base_meta / "build-receipt.json", native_receipt)
(base_meta / "build-receipt.json.sha256").write_text(sha(base_meta / "build-receipt.json") + "\n")
shutil.copyfile(manifest, base_meta / "release-manifest.json")
for n in ("build-receipt.json", "build-receipt.json.sha256", "release-manifest.json"):
    shutil.copyfile(base_meta / n, published / n)
# The package config step can restore generated configuration that the default image builder prunes.
mtree.MTREE_UPDATE_FILE = str(published / "rootfs.mtree")
shutil.copyfile(mtree.generate_mtree(str(root), ver), root / "conf/rootfs.mtree")
# Align source date with the outer build and retain owners, mode bits, device nodes and extended attributes.
target = published / "rootfs.squashfs"
require(not target.exists(), "candidate inner artifact already exists")
subprocess.run(
    [
        "nice",
        "-n",
        "8",
        "mksquashfs",
        root,
        target,
        "-comp",
        "xz",
        "-processors",
        "12",
        "-mem",
        "2048M",
        "-noappend",
        "-no-progress",
    ],
    env={**os.environ, "SOURCE_DATE_EPOCH": str(epoch)},
    check=True,
)
size = int(
    int(subprocess.check_output(["du", "--block-size", "1", "-d", "0", "-x", root], text=True).split()[0])
    * 1.1
)
inner = {
    "system_version": ver,
    "size_bytes": target.stat().st_size,
    "sha256": sha(target),
    "manifest_size": size,
    "kernel_version": native_receipt["kernel_version"],
    "receipt_sha256": sha(base_meta / "build-receipt.json"),
    "package_payloads": digest_map,
    "upstream_base_update_sha256": lock["scope"]["base_update_sha256"],
}
dump(published / "inner-assembly.json", inner)
print(json.dumps({k: v for k, v in inner.items() if k != "package_payloads"}), flush=True)
