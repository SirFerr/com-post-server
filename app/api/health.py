"""Liveness, dependency readiness and internal metrics endpoints."""
import httpx
from datetime import datetime, timezone

import boto3
from botocore.config import Config
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, PlainTextResponse
from sqlalchemy import func, select, text

from ..config import get_settings
from ..database import SessionLocal
from ..observability import metrics_text
from ..models import ModelTrainingRun, OutboxEvent, Review, ReviewStatus, Role, User, WorkerHeartbeat

router = APIRouter()


@router.get("/health")
def health():
    return {"status": "ok"}


@router.get("/health/live")
def health_live():
    return {"status": "ok"}


@router.get("/health/ready")
def health_ready():
    settings = get_settings()
    checks = {}
    try:
        with SessionLocal() as db:
            db.execute(text("SELECT 1"))
        checks["database"] = "ok"
    except Exception:
        checks["database"] = "unavailable"
    for name, endpoint, key, secret, bucket in (
        ("firmware", settings.firmware_s3_endpoint, settings.firmware_s3_access_key, settings.firmware_s3_secret_key, settings.firmware_s3_bucket),
    ):
        try:
            boto3.client(
                "s3",
                endpoint_url=endpoint,
                aws_access_key_id=key,
                aws_secret_access_key=secret,
                config=Config(connect_timeout=1, read_timeout=2, retries={"max_attempts": 0}),
            ).head_bucket(Bucket=bucket)
            checks[name] = "ok"
        except Exception:
            checks[name] = "unavailable"
    for name, base_url, path in (
        ("ml", settings.ml_service_url, "/health"),
        ("photos", settings.media_service_url, "/health/ready"),
    ):
        try:
            with httpx.stream("GET", base_url.rstrip("/") + path, timeout=2, trust_env=False) as response:
                checks[name] = "ok" if response.status_code == 200 else "unavailable"
        except (httpx.HTTPError, httpx.InvalidURL):
            checks[name] = "unavailable"
    if any(value != "ok" for value in checks.values()):
        return JSONResponse({"status": "not_ready", "checks": checks}, status_code=503)
    return {"status": "ready", "checks": checks}


@router.get("/metrics", response_class=PlainTextResponse)
def metrics(request: Request):
    include_analytics = request.app.state.role in {"api", "combined"}
    with SessionLocal() as db:
        pending = db.scalar(select(func.count(OutboxEvent.id)).where(OutboxEvent.delivered_at.is_(None))) or 0
        statuses = db.execute(select(ModelTrainingRun.status, func.count(ModelTrainingRun.id)).group_by(ModelTrainingRun.status)).all()
        oldest_queued = db.scalar(select(func.min(ModelTrainingRun.created_at)).where(ModelTrainingRun.status == "QUEUED"))
        heartbeats = {row.name: row.last_seen_at for row in db.scalars(select(WorkerHeartbeat)).all()}
        if include_analytics:
            user_count = db.scalar(select(func.count(User.id)).where(User.role == Role.USER, User.deleted_at.is_(None))) or 0
            review_counts = dict(db.execute(
                select(Review.status, func.count(Review.id)).group_by(Review.status)
            ).all())
    if oldest_queued and oldest_queued.tzinfo is None:
        oldest_queued = oldest_queued.replace(tzinfo=timezone.utc)
    queued_age = max(0, (datetime.now(timezone.utc) - oldest_queued).total_seconds()) if oldest_queued else 0
    lines = [
        "# HELP compost_outbox_pending Undelivered integration events",
        "# TYPE compost_outbox_pending gauge",
        f"compost_outbox_pending {pending}",
        "# HELP compost_training_runs Training runs by status",
        "# TYPE compost_training_runs gauge",
    ]
    lines.extend(f'compost_training_runs{{status="{status}"}} {count}' for status, count in statuses)
    lines.extend([
        "# HELP compost_training_oldest_queued_seconds Age of oldest queued training run",
        "# TYPE compost_training_oldest_queued_seconds gauge",
        f"compost_training_oldest_queued_seconds {queued_age}",
        "# HELP compost_worker_last_seen_timestamp_seconds Last successful worker heartbeat as Unix time",
        "# TYPE compost_worker_last_seen_timestamp_seconds gauge",
    ])
    for name in ("ml-trainer", "telemetry-worker"):
        seen = heartbeats.get(name)
        if seen and seen.tzinfo is None:
            seen = seen.replace(tzinfo=timezone.utc)
        lines.append(f'compost_worker_last_seen_timestamp_seconds{{name="{name}"}} {seen.timestamp() if seen else 0}')
    if include_analytics:
        lines.extend([
            "# HELP compost_registered_users Current registered user accounts",
            "# TYPE compost_registered_users gauge",
            f"compost_registered_users {user_count}",
            "# HELP compost_review_count Current reviews by decision",
            "# TYPE compost_review_count gauge",
        ])
        lines.extend(f'compost_review_count{{status="{status.value}"}} {review_counts.get(status, 0)}' for status in ReviewStatus)
    return metrics_text() + "\n".join(lines) + "\n"
