# carousellint

Check local, static photo carousels against Instagram and TikTok publishing profiles. Checks run offline, without credentials, and leave your manifests and images untouched.

## Install and run

Run these commands from the source checkout with Python 3.11 or newer.

```sh
python -m pip install --upgrade .
carousellint --version
carousellint check examples/manifest.json
carousellint check examples/manifest.json --format json --details
```

`python -m carousellint` also works. Text is the default format. The example includes two synthetic JPEGs and exits `0` with a TikTok warning on slide 2. Run `python examples/generate_images.py` to regenerate the example JPEGs.

Version 0.2 requires Pillow 13 or newer for its decoder and metadata fixes. [Pillow release notes](https://pillow.readthedocs.io/en/stable/releasenotes/13.0.0.html#security)

## Manifest

```json
{
  "images": ["images/slide-1.jpg", "images/slide-2.jpg"],
  "targets": ["instagram", "tiktok"],
  "tiktok_cover_index": 1
}
```

- `images` lists files in carousel order. Paths are relative to the directory containing the manifest. Use forward slashes for portable manifests. Relative paths can include `..`, and regular-file symlinks are followed.
- `targets` contains `instagram`, `tiktok`, or both, each once.
- `tiktok_cover_index` is an optional integer and defaults to `0` (slide 1). Its range is checked when TikTok is selected. The value `1` selects slide 2.

Use a UTF-8 JSON object. Unknown fields are ignored. A carousel needs at least two slides. An empty or one-slide array produces a carousel error.

## Profiles

| Target | Errors | Warnings |
| --- | --- | --- |
| Instagram | A format other than JPEG, over 8 MB per slide, an aspect ratio outside 4:5 through 1.91:1, or more than 20 slides | Width outside 320–1440 px, or a later slide with a different aspect ratio from slide 1 |
| TikTok | A format other than JPEG or WebP, over 20 MB per slide, more than 35 slides, or a cover index outside the array | Short side over 1080 px |

The limits include their endpoints. One MB is exactly 1,000,000 bytes locally. The tool uses Pillow's decoded format regardless of filename extension, measures the size of the file on disk, and applies EXIF orientation when measuring dimensions. Pillow's decompression-bomb protection remains enabled. A Pillow bomb warning or error rejects the affected slide.

- Meta gives the Instagram image requirements and describes automatic width scaling and carousel cropping based on the first slide. If slide 1 cannot be decoded, the checker skips the aspect comparison. [IG User Media](https://developers.facebook.com/documentation/instagram-platform/instagram-graph-api/reference/ig-user/media#image-specifications) · [Content publishing](https://developers.facebook.com/documentation/instagram-platform/content-publishing)
- TikTok's photo reference gives the slide limit and zero-based cover index. Its media guide says “Maximum 1080p” without specifying which image dimension it applies to. [Photo API reference](https://developers.tiktok.com/docs/en/content-posting-api-reference-photo-post) · [Media Transfer Guide](https://developers.tiktok.com/docs/en/content-posting-api-media-transfer-guide#image-restrictions)
- Postiz found a 1086 × 1448 px slide in each of two failed carousels. Every slide in a successful carousel had a short side of 1080 px or less. TikTok returned `picture_size_check_failed` without identifying the offending slide. The local warning uses the short-side threshold as an advisory check. [Postiz investigation](https://github.com/gitroomhq/postiz-app/pull/1875)

## Reports and exit codes

| Exit | Meaning |
| --- | --- |
| `0` | No errors. Warnings may be present. |
| `1` | At least one rejected asset or carousel rule, or a warning when `--fail-on-warning` is set. |
| `2` | The manifest is unreadable or invalid. `argparse` also uses `2` for incorrect CLI usage. |

JSON output is an object with a `findings` array. Each finding includes `severity` (`error` or `warning`), `code`, `target`, and a human-readable `message`. Common findings use `null` for `target`, and slide-specific findings include a 1-based `slide`. An unflagged carousel emits `{"findings": []}`. Findings appear in carousel-rule order first, then in slide order, with per-target checks using the targets' manifest order. In scripts, match on `code` and use the command's exit status. `--fail-on-warning` changes the exit status while preserving the severity of each finding.

`--details` shows each slide's path, detected format, bytes, and EXIF-adjusted dimensions. JSON adds an `assets` array in manifest order with the fields `slide`, `path`, `format`, `size_bytes`, `width`, and `height`. Unavailable measurements are `null`, and a readable file may still have a known size after a decode failure. If Pillow can decode a slide but reports a concern such as damaged EXIF metadata, the checker emits an `image_decode_warning` finding.

## CI usage

```sh
python -m pip install .
python -m unittest discover -v
carousellint check path/to/manifest.json --format json --fail-on-warning > carousel-findings.json
carousellint check path/to/manifest.json --format sarif --sarif-root . > carousel-findings.sarif
```

The first check makes warnings fail the CI step. The redirected report can be collected as a build artifact even when the step fails.

SARIF 2.1.0 reports findings with file URIs and stable rule IDs. Locations are relative to the manifest directory by default. For a CI consumer that resolves paths from the checkout, pass `--sarif-root .` from the checkout root. Absolute paths are omitted. Binary slide findings point to the image file. Pass `--details` to include measurements as SARIF artifact metadata. [GitHub SARIF support](https://docs.github.com/en/code-security/reference/code-scanning/sarif-files/sarif-support)

The included [GitHub Actions workflow](.github/workflows/tests.yml) installs the distribution, runs the tests, and exercises the installed CLI on Linux, macOS, and Windows.

## Limitations

These checks cover static photo assets for the documented publishing profiles. Videos, animated and multi-frame images, and images requiring an external rasterizer are outside this scope. Color-space conversion, actual crop results, API credentials, permissions, media hosting, account limits, and moderation are outside the local checks. A pass indicates that the assets met the local profile. Platform acceptance can vary with the publishing route and account.

Distributed under the [MIT License](LICENSE).
