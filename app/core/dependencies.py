"""
FastAPI dependency injection layer.

All auth and DB access flows through these three objects:
    get_current_user    — validates JWT, returns CurrentUser
    get_db              — opens session, sets RLS context, yields session
    require_permission  — RBAC enforcement factory

Note: do NOT call session.commit() or session.rollback() from endpoints.
get_db owns the transaction lifecycle. Committing mid-transaction clears
the transaction-local RLS context set by set_app_context(), which would
leave subsequent queries unfiltered.
"""
from __future__ import annotations

import logging
from collections.abc import AsyncGenerator
from typing import Optional

from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import async_session_factory
from app.core.rbac import has_permission
from app.core.security import CurrentUser, _TokenValidationError, verify_token

logger = logging.getLogger(__name__)

_bearer = HTTPBearer(auto_error=False)


async def get_current_user(
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(_bearer),
) -> CurrentUser:
    """
    Validate the Bearer token and return the authenticated user.
    Raises HTTP 401 if no token is provided or the token is invalid.
    """
    if credentials is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required. Provide a Bearer token.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    try:
        return verify_token(credentials.credentials)
    except _TokenValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=exc.message,
            headers={"WWW-Authenticate": "Bearer"},
        )


async def get_db(
    current_user: CurrentUser = Depends(get_current_user),
) -> AsyncGenerator[AsyncSession, None]:
    """
    Open an async database session, set the RLS context, and yield.

    set_app_context() is the first statement in every transaction.
    It uses set_config(..., local=TRUE) — scoped to this transaction only,
    automatically cleared on COMMIT or ROLLBACK, never leaks between requests.
    """
    async with async_session_factory() as session:
        try:
            await session.execute(
                text("SELECT set_app_context(:tenant_id, :user_id, :role)"),
                {
                    "tenant_id": (
                        str(current_user.tenant_id)
                        if current_user.tenant_id is not None
                        else None
                    ),
                    "user_id": str(current_user.user_id),
                    "role":    current_user.role,
                },
            )
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise


def require_permission(permission: str):
    """
    RBAC dependency factory.

    Returns a FastAPI dependency that validates the JWT and checks
    that the user's role has the named permission.
    Returns CurrentUser so the endpoint can access user context.

    Raises:
        HTTP 401 — if the token is missing or invalid.
        HTTP 403 — if the role lacks the required permission.
    """
    async def _check(
        current_user: CurrentUser = Depends(get_current_user),
    ) -> CurrentUser:
        if not has_permission(current_user.role, permission):
            logger.warning(
                "Permission denied: user_id=%s role=%s required=%r",
                current_user.user_id,
                current_user.role,
                permission,
            )
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Permission denied. Required: '{permission}'",
            )
        return current_user
    return _check
