"""enforce cross article and publish gate

Revision ID: 103e7c499831
Revises: 1fa5523d3f2e
Create Date: 2026-12-08 14:08:45.498015
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "103e7c499831"
down_revision: str | None = "1fa5523d3f2e"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "article_version_sources",
        sa.Column("article_id", sa.Uuid(), nullable=True),
    )
    op.add_column(
        "claims",
        sa.Column("article_id", sa.Uuid(), nullable=True),
    )
    op.add_column(
        "claim_evidence",
        sa.Column("article_id", sa.Uuid(), nullable=True),
    )

    op.execute(
        """
        UPDATE article_version_sources AS association
        SET article_id = version.article_id
        FROM article_versions AS version
        WHERE version.id = association.article_version_id
        """
    )
    op.execute(
        """
        UPDATE claims AS claim
        SET article_id = version.article_id
        FROM article_versions AS version
        WHERE version.id = claim.article_version_id
        """
    )
    op.execute(
        """
        UPDATE claim_evidence AS evidence
        SET article_id = claim.article_id
        FROM claims AS claim
        WHERE claim.id = evidence.claim_id
        """
    )

    op.create_unique_constraint(
        "uq_source_documents_article_id_id",
        "source_documents",
        ["article_id", "id"],
    )
    op.create_unique_constraint(
        "uq_claims_article_id_id",
        "claims",
        ["article_id", "id"],
    )

    op.create_foreign_key(
        "fk_article_version_sources_article_id_articles",
        "article_version_sources",
        "articles",
        ["article_id"],
        ["id"],
        ondelete="RESTRICT",
    )
    op.create_foreign_key(
        "fk_claims_article_id_articles",
        "claims",
        "articles",
        ["article_id"],
        ["id"],
        ondelete="RESTRICT",
    )
    op.create_foreign_key(
        "fk_claim_evidence_article_id_articles",
        "claim_evidence",
        "articles",
        ["article_id"],
        ["id"],
        ondelete="RESTRICT",
    )

    op.alter_column("article_version_sources", "article_id", nullable=False)
    op.alter_column("claims", "article_id", nullable=False)
    op.alter_column("claim_evidence", "article_id", nullable=False)

    op.create_foreign_key(
        "fk_article_version_sources_article_version_same_article",
        "article_version_sources",
        "article_versions",
        ["article_id", "article_version_id"],
        ["article_id", "id"],
        ondelete="RESTRICT",
    )
    op.create_foreign_key(
        "fk_article_version_sources_source_same_article",
        "article_version_sources",
        "source_documents",
        ["article_id", "source_document_id"],
        ["article_id", "id"],
        ondelete="RESTRICT",
    )
    op.create_foreign_key(
        "fk_claims_article_version_same_article",
        "claims",
        "article_versions",
        ["article_id", "article_version_id"],
        ["article_id", "id"],
        ondelete="RESTRICT",
    )
    op.create_foreign_key(
        "fk_claim_evidence_claim_same_article",
        "claim_evidence",
        "claims",
        ["article_id", "claim_id"],
        ["article_id", "id"],
        ondelete="RESTRICT",
    )
    op.create_foreign_key(
        "fk_claim_evidence_source_same_article",
        "claim_evidence",
        "source_documents",
        ["article_id", "source_document_id"],
        ["article_id", "id"],
        ondelete="RESTRICT",
    )

    op.create_unique_constraint(
        "uq_article_version_sources_version_source",
        "article_version_sources",
        ["article_version_id", "source_document_id"],
    )
    op.create_check_constraint(
        op.f("ck_article_version_sources_positive_ordinal"),
        "article_version_sources",
        "ordinal > 0",
    )
    op.create_index(
        "ix_article_version_sources_article_id",
        "article_version_sources",
        ["article_id"],
    )
    op.create_index(
        "ix_claims_article_id",
        "claims",
        ["article_id"],
    )
    op.create_index(
        "ix_claim_evidence_article_id",
        "claim_evidence",
        ["article_id"],
    )

    op.execute(
        """
        CREATE FUNCTION prevent_claim_identity_mutation()
        RETURNS trigger
        LANGUAGE plpgsql
        AS $$
        BEGIN
            IF (
                NEW.id,
                NEW.article_id,
                NEW.article_version_id,
                NEW.claim_text,
                NEW.claim_type,
                NEW.location,
                NEW.risk_level,
                NEW.claim_hash,
                NEW.created_at
            ) IS DISTINCT FROM (
                OLD.id,
                OLD.article_id,
                OLD.article_version_id,
                OLD.claim_text,
                OLD.claim_type,
                OLD.location,
                OLD.risk_level,
                OLD.claim_hash,
                OLD.created_at
            ) THEN
                RAISE EXCEPTION 'claim identity fields are immutable';
            END IF;

            RETURN NEW;
        END;
        $$;
        """
    )
    op.execute(
        """
        CREATE TRIGGER trg_claims_identity_immutable
        BEFORE UPDATE ON claims
        FOR EACH ROW EXECUTE FUNCTION prevent_claim_identity_mutation();
        """
    )

    op.execute(
        """
        CREATE OR REPLACE FUNCTION validate_article_version_status_transition()
        RETURNS trigger
        LANGUAGE plpgsql
        AS $$
        BEGIN
            IF TG_OP = 'INSERT' THEN
                IF NEW.production_status NOT IN ('pending', 'generated') THEN
                    RAISE EXCEPTION
                        'article version initial production_status is invalid: %',
                        NEW.production_status;
                END IF;
                IF NEW.audit_status <> 'not_submitted' THEN
                    RAISE EXCEPTION
                        'article version initial audit_status must be not_submitted';
                END IF;
                IF NEW.publication_status <> 'not_entered' THEN
                    RAISE EXCEPTION
                        'article version initial publication_status must be not_entered';
                END IF;
                RETURN NEW;
            END IF;

            IF NEW.production_status IS DISTINCT FROM OLD.production_status
            AND NOT (
                (OLD.production_status = 'pending'
                    AND NEW.production_status IN ('running', 'terminated'))
                OR (OLD.production_status = 'running'
                    AND NEW.production_status IN (
                        'generated', 'failed', 'needs_attention', 'terminated'
                    ))
                OR (OLD.production_status = 'failed'
                    AND NEW.production_status IN ('running', 'needs_attention'))
                OR (OLD.production_status = 'needs_attention'
                    AND NEW.production_status IN ('running', 'terminated'))
            ) THEN
                RAISE EXCEPTION
                    'invalid production_status transition: % -> %',
                    OLD.production_status,
                    NEW.production_status;
            END IF;

            IF NEW.audit_status IS DISTINCT FROM OLD.audit_status
            AND NOT (
                (OLD.audit_status = 'not_submitted'
                    AND NEW.audit_status = 'pending_review')
                OR (OLD.audit_status = 'pending_review'
                    AND NEW.audit_status IN ('approved', 'returned', 'rejected'))
            ) THEN
                RAISE EXCEPTION
                    'invalid audit_status transition: % -> %',
                    OLD.audit_status,
                    NEW.audit_status;
            END IF;

            IF NEW.publication_status IS DISTINCT FROM OLD.publication_status
            AND NOT (
                (OLD.publication_status = 'not_entered'
                    AND NEW.publication_status IN ('scheduled', 'manual_handoff_pending'))
                OR (OLD.publication_status = 'scheduled'
                    AND NEW.publication_status IN (
                        'publishing', 'manual_handoff_pending', 'not_entered'
                    ))
                OR (OLD.publication_status = 'publishing'
                    AND NEW.publication_status IN ('published', 'failed', 'unknown'))
                OR (OLD.publication_status = 'manual_handoff_pending'
                    AND NEW.publication_status IN (
                        'manual_confirmation_pending', 'not_entered'
                    ))
                OR (OLD.publication_status = 'manual_confirmation_pending'
                    AND NEW.publication_status IN (
                        'published', 'unknown', 'manual_handoff_pending'
                    ))
                OR (OLD.publication_status = 'failed'
                    AND NEW.publication_status IN (
                        'scheduled', 'manual_handoff_pending', 'unknown', 'not_entered'
                    ))
                OR (OLD.publication_status = 'unknown'
                    AND NEW.publication_status IN (
                        'published', 'failed', 'manual_confirmation_pending'
                    ))
            ) THEN
                RAISE EXCEPTION
                    'invalid publication_status transition: % -> %',
                    OLD.publication_status,
                    NEW.publication_status;
            END IF;

            IF NEW.publication_status IN (
                'scheduled',
                'publishing',
                'manual_handoff_pending',
                'manual_confirmation_pending'
            ) THEN
                IF NEW.audit_status <> 'approved' THEN
                    RAISE EXCEPTION
                        'publication_status % requires audit_status=approved',
                        NEW.publication_status;
                END IF;
                IF NEW.production_status <> 'generated' THEN
                    RAISE EXCEPTION
                        'publication_status % requires production_status=generated',
                        NEW.publication_status;
                END IF;
            END IF;

            RETURN NEW;
        END;
        $$;
        """
    )


def downgrade() -> None:
    op.execute(
        """
        CREATE OR REPLACE FUNCTION validate_article_version_status_transition()
        RETURNS trigger
        LANGUAGE plpgsql
        AS $$
        BEGIN
            IF TG_OP = 'INSERT' THEN
                IF NEW.production_status NOT IN ('pending', 'generated') THEN
                    RAISE EXCEPTION
                        'article version initial production_status is invalid: %',
                        NEW.production_status;
                END IF;
                IF NEW.audit_status <> 'not_submitted' THEN
                    RAISE EXCEPTION
                        'article version initial audit_status must be not_submitted';
                END IF;
                IF NEW.publication_status <> 'not_entered' THEN
                    RAISE EXCEPTION
                        'article version initial publication_status must be not_entered';
                END IF;
                RETURN NEW;
            END IF;

            IF NEW.production_status IS DISTINCT FROM OLD.production_status
            AND NOT (
                (OLD.production_status = 'pending'
                    AND NEW.production_status IN ('running', 'terminated'))
                OR (OLD.production_status = 'running'
                    AND NEW.production_status IN (
                        'generated', 'failed', 'needs_attention', 'terminated'
                    ))
                OR (OLD.production_status = 'failed'
                    AND NEW.production_status IN ('running', 'needs_attention'))
                OR (OLD.production_status = 'needs_attention'
                    AND NEW.production_status IN ('running', 'terminated'))
            ) THEN
                RAISE EXCEPTION
                    'invalid production_status transition: % -> %',
                    OLD.production_status,
                    NEW.production_status;
            END IF;

            IF NEW.audit_status IS DISTINCT FROM OLD.audit_status
            AND NOT (
                (OLD.audit_status = 'not_submitted'
                    AND NEW.audit_status = 'pending_review')
                OR (OLD.audit_status = 'pending_review'
                    AND NEW.audit_status IN ('approved', 'returned', 'rejected'))
            ) THEN
                RAISE EXCEPTION
                    'invalid audit_status transition: % -> %',
                    OLD.audit_status,
                    NEW.audit_status;
            END IF;

            IF NEW.publication_status IS DISTINCT FROM OLD.publication_status
            AND NOT (
                (OLD.publication_status = 'not_entered'
                    AND NEW.publication_status IN ('scheduled', 'manual_handoff_pending'))
                OR (OLD.publication_status = 'scheduled'
                    AND NEW.publication_status IN (
                        'publishing', 'manual_handoff_pending', 'not_entered'
                    ))
                OR (OLD.publication_status = 'publishing'
                    AND NEW.publication_status IN ('published', 'failed', 'unknown'))
                OR (OLD.publication_status = 'manual_handoff_pending'
                    AND NEW.publication_status IN (
                        'manual_confirmation_pending', 'not_entered'
                    ))
                OR (OLD.publication_status = 'manual_confirmation_pending'
                    AND NEW.publication_status IN (
                        'published', 'unknown', 'manual_handoff_pending'
                    ))
                OR (OLD.publication_status = 'failed'
                    AND NEW.publication_status IN (
                        'scheduled', 'manual_handoff_pending', 'unknown', 'not_entered'
                    ))
                OR (OLD.publication_status = 'unknown'
                    AND NEW.publication_status IN (
                        'published', 'failed', 'manual_confirmation_pending'
                    ))
            ) THEN
                RAISE EXCEPTION
                    'invalid publication_status transition: % -> %',
                    OLD.publication_status,
                    NEW.publication_status;
            END IF;

            RETURN NEW;
        END;
        $$;
        """
    )
    op.execute("DROP TRIGGER trg_claims_identity_immutable ON claims")
    op.execute("DROP FUNCTION prevent_claim_identity_mutation()")

    op.drop_index("ix_claim_evidence_article_id", table_name="claim_evidence")
    op.drop_index("ix_claims_article_id", table_name="claims")
    op.drop_index(
        "ix_article_version_sources_article_id",
        table_name="article_version_sources",
    )
    op.drop_constraint(
        op.f("ck_article_version_sources_positive_ordinal"),
        "article_version_sources",
        type_="check",
    )
    op.drop_constraint(
        "uq_article_version_sources_version_source",
        "article_version_sources",
        type_="unique",
    )

    op.drop_constraint(
        "fk_claim_evidence_source_same_article",
        "claim_evidence",
        type_="foreignkey",
    )
    op.drop_constraint(
        "fk_claim_evidence_claim_same_article",
        "claim_evidence",
        type_="foreignkey",
    )
    op.drop_constraint(
        "fk_claims_article_version_same_article",
        "claims",
        type_="foreignkey",
    )
    op.drop_constraint(
        "fk_article_version_sources_source_same_article",
        "article_version_sources",
        type_="foreignkey",
    )
    op.drop_constraint(
        "fk_article_version_sources_article_version_same_article",
        "article_version_sources",
        type_="foreignkey",
    )

    op.drop_constraint(
        "fk_claim_evidence_article_id_articles",
        "claim_evidence",
        type_="foreignkey",
    )
    op.drop_constraint(
        "fk_claims_article_id_articles",
        "claims",
        type_="foreignkey",
    )
    op.drop_constraint(
        "fk_article_version_sources_article_id_articles",
        "article_version_sources",
        type_="foreignkey",
    )
    op.drop_constraint("uq_claims_article_id_id", "claims", type_="unique")
    op.drop_constraint(
        "uq_source_documents_article_id_id",
        "source_documents",
        type_="unique",
    )

    op.drop_column("claim_evidence", "article_id")
    op.drop_column("claims", "article_id")
    op.drop_column("article_version_sources", "article_id")
