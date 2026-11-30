from sqlalchemy import func, or_, select

from ..models import Role, User


ROLE_LABELS = {
    Role.USER: "Пользователь",
    Role.MODERATOR: "Модератор",
    Role.ENGINEER: "Инженер",
    Role.ADMIN: "Администратор",
}


def user_search(q: str):
    query = select(User).where(User.deleted_at.is_(None))
    needle = q.strip().lower()
    if needle:
        query = query.where(or_(func.lower(User.email).contains(needle), func.lower(User.full_name).contains(needle)))
    return query.order_by(User.created_at.desc(), User.id)
