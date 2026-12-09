from enum import StrEnum
from uuid import UUID

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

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
    DELETING = "deleting"


class StoredObject(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "stored_objects"
    __table_args__ = (
        CheckConstraint("size_bytes > 0", name="positive_size"),
        CheckConstraint(
            "sha256 ~ '^[0-9a-f]{64}$'",
            name="sha256_format",
        ),
    )

    sha256: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    object_key: Mapped[str] = mapped_column(String(512), nullable=False, unique=True)
    mime_type: Mapped[str] = mapped_column(String(255), nullable=False)
    size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)
    storage_state: Mapped[StorageState] = mapped_column(
        enum_type(StorageState, "storage_state_enum"),
        nullable=False,
        default=StorageState.PENDING,
        server_default=StorageState.PENDING.value,
        index=True,
    )
    failure_reason: Mapped[str | None] = mapped_column(Text, nullable=True)


class StoredFile(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """每次业务上传对应一条引用，不承担内容级唯一性。"""

    __tablename__ = "stored_files"
    __table_args__ = (
        CheckConstraint(
            "(derived_from_file_id IS NULL AND derivation_type IS NULL) "
            "OR (derived_from_file_id IS NOT NULL AND derivation_type IS NOT NULL)",
            name="derivation_pair",
        ),
        CheckConstraint(
            "(generation_job_id IS NULL AND generation_attempt IS NULL "
            "AND generation_role IS NULL) "
            "OR (generation_job_id IS NOT NULL AND generation_attempt IS NOT NULL "
            "AND generation_role IS NOT NULL)",
            name="generation_pair",
        ),
        CheckConstraint(
            "generation_attempt IS NULL OR generation_attempt > 0",
            name="positive_generation_attempt",
        ),
        UniqueConstraint(
            "generation_job_id",
            "generation_attempt",
            "generation_role",
            name="uq_stored_files_generation_role",
        ),
    )

    content_object_id: Mapped[UUID] = mapped_column(
        ForeignKey("stored_objects.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    content: Mapped[StoredObject] = relationship(lazy="selectin")
    original_name: Mapped[str] = mapped_column(String(255), nullable=False)
    derived_from_file_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("stored_files.id", ondelete="RESTRICT"),
        nullable=True,
        index=True,
    )
    derivation_type: Mapped[str | None] = mapped_column(String(64), nullable=True)
    generation_job_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("jobs.id", ondelete="RESTRICT"),
        nullable=True,
        index=True,
    )
    generation_attempt: Mapped[int | None] = mapped_column(Integer, nullable=True)
    generation_role: Mapped[str | None] = mapped_column(String(64), nullable=True)

    @property
    def sha256(self) -> str:
        return self.content.sha256

    @property
    def object_key(self) -> str:
        return self.content.object_key

    @property
    def mime_type(self) -> str:
        return self.content.mime_type

    @property
    def size_bytes(self) -> int:
        return self.content.size_bytes

    @property
    def storage_state(self) -> StorageState:
        return self.content.storage_state

    @property
    def failure_reason(self) -> str | None:
        return self.content.failure_reason


class FileDeletionJobState(StrEnum):
    PENDING = "pending"
    DELETING = "deleting"
    FAILED = "failed"
    COMPLETED = "completed"


class FileDeletionJob(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """可持久化恢复的删除任务；不依赖已删除文件或对象继续存在。"""

    __tablename__ = "file_deletion_jobs"
    __table_args__ = (CheckConstraint("attempts >= 0", name="nonnegative_attempts"),)

    stored_file_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True),
        nullable=False,
        unique=True,
        index=True,
    )
    stored_object_id: Mapped[UUID] = mapped_column(
        PGUUID(as_uuid=True),
        nullable=False,
        index=True,
    )
    object_key: Mapped[str] = mapped_column(String(512), nullable=False)
    sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    original_name: Mapped[str] = mapped_column(String(255), nullable=False)
    state: Mapped[FileDeletionJobState] = mapped_column(
        enum_type(FileDeletionJobState, "file_deletion_job_state_enum"),
        nullable=False,
        default=FileDeletionJobState.PENDING,
        server_default=FileDeletionJobState.PENDING.value,
        index=True,
    )
    object_deleted: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default="false",
    )
    attempts: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        server_default="0",
    )
    failure_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
