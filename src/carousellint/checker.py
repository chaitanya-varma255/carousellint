import json
import os
import re
import stat
import warnings
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path, PureWindowsPath
from struct import error as StructError
from typing import BinaryIO, Literal

from PIL import ExifTags, Image

MB = 1_000_000
INSTAGRAM_MIN_ASPECT = Fraction(4, 5)
INSTAGRAM_MAX_ASPECT = Fraction(191, 100)
TIKTOK_SHORT_SIDE = 1080


@dataclass(frozen=True)
class Profile:
    formats: tuple[str, ...]
    max_mb: int
    max_slides: int


PROFILES = {
    "instagram": Profile(("JPEG",), 8, 20),
    "tiktok": Profile(("JPEG", "WEBP"), 20, 35),
}


@dataclass(frozen=True)
class Finding:
    severity: Literal["error", "warning"]
    code: str
    target: str | None
    message: str
    slide: int | None = None

    def as_dict(self) -> dict[str, str | int | None]:
        result: dict[str, str | int | None] = {
            "severity": self.severity,
            "code": self.code,
            "target": self.target,
            "message": self.message,
        }
        if self.slide is not None:
            result["slide"] = self.slide
        return result


@dataclass(frozen=True)
class Manifest:
    directory: Path
    images: tuple[str, ...]
    targets: tuple[str, ...]
    cover_index: int


@dataclass(frozen=True)
class Photo:
    format: str
    width: int
    height: int

    @property
    def aspect(self) -> Fraction:
        return Fraction(self.width, self.height)


@dataclass(frozen=True)
class Asset:
    slide: int
    path: str
    size_bytes: int | None = None
    photo: Photo | None = None

    def as_dict(self) -> dict[str, str | int | None]:
        return {
            "slide": self.slide,
            "path": self.path,
            "format": self.photo.format if self.photo else None,
            "size_bytes": self.size_bytes,
            "width": self.photo.width if self.photo else None,
            "height": self.photo.height if self.photo else None,
        }


@dataclass(frozen=True)
class Report:
    findings: list[Finding]
    assets: list[Asset]


class InvalidManifest(ValueError):
    """The manifest cannot be read or does not match the schema."""


def _open_regular_file(path: Path) -> BinaryIO:
    def opener(name: str, flags: int) -> int:
        return os.open(name, flags | getattr(os, "O_NONBLOCK", 0))

    stream = open(path, "rb", opener=opener)
    try:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise OSError("Expected a regular file.")
    except OSError:
        stream.close()
        raise
    return stream


def _manifest_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    fields: dict[str, object] = {}
    for key, value in pairs:
        if key in fields:
            raise InvalidManifest(f"Repeated JSON property {key!r}.")
        fields[key] = value
    return fields


def _invalid_json_constant(value: str) -> None:
    raise InvalidManifest(f"{value!r} is outside the JSON standard.")


def _relative_path(value: object) -> bool:
    if not isinstance(value, str) or not value.strip() or "\0" in value:
        return False
    if Path(value).is_absolute() or PureWindowsPath(value).anchor:
        return False
    if re.match(r"[a-zA-Z][a-zA-Z0-9+.-]*:", value):
        return False
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def read_manifest(path: Path) -> Manifest:
    try:
        with _open_regular_file(path) as stream:
            source = stream.read()
    except (OSError, ValueError) as exc:
        raise InvalidManifest("Could not read the manifest as a regular file.") from exc
    try:
        data = json.loads(
            source.decode("utf-8-sig"),
            object_pairs_hook=_manifest_object,
            parse_constant=_invalid_json_constant,
        )
    except InvalidManifest:
        raise
    except (ValueError, RecursionError) as exc:
        raise InvalidManifest("The manifest must contain valid UTF-8 JSON.") from exc

    if not isinstance(data, dict):
        raise InvalidManifest("The manifest must be a JSON object.")
    images = data.get("images")
    if not isinstance(images, list):
        raise InvalidManifest("The images field must be an array.")
    for slide, image in enumerate(images, start=1):
        if not _relative_path(image):
            raise InvalidManifest(f"Image entry {slide} must be a nonempty local relative path.")
    targets = data.get("targets")
    if not isinstance(targets, list) or not targets:
        raise InvalidManifest("The targets field must be a nonempty array.")
    if any(not isinstance(target, str) or target not in PROFILES for target in targets):
        raise InvalidManifest("Targets must be instagram or tiktok.")
    if len(set(targets)) != len(targets):
        raise InvalidManifest("Each target must appear at most once.")
    cover_index = data.get("tiktok_cover_index", 0)
    if type(cover_index) is not int:
        raise InvalidManifest("The tiktok_cover_index field must be an integer.")
    return Manifest(path.absolute().parent, tuple(images), tuple(targets), cover_index)


def _decode_photo(stream: BinaryIO, name: str, slide: int) -> Photo | Finding:
    with Image.open(stream) as image:
        detected_format = image.format
        # Pillow can delegate EPS rendering to Ghostscript and use temporary files.
        if not detected_format or detected_format == "EPS":
            return Finding("error", "image_decode_failed", None,
                           f"Could not decode {name!r} with an in-process image decoder.", slide)
        image.load()
        if getattr(image, "is_animated", False) or getattr(image, "n_frames", 1) > 1:
            return Finding("error", "image_not_static", None,
                           f"{name!r} must contain a single still image.", slide)
        width, height = image.size
        if image.getexif().get(ExifTags.Base.Orientation) in (5, 6, 7, 8):
            width, height = height, width
        if width <= 0 or height <= 0:
            raise ValueError("Invalid image dimensions.")
        return Photo(detected_format, width, height)


def _inspect_asset(path: Path, name: str, slide: int) -> tuple[Asset, list[Finding]]:
    try:
        stream = _open_regular_file(path)
    except (OSError, ValueError):
        return Asset(slide, name), [
            Finding("error", "image_unreadable", None,
                    f"Could not read {name!r} as a regular file.", slide)
        ]

    size_bytes = None
    try:
        with stream, warnings.catch_warnings(record=True) as notices:
            size_bytes = os.fstat(stream.fileno()).st_size
            # Pillow advisories should use the same reporting path under any Python warning filter.
            warnings.simplefilter("always")
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            decoded = _decode_photo(stream, name, slide)
    except (Image.DecompressionBombError, Image.DecompressionBombWarning):
        decoded = Finding("error", "image_decompression_bomb", None,
                          f"Pillow's decompression-bomb protection rejected {name!r}.", slide)
    except (OSError, ValueError, SyntaxError, EOFError, OverflowError, StructError):
        decoded = Finding("error", "image_decode_failed", None,
                          f"Could not decode {name!r} as an image.", slide)

    if isinstance(decoded, Finding):
        return Asset(slide, name, size_bytes), [decoded]

    findings = []
    if notices:
        findings.append(Finding("warning", "image_decode_warning", None,
                                f"Pillow reported a decoding advisory for {name!r}. "
                                "Check the image and its metadata before publishing.", slide))
    return Asset(slide, name, size_bytes, decoded), findings


def _carousel_findings(manifest: Manifest) -> list[Finding]:
    findings = []
    count = len(manifest.images)
    if count < 2:
        findings.append(Finding("error", "too_few_slides", None,
                                f"A carousel needs at least 2 slides. Found {count}."))
    for target in manifest.targets:
        limit = PROFILES[target].max_slides
        if count > limit:
            findings.append(Finding("error", "too_many_slides", target,
                                    f"A carousel may have up to {limit} slides. Found {count}."))
        if target == "tiktok" and not 0 <= manifest.cover_index < count:
            findings.append(Finding("error", "cover_index_out_of_range", target,
                                    f"The zero-based cover index {manifest.cover_index} is outside "
                                    f"the array of {count} slides."))
    return findings


def _photo_findings(
    photo: Photo, size_bytes: int, target: str, slide: int, first: Photo | None,
) -> list[Finding]:
    findings = []
    profile = PROFILES[target]
    if photo.format not in profile.formats:
        allowed = "/".join(profile.formats)
        findings.append(Finding("error", "unsupported_format", target,
                                f"Decoded {photo.format}. Expected {allowed}.", slide))
    if size_bytes > profile.max_mb * MB:
        findings.append(Finding("error", "file_too_large", target,
                                f"Image is {size_bytes} bytes. Maximum is {profile.max_mb} MB.", slide))
    if target == "instagram":
        aspect = photo.aspect
        dimensions = f"{photo.width} x {photo.height} px"
        if not INSTAGRAM_MIN_ASPECT <= aspect <= INSTAGRAM_MAX_ASPECT:
            findings.append(Finding("error", "aspect_ratio_out_of_range", target,
                                    f"Aspect at {dimensions} is outside 4:5 to 1.91:1.", slide))
        if not 320 <= photo.width <= 1440:
            findings.append(Finding("warning", "width_out_of_range", target,
                                    f"Width of {photo.width} px is outside 320-1440 px. "
                                    "Instagram may rescale it.", slide))
        if slide > 1 and first is not None and aspect != first.aspect:
            findings.append(Finding("warning", "aspect_ratio_mismatch", target,
                                    f"Aspect at {dimensions} differs from slide 1 "
                                    f"({first.width} x {first.height} px). Instagram may crop it.", slide))
    else:
        short_side = min(photo.width, photo.height)
        if short_side > TIKTOK_SHORT_SIDE:
            findings.append(Finding("warning", "short_side_over_1080", target,
                                    f"Short side is {short_side} px. Postiz observed posting failures when a "
                                    "slide's short side exceeded 1080 px. TikTok's 'Maximum 1080p' guidance "
                                    "does not specify which dimension applies.", slide))
    return findings


def inspect_carousel(manifest: Manifest) -> Report:
    findings = _carousel_findings(manifest)
    assets = []
    first = None
    for slide, name in enumerate(manifest.images, start=1):
        asset, asset_findings = _inspect_asset(manifest.directory / name, name, slide)
        assets.append(asset)
        findings.extend(asset_findings)
        if asset.photo is None or asset.size_bytes is None:
            continue
        if slide == 1:
            first = asset.photo
        for target in manifest.targets:
            findings.extend(_photo_findings(asset.photo, asset.size_bytes, target, slide, first))
    return Report(findings, assets)


def check_carousel(manifest: Manifest) -> list[Finding]:
    return inspect_carousel(manifest).findings
