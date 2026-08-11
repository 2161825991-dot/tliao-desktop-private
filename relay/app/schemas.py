import base64
import binascii
import re
from datetime import datetime, timezone
from typing import Any, Dict, List, Literal, Optional
from uuid import UUID

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator, model_validator


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class RequestCodeBody(StrictModel):
    email: EmailStr


class VerifyCodeBody(StrictModel):
    email: EmailStr
    code: str = Field(pattern=r"^\d{6}$")


class RefreshBody(StrictModel):
    refresh_token: str = Field(min_length=32, max_length=512)


class TokenPair(StrictModel):
    access_token: str
    refresh_token: str
    token_type: Literal["bearer"] = "bearer"
    access_expires_in: int
    refresh_expires_in: int


class DeviceKeys(StrictModel):
    device_id: str = Field(min_length=1, max_length=128)
    display_name: str = Field(min_length=1, max_length=120)
    signing_public_key: str = Field(min_length=40, max_length=128)
    encryption_public_key: str = Field(min_length=40, max_length=128)

    @field_validator("signing_public_key", "encryption_public_key")
    @classmethod
    def raw_key(cls, value):
        try:
            decoded = base64.b64decode(value, validate=True)
        except (ValueError, binascii.Error):
            raise ValueError("must be base64")
        if len(decoded) != 32:
            raise ValueError("must encode a 32-byte public key")
        return value


class CreatePairingBody(DeviceKeys):
    nonce: str = Field(min_length=16, max_length=128)
    hub_signature: str = Field(min_length=32, max_length=512)


class ClaimPairingBody(DeviceKeys):
    pairing_id: str = Field(min_length=1, max_length=128)
    nonce: str = Field(min_length=16, max_length=128)
    hub_signature: str = Field(min_length=32, max_length=512)


class ConfirmPairingBody(StrictModel):
    comparison_code: str = Field(pattern=r"^\d{6}$")
    device_counter: int = Field(ge=1)


class PushTokenBody(StrictModel):
    device_id: str = Field(min_length=1, max_length=128)
    provider: Literal["apns", "getui", "huawei", "xiaomi", "oppo", "vivo"]
    token: str = Field(min_length=16, max_length=4096)
    device_counter: int = Field(ge=1)


class RelayEnvelopeIn(StrictModel):
    version: Literal[1]
    envelope_id: UUID
    workspace_id: str = Field(min_length=1, max_length=128)
    sender_device_id: str = Field(min_length=1, max_length=128)
    recipient_device_id: str = Field(min_length=1, max_length=128)
    device_counter: int = Field(ge=1)
    kind: Literal["command", "event", "snapshot"]
    key_id: str = Field(min_length=1, max_length=128)
    nonce: str = Field(min_length=16, max_length=128)
    ciphertext: str = Field(min_length=1, max_length=2097152)
    signature: str = Field(min_length=32, max_length=512)
    created_at: datetime
    expires_at: datetime

    @field_validator("created_at", "expires_at", mode="before")
    @classmethod
    def canonical_wire_timestamp(cls, value):
        if not isinstance(value, str) or not re.fullmatch(
            r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", value
        ):
            raise ValueError("must use canonical UTC seconds (YYYY-MM-DDTHH:MM:SSZ)")
        return value

    @field_validator("nonce", "ciphertext", "signature")
    @classmethod
    def base64_value(cls, value):
        try:
            base64.b64decode(value, validate=True)
        except (ValueError, binascii.Error):
            raise ValueError("must be base64")
        return value

    @model_validator(mode="after")
    def sane_dates(self):
        now = datetime.now(timezone.utc)
        created = self.created_at.astimezone(timezone.utc)
        expires = self.expires_at.astimezone(timezone.utc)
        if expires <= created:
            raise ValueError("expires_at must follow created_at")
        if created > now.replace(microsecond=0) and (created - now).total_seconds() > 300:
            raise ValueError("created_at is too far in the future")
        return self


class StoredEnvelope(RelayEnvelopeIn):
    relay_seq: int = Field(ge=1)


class RoutedEnvelope(StrictModel):
    route_type: str
    route_key: Optional[str] = None
    status: Literal["queued", "delivered", "expired"]
    envelope: StoredEnvelope


class EnvelopeAckBody(StrictModel):
    envelope_ids: List[UUID] = Field(min_length=1, max_length=500)
    device_counter: int = Field(ge=1)


class ErrorDetail(StrictModel):
    code: str = Field(pattern=r"^[a-z][a-z0-9_]{2,63}$")
    message: str = Field(min_length=1, max_length=500)


class APIError(StrictModel):
    ok: Literal[False] = False
    error: ErrorDetail
    request_id: str = Field(min_length=1, max_length=128)
