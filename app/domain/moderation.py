from datetime import datetime, timezone

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..models import AccessSession, Review, ScoreTransaction, User, Violation
from .scores import locked_score

AUTOMATIC_BAN_REASON = "Three active composting violations"


def apply_violation(db: Session, review: Review, session: AccessSession, reason: str, *, reactivate: bool = False) -> None:
    existing = db.scalar(select(Violation).where(Violation.review_id == review.id))
    if not existing:
        db.add(Violation(
            user_id=session.user_id,
            review_id=review.id,
            reason=reason,
            created_by=review.reviewed_by,
        ))
    elif reactivate and not existing.is_active:
        existing.is_active = True
        existing.resolved_at = None
        existing.resolved_by = None
        existing.created_by = review.reviewed_by
    db.flush()
    user = db.get(User, session.user_id)
    if not user.is_blocked and active_violation_count(db, session.user_id) >= 3:
        user.is_blocked = True
        user.ban_reason = AUTOMATIC_BAN_REASON


def active_violation_count(db: Session, user_id: str) -> int:
    return db.scalar(
        select(func.count(Violation.id)).where(
            Violation.user_id == user_id,
            Violation.is_active.is_(True),
        )
    ) or 0


def resolve_violation(db: Session, violation: Violation, actor: User, user: User) -> int:
    violation.is_active = False
    violation.resolved_by = actor.id
    violation.resolved_at = datetime.now(timezone.utc)
    db.flush()
    remaining = active_violation_count(db, user.id)
    if user.ban_reason == AUTOMATIC_BAN_REASON and remaining < 3:
        user.is_blocked = False
        user.ban_reason = None
        user.ban_until = None
    return remaining


def resolve_stored_violation(db: Session, violation: Violation, actor: User) -> int:
    # Match the lock order used when an appeal updates the same records.
    user = db.get(User, violation.user_id, with_for_update=True, populate_existing=True)
    db.refresh(violation, with_for_update=True)
    return resolve_violation(db, violation, actor, user)


def reward_review(db: Session, session: AccessSession, approved: bool) -> int:
    score = locked_score(db, session.user_id)
    score.total_uploads += 1
    if approved:
        score.valid_uploads += 1
        score.points += 10
        amount, reason = 10, "Загрузка одобрена"
    else:
        previous = score.points
        score.points -= min(15, max(0, score.points))
        amount, reason = score.points - previous, "Загрузка отклонена"
    db.flush()
    review_id = db.scalar(select(Review.id).where(Review.session_id == session.id))
    db.add(ScoreTransaction(
        user_id=session.user_id,
        amount=amount,
        balance_after=score.points,
        reason=reason,
        review_id=review_id,
    ))
    return amount
