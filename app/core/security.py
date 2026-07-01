"""
JWT validation.

This module has zero FastAPI imports.
It is a pure validation layer — testable without an HTTP context.

Token contract (communicated to external token issuer):
    sub       : user UUID as string          (required)
    tenant_id : tenant UUID as string        (required; null for SUPER_ADMIN)
    role      : one of the four valid roles  (required)
    exp       : unix timestamp               (required — tokens without exp are rejected)
    iat       : unix timestamp               (recommended)
    jti       : unique token ID as string    (optional; reserved for future revocation)

Algorithm: HS256 (HMAC-SHA256) with the shared JWT_SECRET.
The algorithm is pinned in code — it is never read from the token header.
This prevents algorithm confusion attacks (e.g., alg: none).
"""
from __future__ import annotations

import uuid
import logging
from typing import Optional
from uuid import UUID

import jwt
from pydantic import BaseModel

from app.core.config import get_settings

logger = logging.getLogger(__name__)

VALID_ROLES: frozenset[str] = frozenset(
    {"SUPER_ADMIN", "COACHING_ADMIN", "TEACHER", "REVIEWER"}
)


class CurrentUser(BaseModel):
    """
    Identity of the authenticated user extracted from a valid JWT.

    This object is passed through the request lifecycle:
        JWT → CurrentUser → set_app_context() → RLS filters
    """
    user_id:   UUID
    tenant_id: Optional[UUID]   # None for SUPER_ADMIN accounts
    role:      str
    jti:       Optional[str] = None

    @property
    def is_super_admin(self) -> bool:
        return self.role == "SUPER_ADMIN"


class _TokenValidationError(Exception):
    """Internal exception — converted to HTTP 401 by the dependency layer."""
    def __init__(self, message: str) -> None:
        self.message = message
        super().__init__(message)


def verify_token(raw_token: str) -> CurrentUser:
    """
    Decode and validate a JWT.

    Returns a CurrentUser on success.
    Raises _TokenValidationError (HTTP 401) on any failure.
    Never logs the raw token value.
    """
    settings = get_settings()

    try:
        payload: dict = jwt.decode(
            raw_token,
            settings.jwt_secret,
            algorithms=[settings.jwt_algorithm],
            options={
                "require": ["exp", "sub"],
                "verify_exp": True,
            },
        )
    except jwt.ExpiredSignatureError:
        logger.warning("JWT rejected: token expired")
        raise _TokenValidationError("Token has expired")
    except jwt.DecodeError as exc:
        logger.warning("JWT rejected: decode error — %s", exc)
        raise _TokenValidationError("Token could not be decoded")
    except jwt.InvalidTokenError as exc:
        logger.warning("JWT rejected: %s", exc)
        raise _TokenValidationError("Invalid token")

    sub:        str | None = payload.get("sub")
    role:       str | None = payload.get("role")
    tenant_raw: str | None = payload.get("tenant_id")

    if not sub or not role:
        logger.warning("JWT rejected: missing required claims (sub or role)")
        raise _TokenValidationError("Token is missing required claims")

    if role not in VALID_ROLES:
        logger.warning("JWT rejected: unknown role %r", role)
        raise _TokenValidationError(f"Unknown role in token: {role!r}")

    try:
        user_id = uuid.UUID(sub)
    except (ValueError, AttributeError):
        logger.warning("JWT rejected: malformed sub claim")
        raise _TokenValidationError("Token sub claim is not a valid UUID")

    try:
        tenant_id: Optional[UUID] = uuid.UUID(tenant_raw) if tenant_raw else None
    except (ValueError, AttributeError):
        logger.warning("JWT rejected: malformed tenant_id claim")
        raise _TokenValidationError("Token tenant_id claim is not a valid UUID")

    if role == "SUPER_ADMIN" and tenant_id is not None:
        logger.warning("JWT rejected: SUPER_ADMIN token contains tenant_id")
        raise _TokenValidationError("SUPER_ADMIN tokens must not include tenant_id")

    if role != "SUPER_ADMIN" and tenant_id is None:
        logger.warning("JWT rejected: non-SUPER_ADMIN token missing tenant_id")
        raise _TokenValidationError("Non-SUPER_ADMIN tokens must include tenant_id")

    logger.debug(
        "JWT validated: user_id=%s role=%s tenant_id=%s",
        user_id, role, tenant_id,
    )

    return CurrentUser(
        user_id=user_id,
        tenant_id=tenant_id,
        role=role,
        jti=payload.get("jti"),
    )
