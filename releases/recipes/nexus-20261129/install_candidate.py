from pathlib import Path
import hashlib
import json
import os
import subprocess
from datetime import datetime, timezone
from shutil import copyfile
from tarfile import open as taropen
from io import BytesIO
from install_debs import run, root
from scale_build.product_profiles import verify_debian_component, validate_release_lock

prev = Path("/previous")
stage = Path("/build")
out = stage / "packages"
out.mkdir(exist_ok=True)
prior_deb = prev / "assembly/packages/truenas_20261126122046~truenas+1_all.deb"
assert (
    hashlib.sha256(prior_deb.read_bytes()).hexdigest()
    == "ee717a7b6e5710a02ba45ba40a472f72ac7c7acd4d461a9ee9fc3a506c58fca9"
)
pkg = stage / "meta-package"
assert not pkg.exists()
subprocess.run(["dpkg-deb", "-R", prior_deb, pkg], check=True)
oldver = "26.04.0-20261126-122046"
newver = "26.04.0-20261129-045133"
epoch = int(datetime.strptime("20261129-045133", "%Y%m%d-%H%M%S").replace(tzinfo=timezone.utc).timestamp())


def rep(path, old, new, count):
    p = pkg / path
    s = p.read_bytes()
    assert s.count(old.encode()) == count, str(p)
    p.write_bytes(s.replace(old.encode(), new.encode()))


rep("etc/version", oldver, newver, 1)
rep("usr/lib/os-release.truenas", oldver, newver, 2)
newdebver = "20261129045133~truenas+1"
rep("DEBIAN/control", "Version: 20261126122046~truenas+1\n", "Version: " + newdebver + "\n", 1)
p = pkg / "data/manifest.json"
m = json.loads(p.read_bytes())
assert m["version"] == oldver
p.write_text(json.dumps(dict(m, version=newver, buildtime=epoch)))
md = pkg / "DEBIAN/md5sums"
if md.exists():
    md.write_text(
        "".join(
            hashlib.md5(f.read_bytes()).hexdigest() + "  " + f.relative_to(pkg).as_posix() + "\n"
            for f in sorted(pkg.rglob("*"))
            if f.is_file() and not f.is_symlink() and pkg / "DEBIAN" not in f.parents
        )
    )
np = out / f"truenas_{newdebver}_all.deb"
subprocess.run(
    ["dpkg-deb", "-Zxz", "-z4", "--threads-max=6", "--root-owner-group", "--build", pkg, np],
    check=True,
    env={**os.environ, "SOURCE_DATE_EPOCH": str(epoch)},
)


def sha(q):
    return hashlib.sha256(q.read_bytes()).hexdigest()


meta_sha = sha(np)
(stage / "meta.sha256").write_text(meta_sha + "\n")
with taropen(fileobj=BytesIO(subprocess.check_output(["dpkg-deb", "--fsys-tarfile", np]))) as archive:
    for name in ("etc/issue.truenas", "etc/issue.net.truenas"):
        dst = root / name
        assert not dst.exists()
        dst.write_bytes(archive.extractfile("./" + name).read())
syslog = root / "etc/syslog-ng/syslog-ng.conf"
assert not syslog.exists()
copyfile(root / "conf/base/etc/syslog-ng/syslog-ng.conf", syslog)

lock = json.loads(Path("/inputs/candidate.json").read_bytes())
validate_release_lock(lock)
assert meta_sha == lock["native_debian_inputs"]["truenas"]["sha256"]
deps = lock["debian_dependencies"]["packages"]
entries = [(Path("/inputs/deps") / item["filename"], item["sha256"]) for item in deps]
entries.append((np, meta_sha))
for name in ["harboros-ffmpeg", "harborlink", "harboros-beacon"]:
    (artifact,) = Path("/inputs").glob(name + "_*.deb")
    pin = {**lock["packages"], **lock["runtime"]["packages"]}[name]
    if name == "harboros-ffmpeg":
        pin = {**pin, "version": pin["deb_version"], "source_commit": pin["materials"]["producer"]["commit"]}
    verify_debian_component(artifact, name, pin)
    entries.append((artifact, pin["sha256"]))
run(entries)
assert (root / "etc/version").read_text().strip() == newver
print("PLATFORM_READY", meta_sha, flush=True)
