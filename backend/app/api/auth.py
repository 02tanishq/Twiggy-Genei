import uuid

from fastapi import APIRouter, HTTPException, status
from sqlalchemy import select

from app.auth.deps import CurrentUser, DbSession
from app.auth.jwt import create_token
from app.auth.passwords import hash_password, verify_password
from app.db.models import User
from app.domain import CITY_CENTRES
from app.schemas import (
    AuthResponse,
    EvalTokenRequest,
    LoginRequest,
    Profile,
    ProfileUpdate,
    SignupRequest,
    TokenResponse,
)
from app.services.users import create_user

router = APIRouter(prefix="/api", tags=["auth"])


@router.post("/eval/token", response_model=TokenResponse)
def eval_token(body: EvalTokenRequest, db: DbSession) -> TokenResponse:
    """Public. Creates a fresh user with this profile; the token is the MCP bearer token."""
    user = create_user(
        db,
        email=f"eval-{uuid.uuid4().hex}@eval.twiggy.local",
        city=body.city,
        diet=body.diet,
        allergens=body.allergens,
        default_budget=body.budget,
        is_eval_user=True,
    )
    return TokenResponse(token=create_token(user.id))


@router.post("/auth/signup", response_model=AuthResponse, status_code=status.HTTP_201_CREATED)
def signup(body: SignupRequest, db: DbSession) -> AuthResponse:
    if db.scalar(select(User.id).where(User.email == body.email.lower())):
        raise HTTPException(status.HTTP_409_CONFLICT, "An account with this email already exists")
    user = create_user(
        db,
        email=body.email,
        password_hash=hash_password(body.password),
        name=body.name,
        city=body.city,
        address_text=body.address_text,
        diet=body.diet,
        allergens=body.allergens,
        avoid=body.avoid,
        default_budget=body.default_budget,
    )
    return AuthResponse(token=create_token(user.id), user=Profile.model_validate(user))


@router.post("/auth/login", response_model=AuthResponse)
def login(body: LoginRequest, db: DbSession) -> AuthResponse:
    user = db.scalar(select(User).where(User.email == body.email.lower()))
    if user is None or not verify_password(body.password, user.password_hash):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Wrong email or password")
    return AuthResponse(token=create_token(user.id), user=Profile.model_validate(user))


@router.get("/me", response_model=Profile)
def get_me(user: CurrentUser) -> User:
    return user


@router.patch("/me", response_model=Profile)
def update_me(body: ProfileUpdate, user: CurrentUser, db: DbSession) -> User:
    changes = body.model_dump(exclude_unset=True)
    for field in ("city", "diet", "allergens", "avoid", "address_text"):
        if field in changes and changes[field] is None:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, f"{field} cannot be null")
    # Moving city without explicit coordinates moves the delivery point to the new city centre.
    if "city" in changes and changes["city"] != user.city and "lat" not in changes:
        changes["lat"], changes["lng"] = CITY_CENTRES[changes["city"]]
    for field, value in changes.items():
        setattr(user, field, value)
    db.commit()
    return user
