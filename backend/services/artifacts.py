"""S3 / MinIO artifact storage service with SHA-256 integrity verification."""

from __future__ import annotations

import asyncio
import hashlib
import json
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from functools import lru_cache
from typing import Protocol, cast

import boto3
from botocore.config import Config as BotoConfig
from botocore.exceptions import BotoCoreError, ClientError
from pydantic import AliasChoices, Field
from pydantic_settings import BaseSettings, SettingsConfigDict

from agentreplay_contracts.models import ArtifactRef
from backend.database.models import Artifact


class ArtifactStorageError(Exception):
    """Base error raised by ArtifactStore operations."""

    def __init__(self, *, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class ArtifactNotFoundError(ArtifactStorageError):
    """Raised when an artifact object does not exist in S3/MinIO."""

    def __init__(self, object_key: str) -> None:
        super().__init__(
            code="artifact_not_found",
            message=f"Artifact object {object_key!r} was not found in object storage.",
        )


class ArtifactIntegrityError(ArtifactStorageError):
    """Raised when downloaded artifact bytes fail SHA-256 integrity verification."""

    def __init__(self, object_key: str, *, expected: str, actual: str) -> None:
        super().__init__(
            code="artifact_integrity_error",
            message=(
                f"Checksum mismatch for artifact {object_key!r}: "
                f"expected {expected}, computed {actual}."
            ),
        )


class _BodyStreamProtocol(Protocol):
    def read(self) -> bytes: ...


class _S3ClientProtocol(Protocol):
    def put_object(
        self,
        *,
        Bucket: str,
        Key: str,
        Body: bytes,
        ContentType: str,
        Metadata: dict[str, str],
    ) -> object: ...

    def get_object(self, *, Bucket: str, Key: str) -> Mapping[str, object]: ...

    def head_bucket(self, *, Bucket: str) -> object: ...

    def create_bucket(self, *, Bucket: str) -> object: ...


class StorageSettings(BaseSettings):
    """S3 / MinIO connection and offload threshold settings loaded from environment."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    s3_endpoint_url: str = Field(
        default="http://localhost:9000",
        validation_alias=AliasChoices("S3_ENDPOINT_URL", "S3_ENDPOINT", "MINIO_ENDPOINT"),
    )
    s3_access_key: str = Field(
        default="agentreplay",
        validation_alias=AliasChoices("S3_ACCESS_KEY", "S3_ACCESS_KEY_ID", "MINIO_ROOT_USER"),
    )
    s3_secret_key: str = Field(
        default="agentreplay_local_dev",
        validation_alias=AliasChoices(
            "S3_SECRET_KEY",
            "S3_SECRET_ACCESS_KEY",
            "MINIO_ROOT_PASSWORD",
        ),
    )
    s3_bucket: str = Field(
        default="agentreplay-artifacts",
        validation_alias=AliasChoices("S3_BUCKET"),
    )
    s3_region: str = Field(
        default="us-east-1",
        validation_alias=AliasChoices("S3_REGION"),
    )
    artifact_offload_threshold_bytes: int = Field(
        default=16_384,
        ge=1,
        validation_alias=AliasChoices("ARTIFACT_OFFLOAD_THRESHOLD_BYTES"),
    )


@lru_cache(maxsize=1)
def get_storage_settings() -> StorageSettings:
    """Return cached StorageSettings instance."""
    return StorageSettings()


@dataclass(frozen=True, slots=True)
class ArtifactRecord:
    """Combined DB Artifact ORM instance and schema-valid ArtifactRef model/dict."""

    db_artifact: Artifact
    artifact_ref: ArtifactRef

    def ref_dict(self) -> dict[str, object]:
        """Serialize the ArtifactRef to a JSON-compatible dictionary."""
        return dict(self.artifact_ref.model_dump(mode="json"))


def deterministic_json_bytes(payload: object) -> bytes:
    """Serialize any JSON-compatible value deterministically as UTF-8 bytes."""
    return json.dumps(
        payload,
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")


class ArtifactStore:
    """Thread-safe async wrapper around boto3 S3/MinIO object storage."""

    def __init__(self, settings: StorageSettings | None = None) -> None:
        self.settings: StorageSettings = settings or get_storage_settings()
        self._client: _S3ClientProtocol = cast(
            _S3ClientProtocol,
            boto3.client(
                "s3",
                endpoint_url=self.settings.s3_endpoint_url,
                aws_access_key_id=self.settings.s3_access_key,
                aws_secret_access_key=self.settings.s3_secret_key,
                region_name=self.settings.s3_region,
                config=BotoConfig(
                    signature_version="s3v4",
                    s3={"addressing_style": "path"},
                    connect_timeout=5,
                    read_timeout=15,
                    retries={"max_attempts": 2, "mode": "standard"},
                ),
            ),
        )

    @property
    def threshold_bytes(self) -> int:
        """Byte size threshold above which JSON payloads offload to object storage."""
        return self.settings.artifact_offload_threshold_bytes

    def _put_object_sync(
        self,
        *,
        object_key: str,
        raw_bytes: bytes,
        content_type: str,
        sha256_checksum: str,
    ) -> None:
        self._client.put_object(
            Bucket=self.settings.s3_bucket,
            Key=object_key,
            Body=raw_bytes,
            ContentType=content_type,
            Metadata={"sha256": sha256_checksum},
        )

    def _get_object_sync(self, object_key: str) -> bytes:
        try:
            response = self._client.get_object(
                Bucket=self.settings.s3_bucket,
                Key=object_key,
            )
        except ClientError as exc:
            error_info = exc.response.get("Error", {})
            error_code = str(error_info.get("Code", ""))
            if error_code in ("NoSuchKey", "404", "NotFound"):
                raise ArtifactNotFoundError(object_key) from exc
            raise ArtifactStorageError(
                code="artifact_storage_error",
                message=f"Object storage failed fetching artifact {object_key!r}: {error_code}",
            ) from exc
        except BotoCoreError as exc:
            raise ArtifactStorageError(
                code="artifact_storage_error",
                message=f"Object storage transport error fetching artifact {object_key!r}.",
            ) from exc

        body = cast(_BodyStreamProtocol, response["Body"])
        return body.read()

    def _head_bucket_sync(self) -> bool:
        self._client.head_bucket(Bucket=self.settings.s3_bucket)
        return True

    def _ensure_bucket_sync(self) -> None:
        try:
            self._client.head_bucket(Bucket=self.settings.s3_bucket)
        except ClientError:
            self._client.create_bucket(Bucket=self.settings.s3_bucket)

    async def ensure_bucket_exists(self) -> None:
        """Create the configured S3/MinIO bucket idempotently if missing."""
        await asyncio.to_thread(self._ensure_bucket_sync)

    async def put_json_artifact(
        self,
        *,
        organization_id: uuid.UUID,
        project_id: uuid.UUID,
        trace_id: uuid.UUID,
        span_id: uuid.UUID,
        payload: object,
        redacted: bool = True,
    ) -> ArtifactRecord:
        """Serialize JSON payload, upload to S3/MinIO, and build DB Artifact + ArtifactRef."""
        artifact_id = uuid.uuid4()
        raw_bytes = deterministic_json_bytes(payload)
        sha256_checksum = hashlib.sha256(raw_bytes).hexdigest()
        size_bytes = len(raw_bytes)
        content_type = "application/json"
        object_key = f"{organization_id}/{project_id}/{trace_id}/{span_id}/{artifact_id}.json"

        try:
            await asyncio.to_thread(
                self._put_object_sync,
                object_key=object_key,
                raw_bytes=raw_bytes,
                content_type=content_type,
                sha256_checksum=sha256_checksum,
            )
        except (ClientError, BotoCoreError) as exc:
            raise ArtifactStorageError(
                code="artifact_upload_failed",
                message=f"Failed uploading artifact {artifact_id} to object storage.",
            ) from exc

        db_artifact = Artifact(
            id=artifact_id,
            project_id=project_id,
            span_id=span_id,
            object_key=object_key,
            content_type=content_type,
            sha256_checksum=sha256_checksum,
            size_bytes=size_bytes,
            redacted=redacted,
        )
        artifact_ref = ArtifactRef(
            artifact_id=str(artifact_id),
            object_key=object_key,
            content_type=content_type,
            sha256_checksum=sha256_checksum,
            size_bytes=size_bytes,
            redacted=redacted,
        )
        return ArtifactRecord(db_artifact=db_artifact, artifact_ref=artifact_ref)

    async def get_artifact_bytes(self, *, object_key: str, expected_sha256: str) -> bytes:
        """Download object from S3/MinIO and verify its SHA-256 checksum strictly."""
        raw_bytes = await asyncio.to_thread(self._get_object_sync, object_key)
        actual_sha256 = hashlib.sha256(raw_bytes).hexdigest()
        if actual_sha256 != expected_sha256:
            raise ArtifactIntegrityError(
                object_key,
                expected=expected_sha256,
                actual=actual_sha256,
            )
        return raw_bytes

    async def check_bucket_health(self) -> bool:
        """Verify S3/MinIO bucket connectivity cleanly for GET /ready."""
        try:
            return await asyncio.to_thread(self._head_bucket_sync)
        except (ClientError, BotoCoreError):
            return False
