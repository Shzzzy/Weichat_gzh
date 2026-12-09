from sqlalchemy import inspect


async def test_generation_job_schema_tracks_lease_and_version_link(db_session) -> None:
    connection = await db_session.connection()

    def collect_schema(sync_connection):
        inspector = inspect(sync_connection)
        return {
            "job_columns": {
                column["name"] for column in inspector.get_columns("jobs")
            },
            "job_checks": {
                constraint["name"]
                for constraint in inspector.get_check_constraints("jobs")
            },
            "version_columns": {
                column["name"]
                for column in inspector.get_columns("article_versions")
            },
            "version_indexes": {
                index["name"]: index["unique"]
                for index in inspector.get_indexes("article_versions")
            },
            "version_foreign_keys": {
                foreign_key["name"]
                for foreign_key in inspector.get_foreign_keys("article_versions")
            },
            "file_columns": {
                column["name"] for column in inspector.get_columns("stored_files")
            },
            "file_checks": {
                constraint["name"]
                for constraint in inspector.get_check_constraints("stored_files")
            },
            "file_uniques": {
                constraint["name"]
                for constraint in inspector.get_unique_constraints("stored_files")
            },
            "file_foreign_keys": {
                foreign_key["name"]
                for foreign_key in inspector.get_foreign_keys("stored_files")
            },
        }

    schema = await connection.run_sync(collect_schema)

    assert {
        "lease_expires_at",
        "lease_token",
        "heartbeat_at",
    }.issubset(schema["job_columns"])
    assert {
        "ck_jobs_nonnegative_attempt_count",
        "ck_jobs_positive_max_attempts",
        "ck_jobs_attempt_limit",
        "ck_jobs_lease_fields_consistent",
    }.issubset(schema["job_checks"])
    assert "generation_job_id" in schema["version_columns"]
    assert schema["version_indexes"]["ix_article_versions_generation_job_id"] is True
    assert (
        "fk_article_versions_generation_job_id_jobs"
        in schema["version_foreign_keys"]
    )
    assert {
        "generation_job_id",
        "generation_attempt",
        "generation_role",
    }.issubset(schema["file_columns"])
    assert {
        "ck_stored_files_generation_pair",
        "ck_stored_files_positive_generation_attempt",
    }.issubset(schema["file_checks"])
    assert "uq_stored_files_generation_role" in schema["file_uniques"]
    assert "fk_stored_files_generation_job_id_jobs" in schema["file_foreign_keys"]
