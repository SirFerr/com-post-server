import json

from sqlalchemy import select

from app.database import SessionLocal
from app.domain.moderation import AUTOMATIC_BAN_REASON
from app.models import AccessSession, AuditLog, Review, ReviewStatus, ScoreTransaction, SessionStatus, User, Violation
from tests.conftest import token


def seed_review(review_id):
    with SessionLocal() as db:
        db.add(AccessSession(id=review_id, user_id="user-1", composter_id="composter-1", status=SessionStatus.CLOSED))
        db.flush()
        db.add(Review(id=review_id, session_id=review_id, photo_key=f"deposits/{review_id}.jpg"))
        db.commit()


def test_moderation_uses_demo_photo_previews_in_queue_history_and_details(client):
    seed_review("demo-pending")
    seed_review("demo-completed")
    with SessionLocal() as db:
        db.get(Review, "demo-pending").photo_key = "deposits/demo-tuw/pending.jpg"
        completed = db.get(Review, "demo-completed")
        completed.photo_key = "deposits/demo-tuw/completed.jpg"
        completed.status = ReviewStatus.REJECTED
        db.commit()
    client.post("/web/login", data={"email": "moderator@example.com", "password": "Password1!"})
    queue = client.get("/web/moderation").text
    assert queue.count('src="/web/storage/demo-preview/pending.jpg"') == 2
    assert 'src="/web/storage/demo-preview/completed.jpg"' in queue
    assert 'src="/web/storage/demo-preview/completed.jpg"' in client.get("/web/deposits/demo-completed").text


def test_incidents_use_the_same_preview_as_moderation(client):
    seed_review("demo-incident")
    with SessionLocal() as db:
        review = db.get(Review, "demo-incident")
        review.photo_key = "deposits/demo-tuw/incident.jpg"
        review.status = ReviewStatus.REJECTED
        db.add(Violation(id="demo-violation", review_id=review.id, user_id="user-1", reason="CONTAMINATION"))
        db.commit()
    client.post("/web/login", data={"email": "moderator@example.com", "password": "Password1!"})
    preview = 'src="/web/storage/demo-preview/incident.jpg"'
    listing = client.get("/web/violations").text
    details = client.get("/web/violations/demo-violation").text
    assert preview in listing and preview in details
    assert "Загрязнение" in listing and "<h1>Загрязнение</h1>" in details


def test_analytics_redirects_admins_and_exports_review_counts(client, ml_client):
    seed_review("analytics-pending")
    seed_review("analytics-approved")
    with SessionLocal() as db:
        db.get(Review, "analytics-approved").status = ReviewStatus.APPROVED
        db.commit()
    metrics = client.get("/metrics").text
    assert "compost_registered_users 1" in metrics
    assert 'compost_review_count{status="PENDING"} 1' in metrics
    assert 'compost_review_count{status="APPROVED"} 1' in metrics
    assert 'compost_review_count{status="REJECTED"} 0' in metrics
    assert "compost_registered_users" not in ml_client.get("/metrics").text

    client.post("/web/login", data={"email": "moderator@example.com", "password": "Password1!"})
    assert client.get("/web/analytics", follow_redirects=False).status_code == 403
    client.post("/web/login", data={"email": "admin@example.com", "password": "Password1!"})
    response = client.get("/web/analytics", follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "http://localhost:3000/d/compost-analytics"


def test_deciding_without_applied_boxes_preserves_existing_annotations(client):
    seed_review("pending-draft")
    box = {"x": 0.12, "y": 0.25, "width": 0.25, "height": 0.25, "label": "contamination"}
    with SessionLocal() as db:
        db.get(Review, "pending-draft").annotations = json.dumps([box])
        db.commit()
    client.post("/web/login", data={"email": "moderator@example.com", "password": "Password1!"})
    assert client.post(
        "/web/reviews/pending-draft",
        data={"action": "CONTAMINATION", "csrf_token": client.cookies["compost_csrf"]}, follow_redirects=False,
    ).status_code == 303
    with SessionLocal() as db:
        assert json.loads(db.get(Review, "pending-draft").annotations) == [box]


def test_single_appeal_is_queued_and_reconciles_the_decision(client):
    user = {"Authorization": f"Bearer {token(client)}"}
    staff = {"Authorization": f"Bearer {token(client, 'moderator@example.com')}"}
    seed_review("appealed")
    submitted = {"reason": "На фото банановая кожура"}
    path = "/profile/deposits/appealed/appeal"
    assert client.post(path, headers=user, json=submitted).status_code == 409
    assert client.post(path, headers=staff, json=submitted).status_code == 404
    assert client.post("/moderation/reviews/appealed", headers=staff, json={"approved": False}).status_code == 200
    with SessionLocal() as db:
        depositor = db.get(User, "user-1")
        depositor.is_blocked = True
        depositor.ban_reason = AUTOMATIC_BAN_REASON
        db.commit()
    assert client.post(path, headers=user, json={"reason": " "}).status_code == 422
    assert client.post(path, headers=user, json=submitted).status_code == 201
    assert client.post(path, headers=user, json=submitted).status_code == 409
    pending = client.get("/moderation/reviews", headers=staff).json()
    assert pending[0]["appeal_status"] == "PENDING" and pending[0]["appeal_reason"] == submitted["reason"]
    assert client.get("/moderation/history", headers=staff).json() == []

    client.post("/web/login", data={"email": "moderator@example.com", "password": "Password1!"})
    queue = client.get("/web/moderation").text
    assert "Рассмотреть апелляцию" in queue
    assert submitted["reason"] in queue
    assert client.post(
        "/web/reviews/appealed/appeal",
        data={"action": "APPROVE", "csrf_token": client.cookies["compost_csrf"]}, follow_redirects=False,
    ).status_code == 303
    assert client.get("/moderation/reviews", headers=staff).json() == []
    assert client.get("/profile/deposits", headers=user).json()[0]["appeal_status"] == "CHANGED"
    assert client.post(path, headers=user, json=submitted).status_code == 409
    score = client.get("/profile/score", headers=user).json()
    assert (score["points"], score["total_uploads"], score["valid_uploads"]) == (10, 1, 1)
    with SessionLocal() as db:
        assert not db.get(User, "user-1").is_blocked
        assert not db.scalar(select(Violation).where(Violation.review_id == "appealed")).is_active
        assert db.scalar(select(AuditLog).where(AuditLog.action == "REVIEW_APPEAL_RESOLVED"))


def test_admin_override_requires_own_password_and_preserves_manual_block(client):
    seed_review("manual")
    staff = {"Authorization": f"Bearer {token(client, 'moderator@example.com')}"}
    assert client.post("/moderation/reviews/manual", headers=staff, json={"approved": False}).status_code == 200
    with SessionLocal() as db:
        depositor = db.get(User, "user-1")
        depositor.is_blocked = True
        depositor.ban_reason = "Manual block"
        db.commit()
    path = "/web/deposits/manual/decision"
    data = {"expected_status": "REJECTED", "current_password": "Password1!"}
    client.post("/web/login", data={"email": "moderator@example.com", "password": "Password1!"})
    assert client.post(path, data={**data, "csrf_token": client.cookies["compost_csrf"]}).status_code == 403
    client.post("/web/login", data={"email": "admin@example.com", "password": "Password1!"})
    data["csrf_token"] = client.cookies["compost_csrf"]
    assert "Изменить решение" in client.get("/web/deposits/manual").text
    failure = client.post(path, data={**data, "current_password": "incorrect"})
    assert "Неверный пароль" in failure.text
    assert client.post(path, data=data, follow_redirects=False).status_code == 303
    assert "Решение уже изменилось" in client.post(path, data=data).text
    with SessionLocal() as db:
        assert db.get(Review, "manual").status.value == "APPROVED"
        assert db.get(Review, "manual").appeal_status is None
        assert db.get(User, "user-1").ban_reason == "Manual block"
        assert db.get(User, "user-1").is_blocked
        ledger = db.scalars(select(ScoreTransaction).where(ScoreTransaction.review_id == "manual")).all()
        assert sorted(row.amount for row in ledger) == [0, 10]

def test_appeal_rejection_preserves_annotations_and_shows_reply(client):
    user = {"Authorization": f"Bearer {token(client)}"}
    staff = {"Authorization": f"Bearer {token(client, 'moderator@example.com')}"}
    seed_review("upheld")
    box = {"x": 0.123456789, "y": 0.25, "width": 0.25, "height": 0.25, "label": "contamination"}
    path = "/moderation/reviews/upheld"
    assert client.post(path, headers=staff, json={"approved": False, "annotations": [box]}).status_code == 200
    assert client.post(
        "/profile/deposits/upheld/appeal", headers=user, json={"reason": "Проверьте пакет внутри люка"},
    ).status_code == 201
    assert client.post(
        f"{path}/appeal", headers=staff, json={"approved": False, "comment": "Я" * 1001},
    ).status_code == 422
    assert client.get("/moderation/reviews", headers=staff).json()[0]["appeal_status"] == "PENDING"

    client.post("/web/login", data={"email": "moderator@example.com", "password": "Password1!"})
    assert "Причина решения" in client.get("/web/moderation").text
    reply = "Внутри люка на фото видна пластиковая плёнка."
    assert client.post("/web/reviews/upheld/appeal", data={
        "action": "CONTAMINATION",
        "annotations": json.dumps([dict(box, x=round(box["x"], 6))]),
        "comment": f" {reply} ",
        "csrf_token": client.cookies["compost_csrf"],
    }, follow_redirects=False).status_code == 303
    deposit = client.get("/profile/deposits", headers=user).json()[0]
    assert deposit["appeal_status"] == "UPHELD" and deposit["appeal_response"] == reply
    assert deposit["annotations"] == [box]
    assert reply in client.get("/web/deposits/upheld").text
    assert client.get("/moderation/history", headers=staff).json()[0]["appeal_response"] == reply
    assert client.post(f"{path}/appeal", headers=staff, json={"approved": False, "comment": "Другой ответ"}).status_code == 409
    score = client.get("/profile/score", headers=user).json()
    assert (score["total_uploads"], len(score["transactions"])) == (1, 1)
