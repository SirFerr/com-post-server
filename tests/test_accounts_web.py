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
