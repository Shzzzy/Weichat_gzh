from sqlalchemy import inspect, text

EXPECTED_TABLES = {
    "account_profiles",
    "article_assets",
    "article_briefs",
    "article_version_sources",
    "article_versions",
    "articles",
    "audit_events",
    "claim_evidence",
    "claims",
    "job_events",
    "jobs",
    "notification_deliveries",
    "notification_events",
    "quality_findings",
    "quality_reports",
    "reviews",
    "source_documents",
    "file_deletion_jobs",
    "stored_files",
    "stored_objects",
}


async def test_migration_creates_expected_tables(db_session) -> None:
    connection = await db_session.connection()
    tables = await connection.run_sync(
        lambda sync_connection: set(inspect(sync_connection).get_table_names())
    )

    assert EXPECTED_TABLES.issubset(tables)
    assert "alembic_version" in tables


async def test_job_event_created_at_has_database_default(db_session) -> None:
    connection = await db_session.connection()
    columns = await connection.run_sync(
        lambda sync_connection: inspect(sync_connection).get_columns("job_events")
    )

    created_at = next(column for column in columns if column["name"] == "created_at")
    assert created_at["default"] is not None
    assert "now()" in str(created_at["default"]).lower()


async def test_review_schema_is_bound_to_version_and_quality_report(db_session) -> None:
    connection = await db_session.connection()

    def collect_schema(sync_connection):
        inspector = inspect(sync_connection)
        return {
            "columns": {
                column["name"] for column in inspector.get_columns("reviews")
            },
            "foreign_keys": {
                foreign_key["name"]
                for foreign_key in inspector.get_foreign_keys("reviews")
            },
            "checks": {
                constraint["name"]
                for constraint in inspector.get_check_constraints("reviews")
            },
        }

    schema = await connection.run_sync(collect_schema)
    trigger_rows = (
        await connection.execute(
            text(
                """
                SELECT event_object_table, trigger_name
                FROM information_schema.triggers
                WHERE trigger_schema = current_schema()
                  AND event_object_table IN (
                      'reviews',
                      'article_versions',
                      'quality_reports',
                      'quality_findings'
                  )
                """
            )
        )
    ).all()
    trigger_names = {(row[0], row[1]) for row in trigger_rows}

    assert {
        "article_id",
        "quality_report_id",
        "acknowledged_finding_ids",
        "is_legacy_unbound",
    }.issubset(schema["columns"])
    assert {
        "fk_reviews_article_version_same_article",
        "fk_reviews_quality_report_same_article",
    }.issubset(schema["foreign_keys"])
    assert {
        "ck_reviews_acknowledged_finding_ids_array",
        "ck_reviews_quality_report_required_for_bound_review",
        "ck_reviews_reviewer_not_blank",
    }.issubset(schema["checks"])
    assert ("reviews", "trg_reviews_validate_binding") in trigger_names
    assert (
        "article_versions",
        "trg_article_versions_audit_review_binding",
    ) in trigger_names
    assert (
        "quality_reports",
        "trg_quality_reports_a_reviewed_immutable",
    ) in trigger_names
    assert (
        "quality_findings",
        "trg_quality_findings_a_reviewed_immutable",
    ) in trigger_names


async def test_migration_creates_key_indexes_and_constraints(db_session) -> None:
    connection = await db_session.connection()

    def collect_schema(sync_connection):
        inspector = inspect(sync_connection)
        version_uniques = inspector.get_unique_constraints("article_versions")
        version_checks = inspector.get_check_constraints("article_versions")
        version_foreign_keys = inspector.get_foreign_keys("article_versions")
        article_foreign_keys = inspector.get_foreign_keys("articles")
        claim_columns = {column["name"] for column in inspector.get_columns("claims")}
        article_uniques = inspector.get_unique_constraints("articles")
        return (
            version_uniques,
            version_checks,
            version_foreign_keys,
            article_foreign_keys,
            claim_columns,
            article_uniques,
        )

    (
        version_uniques,
        version_checks,
        version_foreign_keys,
        article_foreign_keys,
        claim_columns,
        article_uniques,
    ) = await connection.run_sync(
        collect_schema,
    )
    version_unique_names = {constraint["name"] for constraint in version_uniques}
    version_check_names = {constraint["name"] for constraint in version_checks}
    version_foreign_key_names = {constraint["name"] for constraint in version_foreign_keys}
    article_foreign_key_names = {constraint["name"] for constraint in article_foreign_keys}
    article_unique_names = {constraint["name"] for constraint in article_uniques}

    assert "uq_article_versions_article_version_no" in version_unique_names
    assert "ck_article_versions_snapshot_hash_format" in version_check_names
    assert "fk_article_versions_parent_same_article" in version_foreign_key_names
    assert "fk_articles_current_version_same_article" in article_foreign_key_names
    assert "claim_hash" in claim_columns
    assert "uq_articles_id_current_version_id" in article_unique_names


async def test_migration_creates_cross_article_and_status_guards(db_session) -> None:
    connection = await db_session.connection()

    def collect_schema(sync_connection):
        inspector = inspect(sync_connection)
        return {
            "article_version_sources_columns": {
                column["name"] for column in inspector.get_columns("article_version_sources")
            },
            "claims_columns": {column["name"] for column in inspector.get_columns("claims")},
            "claim_evidence_columns": {
                column["name"] for column in inspector.get_columns("claim_evidence")
            },
            "article_version_source_fks": {
                foreign_key["name"]
                for foreign_key in inspector.get_foreign_keys("article_version_sources")
            },
            "claim_fks": {
                foreign_key["name"] for foreign_key in inspector.get_foreign_keys("claims")
            },
            "claim_evidence_fks": {
                foreign_key["name"] for foreign_key in inspector.get_foreign_keys("claim_evidence")
            },
            "article_version_source_checks": {
                constraint["name"]
                for constraint in inspector.get_check_constraints("article_version_sources")
            },
        }

    schema = await connection.run_sync(collect_schema)
    trigger_rows = (
        await connection.execute(
            text(
                """
                SELECT event_object_table, trigger_name
                FROM information_schema.triggers
                WHERE trigger_schema = current_schema()
                  AND event_object_table IN ('article_versions', 'claims')
                """
            )
        )
    ).all()
    trigger_names = {(row[0], row[1]) for row in trigger_rows}

    assert "article_id" in schema["article_version_sources_columns"]
    assert "article_id" in schema["claims_columns"]
    assert "article_id" in schema["claim_evidence_columns"]
    assert (
        "fk_article_version_sources_article_version_same_article"
        in schema["article_version_source_fks"]
    )
    assert "fk_article_version_sources_source_same_article" in schema["article_version_source_fks"]
    assert "fk_claims_article_version_same_article" in schema["claim_fks"]
    assert "fk_claim_evidence_claim_same_article" in schema["claim_evidence_fks"]
    assert "fk_claim_evidence_source_same_article" in schema["claim_evidence_fks"]
    assert "ck_article_version_sources_positive_ordinal" in schema["article_version_source_checks"]
    assert ("claims", "trg_claims_identity_immutable") in trigger_names
    assert ("article_versions", "trg_article_versions_status_transition") in trigger_names
