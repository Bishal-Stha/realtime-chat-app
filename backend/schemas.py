"""Pydantic v2 schemas for REST requests and responses."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field, field_validator


class RegisterRequest(BaseModel):
    email: str = Field(..., min_length=3, max_length=255)
    display_name: str = Field(..., min_length=1, max_length=120)
    password: str = Field(..., min_length=8, max_length=128)

    @field_validator("email")
    @classmethod
    def normalize_email(cls, value: str) -> str:
        cleaned = value.strip().lower()
        if "@" not in cleaned or "." not in cleaned.split("@")[-1]:
            raise ValueError("Please provide a valid email address")
        return cleaned

    @field_validator("display_name")
    @classmethod
    def strip_name(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Display name cannot be blank")
        return cleaned


class LoginRequest(BaseModel):
    email: str = Field(..., min_length=3, max_length=255)
    password: str = Field(..., min_length=1, max_length=128)

    @field_validator("email")
    @classmethod
    def normalize_email(cls, value: str) -> str:
        return value.strip().lower()


class UserOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    email: str
    display_name: str
    created_at_utc: str


class AuthResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    user: UserOut


class CreateRoomRequest(BaseModel):
    name: str = Field(..., min_length=2, max_length=80)
    topic: str = Field(default="", max_length=240)

    @field_validator("name")
    @classmethod
    def normalize_name(cls, value: str) -> str:
        cleaned = "-".join(value.strip().lower().split())
        allowed = set("abcdefghijklmnopqrstuvwxyz0123456789-_")
        if len(cleaned) < 2 or any(ch not in allowed for ch in cleaned):
            raise ValueError(
                "Room name must use letters, numbers, hyphens, or underscores"
            )
        return cleaned

    @field_validator("topic")
    @classmethod
    def strip_topic(cls, value: str) -> str:
        return value.strip()


class RoomOut(BaseModel):
    id: int
    name: str
    topic: str
    is_member: bool
    member_count: int
    online_count: int
    last_message_id: int | None
    created_at_utc: str


class MessageOut(BaseModel):
    id: int
    room_id: int
    sender_id: int
    sender_name: str
    body: str
    created_at_utc: str


class MessagesPage(BaseModel):
    room_id: int
    messages: list[MessageOut]
    has_more: bool
    next_before_id: int | None
    last_id: int | None
