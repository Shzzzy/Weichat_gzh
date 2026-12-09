"""allow one time render persistence

Revision ID: ebcaeb0b1e60
Revises: 4596c6c4be01
Create Date: 2026-12-09 14:04:48.690032
"""

from collections.abc import Sequence

from alembic import op

revision: str = "ebcaeb0b1e60"
down_revision: str | None = "4596c6c4be01"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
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
                NEW.disclosure,
                NEW.snapshot_hash,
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
                OLD.disclosure,
                OLD.snapshot_hash,
                OLD.generation_job_id,
                OLD.created_by,
                OLD.created_at
            ) THEN
                RAISE EXCEPTION 'article version content is immutable';
            END IF;

            IF OLD.rendered_html <> '' AND (
                NEW.rendered_html,
                NEW.render_hash,
                NEW.renderer_version
            ) IS DISTINCT FROM (
                OLD.rendered_html,
                OLD.render_hash,
                OLD.renderer_version
            ) THEN
                RAISE EXCEPTION
                    'article version rendering is immutable once set';
            END IF;

            IF OLD.rendered_html = ''
            AND NEW.rendered_html = ''
            AND (
                NEW.render_hash,
                NEW.renderer_version
            ) IS DISTINCT FROM (
                OLD.render_hash,
                OLD.renderer_version
            ) THEN
                RAISE EXCEPTION
                    'article version rendering cannot be set without html';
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
