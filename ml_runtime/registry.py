import json
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import onnxruntime as ort

from app.config import get_settings
from ml_runtime.candidate import CandidateReport, load_candidate
from ml_runtime.storage import s3_client

MODEL_DIR = Path.home() / ".cache" / "compost" / "models"
MODEL_DIR.mkdir(parents=True, exist_ok=True)
MODEL_REFRESH_SECONDS = 30


@dataclass(frozen=True)
class LoadedModel:
    session: ort.InferenceSession
    metadata: dict[str, Any]
    candidate_report: CandidateReport | None = None

    @property
    def name(self) -> str:
        if self.candidate_report is not None:
            return self.candidate_report.model_name
        return f"trained-{self.metadata['run_id']}"


class ModelRegistry:
    def __init__(self) -> None:
        self.active: LoadedModel | None = None
        self.checked_at = 0.0

    @property
    def model_name(self) -> str:
        active = self.active
        return active.name if active else "color-heuristic-v1"

    def refresh(self) -> None:
        settings = get_settings()
        if settings.ml_candidate_dir is not None:
            if self.active is None:
                session, report = load_candidate(settings.ml_candidate_dir)
                self.active = LoadedModel(session, {"confidence_threshold": report.confidence_threshold}, report)
            return
        if time.monotonic() - self.checked_at < MODEL_REFRESH_SECONDS:
            return
        self.checked_at = time.monotonic()
        storage = s3_client()
        try:
            metadata = json.loads(
                storage.get_object(Bucket=settings.s3_bucket, Key="ml/active/active.json")["Body"].read()
            )
        except Exception:
            return
        if self.active and self.active.metadata == metadata:
            return
        model_path = MODEL_DIR / f"{metadata['run_id']}.onnx"
        artifact_key = metadata.get("model_key", "ml/active/model.onnx")
        storage.download_file(settings.s3_bucket, artifact_key, str(model_path))
        session = ort.InferenceSession(str(model_path), providers=["CPUExecutionProvider"])
        self.active = LoadedModel(session, metadata)


registry = ModelRegistry()


def refresh_model() -> None:
    registry.refresh()
