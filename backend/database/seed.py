"""Idempotent local development database seed script for AgentReplay."""

from __future__ import annotations

import asyncio
import hashlib
import secrets
import uuid
from dataclasses import dataclass
from typing import Final

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.database.config import DatabaseSettings
from backend.database.models import ApiKey, Organization, Project
from backend.database.session import create_async_db_engine, create_session_maker

LOCAL_ORG_NAME: Final[str] = "Local Workspace"
LOCAL_ORG_SLUG: Final[str] = "local-workspace"
LOCAL_PROJECT_NAME: Final[str] = "support-agent"
LOCAL_PROJECT_SLUG: Final[str] = "support-agent"
LOCAL_KEY_NAME: Final[str] = "Local Dev Key"
LOCAL_KEY_PREFIX: Final[str] = "ar_local_"
LOCAL_KEY_SCOPES: Final[tuple[str, ...]] = (
    "traces:write",
    "traces:read",
    "replays:run",
)


@dataclass(frozen=True, slots=True)
class SeedResult:
    """Summary of records created or reused during local dev seeding."""

    organization_id: uuid.UUID
    project_id: uuid.UUID
    created_org: bool
    created_project: bool
    created_api_key: bool
    raw_api_key: str | None


def hash_api_key(raw_key: str) -> str:
    """Return the cryptographic SHA-256 hex digest of an API key."""
    return hashlib.sha256(raw_key.encode("utf-8")).hexdigest()


async def seed_local_dev(session: AsyncSession) -> SeedResult:
    """Idempotently ensure a local workspace org, default project, and dev API key exist."""
    created_org = False
    org = await session.scalar(
        select(Organization).where(Organization.slug == LOCAL_ORG_SLUG),
    )
    if org is None:
        org = Organization(name=LOCAL_ORG_NAME, slug=LOCAL_ORG_SLUG)
        session.add(org)
        await session.flush()
        created_org = True

    created_project = False
    project = await session.scalar(
        select(Project).where(
            Project.organization_id == org.id,
            Project.slug == LOCAL_PROJECT_SLUG,
        ),
    )
    if project is None:
        project = Project(
            organization_id=org.id,
            name=LOCAL_PROJECT_NAME,
            slug=LOCAL_PROJECT_SLUG,
            description="Default local development project for AgentReplay.",
        )
        session.add(project)
        await session.flush()
        created_project = True

    existing_key_id = await session.scalar(
        select(ApiKey.id).where(ApiKey.project_id == project.id).limit(1),
    )
    created_api_key = False
    raw_api_key: str | None = None
    if existing_key_id is None:
        raw_api_key = f"{LOCAL_KEY_PREFIX}{secrets.token_urlsafe(24)}"
        api_key = ApiKey(
            project_id=project.id,
            name=LOCAL_KEY_NAME,
            key_hash=hash_api_key(raw_api_key),
            key_prefix=raw_api_key[:16],
            scopes=list(LOCAL_KEY_SCOPES),
        )
        session.add(api_key)
        await session.flush()
        created_api_key = True

    return SeedResult(
        organization_id=org.id,
        project_id=project.id,
        created_org=created_org,
        created_project=created_project,
        created_api_key=created_api_key,
        raw_api_key=raw_api_key,
    )


async def run_seed(settings: DatabaseSettings | None = None) -> SeedResult:
    """Run local development database seeding inside a managed async transaction."""
    engine = create_async_db_engine(settings)
    session_maker = create_session_maker(engine)
    try:
        async with session_maker() as session, session.begin():
            return await seed_local_dev(session)
    finally:
        await engine.dispose()


def main() -> None:
    """CLI entrypoint for `python -m backend.database.seed`."""
    result = asyncio.run(run_seed())
    if result.raw_api_key is not None:
        print(
            f"Seeded local workspace org={result.organization_id} project={result.project_id}.",
        )
        print(
            f"Created dev API key (shown once, stored as SHA-256 hash): {result.raw_api_key}",
        )
    else:
        print(
            "Local workspace seed already exists "
            f"(org={result.organization_id}, project={result.project_id}); no changes applied.",
        )


if __name__ == "__main__":
    main()
