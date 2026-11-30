"""One transaction for API and web moderation decisions."""
import json
from datetime import datetime, timezone
from math import isclose

from fastapi import HTTPException
from sqlalchemy import func, or_, select, update
from sqlalchemy.orm import Session

from ..models import AccessSession, MLReviewAnnotation, Review, ReviewStatus, ScoreTransaction, User, Violation
from .audit import audit
from .incidents import create_moderation_incident
from .moderation import apply_violation, resolve_violation, reward_review
from .scores import locked_score


def review_needs_attention():
    return or_(Review.status == ReviewStatus.PENDING, Review.appeal_status == "PENDING")


def completed_review():
    return (Review.status != ReviewStatus.PENDING) & or_(Review.appeal_status.is_(None), Review.appeal_status != "PENDING")


def review_queue_order():
    return func.coalesce(Review.appeal_submitted_at, Review.created_at)


def submit_appeal(db: Session, user: User, session_id: str, reason: str):
    review = db.scalar(
        select(Review).join(AccessSession, AccessSession.id == Review.session_id)
        .where(Review.session_id == session_id, AccessSession.user_id == user.id)
        .with_for_update(of=Review)
    )
    if not review:
        raise HTTPException(404, "Закладка не найдена")
    if review.status == ReviewStatus.PENDING:
        raise HTTPException(409, "Закладка ещё не проверена")
    changed = db.execute(
        update(Review).where(Review.id == review.id, Review.appeal_status.is_(None))
        .values(appeal_status="PENDING", appeal_reason=reason, appeal_submitted_at=datetime.now(timezone.utc))
    )
    if not changed.rowcount:
        raise HTTPException(409, "По этой закладке уже подана апелляция")
    audit(db, user, "review", review.id, "REVIEW_APPEALED")
    db.commit()
    return {"appeal_status": "PENDING"}


def decide_review(db: Session, actor: User, review_id: str, *, approved: bool,
                  create_incident: bool = False, incident_kind: str | None = None,
                  comment: str | None = None, annotations: list | None = None):
    review = db.scalar(select(Review).where(Review.id == review_id).with_for_update())
    if not review:
        raise HTTPException(404, "Review not found")
    if review.status != ReviewStatus.PENDING:
        return {"status": review.status}
    if create_incident and not approved:
        raise HTTPException(422, "An incident cannot be combined with a contamination rejection")
    review.status = ReviewStatus.APPROVED if approved else ReviewStatus.REJECTED
    comment = (comment or "").strip()
    review.comment = (comment or None) if create_incident else (None if approved else "Обнаружено загрязнение")
    if annotations is not None:
        review.annotations = json.dumps(annotations, ensure_ascii=False)
    review.reviewed_by = actor.id
    review.reviewed_at = datetime.now(timezone.utc)
    session = db.get(AccessSession, review.session_id)
    user = db.scalar(select(User).where(User.id == session.user_id).with_for_update().execution_options(populate_existing=True))
    if create_incident:
        try:
            incident = create_moderation_incident(db, actor, session.composter_id, incident_kind, comment, review.id, review.photo_key)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        if incident is None:
            raise HTTPException(422, "Incident type is required")
    was_blocked = user.is_blocked
    if not approved:
        review.violation_reason = "CONTAMINATION"
        apply_violation(db, review, session, review.violation_reason)
        if not was_blocked and user.is_blocked:
            audit(db, actor, "user", user.id, "USER_AUTO_BLOCKED", {"review_id": review.id})
    review.decision_points = reward_review(db, session, approved)
    audit(db, actor, "review", review.id, "REVIEW_APPROVED" if approved else "REVIEW_REJECTED")
    db.commit()
    return {"status": review.status}


def _adjust_decision_points(db: Session, actor: User, user: User, review: Review, *, approved: bool) -> None:
    previous_effect = review.decision_points
    if previous_effect is None:
        previous_effect = db.scalar(
            select(ScoreTransaction.amount).where(ScoreTransaction.review_id == review.id)
            .order_by(ScoreTransaction.created_at, ScoreTransaction.id).limit(1)
        )
    if previous_effect is None:
        previous_effect = 0 if approved else 10
    score = locked_score(db, user.id)
    score.valid_uploads = max(0, score.valid_uploads + (1 if approved else -1))
    delta = max(-max(0, score.points), (10 if approved else -15) - previous_effect)
    score.points += delta
    review.decision_points = previous_effect + delta
    db.add(ScoreTransaction(
        user_id=user.id, amount=delta, balance_after=score.points,
        reason="Пересмотр решения", review_id=review.id, actor_id=actor.id,
    ))


def _same_annotations(old_boxes: list, new_boxes: list) -> bool:
    if len(old_boxes) != len(new_boxes):
        return False
    # Web clients round coordinates and Android stores them as floats.
    return all(
        (old.get("label") or "contamination") == (new.get("label") or "contamination")
        and all(isclose(float(old[key]), float(new[key]), rel_tol=0, abs_tol=1e-6) for key in ("x", "y", "width", "height"))
        for old, new in zip(old_boxes, new_boxes, strict=True)
    )


def recheck_review(
    db: Session, actor: User, review_id: str, *, approved: bool,
    annotations: list | None = None, administrator_override: bool = False,
    expected_status: ReviewStatus | None = None, response_comment: str | None = None,
):
    review = db.scalar(select(Review).where(Review.id == review_id).with_for_update())
    if not review:
        raise HTTPException(404, "Закладка не найдена")
    if review.status == ReviewStatus.PENDING:
        raise HTTPException(409, "Закладка ещё не проверена")
    if expected_status is not None and review.status != expected_status:
        raise HTTPException(409, "Решение уже изменилось. Обновите страницу")
    open_appeal = review.appeal_status == "PENDING"
    if not administrator_override and not open_appeal:
        raise HTTPException(409, "Апелляция уже рассмотрена или не подавалась")
    response_comment = (response_comment or "").strip()
    if len(response_comment) > 1000:
        raise HTTPException(422, "Ответ на апелляцию должен содержать не более 1000 символов")

    previous_status = review.status
    new_status = ReviewStatus.APPROVED if approved else ReviewStatus.REJECTED
    status_changed = new_status != previous_status
    previous_annotations = json.loads(review.annotations or "[]")
    new_annotations = [] if approved else (previous_annotations if annotations is None else annotations)
    changed = status_changed or not _same_annotations(previous_annotations, new_annotations)
    now = datetime.now(timezone.utc)
    if changed:
        review.status = new_status
        review.reviewed_at = now
        review.reviewed_by = actor.id
        review.annotations = json.dumps(new_annotations, ensure_ascii=False)
        ml_override = db.get(MLReviewAnnotation, review.id)
        if ml_override:
            db.delete(ml_override)
    if status_changed:
        session = db.get(AccessSession, review.session_id)
        user = db.scalar(
            select(User).where(User.id == session.user_id).with_for_update().execution_options(populate_existing=True)
        )
        review.violation_reason = None if approved else "CONTAMINATION"
        review.comment = None if approved else "Обнаружено загрязнение"
        was_blocked = user.is_blocked
        if approved:
            violation = db.scalar(select(Violation).where(Violation.review_id == review.id).with_for_update())
            if violation and violation.is_active:
                resolve_violation(db, violation, actor, user)
        elif user.deleted_at is None:
            apply_violation(db, review, session, review.violation_reason, reactivate=True)
        if was_blocked != user.is_blocked:
            action = "USER_AUTO_BLOCKED" if user.is_blocked else "USER_AUTO_UNBLOCKED"
            audit(db, actor, "user", user.id, action, {"review_id": review.id})
        if user.deleted_at is None:
            _adjust_decision_points(db, actor, user, review, approved=approved)
    if open_appeal:
        review.appeal_status = "CHANGED" if changed else "UPHELD"
        review.appeal_response = response_comment or None
        review.appeal_resolved_at = now
    action = "REVIEW_OVERRIDDEN" if administrator_override else "REVIEW_APPEAL_RESOLVED"
    audit(db, actor, "review", review.id, action, {
        "previous_status": previous_status.value, "status": new_status.value,
        "appeal_status": review.appeal_status if open_appeal else None,
    })
    db.commit()
    return {"status": review.status, "appeal_status": review.appeal_status}
