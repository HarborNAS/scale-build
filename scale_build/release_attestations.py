"""Deterministic SPDX and SLSA-shaped evidence for the assembled appliance."""
from __future__ import annotations

from datetime import datetime, timezone
import re


def _spdx_id(name: str, architecture: str) -> str:
    value = re.sub(r"[^A-Za-z0-9.-]", "-", f"{name}-{architecture}")
    return "SPDXRef-Package-" + value


def appliance_sbom(lock: dict, inventory: list[dict], lock_digest: str) -> dict:
    created = datetime.fromtimestamp(lock["source_date_epoch"], timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    packages = []
    relationships = []
    for item in sorted(inventory, key=lambda row: (row["package"], row["architecture"])):
        spdx_id = _spdx_id(item["package"], item["architecture"])
        packages.append({
            "SPDXID": spdx_id,
            "name": item["package"],
            "versionInfo": item["version"],
            "downloadLocation": "NOASSERTION",
            "filesAnalyzed": False,
            "licenseConcluded": "NOASSERTION",
            "licenseDeclared": "NOASSERTION",
            "externalRefs": [{
                "referenceCategory": "PACKAGE-MANAGER",
                "referenceType": "purl",
                "referenceLocator": (
                    f"pkg:deb/harbornas/{item['package']}@{item['version']}?arch={item['architecture']}"
                ),
            }],
        })
        relationships.append({
            "spdxElementId": "SPDXRef-DOCUMENT",
            "relationshipType": "DESCRIBES",
            "relatedSpdxElement": spdx_id,
        })
    return {
        "spdxVersion": "SPDX-2.3",
        "dataLicense": "CC0-1.0",
        "SPDXID": "SPDXRef-DOCUMENT",
        "name": f"HarborNAS-{lock['system_version']}",
        "documentNamespace": f"https://harboros.ai/spdx/{lock_digest}",
        "creationInfo": {"created": created, "creators": ["Organization: HarborNAS"]},
        "packages": packages,
        "relationships": relationships,
    }


def appliance_provenance(lock: dict, receipt_digest: str) -> dict:
    if lock.get("schema_version") == 2:
        source_rows = lock["sources"].items()
    else:
        source_rows = lock["components"].items()
    dependencies = [{
        "uri": row["repository"],
        "digest": {"gitCommit": row["commit"], **(
            {"sha256": row["tree_sha256"]} if row.get("tree_sha256") else {})},
        "name": name,
    } for name, row in sorted(source_rows)]
    if lock.get("schema_version") == 2:
        dependencies.extend({
            "uri": row["base_url"],
            "digest": {"sha256": row["inrelease_sha256"]},
            "name": "apt:" + row["snapshot_id"],
        } for row in lock["apt_snapshot"]["repositories"])
    return {
        "_type": "https://in-toto.io/Statement/v1",
        "subject": [{"name": "build-receipt.json", "digest": {"sha256": receipt_digest}}],
        "predicateType": "https://slsa.dev/provenance/v1",
        "predicate": {
            "buildDefinition": {
                "buildType": "https://harboros.ai/buildtypes/scale-build/v2",
                "externalParameters": {
                    "system_version": lock["system_version"],
                    "architecture": lock["architecture"],
                },
                "resolvedDependencies": dependencies,
            },
            "runDetails": {
                "builder": {"id": "https://github.com/HarborNAS/scale-build"},
                "metadata": {"invocationId": receipt_digest},
            },
        },
    }
