import secrets

from fastapi import HTTPException, Request

from ..models import Role, User
from ..security import web_session_cookies


def web_csrf_token(request: Request) -> str:
    _, csrf_cookie = web_session_cookies(request)
    return request.cookies.get(csrf_cookie, "")


def csrf(request: Request, value: str) -> None:
    expected = web_csrf_token(request)
    if not value or not secrets.compare_digest(value, expected):
        raise HTTPException(403, "Invalid form token")


def generate_csrf() -> str:
    return secrets.token_urlsafe(24)


def require_role(actor: User, *roles: Role) -> None:
    if actor.role not in roles:
        raise HTTPException(403, "Недостаточно прав")
