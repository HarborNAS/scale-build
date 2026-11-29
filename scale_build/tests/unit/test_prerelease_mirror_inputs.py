import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


SCRIPTS = Path(__file__).resolve().parents[3] / "scripts"
VERSION = "26.04.0-20261129-045133"
TAG = f"nexus-{VERSION}-rc4.2"


class PrereleaseMirrorInputs(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        self.parts = root / "parts"
        self.output = root / "images"
        receipts = {}
        for kind, suffix in (("iso", "-HarborOS.iso"), ("update", ".update")):
            file = root / f"TrueNAS-SCALE-{VERSION}{suffix}"
            data = f"fixture {kind}".encode()
            digest = hashlib.sha256(data).hexdigest()
            file.write_bytes(data)
            file.with_name(file.name + ".sha256").write_text(digest, encoding="ascii")
            receipts[kind] = {"bytes": len(data), "sha256": digest}
        subprocess.run([sys.executable, SCRIPTS / "nexus_manual_release.py", "split",
                        root, self.parts, VERSION], check=True)
        self.receipt = {
            "product": "HarborOS Nexus", "architecture": "amd64", "channel": "manual-public-prerelease",
            "system_version": VERSION, "artifacts": receipts,
            "appliance_acceptance": dict.fromkeys(
                ("new_install", "native_upgrade", "boot_environment_rollback", "reboot"), "passed"),
        }

    def prepare(self):
        body = json.dumps(self.receipt).encode()
        (self.parts / "Nexus-qualification.json").write_bytes(body)
        return subprocess.run([sys.executable, SCRIPTS / "prepare_nexus_prerelease_mirror.py", TAG,
                               hashlib.sha256(body).hexdigest(), self.parts, self.output],
                              capture_output=True, text=True)

    def test_accepts_two_approved_images_and_emits_publisher_sidecars(self):
        run = self.prepare()
        self.assertEqual(run.returncode, 0, run.stderr)
        sums = sorted(p.read_text().strip() for p in self.output.glob("*.sha256"))
        self.assertEqual(sums, sorted(a["sha256"] for a in self.receipt["artifacts"].values()))

    def test_manifest_digest_mismatch_blocks_both_upload_inputs(self):
        self.receipt["artifacts"]["update"]["sha256"] = "0" * 64
        self.assertNotEqual(self.prepare().returncode, 0)
        self.assertFalse(self.output.exists())

    def test_pending_rollback_blocks_both_upload_inputs(self):
        self.receipt["appliance_acceptance"]["boot_environment_rollback"] = "pending"
        self.assertNotEqual(self.prepare().returncode, 0)
        self.assertFalse(self.output.exists())
