"""enforce full publication eligibility

Revision ID: d7c1e4a9b2f3
Revises: 4b7e1d2c9a6f
Create Date: 2026-12-11 11:30:00.000000
"""

from collections.abc import Sequence

from alembic import op

revision: str = "d7c1e4a9b2f3"
down_revision: str | None = "4b7e1d2c9a6f"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        """
        CREATE FUNCTION lock_quality_report_version_for_publication()
        RETURNS trigger
        LANGUAGE plpgsql
        AS $$
        BEGIN
            PERFORM pg_advisory_xact_lock(
                hashtextextended(
                    'publication-version:' || NEW.article_version_id::text,
                    0
                )
            );
            RETURN NEW;
        END;
        $$;
        """
    )
    op.execute(
        """
        CREATE TRIGGER trg_quality_reports_lock_publication_scope
        BEFORE INSERT ON quality_reports
        FOR EACH ROW
        EXECUTE FUNCTION lock_quality_report_version_for_publication();
        """
    )

    op.execute(
        """
        CREATE FUNCTION enforce_article_version_publication_eligibility()
        RETURNS trigger
        LANGUAGE plpgsql
        AS $$
        DECLARE
            current_version_id UUID;
            latest_report_id UUID;
            latest_report_status TEXT;
            latest_report_snapshot_hash VARCHAR(64);
            latest_review_id UUID;
            latest_review_report_id UUID;
            latest_review_decision TEXT;
            latest_review_acknowledged JSONB;
            acknowledged_count INTEGER;
            valid_acknowledged_count INTEGER;
            warning_count INTEGER;
            acknowledged_warning_count INTEGER;
        BEGIN
            IF NEW.publication_status IS NOT DISTINCT FROM OLD.publication_status
                OR NEW.publication_status NOT IN (
                    'scheduled',
                    'publishing',
                    'manual_handoff_pending',
                    'manual_confirmation_pending'
                ) THEN
                RETURN NEW;
            END IF;

            PERFORM pg_advisory_xact_lock(
                hashtextextended(
                    'publication-version:' || NEW.id::text,
                    0
                )
            );

            SELECT article.current_version_id
            INTO current_version_id
            FROM articles AS article
            WHERE article.id = NEW.article_id;
            IF NOT FOUND OR current_version_id IS DISTINCT FROM NEW.id THEN
                RAISE EXCEPTION
                    'publication eligibility failed: version is not article current version';
            END IF;
            IF NEW.production_status <> 'generated' THEN
                RAISE EXCEPTION
                    'publication eligibility failed: production_status must be generated';
            END IF;
            IF NEW.audit_status <> 'approved' THEN
                RAISE EXCEPTION
                    'publication eligibility failed: audit_status must be approved';
            END IF;

            SELECT
                report.id,
                report.status::text,
                report.snapshot_hash
            INTO
                latest_report_id,
                latest_report_status,
                latest_report_snapshot_hash
            FROM quality_reports AS report
            WHERE report.article_id = NEW.article_id
              AND report.article_version_id = NEW.id
            ORDER BY report.run_no DESC, report.id DESC
            LIMIT 1;
            IF NOT FOUND THEN
                RAISE EXCEPTION
                    'publication eligibility failed: latest QA report is missing';
            END IF;
            IF latest_report_snapshot_hash <> NEW.snapshot_hash THEN
                RAISE EXCEPTION
                    'publication eligibility failed: latest QA report snapshot_hash does not match';
            END IF;
            IF latest_report_status NOT IN ('passed', 'conditional') THEN
                RAISE EXCEPTION
                    'publication eligibility failed: latest QA report is not passed or conditional';
            END IF;

            SELECT
                review.id,
                review.quality_report_id,
                review.decision::text,
                review.acknowledged_finding_ids
            INTO
                latest_review_id,
                latest_review_report_id,
                latest_review_decision,
                latest_review_acknowledged
            FROM reviews AS review
            WHERE review.article_id = NEW.article_id
              AND review.article_version_id = NEW.id
              AND review.snapshot_hash = NEW.snapshot_hash
              AND review.is_legacy_unbound = false
            ORDER BY review.created_at DESC, review.id DESC
            LIMIT 1;
            IF NOT FOUND THEN
                RAISE EXCEPTION
                    'publication eligibility failed: approved review is missing';
            END IF;
            IF latest_review_report_id IS DISTINCT FROM latest_report_id THEN
                RAISE EXCEPTION
                    'publication eligibility failed: review is not bound to latest QA report';
            END IF;
            IF latest_review_decision <> 'approved' THEN
                RAISE EXCEPTION
                    'publication eligibility failed: review decision is not approved';
            END IF;

            IF latest_report_status = 'conditional' THEN
                acknowledged_count :=
                    jsonb_array_length(latest_review_acknowledged);
                SELECT count(*)
                INTO valid_acknowledged_count
                FROM jsonb_array_elements_text(
                    latest_review_acknowledged
                ) AS acknowledged(finding_id)
                WHERE EXISTS (
                    SELECT 1
                    FROM quality_findings AS finding
                    WHERE finding.quality_report_id = latest_report_id
                      AND finding.id::text = acknowledged.finding_id
                );
                IF valid_acknowledged_count <> acknowledged_count THEN
                    RAISE EXCEPTION
                        'publication eligibility failed: acknowledged findings '
                        'include another report';
                END IF;

                SELECT count(*)
                INTO warning_count
                FROM quality_findings AS finding
                WHERE finding.quality_report_id = latest_report_id
                  AND finding.severity = 'warning';

                SELECT count(*)
                INTO acknowledged_warning_count
                FROM quality_findings AS finding
                WHERE finding.quality_report_id = latest_report_id
                  AND finding.severity = 'warning'
                  AND EXISTS (
                      SELECT 1
                      FROM jsonb_array_elements_text(
                          latest_review_acknowledged
                      ) AS acknowledged(finding_id)
                      WHERE acknowledged.finding_id = finding.id::text
                  );
                IF acknowledged_warning_count <> warning_count THEN
                    RAISE EXCEPTION
                        'publication eligibility failed: conditional warnings '
                        'are not fully acknowledged';
                END IF;
            END IF;

            RETURN NEW;
        END;
        $$;
        """
    )
    op.execute(
        """
        CREATE TRIGGER trg_article_versions_zz_publication_eligibility
        BEFORE UPDATE OF publication_status ON article_versions
        FOR EACH ROW
        EXECUTE FUNCTION enforce_article_version_publication_eligibility();
        """
    )


def downgrade() -> None:
    op.execute(
        "DROP TRIGGER trg_article_versions_zz_publication_eligibility "
        "ON article_versions"
    )
    op.execute("DROP FUNCTION enforce_article_version_publication_eligibility()")
    op.execute(
        "DROP TRIGGER trg_quality_reports_lock_publication_scope "
        "ON quality_reports"
    )
    op.execute("DROP FUNCTION lock_quality_report_version_for_publication()")
