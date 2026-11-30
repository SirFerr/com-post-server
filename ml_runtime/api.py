import io
import logging
from time import perf_counter
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException
from fastapi.responses import PlainTextResponse
from PIL import Image
from pydantic import BaseModel, Field

from ml_runtime.inference import heuristic_prediction, trained_prediction
from ml_runtime.metrics import analysis_metrics, record_analysis
from ml_runtime.registry import registry
from ml_runtime.storage import read_photo
from app.config import get_settings
from app.observability import ObservabilityMiddleware, metrics_text

@asynccontextmanager
async def lifespan(_app: FastAPI):
    if get_settings().ml_candidate_dir is not None:
        registry.refresh()
    yield


app = FastAPI(title="ComPost contamination detector", lifespan=lifespan)
app.add_middleware(ObservabilityMiddleware)


@app.get("/metrics", response_class=PlainTextResponse)
def metrics():
    return metrics_text() + analysis_metrics()


class AnalyzeRequest(BaseModel):
    photo_key: str = Field(min_length=1, max_length=512)


@app.get("/health")
def health():
    registry.refresh()
    active = registry.active
    candidate = active.candidate_report if active is not None else None
    return {
        "status": "ok",
        "model": active.name if active is not None else registry.model_name,
        "trained_model_active": active is not None,
        "experimental": candidate is not None,
    }


@app.post("/analyze")
def analyze(request: AnalyzeRequest):
    started = perf_counter()
    outcome = "ERROR"
    try:
        with Image.open(io.BytesIO(read_photo(request.photo_key))) as image:
            if image.width * image.height > get_settings().max_image_pixels:
                raise ValueError("Image resolution exceeds the allowed limit")
            prediction = trained_prediction(image) or heuristic_prediction(image)
            outcome = prediction["status"]
            return prediction
    except Exception as exc:
        logging.getLogger(__name__).exception("Image analysis failed")
        raise HTTPException(422, "Cannot analyze image") from exc
    finally:
        record_analysis(outcome, perf_counter() - started)
