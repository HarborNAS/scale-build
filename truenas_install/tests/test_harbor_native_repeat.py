import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import tempfile
from types import SimpleNamespace
import unittest

from truenas_install.harbor_native import CORE, GATE_ROOT, is_native_source
from truenas_install.harbor_state import (
    ALLOWED_LINKS, CONFIG_PATHS, ENABLEMENT_PATHS, NATIVE_MODE, NATIVE_SOURCE_PATHS, RECEIPT_PATH,
    STATE_PATHS, HarborMigrationError, HarborStateMigration,
)


@unittest.skipUnless(os.name == "posix" and getattr(os, "geteuid", lambda: -1)() == 0
                     and shutil.which("rsync"), "Linux root with rsync required")
class NativeRepeatTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.old, self.new = [Path(tmp.name) / n for n in ("old", "new")]
        self.old_ds, self.new_ds = "boot-pool/ROOT/old", "boot-pool/ROOT/new"
        self.mounts = [SimpleNamespace(mountpoint=str(root / name), fs_type="zfs",
                                       mount_source=ds + ("/" + name if name else ""))
                       for root, ds in ((self.old, self.old_ds), (self.new, self.new_ds))
                       for name in ("", "var/lib", "etc", "mnt", "usr", "data")]
        self.status = "\n\n".join(
            f"Package: {u.removesuffix('.service')}\nStatus: install ok installed\n"
            f"Architecture: amd64\nVersion: 1.1.0+nexus.amd64.20261122.1" for u in CORE)
        self.put(self.old, "var/lib/dpkg/status", self.status)
        for root in (self.old, self.new):
            self.put(root, "etc/passwd", "harborbeacon:x:132:139::/var/lib/harboros-beacon:/sbin/nologin\n")
            for unit, directory, profile in (
                (CORE[0], "etc/systemd/system", "HARBOR_PRODUCT_PROFILE=nexus-amd64"),
                (CORE[1], "usr/lib/systemd/system", "HARBORGATE_RUNTIME_PROFILE=nexus"),
            ):
                name = unit.removesuffix(".service")
                self.put(root, f"{directory}/{unit}", f"[Service]\nEnvironment={profile}\n"
                         f"EnvironmentFile=-/etc/default/{name}\nExecStart=/usr/bin/{name}\n# {root.name}\n")
                parent = root / "etc/systemd/system/multi-user.target.wants"
                parent.mkdir(parents=True, exist_ok=True)
                (parent / unit).symlink_to(f"/{directory}/{unit}")
            (root / "data").mkdir()
            with sqlite3.connect(root / "data/freenas-v1.db") as db:
                db.execute("CREATE TABLE system_advanced (adv_kernel_extra_options TEXT)")
                db.execute("INSERT INTO system_advanced VALUES ('pci=realloc=on')")

    @staticmethod
    def put(root, name, content, mode=0o644):
        p = root / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content)
        p.chmod(mode)
        return p

    def migration(self):
        paths = tuple(p for p in STATE_PATHS + CONFIG_PATHS + NATIVE_SOURCE_PATHS if (self.old / p).exists())
        return HarborStateMigration(self.old, self.old_ds, paths + ENABLEMENT_PATHS, ALLOWED_LINKS,
                                    lambda cmd: subprocess.run(cmd, check=True, capture_output=True),
                                    self.mounts, service_migration=NATIVE_MODE)

    def test_canonical_session_secrets_ai_and_package_units_survive_upgrade(self):
        for name in ("sessions/same", "sessions/removed-from-canonical"):
            self.put(self.old, "data/" + name, "obsolete", 0o600)
        shutil.copytree(self.old / "data/sessions", self.new / "data/sessions")
        for root in (self.old, self.new):
            (root / "data/sessions").chmod(0o700)
        private = {
            GATE_ROOT + "/sessions/same": "newer delivery state",
            "var/lib/harboros-beacon/task-api-conversations.json": "current conversation",
            "etc/harboros/service-auth/gate-to-beacon.send": "direction one",
            "etc/harboros/service-auth/beacon-to-gate.send": "direction two",
            "var/lib/harborlink/secrets/local-api.token": "unchanged private token",
            "etc/default/harboros-beacon": "HARBOR_MODEL_API_CANDLE_EMBEDDING_MODEL_ID=/mnt/Test_Pool2/HarborDemo20261120/models/jina\n",
            "etc/default/harboros-im-gate": "IM_AGENT_DATA_DIR=/var/lib/harboros-im-gate/sessions\nHARBOR_WORKSPACE_ID=studio\n",
        }
        for name, data in private.items():
            self.put(self.old, name, data, 0o600)
        rule = "etc/udev/rules.d/99-harbor-w7900-runtime-pm.rules"
        self.put(self.old, rule, 'ACTION=="add", KERNELS=="0000:03:00.0", ATTR{power/control}="on"\n')
        ai_units = ["harbor-demo-" + name + ".service" for name in ("asr-igpu", "photo-vlm-7b", "qwen38", "tts")]
        for unit in ai_units:
            self.put(self.old, "etc/systemd/system/" + unit, "[Service]\nWorkingDirectory=/mnt/Test_Pool2/HarborDemo20261120\n")
            (self.old / "etc/systemd/system/multi-user.target.wants" / unit).symlink_to("/etc/systemd/system/" + unit)
        m = self.migration()
        m.copy(self.new, self.new_ds, self.mounts)
        m.write_receipt(self.mounts)
        for name in [*private, rule, *("etc/systemd/system/" + unit for unit in ai_units)]:
            self.assertEqual((self.old / name).read_bytes(), (self.new / name).read_bytes(), name)
        self.assertEqual((self.new / "data/sessions/same").read_text(), "obsolete")
        self.assertFalse((self.new / GATE_ROOT / "sessions/removed-from-canonical").exists())
        self.assertIn("# new", (self.new / "etc/systemd/system" / CORE[0]).read_text())
        self.assertIn("# new", (self.new / "usr/lib/systemd/system" / CORE[1]).read_text())
        self.assertFalse((self.new / "mnt/Test_Pool2").exists())
        receipt = json.loads((self.new / RECEIPT_PATH).read_text())
        self.assertTrue(receipt["native_to_native"])
        self.assertEqual(receipt["state_relocations"], {})
        self.assertNotIn("unchanged private token", json.dumps(receipt))

    def test_receipt_refuses_changed_kernel_options(self):
        m = self.migration()
        m.copy(self.new, self.new_ds, self.mounts)
        with sqlite3.connect(self.new / "data/freenas-v1.db") as db:
            db.execute("UPDATE system_advanced SET adv_kernel_extra_options=''")
        with self.assertRaisesRegex(HarborMigrationError, "kernel options changed"):
            m.write_receipt(self.mounts)
        self.assertFalse((self.new / RECEIPT_PATH).exists())

    def test_partial_or_damaged_native_source_never_replays_demo(self):
        self.put(self.old, "var/lib/dpkg/status", self.status.split("\n\n")[0])
        with self.assertRaisesRegex(HarborMigrationError, "Incomplete"):
            is_native_source(self.old)
        self.put(self.old, RECEIPT_PATH, json.dumps({"compatibility_mode": NATIVE_MODE}), 0o600)
        (self.old / "var/lib/dpkg/status").unlink()
        with self.assertRaisesRegex(HarborMigrationError, "previously native"):
            is_native_source(self.old)
        (self.old / RECEIPT_PATH).unlink()
        self.assertFalse(is_native_source(self.old))

    def test_changed_managed_state_root_requires_explicit_migration(self):
        self.put(self.old, "etc/default/harboros-im-gate", "IM_AGENT_DATA_DIR=/mnt/other/sessions\n")
        with self.assertRaisesRegex(HarborMigrationError, "state directories"):
            self.migration().copy(self.new, self.new_ds, self.mounts)
