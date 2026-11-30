from datetime import datetime, timedelta, timezone

from sqlalchemy import select

from app.database import SessionLocal
from app.models import AuditLog, Role, ScoreTransaction, User, UserScore


def test_access_management_is_separate_and_reauthenticates(client, accounts_client):
    admin = {"email": "admin@example.com", "password": "Password1!"}
    assert accounts_client.post(
        "/web/login", data={**admin, "email": "moderator@example.com"},
    ).status_code == 401
    assert client.post("/web/login", data=admin, follow_redirects=False).status_code == 303
    accounts_client.cookies.set("compost_accounts_session", client.cookies["compost_session"])
    assert accounts_client.get("/web/users", follow_redirects=False).headers["location"].startswith("/web/login")
    accounts_client.cookies.clear()
    assert accounts_client.post("/web/login", data=admin, follow_redirects=False).headers["location"] == "/web/users"

    path = "/web/users/user-1/role"
    assert client.post(path).status_code == 404
    assert "Сохранить роль" in accounts_client.get("/web/users/user-1").text
    csrf = accounts_client.cookies["compost_accounts_csrf"]
    data = {"role": "MODERATOR", "current_password": admin["password"], "csrf_token": csrf}
    assert accounts_client.post(path, data={**data, "csrf_token": "invalid"}).status_code == 403
    assert accounts_client.post(
        path, data={**data, "current_password": "incorrect"}, follow_redirects=False,
    ).headers["location"].endswith("error=password")
    assert accounts_client.post(
        "/web/users/admin-1/role", data=data, follow_redirects=False,
    ).headers["location"].endswith("error=last-admin")

    block_path = "/web/users/user-1/block"
    default_form = {"blocked": "true", "current_password": admin["password"]}
    accounts_form = {**default_form, "csrf_token": csrf}
    main_form = {**default_form, "csrf_token": client.cookies["compost_csrf"]}
    assert f'action="{block_path}"' not in accounts_client.get("/web/users/user-1").text
    assert accounts_client.post(block_path, data=accounts_form).status_code == 403
    assert f'action="{block_path}"' in client.get("/web/users/user-1").text
    assert client.post(block_path, data=main_form, follow_redirects=False).status_code == 303
    assert client.post(block_path, data={**main_form, "blocked": "false"}, follow_redirects=False).status_code == 303

    mobile = client.post("/auth/login", json={"email": "user@example.com", "password": admin["password"]}).json()
    admin_mobile = client.post("/auth/login", json=admin).json()
    admin_headers = {"Authorization": f"Bearer {admin_mobile['access_token']}"}
    assert accounts_client.post(path, data=data, follow_redirects=False).status_code == 303
    assert client.post("/auth/refresh", json={"refresh_token": mobile["refresh_token"]}).status_code == 401
    assert f'action="{block_path}"' not in client.get("/web/users/user-1").text
    assert f'action="{block_path}"' in accounts_client.get("/web/users/user-1").text
    assert accounts_client.post(block_path, data={**accounts_form, "csrf_token": main_form["csrf_token"]}).status_code == 403
    assert accounts_client.post(
        block_path, data={**accounts_form, "current_password": "incorrect"}, follow_redirects=False,
    ).headers["location"].endswith("error=password")
    assert accounts_client.post("/web/users/admin-1/block", data=accounts_form).status_code == 409
    for blocked in (True, False):
        assert client.post(block_path, data={**main_form, "blocked": blocked}).status_code == 403
        assert client.patch(
            "/admin/users/user-1", headers=admin_headers, json={"is_blocked": blocked, "current_password": admin["password"]},
        ).status_code == 403
        assert accounts_client.post(
            block_path, data={**accounts_form, "blocked": blocked}, follow_redirects=False,
        ).status_code == 303
        staff_login = {"email": "user@example.com", "password": admin["password"]}
        assert client.post(
            "/web/login", data=staff_login, follow_redirects=False,
        ).status_code == (401 if blocked else 303)
        with SessionLocal() as db:
            user = db.get(User, "user-1")
            assert user.role == Role.MODERATOR
            assert user.is_blocked == blocked


def test_temporary_staff_block_expires_on_web_login(client, accounts_client):
    admin = {"email": "admin@example.com", "password": "Password1!"}
    assert accounts_client.post("/web/login", data=admin, follow_redirects=False).status_code == 303
    path = "/web/users/mod-1/block"
    future = datetime.now(timezone.utc) + timedelta(hours=1)
    data = {
        "blocked": "true", "ban_reason": "Проверка", "ban_until": future.isoformat(),
        "current_password": admin["password"], "csrf_token": accounts_client.cookies["compost_accounts_csrf"],
    }
    assert accounts_client.post(path, data=data, follow_redirects=False).status_code == 303
    moderator = {**admin, "email": "moderator@example.com"}
    assert client.post("/web/login", data=moderator, follow_redirects=False).status_code == 401
    with SessionLocal() as db:
        db.get(User, "mod-1").ban_until = datetime.now(timezone.utc) - timedelta(minutes=1)
        db.commit()
    assert client.post("/web/login", data=moderator, follow_redirects=False).status_code == 303
    with SessionLocal() as db:
        assert not db.get(User, "mod-1").is_blocked
        assert db.scalar(select(AuditLog).where(AuditLog.entity_id == "mod-1", AuditLog.action == "USER_BAN_EXPIRED"))


def test_create_staff_then_change_own_password(client, accounts_client):
    credentials = {"email": "admin@example.com", "password": "Password1!"}
    assert accounts_client.post("/web/login", data=credentials, follow_redirects=False).status_code == 303
    staff = {"email": "new-staff@example.com", "role": "MODERATOR", "password": "Initial1!"}
    creation = {**staff, "current_password": credentials["password"], "csrf_token": accounts_client.cookies["compost_accounts_csrf"]}
    assert accounts_client.post("/web/users/new", data={**creation, "current_password": "wrong"}).status_code == 403
    assert client.post("/web/users/new", data=creation).status_code == 405
    assert accounts_client.post("/web/users/new", data=creation, follow_redirects=False).status_code == 303
    assert accounts_client.post("/web/users/new", data=creation).status_code == 409

    login = {"email": staff["email"], "password": staff["password"]}
    api_session = client.post("/auth/login", json=login).json()
    assert api_session["role"] == "MODERATOR"
    assert client.post("/web/login", data=login, follow_redirects=False).status_code == 303
    assert "Мой пароль" in client.get("/web/account/password").text
    data = {"csrf_token": client.cookies["compost_csrf"], "current_password": login["password"], "new_password": "Updated2!", "confirm_password": "Updated2!"}
    assert client.post("/web/account/password", data={**data, "current_password": "wrong"}, follow_redirects=False).headers["location"].endswith("error=password")
    assert client.post("/web/account/password", data=data, follow_redirects=False).headers["location"] == "/web/login?password_changed=true"
    assert client.post("/auth/refresh", json={"refresh_token": api_session["refresh_token"]}).status_code == 401
    assert client.post("/web/login", data=login).status_code == 401
    assert client.post("/web/login", data={**login, "password": "Updated2!"}, follow_redirects=False).status_code == 303


def test_score_adjustments_in_both_consoles_require_password(client, accounts_client, ml_client):
    credentials = {"email": "admin@example.com", "password": "Password1!"}
    path = "/web/users/user-1/score"
    form = {"amount": 30, "reason": "Компенсация", "current_password": credentials["password"]}
    assert client.post("/web/login", data={**credentials, "email": "moderator@example.com"}, follow_redirects=False).status_code == 303
    assert f'action="{path}"' not in client.get("/web/users/user-1").text
    assert client.post(path, data={**form, "csrf_token": client.cookies["compost_csrf"]}).status_code == 403

    assert client.post("/web/login", data=credentials, follow_redirects=False).status_code == 303
    assert accounts_client.post("/web/login", data=credentials, follow_redirects=False).status_code == 303
    assert f'action="{path}"' in accounts_client.get("/web/users/user-1").text
    assert ml_client.post(path).status_code == 404
    main_form = {**form, "csrf_token": client.cookies["compost_csrf"]}
    assert client.post(path, data={**main_form, "csrf_token": accounts_client.cookies["compost_accounts_csrf"]}).status_code == 403
    response = client.post(path, data={**main_form, "current_password": "incorrect"})
    assert response.status_code == 200 and "Неверный пароль" in response.text
    response = client.post(path, data={**main_form, "reason": "   "})
    assert response.status_code == 200 and "Укажите причину корректировки" in response.text
    with SessionLocal() as db:
        assert db.get(UserScore, "user-1") is None

    assert client.post(path, data=main_form, follow_redirects=False).status_code == 303
    history = client.get("/web/users/user-1").text
    assert "Компенсация" in history and "/web/score-transactions/" in history
    second = {**form, "amount": -12, "reason": "Уточнение", "csrf_token": accounts_client.cookies["compost_accounts_csrf"]}
    assert accounts_client.post(path, data=second, follow_redirects=False).status_code == 303
    with SessionLocal() as db:
        assert db.get(UserScore, "user-1").points == 18
        transactions = db.scalars(select(ScoreTransaction).where(ScoreTransaction.user_id == "user-1")).all()
        assert {(row.amount, row.balance_after, row.actor_id) for row in transactions} == {
            (30, 30, "admin-1"), (-12, 18, "admin-1"),
        }
