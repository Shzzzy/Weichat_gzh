from sqlalchemy import inspect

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
    "quality_findings",
    "quality_reports",
    "reviews",
    "source_documents",
    "stored_files",
}


async def test_migration_creates_expected_tables(db_session) -> None:
    connection = await db_session.connection()
    tables = await connection.run_sync(
        lambda sync_connection: set(inspect(sync_connection).get_table_names())
    )

    assert EXPECTED_TABLES.issubset(tables)
    assert "alembic_version" in tables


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
