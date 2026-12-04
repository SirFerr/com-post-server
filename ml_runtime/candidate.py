import hashlib
from pathlib import Path
from typing import Literal

import onnxruntime as ort
from pydantic import BaseModel, Field


class CandidateReport(BaseModel):
    model_name: str = Field(default="compost-rt-detr-v1", pattern=r"^[a-z0-9][a-z0-9-]{0,63}$")
    status: Literal["EXPERIMENTAL"]
    production_eligible: Literal[False]
    onnx_verified: Literal[True]
    onnx_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    image_size: Literal[640]
    confidence_threshold: float = Field(gt=0, lt=1)


def load_candidate(directory: Path) -> tuple[ort.InferenceSession, CandidateReport]:
    report = CandidateReport.model_validate_json((directory / "report.json").read_text(encoding="utf-8"))
    model = (directory / "model.onnx").read_bytes()
    if hashlib.sha256(model).hexdigest() != report.onnx_sha256:
        raise ValueError("Candidate model SHA-256 does not match report.json")
    options = ort.SessionOptions()
    options.intra_op_num_threads = 2
    session = ort.InferenceSession(model, sess_options=options, providers=["CPUExecutionProvider"])
    return session, report
