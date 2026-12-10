"""restore job event timestamp default

Revision ID: 3c5d9e7a1b2f
Revises: 8a7b6c5d4e3f
Create Date: 2026-12-10 09:55:00.000000
"""

from collections.abc import Sequence

from alembic import op

revision: str = "3c5d9e7a1b2f"
down_revision: str | None = "8a7b6c5d4e3f"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("ALTER TABLE job_events ALTER COLUMN created_at SET DEFAULT now()")


def downgrade() -> None:
    op.execute("ALTER TABLE job_events ALTER COLUMN created_at DROP DEFAULT")
