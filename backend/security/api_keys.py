"""SHA-256 API key authentication, scope enforcement, and tenant ownership checks."""

from __future__ import annotations

import hashlib
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from backend.database.models import ApiKey, Project


class SecurityError(Exception):
    """Base error raised by AgentReplay authentication and authorization guards."""

    def __init__(self, *, code: str, message: str, status_code: int) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


class AuthenticationError(SecurityError):
    """Raised when Bearer credentials are missing, malformed, unknown, revoked, or expired."""

    def __init__(
        self, message: str = "Invalid or missing API key.", code: str = "unauthorized"
    ) -> None:
        super().__init__(code=code, message=message, status_code=401)


class AuthorizationError(SecurityError):
    """Raised when an authenticated key lacks required scopes."""

    def __init__(
        self,
        message: str = "API key lacks required scope for this operation.",
        code: str = "insufficient_scope",
    ) -> None:
        super().__init__(code=code, message=message, status_code=403)


class TenantMismatchError(SecurityError):
    """Raised when a payload's tenant/project identifier mismatches the authenticated API key."""

    def __init__(
        self,
        message: str = "Payload project_id does not match authenticated API key project.",
        code: str = "tenant_mismatch",
    ) -> None:
        super().__init__(code=code, message=message, status_code=403)


@dataclass(frozen=True, slots=True)
class AuthContext:
    """Immutable tenant and authorization context derived from a verified API key."""

    organization_id: uuid.UUID
    project_id: uuid.UUID
    api_key_id: uuid.UUID
    scopes: frozenset[str]

    def has_scope(self, scope: str) -> bool:
        """Return True if this context grants the requested scope (or wildcard `*`)."""
        return scope in self.scopes or "*" in self.scopes

    def require_scopes(self, *required_scopes: str) -> None:
        """Raise AuthorizationError if any required scope is absent."""
        missing = [scope for scope in required_scopes if not self.has_scope(scope)]
        if missing:
            joined = ", ".join(missing)
            raise AuthorizationError(
                message=f"API key is missing required scope(s): {joined}.",
                code="insufficient_scope",
            )


def hash_api_key(raw_key: str) -> str:
    """Compute canonical SHA-256 hex digest of an API key (never persist raw keys)."""
    return hashlib.sha256(raw_key.encode("utf-8")).hexdigest()


def extract_bearer_token(authorization: str | None) -> str:
    """Extract and validate an `Authorization: Bearer <token>` header without logging secrets."""
    if authorization is None:
        raise AuthenticationError(
            message="Missing Authorization header.",
            code="missing_authorization",
        )
    parts = authorization.strip().split(" ", 1)
    if len(parts) != 2 or parts[0].lower() != "bearer":
        raise AuthenticationError(
            message="Authorization header must use Bearer token scheme.",
            code="invalid_authorization_scheme",
        )
    token = parts[1].strip()
    if not token or any(ch.isspace() for ch in token):
        raise AuthenticationError(
            message="Bearer API key is empty or malformed.",
            code="malformed_api_key",
        )
    return token


async def authenticate_api_key(session: AsyncSession, authorization: str | None) -> AuthContext:
    """Verify Bearer API key against hashed `api_keys` joined with `projects`."""
    raw_token = extract_bearer_token(authorization)
    digest = hash_api_key(raw_token)

    stmt = (
        select(
            ApiKey.id,
            ApiKey.project_id,
            ApiKey.scopes,
            ApiKey.expires_at,
            ApiKey.revoked_at,
            Project.organization_id,
        )
        .join(Project, Project.id == ApiKey.project_id)
        .where(ApiKey.key_hash == digest)
    )
    row = (await session.execute(stmt)).one_or_none()
    if row is None:
        raise AuthenticationError(message="Invalid API key.", code="invalid_api_key")

    now = datetime.now(UTC)
    if row.revoked_at is not None:
        raise AuthenticationError(message="API key has been revoked.", code="revoked_api_key")

    if row.expires_at is not None and row.expires_at <= now:
        raise AuthenticationError(message="API key has expired.", code="expired_api_key")

    # Persist last_used_at and close the auth read/write transaction cleanly before route work.
    await session.execute(
        update(ApiKey).where(ApiKey.id == row.id).values(last_used_at=now),
    )
    await session.commit()

    raw_scopes = row.scopes if isinstance(row.scopes, list) else []
    scopes = frozenset(str(scope) for scope in raw_scopes if isinstance(scope, str) and scope)

    return AuthContext(
        organization_id=row.organization_id,
        project_id=row.project_id,
        api_key_id=row.id,
        scopes=scopes,
    )


def require_auth_tenant_match(
    auth: AuthContext,
    candidate_project_id: uuid.UUID | str | None,
) -> uuid.UUID:
    """Ensure an optional or payload-supplied project_id matches AuthContext.project_id."""
    if candidate_project_id is None:
        return auth.project_id
    try:
        parsed = (
            candidate_project_id
            if isinstance(candidate_project_id, uuid.UUID)
            else uuid.UUID(str(candidate_project_id))
        )
    except ValueError as exc:
        raise TenantMismatchError(
            message="Payload project_id is not a valid UUID.",
            code="tenant_mismatch",
        ) from exc

    if parsed != auth.project_id:
        raise TenantMismatchError(
            message="Payload project_id does not match the authenticated API key project.",
            code="tenant_mismatch",
        )
    return auth.project_id
