"""separate file content and deletion jobs

Revision ID: cd6a0fcc8266
Revises: a4d1f7c2b9e0
Create Date: 2026-12-08 17:59:54.265734
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "cd6a0fcc8266"
down_revision: str | None = "a4d1f7c2b9e0"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("ALTER TYPE storage_state_enum ADD VALUE IF NOT EXISTS 'deleting'")

    op.create_table(
        "stored_objects",
        sa.Column("sha256", sa.String(length=64), nullable=False),
        sa.Column("object_key", sa.String(length=512), nullable=False),
        sa.Column("mime_type", sa.String(length=255), nullable=False),
        sa.Column("size_bytes", sa.BigInteger(), nullable=False),
        sa.Column(
            "storage_state",
            postgresql.ENUM(
                "pending",
                "ready",
                "failed",
                "deleting",
                name="storage_state_enum",
                create_type=False,
            ),
            server_default="pending",
            nullable=False,
        ),
        sa.Column("failure_reason", sa.Text(), nullable=True),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "sha256 ~ '^[0-9a-f]{64}$'",
            name=op.f("ck_stored_objects_sha256_format"),
        ),
        sa.CheckConstraint(
            "size_bytes > 0",
            name=op.f("ck_stored_objects_positive_size"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_stored_objects")),
        sa.UniqueConstraint("object_key", name=op.f("uq_stored_objects_object_key")),
        sa.UniqueConstraint("sha256", name=op.f("uq_stored_objects_sha256")),
    )
    op.create_index(
        op.f("ix_stored_objects_storage_state"),
        "stored_objects",
        ["storage_state"],
        unique=False,
    )

    op.add_column(
        "stored_files",
        sa.Column("content_object_id", sa.UUID(), nullable=True),
    )
    op.execute(
        """
        INSERT INTO stored_objects (
            id,
            sha256,
            object_key,
            mime_type,
            size_bytes,
            storage_state,
            failure_reason,
            created_at,
            updated_at
        )
        SELECT
            id,
            sha256,
            object_key,
            mime_type,
            size_bytes,
            storage_state,
            failure_reason,
            created_at,
            updated_at
        FROM stored_files
        """
    )
    op.execute("UPDATE stored_files SET content_object_id = id")
    op.alter_column("stored_files", "content_object_id", nullable=False)

    op.drop_index(op.f("ix_stored_files_storage_state"), table_name="stored_files")
    op.drop_constraint(op.f("uq_stored_files_object_key"), "stored_files", type_="unique")
    op.drop_constraint(op.f("uq_stored_files_sha256"), "stored_files", type_="unique")
    op.drop_constraint(op.f("ck_stored_files_sha256_format"), "stored_files", type_="check")
    op.drop_constraint(op.f("ck_stored_files_positive_size"), "stored_files", type_="check")
    op.drop_column("stored_files", "mime_type")
    op.drop_column("stored_files", "object_key")
    op.drop_column("stored_files", "size_bytes")
    op.drop_column("stored_files", "storage_state")
    op.drop_column("stored_files", "sha256")
    op.drop_column("stored_files", "failure_reason")

    op.create_index(
        op.f("ix_stored_files_content_object_id"),
        "stored_files",
        ["content_object_id"],
        unique=False,
    )
    op.create_foreign_key(
        op.f("fk_stored_files_content_object_id_stored_objects"),
        "stored_files",
        "stored_objects",
        ["content_object_id"],
        ["id"],
        ondelete="RESTRICT",
    )

    op.create_table(
        "file_deletion_jobs",
        sa.Column("stored_file_id", sa.UUID(), nullable=False),
        sa.Column("stored_object_id", sa.UUID(), nullable=False),
        sa.Column("object_key", sa.String(length=512), nullable=False),
        sa.Column("sha256", sa.String(length=64), nullable=False),
        sa.Column("original_name", sa.String(length=255), nullable=False),
        sa.Column(
            "state",
            sa.Enum(
                "pending",
                "deleting",
                "failed",
                "completed",
                name="file_deletion_job_state_enum",
            ),
            server_default="pending",
            nullable=False,
        ),
        sa.Column(
            "object_deleted",
            sa.Boolean(),
            server_default="false",
            nullable=False,
        ),
        sa.Column("attempts", sa.Integer(), server_default="0", nullable=False),
        sa.Column("failure_reason", sa.Text(), nullable=True),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "attempts >= 0",
            name=op.f("ck_file_deletion_jobs_nonnegative_attempts"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_file_deletion_jobs")),
    )
    op.create_index(
        op.f("ix_file_deletion_jobs_state"),
        "file_deletion_jobs",
        ["state"],
        unique=False,
    )
    op.create_index(
        op.f("ix_file_deletion_jobs_stored_file_id"),
        "file_deletion_jobs",
        ["stored_file_id"],
        unique=True,
    )
    op.create_index(
        op.f("ix_file_deletion_jobs_stored_object_id"),
        "file_deletion_jobs",
        ["stored_object_id"],
        unique=False,
    )


def downgrade() -> None:
    duplicate = (
        op.get_bind()
        .execute(
            sa.text(
                """
            SELECT stored_objects.sha256
            FROM stored_objects
            JOIN stored_files
              ON stored_files.content_object_id = stored_objects.id
            GROUP BY stored_objects.sha256
            HAVING count(*) > 1
            LIMIT 1
            """
            )
        )
        .first()
    )
    if duplicate is not None:
        raise RuntimeError(
            "存在多个业务文件引用共享同一内容对象，旧版 schema 无法无损表达，"
            "请先迁移或清理这些引用后再降级"
        )

    op.drop_index(
        op.f("ix_file_deletion_jobs_stored_object_id"),
        table_name="file_deletion_jobs",
    )
    op.drop_index(
        op.f("ix_file_deletion_jobs_stored_file_id"),
        table_name="file_deletion_jobs",
    )
    op.drop_index(op.f("ix_file_deletion_jobs_state"), table_name="file_deletion_jobs")
    op.drop_table("file_deletion_jobs")
    op.execute("DROP TYPE IF EXISTS file_deletion_job_state_enum")

    op.execute("ALTER TYPE storage_state_enum RENAME TO storage_state_enum_with_deleting")
    op.execute("CREATE TYPE storage_state_enum AS ENUM ('pending', 'ready', 'failed')")

    op.add_column(
        "stored_files",
        sa.Column("failure_reason", sa.Text(), nullable=True),
    )
    op.add_column(
        "stored_files",
        sa.Column("sha256", sa.String(length=64), nullable=True),
    )
    op.add_column(
        "stored_files",
        sa.Column(
            "storage_state",
            postgresql.ENUM(
                "pending",
                "ready",
                "failed",
                name="storage_state_enum",
                create_type=False,
            ),
            nullable=True,
        ),
    )
    op.add_column(
        "stored_files",
        sa.Column("size_bytes", sa.BigInteger(), nullable=True),
    )
    op.add_column(
        "stored_files",
        sa.Column("object_key", sa.String(length=512), nullable=True),
    )
    op.add_column(
        "stored_files",
        sa.Column("mime_type", sa.String(length=255), nullable=True),
    )
    op.execute(
        """
        UPDATE stored_files AS file
        SET
            failure_reason = object.failure_reason,
            sha256 = object.sha256,
            storage_state = object.storage_state::text::storage_state_enum,
            size_bytes = object.size_bytes,
            object_key = object.object_key,
            mime_type = object.mime_type
        FROM stored_objects AS object
        WHERE object.id = file.content_object_id
        """
    )
    for column_name in (
        "sha256",
        "storage_state",
        "size_bytes",
        "object_key",
        "mime_type",
    ):
        op.alter_column("stored_files", column_name, nullable=False)
    op.alter_column(
        "stored_files",
        "storage_state",
        server_default="pending",
    )

    op.drop_constraint(
        op.f("fk_stored_files_content_object_id_stored_objects"),
        "stored_files",
        type_="foreignkey",
    )
    op.drop_index(
        op.f("ix_stored_files_content_object_id"),
        table_name="stored_files",
    )
    op.drop_column("stored_files", "content_object_id")

    op.create_check_constraint(
        "sha256_format",
        "stored_files",
        "sha256 ~ '^[0-9a-f]{64}$'",
    )
    op.create_check_constraint(
        "positive_size",
        "stored_files",
        "size_bytes > 0",
    )
    op.create_unique_constraint(
        op.f("uq_stored_files_sha256"),
        "stored_files",
        ["sha256"],
    )
    op.create_unique_constraint(
        op.f("uq_stored_files_object_key"),
        "stored_files",
        ["object_key"],
    )
    op.create_index(
        op.f("ix_stored_files_storage_state"),
        "stored_files",
        ["storage_state"],
        unique=False,
    )

    op.drop_index(op.f("ix_stored_objects_storage_state"), table_name="stored_objects")
    op.drop_table("stored_objects")
    op.execute("DROP TYPE storage_state_enum_with_deleting")
