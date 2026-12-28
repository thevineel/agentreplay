"""Security primitives, API key verification, and tenant isolation guards."""

from backend.security.api_keys import (
    AuthContext,
    AuthenticationError,
    AuthorizationError,
    SecurityError,
    TenantMismatchError,
    authenticate_api_key,
    extract_bearer_token,
    hash_api_key,
    require_auth_tenant_match,
)

__all__ = [
    "AuthContext",
    "AuthenticationError",
    "AuthorizationError",
    "SecurityError",
    "TenantMismatchError",
    "authenticate_api_key",
    "extract_bearer_token",
    "hash_api_key",
    "require_auth_tenant_match",
]
