"""create immutable notification outbox and delivery bindings

Revision ID: f4a8c2d1e6b7
Revises: d7c1e4a9b2f3
Create Date: 2026-12-15 10:00:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "f4a8c2d1e6b7"
down_revision: str | None = "d7c1e4a9b2f3"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "notification_events",
        sa.Column("event_type", sa.String(length=64), nullable=False),
        sa.Column("idempotency_key", sa.String(length=255), nullable=False),
        sa.Column("article_id", sa.UUID(), nullable=False),
        sa.Column("article_version_id", sa.UUID(), nullable=True),
        sa.Column("snapshot_hash", sa.String(length=64), nullable=True),
        sa.Column("source_entity_type", sa.String(length=64), nullable=False),
        sa.Column("source_entity_id", sa.UUID(), nullable=False),
        sa.Column(
            "occurred_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "payload_version",
            sa.Integer(),
            server_default=sa.text("1"),
            nullable=False,
        ),
        sa.Column(
            "payload",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("event_id", sa.UUID(), nullable=False),
        sa.CheckConstraint(
            "event_type IN ("
            "'article.review_pending',"
            "'review.approved',"
            "'review.returned',"
            "'review.rejected',"
            "'qa.blocked',"
            "'qa.failed',"
            "'generation.failed_terminal'"
            ")",
            name=op.f("ck_notification_events_event_type_allowed"),
        ),
        sa.CheckConstraint(
            "(event_type = 'generation.failed_terminal' "
            "AND ((article_version_id IS NULL AND snapshot_hash IS NULL) "
            "OR (article_version_id IS NOT NULL AND snapshot_hash IS NOT NULL))) "
            "OR (event_type <> 'generation.failed_terminal' "
            "AND article_version_id IS NOT NULL AND snapshot_hash IS NOT NULL)",
            name=op.f("ck_notification_events_version_snapshot_required"),
        ),
        sa.CheckConstraint(
            "snapshot_hash IS NULL OR snapshot_hash ~ '^[0-9a-f]{64}$'",
            name=op.f("ck_notification_events_snapshot_hash_format"),
        ),
        sa.CheckConstraint(
            "payload_version > 0",
            name=op.f("ck_notification_events_payload_version_positive"),
        ),
        sa.CheckConstraint(
            "jsonb_typeof(payload) = 'object'",
            name=op.f("ck_notification_events_payload_object"),
        ),
        sa.CheckConstraint(
            "pg_column_size(payload) <= 16384",
            name=op.f("ck_notification_events_payload_minimal"),
        ),
        sa.CheckConstraint(
            "length(btrim(idempotency_key)) > 0",
            name=op.f("ck_notification_events_idempotency_key_not_blank"),
        ),
        sa.CheckConstraint(
            "length(btrim(source_entity_type)) > 0",
            name=op.f("ck_notification_events_source_entity_type_not_blank"),
        ),
        sa.ForeignKeyConstraint(
            ["article_id"],
            ["articles.id"],
            name=op.f("fk_notification_events_article_id_articles"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["article_id", "article_version_id"],
            ["article_versions.article_id", "article_versions.id"],
            name="fk_notification_events_article_version_same_article",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("event_id", name=op.f("pk_notification_events")),
        sa.UniqueConstraint(
            "idempotency_key",
            name="uq_notification_events_idempotency_key",
        ),
    )
    op.create_index(
        op.f("ix_notification_events_event_type"),
        "notification_events",
        ["event_type"],
        unique=False,
    )
    op.create_index(
        op.f("ix_notification_events_article_id"),
        "notification_events",
        ["article_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_notification_events_article_version_id"),
        "notification_events",
        ["article_version_id"],
        unique=False,
    )

    op.execute(
        """
        CREATE FUNCTION validate_notification_event_binding()
        RETURNS trigger
        LANGUAGE plpgsql
        AS $$
        DECLARE
            version_article_id UUID;
            version_snapshot_hash VARCHAR(64);
        BEGIN
            IF NEW.article_version_id IS NULL THEN
                RETURN NEW;
            END IF;

            SELECT article_id, snapshot_hash
            INTO version_article_id, version_snapshot_hash
            FROM article_versions
            WHERE id = NEW.article_version_id;
            IF NOT FOUND THEN
                RAISE EXCEPTION
                    'notification event article version does not exist';
            END IF;
            IF version_article_id <> NEW.article_id THEN
                RAISE EXCEPTION
                    'notification event article_id does not match article version';
            END IF;
            IF NEW.snapshot_hash IS DISTINCT FROM version_snapshot_hash THEN
                RAISE EXCEPTION
                    'notification event snapshot_hash does not match article version';
            END IF;
            RETURN NEW;
        END;
        $$;
        """
    )
    op.execute(
        """
        CREATE TRIGGER trg_notification_events_validate_binding
        BEFORE INSERT ON notification_events
        FOR EACH ROW
        EXECUTE FUNCTION validate_notification_event_binding();
        """
    )

    op.execute(
        """
        CREATE FUNCTION prevent_notification_event_mutation()
        RETURNS trigger
        LANGUAGE plpgsql
        AS $$
        BEGIN
            IF TG_OP = 'DELETE' THEN
                RAISE EXCEPTION 'notification event history is append-only';
            END IF;
            RAISE EXCEPTION 'notification event is immutable';
        END;
        $$;
        """
    )
    op.execute(
        """
        CREATE TRIGGER trg_notification_events_immutable
        BEFORE UPDATE OR DELETE ON notification_events
        FOR EACH ROW
        EXECUTE FUNCTION prevent_notification_event_mutation();
        """
    )

    op.add_column(
        "notification_deliveries",
        sa.Column("event_id", sa.UUID(), nullable=True),
    )
    op.add_column(
        "notification_deliveries",
        sa.Column("target_key", sa.String(length=128), nullable=True),
    )
    op.add_column(
        "notification_deliveries",
        sa.Column("job_id", sa.UUID(), nullable=True),
    )
    op.add_column(
        "notification_deliveries",
        sa.Column("http_status", sa.Integer(), nullable=True),
    )
    op.add_column(
        "notification_deliveries",
        sa.Column("response_code", sa.String(length=64), nullable=True),
    )
    op.add_column(
        "notification_deliveries",
        sa.Column(
            "legacy_unbound",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
    )
    op.execute(
        """
        UPDATE notification_deliveries
        SET legacy_unbound = true
        """
    )
    op.alter_column(
        "notification_deliveries",
        "event_type",
        existing_type=sa.String(length=64),
        nullable=True,
    )
    op.alter_column(
        "notification_deliveries",
        "status",
        existing_type=postgresql.ENUM(
            "pending",
            "sending",
            "sent",
            "failed",
            name="notification_status_enum",
            create_type=False,
        ),
        nullable=True,
        server_default=None,
    )
    op.alter_column(
        "notification_deliveries",
        "attempt_count",
        existing_type=sa.Integer(),
        nullable=True,
    )

    op.create_unique_constraint(
        "uq_notification_deliveries_event_target",
        "notification_deliveries",
        ["event_id", "target_key"],
    )
    op.create_unique_constraint(
        "uq_notification_deliveries_job_id",
        "notification_deliveries",
        ["job_id"],
    )
    op.create_foreign_key(
        op.f("fk_notification_deliveries_event_id_notification_events"),
        "notification_deliveries",
        "notification_events",
        ["event_id"],
        ["event_id"],
        ondelete="RESTRICT",
    )
    op.create_foreign_key(
        op.f("fk_notification_deliveries_job_id_jobs"),
        "notification_deliveries",
        "jobs",
        ["job_id"],
        ["id"],
        ondelete="RESTRICT",
    )
    op.create_check_constraint(
        op.f("ck_notification_deliveries_legacy_binding"),
        "notification_deliveries",
        "(legacy_unbound = true AND event_id IS NULL "
        "AND target_key IS NULL AND job_id IS NULL) "
        "OR (legacy_unbound = false AND event_id IS NOT NULL "
        "AND target_key IS NOT NULL AND job_id IS NOT NULL "
        "AND event_type IS NULL AND article_version_id IS NULL "
        "AND snapshot_hash IS NULL AND status IS NULL "
        "AND attempt_count IS NULL)",
    )
    op.create_check_constraint(
        op.f("ck_notification_deliveries_target_key_not_blank"),
        "notification_deliveries",
        "target_key IS NULL OR length(btrim(target_key)) > 0",
    )
    op.create_check_constraint(
        op.f("ck_notification_deliveries_http_status_valid"),
        "notification_deliveries",
        "http_status IS NULL OR http_status BETWEEN 100 AND 599",
    )

    op.execute(
        """
        CREATE FUNCTION validate_notification_delivery_binding()
        RETURNS trigger
        LANGUAGE plpgsql
        AS $$
        DECLARE
            event_article_id UUID;
            event_version_id UUID;
            job_type_value TEXT;
            job_key_value VARCHAR(255);
            job_article_id UUID;
            job_version_id UUID;
            job_payload JSONB;
        BEGIN
            IF NEW.legacy_unbound THEN
                RETURN NEW;
            END IF;

            SELECT article_id, article_version_id
            INTO event_article_id, event_version_id
            FROM notification_events
            WHERE event_id = NEW.event_id;
            IF NOT FOUND THEN
                RAISE EXCEPTION
                    'notification delivery event does not exist';
            END IF;

            SELECT
                job.job_type,
                job.idempotency_key,
                job.article_id,
                job.article_version_id,
                job.payload
            INTO
                job_type_value,
                job_key_value,
                job_article_id,
                job_version_id,
                job_payload
            FROM jobs AS job
            WHERE job.id = NEW.job_id;
            IF NOT FOUND THEN
                RAISE EXCEPTION
                    'notification delivery job does not exist';
            END IF;
            IF job_type_value <> 'notification_delivery' THEN
                RAISE EXCEPTION
                    'notification delivery job_type must be notification_delivery';
            END IF;
            IF job_key_value <> (
                'notification:' || NEW.event_id::text || ':' || NEW.target_key
            ) THEN
                RAISE EXCEPTION
                    'notification delivery job idempotency_key does not match';
            END IF;
            IF job_article_id IS DISTINCT FROM event_article_id
                OR job_version_id IS DISTINCT FROM event_version_id THEN
                RAISE EXCEPTION
                    'notification delivery job article binding does not match event';
            END IF;
            IF job_payload IS DISTINCT FROM jsonb_build_object(
                'notification_delivery_id',
                NEW.id::text
            ) THEN
                RAISE EXCEPTION
                    'notification delivery job payload must only contain notification_delivery_id';
            END IF;
            RETURN NEW;
        END;
        $$;
        """
    )
    op.execute(
        """
        CREATE TRIGGER trg_notification_deliveries_validate_binding
        BEFORE INSERT ON notification_deliveries
        FOR EACH ROW
        EXECUTE FUNCTION validate_notification_delivery_binding();
        """
    )

    op.execute(
        """
        CREATE FUNCTION validate_notification_job_delivery()
        RETURNS trigger
        LANGUAGE plpgsql
        AS $$
        BEGIN
            IF NEW.job_type = 'notification_delivery'
                AND NOT EXISTS (
                    SELECT 1
                    FROM notification_deliveries AS delivery
                    WHERE delivery.job_id = NEW.id
                ) THEN
                RAISE EXCEPTION
                    'notification_delivery job requires matching delivery in the same transaction';
            END IF;
            RETURN NULL;
        END;
        $$;
        """
    )
    op.execute(
        """
        CREATE CONSTRAINT TRIGGER trg_jobs_notification_delivery_requires_delivery
        AFTER INSERT OR UPDATE OF job_type ON jobs
        DEFERRABLE INITIALLY DEFERRED
        FOR EACH ROW
        EXECUTE FUNCTION validate_notification_job_delivery();
        """
    )

    op.execute(
        """
        CREATE FUNCTION protect_notification_delivery_identity()
        RETURNS trigger
        LANGUAGE plpgsql
        AS $$
        BEGIN
            IF (
                NEW.id,
                NEW.event_id,
                NEW.channel,
                NEW.target_key,
                NEW.job_id,
                NEW.legacy_unbound,
                NEW.article_version_id,
                NEW.event_type,
                NEW.snapshot_hash,
                NEW.status,
                NEW.attempt_count,
                NEW.created_at
            ) IS DISTINCT FROM (
                OLD.id,
                OLD.event_id,
                OLD.channel,
                OLD.target_key,
                OLD.job_id,
                OLD.legacy_unbound,
                OLD.article_version_id,
                OLD.event_type,
                OLD.snapshot_hash,
                OLD.status,
                OLD.attempt_count,
                OLD.created_at
            ) THEN
                RAISE EXCEPTION
                    'notification delivery identity fields are immutable';
            END IF;
            RETURN NEW;
        END;
        $$;
        """
    )
    op.execute(
        """
        CREATE TRIGGER trg_notification_deliveries_identity_immutable
        BEFORE UPDATE ON notification_deliveries
        FOR EACH ROW
        EXECUTE FUNCTION protect_notification_delivery_identity();
        """
    )

    op.drop_index(
        op.f("ix_notification_deliveries_article_version_id"),
        table_name="notification_deliveries",
    )
    op.drop_index(
        op.f("ix_notification_deliveries_status"),
        table_name="notification_deliveries",
    )


def downgrade() -> None:
    op.execute(
        """
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM notification_events)
                OR EXISTS (
                    SELECT 1
                    FROM notification_deliveries
                    WHERE legacy_unbound = false
                ) THEN
                RAISE EXCEPTION
                    'cannot downgrade notification schema without losing '
                    'non-legacy notification data';
            END IF;
        END;
        $$;
        """
    )

    op.execute(
        "DROP TRIGGER trg_notification_deliveries_identity_immutable "
        "ON notification_deliveries"
    )
    op.execute("DROP FUNCTION protect_notification_delivery_identity()")
    op.execute(
        "DROP TRIGGER trg_notification_deliveries_validate_binding "
        "ON notification_deliveries"
    )
    op.execute("DROP FUNCTION validate_notification_delivery_binding()")
    op.execute(
        "DROP TRIGGER trg_jobs_notification_delivery_requires_delivery ON jobs"
    )
    op.execute("DROP FUNCTION validate_notification_job_delivery()")

    op.drop_constraint(
        op.f("ck_notification_deliveries_http_status_valid"),
        "notification_deliveries",
        type_="check",
    )
    op.drop_constraint(
        op.f("ck_notification_deliveries_target_key_not_blank"),
        "notification_deliveries",
        type_="check",
    )
    op.drop_constraint(
        op.f("ck_notification_deliveries_legacy_binding"),
        "notification_deliveries",
        type_="check",
    )
    op.drop_constraint(
        op.f("fk_notification_deliveries_job_id_jobs"),
        "notification_deliveries",
        type_="foreignkey",
    )
    op.drop_constraint(
        op.f("fk_notification_deliveries_event_id_notification_events"),
        "notification_deliveries",
        type_="foreignkey",
    )
    op.drop_constraint(
        "uq_notification_deliveries_job_id",
        "notification_deliveries",
        type_="unique",
    )
    op.drop_constraint(
        "uq_notification_deliveries_event_target",
        "notification_deliveries",
        type_="unique",
    )

    op.alter_column(
        "notification_deliveries",
        "attempt_count",
        existing_type=sa.Integer(),
        nullable=False,
    )
    op.alter_column(
        "notification_deliveries",
        "status",
        existing_type=postgresql.ENUM(
            "pending",
            "sending",
            "sent",
            "failed",
            name="notification_status_enum",
            create_type=False,
        ),
        nullable=False,
        server_default=sa.text("'pending'"),
    )
    op.alter_column(
        "notification_deliveries",
        "event_type",
        existing_type=sa.String(length=64),
        nullable=False,
    )
    op.drop_column("notification_deliveries", "legacy_unbound")
    op.drop_column("notification_deliveries", "response_code")
    op.drop_column("notification_deliveries", "http_status")
    op.drop_column("notification_deliveries", "job_id")
    op.drop_column("notification_deliveries", "target_key")
    op.drop_column("notification_deliveries", "event_id")
    op.create_index(
        op.f("ix_notification_deliveries_status"),
        "notification_deliveries",
        ["status"],
        unique=False,
    )
    op.create_index(
        op.f("ix_notification_deliveries_article_version_id"),
        "notification_deliveries",
        ["article_version_id"],
        unique=False,
    )

    op.execute(
        "DROP TRIGGER trg_notification_events_immutable ON notification_events"
    )
    op.execute("DROP FUNCTION prevent_notification_event_mutation()")
    op.execute(
        "DROP TRIGGER trg_notification_events_validate_binding "
        "ON notification_events"
    )
    op.execute("DROP FUNCTION validate_notification_event_binding()")
    op.drop_index(
        op.f("ix_notification_events_article_version_id"),
        table_name="notification_events",
    )
    op.drop_index(
        op.f("ix_notification_events_article_id"),
        table_name="notification_events",
    )
    op.drop_index(
        op.f("ix_notification_events_event_type"),
        table_name="notification_events",
    )
    op.drop_table("notification_events")
