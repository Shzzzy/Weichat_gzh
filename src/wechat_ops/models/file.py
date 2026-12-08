from enum import StrEnum
from uuid import UUID

from sqlalchemy import BigInteger, CheckConstraint, ForeignKey, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from wechat_ops.models.base import (
    Base,
    TimestampMixin,
    UUIDPrimaryKeyMixin,
    enum_type,
)


class StorageState(StrEnum):
    PENDING = "pending"
    READY = "ready"
    FAILED = "failed"


class StoredFile(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "stored_files"
    __table_args__ = (
        CheckConstraint("size_bytes > 0", name="positive_size"),
        CheckConstraint(
            "sha256 ~ '^[0-9a-f]{64}$'",
            name="sha256_format",
        ),
        CheckConstraint(
            "(derived_from_file_id IS NULL AND derivation_type IS NULL) "
            "OR (derived_from_file_id IS NOT NULL AND derivation_type IS NOT NULL)",
            name="derivation_pair",
        ),
    )

    object_key: Mapped[str] = mapped_column(String(512), nullable=False, unique=True)
    sha256: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    mime_type: Mapped[str] = mapped_column(String(255), nullable=False)
    size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)
    original_name: Mapped[str] = mapped_column(String(255), nullable=False)
    storage_state: Mapped[StorageState] = mapped_column(
        enum_type(StorageState, "storage_state_enum"),
        nullable=False,
        default=StorageState.PENDING,
        server_default=StorageState.PENDING.value,
        index=True,
    )
    failure_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    derived_from_file_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("stored_files.id", ondelete="RESTRICT"),
        nullable=True,
        index=True,
    )
    derivation_type: Mapped[str | None] = mapped_column(String(64), nullable=True)
