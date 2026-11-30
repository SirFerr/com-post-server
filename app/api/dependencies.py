from datetime import datetime, timezone

from fastapi import HTTPException
from sqlalchemy import update
from sqlalchemy.orm import Session

from ..models import User
from ..services import audit


def refresh_expired_ban(user: User, db: Session) -> None:
    if not user.is_blocked or not user.ban_until:
        return
    ban_until = user.ban_until
    if ban_until.tzinfo is None:
        ban_until = ban_until.replace(tzinfo=timezone.utc)
    if ban_until <= datetime.now(timezone.utc):
        changed = db.execute(
            update(User).where(User.id == user.id, User.is_blocked.is_(True), User.ban_until == user.ban_until)
            .values(is_blocked=False, ban_reason=None, ban_until=None)
        )
        if changed.rowcount:
            audit(db, None, "user", user.id, "USER_BAN_EXPIRED")
            db.commit()
        else:
            db.refresh(user)


def require_container_access(user: User, db: Session) -> None:
    refresh_expired_ban(user, db)
    if user.is_blocked:
        raise HTTPException(403, "User is blocked")
