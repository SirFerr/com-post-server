"""Add Bower consumer photos to TU Wien training while preserving both holdouts."""

import argparse
from collections import Counter
import hashlib
from io import BytesIO
import json
from pathlib import Path
import random
import shutil

import numpy as np
from PIL import Image
import pyarrow.parquet as parquet

from ml_runtime.preprocessing import prepare
from tools.evaluate_bower_candidate import MATERIALS, annotation_boxes, grouped_annotations, test_sample_groups


BOWER_REVISION = "d76ea26fd69100d6ceac985721e4e1aba2ebc4cd"
BOWER_SHA256 = "85bc4d92c37c6c09e0cc5b7b3e880cd78f685e363b48df2e693105ad4778b9a2"


def prepare_dataset(tuw: Path, bower: Path, output: Path, *, per_group: int, seed: int) -> None:
    with bower.open("rb") as archive:
        if hashlib.file_digest(archive, "sha256").hexdigest() != BOWER_SHA256:
            raise ValueError("Bower Parquet differs from the published revision")
    manifest = json.loads((tuw / "manifest.json").read_text(encoding="utf-8"))
    samples = manifest["samples"]
    size = manifest["image_size"]
    target = output / "images"
    target.mkdir(parents=True, exist_ok=True)
    for row in samples:
        shutil.copy2(tuw / "images" / row["image"], target / row["image"])

    table = parquet.ParquetFile(bower)
    holdout = test_sample_groups(table, per_group=30, seed=42)
    annotations, groups = grouped_annotations(table)
    order = random.Random(seed)
    candidates = {}
    for material in MATERIALS:
        keys = sorted(set(groups[material]) - holdout.keys())
        order.shuffle(keys)
        for key in keys:
            candidates[key] = material

    # Read the embedded photos once, retaining one byte sequence per image ID.
    payloads = {}
    for batch in table.iter_batches(batch_size=16, columns=["image_id", "image", "image_width", "image_height"]):
        for row in batch.to_pylist():
            key = row["image_id"]
            image = row["image"]
            if image and image["bytes"] and (key in holdout or key in candidates):
                payloads.setdefault(key, (image["bytes"], row["image_width"], row["image_height"]))
    if not holdout.keys() <= payloads.keys():
        raise ValueError("Bower holdout images are missing")
    seen = {hashlib.sha256(payloads[key][0]).digest() for key in holdout}
    counts = Counter()
    for key, material in candidates.items():
        if counts[material] == per_group or key not in payloads:
            continue
        payload, label_width, label_height = payloads[key]
        digest = hashlib.sha256(payload).digest()
        if digest in seen:
            continue
        boxes = annotation_boxes(annotations[key])
        if not len(boxes):
            continue
        with Image.open(BytesIO(payload)) as image:
            if image.size != (label_width, label_height):
                raise ValueError(f"Bower label resolution mismatch: {key}")
            scale = size / max(image.size)
            width, height = (max(1, round(dimension * scale)) for dimension in image.size)
            left, top = (size - width) // 2, (size - height) // 2
            boxes[:, [0, 2]] = np.clip(boxes[:, [0, 2]], 0, image.width)
            boxes[:, [1, 3]] = np.clip(boxes[:, [1, 3]], 0, image.height)
            boxes = boxes[(boxes[:, 2] > boxes[:, 0]) & (boxes[:, 3] > boxes[:, 1])]
            if not len(boxes):
                continue
            axis_scales = [width / image.width, height / image.height]
            boxes = boxes * (axis_scales * 2) + [left, top, left, top]
            pixels = np.rint(prepare(image, size)[0].transpose(1, 2, 0) * 255).astype(np.uint8)
            name = f"bower-{digest.hex()[:20]}.png"
            Image.fromarray(pixels).save(target / name)
        seen.add(digest)
        samples.append({"image": name, "split": "train", "boxes": boxes.tolist(), "image_id": key, "material": material})
        counts[material] += 1

    if any(counts[material] != per_group for material in MATERIALS):
        raise ValueError(f"Could not prepare {per_group} unique images for each Bower group: {counts}")
    manifest["summary"]["train_contaminated"] += sum(counts.values())
    manifest["additional_training"] = {
        "source": "https://huggingface.co/datasets/BowerApp/bower-waste-annotations",
        "revision": BOWER_REVISION,
        "parquet_sha256": BOWER_SHA256,
        "license": "MIT",
        "counts": dict(counts),
        "selection_seed": seed,
        "holdout": {"per_group": 30, "seed": 42, "excluded_by": ["image_id", "SHA-256 of image bytes"]},
    }
    (output / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    print(json.dumps(manifest["additional_training"], indent=2), flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tuw", type=Path)
    parser.add_argument("bower", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--per-group", type=int, default=40)
    parser.add_argument("--seed", type=int, default=2026)
    args = parser.parse_args()
    if args.per_group < 1:
        parser.error("--per-group must be positive")
    prepare_dataset(args.tuw, args.bower, args.output, per_group=args.per_group, seed=args.seed)


if __name__ == "__main__":
    main()
