import secrets
from functools import lru_cache
from typing import List, Optional

from pydantic import field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env", env_prefix="TLIAO_", extra="ignore"
    )

    env: str = "development"
    database_url: str = "sqlite:///./var/relay.db"
    redis_url: Optional[str] = None
    public_url: str = "http://127.0.0.1:8080"
    release: str = "development"
    jwt_secret: Optional[str] = None
    code_pepper: Optional[str] = None
    push_secret: Optional[str] = None
    access_ttl_seconds: int = 900
    refresh_ttl_seconds: int = 30 * 24 * 60 * 60
    email_code_ttl_seconds: int = 600
    operator_email_mode: bool = False
    envelope_ttl_seconds: int = 7 * 24 * 60 * 60
    dev_expose_email_code: bool = False
    cors_origins: str = ""

    @field_validator("env")
    @classmethod
    def normalize_env(cls, value):
        value = value.strip().lower()
        if value not in {"development", "test", "production"}:
            raise ValueError("env must be development, test, or production")
        return value

    @model_validator(mode="after")
    def secure_defaults(self):
        self.public_url = self.public_url.rstrip("/")
        self.release = self.release.strip() or "unknown"
        if self.env == "production":
            if not self.jwt_secret or len(self.jwt_secret) < 32:
                raise ValueError("TLIAO_JWT_SECRET must be at least 32 characters")
            if not self.code_pepper or len(self.code_pepper) < 32:
                raise ValueError("TLIAO_CODE_PEPPER must be at least 32 characters")
            if not self.push_secret or len(self.push_secret) < 32:
                raise ValueError("TLIAO_PUSH_SECRET must be at least 32 characters")
            if self.dev_expose_email_code:
                raise ValueError("development test codes cannot be exposed in production")
            if self.database_url.startswith("sqlite"):
                raise ValueError("production requires PostgreSQL")
            if not self.redis_url:
                raise ValueError("production requires Redis")
            if not self.public_url.startswith("https://"):
                raise ValueError("production public URL must use HTTPS")
        if not self.jwt_secret:
            self.jwt_secret = secrets.token_urlsafe(48)
        if not self.code_pepper:
            self.code_pepper = secrets.token_urlsafe(48)
        if not self.push_secret:
            self.push_secret = secrets.token_urlsafe(48)
        if self.operator_email_mode and not self.redis_url:
            raise ValueError("operator email mode requires Redis")
        return self

    @property
    def cors_origin_list(self) -> List[str]:
        return [x.strip() for x in self.cors_origins.split(",") if x.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()
