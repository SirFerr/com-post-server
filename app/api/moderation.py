import json

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..database import get_db
from ..domain.moderation import resolve_stored_violation
from ..domain.reviews import completed_review, decide_review, recheck_review, review_needs_attention, review_queue_order
from ..models import AccessSession, Review, Role, User, Violation
from ..schemas import ModerateRequest
from ..security import require_roles
from ..services import audit, photo_url

router = APIRouter(prefix="/moderation")


def review_payload(db: Session, review: Review) -> dict:
    session = db.get(AccessSession, review.session_id)
    reviewer = db.get(User, review.reviewed_by) if review.reviewed_by else None
    return {
        "id": review.id,
        "session_id": review.session_id,
        "photo_url": photo_url(review.photo_key),
        "status": review.status,
        "ml_status": review.ml_status,
        "confidence": review.ml_confidence,
        "ml_violations": json.loads(review.ml_violations),
        "annotations": json.loads(review.annotations or "[]"),
        "created_at": review.created_at,
        "reviewed_at": review.reviewed_at,
        "comment": review.comment,
        "violation_reason": review.violation_reason,
        "appeal_status": review.appeal_status,
        "appeal_reason": review.appeal_reason,
        "appeal_response": review.appeal_response,
        "appeal_submitted_at": review.appeal_submitted_at,
        "reviewer_name": (reviewer.full_name or reviewer.email) if reviewer else None,
        "user_name": session.user.full_name or session.user.email,
        "user_email": session.user.email,
        "composter_id": session.composter.id,
        "composter_name": session.composter.name,
    }


@router.get("/reviews")
def pending_reviews(db: Session = Depends(get_db), _: User = Depends(require_roles(Role.MODERATOR, Role.ADMIN))):
    reviews = db.scalars(select(Review).where(review_needs_attention()).order_by(review_queue_order())).all()
    return [review_payload(db, review) for review in reviews]


@router.get("/history")
def moderation_history(db: Session = Depends(get_db), _: User = Depends(require_roles(Role.MODERATOR, Role.ADMIN))):
    reviews = db.scalars(
        select(Review)
        .where(completed_review())
        .order_by(func.coalesce(Review.appeal_resolved_at, Review.reviewed_at, Review.created_at).desc())
        .limit(200)
    ).all()
    return [review_payload(db, review) for review in reviews]


@router.post("/reviews/{review_id}")
def moderate(review_id: str, data: ModerateRequest, db: Session = Depends(get_db), moderator: User = Depends(require_roles(Role.MODERATOR, Role.ADMIN))):
    annotations = data.annotations if "annotations" in data.model_fields_set else None
    return decide_review(db, moderator, review_id, approved=data.approved,
                         create_incident=data.create_incident, incident_kind=data.incident_kind,
                         comment=data.comment, annotations=annotations)


@router.post("/reviews/{review_id}/appeal")
def review_appeal(review_id: str, data: ModerateRequest, db: Session = Depends(get_db), moderator: User = Depends(require_roles(Role.MODERATOR, Role.ADMIN))):
    if data.create_incident:
        raise HTTPException(422, "Создайте технический инцидент отдельно")
    annotations = data.annotations if "annotations" in data.model_fields_set else None
    return recheck_review(
        db, moderator, review_id, approved=data.approved, annotations=annotations, response_comment=data.comment,
    )


@router.post("/violations/{violation_id}/cancel")
def cancel_violation(violation_id: str, db: Session = Depends(get_db), moderator: User = Depends(require_roles(Role.MODERATOR, Role.ADMIN))):
    violation = db.get(Violation, violation_id)
    if not violation:
        raise HTTPException(404, "Violation not found")
    resolve_stored_violation(db, violation, moderator)
    audit(db, moderator, "violation", violation.id, "VIOLATION_CANCELLED")
    db.commit()
    return {"status": "cancelled"}
