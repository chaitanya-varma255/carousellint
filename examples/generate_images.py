"""Regenerate the two synthetic JPEG slides used by manifest.json."""

from pathlib import Path

from PIL import Image, ImageDraw


def save_slide(path: Path, unit: int, background: str, highlight: str) -> None:
    with Image.new("RGB", (8 * unit, 10 * unit), background) as image:
        draw = ImageDraw.Draw(image)
        draw.ellipse((unit, 2 * unit, 7 * unit, 8 * unit), fill=highlight)
        draw.rectangle((3 * unit, 4 * unit, 5 * unit, 6 * unit), fill=background)
        image.save(path, format="JPEG", quality=85, optimize=True)


def main() -> None:
    image_dir = Path(__file__).resolve().parent / "images"
    image_dir.mkdir(exist_ok=True)
    save_slide(image_dir / "slide-1.jpg", 100, "#18394e", "#ffc26f")
    save_slide(image_dir / "slide-2.jpg", 150, "#472638", "#fc9b7a")


if __name__ == "__main__":
    main()
