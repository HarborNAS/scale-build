import os
import shutil
import subprocess
import stat
import hashlib
from pathlib import Path

root = Path("/build/rootfs")


def check(cond, msg):
    if not cond:
        raise RuntimeError(msg)


def cmd(*args, **kwargs):
    subprocess.run(args, check=True, **kwargs)


def sha(p):
    with p.open("rb") as f:
        h = hashlib.sha256()
        while b := f.read(8 << 20):
            h.update(b)
    return h.hexdigest()


def run(entries):
    tools = [root / "usr/bin/dpkg", root / "usr/bin/dpkg-query"]
    original = {p: stat.S_IMODE(p.stat().st_mode) for p in tools}
    tmp = root / "tmp/nexus-rc1-package-input"
    check(not tmp.exists(), "existing packet staging")
    tmp.mkdir()
    env = dict(
        os.environ,
        PATH="/usr/sbin:/usr/bin:/sbin:/bin",
        LANG="C",
        LC_ALL="C",
        DEBIAN_FRONTEND="noninteractive",
        SYSTEMD_OFFLINE="1",
        SOURCE_DATE_EPOCH="1795927893",
    )
    try:
        for p, mode in original.items():
            p.chmod(mode | 0o111)
        files = []
        for f, expected in entries:
            check(sha(f) == expected, "unexpected input " + f.name)
            shutil.copyfile(f, tmp / f.name)
            files.append("/tmp/" + tmp.name + "/" + f.name)
        cmd("chroot", str(root), "/usr/bin/dpkg", "--force-confnew", "--install", *files, env=env)
        cmd("chroot", str(root), "/usr/bin/dpkg", "--audit", env=env)
    finally:
        for p, mode in original.items():
            p.chmod(mode)
        for f in tmp.iterdir():
            f.unlink()
        tmp.rmdir()
