
"""Check a frozen detector on selected annotated recyclables from the Bower dataset."""
import argparse
from collections import defaultdict
from io import BytesIO
import json
from pathlib import Path
import random

import numpy as np
import onnxruntime as ort
from PIL import Image
import pyarrow.parquet as parquet

from ml_runtime.preprocessing import prepare


MATERIALS = {
    "soft_plastic": {"Plastic - Soft"},
    "hard_plastic": {"Plastic - Hard"},
    "metal": {"Metal"},
    "glass": {"Glass - Coloured", "Glass - Non-coloured"},
}


def grouped_annotations(table):
    annotations = defaultdict(list)
    columns = ["image_id", "material", "x1", "y1", "x2", "y2"]
    for row in table.read(columns=columns).to_pylist():
        annotations[row["image_id"]].append(row)
    groups = defaultdict(list)
    for key, rows in annotations.items():
        present = {row["material"] for row in rows}
        matched = [name for name, materials in MATERIALS.items() if present & materials]
        if len(matched) == 1:
            groups[matched[0]].append(key)
    return annotations, groups


def test_sample_groups(table, per_group: int, seed: int):
    annotations, groups = grouped_annotations(table)
    rng = random.Random(seed)
    selected = {}
    for group, materials in MATERIALS.items():
        pool = sorted(groups[group])
        if len(pool) < per_group:
            raise ValueError(f"Not enough exclusive {group} examples: found {len(pool)}")
        for key in rng.sample(pool, per_group):
            rows = [r for r in annotations[key] if r["material"] in materials]
            selected[key] = (group, annotation_boxes(rows))
    return selected


def annotation_boxes(rows):
    keys = ("x1", "y1", "x2", "y2")
    return np.array([[row[key] for key in keys] for row in rows if all(row[key] is not None for key in keys)]).reshape(-1, 4)


def localized(predictions, targets) -> bool:
    if not len(predictions) or not len(targets):
        return False
    left_top = np.maximum(predictions[:, None, :2], targets[None, :, :2])
    right_bottom = np.minimum(predictions[:, None, 2:], targets[None, :, 2:])
    intersection = np.prod(np.maximum(right_bottom - left_top, 0), axis=2)
    area_pred = np.prod(np.maximum(predictions[:, 2:] - predictions[:, :2], 0), axis=1)[:, None]
    area_target = np.prod(np.maximum(targets[:, 2:] - targets[:, :2], 0), axis=1)[None, :]
    return bool(np.any(intersection / np.maximum(area_pred + area_target - intersection, 1) >= 0.5))


def evaluate(args) -> dict:
    data = parquet.ParquetFile(args.parquet)
    selected = test_sample_groups(data, args.per_group, args.seed)
    threshold = json.loads((args.candidate / "report.json").read_text(encoding="utf-8"))["confidence_threshold"]
    options = ort.SessionOptions()
    options.intra_op_num_threads = 4
    session = ort.InferenceSession(str(args.candidate / "model.onnx"), sess_options=options, providers=["CPUExecutionProvider"])
    input_name = session.get_inputs()[0].name
    groups = {group: {"images": 0, "flagged": 0, "localized_at_iou_0_5": 0} for group in MATERIALS}
    for batch in data.iter_batches(batch_size=16, columns=["image_id", "image"]):
        for row in batch.to_pylist():
            sample = selected.pop(row["image_id"], None)
            if sample is None:
                continue
            group, boxes = sample
            with Image.open(BytesIO(row["image"]["bytes"])) as image:
                output = session.run(None, {input_name: prepare(image)})[0][0]
                scale = 640 / max(image.size)
                resized_width, resized_height = (round(value * scale) for value in image.size)
                left, top = (640 - resized_width) // 2, (640 - resized_height) // 2
                targets = boxes * np.array([resized_width / image.width, resized_height / image.height] * 2) + [left, top, left, top]
            flagged = output[output[:, 4] >= threshold, :4]
            group_result = groups[group]
            group_result["images"] += 1
            group_result["flagged"] += int(bool(len(flagged)))
            group_result["localized_at_iou_0_5"] += int(localized(flagged, targets))
    if selected:
        raise ValueError("Selected image IDs were absent from image data")
    return {
        "source": "https://huggingface.co/datasets/BowerApp/bower-waste-annotations",
        "source_revision": "d76ea26fd69100d6ceac985721e4e1aba2ebc4cd",
        "license": "MIT", "seed": args.seed, "confidence_threshold": threshold,
        "policy": "Positive-only stress test on consumer photos; no clean organic images",
        "groups": groups,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("parquet", type=Path)
    parser.add_argument("candidate", type=Path)
    parser.add_argument("--per-group", type=int, default=30)
    parser.add_argument("--seed", type=int, default=42)
    args = parser.parse_args()
    report = json.dumps(evaluate(args), indent=2)
    (args.candidate / "external-check.json").write_text(report, encoding="utf-8")
    print(report, flush=True)


if __name__ == "__main__":
    main()

