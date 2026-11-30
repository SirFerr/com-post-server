import re

from fastapi import APIRouter, Depends
from fastapi.responses import Response

from ..domain.media_client import demo_photo_preview
from ..domain.storage import photo_url
from ..models import Role, User
from ..security import web_current_user
from .security import require_role


router = APIRouter(prefix="/web", include_in_schema=False)


def photo_preview_url(key: str, *, original: str | None = None) -> str:
    if re.fullmatch(r"deposits/demo-tuw/[A-Za-z0-9_-]+\.jpg", key):
        return f"/web/storage/demo-preview/{key.rsplit('/', 1)[1]}"
    return original if original is not None else photo_url(key)


@router.get("/storage/demo-preview/{name}")
def storage_demo_preview(name: str, actor: User = Depends(web_current_user)):
    require_role(actor, Role.ADMIN, Role.ENGINEER, Role.MODERATOR)
    return Response(demo_photo_preview(name), media_type="image/png", headers={"Cache-Control": "private, no-cache"})
