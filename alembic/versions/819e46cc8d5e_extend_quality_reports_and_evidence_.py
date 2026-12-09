"""extend quality reports and evidence verdicts

Revision ID: 819e46cc8d5e
Revises: ebcaeb0b1e60
Create Date: 2026-12-09 16:00:27.129528
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "819e46cc8d5e"
down_revision: str | None = "ebcaeb0b1e60"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("ALTER TYPE claim_verdict_enum ADD VALUE IF NOT EXISTS 'partially_supported'")
    op.execute("ALTER TYPE claim_verdict_enum ADD VALUE IF NOT EXISTS 'unverified'")
    op.execute("ALTER TYPE claim_verdict_enum ADD VALUE IF NOT EXISTS 'not_applicable'")
    op.execute("ALTER TYPE evidence_relation_enum ADD VALUE IF NOT EXISTS 'partially_supports'")
    op.execute("ALTER TYPE evidence_relation_enum ADD VALUE IF NOT EXISTS 'does_not_support'")
    op.execute("ALTER TYPE evidence_relation_enum ADD VALUE IF NOT EXISTS 'unverified'")
    op.create_unique_constraint(
        "uq_claim_evidence_article_id_id", "claim_evidence", ["article_id", "id"]
    )
    op.add_column("quality_findings", sa.Column("article_id", sa.UUID(), nullable=True))
    op.add_column("quality_findings", sa.Column("claim_evidence_id", sa.Uuid(), nullable=True))
    op.add_column(
        "quality_findings",
        sa.Column(
            "location",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
    )
    op.add_column(
        "quality_findings",
        sa.Column(
            "details",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
    )
    op.create_index(
        op.f("ix_quality_findings_article_id"), "quality_findings", ["article_id"], unique=False
    )
    op.create_index(
        op.f("ix_quality_findings_claim_evidence_id"),
        "quality_findings",
        ["claim_evidence_id"],
        unique=False,
    )
    op.create_foreign_key(
        "fk_quality_findings_claim_same_article",
        "quality_findings",
        "claims",
        ["article_id", "claim_id"],
        ["article_id", "id"],
        ondelete="RESTRICT",
    )
    op.create_foreign_key(
        op.f("fk_quality_findings_article_id_articles"),
        "quality_findings",
        "articles",
        ["article_id"],
        ["id"],
        ondelete="RESTRICT",
    )
    op.create_foreign_key(
        "fk_quality_findings_evidence_same_article",
        "quality_findings",
        "claim_evidence",
        ["article_id", "claim_evidence_id"],
        ["article_id", "id"],
        ondelete="RESTRICT",
    )
    op.add_column("quality_reports", sa.Column("article_id", sa.UUID(), nullable=True))
    op.add_column("quality_reports", sa.Column("error_message", sa.Text(), nullable=True))
    op.add_column(
        "quality_reports",
        sa.Column(
            "model_metadata",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
    )
    op.execute(
        """
        UPDATE quality_reports AS report
        SET article_id = version.article_id
        FROM article_versions AS version
        WHERE version.id = report.article_version_id
        """
    )
    op.alter_column("quality_reports", "article_id", nullable=False)
    op.execute("ALTER TABLE quality_findings DISABLE TRIGGER trg_quality_findings_append_only")
    op.execute(
        """
        UPDATE quality_findings AS finding
        SET article_id = report.article_id
        FROM quality_reports AS report
        WHERE report.id = finding.quality_report_id
        """
    )
    op.alter_column("quality_findings", "article_id", nullable=False)
    op.execute("ALTER TABLE quality_findings ENABLE TRIGGER trg_quality_findings_append_only")
    op.create_unique_constraint(
        "uq_quality_reports_article_id_id",
        "quality_reports",
        ["article_id", "id"],
    )
    op.create_index(
        op.f("ix_quality_reports_article_id"), "quality_reports", ["article_id"], unique=False
    )
    op.create_foreign_key(
        "fk_quality_reports_article_version_same_article",
        "quality_reports",
        "article_versions",
        ["article_id", "article_version_id"],
        ["article_id", "id"],
        ondelete="RESTRICT",
    )
    op.create_foreign_key(
        op.f("fk_quality_reports_article_id_articles"),
        "quality_reports",
        "articles",
        ["article_id"],
        ["id"],
        ondelete="RESTRICT",
    )
    op.drop_constraint(
        op.f("fk_quality_findings_quality_report_id_quality_reports"),
        "quality_findings",
        type_="foreignkey",
    )
    op.create_foreign_key(
        "fk_quality_findings_report_same_article",
        "quality_findings",
        "quality_reports",
        ["article_id", "quality_report_id"],
        ["article_id", "id"],
        ondelete="RESTRICT",
    )
    # ### end Alembic commands ###


def downgrade() -> None:
    # ### commands auto generated by Alembic - please adjust! ###
    op.drop_constraint(
        "fk_quality_findings_report_same_article", "quality_findings", type_="foreignkey"
    )
    op.create_foreign_key(
        op.f("fk_quality_findings_quality_report_id_quality_reports"),
        "quality_findings",
        "quality_reports",
        ["quality_report_id"],
        ["id"],
        ondelete="RESTRICT",
    )
    op.drop_constraint(
        op.f("fk_quality_reports_article_id_articles"), "quality_reports", type_="foreignkey"
    )
    op.drop_constraint(
        "fk_quality_reports_article_version_same_article", "quality_reports", type_="foreignkey"
    )
    op.drop_index(op.f("ix_quality_reports_article_id"), table_name="quality_reports")
    op.drop_constraint("uq_quality_reports_article_id_id", "quality_reports", type_="unique")
    op.drop_column("quality_reports", "model_metadata")
    op.drop_column("quality_reports", "error_message")
    op.drop_column("quality_reports", "article_id")
    op.drop_constraint(
        "fk_quality_findings_evidence_same_article", "quality_findings", type_="foreignkey"
    )
    op.drop_constraint(
        op.f("fk_quality_findings_article_id_articles"), "quality_findings", type_="foreignkey"
    )
    op.drop_constraint(
        "fk_quality_findings_claim_same_article", "quality_findings", type_="foreignkey"
    )
    op.drop_index(op.f("ix_quality_findings_claim_evidence_id"), table_name="quality_findings")
    op.drop_index(op.f("ix_quality_findings_article_id"), table_name="quality_findings")
    op.drop_column("quality_findings", "details")
    op.drop_column("quality_findings", "location")
    op.drop_column("quality_findings", "claim_evidence_id")
    op.drop_column("quality_findings", "article_id")
    op.drop_constraint("uq_claim_evidence_article_id_id", "claim_evidence", type_="unique")
    op.execute(
        """
        UPDATE claims
        SET verdict = 'needs_review'
        WHERE verdict IN ('partially_supported', 'unverified', 'not_applicable')
        """
    )
    op.execute("ALTER TYPE claim_verdict_enum RENAME TO claim_verdict_enum_new")
    op.execute("ALTER TABLE claims ALTER COLUMN verdict DROP DEFAULT")
    op.execute(
        "CREATE TYPE claim_verdict_enum AS ENUM "
        "('pending', 'supported', 'conflicted', 'unsupported', 'needs_review')"
    )
    op.execute(
        "ALTER TABLE claims ALTER COLUMN verdict TYPE claim_verdict_enum "
        "USING verdict::text::claim_verdict_enum"
    )
    op.execute("ALTER TABLE claims ALTER COLUMN verdict SET DEFAULT 'pending'::claim_verdict_enum")
    op.execute("DROP TYPE claim_verdict_enum_new")
    op.execute("ALTER TABLE claim_evidence DISABLE TRIGGER trg_claim_evidence_append_only")
    op.execute(
        """
        UPDATE claim_evidence
        SET relation = CASE
            WHEN relation = 'partially_supports' THEN 'supports'
            WHEN relation = 'does_not_support' THEN 'contradicts'
            WHEN relation = 'unverified' THEN 'context'
            ELSE relation::text
        END::evidence_relation_enum
        """
    )
    op.execute("ALTER TABLE claim_evidence ENABLE TRIGGER trg_claim_evidence_append_only")
    op.execute("ALTER TYPE evidence_relation_enum RENAME TO evidence_relation_enum_new")
    op.execute("CREATE TYPE evidence_relation_enum AS ENUM ('supports', 'contradicts', 'context')")
    op.execute(
        "ALTER TABLE claim_evidence ALTER COLUMN relation "
        "TYPE evidence_relation_enum "
        "USING relation::text::evidence_relation_enum"
    )
    op.execute("DROP TYPE evidence_relation_enum_new")
