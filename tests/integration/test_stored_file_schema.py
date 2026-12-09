from sqlalchemy import inspect


async def test_stored_file_schema_tracks_state_and_image_derivation(db_session) -> None:
    connection = await db_session.connection()

    def collect_schema(sync_connection):
        inspector = inspect(sync_connection)
        return {
            "file_columns": {column["name"] for column in inspector.get_columns("stored_files")},
            "object_columns": {
                column["name"] for column in inspector.get_columns("stored_objects")
            },
            "job_columns": {
                column["name"] for column in inspector.get_columns("file_deletion_jobs")
            },
            "foreign_keys": {
                foreign_key["name"] for foreign_key in inspector.get_foreign_keys("stored_files")
            },
            "checks": {
                constraint["name"] for constraint in inspector.get_check_constraints("stored_files")
            },
            "file_uniques": {
                constraint["name"]
                for constraint in inspector.get_unique_constraints("stored_files")
            },
            "object_uniques": {
                constraint["name"]
                for constraint in inspector.get_unique_constraints("stored_objects")
            },
        }

    schema = await connection.run_sync(collect_schema)

    assert {
        "content_object_id",
        "original_name",
        "derived_from_file_id",
        "derivation_type",
    }.issubset(schema["file_columns"])
    assert {
        "sha256",
        "object_key",
        "mime_type",
        "size_bytes",
        "storage_state",
        "failure_reason",
    }.issubset(schema["object_columns"])
    assert {
        "stored_file_id",
        "stored_object_id",
        "object_key",
        "state",
        "object_deleted",
        "attempts",
        "failure_reason",
    }.issubset(schema["job_columns"])
    assert "fk_stored_files_content_object_id_stored_objects" in schema["foreign_keys"]
    assert "fk_stored_files_derived_from_file_id_stored_files" in schema["foreign_keys"]
    assert "ck_stored_files_derivation_pair" in schema["checks"]
    assert "uq_stored_files_sha256" not in schema["file_uniques"]
    assert "uq_stored_files_object_key" not in schema["file_uniques"]
    assert "uq_stored_objects_sha256" in schema["object_uniques"]
    assert "uq_stored_objects_object_key" in schema["object_uniques"]
