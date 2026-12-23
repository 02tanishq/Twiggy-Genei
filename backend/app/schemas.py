"""Pydantic models for the REST API (MCP tool schemas live in app/tools/schemas.py)."""

import uuid

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator

from app.domain import normalize_allergens, normalize_avoid, normalize_city, normalize_diet


class _ProfileValidators(BaseModel):
    """Normalises city / diet / allergens wherever they appear."""

    @field_validator("city", check_fields=False)
    @classmethod
    def _city(cls, v: str | None) -> str | None:
        return None if v is None else normalize_city(v)

    @field_validator("diet", check_fields=False)
    @classmethod
    def _diet(cls, v: str | None) -> str | None:
        return None if v is None else normalize_diet(v)

    @field_validator("allergens", check_fields=False)
    @classmethod
    def _allergens(cls, v: list[str] | None) -> list[str] | None:
        return None if v is None else normalize_allergens(v)

    @field_validator("avoid", check_fields=False)
    @classmethod
    def _avoid(cls, v: list[str] | None) -> list[str] | None:
        return None if v is None else normalize_avoid(v)


class EvalTokenRequest(_ProfileValidators):
    diet: str = Field(examples=["veg"])
    allergens: list[str] = Field(default_factory=list, examples=[["peanut"]])
    city: str = Field(default="Bengaluru", examples=["Bengaluru"])
    budget: int | None = Field(default=None, ge=0, examples=[500])  # null = no limit


class TokenResponse(BaseModel):
    token: str


class SignupRequest(_ProfileValidators):
    email: EmailStr
    password: str = Field(min_length=8, max_length=128)
    name: str | None = Field(default=None, max_length=120)
    city: str
    address_text: str | None = Field(default=None, max_length=300)
    diet: str
    allergens: list[str] = Field(default_factory=list)
    avoid: list[str] = Field(
        default_factory=list, description="Best effort: dishes whose name contains these words"
    )
    default_budget: int | None = Field(default=None, ge=0)


class LoginRequest(BaseModel):
    email: EmailStr
    password: str


class ProfileUpdate(_ProfileValidators):
    """PATCH /api/me. Only the fields sent are changed; send default_budget=null to clear it."""

    name: str | None = Field(default=None, max_length=120)
    city: str | None = None
    address_text: str | None = Field(default=None, max_length=300)
    lat: float | None = Field(default=None, ge=-90, le=90)
    lng: float | None = Field(default=None, ge=-180, le=180)
    diet: str | None = None
    allergens: list[str] | None = None
    avoid: list[str] | None = None
    default_budget: int | None = Field(default=None, ge=0)


class Profile(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    email: str
    name: str | None
    city: str
    address_text: str
    lat: float
    lng: float
    diet: str
    allergens: list[str]
    avoid: list[str]
    default_budget: int | None
    is_eval_user: bool


class AuthResponse(BaseModel):
    token: str
    token_type: str = "bearer"
    user: Profile
