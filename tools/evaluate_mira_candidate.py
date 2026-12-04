"""Evaluate the public MIRA EXP-019 ONNX on ComPost's TU Wien splits."""

import argparse
import ast
import hashlib
import json
from pathlib import Path

import onnxruntime as ort
from PIL import Image
import torch
from torchvision.ops import box_convert, nms

from ml_runtime.preprocessing import prepare
from tools.train_tuw_candidate import SIZE, average_precision, image_metrics, threshold_for


REVISION = "77320d9f5f0b2bfe42ad8ef9b469052c023fd175"
SHA256 = "7a91f59a996f8566bb1415c9ee95d760cea4fb9abdf36f7be130df84a0de1356"
CLASSES = {0: "glass", 1: "metal", 2: "paper", 3: "plastic", 4: "trash"}


def evaluate(dataset: Path, model: Path) -> dict:
    with model.open("rb") as weights:
        if hashlib.file_digest(weights, "sha256").hexdigest() != SHA256:
            raise ValueError("Expected the pinned MIRA EXP-019 ONNX")
    options = ort.SessionOptions()
    options.intra_op_num_threads = 2
    session = ort.InferenceSession(str(model), sess_options=options, providers=["CPUExecutionProvider"])
    if ast.literal_eval(session.get_modelmeta().custom_metadata_map["names"]) != CLASSES:
        raise ValueError("Unexpected MIRA labels")
    input_name = session.get_inputs()[0].name
    samples = json.loads((dataset / "manifest.json").read_text(encoding="utf-8"))["samples"]
    records = {"val": [], "test": []}
    for row in samples:
        split = row["split"]
        if split not in records:
            continue
        with Image.open(dataset / "images" / row["image"]) as image:
            result = session.run(None, {input_name: prepare(image, SIZE)})[0]
        if result.shape != (1, 9, 8400):
            raise ValueError(f"Unexpected MIRA output shape: {result.shape}")
        predictions = torch.from_numpy(result[0].T.copy())
        boxes = box_convert(predictions[:, :4], "cxcywh", "xyxy").clamp(0, SIZE)
        scores = predictions[:, [4, 5, 7]].amax(dim=1)
        # Compare the strongest 300 class-agnostic proposals, like the RT-DETR output.
        preselected = scores.argsort(descending=True)[:1000]
        indices = preselected[nms(boxes[preselected], scores[preselected], 0.65)[:300]]
        targets = torch.tensor(row["boxes"], dtype=torch.float32).reshape(-1, 4)
        records[split].append((boxes[indices], scores[indices], targets))

    threshold = threshold_for(records["val"])
    return {
        "source": "https://huggingface.co/Jeremy341/MIRA-AI",
        "revision": REVISION, "onnx_sha256": SHA256, "model": "MIRA EXP-019",
        "classes_counted": ["glass", "metal", "plastic"],
        "confidence_threshold": threshold,
        "validation": {**image_metrics(records["val"], threshold), "ap50": average_precision(records["val"])},
        "test": {**image_metrics(records["test"], threshold), "ap50": average_precision(records["test"])},
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dataset", type=Path)
    parser.add_argument("model", type=Path)
    parser.add_argument("report", type=Path)
    args = parser.parse_args()
    report = json.dumps(evaluate(args.dataset, args.model), indent=2)
    args.report.write_text(report + "\n", encoding="utf-8")
    print(report, flush=True)


if __name__ == "__main__":
    main()
