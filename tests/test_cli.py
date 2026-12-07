import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from PIL import Image, features

from carousellint.cli import main


class CheckTests(unittest.TestCase):
    def setUp(self):
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        self.directory = Path(temp_dir.name)
        self.manifest_path = self.directory / "manifest.json"

    def make_image(self, name, size=(400, 500), image_format="JPEG", orientation=None):
        path = self.directory / name
        path.parent.mkdir(parents=True, exist_ok=True)
        with Image.new("RGB", size, (30, 100, 180)) as image:
            if orientation is None:
                image.save(path, format=image_format)
            else:
                exif = image.getexif()
                exif[274] = orientation
                image.save(path, format=image_format, exif=exif)
        return name

    def write_manifest(self, images, targets=("instagram", "tiktok"), **options):
        manifest = {"images": list(images), "targets": list(targets), **options}
        self.manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    def check(self):
        output = io.StringIO()
        with redirect_stdout(output):
            status = main(["check", str(self.manifest_path), "--format", "json"])
        findings = json.loads(output.getvalue())["findings"]
        for finding in findings:
            self.assertIn(finding["severity"], ("error", "warning"))
            self.assertIsInstance(finding["code"], str)
            self.assertIn(finding["target"], (None, "instagram", "tiktok"))
            self.assertTrue(finding["message"])
        return status, findings

    @staticmethod
    def identities(findings):
        return [
            (finding["severity"], finding["code"], finding["target"], finding.get("slide"))
            for finding in findings
        ]

    def test_resolves_paths_relative_to_manifest_and_keeps_files_unchanged(self):
        first = self.make_image("photos/first.jpg")
        second = self.make_image("photos/second.data")
        self.write_manifest([first, second])
        before = {
            path.relative_to(self.directory): (path.read_bytes(), path.stat().st_mtime_ns)
            for path in self.directory.rglob("*")
            if path.is_file()
        }

        self.assertEqual(self.check(), (0, []))
        output = io.StringIO()
        with redirect_stdout(output):
            status = main(["check", str(self.manifest_path)])
        self.assertEqual(status, 0)
        self.assertTrue(output.getvalue().strip())

        after = {
            path.relative_to(self.directory): (path.read_bytes(), path.stat().st_mtime_ns)
            for path in self.directory.rglob("*")
            if path.is_file()
        }
        self.assertEqual(before, after)

    def test_invalid_json_and_manifest_fields_exit_two(self):
        samples = [
            b"[",
            b"\xff",
            b"[]",
            b"{}",
            b'{"images": "a.jpg", "targets": ["instagram"]}',
            b'{"images": [1, "b.jpg"], "targets": ["instagram"]}',
            b'{"images": ["", "b.jpg"], "targets": ["instagram"]}',
            b'{"images": ["/a.jpg", "b.jpg"], "targets": ["instagram"]}',
            b'{"images": ["C:/a.jpg", "b.jpg"], "targets": ["instagram"]}',
            b'{"images": ["https://example.com/a.jpg", "b.jpg"], "targets": ["instagram"]}',
            b'{"images": ["a.jpg", "b.jpg"], "targets": "instagram"}',
            b'{"images": ["a.jpg", "b.jpg"], "targets": []}',
            b'{"images": ["a.jpg", "b.jpg"], "targets": ["youtube"]}',
            b'{"images": ["a.jpg", "b.jpg"], "targets": ["tiktok", "tiktok"]}',
            b'{"images": ["a.jpg", "b.jpg"], "targets": ["tiktok"], "tiktok_cover_index": true}',
            b'{"images": ["a.jpg", "b.jpg"], "targets": ["tiktok"], "tiktok_cover_index": 0.0}',
        ]
        for content in samples:
            with self.subTest(content=content):
                self.manifest_path.write_bytes(content)
                status, findings = self.check()
                self.assertEqual(status, 2)
                self.assertEqual(
                    self.identities(findings), [("error", "invalid_manifest", None, None)]
                )
                self.assertNotIn("slide", findings[0])

    def test_missing_manifest_exits_two(self):
        status, findings = self.check()
        self.assertEqual(status, 2)
        self.assertEqual(self.identities(findings), [("error", "invalid_manifest", None, None)])

    def test_missing_and_truncated_assets_are_rejected(self):
        truncated = self.directory / self.make_image("truncated.jpg")
        truncated.write_bytes(truncated.read_bytes()[:-100])
        with Image.open(truncated) as image:
            with self.assertRaises(OSError):
                image.load()
        (self.directory / "directory.jpg").mkdir()
        self.write_manifest(["missing.jpg", truncated.name, "directory.jpg"])

        status, findings = self.check()
        self.assertEqual(status, 1)
        self.assertCountEqual(
            self.identities(findings),
            [
                ("error", "image_unreadable", None, 1),
                ("error", "image_decode_failed", None, 2),
                ("error", "image_unreadable", None, 3),
            ],
        )

    def test_decompression_bomb_warning_and_error_reject_the_image(self):
        large = self.make_image("large.jpg")
        small = self.make_image("small.jpg", size=(100, 100))
        self.write_manifest([large, small], targets=["tiktok"])
        for pixel_limit in (150_000, 90_000):
            with self.subTest(pixel_limit=pixel_limit):
                with patch.object(Image, "MAX_IMAGE_PIXELS", pixel_limit):
                    status, findings = self.check()
                    self.assertEqual(Image.MAX_IMAGE_PIXELS, pixel_limit)
                self.assertEqual(status, 1)
                self.assertEqual(
                    self.identities(findings), [("error", "image_decompression_bomb", None, 1)]
                )

    @unittest.skipUnless(features.check("webp"), "Pillow lacks WebP support")
    def test_animated_webp_is_rejected(self):
        animated = self.directory / "animated.webp"
        with Image.new("RGB", (400, 500), "red") as first:
            with Image.new("RGB", (400, 500), "blue") as second:
                first.save(animated, save_all=True, append_images=[second], duration=100)
        self.write_manifest([animated.name, self.make_image("static.jpg")], targets=["tiktok"])

        status, findings = self.check()
        self.assertEqual(status, 1)
        self.assertEqual(self.identities(findings), [("error", "image_not_static", None, 1)])

    def test_detects_actual_image_format(self):
        jpeg = self.make_image("jpeg.png")
        png = self.make_image("png.jpg", image_format="PNG")
        self.write_manifest([jpeg, png])

        status, findings = self.check()
        self.assertEqual(status, 1)
        self.assertCountEqual(
            self.identities(findings),
            [
                ("error", "unsupported_format", "instagram", 2),
                ("error", "unsupported_format", "tiktok", 2),
            ],
        )

    def test_images_requiring_an_external_rasterizer_are_rejected_locally(self):
        eps = self.make_image("vector.eps", image_format="EPS")
        self.write_manifest([eps, self.make_image("static.jpg")])

        with patch("PIL.EpsImagePlugin.Ghostscript") as rasterizer:
            status, findings = self.check()

        rasterizer.assert_not_called()
        self.assertEqual(status, 1)
        self.assertEqual(self.identities(findings), [("error", "image_decode_failed", None, 1)])

    @unittest.skipUnless(features.check("webp"), "Pillow lacks WebP support")
    def test_static_webp_is_allowed_only_for_tiktok(self):
        jpeg = self.make_image("jpeg.jpg")
        webp = self.make_image("webp.jpg", image_format="WEBP")
        self.write_manifest([jpeg, webp])

        status, findings = self.check()
        self.assertEqual(status, 1)
        self.assertEqual(
            self.identities(findings), [("error", "unsupported_format", "instagram", 2)]
        )

    def test_instagram_uses_exif_adjusted_aspect_and_width(self):
        first = self.make_image("first.jpg", size=(400, 500))
        second = self.make_image("rotated.jpg", size=(1500, 1200), orientation=6)
        self.write_manifest([first, second], targets=["instagram"])

        self.assertEqual(self.check(), (0, []))

    def test_instagram_aspect_boundaries_are_inclusive(self):
        dimensions = [(800, 1000), (955, 500), (799, 1000), (956, 500)]
        images = [
            self.make_image(f"{width}x{height}.jpg", (width, height))
            for width, height in dimensions
        ]
        self.write_manifest(images, targets=["instagram"])

        status, findings = self.check()
        self.assertEqual(status, 1)
        self.assertCountEqual(
            [identity for identity in self.identities(findings) if identity[0] == "error"],
            [
                ("error", "aspect_ratio_out_of_range", "instagram", 3),
                ("error", "aspect_ratio_out_of_range", "instagram", 4),
            ],
        )

    def test_instagram_width_and_first_slide_aspect_warnings_exit_zero(self):
        dimensions = [(320, 320), (319, 319), (1440, 1440), (1441, 1441), (900, 901), (450, 450)]
        images = [
            self.make_image(f"{width}x{height}.jpg", (width, height))
            for width, height in dimensions
        ]
        self.write_manifest(images, targets=["instagram"])

        status, findings = self.check()
        self.assertEqual(status, 0)
        self.assertCountEqual(
            self.identities(findings),
            [
                ("warning", "width_out_of_range", "instagram", 2),
                ("warning", "width_out_of_range", "instagram", 4),
                ("warning", "aspect_ratio_mismatch", "instagram", 5),
            ],
        )
        self.assertEqual(self.check(), (status, findings))

    def test_instagram_compares_aspect_only_to_slide_one(self):
        second = self.make_image("portrait.jpg", size=(400, 500))
        third = self.make_image("square.jpg", size=(400, 400))
        self.write_manifest(["missing.jpg", second, third], targets=["instagram"])

        status, findings = self.check()
        self.assertEqual(status, 1)
        self.assertEqual(self.identities(findings), [("error", "image_unreadable", None, 1)])

    def test_tiktok_short_side_threshold_is_a_warning(self):
        portrait = self.make_image("portrait.jpg", size=(1080, 1800))
        landscape = self.make_image("landscape.jpg", size=(1800, 1081))
        self.write_manifest([portrait, landscape], targets=["tiktok"])

        status, findings = self.check()
        self.assertEqual(status, 0)
        self.assertEqual(
            self.identities(findings), [("warning", "short_side_over_1080", "tiktok", 2)]
        )
        self.assertIn("Postiz", findings[0]["message"])
        self.assertIn("1080p", findings[0]["message"])

    def test_decimal_byte_limits_are_inclusive(self):
        for target, byte_limit in (("instagram", 8_000_000), ("tiktok", 20_000_000)):
            with self.subTest(target=target):
                limit = self.make_image("limit.jpg")
                over_limit = self.make_image("over-limit.jpg")
                # JPEG decoders accept trailing bytes after the end-of-image marker.
                for name, file_size in ((limit, byte_limit), (over_limit, byte_limit + 1)):
                    with (self.directory / name).open("r+b") as image_file:
                        image_file.truncate(file_size)
                self.write_manifest([limit, over_limit], targets=[target])

                status, findings = self.check()
                self.assertEqual(status, 1)
                self.assertEqual(
                    self.identities(findings), [("error", "file_too_large", target, 2)]
                )

    def test_at_least_two_slides_are_required(self):
        image = self.make_image("one.jpg")
        for images in ([], [image]):
            with self.subTest(images=images):
                self.write_manifest(images, targets=["instagram"])
                status, findings = self.check()
                self.assertEqual(status, 1)
                self.assertEqual(
                    self.identities(findings), [("error", "too_few_slides", None, None)]
                )

    def test_target_specific_slide_limits_are_inclusive(self):
        image = self.make_image("repeated.jpg")
        for target, limit in (("instagram", 20), ("tiktok", 35)):
            with self.subTest(target=target):
                self.write_manifest([image] * limit, targets=[target])
                self.assertEqual(self.check(), (0, []))

                self.write_manifest([image] * (limit + 1), targets=[target])
                status, findings = self.check()
                self.assertEqual(status, 1)
                self.assertEqual(
                    self.identities(findings), [("error", "too_many_slides", target, None)]
                )

    def test_tiktok_cover_index_is_zero_based_and_in_range(self):
        images = [self.make_image("first.jpg"), self.make_image("second.jpg")]
        for index in (0, 1, -1, 2):
            with self.subTest(index=index):
                self.write_manifest(images, targets=["tiktok"], tiktok_cover_index=index)
                if 0 <= index < len(images):
                    self.assertEqual(self.check(), (0, []))
                else:
                    status, findings = self.check()
                    self.assertEqual(status, 1)
                    self.assertEqual(
                        self.identities(findings),
                        [("error", "cover_index_out_of_range", "tiktok", None)],
                    )


if __name__ == "__main__":
    unittest.main()
