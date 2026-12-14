from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, EmailStr, Field, SecretStr, field_validator

import pycountry


class RegisterRequest(BaseModel):
    given_name: str = Field(min_length=1, max_length=100)
    family_name: str = Field(min_length=1, max_length=100)
    email: EmailStr
    phone: str = Field(pattern=r"^\+[1-9]\d{1,14}$")
    city: str = Field(min_length=1, max_length=120)
    state_province: str = Field(min_length=1, max_length=120)
    country: str = Field(min_length=2, max_length=2, pattern=r"^[A-Za-z]{2}$")
    password: SecretStr = Field(min_length=8, max_length=128)

    @field_validator("given_name", "family_name", "city", "state_province")
    @classmethod
    def strip_non_empty_text(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("This field cannot be blank.")
        return value

    @field_validator("country")
    @classmethod
    def normalize_country(cls, value: str) -> str:
        value = value.upper()
        if pycountry.countries.get(alpha_2=value) is None:
            raise ValueError("Country must be a valid ISO 3166-1 alpha-2 code.")
        return value


class LoginRequest(BaseModel):
    email: EmailStr
    password: SecretStr


class UserResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    given_name: str
    family_name: str
    email: EmailStr
    phone: str
    city: str
    state_province: str
    country: str


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"


class TravelChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=10000)
    conversation_id: UUID | None = None

    @field_validator("message")
    @classmethod
    def strip_non_empty_message(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("Message cannot be blank.")
        return value


class TravelChatResponse(BaseModel):
    conversation_id: UUID
    status: str
    message: str | None = None
    interrupt: dict[str, Any] | None = None
    flight_options: list[dict[str, Any]] | None = None
    flight_order: dict[str, Any] | None = None
    flight_hold_created: bool = False
