"""add stored file lifecycle and image derivation

Revision ID: a4d1f7c2b9e0
Revises: 103e7c499831
Create Date: 2026-12-08 18:30:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "a4d1f7c2b9e0"
down_revision: str | None = "103e7c499831"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    storage_state_enum = sa.Enum(
        "pending",
        "ready",
        "failed",
        name="storage_state_enum",
    )
    storage_state_enum.create(op.get_bind(), checkfirst=False)

    op.add_column(
        "stored_files",
        sa.Column(
            "storage_state",
            storage_state_enum,
            server_default="pending",
            nullable=False,
        ),
    )
    op.add_column(
        "stored_files",
        sa.Column("failure_reason", sa.Text(), nullable=True),
    )
    op.add_column(
        "stored_files",
        sa.Column("derived_from_file_id", sa.Uuid(), nullable=True),
    )
    op.add_column(
        "stored_files",
        sa.Column("derivation_type", sa.String(length=64), nullable=True),
    )
    op.create_foreign_key(
        "fk_stored_files_derived_from_file_id_stored_files",
        "stored_files",
        "stored_files",
        ["derived_from_file_id"],
        ["id"],
        ondelete="RESTRICT",
    )
    op.create_check_constraint(
        "derivation_pair",
        "stored_files",
        "(derived_from_file_id IS NULL AND derivation_type IS NULL) "
        "OR (derived_from_file_id IS NOT NULL AND derivation_type IS NOT NULL)",
    )
    op.create_index(
        "ix_stored_files_storage_state",
        "stored_files",
        ["storage_state"],
    )
    op.create_index(
        "ix_stored_files_derived_from_file_id",
        "stored_files",
        ["derived_from_file_id"],
    )


def downgrade() -> None:
    op.drop_index("ix_stored_files_derived_from_file_id", table_name="stored_files")
    op.drop_index("ix_stored_files_storage_state", table_name="stored_files")
    op.drop_constraint(
        "derivation_pair",
        "stored_files",
        type_="check",
    )
    op.drop_constraint(
        "fk_stored_files_derived_from_file_id_stored_files",
        "stored_files",
        type_="foreignkey",
    )
    op.drop_column("stored_files", "derivation_type")
    op.drop_column("stored_files", "derived_from_file_id")
    op.drop_column("stored_files", "failure_reason")
    op.drop_column("stored_files", "storage_state")
    sa.Enum(name="storage_state_enum").drop(op.get_bind(), checkfirst=False)
