
"""Convert TU Wien organic-waste segmentation masks into ComPost detection samples."""
import argparse
from collections import Counter
from io import BytesIO
import json
from pathlib import Path, PurePosixPath
from zipfile import ZipFile

import numpy as np
from PIL import Image
from scipy import ndimage

CONTAMINANT_RGB = np.array([255, 53, 94], dtype=np.uint8)
SIZE = 640


def capture_split(day: str) -> str:
    if day < "2024-03-01":
        return "train"
    if day < "2024-03-15":
        return "val"
    return "test"


def annotations(mask: Image.Image, target: tuple[int, int], offset: tuple[int, int]) -> list[list[int]]:
    rgb = np.array(mask.convert("RGB").resize(target, Image.Resampling.NEAREST))
    foreground = np.all(rgb == CONTAMINANT_RGB, axis=2)
    labels, count = ndimage.label(foreground, structure=np.ones((3, 3), dtype=np.uint8))
    pixels = np.bincount(labels.ravel(), minlength=count + 1)
    left, top = offset
    return [
        [left + x.start, top + y.start, left + x.stop, top + y.stop]
        for index, (y, x) in enumerate(ndimage.find_objects(labels), 1)
        if pixels[index] >= 12
    ]


def prepare(archive: Path, output: Path) -> None:
    images = output / "images"
    images.mkdir(parents=True, exist_ok=True)
    rows = []
    skipped = []
    with ZipFile(archive) as dataset:
        for entry in dataset.infolist():
            name = PurePosixPath(entry.filename)
            if name.suffix != ".png" or name.parent.parent.name != "images":
                continue
            category = name.parent.name
            if category not in {"organic", "non-organic"}:
                continue
            with Image.open(BytesIO(dataset.read(entry))) as source:
                scale = SIZE / max(source.size)
                target = tuple(max(1, round(axis * scale)) for axis in source.size)
                offset = tuple((SIZE - axis) // 2 for axis in target)
                image = Image.new("RGB", (SIZE, SIZE), (114, 114, 114))
                image.paste(source.convert("RGB").resize(target, Image.Resampling.BILINEAR), offset)
                source_size = source.size
            mask_path = name.parent.parent.parent / "masks" / category / name.name
            with Image.open(BytesIO(dataset.read(str(mask_path)))) as mask:
                if mask.size != source_size:
                    raise ValueError(f"Mask size mismatch for {name.name}")
                boxes = annotations(mask, target, offset)
            if bool(boxes) != (category == "non-organic"):
                skipped.append(name.name)
                continue
            day = name.name[:10]
            image_name = f"{len(rows):04d}.jpg"
            image.save(images / image_name, quality=93)
            rows.append({"image": image_name, "split": capture_split(day), "day": day, "boxes": boxes})
    summary = Counter(f"{row['split']}_{'contaminated' if row['boxes'] else 'clean'}" for row in rows)
    manifest = {"source": "https://doi.org/10.48436/27k90-dvw73", "license": "CC BY 4.0",
                "image_size": SIZE, "summary": dict(summary), "excluded": skipped, "samples": rows}
    (output / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    print(json.dumps({**summary, "excluded": len(skipped)}), flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    prepare(args.archive, args.output)


if __name__ == "__main__":
    main()

