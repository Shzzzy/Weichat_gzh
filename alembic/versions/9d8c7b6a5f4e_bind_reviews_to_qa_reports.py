"""bind reviews to immutable article versions and QA reports

Revision ID: 9d8c7b6a5f4e
Revises: 3c5d9e7a1b2f
Create Date: 2026-12-10 10:30:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "9d8c7b6a5f4e"
down_revision: str | None = "3c5d9e7a1b2f"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("reviews", sa.Column("article_id", sa.UUID(), nullable=True))
    op.add_column("reviews", sa.Column("quality_report_id", sa.UUID(), nullable=True))
    op.add_column(
        "reviews",
        sa.Column(
            "acknowledged_finding_ids",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
    )
    op.add_column(
        "reviews",
        sa.Column(
            "is_legacy_unbound",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
    )
    op.execute(
        """
        CREATE OR REPLACE FUNCTION prevent_history_mutation()
        RETURNS trigger
        LANGUAGE plpgsql
        AS $$
        BEGIN
            RAISE EXCEPTION '% is append-only', TG_ARGV[0];
        END;
        $$;
        """
    )
    op.execute(
        """
        DO $$
        BEGIN
            IF NOT EXISTS (
                SELECT 1
                FROM pg_trigger
                WHERE tgrelid = 'reviews'::regclass
                  AND tgname = 'trg_reviews_append_only'
            ) THEN
                CREATE TRIGGER trg_reviews_append_only
                BEFORE UPDATE OR DELETE ON reviews
                FOR EACH ROW
                EXECUTE FUNCTION prevent_history_mutation('review history');
            END IF;
        END;
        $$;
        """
    )
    op.execute("ALTER TABLE reviews DISABLE TRIGGER trg_reviews_append_only")
    op.execute(
        """
        UPDATE reviews AS review
        SET article_id = version.article_id
        FROM article_versions AS version
        WHERE version.id = review.article_version_id
        """
    )
    op.execute(
        """
        UPDATE reviews
        SET is_legacy_unbound = true
        WHERE quality_report_id IS NULL
        """
    )
    op.execute("ALTER TABLE reviews ENABLE TRIGGER trg_reviews_append_only")
    op.alter_column("reviews", "article_id", nullable=False)
    op.create_index(op.f("ix_reviews_article_id"), "reviews", ["article_id"], unique=False)
    op.create_index(
        op.f("ix_reviews_quality_report_id"),
        "reviews",
        ["quality_report_id"],
        unique=False,
    )
    op.create_unique_constraint(
        "uq_reviews_article_id_id",
        "reviews",
        ["article_id", "id"],
    )
    op.create_foreign_key(
        op.f("fk_reviews_article_id_articles"),
        "reviews",
        "articles",
        ["article_id"],
        ["id"],
        ondelete="RESTRICT",
    )
    op.create_foreign_key(
        "fk_reviews_article_version_same_article",
        "reviews",
        "article_versions",
        ["article_id", "article_version_id"],
        ["article_id", "id"],
        ondelete="RESTRICT",
    )
    op.create_foreign_key(
        "fk_reviews_quality_report_same_article",
        "reviews",
        "quality_reports",
        ["article_id", "quality_report_id"],
        ["article_id", "id"],
        ondelete="RESTRICT",
    )
    op.create_check_constraint(
        op.f("ck_reviews_acknowledged_finding_ids_array"),
        "reviews",
        "jsonb_typeof(acknowledged_finding_ids) = 'array'",
    )
    op.create_check_constraint(
        op.f("ck_reviews_quality_report_required_for_bound_review"),
        "reviews",
        "is_legacy_unbound OR quality_report_id IS NOT NULL",
    )
    op.create_check_constraint(
        op.f("ck_reviews_reviewer_not_blank"),
        "reviews",
        "length(btrim(reviewer)) > 0",
    )

    op.execute(
        """
        CREATE FUNCTION validate_review_binding()
        RETURNS trigger
        LANGUAGE plpgsql
        AS $$
        DECLARE
            version_article_id UUID;
            version_snapshot_hash VARCHAR(64);
            report_article_id UUID;
            report_version_id UUID;
            report_snapshot_hash VARCHAR(64);
            report_status TEXT;
            acknowledged_count INTEGER;
            valid_acknowledged_count INTEGER;
            warning_count INTEGER;
            acknowledged_warning_count INTEGER;
        BEGIN
            IF NEW.is_legacy_unbound THEN
                RAISE EXCEPTION
                    'new review cannot use legacy unbound binding';
            END IF;
            IF NEW.quality_report_id IS NULL THEN
                RAISE EXCEPTION
                    'bound review requires quality_report_id';
            END IF;

            SELECT article_id, snapshot_hash
            INTO version_article_id, version_snapshot_hash
            FROM article_versions
            WHERE id = NEW.article_version_id;
            IF NOT FOUND THEN
                RAISE EXCEPTION 'review article version does not exist';
            END IF;
            IF version_article_id <> NEW.article_id THEN
                RAISE EXCEPTION
                    'review article_id does not match article version';
            END IF;
            IF version_snapshot_hash <> NEW.snapshot_hash THEN
                RAISE EXCEPTION
                    'review snapshot_hash does not match article version';
            END IF;

            SELECT
                article_id,
                article_version_id,
                snapshot_hash,
                status::text
            INTO
                report_article_id,
                report_version_id,
                report_snapshot_hash,
                report_status
            FROM quality_reports
            WHERE id = NEW.quality_report_id;
            IF NOT FOUND THEN
                RAISE EXCEPTION 'review quality report does not exist';
            END IF;
            IF report_article_id <> NEW.article_id THEN
                RAISE EXCEPTION
                    'review quality report belongs to another article';
            END IF;
            IF report_version_id <> NEW.article_version_id THEN
                RAISE EXCEPTION
                    'review quality report belongs to another article version';
            END IF;
            IF report_snapshot_hash <> NEW.snapshot_hash THEN
                RAISE EXCEPTION
                    'review quality report snapshot_hash does not match';
            END IF;
            IF NEW.decision = 'approved'
                AND report_status NOT IN ('passed', 'conditional') THEN
                RAISE EXCEPTION
                    'approved review requires passed or conditional quality report';
            END IF;

            acknowledged_count :=
                jsonb_array_length(NEW.acknowledged_finding_ids);
            SELECT count(*)
            INTO valid_acknowledged_count
            FROM jsonb_array_elements_text(
                NEW.acknowledged_finding_ids
            ) AS acknowledged(finding_id)
            WHERE EXISTS (
                SELECT 1
                FROM quality_findings AS finding
                WHERE finding.quality_report_id = NEW.quality_report_id
                  AND finding.id::text = acknowledged.finding_id
            );
            IF valid_acknowledged_count <> acknowledged_count THEN
                RAISE EXCEPTION
                    'acknowledged findings must belong to the bound quality report';
            END IF;

            IF NEW.decision = 'approved' AND report_status = 'conditional' THEN
                SELECT count(*)
                INTO warning_count
                FROM quality_findings
                WHERE quality_report_id = NEW.quality_report_id
                  AND severity = 'warning';

                SELECT count(*)
                INTO acknowledged_warning_count
                FROM quality_findings AS finding
                WHERE finding.quality_report_id = NEW.quality_report_id
                  AND finding.severity = 'warning'
                  AND EXISTS (
                      SELECT 1
                      FROM jsonb_array_elements_text(
                          NEW.acknowledged_finding_ids
                      ) AS acknowledged(finding_id)
                      WHERE acknowledged.finding_id = finding.id::text
                  );
                IF acknowledged_warning_count <> warning_count THEN
                    RAISE EXCEPTION
                        'approved conditional review must acknowledge every WARNING Finding';
                END IF;
            END IF;

            RETURN NEW;
        END;
        $$;
        """
    )
    op.execute(
        """
        CREATE TRIGGER trg_reviews_validate_binding
        BEFORE INSERT ON reviews
        FOR EACH ROW EXECUTE FUNCTION validate_review_binding();
        """
    )

    op.execute(
        """
        CREATE FUNCTION validate_article_version_audit_review_binding()
        RETURNS trigger
        LANGUAGE plpgsql
        AS $$
        DECLARE
            review_decision TEXT;
        BEGIN
            IF OLD.audit_status = 'pending_review'
                AND NEW.audit_status IS DISTINCT FROM OLD.audit_status
                AND NEW.audit_status IN ('approved', 'returned', 'rejected') THEN
                SELECT decision::text
                INTO review_decision
                FROM reviews
                WHERE article_id = NEW.article_id
                  AND article_version_id = NEW.id
                  AND snapshot_hash = NEW.snapshot_hash
                  AND is_legacy_unbound = false
                ORDER BY created_at DESC, id DESC
                LIMIT 1;
                IF NOT FOUND THEN
                    RAISE EXCEPTION
                        'article audit_status % requires matching review',
                        NEW.audit_status;
                END IF;
                IF review_decision <> NEW.audit_status::text THEN
                    RAISE EXCEPTION
                        'article audit_status % does not match review decision %',
                        NEW.audit_status,
                        review_decision;
                END IF;
            END IF;
            RETURN NEW;
        END;
        $$;
        """
    )
    op.execute(
        """
        CREATE TRIGGER trg_article_versions_audit_review_binding
        BEFORE UPDATE OF audit_status ON article_versions
        FOR EACH ROW
        EXECUTE FUNCTION validate_article_version_audit_review_binding();
        """
    )


def downgrade() -> None:
    op.execute(
        "DROP TRIGGER trg_article_versions_audit_review_binding "
        "ON article_versions"
    )
    op.execute("DROP FUNCTION validate_article_version_audit_review_binding()")
    op.execute("DROP TRIGGER trg_reviews_validate_binding ON reviews")
    op.execute("DROP FUNCTION validate_review_binding()")
    op.drop_constraint(
        op.f("ck_reviews_reviewer_not_blank"),
        "reviews",
        type_="check",
    )
    op.drop_constraint(
        op.f("ck_reviews_quality_report_required_for_bound_review"),
        "reviews",
        type_="check",
    )
    op.drop_constraint(
        op.f("ck_reviews_acknowledged_finding_ids_array"),
        "reviews",
        type_="check",
    )
    op.drop_constraint(
        "fk_reviews_quality_report_same_article",
        "reviews",
        type_="foreignkey",
    )
    op.drop_constraint(
        "fk_reviews_article_version_same_article",
        "reviews",
        type_="foreignkey",
    )
    op.drop_constraint(
        op.f("fk_reviews_article_id_articles"),
        "reviews",
        type_="foreignkey",
    )
    op.drop_constraint(
        "uq_reviews_article_id_id",
        "reviews",
        type_="unique",
    )
    op.drop_index(op.f("ix_reviews_quality_report_id"), table_name="reviews")
    op.drop_index(op.f("ix_reviews_article_id"), table_name="reviews")
    op.drop_column("reviews", "is_legacy_unbound")
    op.drop_column("reviews", "acknowledged_finding_ids")
    op.drop_column("reviews", "quality_report_id")
    op.drop_column("reviews", "article_id")
