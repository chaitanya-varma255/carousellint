import argparse
import json
import sys
from pathlib import Path
from typing import Sequence

from . import __version__
from .checker import Asset, Finding, InvalidManifest, Report, inspect_carousel, read_manifest
from .sarif import make_sarif


def _print_text(line: str) -> None:
    encoding = getattr(sys.stdout, "encoding", None)
    if encoding:
        line = line.encode(encoding, "backslashreplace").decode(encoding)
    print(line)


def _print_asset(asset: Asset) -> None:
    fields = [f"Slide {asset.slide} {asset.path!r}"]
    if asset.photo is not None:
        photo = asset.photo
        fields.append(f"{photo.format} {photo.width} x {photo.height} px")
    else:
        fields.append("Image details unavailable")
    if asset.size_bytes is not None:
        fields.append(f"{asset.size_bytes} bytes")
    _print_text(" | ".join(fields))


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="carousellint", description="Check a local photo carousel.")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    subparsers = parser.add_subparsers(dest="command", required=True)
    check = subparsers.add_parser("check", help="validate a JSON manifest and its images")
    check.add_argument("manifest", type=Path, metavar="MANIFEST")
    check.add_argument("--format", choices=("text", "json", "sarif"), default="text", help="output format")
    check.add_argument("--details", action="store_true", help="include per-slide asset measurements")
    check.add_argument("--fail-on-warning", action="store_true", help="exit 1 when warnings are present")
    check.add_argument("--sarif-root", type=Path, metavar="DIR",
                       help="report SARIF paths relative to DIR instead of the manifest directory")
    args = parser.parse_args(argv)

    if args.sarif_root is not None:
        if args.format != "sarif":
            check.error("--sarif-root requires --format sarif")
        if not args.sarif_root.is_dir():
            check.error("--sarif-root must be an existing directory")

    try:
        manifest = read_manifest(args.manifest)
    except InvalidManifest as exc:
        report = Report([Finding("error", "invalid_manifest", None, str(exc))], [])
        image_paths = ()
        status = 2
    else:
        report = inspect_carousel(manifest)
        image_paths = manifest.images
        has_errors = any(finding.severity == "error" for finding in report.findings)
        status = int(has_errors or (args.fail_on_warning and bool(report.findings)))

    if args.format == "json":
        payload = {"findings": [finding.as_dict() for finding in report.findings]}
        if args.details:
            payload["assets"] = [asset.as_dict() for asset in report.assets]
        print(json.dumps(payload, indent=2))
    elif args.format == "sarif":
        result = make_sarif(
            report.findings, args.manifest, image_paths, root=args.sarif_root,
            tool_version=__version__,
            assets=[asset.as_dict() for asset in report.assets] if args.details else (),
        )
        print(json.dumps(result, indent=2))
    else:
        if not report.findings:
            _print_text("No findings.")
        for finding in report.findings:
            location = finding.target or "carousel"
            if finding.slide is not None:
                location += f" slide {finding.slide}"
            _print_text(f"{finding.severity.upper()} [{finding.code}] {location} - {finding.message}")
        if args.details:
            for asset in report.assets:
                _print_asset(asset)
    return status
