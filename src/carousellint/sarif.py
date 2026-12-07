"""Serialize carousel findings as a portable SARIF 2.1.0 report."""

import os
from collections.abc import Sequence
from pathlib import Path
from urllib.parse import quote_from_bytes

from .checker import Finding

SCHEMA_URL = "https://docs.oasis-open.org/sarif/sarif/v2.1.0/os/schemas/sarif-schema-2.1.0.json"
MANIFEST_BASE = "MANIFESTROOT"
SOURCE_BASE = "%SRCROOT%"


def _report_base(manifest_path: Path, root: Path | None) -> tuple[Path, str, str]:
    if root is not None:
        try:
            manifest_directory = Path(os.path.relpath(manifest_path.parent, root))
        except ValueError:
            # Windows cannot express paths between drives relative to one another.
            pass
        else:
            return manifest_directory, SOURCE_BASE, "Source directory selected for this report."
    return Path(), MANIFEST_BASE, "Directory containing the carousel manifest."


def _artifact_location(path: Path, base_id: str) -> dict[str, str | int]:
    uri = quote_from_bytes(os.fsencode(path.as_posix()), safe="/")
    return {"uri": uri, "uriBaseId": base_id}


def make_sarif(
    findings: Sequence[Finding],
    manifest_path: Path,
    image_paths: Sequence[str],
    *,
    root: Path | None = None,
    tool_version: str | None = None,
    assets: Sequence[dict[str, str | int | None]] = (),
) -> dict[str, object]:
    """Report validated paths relative to the chosen root or manifest directory."""
    directory, base_id, base_description = _report_base(manifest_path, root)
    codes = sorted({finding.code for finding in findings})
    indices = {code: index for index, code in enumerate(codes)}
    rules = [
        {"id": code, "shortDescription": {"text": code.replace("_", " ").capitalize()}}
        for code in codes
    ]
    driver: dict[str, object] = {"name": "carousellint", "rules": rules}
    if tool_version is not None:
        driver["version"] = tool_version

    artifacts: list[dict[str, object]] = []
    artifact_indices = {}
    for asset in assets:
        artifact_indices[asset["slide"]] = len(artifacts)
        artifact: dict[str, object] = {
            "location": _artifact_location(directory / str(asset["path"]), base_id),
            "properties": {
                key: asset[key] for key in ("slide", "format", "width", "height")
                if asset[key] is not None
            },
        }
        if asset["size_bytes"] is not None:
            artifact["length"] = asset["size_bytes"]
        artifacts.append(artifact)

    results = []
    for finding in findings:
        path = Path(manifest_path.name)
        properties: dict[str, str | int] = {}
        if finding.target is not None:
            properties["target"] = finding.target
        if finding.slide is not None:
            properties["slide"] = finding.slide
            path = Path(image_paths[finding.slide - 1])
        location = _artifact_location(directory / path, base_id)
        if finding.slide in artifact_indices:
            location["index"] = artifact_indices[finding.slide]
        result: dict[str, object] = {
            "ruleId": finding.code,
            "ruleIndex": indices[finding.code],
            "level": finding.severity,
            "message": {"text": finding.message},
            "locations": [{"physicalLocation": {"artifactLocation": location}}],
        }
        if properties:
            result["properties"] = properties
        results.append(result)

    run: dict[str, object] = {
        "tool": {"driver": driver},
        "originalUriBaseIds": {base_id: {"description": {"text": base_description}}},
        "results": results,
    }
    if artifacts:
        run["artifacts"] = artifacts
    return {
        "$schema": SCHEMA_URL,
        "version": "2.1.0",
        "runs": [run],
    }
