import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
import warnings
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from PIL import ExifTags, Image

from carousellint import __version__
from carousellint.cli import main


class ReportTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)
        self.manifest = self.directory / "campaign" / "launch plan.json"
        self.manifest.parent.mkdir()

    def make_photo(self, name, size=(400, 500), image_format="JPEG", orientation=1):
        path = self.manifest.parent / name
        path.parent.mkdir(parents=True, exist_ok=True)
        with Image.new("RGB", size, "blue") as image:
            exif = image.getexif()
            exif[ExifTags.Base.Orientation] = orientation
            image.save(path, format=image_format, exif=exif)
        return path.stat().st_size

    def write_manifest(self, *images, targets=("instagram", "tiktok")):
        self.manifest.write_text(json.dumps({"images": images, "targets": targets}), encoding="utf-8")

    def run_check(self, *options):
        output = io.StringIO()
        with redirect_stdout(output):
            status = main(["check", str(self.manifest), *options])
        return status, output.getvalue()

    def test_legacy_formats_keep_their_default_shape(self):
        self.make_photo("a.jpg")
        self.make_photo("b.jpg")
        self.write_manifest("a.jpg", "b.jpg")

        self.assertEqual(self.run_check(), (0, "No findings.\n"))
        status, output = self.run_check("--format", "json")
        self.assertEqual((status, json.loads(output)), (0, {"findings": []}))

    def test_module_entry_point_reports_package_version(self):
        result = subprocess.run(
            [sys.executable, "-m", "carousellint", "--version"],
            check=True,
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.stdout.strip(), f"carousellint {__version__}")

    def test_json_details_use_actual_format_size_and_oriented_dimensions(self):
        file_size = self.make_photo("photos/second.png", size=(600, 480), orientation=6)
        self.make_photo("first.jpg")
        self.write_manifest("first.jpg", "photos/second.png", "photos/missing.jpg")
        original = {
            path.relative_to(self.directory): (path.read_bytes(), path.stat().st_mtime_ns)
            for path in self.directory.rglob("*")
            if path.is_file()
        }

        status, output = self.run_check("--format", "json", "--details")

        self.assertEqual(status, 1)
        report = json.loads(output)
        self.assertEqual([asset["slide"] for asset in report["assets"]], [1, 2, 3])
        fields = ("slide", "path", "format", "size_bytes", "width", "height")
        second = report["assets"][1]
        self.assertEqual(
            tuple(second[key] for key in fields),
            (2, "photos/second.png", "JPEG", file_size, 480, 600),
        )
        missing = report["assets"][2]
        self.assertEqual(
            tuple(missing[key] for key in fields),
            (3, "photos/missing.jpg", None, None, None, None),
        )
        self.assertEqual([finding["code"] for finding in report["findings"]], ["image_unreadable"])
        after = {
            path.relative_to(self.directory): (path.read_bytes(), path.stat().st_mtime_ns)
            for path in self.directory.rglob("*")
            if path.is_file()
        }
        self.assertEqual(original, after)

    def test_text_details_show_relative_path_and_oriented_dimensions(self):
        self.make_photo("rotated.jpg", size=(600, 480), orientation=8)
        self.make_photo("original.jpg")
        self.write_manifest("rotated.jpg", "original.jpg")

        status, output = self.run_check("--details")

        self.assertEqual(status, 0)
        self.assertIn("rotated.jpg", output)
        self.assertRegex(output, r"480\s*[x×]\s*600")
        self.assertNotIn(str(self.directory), output)

    def test_text_details_work_with_unicode_paths_and_ascii_stdout(self):
        self.make_photo("rivière.jpg")
        self.write_manifest("rivière.jpg", "rivière.jpg")

        result = subprocess.run(
            [sys.executable, "-m", "carousellint", "check", str(self.manifest), "--details"],
            check=True,
            capture_output=True,
            text=True,
            env={**os.environ, "PYTHONIOENCODING": "ascii"},
        )

        self.assertIn("rivi", result.stdout)
        self.assertIn("re.jpg", result.stdout)
        self.assertIn("JPEG", result.stdout)

    def test_corrupt_exif_becomes_a_finding_even_under_strict_python_warnings(self):
        self.make_photo("valid.jpg")
        broken_metadata = self.manifest.parent / "broken-exif.jpg"
        with Image.new("RGB", (400, 500), "blue") as image:
            image.save(broken_metadata, exif=b"Exif\x00\x00II\x2a\x00\x08\x00\x00\x00\x01\x00")
        self.write_manifest("valid.jpg", "broken-exif.jpg")
        stderr = io.StringIO()

        with warnings.catch_warnings(), redirect_stderr(stderr):
            warnings.simplefilter("error")
            status, output = self.run_check("--format", "json", "--details")

        self.assertEqual(status, 0)
        self.assertEqual(stderr.getvalue(), "")
        report = json.loads(output)
        (warning,) = report["findings"]
        self.assertEqual(
            (warning["code"], warning["severity"], warning["slide"]),
            ("image_decode_warning", "warning", 2),
        )
        second = report["assets"][1]
        self.assertEqual((second["format"], second["width"], second["height"]), ("JPEG", 400, 500))

    def test_fail_on_warning_changes_exit_status_without_changing_output(self):
        self.make_photo("first.jpg")
        self.make_photo("large.jpg", size=(1200, 1500))
        self.write_manifest("first.jpg", "large.jpg")

        for output_format in ("text", "json", "sarif"):
            with self.subTest(output_format=output_format):
                options = ("--format", output_format)
                status, output = self.run_check(*options)
                strict_status, strict_output = self.run_check(*options, "--fail-on-warning")
                self.assertEqual((status, strict_status), (0, 1))
                self.assertEqual(output, strict_output)
                self.assertIn("short_side_over_1080", strict_output)
                if output_format == "sarif":
                    (result,) = json.loads(strict_output)["runs"][0]["results"]
                    self.assertEqual(result["level"], "warning")

    def test_fail_on_warning_keeps_clean_and_invalid_manifest_statuses(self):
        self.make_photo("a.jpg")
        self.write_manifest("a.jpg", "a.jpg")
        status, output = self.run_check("--format", "json", "--fail-on-warning")
        self.assertEqual((status, json.loads(output)), (0, {"findings": []}))

        self.manifest.write_text("{", encoding="utf-8")
        status, output = self.run_check("--format", "json", "--fail-on-warning")
        self.assertEqual(status, 2)
        self.assertEqual(json.loads(output)["findings"][0]["code"], "invalid_manifest")

    def test_sarif_uses_rule_ids_and_escaped_manifest_relative_assets(self):
        self.make_photo("first.jpg")
        self.make_photo("deck photos/révision #1.png", image_format="PNG")
        self.write_manifest("first.jpg", "deck photos/révision #1.png")

        status, output = self.run_check("--format", "sarif")

        self.assertEqual(status, 1)
        self.assertNotIn(str(self.directory), output)
        report = json.loads(output)
        self.assertEqual(report["version"], "2.1.0")
        (run,) = report["runs"]
        self.assertEqual(run["tool"]["driver"]["name"], "carousellint")
        self.assertEqual(
            [rule["id"] for rule in run["tool"]["driver"]["rules"]],
            ["unsupported_format"],
        )
        self.assertEqual(len(run["results"]), 2)
        for result, target in zip(run["results"], ("instagram", "tiktok"), strict=True):
            self.assertEqual(result["ruleId"], "unsupported_format")
            self.assertEqual(result["level"], "error")
            self.assertEqual(result["properties"]["target"], target)
            self.assertEqual(result["properties"]["slide"], 2)
            location = result["locations"][0]["physicalLocation"]["artifactLocation"]
            self.assertEqual(location["uri"], "deck%20photos/r%C3%A9vision%20%231.png")

    def test_sarif_locates_carousel_and_invalid_manifest_findings(self):
        self.make_photo("single.jpg")
        self.write_manifest("single.jpg", targets=("instagram",))
        status, output = self.run_check("--format", "sarif")
        self.assertEqual(status, 1)
        (carousel,) = json.loads(output)["runs"][0]["results"]
        self.assertEqual(carousel["ruleId"], "too_few_slides")

        self.manifest.write_text("{", encoding="utf-8")
        status, output = self.run_check("--format", "sarif", "--fail-on-warning")
        self.assertEqual(status, 2)
        (invalid,) = json.loads(output)["runs"][0]["results"]
        self.assertEqual(invalid["ruleId"], "invalid_manifest")

        for result in (carousel, invalid):
            self.assertEqual(result["level"], "error")
            location = result["locations"][0]["physicalLocation"]["artifactLocation"]
            self.assertEqual(location["uri"], "launch%20plan.json")

    def test_sarif_details_resolve_assets_relative_to_explicit_root(self):
        size = self.make_photo("photos/photo.jpg", size=(600, 480), orientation=6)
        self.write_manifest("photos/photo.jpg", "missing.jpg")

        status, output = self.run_check("--format", "sarif", "--sarif-root", str(self.directory), "--details")

        self.assertEqual(status, 1)
        self.assertNotIn(str(self.directory), output)
        (run,) = json.loads(output)["runs"]
        photo, missing = run["artifacts"]
        self.assertEqual(photo["location"]["uri"], "campaign/photos/photo.jpg")
        self.assertEqual(photo["location"]["uriBaseId"], "%SRCROOT%")
        self.assertEqual(photo["length"], size)
        self.assertEqual(photo["properties"]["format"], "JPEG")
        self.assertEqual((photo["properties"]["width"], photo["properties"]["height"]), (480, 600))
        self.assertEqual(missing["location"]["uri"], "campaign/missing.jpg")
        (error,) = run["results"]
        location = error["locations"][0]["physicalLocation"]["artifactLocation"]
        self.assertEqual(location["uri"], "campaign/missing.jpg")
        self.assertEqual(location["index"], 1)

    def test_sarif_root_requires_sarif_format(self):
        stderr = io.StringIO()
        with redirect_stderr(stderr), self.assertRaises(SystemExit) as error:
            self.run_check("--format", "json", "--sarif-root", str(self.directory))

        self.assertEqual(error.exception.code, 2)
        self.assertIn("--sarif-root", stderr.getvalue())
