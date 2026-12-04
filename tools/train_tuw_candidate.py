
"""Train an RT-DETR contamination candidate from a prepared TU Wien manifest."""
import argparse
import hashlib
import json
from pathlib import Path

import numpy as np
from PIL import Image
import torch
from torch.utils.data import DataLoader, Dataset
from torchvision.ops import box_convert, box_iou
from transformers import RTDetrConfig, RTDetrForObjectDetection

from ml_runtime.preprocessing import prepare


BASE = "PekingU/rtdetr_r18vd"
REVISION = "ac77a11ff0170a41b771c03264987f8ce2b0d753"
SIZE = 640


class WasteImages(Dataset):
    def __init__(self, dataset: Path, rows: list[dict], flip: bool = False):
        self.dataset = dataset
        self.rows = rows
        self.flip = flip

    def __len__(self):
        return len(self.rows)

    def __getitem__(self, index):
        row = self.rows[index]
        with Image.open(self.dataset / "images" / row["image"]) as image:
            tensor = torch.from_numpy(prepare(image, SIZE)[0])
        boxes = torch.tensor(row["boxes"], dtype=torch.float32).reshape(-1, 4)
        if self.flip and torch.rand(()) < 0.5:
            tensor = tensor.flip(-1)
            boxes[:, [0, 2]] = SIZE - boxes[:, [2, 0]]
        return tensor, {
            "boxes": box_convert(boxes, "xyxy", "cxcywh") / SIZE,
            "class_labels": torch.zeros(len(boxes), dtype=torch.long),
        }


def collate(batch):
    images, labels = zip(*batch, strict=True)
    return torch.stack(images), list(labels)


def to_device(targets, device):
    return [{key: tensor.to(device) for key, tensor in row.items()} for row in targets]


@torch.inference_mode()
def collect_predictions(model, loader, device):
    model.eval()
    predictions = []
    for batch, targets in loader:
        output = model(batch.to(device))
        boxes = box_convert(output.pred_boxes.cpu(), "cxcywh", "xyxy")
        scores = output.logits[..., 0].sigmoid().cpu()
        predictions.extend(zip(boxes, scores, [box_convert(target["boxes"], "cxcywh", "xyxy") for target in targets], strict=True))
    return predictions


def average_precision(predictions):
    total_boxes = sum(len(target) for _, _, target in predictions)
    detections = sorted(
        ((float(score), image_id, index)
         for image_id, (_, scores, _) in enumerate(predictions)
         for index, score in enumerate(scores)),
        reverse=True,
    )
    matched = [set() for _ in predictions]
    overlaps = [box_iou(boxes, target).numpy() for boxes, _, target in predictions]
    correct = np.zeros(len(detections), dtype=np.float64)
    for rank, (_, image_id, index) in enumerate(detections):
        for target_id in np.argsort(-overlaps[image_id][index]):
            if overlaps[image_id][index, target_id] < 0.5:
                break
            if target_id not in matched[image_id]:
                matched[image_id].add(target_id)
                correct[rank] = 1
                break
    cumulative = np.cumsum(correct)
    precision = cumulative / np.arange(1, len(correct) + 1)
    recall = cumulative / total_boxes
    return float(np.mean([np.max(precision[recall >= point], initial=0) for point in np.linspace(0, 1, 101)]))


def image_metrics(predictions, threshold):
    contaminated = sum(len(target) > 0 for _, _, target in predictions)
    clean = len(predictions) - contaminated
    detected = sum(len(target) > 0 and scores.max() >= threshold for _, scores, target in predictions)
    false_alarms = sum(len(target) == 0 and scores.max() >= threshold for _, scores, target in predictions)
    return {"contaminated": contaminated, "clean": clean, "detected": int(detected),
            "false_alarms": int(false_alarms),
            "recall": float(detected / contaminated) if contaminated else None,
            "false_positive_rate": float(false_alarms / clean) if clean else None}


def threshold_for(predictions):
    # Select using only the validation set: minimize balanced error.
    def rank(threshold):
        result = image_metrics(predictions, threshold)
        return (1 - result["recall"] + result["false_positive_rate"], result["false_positive_rate"])
    return min((i / 100 for i in range(5, 96)), key=rank)


class DeploymentOutput(torch.nn.Module):
    def __init__(self, model):
        super().__init__()
        self.model = model

    def forward(self, image):
        result = self.model(image)
        center, size = result.pred_boxes[..., :2], result.pred_boxes[..., 2:]
        scores = result.logits[..., :1].sigmoid()
        return torch.cat(((center - size / 2) * SIZE, (center + size / 2) * SIZE, scores, torch.zeros_like(scores)), dim=-1)


def train(args):
    from safetensors.torch import load_model, save_model

    torch.manual_seed(args.seed)
    device = torch.device(args.device)
    if device.type == "cuda":
        torch.backends.cuda.matmul.allow_tf32 = True
    data = json.loads((args.dataset / "manifest.json").read_text(encoding="utf-8"))
    splits = {split: [r for r in data["samples"] if r["split"] == split] for split in ("train", "val", "test")}
    if any(not any(row["boxes"] for row in split) or not any(not row["boxes"] for row in split) for split in splits.values()):
        raise ValueError("Each split must contain both clean and annotated contaminated images")
    loaders = {
        key: DataLoader(WasteImages(args.dataset, subset, key == "train"), batch_size=args.batch,
                        shuffle=key == "train", pin_memory=device.type == "cuda", collate_fn=collate)
        for key, subset in splits.items()
    }
    resumed = None
    if args.resume_from:
        weights = args.resume_from / "model.safetensors"
        config = RTDetrConfig.from_pretrained(args.resume_from, local_files_only=True, disable_custom_kernels=True)
        if config.num_labels != 1 or config.id2label != {0: "contamination"}:
            raise ValueError("Expected a one-class contamination checkpoint")
        model = RTDetrForObjectDetection(config)
        load_model(model, str(weights))
        with weights.open("rb") as stream:
            resumed = {"checkpoint_sha256": hashlib.file_digest(stream, "sha256").hexdigest()}
    else:
        source = str(args.base_dir) if args.base_dir else BASE
        model = RTDetrForObjectDetection.from_pretrained(
            source, revision=REVISION if not args.base_dir else None, num_labels=1,
            id2label={0: "contamination"}, label2id={"contamination": 0},
            ignore_mismatched_sizes=True, disable_custom_kernels=True,
        )
    model.to(device)
    backbone, heads = [], []
    for name, param in model.named_parameters():
        (backbone if "backbone" in name else heads).append(param)
    optimizer = torch.optim.AdamW(
        [{"params": backbone, "lr": 2e-5 * args.lr_scale}, {"params": heads, "lr": 1e-4 * args.lr_scale}],
        weight_decay=1e-4,
    )
    schedule = torch.optim.lr_scheduler.CosineAnnealingLR(optimizer, args.epochs, eta_min=5e-6 * args.lr_scale)
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    model_path = output / "model.safetensors"
    history = []
    best_ap = -1.0

    for epoch in range(args.epochs):
        model.train()
        losses = []
        for step, (images, targets) in enumerate(loaders["train"], 1):
            optimizer.zero_grad(set_to_none=True)
            loss = model(images.to(device), labels=to_device(targets, device)).loss
            if not torch.isfinite(loss):
                raise RuntimeError(f"Non-finite training loss at epoch {epoch + 1}, step {step}")
            loss.backward()
            torch.nn.utils.clip_grad_norm_(model.parameters(), 0.1)
            optimizer.step()
            losses.append(loss.detach())
            if step == 1 and epoch == 0:
                print(f"First update complete on {device}", flush=True)
        schedule.step()
        val_ap = average_precision(collect_predictions(model, loaders["val"], device))
        row = {"epoch": epoch + 1, "loss": float(torch.stack(losses).mean()), "validation_ap50": val_ap}
        history.append(row)
        print(json.dumps(row), flush=True)
        (output / "training-history.json").write_text(json.dumps(history, indent=2), encoding="utf-8")
        if val_ap > best_ap:
            best_ap = val_ap
            save_model(model, str(model_path))
            model.config.save_pretrained(output)

    load_model(model, str(model_path), device=str(device))
    validation = collect_predictions(model, loaders["val"], device)
    threshold = threshold_for(validation)
    test = collect_predictions(model, loaders["test"], device)
    summary = {
        "status": "EXPERIMENTAL", "production_eligible": False,
        "initial_weights": BASE, "initial_revision": REVISION, "initial_weights_license": "Apache-2.0",
        "dataset": {key: data[key] for key in ("source", "license", "summary", "excluded")},
        "protocol": "TU Wien photographs come from one household and are split chronologically by capture day",
        "epochs": args.epochs, "seed": args.seed, "image_size": SIZE,
        "confidence_threshold": threshold,
        "validation": {**image_metrics(validation, threshold), "ap50": best_ap},
        "test": {**image_metrics(test, threshold), "ap50": average_precision(test)},
    }
    if resumed:
        summary["fine_tuned_from"] = resumed
        summary["lr_scale"] = args.lr_scale
    if "additional_training" in data:
        summary["dataset"]["additional_training"] = data["additional_training"]
        summary["protocol"] += ". Validation and test contain only TU Wien photographs."
    (output / "report.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    example = next(iter(loaders["test"]))[0][:1]
    export_candidate(model, example, output, args.model_name)


def export_candidate(model, example, output: Path, model_name: str | None = None) -> None:
    report_path = output / "report.json"
    summary = json.loads(report_path.read_text(encoding="utf-8"))
    model = model.eval().cpu()
    export = DeploymentOutput(model).eval()
    with torch.inference_mode():
        reference = export(example).numpy()
    model_path = output / "model.onnx"
    torch.onnx.export(export, (example,), str(model_path), input_names=["images"],
                      output_names=["detections"], opset_version=17, dynamo=False, external_data=False)
    import onnxruntime as ort

    runtime = ort.InferenceSession(str(model_path), providers=["CPUExecutionProvider"])
    actual = runtime.run(None, {"images": example.numpy()})[0]
    np.testing.assert_allclose(actual, reference, atol=0.02, rtol=0.002)
    summary["onnx_verified"] = True
    with model_path.open("rb") as weights:
        summary["onnx_sha256"] = hashlib.file_digest(weights, "sha256").hexdigest()
    if model_name is not None:
        summary["model_name"] = model_name
    from ml_runtime.candidate import CandidateReport

    CandidateReport.model_validate(summary)
    report_path.write_text(json.dumps(summary, indent=2), encoding="utf-8")
    print(json.dumps(summary), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dataset", type=Path)
    parser.add_argument("output", type=Path)
    initialization = parser.add_mutually_exclusive_group()
    initialization.add_argument("--base-dir", type=Path)
    initialization.add_argument("--resume-from", type=Path, help="Initialize from a trained contamination checkpoint")
    parser.add_argument("--lr-scale", type=float, default=1)
    parser.add_argument("--batch", type=int, default=4)
    parser.add_argument("--epochs", type=int, default=12)
    parser.add_argument("--device", default="cuda")
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--model-name", help="Model identifier exposed by the inference service")
    parser.add_argument("--export-only", action="store_true", help="Export and verify a completed checkpoint without retraining")
    args = parser.parse_args()
    if not 0 < args.lr_scale < float("inf"):
        parser.error("--lr-scale must be positive and finite")
    if args.resume_from and args.resume_from.resolve() == args.output.resolve():
        parser.error("--resume-from and output must be different directories")
    if args.export_only:
        from safetensors.torch import load_model

        model = RTDetrForObjectDetection(RTDetrConfig.from_pretrained(args.output, local_files_only=True))
        load_model(model, str(args.output / "model.safetensors"))
        manifest = json.loads((args.dataset / "manifest.json").read_text(encoding="utf-8"))
        sample = next(row for row in manifest["samples"] if row["split"] == "test")
        with Image.open(args.dataset / "images" / sample["image"]) as image:
            example = torch.from_numpy(prepare(image, SIZE))
        export_candidate(model, example, args.output, args.model_name)
    else:
        train(args)


if __name__ == "__main__":
    main()

