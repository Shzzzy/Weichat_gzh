from sqlalchemy import inspect


async def test_stored_file_schema_tracks_state_and_image_derivation(db_session) -> None:
    connection = await db_session.connection()

    def collect_schema(sync_connection):
        inspector = inspect(sync_connection)
        return {
            "columns": {column["name"] for column in inspector.get_columns("stored_files")},
            "foreign_keys": {
                foreign_key["name"] for foreign_key in inspector.get_foreign_keys("stored_files")
            },
            "checks": {
                constraint["name"] for constraint in inspector.get_check_constraints("stored_files")
            },
        }

    schema = await connection.run_sync(collect_schema)

    assert {
        "storage_state",
        "failure_reason",
        "derived_from_file_id",
        "derivation_type",
    }.issubset(schema["columns"])
    assert "fk_stored_files_derived_from_file_id_stored_files" in schema["foreign_keys"]
    assert "ck_stored_files_derivation_pair" in schema["checks"]
