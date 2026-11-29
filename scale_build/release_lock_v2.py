"""Validation helpers for the complete HarborNAS release input closure."""
from __future__ import annotations

import re
from urllib.parse import urlparse

from .exceptions import CallError


SHA = re.compile(r"[0-9a-f]{40}")
DIGEST = re.compile(r"[0-9a-f]{64}")
FINGERPRINT = re.compile(r"[0-9A-Fa-f]{40,64}")
LICENSE_CLASSES = frozenset(("open_source", "mixed_review_required", "enterprise_restricted"))
PATCH_DISPOSITIONS = frozenset(("included", "backported", "not_applicable", "pending"))
REQUIRED_SOURCES = frozenset((
    "kernel", "openzfs", "truenas_samba", "scst", "zettarepl", "rclone", "truenas", "truenas_webui",
))
REQUIRED_EXCLUSIONS = frozenset((
    "ha", "native_s3", "truenas_connect", "webshare_truesearch", "enterprise_tiering",
))


def _credential_free_https(value: object, field: str) -> str:
    parsed = urlparse(str(value or ""))
    if (parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password
            or parsed.query or parsed.fragment):
        raise CallError(f"{field} requires a credential-free HTTPS URL")
    return str(value)


def validate_v2_closure(lock: dict) -> None:
    """Validate inputs added by release-lock schema v2.

    A pending GA baseline is a valid *candidate* lock so pre-GA rehearsals can
    run.  ``assert_publishable`` is responsible for refusing to promote it.
    """
    baseline = lock.get("upstream_baseline")
    if not isinstance(baseline, dict) or baseline.get("release") != "27.0":
        raise CallError("Release-lock v2 requires upstream_baseline release 27.0")
    if baseline.get("status") not in ("pending_ga", "locked"):
        raise CallError("27.0 upstream baseline status must be pending_ga or locked")
    _credential_free_https(baseline.get("repository"), "upstream baseline")
    commit = baseline.get("commit")
    if baseline["status"] == "locked" and not SHA.fullmatch(str(commit or "")):
        raise CallError("Locked 27.0 upstream baseline requires the exact release commit")
    if baseline["status"] == "pending_ga" and commit not in (None, ""):
        raise CallError("A pending 27.0 GA baseline must not guess a release commit")

    sources = lock.get("sources")
    if not isinstance(sources, dict) or not REQUIRED_SOURCES.issubset(sources):
        missing = sorted(REQUIRED_SOURCES - set(sources or {}))
        raise CallError("Release-lock v2 is missing required sources: " + ", ".join(missing))
    for name, source in sources.items():
        if not isinstance(source, dict):
            raise CallError(f"Invalid locked source: {name}")
        _credential_free_https(source.get("repository"), f"source {name}")
        if not SHA.fullmatch(str(source.get("commit", ""))):
            raise CallError(f"Source {name} requires a full immutable commit")
        if not DIGEST.fullmatch(str(source.get("tree_sha256", ""))):
            raise CallError(f"Source {name} requires a SHA256 source-tree digest")
        if not str(source.get("ref", "")).strip():
            raise CallError(f"Source {name} requires an informational source ref")
        classification = source.get("license_classification")
        if classification not in LICENSE_CLASSES:
            raise CallError(f"Source {name} requires a recognized license classification")
        if not source.get("license_expression") or not source.get("license_files"):
            raise CallError(f"Source {name} requires license expression and reviewed license files")
        searchable = " ".join((name, str(source.get("repository")), str(source.get("ref")))).lower()
        if "truenas-connect" in searchable or "truenas_connect" in searchable:
            raise CallError("TrueNAS Connect source is outside the HarborNAS release scope")

    apt = lock.get("apt_snapshot")
    repositories = apt.get("repositories") if isinstance(apt, dict) else None
    if not isinstance(repositories, list) or not repositories:
        raise CallError("Release-lock v2 requires at least one Debian APT snapshot")
    for repository in repositories:
        if not isinstance(repository, dict) or not str(repository.get("snapshot_id", "")).strip():
            raise CallError("APT snapshot requires an immutable snapshot_id")
        _credential_free_https(repository.get("base_url"), "APT snapshot")
        if not str(repository.get("suite", "")).strip():
            raise CallError("APT snapshot requires a suite")
        for field in ("inrelease_sha256", "packages_sha256"):
            if not DIGEST.fullmatch(str(repository.get(field, ""))):
                raise CallError(f"APT snapshot requires {field}")
        if not FINGERPRINT.fullmatch(str(repository.get("signing_fingerprint", ""))):
            raise CallError("APT snapshot requires the reviewed signing fingerprint")
        if not str(repository.get("packages_path", "")).strip() or ".." in repository["packages_path"]:
            raise CallError("APT snapshot requires the exact safe Packages index path")
    apt_manifest = apt.get("manifest")
    if not isinstance(apt_manifest, dict):
        raise CallError("APT snapshot requires the exact builder repository configuration")
    base_url = _credential_free_https(apt_manifest.get("base-url"), "APT snapshot manifest")
    internal_url = _credential_free_https(apt_manifest.get("base-url-internal"), "APT snapshot manifest")
    if base_url != internal_url or any(term in base_url.lower() for term in ("nightly", "latest")):
        raise CallError("Formal APT builds require one immutable snapshot URL for public and internal lanes")
    if not str(apt_manifest.get("url", "")).strip() or not str(apt_manifest.get("distribution", "")).strip():
        raise CallError("APT snapshot manifest requires repository path and distribution")
    if not str(apt_manifest.get("components", "")).strip() or not isinstance(
            apt_manifest.get("additional"), list):
        raise CallError("APT snapshot manifest requires components and additional repository closure")

    container = lock.get("build_container")
    if not isinstance(container, dict) or not re.fullmatch(
            r"sha256:[0-9a-f]{64}", str(container.get("digest", ""))):
        raise CallError("Release-lock v2 requires an immutable build container digest")
    webui_dependencies = lock.get("webui_dependencies")
    if not isinstance(webui_dependencies, dict) or not DIGEST.fullmatch(
            str(webui_dependencies.get("yarn_lock_sha256", ""))):
        raise CallError("Release-lock v2 requires the exact Yarn lock SHA256")

    patches = lock.get("patch_provenance")
    if not isinstance(patches, list):
        raise CallError("Release-lock v2 requires patch_provenance")
    for index, patch in enumerate(patches):
        if not isinstance(patch, dict) or not str(patch.get("component", "")).strip():
            raise CallError(f"Invalid patch provenance row {index}")
        if not SHA.fullmatch(str(patch.get("upstream_commit", ""))):
            raise CallError(f"Patch row {index} requires the upstream commit")
        if patch.get("disposition") not in PATCH_DISPOSITIONS:
            raise CallError(f"Patch row {index} requires a recognized disposition")
        harbor_commit = patch.get("harbor_commit")
        if patch["disposition"] == "backported" and not SHA.fullmatch(str(harbor_commit or "")):
            raise CallError(f"Backported patch row {index} requires the Harbor commit")
        if harbor_commit not in (None, "") and not SHA.fullmatch(str(harbor_commit)):
            raise CallError(f"Patch row {index} has an invalid Harbor commit")
        if patch.get("license_classification") not in LICENSE_CLASSES or not str(
                patch.get("rationale", "")).strip():
            raise CallError(f"Patch row {index} requires license classification and rationale")

    security = lock.get("security_baseline")
    decisions = security.get("decisions") if isinstance(security, dict) else None
    required_components = {"kernel", "openzfs", "truenas_samba", "nvme_tcp"}
    if (not isinstance(security, dict) or security.get("source_release") != "25.10.8"
            or not isinstance(decisions, list)):
        raise CallError("Release-lock v2 requires the TrueNAS 25.10.8 minimum security baseline")
    if {row.get("component") for row in decisions if isinstance(row, dict)} != required_components:
        raise CallError("Security baseline must cover kernel, OpenZFS, Samba, and NVMe/TCP")
    for row in decisions:
        if row.get("status") not in ("included", "backported", "not_applicable", "pending_ancestor_check"):
            raise CallError(f"Invalid security baseline status for {row.get('component')}")
        commits = row.get("upstream_commits")
        if not isinstance(commits, list) or any(not SHA.fullmatch(str(commit)) for commit in commits):
            raise CallError(f"Invalid security baseline commits for {row.get('component')}")
        if row["status"] in ("included", "backported") and not commits:
            raise CallError(f"Resolved security baseline requires upstream commits for {row.get('component')}")

    excluded = lock.get("excluded_capabilities")
    if not isinstance(excluded, list) or not REQUIRED_EXCLUSIONS.issubset(excluded):
        raise CallError("Release-lock v2 must explicitly exclude TrueNAS Connect, HA, native S3, "
                        "WebShare/TrueSearch, and enterprise tiering")

    compatibility = lock.get("compatibility_matrix")
    required = ("middleware_api", "webui_api", "database_migration", "boot_environment_rollback")
    if not isinstance(compatibility, dict) or any(not isinstance(compatibility.get(key), dict) for key in required):
        raise CallError("Release-lock v2 requires the API/ABI and migration compatibility matrix")


def v2_source_pin(lock: dict, source_name: str) -> dict | None:
    if lock.get("schema_version") != 2:
        return None
    return lock.get("sources", {}).get(source_name)


def assert_v2_publishable(lock: dict) -> None:
    if lock.get("schema_version") != 2:
        raise CallError("Legacy release manifests are read-only and cannot publish a stable release")
    baseline = lock["upstream_baseline"]
    if baseline.get("status") != "locked" or not SHA.fullmatch(str(baseline.get("commit", ""))):
        raise CallError("TrueNAS 27.0 GA baseline is not locked; stable ISO and OTA publication remain blocked")
    restricted = [name for name, source in lock["sources"].items()
                  if source.get("license_classification") == "enterprise_restricted"]
    pending = [row["upstream_commit"] for row in lock["patch_provenance"]
               if row.get("disposition") == "pending"]
    pending_security = [row["component"] for row in lock["security_baseline"]["decisions"]
                        if row.get("status") == "pending_ancestor_check"]
    unverified = [name for name, row in lock["compatibility_matrix"].items()
                  if not isinstance(row, dict) or row.get("status") != "verified"]
    if restricted or pending or pending_security or unverified:
        raise CallError(f"Release closure is incomplete: restricted_sources={restricted}; "
                        f"pending_patches={pending}; pending_security={pending_security}; "
                        f"unverified_compatibility={unverified}")
