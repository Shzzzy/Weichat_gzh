"""enforce quality finding evidence claim ownership

Revision ID: 8a7b6c5d4e3f
Revises: 819e46cc8d5e
Create Date: 2026-12-09 16:30:00.000000
"""

from collections.abc import Sequence

from alembic import op

revision: str = "8a7b6c5d4e3f"
down_revision: str | None = "819e46cc8d5e"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_unique_constraint(
        "uq_claim_evidence_article_claim_id_id",
        "claim_evidence",
        ["article_id", "claim_id", "id"],
    )
    op.drop_constraint(
        "fk_quality_findings_evidence_same_article",
        "quality_findings",
        type_="foreignkey",
    )
    op.create_foreign_key(
        "fk_quality_findings_evidence_same_claim",
        "quality_findings",
        "claim_evidence",
        ["article_id", "claim_id", "claim_evidence_id"],
        ["article_id", "claim_id", "id"],
        ondelete="RESTRICT",
    )


def downgrade() -> None:
    op.drop_constraint(
        "fk_quality_findings_evidence_same_claim",
        "quality_findings",
        type_="foreignkey",
    )
    op.create_foreign_key(
        "fk_quality_findings_evidence_same_article",
        "quality_findings",
        "claim_evidence",
        ["article_id", "claim_evidence_id"],
        ["article_id", "id"],
        ondelete="RESTRICT",
    )
    op.drop_constraint(
        "uq_claim_evidence_article_claim_id_id",
        "claim_evidence",
        type_="unique",
    )
