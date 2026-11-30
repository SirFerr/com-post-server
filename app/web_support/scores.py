from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse
from sqlalchemy.orm import Session

from ..database import get_db
from ..domain.scores import adjust_user_score
from ..models import Role, User
from ..security import verify_password, web_current_user
from .security import csrf, require_role


router = APIRouter(prefix="/web", include_in_schema=False)


@router.post("/users/{user_id}/score")
def change_score(
    request: Request, user_id: str, amount: int = Form(ge=-10_000, le=10_000),
    reason: str = Form(max_length=255), current_password: str = Form(max_length=128),
    csrf_token: str = Form(), db: Session = Depends(get_db), actor: User = Depends(web_current_user),
):
    csrf(request, csrf_token)
    require_role(actor, Role.ADMIN)
    url = f"/web/users/{user_id}"
    if not verify_password(current_password, actor.password_hash):
        return RedirectResponse(f"{url}?score_error=password", 303)
    reason = reason.strip()
    if len(reason) < 3:
        return RedirectResponse(f"{url}?score_error=reason", 303)
    target = db.get(User, user_id, with_for_update=True, populate_existing=True)
    if not target or target.deleted_at is not None:
        raise HTTPException(404, "Пользователь не найден")
    adjust_user_score(db, actor, target.id, amount, reason)
    db.commit()
    return RedirectResponse(url, 303)
