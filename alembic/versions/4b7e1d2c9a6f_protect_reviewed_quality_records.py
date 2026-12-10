"""protect quality evidence referenced by completed reviews

Revision ID: 4b7e1d2c9a6f
Revises: 9d8c7b6a5f4e
Create Date: 2026-12-10 11:20:00.000000
"""

from collections.abc import Sequence

from alembic import op

revision: str = "4b7e1d2c9a6f"
down_revision: str | None = "9d8c7b6a5f4e"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        """
        CREATE FUNCTION lock_review_binding_report()
        RETURNS trigger
        LANGUAGE plpgsql
        AS $$
        BEGIN
            IF NEW.quality_report_id IS NOT NULL THEN
                PERFORM pg_advisory_xact_lock(
                    hashtextextended(NEW.quality_report_id::text, 0)
                );
            END IF;
            RETURN NEW;
        END;
        $$;
        """
    )
    op.execute(
        """
        CREATE TRIGGER trg_reviews_lock_binding
        BEFORE INSERT ON reviews
        FOR EACH ROW EXECUTE FUNCTION lock_review_binding_report();
        """
    )

    op.execute(
        """
        CREATE FUNCTION protect_reviewed_quality_report()
        RETURNS trigger
        LANGUAGE plpgsql
        AS $$
        BEGIN
            PERFORM pg_advisory_xact_lock(
                hashtextextended(OLD.id::text, 0)
            );
            IF EXISTS (
                SELECT 1
                FROM reviews
                WHERE quality_report_id = OLD.id
                  AND is_legacy_unbound = false
            ) THEN
                RAISE EXCEPTION
                    'reviewed quality report is immutable';
            END IF;
            IF TG_OP = 'DELETE' THEN
                RETURN OLD;
            END IF;
            RETURN NEW;
        END;
        $$;
        """
    )
    op.execute(
        """
        CREATE TRIGGER trg_quality_reports_a_reviewed_immutable
        BEFORE UPDATE OR DELETE ON quality_reports
        FOR EACH ROW
        EXECUTE FUNCTION protect_reviewed_quality_report();
        """
    )

    op.execute(
        """
        CREATE FUNCTION protect_reviewed_quality_finding()
        RETURNS trigger
        LANGUAGE plpgsql
        AS $$
        DECLARE
            old_report_id UUID;
            new_report_id UUID;
        BEGIN
            IF TG_OP <> 'INSERT' THEN
                old_report_id := OLD.quality_report_id;
            END IF;
            IF TG_OP <> 'DELETE' THEN
                new_report_id := NEW.quality_report_id;
            END IF;

            IF old_report_id IS NOT NULL AND new_report_id IS NOT NULL
                AND old_report_id <> new_report_id THEN
                IF old_report_id::text < new_report_id::text THEN
                    PERFORM pg_advisory_xact_lock(
                        hashtextextended(old_report_id::text, 0)
                    );
                    PERFORM pg_advisory_xact_lock(
                        hashtextextended(new_report_id::text, 0)
                    );
                ELSE
                    PERFORM pg_advisory_xact_lock(
                        hashtextextended(new_report_id::text, 0)
                    );
                    PERFORM pg_advisory_xact_lock(
                        hashtextextended(old_report_id::text, 0)
                    );
                END IF;
            ELSE
                IF old_report_id IS NOT NULL THEN
                    PERFORM pg_advisory_xact_lock(
                        hashtextextended(old_report_id::text, 0)
                    );
                END IF;
                IF new_report_id IS NOT NULL
                    AND new_report_id IS DISTINCT FROM old_report_id THEN
                    PERFORM pg_advisory_xact_lock(
                        hashtextextended(new_report_id::text, 0)
                    );
                END IF;
            END IF;

            IF (
                old_report_id IS NOT NULL
                AND EXISTS (
                    SELECT 1
                    FROM reviews
                    WHERE quality_report_id = old_report_id
                      AND is_legacy_unbound = false
                )
            ) OR (
                new_report_id IS NOT NULL
                AND EXISTS (
                    SELECT 1
                    FROM reviews
                    WHERE quality_report_id = new_report_id
                      AND is_legacy_unbound = false
                )
            ) THEN
                RAISE EXCEPTION
                    'reviewed quality finding history is immutable';
            END IF;

            IF TG_OP = 'DELETE' THEN
                RETURN OLD;
            END IF;
            RETURN NEW;
        END;
        $$;
        """
    )
    op.execute(
        """
        CREATE TRIGGER trg_quality_findings_a_reviewed_immutable
        BEFORE INSERT OR UPDATE OR DELETE ON quality_findings
        FOR EACH ROW
        EXECUTE FUNCTION protect_reviewed_quality_finding();
        """
    )


def downgrade() -> None:
    op.execute(
        "DROP TRIGGER trg_quality_findings_a_reviewed_immutable "
        "ON quality_findings"
    )
    op.execute("DROP FUNCTION protect_reviewed_quality_finding()")
    op.execute(
        "DROP TRIGGER trg_quality_reports_a_reviewed_immutable "
        "ON quality_reports"
    )
    op.execute("DROP FUNCTION protect_reviewed_quality_report()")
    op.execute("DROP TRIGGER trg_reviews_lock_binding ON reviews")
    op.execute("DROP FUNCTION lock_review_binding_report()")
