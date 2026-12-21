"""Environment-driven application configuration."""

from __future__ import annotations

import os
from dataclasses import dataclass, field


def _parse_origins(raw: str) -> list[str]:
    return [origin.strip() for origin in raw.split(",") if origin.strip()]


@dataclass(frozen=True)
class Settings:
    database_url: str = field(
        default_factory=lambda: os.getenv("DATABASE_URL", "sqlite:///./chat.db")
    )
    jwt_secret: str = field(
        default_factory=lambda: (
            os.getenv("JWT_SECRET")
            or os.getenv("JWT_SECRET_KEY")
            or "dev-only-insecure-secret-change-in-production"
        )
    )
    jwt_algorithm: str = field(
        default_factory=lambda: os.getenv("JWT_ALGORITHM", "HS256")
    )
    jwt_expire_minutes: int = field(
        default_factory=lambda: int(os.getenv("JWT_EXPIRE_MINUTES", "720"))
    )
    cors_origins: list[str] = field(
        default_factory=lambda: _parse_origins(
            os.getenv(
                "CORS_ORIGINS",
                "http://localhost:5173,http://127.0.0.1:5173",
            )
        )
    )
    heartbeat_interval_seconds: float = field(
        default_factory=lambda: float(os.getenv("HEARTBEAT_INTERVAL_SECONDS", "25"))
    )
    heartbeat_timeout_seconds: float = field(
        default_factory=lambda: float(os.getenv("HEARTBEAT_TIMEOUT_SECONDS", "60"))
    )
    max_message_length: int = 2000


def get_settings() -> Settings:
    """Build settings fresh from environment variables (handy for tests)."""
    return Settings()
