"""Redis-backed idempotency guard for ingestion POST endpoints."""

from __future__ import annotations

import hashlib
import json
import uuid
from collections.abc import Awaitable, Callable
from typing import cast

from fastapi import Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from redis.asyncio import Redis
from redis.exceptions import RedisError

from agentreplay_api.errors import AgentReplayAPIError
from backend.security.api_keys import AuthContext

_RELEASE_LOCK_LUA = """
if redis.call("get", KEYS[1]) == ARGV[1] then
  return redis.call("del", KEYS[1])
end
return 0
"""


class RedisIdempotencyManager:
    """Coordinates tenant-scoped 24h idempotency caching and in-flight conflict locking."""

    def __init__(
        self,
        redis_client: Redis,
        *,
        ttl_seconds: int = 86_400,
        lock_ttl_seconds: int = 30,
    ) -> None:
        self._redis = redis_client
        self._ttl_seconds = ttl_seconds
        self._lock_ttl_seconds = lock_ttl_seconds

    @staticmethod
    def build_key(
        *,
        project_id: uuid.UUID,
        method: str,
        path: str,
        idempotency_key: str,
    ) -> str:
        """Build a tenant-, method-, and path-isolated Redis idempotency key."""
        key_digest = hashlib.sha256(idempotency_key.encode("utf-8")).hexdigest()
        return f"idempotency:{project_id}:{method.upper()}:{path}:{key_digest}"

    async def execute[TModel: BaseModel](
        self,
        *,
        request: Request,
        auth: AuthContext,
        idempotency_key: str | None,
        status_code: int,
        handler: Callable[[], Awaitable[TModel]],
    ) -> Response:
        """Run `handler()` directly or enforce atomic Redis idempotency if key is present."""
        if idempotency_key is None:
            model = await handler()
            return JSONResponse(
                status_code=status_code,
                content=model.model_dump(mode="json"),
            )

        cleaned_key = idempotency_key.strip()
        if not cleaned_key or len(cleaned_key) > 256:
            raise AgentReplayAPIError(
                status_code=422,
                code="invalid_idempotency_key",
                message="Idempotency-Key header must be a non-empty string up to 256 characters.",
            )

        raw_body = await request.body()
        request_hash = hashlib.sha256(raw_body).hexdigest()
        redis_key = self.build_key(
            project_id=auth.project_id,
            method=request.method,
            path=request.url.path,
            idempotency_key=cleaned_key,
        )
        lock_token = str(uuid.uuid4())
        lock_payload = json.dumps(
            {
                "state": "in_flight",
                "token": lock_token,
                "request_hash": request_hash,
            },
            separators=(",", ":"),
        )

        try:
            acquired = await self._redis.set(
                redis_key,
                lock_payload,
                ex=self._lock_ttl_seconds,
                nx=True,
            )
            if not acquired:
                existing_raw = await self._redis.get(redis_key)
                if existing_raw is None:
                    acquired = await self._redis.set(
                        redis_key,
                        lock_payload,
                        ex=self._lock_ttl_seconds,
                        nx=True,
                    )
                if not acquired:
                    return self._handle_existing_record(
                        existing_raw=existing_raw,
                        request_hash=request_hash,
                        idempotency_key=cleaned_key,
                    )
        except AgentReplayAPIError:
            raise
        except RedisError as exc:
            raise AgentReplayAPIError(
                status_code=503,
                code="idempotency_store_unavailable",
                message="Idempotency backend is temporarily unavailable.",
            ) from exc

        try:
            model = await handler()
        except Exception:
            await self._release_lock(redis_key, lock_payload)
            raise

        body_content = model.model_dump(mode="json")
        completed_payload = json.dumps(
            {
                "state": "completed",
                "request_hash": request_hash,
                "status_code": status_code,
                "body": body_content,
            },
            separators=(",", ":"),
        )
        try:
            await self._redis.set(redis_key, completed_payload, ex=self._ttl_seconds)
        except RedisError as exc:
            # Release lock so callers can safely retry if Redis write fails right after DB commit.
            await self._release_lock(redis_key, lock_payload)
            raise AgentReplayAPIError(
                status_code=503,
                code="idempotency_store_unavailable",
                message="Failed persisting idempotency response state.",
            ) from exc

        return JSONResponse(
            status_code=status_code,
            content=body_content,
            headers={
                "Idempotency-Key": cleaned_key,
                "Idempotency-Replayed": "false",
            },
        )

    async def _release_lock(self, redis_key: str, lock_payload: str) -> None:
        try:
            await self._redis.eval(_RELEASE_LOCK_LUA, 1, redis_key, lock_payload)
        except RedisError:
            return

    @staticmethod
    def _handle_existing_record(
        *,
        existing_raw: object,
        request_hash: str,
        idempotency_key: str,
    ) -> JSONResponse:
        if not isinstance(existing_raw, (str, bytes)):
            raise AgentReplayAPIError(
                status_code=409,
                code="idempotency_conflict",
                message="A request with this Idempotency-Key is currently in progress.",
            )

        try:
            record = json.loads(existing_raw)
        except ValueError as exc:
            raise AgentReplayAPIError(
                status_code=409,
                code="idempotency_conflict",
                message="A request with this Idempotency-Key is currently in progress.",
            ) from exc

        if not isinstance(record, dict) or record.get("state") != "completed":
            raise AgentReplayAPIError(
                status_code=409,
                code="idempotency_conflict",
                message="A request with this Idempotency-Key is currently in progress.",
            )

        if record.get("request_hash") != request_hash:
            raise AgentReplayAPIError(
                status_code=409,
                code="idempotency_payload_mismatch",
                message="Idempotency-Key was already used with a different request payload.",
            )

        stored_status = int(record.get("status_code", 200))
        stored_body = record.get("body", {})
        return JSONResponse(
            status_code=stored_status,
            content=stored_body,
            headers={
                "Idempotency-Key": idempotency_key,
                "Idempotency-Replayed": "true",
            },
        )


def get_idempotency_manager(request: Request) -> RedisIdempotencyManager:
    """FastAPI dependency returning the app's RedisIdempotencyManager."""
    redis_client = cast(Redis | None, getattr(request.app.state, "redis", None))
    if redis_client is None:
        raise AgentReplayAPIError(
            status_code=503,
            code="idempotency_store_unavailable",
            message="Redis client is not initialized.",
        )
    ttl_seconds = int(getattr(request.app.state, "idempotency_ttl_seconds", 86_400))
    lock_ttl_seconds = int(getattr(request.app.state, "idempotency_lock_ttl_seconds", 30))
    return RedisIdempotencyManager(
        redis_client,
        ttl_seconds=ttl_seconds,
        lock_ttl_seconds=lock_ttl_seconds,
    )
