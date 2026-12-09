"""track generation file assets

Revision ID: 4596c6c4be01
Revises: e5226c29e951
Create Date: 2026-12-09 10:48:09.501426
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "4596c6c4be01"
down_revision: str | None = "e5226c29e951"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "stored_files",
        sa.Column("generation_job_id", sa.UUID(), nullable=True),
    )
    op.add_column(
        "stored_files",
        sa.Column("generation_attempt", sa.Integer(), nullable=True),
    )
    op.add_column(
        "stored_files",
        sa.Column("generation_role", sa.String(length=64), nullable=True),
    )
    op.create_index(
        op.f("ix_stored_files_generation_job_id"),
        "stored_files",
        ["generation_job_id"],
        unique=False,
    )
    op.create_unique_constraint(
        "uq_stored_files_generation_role",
        "stored_files",
        ["generation_job_id", "generation_attempt", "generation_role"],
    )
    op.create_foreign_key(
        op.f("fk_stored_files_generation_job_id_jobs"),
        "stored_files",
        "jobs",
        ["generation_job_id"],
        ["id"],
        ondelete="RESTRICT",
    )
    op.create_check_constraint(
        "generation_pair",
        "stored_files",
        "(generation_job_id IS NULL AND generation_attempt IS NULL "
        "AND generation_role IS NULL) "
        "OR (generation_job_id IS NOT NULL AND generation_attempt IS NOT NULL "
        "AND generation_role IS NOT NULL)",
    )
    op.create_check_constraint(
        "positive_generation_attempt",
        "stored_files",
        "generation_attempt IS NULL OR generation_attempt > 0",
    )


def downgrade() -> None:
    op.drop_constraint(
        "positive_generation_attempt",
        "stored_files",
        type_="check",
    )
    op.drop_constraint("generation_pair", "stored_files", type_="check")
    op.drop_constraint(
        op.f("fk_stored_files_generation_job_id_jobs"),
        "stored_files",
        type_="foreignkey",
    )
    op.drop_constraint(
        "uq_stored_files_generation_role",
        "stored_files",
        type_="unique",
    )
    op.drop_index(
        op.f("ix_stored_files_generation_job_id"),
        table_name="stored_files",
    )
    op.drop_column("stored_files", "generation_role")
    op.drop_column("stored_files", "generation_attempt")
    op.drop_column("stored_files", "generation_job_id")
