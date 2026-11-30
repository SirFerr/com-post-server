from app.database import SessionLocal
from app.models import Role, User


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
    assert accounts_client.post("/web/users/user-1/block").status_code == 404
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

    mobile = client.post("/auth/login", json={"email": "user@example.com", "password": admin["password"]}).json()
    assert accounts_client.post(path, data=data, follow_redirects=False).status_code == 303
    assert client.post("/auth/refresh", json={"refresh_token": mobile["refresh_token"]}).status_code == 401
    for blocked in (True, False):
        assert client.post(
            "/web/users/user-1/block",
            data={"blocked": str(blocked).lower(), "current_password": admin["password"], "csrf_token": client.cookies["compost_csrf"]},
            follow_redirects=False,
        ).status_code == 303
        with SessionLocal() as db:
            user = db.get(User, "user-1")
            assert user.role == Role.MODERATOR
            assert user.is_blocked == blocked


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
