from sqlalchemy.orm import Session

from app.db.models import User
from app.domain import CITY_CENTRES


def create_user(
    db: Session,
    *,
    email: str,
    city: str,
    diet: str,
    allergens: list[str],
    default_budget: int | None,
    avoid: list[str] | None = None,
    password_hash: str | None = None,
    name: str | None = None,
    address_text: str | None = None,
    is_eval_user: bool = False,
) -> User:
    """Create a user whose delivery location is the centre of their city."""
    lat, lng = CITY_CENTRES[city]
    user = User(
        email=email.lower(),
        password_hash=password_hash,
        name=name,
        city=city,
        address_text=address_text or f"City centre, {city}",
        lat=lat,
        lng=lng,
        diet=diet,
        allergens=allergens,
        avoid=avoid or [],
        default_budget=default_budget,
        is_eval_user=is_eval_user,
    )
    db.add(user)
    db.commit()
    return user
