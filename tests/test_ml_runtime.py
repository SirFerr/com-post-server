from types import SimpleNamespace

import numpy as np
from PIL import Image

from ml_runtime.candidate import CandidateReport
from ml_runtime.inference import heuristic_prediction, prediction_from_session
from ml_runtime.preprocessing import prepare


def test_prepare_returns_normalized_batched_chw_tensor():
    tensor = prepare(Image.new("RGB", (320, 160), (255, 0, 0)))

    assert tensor.shape == (1, 3, 640, 640)
    assert tensor.dtype == np.float32
    assert 0.0 <= float(tensor.min()) <= float(tensor.max()) <= 1.0


def test_experimental_candidate_defaults_to_v1_and_accepts_its_own_name():
    fields = dict(status="EXPERIMENTAL", production_eligible=False, onnx_verified=True,
                  onnx_sha256="0" * 64, image_size=640, confidence_threshold=0.09)
    assert CandidateReport(**fields).model_name == "compost-rt-detr-v1"
    assert CandidateReport(**fields, model_name="compost-rt-detr-v2").model_name == "compost-rt-detr-v2"


def test_blue_image_is_rejected_by_baseline_heuristic():
    result = heuristic_prediction(Image.new("RGB", (64, 64), (0, 0, 255)))

    assert result["status"] == "LIKELY_INVALID"
    assert result["violations"] == ["POSSIBLE_PLASTIC"]
    assert result["model"] == "color-heuristic-v1"

def test_onnx_prediction_uses_the_selected_model_threshold():
    session = SimpleNamespace(
        get_inputs=lambda: [SimpleNamespace(name="images")],
        run=lambda *_: [np.array([[[0, 0, 30, 30, 0.5, 0]]], dtype=np.float32)],
    )
    image = Image.new("RGB", (64, 64))

    low = prediction_from_session(image, session, confidence_threshold=0.4, model_name="trained-test")
    high = prediction_from_session(image, session, confidence_threshold=0.6, model_name="trained-test")

    assert low["status"] == "LIKELY_INVALID"
    assert high["status"] == "LIKELY_VALID"
    assert low["model"] == high["model"] == "trained-test"
