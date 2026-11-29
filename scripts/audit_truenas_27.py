#!/usr/bin/env python3
"""Create a read-only weekly snapshot of TrueNAS 27 refs and Harbor decisions."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import subprocess

import yaml


SHA = re.compile(r"[0-9a-f]{40}")


def remote_commit(repository: str, ref: str) -> str | None:
    result = subprocess.run(
        ["git", "ls-remote", "--heads", "--tags", repository, ref],
        check=False, capture_output=True, text=True, timeout=60,
    )
    if result.returncode:
        raise RuntimeError(f"git ls-remote failed for {repository} {ref}: {result.stderr.strip()}")
    commits = {line.split()[0] for line in result.stdout.splitlines() if line.strip()}
    commits = {commit for commit in commits if SHA.fullmatch(commit)}
    if len(commits) > 1:
        raise RuntimeError(f"ambiguous remote ref {repository} {ref}")
    return next(iter(commits), None)


def audit(config: dict) -> dict:
    baseline = config["upstream_baseline"]
    repositories = {}
    for name, row in config["repositories"].items():
        repositories[name] = {
            "repository": row["upstream"], "ref": row["ref"],
            "observed_commit": remote_commit(row["upstream"], row["ref"]),
        }
    decisions = []
    for row in config["patches"]:
        decisions.append({
            "component": row["component"], "upstream_commit": row["upstream_commit"],
            "topic": row["topic"], "severity": row["severity"],
            "disposition": row["disposition"], "harbor_commit": row.get("harbor_commit"),
            "license_classification": row["license_classification"],
        })
    security = config["security_baseline"]
    security_decisions = [{
        "component": row["component"],
        "fixed_in": row["fixed_in"],
        "target_line": row["target_line"],
        "identifiers": row["identifiers"],
        "status": row["status"],
        "upstream_commits": row["upstream_commits"],
        "harbor_commits": row["harbor_commits"],
    } for row in security["decisions"]]
    return {
        "schema_version": 1,
        "generated_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
        "upstream_baseline": {
            **baseline,
            "observed_commit": repositories["middleware"]["observed_commit"],
        },
        "scope": config["scope"],
        "repositories": repositories,
        "patch_decisions": decisions,
        "security_baseline": {
            "source_release": security["source_release"],
            "decisions": security_decisions,
        },
        "summary": {
            "pending_ga": baseline["status"] == "pending_ga",
            "pending_backports": sum(row["disposition"] != "backported" for row in decisions),
            "pending_security_ancestor_checks": sum(
                row["status"] == "pending_ancestor_check" for row in security_decisions
            ),
            "publication_blocked": baseline["publication_blocked"],
        },
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", type=Path, default=Path("conf/truenas-27-follow.yaml"))
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    config = yaml.safe_load(args.config.read_text(encoding="utf-8"))
    report = audit(config)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
