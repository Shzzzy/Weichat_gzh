"""add generation job leases and version links

Revision ID: e5226c29e951
Revises: cd6a0fcc8266
Create Date: 2026-12-09 10:11:26.274516
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "e5226c29e951"
down_revision: str | None = "cd6a0fcc8266"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "article_versions",
        sa.Column("generation_job_id", sa.UUID(), nullable=True),
    )
    op.create_index(
        op.f("ix_article_versions_generation_job_id"),
        "article_versions",
        ["generation_job_id"],
        unique=True,
    )
    op.create_foreign_key(
        op.f("fk_article_versions_generation_job_id_jobs"),
        "article_versions",
        "jobs",
        ["generation_job_id"],
        ["id"],
        ondelete="RESTRICT",
    )
    op.add_column(
        "jobs",
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "jobs",
        sa.Column("lease_token", sa.String(length=64), nullable=True),
    )
    op.add_column(
        "jobs",
        sa.Column("heartbeat_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index(
        op.f("ix_jobs_lease_expires_at"),
        "jobs",
        ["lease_expires_at"],
        unique=False,
    )
    op.create_check_constraint(
        "nonnegative_attempt_count",
        "jobs",
        "attempt_count >= 0",
    )
    op.create_check_constraint(
        "positive_max_attempts",
        "jobs",
        "max_attempts > 0",
    )
    op.create_check_constraint(
        "attempt_limit",
        "jobs",
        "attempt_count <= max_attempts",
    )
    op.create_check_constraint(
        "lease_fields_consistent",
        "jobs",
        "(status = 'running' AND locked_by IS NOT NULL "
        "AND locked_at IS NOT NULL AND lease_expires_at IS NOT NULL "
        "AND lease_token IS NOT NULL) "
        "OR (status <> 'running' AND locked_by IS NULL "
        "AND locked_at IS NULL AND lease_expires_at IS NULL "
        "AND lease_token IS NULL)",
    )
    op.execute(
        """
        CREATE OR REPLACE FUNCTION prevent_article_version_content_mutation()
        RETURNS trigger
        LANGUAGE plpgsql
        AS $$
        BEGIN
            IF TG_OP = 'DELETE' THEN
                RAISE EXCEPTION 'article version history is append-only';
            END IF;

            IF (
                NEW.article_id,
                NEW.version_no,
                NEW.parent_version_id,
                NEW.title,
                NEW.summary,
                NEW.markdown_body,
                NEW.rendered_html,
                NEW.disclosure,
                NEW.snapshot_hash,
                NEW.render_hash,
                NEW.renderer_version,
                NEW.generation_job_id,
                NEW.created_by,
                NEW.created_at
            ) IS DISTINCT FROM (
                OLD.article_id,
                OLD.version_no,
                OLD.parent_version_id,
                OLD.title,
                OLD.summary,
                OLD.markdown_body,
                OLD.rendered_html,
                OLD.disclosure,
                OLD.snapshot_hash,
                OLD.render_hash,
                OLD.renderer_version,
                OLD.generation_job_id,
                OLD.created_by,
                OLD.created_at
            ) THEN
                RAISE EXCEPTION 'article version content is immutable';
            END IF;

            RETURN NEW;
        END;
        $$;
        """
    )


def downgrade() -> None:
    op.execute(
        """
        CREATE OR REPLACE FUNCTION prevent_article_version_content_mutation()
        RETURNS trigger
        LANGUAGE plpgsql
        AS $$
        BEGIN
            IF TG_OP = 'DELETE' THEN
                RAISE EXCEPTION 'article version history is append-only';
            END IF;

            IF (
                NEW.article_id,
                NEW.version_no,
                NEW.parent_version_id,
                NEW.title,
                NEW.summary,
                NEW.markdown_body,
                NEW.rendered_html,
                NEW.disclosure,
                NEW.snapshot_hash,
                NEW.render_hash,
                NEW.renderer_version,
                NEW.created_by,
                NEW.created_at
            ) IS DISTINCT FROM (
                OLD.article_id,
                OLD.version_no,
                OLD.parent_version_id,
                OLD.title,
                OLD.summary,
                OLD.markdown_body,
                OLD.rendered_html,
                OLD.disclosure,
                OLD.snapshot_hash,
                OLD.render_hash,
                OLD.renderer_version,
                OLD.created_by,
                OLD.created_at
            ) THEN
                RAISE EXCEPTION 'article version content is immutable';
            END IF;

            RETURN NEW;
        END;
        $$;
        """
    )
    op.drop_constraint("lease_fields_consistent", "jobs", type_="check")
    op.drop_constraint("attempt_limit", "jobs", type_="check")
    op.drop_constraint("positive_max_attempts", "jobs", type_="check")
    op.drop_constraint("nonnegative_attempt_count", "jobs", type_="check")
    op.drop_index(op.f("ix_jobs_lease_expires_at"), table_name="jobs")
    op.drop_column("jobs", "heartbeat_at")
    op.drop_column("jobs", "lease_token")
    op.drop_column("jobs", "lease_expires_at")
    op.drop_constraint(
        op.f("fk_article_versions_generation_job_id_jobs"),
        "article_versions",
        type_="foreignkey",
    )
    op.drop_index(
        op.f("ix_article_versions_generation_job_id"),
        table_name="article_versions",
    )
    op.drop_column("article_versions", "generation_job_id")
