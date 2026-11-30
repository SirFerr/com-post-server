from io import BytesIO

from fastapi.testclient import TestClient
from PIL import Image

from ml_runtime import api


def test_analysis_metrics_report_requests_and_duration(monkeypatch):
    jpeg = BytesIO()
    Image.new("RGB", (8, 8)).save(jpeg, format="JPEG")
    monkeypatch.setattr(api, "trained_prediction", lambda _: {"status": "LIKELY_VALID"})
    monkeypatch.setattr(api, "read_photo", lambda key: jpeg.getvalue() if key == "valid.jpg" else b"invalid")

    with TestClient(api.app) as client:
        before = dict(line.rsplit(" ", 1) for line in client.get("/metrics").text.splitlines() if not line.startswith("#"))
        assert client.post("/analyze", json={"photo_key": "valid.jpg"}).status_code == 200
        assert client.post("/analyze", json={"photo_key": "broken.jpg"}).status_code == 422
        after = dict(line.rsplit(" ", 1) for line in client.get("/metrics").text.splitlines() if not line.startswith("#"))

    for result in ("LIKELY_VALID", "ERROR"):
        name = f'compost_ml_analysis_results_total{{result="{result}"}}'
        assert int(after[name]) == int(before[name]) + 1
    for name in ("compost_ml_analysis_duration_seconds_count", 'compost_ml_analysis_duration_seconds_bucket{le="+Inf"}'):
        assert int(after[name]) == int(before[name]) + 2
    assert float(after["compost_ml_analysis_duration_seconds_sum"]) > float(before["compost_ml_analysis_duration_seconds_sum"])
