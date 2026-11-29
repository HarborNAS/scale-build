"""Prepare the exact GitHub prerelease images approved for a download mirror."""
import argparse
import hashlib
import json
from pathlib import Path
import re

from nexus_manual_release import filenames, join


def prepare(tag, qualification_sha256, parts, output):
    match = re.fullmatch(r"nexus-(26\.04\.0-[0-9]{8}-[0-9]{6})-rc[0-9]+(?:\.[0-9]+)?", tag)
    if not match:
        raise ValueError("Expected the tag of a Nexus 26.04 prerelease")
    version = match.group(1)
    names = filenames(version)
    evidence_bytes = (parts / "Nexus-qualification.json").read_bytes()
    if hashlib.sha256(evidence_bytes).hexdigest() != qualification_sha256:
        raise ValueError("Qualification receipt differs from the approved SHA-256")
    receipt = json.loads(evidence_bytes)
    manifest = json.loads((parts / "HarborOS-parts.json").read_bytes())
    if (receipt.get("system_version") != version or manifest.get("system_version") != version
            or receipt.get("product") != "HarborOS Nexus" or receipt.get("architecture") != "amd64"
            or receipt.get("channel") != "manual-public-prerelease"):
        raise ValueError("Release identity does not match the approved Nexus amd64 prerelease")
    checks = receipt["appliance_acceptance"]
    if any(checks.get(gate) != "passed" for gate in
           ("new_install", "native_upgrade", "boot_environment_rollback", "reboot")):
        raise ValueError("Appliance qualification is incomplete")
    for kind, name in names.items():
        image = manifest["artifacts"][kind]
        approved = receipt["artifacts"][kind]
        if (image["name"] != name or image["bytes"] != approved["bytes"]
                or image["sha256"] != approved["sha256"]):
            raise ValueError(f"Parts manifest differs from the qualified {kind}")

    # The repository's joiner verifies every part and the full image.
    join(parts, output, "both")
    for kind, name in names.items():
        digest = receipt["artifacts"][kind]["sha256"]
        (output / (name + ".sha256")).write_text(digest + "\n", encoding="ascii")
    return version


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tag")
    parser.add_argument("qualification_sha256")
    parser.add_argument("parts", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    prepare(args.tag, args.qualification_sha256, args.parts, args.output)
