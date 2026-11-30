from fastapi import APIRouter, Depends, Form, HTTPException, Query, Request
from fastapi.responses import RedirectResponse
from sqlalchemy.orm import Session

from .database import get_db
from .domain.accounts import set_user_role
from .domain.scores import adjust_user_score
from .models import Role, User, UserScore
from .security import verify_password, web_current_user
from .web import templates
from .web_support.security import csrf, require_role, web_csrf_token
from .web_support.users import ROLE_LABELS, user_search


router = APIRouter(prefix="/web", include_in_schema=False)


@router.get("/users")
def accounts_list(
    request: Request, q: str = Query(""), role_filter: str = Query("", alias="role"),
    page: int = Query(1, ge=1), db: Session = Depends(get_db), actor: User = Depends(web_current_user),
):
    require_role(actor, Role.ADMIN)
    query = user_search(q)
    if role_filter in ROLE_LABELS:
        query = query.where(User.role == Role(role_filter))
    rows = list(db.scalars(query.offset((page - 1) * 50).limit(51)).all())
    return templates.TemplateResponse(request, "accounts/list.html", {
        "actor": actor, "csrf_token": web_csrf_token(request), "users": rows[:50],
        "q": q, "role_filter": role_filter, "roles": ROLE_LABELS, "page": page, "has_next": len(rows) > 50,
    })


@router.get("/users/{user_id}")
def account_detail(
    request: Request, user_id: str, error: str = Query(""),
    db: Session = Depends(get_db), actor: User = Depends(web_current_user),
):
    require_role(actor, Role.ADMIN)
    user = db.get(User, user_id)
    if not user or user.deleted_at is not None:
        raise HTTPException(404, "Пользователь не найден")
    score = db.get(UserScore, user.id)
    return templates.TemplateResponse(request, "accounts/detail.html", {
        "actor": actor, "csrf_token": web_csrf_token(request), "user": user,
        "roles": ROLE_LABELS, "score": score, "error": error,
    })


@router.post("/users/{user_id}/role")
def change_role(
    request: Request, user_id: str, role: Role = Form(), current_password: str = Form(max_length=128),
    csrf_token: str = Form(), db: Session = Depends(get_db), actor: User = Depends(web_current_user),
):
    csrf(request, csrf_token)
    require_role(actor, Role.ADMIN)
    if not verify_password(current_password, actor.password_hash):
        return RedirectResponse(f"/web/users/{user_id}?error=password", 303)
    try:
        set_user_role(db, actor, user_id, role)
    except HTTPException as exc:
        if exc.status_code != 409:
            raise
        return RedirectResponse(f"/web/users/{user_id}?error=last-admin", 303)
    db.commit()
    destination = "/web/login" if user_id == actor.id and role != Role.ADMIN else f"/web/users/{user_id}"
    return RedirectResponse(destination, 303)


@router.post("/users/{user_id}/score")
def change_score(
    request: Request, user_id: str, amount: int = Form(ge=-10_000, le=10_000),
    reason: str = Form(max_length=255), current_password: str = Form(max_length=128),
    csrf_token: str = Form(), db: Session = Depends(get_db), actor: User = Depends(web_current_user),
):
    csrf(request, csrf_token)
    require_role(actor, Role.ADMIN)
    if not verify_password(current_password, actor.password_hash):
        return RedirectResponse(f"/web/users/{user_id}?error=password", 303)
    if len(reason.strip()) < 3:
        return RedirectResponse(f"/web/users/{user_id}?error=reason", 303)
    target = db.get(User, user_id, with_for_update=True, populate_existing=True)
    if not target or target.deleted_at is not None:
        raise HTTPException(404, "Пользователь не найден")
    adjust_user_score(db, actor, user_id, amount, reason.strip())
    db.commit()
    return RedirectResponse(f"/web/users/{user_id}", 303)
