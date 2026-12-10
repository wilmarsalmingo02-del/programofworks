import argparse
import re
import sqlite3
import sys
import tempfile
from pathlib import Path

import server


TABLE_COLUMNS = {
    "users": (
        "username",
        "department",
        "email",
        "role",
        "salt",
        "password_hash",
        "created_at",
    ),
    "sessions": ("token_hash", "username", "expires_at"),
    "submissions": (
        "id",
        "owner_username",
        "department",
        "type",
        "name",
        "event_date",
        "status",
        "admin_comment",
        "created_at",
        "updated_at",
    ),
    "submission_attachments": (
        "id",
        "submission_id",
        "storage_name",
        "original_name",
        "mime_type",
        "size",
        "created_at",
    ),
    "password_reset_tokens": ("token_hash", "username", "expires_at"),
    "password_reset_throttle": ("username", "requested_at"),
}
ID_TABLES = ("submissions", "submission_attachments")


def load_source_rows(source_database):
    with sqlite3.connect(source_database) as connection:
        connection.row_factory = sqlite3.Row
        tables = {
            row["name"]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }
        missing_tables = set(TABLE_COLUMNS) - tables
        if missing_tables:
            raise ValueError(
                "The source database is missing tables: "
                + ", ".join(sorted(missing_tables))
            )
        return {
            table: [
                {column: row[column] for column in columns}
                for row in connection.execute(f"SELECT * FROM {table}")
            ]
            for table, columns in TABLE_COLUMNS.items()
        }


def require_empty_target():
    with server.database() as connection:
        for table in TABLE_COLUMNS:
            count = connection.execute(
                f"SELECT COUNT(*) AS count FROM {table}"
            ).fetchone()["count"]
            if count:
                raise ValueError(
                    f"Supabase table {table} is not empty. Stop before importing "
                    "to avoid overwriting or duplicating records."
                )


def migrate(source_database, source_attachments):
    if not server.DATABASE_URL:
        raise ValueError("Set EVENT_APP_DATABASE_URL to the Supabase PostgreSQL URL.")
    source_database = Path(source_database).expanduser().resolve()
    source_attachments = Path(source_attachments).expanduser().resolve()
    if not source_database.is_file():
        raise FileNotFoundError(f"Source SQLite database not found: {source_database}")

    with tempfile.TemporaryDirectory() as temporary_directory:
        normalized_source = Path(temporary_directory) / "source.sqlite3"
        with sqlite3.connect(source_database) as source, sqlite3.connect(
            normalized_source
        ) as backup:
            source.backup(backup)

        original_database_url = server.DATABASE_URL
        original_database_path = server.DB_PATH
        try:
            server.DATABASE_URL = ""
            server.DB_PATH = normalized_source
            server.initialize_database()
            source_rows = load_source_rows(normalized_source)
        finally:
            server.DATABASE_URL = original_database_url
            server.DB_PATH = original_database_path

    server.initialize_database()
    require_empty_target()

    uploaded_storage_names = []
    try:
        for attachment in source_rows["submission_attachments"]:
            storage_name = attachment["storage_name"]
            if not re.fullmatch(r"[a-f0-9]{48}", storage_name):
                raise ValueError(
                    f"Unexpected attachment storage name in source database: "
                    f"{storage_name!r}"
                )
            file_path = (source_attachments / storage_name).resolve()
            if file_path.parent != source_attachments or not file_path.is_file():
                raise FileNotFoundError(
                    f"Attachment file is missing or unsafe: {file_path}"
                )
            uploaded_storage_names.append(storage_name)
            server.upload_attachment(storage_name, file_path)

        with server.database() as connection:
            for table, rows in source_rows.items():
                if not rows:
                    continue
                columns = TABLE_COLUMNS[table]
                column_sql = ", ".join(columns)
                placeholders = ", ".join("?" for _ in columns)
                query = (
                    f"INSERT INTO {table} ({column_sql}) "
                    f"VALUES ({placeholders})"
                )
                for row in rows:
                    connection.execute(query, tuple(row[column] for column in columns))

            for table in ID_TABLES:
                connection.execute(
                    f"SELECT setval(pg_get_serial_sequence('{table}', 'id'), "
                    f"COALESCE(MAX(id), 1), MAX(id) IS NOT NULL) FROM {table}"
                )
    except Exception:
        if uploaded_storage_names:
            try:
                server.remove_attachment_files(uploaded_storage_names)
            except (OSError, server.http.client.HTTPException) as cleanup_error:
                sys.stderr.write(
                    f"Could not remove incomplete Storage migration objects: "
                    f"{cleanup_error}\n"
                )
        raise

    counts = {table: len(rows) for table, rows in source_rows.items()}
    return counts


def main():
    parser = argparse.ArgumentParser(
        description="Copy the existing SQLite database and attachments to Supabase."
    )
    parser.add_argument("--source-db", required=True, type=Path)
    parser.add_argument("--source-attachments", type=Path)
    args = parser.parse_args()
    source_database = args.source_db.expanduser().resolve()
    source_attachments = (
        args.source_attachments.expanduser().resolve()
        if args.source_attachments
        else source_database.parent / "attachments"
    )
    try:
        counts = migrate(source_database, source_attachments)
    except (
        OSError,
        ValueError,
        sqlite3.Error,
        server.APIError,
        server.psycopg.Error if server.psycopg is not None else RuntimeError,
    ) as error:
        raise SystemExit(f"Supabase migration failed: {error}") from error
    print("Supabase migration completed without modifying the SQLite source.")
    for table, count in counts.items():
        print(f"{table}: {count}")


if __name__ == "__main__":
    main()
