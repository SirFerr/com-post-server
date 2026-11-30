"""Photo object owner. The API and web processes use its private HTTP contract."""

import hmac
import io
import os
import re
import uuid

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError
from fastapi import Depends, FastAPI, File, Header, HTTPException, Query, UploadFile
from fastapi.responses import PlainTextResponse, Response
from PIL import Image, ImageChops, UnidentifiedImageError

from app.observability import ObservabilityMiddleware, metrics_text


app = FastAPI(title="ComPost media service")
app.add_middleware(ObservabilityMiddleware)


def _setting(name: str, default: str) -> str:
    return os.environ.get(name, default)


def _bucket() -> str:
    return _setting("S3_BUCKET", "compost-photos")


def _storage(public: bool = False):
    return boto3.client(
        "s3",
        endpoint_url=_setting("S3_PUBLIC_ENDPOINT" if public else "S3_ENDPOINT", "http://minio:9000"),
        aws_access_key_id=_setting("S3_ACCESS_KEY", "minioadmin"),
        aws_secret_access_key=_setting("S3_SECRET_KEY", "minioadmin"),
        config=Config(signature_version="s3v4", s3={"addressing_style": "path"}) if public else None,
    )


def _authorize(x_internal_token: str | None = Header(None)) -> None:
    expected = os.environ.get("MEDIA_INTERNAL_TOKEN")
    if not expected:
        raise HTTPException(503, "Media service token is not configured")
    if not x_internal_token or not hmac.compare_digest(x_internal_token, expected):
        raise HTTPException(403, "Forbidden")


private = [Depends(_authorize)]


def _validated_image(file: UploadFile) -> tuple[bytes, str]:
    maximum = int(_setting("MAX_PHOTO_BYTES", str(12 * 1024 * 1024)))
    payload = file.file.read(maximum + 1)
    if len(payload) > maximum:
        raise HTTPException(413, "Photo exceeds the allowed size")
    if len(payload) < 128:
        raise HTTPException(422, "Image is empty or corrupted")
    try:
        with Image.open(io.BytesIO(payload)) as image:
            image_format = image.format
            if image_format not in {"JPEG", "PNG", "WEBP"}:
                raise HTTPException(422, "Unsupported image format")
            if image.width * image.height > int(_setting("MAX_IMAGE_PIXELS", "40000000")):
                raise HTTPException(413, "Image resolution exceeds the allowed limit")
            image.verify()
    except Image.DecompressionBombError:
        raise HTTPException(413, "Image resolution exceeds the allowed limit") from None
    except (UnidentifiedImageError, OSError, ValueError):
        raise HTTPException(422, "Image is corrupted or unsupported") from None
    return payload, {"JPEG": "image/jpeg", "PNG": "image/png", "WEBP": "image/webp"}[image_format]


@app.get("/health")
def health():
    return {"status": "ok"}


@app.get("/metrics", response_class=PlainTextResponse)
def metrics():
    return metrics_text()


@app.get("/health/ready")
def ready():
    try:
        _storage().head_bucket(Bucket=_bucket())
    except Exception as exc:
        raise HTTPException(503, "Photo object store is unavailable") from exc
    return {"status": "ready"}


@app.post("/photos", dependencies=private, status_code=201)
def upload_photo(
    file: UploadFile = File(...),
    namespace: str = Query("deposits", max_length=160),
):
    if namespace != "deposits" and not re.fullmatch(r"engineering/[A-Za-z0-9_-]{1,128}", namespace):
        raise HTTPException(422, "Invalid photo namespace")
    payload, content_type = _validated_image(file)
    safe_name = re.sub(r"[^A-Za-z0-9._-]+", "-", file.filename or "photo.jpg").strip(".-") or "photo.jpg"
    key = f"{namespace}/{uuid.uuid4()}-{safe_name[:120]}"
    try:
        _storage().put_object(Bucket=_bucket(), Key=key, Body=payload, ContentType=content_type)
    except Exception as exc:
        raise HTTPException(503, "Photo object store is unavailable") from exc
    return {"key": key}


@app.get("/objects", dependencies=private)
def list_objects(
    prefix: str = Query("", max_length=256),
    filename: str = Query("", max_length=256),
    limit: int = Query(100, ge=1, le=200),
    cursor: str | None = Query(None, max_length=1024),
):
    needle = filename.strip().casefold()
    objects = []
    try:
        storage = _storage()
        # S3 only indexes full-key prefixes. Return a continuation even when a
        # bounded scan has yet to find a full page of name matches.
        for _ in range(12 if needle else 1):
            page = storage.list_objects_v2(
                Bucket=_bucket(), Prefix=prefix, MaxKeys=limit - len(objects),
                **({"ContinuationToken": cursor} if cursor else {}),
            )
            objects.extend(
                row for row in page.get("Contents", [])
                if not needle or needle in row["Key"].rsplit("/", 1)[-1].casefold()
            )
            cursor = page.get("NextContinuationToken")
            if not cursor or len(objects) == limit:
                break
    except Exception as exc:
        raise HTTPException(503, "Photo object store is unavailable") from exc
    return {
        "objects": [
            {
                "key": item["Key"],
                "size": item["Size"],
                "modified": item["LastModified"].isoformat() if hasattr(item["LastModified"], "isoformat") else item["LastModified"],
            }
            for item in objects
        ],
        "cursor": cursor,
    }


@app.get("/objects/metadata", dependencies=private)
def object_metadata(key: str = Query(..., min_length=1, max_length=512)):
    try:
        head = _storage().head_object(Bucket=_bucket(), Key=key)
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") in {"404", "NoSuchKey", "NotFound"}:
            raise HTTPException(404, "Storage object not found") from exc
        raise HTTPException(503, "Photo object store is unavailable") from exc
    except Exception as exc:
        raise HTTPException(503, "Photo object store is unavailable") from exc
    modified = head.get("LastModified")
    return {
        "key": key,
        "size": head.get("ContentLength", 0),
        "modified": modified.isoformat() if hasattr(modified, "isoformat") else modified,
        "content_type": head.get("ContentType", "application/octet-stream"),
        "etag": head.get("ETag", ""),
        "metadata": head.get("Metadata", {}),
    }


@app.get("/objects/url", dependencies=private)
def object_url(key: str = Query(..., min_length=1, max_length=512)):
    try:
        url = _storage(public=True).generate_presigned_url(
            "get_object", Params={"Bucket": _bucket(), "Key": key}, ExpiresIn=900,
        )
    except Exception as exc:
        raise HTTPException(503, "Photo URL is unavailable") from exc
    return {"url": url}


def _demo_preview(payload: bytes) -> bytes:
    with Image.open(io.BytesIO(payload)) as source:
        if source.width * source.height > 2_000_000:
            raise HTTPException(413, "Preview resolution exceeds the allowed limit")
        image = source.convert("RGB")
    # The TU Wien demo images include gray padding baked into the JPEG.
    padding = Image.new("RGB", image.size, (114, 114, 114))
    difference = ImageChops.difference(image, padding).point(lambda value: 255 if value > 4 else 0)
    bounds = difference.getbbox()
    preview = Image.new("RGB", image.size)
    if bounds:
        preview.paste(image.crop(bounds), bounds[:2])
    output = io.BytesIO()
    preview.save(output, format="PNG")
    return output.getvalue()


@app.get("/objects/demo-preview", dependencies=private)
def demo_photo_preview(name: str = Query(max_length=120, pattern=r"^[A-Za-z0-9_-]+\.jpg$")):
    try:
        result = _storage().get_object(Bucket=_bucket(), Key=f"deposits/demo-tuw/{name}")
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") in {"404", "NoSuchKey", "NotFound"}:
            raise HTTPException(404, "Storage object not found") from exc
        raise HTTPException(503, "Photo object store is unavailable") from exc
    with result["Body"] as body:
        payload = body.read(2_000_001)
    if len(payload) > 2_000_000:
        raise HTTPException(413, "Preview source exceeds the allowed size")
    try:
        preview = _demo_preview(payload)
    except (UnidentifiedImageError, Image.DecompressionBombError, ValueError, OSError) as exc:
        raise HTTPException(422, "Invalid image") from exc
    return Response(preview, media_type="image/png")
