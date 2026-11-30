from datetime import datetime, timezone

from fastapi import HTTPException
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from ..models import AuthSession, Role, User
from .audit import audit


def lock_active_administrators(db: Session) -> dict[str, User]:
    # Role changes and other access mutations take these locks in the same order.
    rows = db.scalars(
        select(User)
        .where(User.role == Role.ADMIN, User.is_blocked.is_(False), User.deleted_at.is_(None))
        .order_by(User.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    return {user.id: user for user in rows}


def _lock_access_target(db: Session, actor: User, user_id: str) -> tuple[User, dict[str, User]]:
    administrators = lock_active_administrators(db)
    if actor.id not in administrators:
        raise HTTPException(403, "Недостаточно прав")
    target = administrators.get(user_id) or db.get(User, user_id, with_for_update=True, populate_existing=True)
    if not target or target.deleted_at is not None:
        raise HTTPException(404, "Пользователь не найден")
    return target, administrators


def set_user_block(
    db: Session, actor: User, user_id: str, *, blocked: bool | None, reason: str | None, until: str | None,
) -> User:
    target, _ = _lock_access_target(db, actor, user_id)
    if blocked is None:
        return target
    if blocked and actor.id == target.id:
        raise HTTPException(409, "Нельзя заблокировать свою учётную запись")
    try:
        ban_until = datetime.fromisoformat(until) if blocked and until else None
    except ValueError:
        raise HTTPException(422, "Некорректная дата окончания блокировки") from None
    changed = blocked != target.is_blocked
    target.is_blocked = blocked
    target.ban_reason = ((reason or "").strip() or None) if blocked else None
    target.ban_until = ban_until
    if changed:
        target.token_version += 1
        action = "USER_BLOCKED" if blocked else "USER_UNBLOCKED"
        audit(db, actor, "user", target.id, action, {"reason": target.ban_reason})
    return target


def set_user_role(db: Session, actor: User, user_id: str, role: Role) -> User:
    target, administrators = _lock_access_target(db, actor, user_id)
    previous_role = target.role
    if previous_role == role:
        return target
    if target.id in administrators and len(administrators) == 1:
        raise HTTPException(409, "Нельзя снять роль у последнего активного администратора")
    target.role = role
    target.token_version += 1
    db.execute(
        update(AuthSession)
        .where(AuthSession.user_id == target.id, AuthSession.revoked_at.is_(None))
        .values(revoked_at=datetime.now(timezone.utc))
    )
    audit(db, actor, "user", target.id, "USER_ROLE_CHANGED", {"from": previous_role.value, "to": role.value})
    return target
