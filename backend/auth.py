"""Argon2 password hashing and JWT token helpers.

Tokens are never logged. On WebSocket connections, browsers cannot attach
custom Authorization headers during the native WebSocket handshake, so this
app supports passing the JWT via either the `?token=` query parameter or an
initial `{"type": "auth", "token": "..."}` message. See README.md for the
security trade-offs of each approach.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerifyMismatchError

from backend.config import Settings

_hasher = PasswordHasher()


def hash_password(plain_password: str) -> str:
    """Hash a plaintext password with Argon2id."""
    return _hasher.hash(plain_password)


def verify_password(plain_password: str, password_hash: str) -> bool:
    """Verify a plaintext password against its stored Argon2 hash."""
    try:
        return _hasher.verify(password_hash, plain_password)
    except (VerifyMismatchError, InvalidHashError):
        return False


def create_access_token(
    user_id: int,
    email: str,
    display_name: str,
    settings: Settings,
) -> str:
    """Create a signed JWT access token for a user."""
    now = datetime.now(timezone.utc)
    expires = now + timedelta(minutes=settings.jwt_expire_minutes)
    payload: dict[str, Any] = {
        "sub": str(user_id),
        "email": email,
        "name": display_name,
        "iat": int(now.timestamp()),
        "exp": int(expires.timestamp()),
    }
    return jwt.encode(payload, settings.jwt_secret, algorithm=settings.jwt_algorithm)


def decode_access_token(token: str, settings: Settings) -> dict[str, Any]:
    """Validate and decode a JWT access token.

    Raises ValueError with a generic message on any failure without leaking
    the raw token.
    """
    if not token or not isinstance(token, str):
        raise ValueError("Missing access token")
    try:
        payload = jwt.decode(
            token,
            settings.jwt_secret,
            algorithms=[settings.jwt_algorithm],
            options={"require": ["sub", "exp"]},
        )
    except jwt.PyJWTError as exc:
        raise ValueError("Invalid or expired access token") from exc

    sub = payload.get("sub")
    if sub is None:
        raise ValueError("Invalid token subject")
    try:
        user_id = int(sub)
    except (TypeError, ValueError) as exc:
        raise ValueError("Invalid token subject") from exc

    payload["user_id"] = user_id
    return payload
