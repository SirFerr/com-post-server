import json
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import onnxruntime as ort

from app.config import get_settings
from ml_runtime.storage import s3_client

MODEL_DIR = Path.home() / ".cache" / "compost" / "models"
MODEL_DIR.mkdir(parents=True, exist_ok=True)
MODEL_REFRESH_SECONDS = 30


@dataclass(frozen=True)
class LoadedModel:
    session: ort.InferenceSession
    metadata: dict[str, Any]

    @property
    def name(self) -> str:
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
        if time.monotonic() - self.checked_at < MODEL_REFRESH_SECONDS:
            return
        self.checked_at = time.monotonic()
        settings = get_settings()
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
