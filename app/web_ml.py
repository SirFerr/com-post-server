import json
from datetime import datetime, timezone

import boto3
import httpx
from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import RedirectResponse, Response
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .config import get_settings
from .database import get_db
from .domain.ml import MLTestCounts
from .ml_dataset import freeze_dataset_version, training_readiness
from .models import (
    AccessSession, Composter, DatasetVersion, MLDatasetPhotoArchive, MLDatasetSample,
    MLDatasetSampleArchive, MLReviewAnnotation, ModelTrainingRun, Review, ReviewStatus, Role, User,
)
from .security import verify_password, web_current_user
from .services import audit, photo_url, store_photo
from .web import templates
from .web_support.security import csrf, require_role, web_csrf_token
from .web_support.storage import normalized_annotations

router = APIRouter(prefix="/web", include_in_schema=False)


def page_context(request: Request, actor: User, **values) -> dict:
    return {"actor": actor, "csrf_token": web_csrf_token(request), **values}


def active_model_test(db: Session, service_status: dict) -> MLTestCounts | None:
    if service_status.get("status") != "ok":
        return None
    try:
        if service_status.get("experimental"):
            return MLTestCounts.model_validate(service_status.get("test_counts"))
        prefix = "trained-"
        model = service_status.get("model")
        if not isinstance(model, str) or not model.startswith(prefix):
            return None
        run = db.get(ModelTrainingRun, model.removeprefix(prefix))
        report = json.loads(run.metrics or "{}") if run else None
        metrics = report.get("image_metrics") if isinstance(report, dict) else None
        if not isinstance(metrics, dict) or metrics.get("split") != "test":
            return None
        contaminated = metrics["contaminated_images"]
        clean = metrics["clean_images"]
        return MLTestCounts(
            contaminated=contaminated,
            clean=clean,
            detected=round(contaminated * metrics["contamination_image_recall"]),
            false_alarms=round(clean * metrics["clean_image_false_positive_rate"]),
        )
    except (KeyError, TypeError, ValueError, OverflowError):
        return None


@router.get("/ml")
def ml_page(request: Request, db: Session = Depends(get_db), actor: User = Depends(web_current_user)):
    require_role(actor, Role.ADMIN)
    versions = list(db.scalars(select(DatasetVersion).order_by(DatasetVersion.version.desc())).all())
    version_readiness = [
        {"version": row, "readiness": training_readiness(json.loads(row.manifest))}
        for row in versions
    ]
    runs = list(db.scalars(select(ModelTrainingRun).order_by(ModelTrainingRun.created_at.desc()).limit(20)).all())
    deployable_versions = {item["version"].version for item in version_readiness if item["readiness"]["deployable"]}
    publishable_run_ids = {
        run.id for run in runs
        if run.status == "PASSED" and run.artifact_prefix and run.dataset_version in deployable_versions
        and json.loads(run.metrics or "{}").get("production_eligible")
    }
    try:
        response = httpx.get(f"{get_settings().ml_service_url.rstrip('/')}/health", timeout=0.35, trust_env=False)
        response.raise_for_status()
        service_status = response.json()
        if not isinstance(service_status, dict):
            raise ValueError("Unexpected ML health response")
    except (httpx.HTTPError, ValueError):
        service_status = {"status": "offline", "model": "недоступен"}
    return templates.TemplateResponse(
        request,
        "ml.html",
        page_context(
            request,
            actor,
            versions=version_readiness,
            training_in_progress=any(run.status in {"QUEUED", "RUNNING"} for run in runs),
            runs=runs,
            publishable_run_ids=publishable_run_ids,
            service_status=service_status,
            model_test=active_model_test(db, service_status),
        ),
    )


@router.get("/ml/dataset-create")
def create_dataset_page(request: Request, db: Session = Depends(get_db), actor: User = Depends(web_current_user)):
    require_role(actor, Role.ADMIN)
    versions = list(db.scalars(select(DatasetVersion).order_by(DatasetVersion.version.desc())).all())
    sample_usage: dict[str, list[int]] = {}
    for version in versions:
        for version_sample in json.loads(version.manifest).get("samples", []):
            identifier = str(version_sample.get("review_id", ""))
            if identifier and not identifier.startswith(("manual:", "review:")):
                identifier = f"review:{identifier}"
            if identifier:
                sample_usage.setdefault(identifier, []).append(version.version)
    trained_versions = set(db.scalars(select(ModelTrainingRun.dataset_version).where(
        ModelTrainingRun.status.in_(["PASSED", "REJECTED", "DEPLOYED"]),
    )))

    archived_ids = set(db.scalars(select(MLDatasetPhotoArchive.source_key)).all())
    archived_ids |= {f"manual:{value}" for value in db.scalars(select(MLDatasetSampleArchive.sample_id)).all()}
    rows = []
    for sample in db.scalars(select(MLDatasetSample).order_by(MLDatasetSample.created_at.desc())).all():
        source_key = f"manual:{sample.id}"
        rows.append({
            "id": source_key,
            "photo_url": photo_url(sample.photo_key),
            "label": sample.label,
            "annotations": normalized_annotations(sample.annotations),
            "source_type": "manual",
            "source": f"Ручная загрузка · {sample.source_group}",
            "created_at": sample.created_at,
            "used_versions": sample_usage.get(source_key, []),
            "archived": source_key in archived_ids,
        })

    reviewed = list(db.execute(
        select(Review, AccessSession, MLReviewAnnotation.annotations)
        .join(AccessSession, Review.session_id == AccessSession.id)
        .outerjoin(MLReviewAnnotation, Review.id == MLReviewAnnotation.review_id)
        .where(Review.status != ReviewStatus.PENDING)
        .order_by(func.coalesce(Review.reviewed_at, Review.created_at).desc())
    ).all())
    composter_ids = {session.composter_id for _, session, _ in reviewed}
    composters = {row.id: row for row in db.scalars(select(Composter).where(Composter.id.in_(composter_ids))).all()} if composter_ids else {}
    for review, session, corrected in reviewed:
        source_key = f"review:{review.id}"
        composter = composters.get(session.composter_id)
        rejected = review.status == ReviewStatus.REJECTED
        rows.append({
            "id": source_key,
            "photo_url": photo_url(review.photo_key),
            "label": "CONTAMINATION" if rejected else "CLEAN",
            "annotations": normalized_annotations(corrected if rejected and corrected is not None else review.annotations),
            "editable_review_id": review.id if rejected and source_key not in archived_ids else None,
            "source_type": "moderated",
            "source": f"Модерация · {composter.name if composter else session.composter_id}",
            "created_at": review.reviewed_at or review.created_at,
            "used_versions": sample_usage.get(source_key, []),
            "archived": source_key in archived_ids,
        })
    rows.sort(key=lambda row: row["created_at"].isoformat() if row["created_at"] else "", reverse=True)
    for row in rows:
        row["trained"] = not trained_versions.isdisjoint(row["used_versions"])
    return templates.TemplateResponse(
        request,
        "ml_dataset_create.html",
        page_context(
            request,
            actor,
            ml_samples=rows,
            unused_samples=sum(not row["archived"] and not row["used_versions"] for row in rows),
        ),
    )


@router.post("/ml/reviews/{review_id}/annotations")
def edit_review_annotations(
    request: Request,
    review_id: str,
    annotations: str = Form(),
    csrf_token: str = Form(),
    db: Session = Depends(get_db),
    actor: User = Depends(web_current_user),
):
    csrf(request, csrf_token)
    require_role(actor, Role.ADMIN)
    review = db.get(Review, review_id, with_for_update=True)
    if not review or review.status != ReviewStatus.REJECTED or db.get(MLDatasetPhotoArchive, f"review:{review_id}"):
        raise HTTPException(404, "Фото недоступно для разметки")
    boxes = normalized_annotations(annotations)
    if not boxes:
        raise HTTPException(422, "Отметьте хотя бы одно загрязнение")
    db.merge(MLReviewAnnotation(
        review_id=review_id, annotations=json.dumps(boxes, ensure_ascii=False), updated_by=actor.id,
    ))
    audit(db, actor, "review", review_id, "ML_ANNOTATIONS_UPDATED", {"boxes": len(boxes)})
    db.commit()
    return {"boxes": boxes}


@router.post("/ml/samples")
def upload_ml_sample_page(
    request: Request,
    file: UploadFile = File(),
    label: str = Form(),
    annotations: str = Form("[]"),
    source_group: str = Form("manual"),
    csrf_token: str = Form(),
    db: Session = Depends(get_db),
    actor: User = Depends(web_current_user),
):
    csrf(request, csrf_token)
    require_role(actor, Role.ADMIN)
    normalized_label = label.strip().upper()
    if normalized_label not in {"CLEAN", "CONTAMINATION"}:
        raise HTTPException(422, "Неизвестный класс ML-примера")
    boxes = normalized_annotations(annotations) if normalized_label == "CONTAMINATION" else []
    if normalized_label == "CONTAMINATION" and not boxes:
        raise HTTPException(422, "Для загрязнения отметьте хотя бы одну область")
    group = source_group.strip()[:120] or "manual"
    photo_key = store_photo(file)
    sample = MLDatasetSample(
        photo_key=photo_key,
        label=normalized_label,
        annotations=json.dumps(boxes, ensure_ascii=False),
        source_group=group,
        created_by=actor.id,
    )
    db.add(sample)
    db.flush()
    audit(db, actor, "ml_sample", sample.id, "ML_SAMPLE_UPLOADED", {"label": normalized_label, "boxes": len(boxes), "source_group": group})
    db.commit()
    return RedirectResponse("/web/ml/dataset-create", 303)


@router.post("/ml/samples/archive")
def archive_ml_samples_page(
    request: Request,
    sample_ids: list[str] = Form(default=[]),
    action: str = Form("archive"),
    csrf_token: str = Form(),
    db: Session = Depends(get_db),
    actor: User = Depends(web_current_user),
):
    csrf(request, csrf_token)
    require_role(actor, Role.ADMIN)
    identifiers = {value if ":" in value else f"manual:{value}" for value in sample_ids}
    if not identifiers:
        raise HTTPException(422, "Выберите хотя бы одно фото")
    manual_ids = {value.removeprefix("manual:") for value in identifiers if value.startswith("manual:")}
    review_ids = {value.removeprefix("review:") for value in identifiers if value.startswith("review:")}
    if len(manual_ids) + len(review_ids) != len(identifiers):
        raise HTTPException(422, "Неизвестный источник фотографии")
    samples = list(db.scalars(select(MLDatasetSample).where(MLDatasetSample.id.in_(manual_ids))).all()) if manual_ids else []
    reviews = list(db.scalars(select(Review).where(Review.id.in_(review_ids), Review.status != ReviewStatus.PENDING)).all()) if review_ids else []
    if len(samples) != len(manual_ids) or len(reviews) != len(review_ids):
        raise HTTPException(404, "Часть фотографий не найдена")
    archives = {row.source_key: row for row in db.scalars(select(MLDatasetPhotoArchive).where(MLDatasetPhotoArchive.source_key.in_(identifiers))).all()}
    if action == "archive":
        for identifier in identifiers:
            if identifier not in archives:
                db.add(MLDatasetPhotoArchive(source_key=identifier, archived_by=actor.id))
        audit(db, actor, "ml_sample", actor.id, "ML_SAMPLES_ARCHIVED", {"source_keys": sorted(identifiers)})
    elif action == "restore":
        for archive in archives.values():
            db.delete(archive)
        if manual_ids:
            for archive in db.scalars(select(MLDatasetSampleArchive).where(MLDatasetSampleArchive.sample_id.in_(manual_ids))).all():
                db.delete(archive)
        audit(db, actor, "ml_sample", actor.id, "ML_SAMPLES_RESTORED", {"source_keys": sorted(identifiers)})
    else:
        raise HTTPException(422, "Неизвестное действие")
    db.commit()
    return RedirectResponse("/web/ml/dataset-create", 303)


@router.post("/ml/datasets")
def freeze_dataset_page(
    request: Request,
    sample_ids: list[str] = Form(default=[]),
    csrf_token: str = Form(),
    db: Session = Depends(get_db),
    actor: User = Depends(web_current_user),
):
    csrf(request, csrf_token)
    require_role(actor, Role.ADMIN)
    try:
        row = freeze_dataset_version(db, actor.id, sample_ids)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    audit(db, actor, "dataset", row.id, "ML_DATASET_FROZEN", {"version": row.version})
    db.commit()
    return RedirectResponse("/web/ml", 303)


@router.get("/ml/datasets/{version}.json")
def download_dataset_page(
    version: int,
    db: Session = Depends(get_db),
    actor: User = Depends(web_current_user),
):
    require_role(actor, Role.ADMIN)
    row = db.scalar(select(DatasetVersion).where(DatasetVersion.version == version))
    if not row:
        raise HTTPException(404, "Версия датасета не найдена")
    return Response(
        row.manifest,
        media_type="application/json",
        headers={"Content-Disposition": f'attachment; filename="compost-dataset-v{version}.json"'},
    )


@router.post("/ml/train")
def queue_training_page(
    request: Request,
    dataset_version: int = Form(),
    csrf_token: str = Form(),
    db: Session = Depends(get_db),
    actor: User = Depends(web_current_user),
):
    csrf(request, csrf_token)
    require_role(actor, Role.ADMIN)
    dataset = db.scalar(select(DatasetVersion).where(DatasetVersion.version == dataset_version))
    if not dataset:
        raise HTTPException(404, "Версия датасета не найдена")
    active = db.scalar(
        select(ModelTrainingRun).where(ModelTrainingRun.status.in_(["QUEUED", "RUNNING"]))
    )
    if active:
        raise HTTPException(409, "Обучение уже поставлено в очередь")
    readiness = training_readiness(json.loads(dataset.manifest))
    if not readiness["privacy_safe"]:
        raise HTTPException(422, "Эта версия использует старую или небезопасную схему данных и запрещена для обучения")
    if not readiness["trainable"]:
        raise HTTPException(422, "Недостаточно данных даже для экспериментального обучения")
    run = ModelTrainingRun(dataset_version=dataset.version, requested_by=actor.id)
    db.add(run)
    db.flush()
    audit(db, actor, "ml_training", run.id, "ML_TRAINING_QUEUED", {"dataset_version": dataset.version})
    db.commit()
    return RedirectResponse("/web/ml", 303)


@router.post("/ml/runs/{run_id}/deploy")
def deploy_training_run_page(
    request: Request,
    run_id: str,
    csrf_token: str = Form(),
    password: str = Form(""),
    db: Session = Depends(get_db),
    actor: User = Depends(web_current_user),
):
    csrf(request, csrf_token)
    require_role(actor, Role.ADMIN)
    if not password or not verify_password(password, actor.password_hash):
        raise HTTPException(403, "Неверный пароль")
    run = db.get(ModelTrainingRun, run_id)
    if not run or run.status != "PASSED" or not run.artifact_prefix:
        raise HTTPException(409, "Кандидат не прошёл контроль качества")
    metrics = json.loads(run.metrics or "{}")
    dataset = db.scalar(select(DatasetVersion).where(DatasetVersion.version == run.dataset_version))
    readiness = training_readiness(json.loads(dataset.manifest)) if dataset else {"deployable": False}
    if not metrics.get("production_eligible") or not readiness["deployable"]:
        raise HTTPException(409, "Экспериментальную модель нельзя публиковать без независимой тестовой выборки")
    confidence_threshold = metrics.get("confidence_threshold", 0.35)
    if type(confidence_threshold) not in (int, float) or not 0 < confidence_threshold < 1:
        raise HTTPException(409, "Порог уверенности модели некорректен")
    client = boto3.client(
        "s3",
        endpoint_url=get_settings().s3_endpoint,
        aws_access_key_id=get_settings().s3_access_key,
        aws_secret_access_key=get_settings().s3_secret_key,
    )
    for name in ("model.onnx", "report.json"):
        client.copy_object(
            Bucket=get_settings().s3_bucket,
            CopySource={"Bucket": get_settings().s3_bucket, "Key": f"{run.artifact_prefix}/{name}"},
            Key=f"ml/active/{name}",
        )
    active = json.dumps(
        {
            "run_id": run.id, "dataset_version": run.dataset_version,
            "deployed_at": datetime.now(timezone.utc).isoformat(),
            "confidence_threshold": confidence_threshold,
            "model_key": f"{run.artifact_prefix}/model.onnx",
        },
        ensure_ascii=False,
    ).encode()
    client.put_object(
        Bucket=get_settings().s3_bucket,
        Key="ml/active/active.json",
        Body=active,
        ContentType="application/json",
    )
    run.deployed_at = datetime.now(timezone.utc)
    run.deployed_by = actor.id
    audit(db, actor, "ml_training", run.id, "ML_MODEL_DEPLOYED", {"dataset_version": run.dataset_version})
    db.commit()
    return RedirectResponse("/web/ml", 303)
