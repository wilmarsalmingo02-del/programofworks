import argparse
import hashlib
import hmac
import http.client
import json
import os
import re
import secrets
import sqlite3
import smtplib
import ssl
import sys
import time
from contextlib import closing, contextmanager
from datetime import date, datetime, timezone
from email import policy
from email.message import EmailMessage
from email.parser import BytesParser
from getpass import getpass
from http.cookies import SimpleCookie
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, urlsplit


ROOT = Path(__file__).resolve().parent
DATA_DIR = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "ProgramEventApproval"
DB_PATH = Path(os.environ.get("EVENT_APP_DB_PATH", DATA_DIR / "event_app.sqlite3"))
DATABASE_URL = os.environ.get("EVENT_APP_DATABASE_URL", "").strip()
SUPABASE_URL = os.environ.get("SUPABASE_URL", "").rstrip("/")
SUPABASE_SERVICE_ROLE_KEY = os.environ.get("SUPABASE_SERVICE_ROLE_KEY", "")
SUPABASE_STORAGE_BUCKET = os.environ.get(
    "EVENT_APP_STORAGE_BUCKET", "program-of-works-attachments"
)
DEPARTMENTS = {
    "MSWDO",
    "MHO",
    "MGADO",
    "HPDO",
    "MITO",
    "OMM",
    "MTLVESDC",
    "MPDO",
    "PESO",
    "MDRRMO",
    "POPCOM",
    "OSCA",
    "LYDO",
    "MTO",
    "HRMO",
}
SUBMISSION_TYPES = ("Program", "Meeting", "Benchmarking")
LEGACY_SUBMISSION_TYPES = ("Programs", "Event", "Events")
PASSWORD_ITERATIONS = 310_000
SESSION_LIFETIME = 8 * 60 * 60
RESET_TOKEN_LIFETIME = 20 * 60
RESET_REQUEST_COOLDOWN = 60
MAX_REQUEST_SIZE = 64 * 1024
MAX_MULTIPART_HEADER_SIZE = 16 * 1024
STREAM_CHUNK_SIZE = 64 * 1024
ATTACHMENT_TYPES = {
    ".pdf": ("application/pdf", lambda data: data.startswith(b"%PDF-")),
    ".doc": (
        "application/msword",
        lambda data: data.startswith(bytes.fromhex("D0CF11E0A1B11AE1")),
    ),
    ".docx": (
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        lambda data: data.startswith(b"PK\x03\x04"),
    ),
    ".jpg": ("image/jpeg", lambda data: data.startswith(b"\xff\xd8\xff")),
    ".jpeg": ("image/jpeg", lambda data: data.startswith(b"\xff\xd8\xff")),
    ".png": ("image/png", lambda data: data.startswith(b"\x89PNG\r\n\x1a\n")),
}
USERNAME_PATTERN = re.compile(r"^[A-Za-z0-9_.-]{3,32}$")
EMAIL_PATTERN = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

try:
    import psycopg
    from psycopg.rows import dict_row
except ImportError:
    psycopg = None
    dict_row = None

DB_INTEGRITY_ERRORS = (sqlite3.IntegrityError,) + (
    (psycopg.IntegrityError,) if psycopg is not None else ()
)


class APIError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


class MultipartStreamReader:
    def __init__(self, stream, content_length):
        self.stream = stream
        self.remaining = content_length
        self.buffer = bytearray()

    def fill(self, size):
        target_size = min(size, self.remaining)
        while len(self.buffer) < target_size:
            available = self.remaining - len(self.buffer)
            chunk = self.stream.read(min(target_size - len(self.buffer), available))
            if not chunk:
                raise APIError(400, "The upload request ended unexpectedly.")
            self.buffer.extend(chunk)

    def read(self, size):
        size = min(size, self.remaining)
        if size <= 0:
            return b""
        self.fill(size)
        return self.take_buffered(size)

    def read_line(self, max_length):
        line = bytearray()
        while len(line) < max_length:
            character = self.read(1)
            if not character:
                break
            line.extend(character)
            if character == b"\n":
                if not line.endswith(b"\r\n"):
                    raise APIError(400, "Multipart lines must end with CRLF.")
                return bytes(line)
        raise APIError(400, "Multipart line is missing or too long.")

    def take_buffered(self, size):
        if size > len(self.buffer):
            raise ValueError("Cannot consume more buffered request data than available.")
        data = bytes(self.buffer[:size])
        del self.buffer[:size]
        self.remaining -= size
        return data

    def read_part_data(self, boundary, write):
        marker = b"\r\n--" + boundary
        while True:
            boundary_index = self.buffer.find(marker)
            if boundary_index >= 0:
                suffix_index = boundary_index + len(marker)
                suffix_end = suffix_index + 2
                if len(self.buffer) >= suffix_end:
                    suffix = bytes(self.buffer[suffix_index:suffix_end])
                    if suffix in {b"\r\n", b"--"}:
                        if boundary_index:
                            write(self.take_buffered(boundary_index))
                        self.take_buffered(len(marker) + 2)
                        if suffix == b"\r\n":
                            return False
                        if self.remaining != 2 or bytes(self.buffer) != b"\r\n":
                            raise APIError(400, "Invalid final multipart boundary.")
                        self.read(2)
                        return True
                    write(self.take_buffered(boundary_index + 2))
                    continue

            safe_length = len(self.buffer) - len(marker) - 2
            if safe_length > 0:
                write(self.take_buffered(safe_length))
            if self.remaining <= len(self.buffer):
                raise APIError(400, "Multipart boundary not found.")
            self.fill(min(len(self.buffer) + STREAM_CHUNK_SIZE, self.remaining))


@contextmanager
def database():
    if DATABASE_URL:
        if psycopg is None:
            raise RuntimeError(
                "PostgreSQL support requires psycopg. Install the project requirements."
            )
        connection = psycopg.connect(
            DATABASE_URL, connect_timeout=10, row_factory=dict_row
        )
        try:
            yield PostgresConnection(connection)
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()
        return

    connection = sqlite3.connect(DB_PATH, timeout=10)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    try:
        yield connection
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


class PostgresConnection:
    def __init__(self, connection):
        self.connection = connection

    def execute(self, query, parameters=()):
        return self.connection.execute(query.replace("?", "%s"), parameters)

    def commit(self):
        self.connection.commit()

    def rollback(self):
        self.connection.rollback()

    def close(self):
        self.connection.close()


def attachment_directory():
    return DB_PATH.parent / "attachments"


def supabase_storage_enabled():
    return bool(DATABASE_URL)


def validate_supabase_configuration():
    if not DATABASE_URL:
        return
    if not SUPABASE_URL or not SUPABASE_SERVICE_ROLE_KEY:
        raise SystemExit(
            "Set SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY when "
            "EVENT_APP_DATABASE_URL is configured."
        )
    parsed_url = urlsplit(SUPABASE_URL)
    if parsed_url.scheme != "https" or not parsed_url.netloc:
        raise SystemExit("SUPABASE_URL must be an HTTPS project URL.")
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{1,61}[a-z0-9]", SUPABASE_STORAGE_BUCKET):
        raise SystemExit("EVENT_APP_STORAGE_BUCKET is not a valid Storage bucket name.")


def supabase_storage_request(
    method, object_path, body=None, content_type=None, content_length=None
):
    parsed_url = urlsplit(SUPABASE_URL)
    connection = http.client.HTTPSConnection(parsed_url.netloc, timeout=60)
    request_path = (
        f"{parsed_url.path.rstrip('/')}/storage/v1/object/"
        f"{quote(SUPABASE_STORAGE_BUCKET, safe='')}/{quote(object_path, safe='/')}"
    )
    headers = {
        "apikey": SUPABASE_SERVICE_ROLE_KEY,
        "Authorization": f"Bearer {SUPABASE_SERVICE_ROLE_KEY}",
    }
    if content_type:
        headers["Content-Type"] = content_type
    if content_length is not None:
        headers["Content-Length"] = str(content_length)
    if method == "POST":
        headers["x-upsert"] = "false"
    try:
        connection.request(method, request_path, body=body, headers=headers)
        response = connection.getresponse()
        if response.status < 200 or response.status >= 300:
            message = response.read(2048).decode("utf-8", errors="replace")
            raise OSError(
                f"Supabase Storage returned HTTP {response.status}: {message}"
            )
        return connection, response
    except Exception:
        connection.close()
        raise


def upload_attachment(storage_name, source_path=None):
    if not supabase_storage_enabled():
        return
    path = source_path or attachment_directory() / storage_name
    size = path.stat().st_size
    with path.open("rb") as attachment_file:
        connection, response = supabase_storage_request(
            "POST",
            storage_name,
            body=attachment_file,
            content_type="application/octet-stream",
            content_length=size,
        )
        try:
            response.read()
        finally:
            connection.close()
    return size


def remove_attachment_files(storage_names):
    storage_names = list(storage_names)
    if not storage_names:
        return
    if supabase_storage_enabled():
        parsed_url = urlsplit(SUPABASE_URL)
        connection = http.client.HTTPSConnection(parsed_url.netloc, timeout=60)
        request_path = (
            f"{parsed_url.path.rstrip('/')}/storage/v1/object/"
            f"{quote(SUPABASE_STORAGE_BUCKET, safe='')}"
        )
        body = json.dumps({"prefixes": storage_names}).encode("utf-8")
        try:
            connection.request(
                "DELETE",
                request_path,
                body=body,
                headers={
                    "apikey": SUPABASE_SERVICE_ROLE_KEY,
                    "Authorization": f"Bearer {SUPABASE_SERVICE_ROLE_KEY}",
                    "Content-Type": "application/json",
                },
            )
            response = connection.getresponse()
            if response.status < 200 or response.status >= 300:
                message = response.read(2048).decode("utf-8", errors="replace")
                raise OSError(
                    f"Supabase Storage delete returned HTTP "
                    f"{response.status}: {message}"
                )
            response.read()
        finally:
            connection.close()
        return

    remove_staged_attachment_files(storage_names)


def remove_staged_attachment_files(storage_names):
    for storage_name in storage_names:
        try:
            (attachment_directory() / storage_name).unlink()
        except FileNotFoundError:
            pass


def clear_uploaded_staging_files(storage_names):
    if supabase_storage_enabled():
        remove_staged_attachment_files(storage_names)


def load_postgres_schema_statements():
    schema_path = ROOT / "supabase_schema.sql"
    schema = schema_path.read_text(encoding="utf-8")
    statements = [statement.strip() for statement in schema.split(";")]
    statements = [statement for statement in statements if statement]
    if not statements:
        raise RuntimeError(f"PostgreSQL schema is empty: {schema_path}")
    return statements


def initialize_database():
    if DATABASE_URL:
        validate_supabase_configuration()
        with database() as connection:
            for statement in load_postgres_schema_statements():
                connection.execute(statement)
        attachment_directory().mkdir(parents=True, exist_ok=True)
        return

    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    with database() as connection:
        connection.executescript(
            """
            CREATE TABLE IF NOT EXISTS users (
                username TEXT PRIMARY KEY COLLATE NOCASE,
                department TEXT,
                email TEXT,
                role TEXT NOT NULL CHECK (role IN ('admin', 'department')),
                salt BLOB NOT NULL,
                password_hash BLOB NOT NULL,
                created_at INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS sessions (
                token_hash TEXT PRIMARY KEY,
                username TEXT NOT NULL REFERENCES users(username) ON DELETE CASCADE,
                expires_at INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS submissions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                owner_username TEXT NOT NULL REFERENCES users(username),
                department TEXT NOT NULL,
                type TEXT NOT NULL CHECK (
                    type IN (
                        'Program', 'Meeting', 'Benchmarking', 'Programs', 'Event', 'Events'
                    )
                ),
                name TEXT NOT NULL,
                event_date TEXT NOT NULL,
                status TEXT NOT NULL CHECK (status IN ('Pending', 'Approved', 'Declined')),
                admin_comment TEXT NOT NULL DEFAULT '',
                created_at INTEGER NOT NULL,
                updated_at INTEGER NOT NULL
            );
            CREATE INDEX IF NOT EXISTS submissions_department_status
                ON submissions(department, status, created_at);
            CREATE TABLE IF NOT EXISTS submission_attachments (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                submission_id INTEGER NOT NULL REFERENCES submissions(id) ON DELETE CASCADE,
                storage_name TEXT NOT NULL UNIQUE,
                original_name TEXT NOT NULL,
                mime_type TEXT NOT NULL,
                size INTEGER NOT NULL,
                created_at INTEGER NOT NULL
            );
            CREATE INDEX IF NOT EXISTS submission_attachments_submission
                ON submission_attachments(submission_id, id);
            CREATE TABLE IF NOT EXISTS password_reset_tokens (
                token_hash TEXT PRIMARY KEY,
                username TEXT NOT NULL REFERENCES users(username) ON DELETE CASCADE,
                expires_at INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS password_reset_throttle (
                username TEXT PRIMARY KEY REFERENCES users(username) ON DELETE CASCADE,
                requested_at INTEGER NOT NULL
            );
            """
        )
        user_columns = {
            row["name"] for row in connection.execute("PRAGMA table_info(users)")
        }
        if "email" not in user_columns:
            connection.execute("ALTER TABLE users ADD COLUMN email TEXT")
        connection.execute(
            """
            CREATE UNIQUE INDEX IF NOT EXISTS users_admin_email_unique
            ON users(email COLLATE NOCASE)
            WHERE role = 'admin' AND email IS NOT NULL
            """
        )
        submission_schema = connection.execute(
            "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'submissions'"
        ).fetchone()
        if not all(
            submission_type in submission_schema["sql"]
            for submission_type in SUBMISSION_TYPES
        ):
            connection.commit()
            connection.execute("PRAGMA foreign_keys = OFF")
            try:
                connection.execute("BEGIN")
                connection.execute(
                    """
                    CREATE TABLE submissions_new (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        owner_username TEXT NOT NULL REFERENCES users(username),
                        department TEXT NOT NULL,
                        type TEXT NOT NULL CHECK (
                            type IN (
                                'Program', 'Meeting', 'Benchmarking', 'Programs', 'Event',
                                'Events'
                            )
                        ),
                        name TEXT NOT NULL,
                        event_date TEXT NOT NULL,
                        status TEXT NOT NULL CHECK (
                            status IN ('Pending', 'Approved', 'Declined')
                        ),
                        admin_comment TEXT NOT NULL DEFAULT '',
                        created_at INTEGER NOT NULL,
                        updated_at INTEGER NOT NULL
                    )
                    """
                )
                connection.execute(
                    "INSERT INTO submissions_new SELECT * FROM submissions"
                )
                connection.execute("DROP TABLE submissions")
                connection.execute(
                    "ALTER TABLE submissions_new RENAME TO submissions"
                )
                connection.execute(
                    """
                    CREATE INDEX submissions_department_status
                    ON submissions(department, status, created_at)
                    """
                )
                connection.commit()
            except Exception:
                connection.rollback()
                raise
            finally:
                connection.execute("PRAGMA foreign_keys = ON")

    attachment_directory().mkdir(parents=True, exist_ok=True)


def backup_database(destination=None):
    if DATABASE_URL:
        raise ValueError(
            "Use the Supabase project's database backup and recovery features "
            "for PostgreSQL deployments."
        )
    source_path = DB_PATH.resolve()
    if not source_path.is_file():
        raise FileNotFoundError(f"Database file not found: {source_path}")

    if destination is None:
        backup_directory = os.environ.get("EVENT_APP_BACKUP_DIR", "").strip()
        backup_directory = (
            Path(backup_directory).expanduser()
            if backup_directory
            else source_path.parent / "backups"
        )
        timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ")
        destination = backup_directory / f"{source_path.stem}-{timestamp}.sqlite3"
    else:
        destination = Path(destination).expanduser()

    destination = destination.resolve()
    if destination == source_path:
        raise ValueError("The backup destination must differ from the database file.")
    if destination.exists():
        raise FileExistsError(f"Backup already exists: {destination}")
    destination.parent.mkdir(parents=True, exist_ok=True)

    backup_completed = False
    try:
        with closing(sqlite3.connect(source_path, timeout=10)) as source, closing(
            sqlite3.connect(destination, timeout=10)
        ) as backup:
            source.backup(backup)
            integrity = backup.execute("PRAGMA integrity_check").fetchone()
            if integrity is None or integrity[0] != "ok":
                raise sqlite3.DatabaseError("The database backup failed its integrity check.")
        backup_completed = True
        return destination
    finally:
        if not backup_completed and destination.exists():
            destination.unlink()


def password_hash(password, salt):
    return hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), salt, PASSWORD_ITERATIONS
    )


def validate_password(password):
    if not isinstance(password, str) or len(password) < 6:
        raise APIError(400, "Password must be at least 6 characters.")
    if len(password) > 1024:
        raise APIError(400, "Password is too long.")


def validate_email(email):
    if not isinstance(email, str):
        raise APIError(400, "Enter a valid email address.")
    email = email.strip()
    if len(email) > 254 or not EMAIL_PATTERN.fullmatch(email):
        raise APIError(400, "Enter a valid email address.")
    return email


def validate_uploaded_file(filename, signature, size):
    if not isinstance(filename, str):
        raise APIError(400, "Each attachment must have a filename.")
    filename = filename.replace("\\", "/").rsplit("/", 1)[-1].strip()
    filename = "".join(
        character
        for character in filename
        if ord(character) >= 32 and ord(character) != 127
    )
    if not filename or len(filename.encode("utf-8")) > 255:
        raise APIError(400, "Attachment filenames must be 1 to 255 bytes.")
    if size <= 0:
        raise APIError(400, f"{filename} is empty.")

    extension = Path(filename).suffix.lower()
    attachment_type = ATTACHMENT_TYPES.get(extension)
    if attachment_type is None:
        raise APIError(
            415,
            f"{filename} is not an allowed file type. Use PDF, Word, JPG, or PNG.",
        )
    mime_type, signature_check = attachment_type
    if not signature_check(signature):
        raise APIError(415, f"{filename} does not match its file extension.")
    return {"name": filename, "mime_type": mime_type}


def create_user(username, department, password, role, email=None):
    if not isinstance(username, str) or not USERNAME_PATTERN.fullmatch(username):
        raise ValueError("Username must be 3 to 32 letters, numbers, dots, dashes, or underscores.")
    validate_password(password)
    if email is not None:
        email = validate_email(email)
    if role == "department" and department not in DEPARTMENTS:
        raise ValueError("Choose a valid department.")
    if role == "admin":
        department = None

    salt = secrets.token_bytes(16)
    with database() as connection:
        connection.execute(
            """
            INSERT INTO users
                (username, department, email, role, salt, password_hash, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                username,
                department,
                email,
                role,
                salt,
                password_hash(password, salt),
                int(time.time()),
            ),
        )


def ensure_admin_account():
    with database() as connection:
        admin = connection.execute(
            "SELECT username, email FROM users WHERE role = 'admin'"
        ).fetchone()
    if admin is not None:
        configured_email = os.environ.get("EVENT_APP_ADMIN_EMAIL", "").strip()
        if configured_email and configured_email != admin["email"]:
            try:
                set_admin_email(configured_email)
            except (APIError, ValueError) as error:
                raise SystemExit(
                    f"Could not configure the administrator email address: {error}"
                ) from error
            except DB_INTEGRITY_ERRORS as error:
                raise SystemExit(
                    f"Could not configure the administrator email address: {error}"
                ) from error
        return admin["username"]

    username = os.environ.get("EVENT_APP_ADMIN_USERNAME", "admin").strip()
    password = os.environ.get("EVENT_APP_ADMIN_PASSWORD", "")
    email = os.environ.get("EVENT_APP_ADMIN_EMAIL", "").strip() or None
    if len(password) < 12:
        raise SystemExit(
            "No administrator account exists. Run `python app.py create-admin` "
            "or set EVENT_APP_ADMIN_PASSWORD to a password with at least 12 characters."
        )
    try:
        create_user(username, None, password, "admin", email)
    except (APIError, ValueError) as error:
        raise SystemExit(f"Could not create the administrator account: {error}") from error
    except DB_INTEGRITY_ERRORS as error:
        raise SystemExit(
            "Could not create the administrator account because its username or email is already in use."
        ) from error
    return username


def public_user(row):
    return {
        "username": row["username"],
        "department": row["department"],
        "role": row["role"],
        "email": row["email"] if row["role"] == "admin" else None,
    }


def public_attachment(row):
    return {
        "id": row["id"],
        "name": row["original_name"],
        "size": row["size"],
        "mime_type": row["mime_type"],
        "url": f"/api/attachments/{row['id']}",
    }


def public_submission(row, attachments=()):
    return {
        "id": row["id"],
        "username": row["owner_username"],
        "department": row["department"],
        "type": row["type"],
        "name": row["name"],
        "date": row["event_date"],
        "status": row["status"],
        "comment": row["admin_comment"],
        "attachments": [public_attachment(attachment) for attachment in attachments],
    }


class ApplicationHandler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(ROOT), **kwargs)

    def log_message(self, format_string, *args):
        sys.stderr.write(
            "%s - %s\n"
            % (self.log_date_time_string(), format_string % args)
        )

    def secure_cookie_enabled(self):
        return isinstance(self.server.socket, ssl.SSLSocket) or (
            os.environ.get("EVENT_APP_SECURE_COOKIES", "").casefold() == "true"
        )

    def send_json(self, status, payload, headers=None):
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        if headers:
            for name, value in headers.items():
                self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    def read_json(self):
        if not self.headers.get("Content-Type", "").startswith("application/json"):
            raise APIError(415, "Send request data as JSON.")
        try:
            content_length = int(self.headers.get("Content-Length", "0"))
        except ValueError as error:
            raise APIError(400, "Invalid request length.") from error
        if content_length <= 0 or content_length > MAX_REQUEST_SIZE:
            raise APIError(413, "Request is empty or too large.")
        try:
            payload = json.loads(self.rfile.read(content_length))
        except (json.JSONDecodeError, UnicodeDecodeError) as error:
            raise APIError(400, "Invalid JSON request.") from error
        if not isinstance(payload, dict):
            raise APIError(400, "Request data must be a JSON object.")
        return payload

    def read_submission_multipart(self):
        content_type = self.headers.get("Content-Type", "")
        if "\r" in content_type or "\n" in content_type:
            raise APIError(400, "Invalid upload content type.")
        try:
            content_type_header = (
                f"Content-Type: {content_type}\r\n\r\n"
            ).encode("ascii")
            content_type_message = BytesParser(policy=policy.default).parsebytes(
                content_type_header
            )
        except (UnicodeEncodeError, ValueError) as error:
            raise APIError(400, "Invalid upload content type.") from error
        if content_type_message.get_content_type() != "multipart/form-data":
            raise APIError(415, "Send submissions as multipart form data.")
        boundary_value = content_type_message.get_boundary()
        if not boundary_value or len(boundary_value) > 70:
            raise APIError(400, "Invalid multipart boundary.")
        try:
            boundary = boundary_value.encode("ascii")
        except UnicodeEncodeError as error:
            raise APIError(400, "Invalid multipart boundary.") from error
        if any(character < 32 or character > 126 for character in boundary):
            raise APIError(400, "Invalid multipart boundary.")
        try:
            content_length = int(self.headers.get("Content-Length", "0"))
        except ValueError as error:
            raise APIError(400, "Invalid request length.") from error
        if content_length <= 0:
            raise APIError(400, "The upload request is empty.")

        payload = {}
        attachments = []
        staged_storage_names = []
        reader = MultipartStreamReader(self.rfile, content_length)
        try:
            if reader.read_line(128) != b"--" + boundary + b"\r\n":
                raise APIError(400, "Invalid multipart opening boundary.")

            final_boundary = False
            while not final_boundary:
                header_data = bytearray()
                while True:
                    line = reader.read_line(MAX_MULTIPART_HEADER_SIZE)
                    header_data.extend(line)
                    if len(header_data) > MAX_MULTIPART_HEADER_SIZE:
                        raise APIError(400, "Multipart headers are too large.")
                    if line == b"\r\n":
                        break
                part_headers = BytesParser(policy=policy.default).parsebytes(
                    bytes(header_data)
                )
                if part_headers.get_content_disposition() != "form-data":
                    raise APIError(400, "Invalid multipart field.")
                field_name = part_headers.get_param(
                    "name", header="content-disposition"
                )
                if not isinstance(field_name, str):
                    raise APIError(400, "An upload field is missing its name.")
                filename = part_headers.get_filename()

                if filename is not None:
                    if field_name != "attachments":
                        raise APIError(400, "Unexpected file upload field.")
                    if not filename:
                        empty_size = 0

                        def discard_empty_file(data):
                            nonlocal empty_size
                            empty_size += len(data)

                        final_boundary = reader.read_part_data(
                            boundary, discard_empty_file
                        )
                        if empty_size:
                            raise APIError(400, "An attachment is missing its filename.")
                        continue

                    storage_name = secrets.token_hex(24)
                    storage_path = attachment_directory() / storage_name
                    try:
                        attachment_file = storage_path.open("xb")
                    except OSError as error:
                        raise APIError(500, "Attachments could not be saved.") from error
                    staged_storage_names.append(storage_name)
                    size = 0
                    signature = bytearray()

                    def write_attachment(data):
                        nonlocal size
                        if len(signature) < 32:
                            signature.extend(data[: 32 - len(signature)])
                        attachment_file.write(data)
                        size += len(data)

                    try:
                        final_boundary = reader.read_part_data(
                            boundary, write_attachment
                        )
                    finally:
                        attachment_file.close()
                    validated_attachment = validate_uploaded_file(
                        filename, bytes(signature), size
                    )
                    attachments.append(
                        {
                            **validated_attachment,
                            "storage_name": storage_name,
                            "size": size,
                        }
                    )
                    continue

                if field_name not in {
                    "type",
                    "date",
                    "name",
                    "department",
                    "remove_attachment_ids",
                }:
                    raise APIError(400, "Unexpected submission field.")
                if field_name in payload:
                    raise APIError(
                        400, f"Submission field {field_name} was sent more than once."
                    )
                field_data = bytearray()

                def write_field(data):
                    if len(field_data) + len(data) > 4096:
                        raise APIError(
                            400, f"Submission field {field_name} is too long."
                        )
                    field_data.extend(data)

                final_boundary = reader.read_part_data(boundary, write_field)
                try:
                    payload[field_name] = field_data.decode("utf-8")
                except UnicodeDecodeError as error:
                    raise APIError(
                        400, f"Submission field {field_name} must be UTF-8."
                    ) from error
        except Exception as error:
            remove_staged_attachment_files(staged_storage_names)
            if isinstance(error, OSError):
                raise APIError(500, "Attachments could not be saved.") from error
            raise
        return payload, attachments

    def send_attachment(self, attachment_id, download=False):
        user = self.require_user()
        with database() as connection:
            attachment = connection.execute(
                """
                SELECT attachments.storage_name, attachments.original_name,
                       attachments.mime_type, attachments.size, submissions.department
                FROM submission_attachments AS attachments
                JOIN submissions ON submissions.id = attachments.submission_id
                WHERE attachments.id = ?
                """,
                (attachment_id,),
            ).fetchone()
        if attachment is None or (
            user["role"] != "admin" and user["department"] != attachment["department"]
        ):
            raise APIError(404, "Attachment not found.")

        storage_connection = None
        try:
            if supabase_storage_enabled():
                storage_connection, attachment_file = supabase_storage_request(
                    "GET", attachment["storage_name"]
                )
                size = attachment["size"]
            else:
                attachment_file = (
                    attachment_directory() / attachment["storage_name"]
                ).open("rb")
                size = os.fstat(attachment_file.fileno()).st_size
        except FileNotFoundError as error:
            raise APIError(404, "Attachment file not found.") from error
        except (OSError, http.client.HTTPException) as error:
            raise APIError(500, "Attachment could not be read.") from error

        try:
            self.send_response(200)
            self.send_header("Content-Type", attachment["mime_type"])
            self.send_header("Content-Length", str(size))
            encoded_name = quote(attachment["original_name"], safe="")
            previewable = attachment["mime_type"] in (
                "application/pdf",
                "image/jpeg",
                "image/png",
            )
            disposition = "attachment" if download or not previewable else "inline"
            self.send_header(
                "Content-Disposition",
                f"{disposition}; filename*=UTF-8''{encoded_name}",
            )
            self.send_header("Cache-Control", "private, no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            while True:
                content = attachment_file.read(STREAM_CHUNK_SIZE)
                if not content:
                    break
                self.wfile.write(content)
        finally:
            attachment_file.close()
            if storage_connection is not None:
                storage_connection.close()

    def session_user(self):
        cookie = SimpleCookie()
        try:
            cookie.load(self.headers.get("Cookie", ""))
        except Exception:
            return None
        if "session" not in cookie:
            return None

        token_hash = hashlib.sha256(cookie["session"].value.encode("ascii")).hexdigest()
        now = int(time.time())
        with database() as connection:
            row = connection.execute(
                """
                SELECT users.username, users.department, users.role, users.email
                FROM sessions
                JOIN users ON users.username = sessions.username
                WHERE sessions.token_hash = ? AND sessions.expires_at > ?
                """,
                (token_hash, now),
            ).fetchone()
            connection.execute("DELETE FROM sessions WHERE expires_at <= ?", (now,))
        return public_user(row) if row else None

    def require_user(self):
        user = self.session_user()
        if user is None:
            raise APIError(401, "Please sign in.")
        return user

    def require_admin(self):
        user = self.require_user()
        if user["role"] != "admin":
            raise APIError(403, "Only the administrator can review submissions.")
        return user

    def do_GET(self):
        path = urlsplit(self.path).path
        if not path.startswith("/api/"):
            requested_path = Path(self.translate_path(path)).resolve()
            private_paths = {
                DB_PATH.resolve(),
                Path(f"{DB_PATH}-journal").resolve(),
                Path(f"{DB_PATH}-shm").resolve(),
                Path(f"{DB_PATH}-wal").resolve(),
            }
            private_attachment_dir = attachment_directory().resolve()
            if (
                requested_path in private_paths
                or requested_path == private_attachment_dir
                or private_attachment_dir in requested_path.parents
            ):
                self.send_error(404)
                return
            return super().do_GET()
        try:
            attachment_match = re.fullmatch(r"/api/attachments/([0-9]+)", path)
            if attachment_match:
                download = parse_qs(urlsplit(self.path).query).get("download") == ["1"]
                self.send_attachment(int(attachment_match.group(1)), download)
                return
            if path.startswith("/api/attachments/"):
                raise APIError(404, "Attachment not found.")
            if path == "/api/session":
                user = self.require_user()
                self.send_json(200, {"user": user})
                return
            if path == "/api/admin/departments":
                self.require_admin()
                self.send_json(200, {"departments": sorted(DEPARTMENTS)})
                return
            if path == "/api/calendar":
                self.require_user()
                with database() as connection:
                    rows = connection.execute(
                        """
                        SELECT id, department, type, name, event_date
                        FROM submissions
                        WHERE status = 'Approved'
                        ORDER BY event_date, id
                        """
                    ).fetchall()
                self.send_json(
                    200,
                    {
                        "submissions": [
                            {
                                "id": row["id"],
                                "department": row["department"],
                                "type": row["type"],
                                "name": row["name"],
                                "date": row["event_date"],
                            }
                            for row in rows
                        ]
                    },
                )
                return
            if path == "/api/submissions":
                user = self.require_user()
                with database() as connection:
                    if user["role"] == "admin":
                        rows = connection.execute(
                            "SELECT * FROM submissions ORDER BY created_at DESC, id DESC"
                        ).fetchall()
                        attachment_rows = connection.execute(
                            """
                            SELECT id, submission_id, original_name, size, mime_type
                            FROM submission_attachments ORDER BY id
                            """
                        ).fetchall()
                    else:
                        rows = connection.execute(
                            """
                            SELECT * FROM submissions
                            WHERE department = ?
                            ORDER BY created_at DESC, id DESC
                            """,
                            (user["department"],),
                        ).fetchall()
                        attachment_rows = connection.execute(
                            """
                            SELECT attachments.id, attachments.submission_id,
                                   attachments.original_name, attachments.size,
                                   attachments.mime_type
                            FROM submission_attachments AS attachments
                            JOIN submissions ON submissions.id = attachments.submission_id
                            WHERE submissions.department = ?
                            ORDER BY attachments.id
                            """,
                            (user["department"],),
                        ).fetchall()
                attachments_by_submission = {}
                for attachment in attachment_rows:
                    attachments_by_submission.setdefault(
                        attachment["submission_id"], []
                    ).append(attachment)
                self.send_json(
                    200,
                    {
                        "submissions": [
                            public_submission(
                                row, attachments_by_submission.get(row["id"], [])
                            )
                            for row in rows
                        ]
                    },
                )
                return
            raise APIError(404, "API endpoint not found.")
        except APIError as error:
            self.send_json(error.status, {"error": str(error)})

    def do_DELETE(self):
        path = urlsplit(self.path).path
        if not path.startswith("/api/"):
            self.send_json(404, {"error": "Endpoint not found."})
            return
        try:
            match = re.fullmatch(r"/api/attachments/([0-9]+)", path)
            if not match:
                raise APIError(404, "Attachment not found.")
            user = self.require_user()
            if user["role"] != "department":
                raise APIError(403, "Only department accounts can remove attachments.")
            with database() as connection:
                attachment = connection.execute(
                    """
                    SELECT attachments.id, attachments.storage_name,
                           submissions.department, submissions.status
                    FROM submission_attachments AS attachments
                    JOIN submissions ON submissions.id = attachments.submission_id
                    WHERE attachments.id = ?
                    """,
                    (int(match.group(1)),),
                ).fetchone()
                if (
                    attachment is None
                    or attachment["department"] != user["department"]
                    or attachment["status"] != "Declined"
                ):
                    raise APIError(404, "Attachment not found.")
                connection.execute(
                    "DELETE FROM submission_attachments WHERE id = ?",
                    (int(match.group(1)),),
                )
            remove_attachment_files([attachment["storage_name"]])
            self.send_json(200, {"removed_attachment_id": int(match.group(1))})
        except APIError as error:
            self.send_json(error.status, {"error": str(error)})

    def do_POST(self):
        path = urlsplit(self.path).path
        if not path.startswith("/api/"):
            self.send_json(404, {"error": "Endpoint not found."})
            return
        try:
            correction_match = re.fullmatch(
                r"/api/submissions/([0-9]+)/correction", path
            )
            if (
                (path == "/api/submissions" or correction_match)
                and self.headers.get("Content-Type", "").lower().startswith("multipart/form-data;")
            ):
                user = self.require_user()
                payload, attachments = self.read_submission_multipart()
                try:
                    if correction_match:
                        self.handle_correction(
                            int(correction_match.group(1)), payload, attachments, user
                        )
                    else:
                        self.handle_submission(payload, attachments, user)
                except APIError:
                    remove_staged_attachment_files(
                        attachment["storage_name"] for attachment in attachments
                    )
                    raise
                return
            payload = self.read_json()
            if path == "/api/signup":
                self.handle_signup(payload)
            elif path == "/api/login":
                self.handle_login(payload)
            elif path == "/api/logout":
                self.handle_logout()
            elif path == "/api/password-reset/request":
                self.handle_password_reset_request(payload)
            elif path == "/api/password-reset/confirm":
                self.handle_password_reset_confirm(payload)
            elif path == "/api/admin/email":
                self.handle_admin_email(payload)
            elif path == "/api/submissions":
                self.handle_submission(payload)
            else:
                match = re.fullmatch(
                    r"/api/submissions/([0-9]+)/(review|correction|return)", path
                )
                if not match:
                    raise APIError(404, "API endpoint not found.")
                submission_id = int(match.group(1))
                if match.group(2) == "review":
                    self.handle_review(submission_id, payload)
                elif match.group(2) == "correction":
                    self.handle_correction(submission_id, payload)
                else:
                    self.handle_return(submission_id, payload)
        except APIError as error:
            self.send_json(error.status, {"error": str(error)})

    def handle_signup(self, payload):
        username = payload.get("username")
        department = payload.get("department")
        password = payload.get("password")
        if isinstance(username, str) and username.casefold() == "admin":
            raise APIError(400, "The admin account is reserved for administrator setup.")
        if department not in DEPARTMENTS:
            raise APIError(400, "Choose a valid department.")
        email = validate_email(payload.get("email"))
        try:
            create_user(username, department, password, "department", email)
        except ValueError as error:
            raise APIError(400, str(error)) from error
        except DB_INTEGRITY_ERRORS as error:
            raise APIError(409, "That username is already registered.") from error

        response = {
            "message": "Department account created successfully. "
            "A confirmation email has been sent. Please sign in.",
            "notification_sent": True,
        }
        try:
            send_department_account_confirmation_email(email, username, department)
        except (APIError, OSError, smtplib.SMTPException, ValueError) as error:
            self.log_error(
                "Department account confirmation email failed for %s: %s",
                username,
                error,
            )
            response["message"] = (
                "Department account created successfully. Please sign in."
            )
            response["notification_sent"] = False
            response["notification_warning"] = (
                "The confirmation email could not be sent. "
                "Please contact the system administrator."
            )
        self.send_json(201, response)

    def handle_login(self, payload):
        username = payload.get("username")
        password = payload.get("password")
        if not isinstance(username, str) or not isinstance(password, str):
            raise APIError(400, "Enter your username and password.")
        with database() as connection:
            row = connection.execute(
                """
                SELECT username, department, role, email, salt, password_hash
                FROM users WHERE LOWER(username) = LOWER(?)
                """,
                (username.strip(),),
            ).fetchone()
        if row is None or not hmac.compare_digest(
            password_hash(password, row["salt"]) if row else b"",
            row["password_hash"] if row else b"\x00" * 32,
        ):
            raise APIError(401, "Username or password is incorrect.")

        token = secrets.token_urlsafe(32)
        token_hash = hashlib.sha256(token.encode("ascii")).hexdigest()
        expires_at = int(time.time()) + SESSION_LIFETIME
        with database() as connection:
            connection.execute(
                "INSERT INTO sessions (token_hash, username, expires_at) VALUES (?, ?, ?)",
                (token_hash, row["username"], expires_at),
            )
        cookie_attributes = (
            f"session={token}; HttpOnly; SameSite=Strict; Path=/; Max-Age={SESSION_LIFETIME}"
        )
        if self.secure_cookie_enabled():
            cookie_attributes += "; Secure"
        self.send_json(
            200,
            {"user": public_user(row)},
            {"Set-Cookie": cookie_attributes},
        )

    def handle_logout(self):
        user = self.session_user()
        cookie = SimpleCookie()
        cookie.load(self.headers.get("Cookie", ""))
        if user and "session" in cookie:
            token_hash = hashlib.sha256(cookie["session"].value.encode("ascii")).hexdigest()
            with database() as connection:
                connection.execute("DELETE FROM sessions WHERE token_hash = ?", (token_hash,))
        cookie_attributes = "session=; HttpOnly; SameSite=Strict; Path=/; Max-Age=0"
        if self.secure_cookie_enabled():
            cookie_attributes += "; Secure"
        self.send_json(
            200,
            {"message": "Signed out."},
            {"Set-Cookie": cookie_attributes},
        )

    def handle_password_reset_request(self, payload):
        email = validate_email(payload.get("email"))
        password_reset_mail_settings()
        now = int(time.time())
        reset_requests = []
        with database() as connection:
            connection.execute(
                "DELETE FROM password_reset_tokens WHERE expires_at <= ?", (now,)
            )
            accounts = connection.execute(
                """
                SELECT username, email FROM users
                WHERE LOWER(email) = LOWER(?)
                ORDER BY username
                """,
                (email,),
            )
            for account in accounts:
                last_request = connection.execute(
                    "SELECT requested_at FROM password_reset_throttle WHERE username = ?",
                    (account["username"],),
                ).fetchone()
                if (
                    last_request
                    and now - last_request["requested_at"] < RESET_REQUEST_COOLDOWN
                ):
                    continue

                token = secrets.token_urlsafe(32)
                token_hash = hashlib.sha256(token.encode("ascii")).hexdigest()
                connection.execute(
                    "DELETE FROM password_reset_tokens WHERE username = ?",
                    (account["username"],),
                )
                connection.execute(
                    """
                    INSERT INTO password_reset_tokens (token_hash, username, expires_at)
                    VALUES (?, ?, ?)
                    """,
                    (token_hash, account["username"], now + RESET_TOKEN_LIFETIME),
                )
                connection.execute(
                    """
                    INSERT INTO password_reset_throttle (username, requested_at)
                    VALUES (?, ?)
                    ON CONFLICT(username) DO UPDATE SET requested_at = excluded.requested_at
                    """,
                    (account["username"], now),
                )
                reset_requests.append(
                    (account["username"], account["email"], token, token_hash)
                )

        for username, account_email, token, token_hash in reset_requests:
            try:
                send_password_reset_email(account_email, token, username)
            except (APIError, OSError, smtplib.SMTPException, ValueError) as error:
                with database() as connection:
                    connection.execute(
                        "DELETE FROM password_reset_tokens WHERE token_hash = ?",
                        (token_hash,),
                    )
                    connection.execute(
                        """
                        DELETE FROM password_reset_throttle
                        WHERE username = ? AND requested_at = ?
                        """,
                        (username, now),
                    )
                self.log_error(
                    "Password-reset email delivery failed for %s: %s",
                    username,
                    error,
                )
                raise APIError(
                    503,
                    "Could not send the reset email. Please contact the system administrator.",
                ) from error

        self.send_json(
            200,
            {
                "message": "If that address is associated with an account, a reset link has been sent."
            },
        )

    def handle_password_reset_confirm(self, payload):
        token = payload.get("token")
        password = payload.get("password")
        if not isinstance(token, str) or not token or len(token) > 256:
            raise APIError(400, "The reset link is invalid or expired.")
        validate_password(password)
        token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
        now = int(time.time())
        with database() as connection:
            row = connection.execute(
                """
                SELECT password_reset_tokens.username, users.email
                FROM password_reset_tokens
                JOIN users ON users.username = password_reset_tokens.username
                WHERE password_reset_tokens.token_hash = ?
                    AND password_reset_tokens.expires_at > ?
                """,
                (token_hash, now),
            ).fetchone()
            if row is None:
                raise APIError(400, "The reset link is invalid or expired.")
            salt = secrets.token_bytes(16)
            connection.execute(
                "UPDATE users SET salt = ?, password_hash = ? WHERE username = ?",
                (salt, password_hash(password, salt), row["username"]),
            )
            connection.execute(
                "DELETE FROM sessions WHERE username = ?", (row["username"],)
            )
            connection.execute(
                "DELETE FROM password_reset_tokens WHERE username = ?", (row["username"],)
            )
            connection.execute(
                "DELETE FROM password_reset_throttle WHERE username = ?",
                (row["username"],),
            )
            connection.execute(
                "DELETE FROM password_reset_throttle WHERE username = ?", (row["username"],)
            )
        response = {"message": "Password reset. You can now sign in."}
        try:
            send_password_changed_confirmation_email(row["email"], row["username"])
        except (APIError, OSError, smtplib.SMTPException, ValueError) as error:
            self.log_error(
                "Password-change confirmation email failed for %s: %s",
                row["username"],
                error,
            )
            response["notification_warning"] = (
                "Your password was changed, but the confirmation email could not "
                "be sent. Please contact the system administrator if you did not "
                "request this change."
            )
        self.send_json(200, response)

    def handle_admin_email(self, payload):
        self.require_admin()
        email = validate_email(payload.get("email"))
        try:
            set_admin_email(email)
        except ValueError as error:
            raise APIError(400, str(error)) from error
        except DB_INTEGRITY_ERRORS as error:
            raise APIError(409, "That email address is already in use.") from error
        self.send_json(200, {"message": "Admin email address saved."})

    def handle_submission(self, payload, attachments=(), user=None):
        user = user or self.require_user()
        if user["role"] == "admin":
            department = payload.get("department")
            if not isinstance(department, str) or department not in DEPARTMENTS:
                raise APIError(400, "Choose a valid department.")
        else:
            department = user["department"]
        submission_type = payload.get("type")
        name = payload.get("name")
        event_date = payload.get("date")
        if submission_type not in SUBMISSION_TYPES:
            raise APIError(400, "Choose Program, Meeting, or Benchmarking.")
        if not isinstance(name, str) or not name.strip() or len(name.strip()) > 200:
            raise APIError(400, "Enter a name up to 200 characters.")
        if not isinstance(event_date, str):
            raise APIError(400, "Enter a valid event date.")
        try:
            date.fromisoformat(event_date)
        except ValueError as error:
            raise APIError(400, "Enter a valid event date.") from error

        stored_attachments = list(attachments)
        uploaded_storage_names = []
        try:
            for attachment in stored_attachments:
                uploaded_storage_names.append(attachment["storage_name"])
                upload_attachment(attachment["storage_name"])
            now = int(time.time())
            with database() as connection:
                cursor = connection.execute(
                    """
                    INSERT INTO submissions
                        (owner_username, department, type, name, event_date, status, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, 'Pending', ?, ?) RETURNING id
                    """,
                    (
                        user["username"],
                        department,
                        submission_type,
                        name.strip(),
                        event_date,
                        now,
                        now,
                    ),
                )
                submission_id = cursor.fetchone()["id"]
                for attachment in stored_attachments:
                    connection.execute(
                        """
                        INSERT INTO submission_attachments
                            (submission_id, storage_name, original_name, mime_type, size, created_at)
                        VALUES (?, ?, ?, ?, ?, ?)
                        """,
                        (
                            submission_id,
                            attachment["storage_name"],
                            attachment["name"],
                            attachment["mime_type"],
                            attachment["size"],
                            now,
                        ),
                    )
                row = connection.execute(
                    "SELECT * FROM submissions WHERE id = ?", (submission_id,)
                ).fetchone()
                attachment_rows = connection.execute(
                    """
                    SELECT id, submission_id, original_name, size, mime_type
                    FROM submission_attachments WHERE submission_id = ?
                    ORDER BY id
                    """,
                    (submission_id,),
                ).fetchall()
        except Exception as error:
            if uploaded_storage_names:
                try:
                    remove_attachment_files(uploaded_storage_names)
                except (OSError, http.client.HTTPException) as cleanup_error:
                    self.log_error(
                        "Could not remove incomplete Storage uploads: %s",
                        cleanup_error,
                    )
            remove_staged_attachment_files(
                attachment["storage_name"] for attachment in stored_attachments
            )
            if isinstance(error, OSError):
                raise APIError(500, "Attachments could not be saved.") from error
            raise
        try:
            clear_uploaded_staging_files(
                attachment["storage_name"] for attachment in stored_attachments
            )
        except OSError as error:
            self.log_error("Could not remove temporary upload files: %s", error)
        response = {"submission": public_submission(row, attachment_rows)}
        if user["role"] == "department":
            notification_warning = self.notify_admin_new_submission(
                row, attachment_rows
            )
            if notification_warning:
                response["notification_warning"] = notification_warning
        self.send_json(201, response)

    def notify_admin_new_submission(self, submission, attachments):
        with database() as connection:
            admin = connection.execute(
                "SELECT email FROM users WHERE role = 'admin'"
            ).fetchone()
        if admin is None or not admin["email"]:
            return (
                "The submission was saved, but the Admin notification email "
                "address is not configured."
            )
        try:
            send_new_submission_admin_email(
                admin["email"], submission, attachments
            )
        except (APIError, OSError, smtplib.SMTPException, ValueError) as error:
            self.log_error(
                "New-submission email delivery failed for submission %s: %s",
                submission["id"],
                error,
            )
            return (
                "The submission was saved, but the Admin notification email "
                "could not be sent. Check the mail server settings."
            )
        return None

    def handle_review(self, submission_id, payload):
        self.require_admin()
        status = payload.get("status")
        comment = payload.get("comment", "")
        if status not in {"Approved", "Declined"}:
            raise APIError(400, "Choose Approved or Declined.")
        if not isinstance(comment, str) or len(comment) > 2000:
            raise APIError(400, "Comments must be 2,000 characters or fewer.")
        with database() as connection:
            cursor = connection.execute(
                """
                UPDATE submissions
                SET status = ?, admin_comment = ?, updated_at = ?
                WHERE id = ? AND status = 'Pending'
                """,
                (status, comment.strip(), int(time.time()), submission_id),
            )
            if cursor.rowcount == 0:
                exists = connection.execute(
                    "SELECT 1 FROM submissions WHERE id = ?", (submission_id,)
                ).fetchone()
                if not exists:
                    raise APIError(404, "Submission not found.")
                raise APIError(409, "This submission is no longer pending review.")
            row = connection.execute(
                """
                SELECT submissions.*,
                       CASE
                           WHEN users.role = 'department' THEN users.email
                           ELSE (
                               SELECT department_users.email
                               FROM users AS department_users
                               WHERE department_users.department = submissions.department
                                   AND department_users.role = 'department'
                                   AND department_users.email IS NOT NULL
                               ORDER BY department_users.username
                               LIMIT 1
                           )
                       END AS notification_email
                FROM submissions
                JOIN users ON users.username = submissions.owner_username
                WHERE submissions.id = ?
                """,
                (submission_id,),
            ).fetchone()
        response = {"submission": public_submission(row)}
        notification_warning = self.notify_submitter(row, status, comment.strip())
        if notification_warning:
            response["notification_warning"] = notification_warning
        self.send_json(200, response)

    def handle_return(self, submission_id, payload):
        self.require_admin()
        comment = payload.get("comment")
        if not isinstance(comment, str) or not comment.strip():
            raise APIError(400, "Add a comment explaining what needs correction.")
        if len(comment) > 2000:
            raise APIError(400, "Comments must be 2,000 characters or fewer.")
        with database() as connection:
            cursor = connection.execute(
                """
                UPDATE submissions
                SET status = 'Declined', admin_comment = ?, updated_at = ?
                WHERE id = ? AND status = 'Approved'
                """,
                (comment.strip(), int(time.time()), submission_id),
            )
            if cursor.rowcount == 0:
                exists = connection.execute(
                    "SELECT 1 FROM submissions WHERE id = ?", (submission_id,)
                ).fetchone()
                if not exists:
                    raise APIError(404, "Submission not found.")
                raise APIError(409, "Only approved submissions can be returned.")
            row = connection.execute(
                """
                SELECT submissions.*,
                       CASE
                           WHEN users.role = 'department' THEN users.email
                           ELSE (
                               SELECT department_users.email
                               FROM users AS department_users
                               WHERE department_users.department = submissions.department
                                   AND department_users.role = 'department'
                                   AND department_users.email IS NOT NULL
                               ORDER BY department_users.username
                               LIMIT 1
                           )
                       END AS notification_email
                FROM submissions
                JOIN users ON users.username = submissions.owner_username
                WHERE submissions.id = ?
                """,
                (submission_id,),
            ).fetchone()
        response = {"submission": public_submission(row)}
        notification_warning = self.notify_submitter(
            row, "Declined", comment.strip(), returned=True
        )
        if notification_warning:
            response["notification_warning"] = notification_warning
        self.send_json(200, response)

    def notify_submitter(self, submission, decision, comment, returned=False):
        email = submission["notification_email"]
        if not email:
            return (
                "The decision was saved, but the submitter has no registered email "
                "address for notifications."
            )
        try:
            send_submission_decision_email(
                email,
                submission["name"],
                submission["department"],
                decision,
                comment,
                submission["updated_at"],
                returned,
            )
        except (APIError, OSError, smtplib.SMTPException, ValueError) as error:
            self.log_error(
                "Decision email delivery failed for submission %s: %s",
                submission["id"],
                error,
            )
            return (
                "The decision was saved, but the notification email could not be sent. "
                "Check the mail server settings."
            )
        return None

    def handle_correction(self, submission_id, payload, attachments=(), user=None):
        user = user or self.require_user()
        if user["role"] != "department":
            raise APIError(403, "Only department accounts can edit submissions.")
        submission_type = payload.get("type")
        name = payload.get("name")
        event_date = payload.get("date")
        removed_ids_raw = payload.get("remove_attachment_ids", "")
        removed_ids = []
        if removed_ids_raw:
            try:
                removed_ids = json.loads(removed_ids_raw)
            except json.JSONDecodeError as error:
                raise APIError(400, "Invalid attachment removal selection.") from error
            if not isinstance(removed_ids, list) or any(
                not isinstance(attachment_id, int) or attachment_id < 1
                for attachment_id in removed_ids
            ):
                raise APIError(400, "Invalid attachment removal selection.")
            removed_ids = list(dict.fromkeys(removed_ids))
        if submission_type not in (*SUBMISSION_TYPES, *LEGACY_SUBMISSION_TYPES):
            raise APIError(400, "Choose Program, Meeting, or Benchmarking.")
        if not isinstance(name, str) or not name.strip() or len(name.strip()) > 200:
            raise APIError(400, "Enter a name up to 200 characters.")
        if not isinstance(event_date, str):
            raise APIError(400, "Enter a valid event date.")
        try:
            date.fromisoformat(event_date)
        except ValueError as error:
            raise APIError(400, "Enter a valid event date.") from error

        stored_attachments = list(attachments)
        uploaded_storage_names = []
        try:
            for attachment in stored_attachments:
                uploaded_storage_names.append(attachment["storage_name"])
                upload_attachment(attachment["storage_name"])
            now = int(time.time())
            with database() as connection:
                cursor = connection.execute(
                    """
                    UPDATE submissions
                    SET type = ?, name = ?, event_date = ?, status = 'Pending', updated_at = ?
                    WHERE id = ? AND department = ? AND status = 'Declined'
                        AND (
                            owner_username = ?
                            OR EXISTS (
                                SELECT 1 FROM users AS owner
                                WHERE owner.username = submissions.owner_username
                                    AND owner.role = 'admin'
                            )
                        )
                    """,
                    (
                        submission_type,
                        name.strip(),
                        event_date,
                        now,
                        submission_id,
                        user["department"],
                        user["username"],
                    ),
                )
                if cursor.rowcount == 0:
                    exists = connection.execute(
                        """
                        SELECT 1 FROM submissions
                        WHERE id = ? AND department = ?
                            AND (
                                owner_username = ?
                                OR EXISTS (
                                    SELECT 1 FROM users AS owner
                                    WHERE owner.username = submissions.owner_username
                                        AND owner.role = 'admin'
                                )
                            )
                        """,
                        (submission_id, user["department"], user["username"]),
                    ).fetchone()
                    if not exists:
                        raise APIError(404, "Submission not found.")
                    raise APIError(409, "Only declined submissions can be corrected.")
                removed_storage_names = []
                for attachment_id in removed_ids:
                    existing = connection.execute(
                        """
                        SELECT storage_name
                        FROM submission_attachments
                        WHERE id = ? AND submission_id = ?
                        """,
                        (attachment_id, submission_id),
                    ).fetchone()
                    if existing is None:
                        raise APIError(404, "One of the selected attachments was not found.")
                    removed_storage_names.append(existing["storage_name"])
                    connection.execute(
                        "DELETE FROM submission_attachments WHERE id = ?",
                        (attachment_id,),
                    )
                for attachment in stored_attachments:
                    connection.execute(
                        """
                        INSERT INTO submission_attachments
                            (submission_id, storage_name, original_name, mime_type, size, created_at)
                        VALUES (?, ?, ?, ?, ?, ?)
                        """,
                        (
                            submission_id,
                            attachment["storage_name"],
                            attachment["name"],
                            attachment["mime_type"],
                            attachment["size"],
                            now,
                        ),
                    )
                row = connection.execute(
                    "SELECT * FROM submissions WHERE id = ?", (submission_id,)
                ).fetchone()
                attachment_rows = connection.execute(
                    """
                    SELECT id, submission_id, original_name, size, mime_type
                    FROM submission_attachments WHERE submission_id = ?
                    ORDER BY id
                    """,
                    (submission_id,),
                ).fetchall()
        except Exception as error:
            if uploaded_storage_names:
                try:
                    remove_attachment_files(uploaded_storage_names)
                except (OSError, http.client.HTTPException) as cleanup_error:
                    self.log_error(
                        "Could not remove incomplete Storage uploads: %s",
                        cleanup_error,
                    )
            clear_uploaded_staging_files(
                attachment["storage_name"] for attachment in stored_attachments
            )
            if isinstance(error, OSError):
                raise APIError(500, "Attachments could not be saved.") from error
            raise
        response = {"submission": public_submission(row, attachment_rows)}
        try:
            clear_uploaded_staging_files(
                attachment["storage_name"] for attachment in stored_attachments
            )
        except OSError as error:
            self.log_error("Could not remove temporary upload files: %s", error)
        if removed_storage_names:
            try:
                remove_attachment_files(removed_storage_names)
            except (OSError, http.client.HTTPException) as error:
                self.log_error(
                    "Could not remove replaced attachments for submission %s: %s",
                    submission_id,
                    error,
                )
                response["notification_warning"] = (
                    "The correction was saved, but removed attachment files could "
                    "not be deleted from storage. Contact the system administrator."
                )
        self.send_json(200, response)


def create_admin_interactively():
    with database() as connection:
        existing = connection.execute(
            "SELECT 1 FROM users WHERE LOWER(username) = 'admin'"
        ).fetchone()
    if existing:
        raise SystemExit("The admin account already exists.")

    while True:
        email = input("Admin email address: ").strip()
        try:
            email = validate_email(email)
            break
        except APIError as error:
            print(str(error))

    while True:
        password = getpass("Choose a password for admin (at least 6 characters): ")
        confirmation = getpass("Confirm admin password: ")
        try:
            validate_password(password)
        except APIError as error:
            print(str(error))
            continue
        if password != confirmation:
            print("Passwords do not match.")
            continue
        try:
            create_user("admin", None, password, "admin", email)
        except DB_INTEGRITY_ERRORS as error:
            raise SystemExit("The admin account already exists.") from error
        print("Admin account created. Sign in with username: admin")
        return


def set_admin_email_interactively():
    while True:
        email = input("Admin email address: ").strip()
        try:
            set_admin_email(email)
            print("Admin email address saved.")
            return
        except APIError as error:
            print(str(error))
        except ValueError as error:
            raise SystemExit(str(error)) from error


def reset_user_password(username, password):
    validate_password(password)
    with database() as connection:
        row = connection.execute(
            "SELECT username FROM users WHERE LOWER(username) = LOWER(?)",
            (username,),
        ).fetchone()
        if row is None:
            raise ValueError(f"No account exists for username: {username}")
        salt = secrets.token_bytes(16)
        connection.execute(
            "UPDATE users SET salt = ?, password_hash = ? WHERE username = ?",
            (salt, password_hash(password, salt), row["username"]),
        )
        connection.execute("DELETE FROM sessions WHERE username = ?", (row["username"],))
        connection.execute(
            "DELETE FROM password_reset_tokens WHERE username = ?", (row["username"],)
        )
    return row["username"]


def reset_admin_credentials(username, password, email=None):
    if not isinstance(username, str) or not USERNAME_PATTERN.fullmatch(username):
        raise ValueError(
            "Username must be 3 to 32 letters, numbers, dots, dashes, or underscores."
        )
    validate_password(password)
    if email is not None:
        email = validate_email(email)

    with database() as connection:
        row = connection.execute(
            "SELECT username, email FROM users WHERE role = 'admin'"
        ).fetchone()
        if row is None:
            raise ValueError("The admin account has not been created.")

        conflict = connection.execute(
            "SELECT username FROM users "
            "WHERE LOWER(username) = LOWER(?) AND LOWER(username) != LOWER(?)",
            (username, row["username"]),
        ).fetchone()
        if conflict:
            raise ValueError("That username is already in use.")

        old_username = row["username"]
        salt = secrets.token_bytes(16)
        if username != old_username:
            if not DATABASE_URL:
                connection.execute("PRAGMA foreign_keys = OFF")
            connection.execute(
                "UPDATE users SET username = ? WHERE username = ?",
                (username, old_username),
            )
            connection.execute(
                "UPDATE sessions SET username = ? WHERE username = ?",
                (username, old_username),
            )
            connection.execute(
                "UPDATE password_reset_tokens SET username = ? WHERE username = ?",
                (username, old_username),
            )
            connection.execute(
                "UPDATE password_reset_throttle SET username = ? WHERE username = ?",
                (username, old_username),
            )
            connection.execute(
                "UPDATE submissions SET owner_username = ? WHERE owner_username = ?",
                (username, old_username),
            )
            if not DATABASE_URL:
                connection.execute("PRAGMA foreign_keys = ON")

        connection.execute(
            "UPDATE users SET username = ?, salt = ?, password_hash = ?, email = ? "
            "WHERE role = 'admin'",
            (
                username,
                salt,
                password_hash(password, salt),
                email if email is not None else row["email"],
            ),
        )
        connection.execute("DELETE FROM sessions WHERE username = ?", (username,))
        connection.execute(
            "DELETE FROM password_reset_tokens WHERE username = ?", (username,)
        )
    return username


def reset_admin_interactively():
    while True:
        username = input("New admin username (3 to 32 characters): ").strip()
        password = getpass("Choose a new password for admin (at least 6 characters): ")
        confirmation = getpass("Confirm admin password: ")
        if password != confirmation:
            print("Passwords do not match.")
            continue
        try:
            reset_admin_credentials(username, password)
            print(f"Admin credentials updated. Sign in with username: {username}")
            return
        except (APIError, ValueError) as error:
            print(str(error))


def set_admin_email(email):
    email = validate_email(email)
    with database() as connection:
        row = connection.execute(
            "SELECT username FROM users WHERE role = 'admin'"
        ).fetchone()
        if row is None:
            raise ValueError("The admin account has not been created.")
        connection.execute(
            "UPDATE users SET email = ? WHERE username = ?",
            (email, row["username"]),
        )
        connection.execute(
            "DELETE FROM password_reset_tokens WHERE username = ?", (row["username"],)
        )
    return email


def smtp_mail_settings(email_purpose):
    host = os.environ.get("EVENT_APP_SMTP_HOST", "").strip()
    sender = os.environ.get("EVENT_APP_SMTP_FROM", "").strip()
    username = os.environ.get("EVENT_APP_SMTP_USERNAME", "").strip()
    password = os.environ.get("EVENT_APP_SMTP_PASSWORD", "")
    if not host or not sender:
        raise APIError(
            503,
            f"{email_purpose} email is not configured. Contact the system administrator.",
        )
    try:
        port = int(os.environ.get("EVENT_APP_SMTP_PORT", "587"))
        sender = validate_email(sender)
    except (ValueError, APIError) as error:
        raise APIError(503, f"{email_purpose} email settings are invalid.") from error
    if not 1 <= port <= 65535 or bool(username) != bool(password):
        raise APIError(503, f"{email_purpose} email settings are invalid.")
    return host, port, username, password, sender


def password_reset_mail_settings():
    public_url = os.environ.get(
        "EVENT_APP_PUBLIC_URL", "http://127.0.0.1:4173"
    ).rstrip("/")
    host, port, username, password, sender = smtp_mail_settings("Password-reset")
    parsed_url = urlsplit(public_url)
    if parsed_url.scheme not in {"http", "https"} or not parsed_url.netloc:
        raise APIError(503, "The password-reset public URL is invalid.")
    return host, port, username, password, sender, public_url


def send_smtp_message(message, connection_settings):
    host, port, username, password = connection_settings
    with smtplib.SMTP(host, port, timeout=10) as smtp:
        smtp.ehlo()
        smtp.starttls(context=ssl.create_default_context())
        smtp.ehlo()
        if username:
            smtp.login(username, password)
        smtp.send_message(message)


def send_new_submission_admin_email(email, submission, attachments):
    host, port, username, password, sender = smtp_mail_settings(
        "New-submission notification"
    )
    submitted_at = datetime.fromtimestamp(
        submission["created_at"], timezone.utc
    ).strftime("%Y-%m-%d %H:%M UTC")
    attachment_names = [attachment["original_name"] for attachment in attachments]
    message = EmailMessage()
    message["Subject"] = (
        f"New Program of Works submission from {submission['department']}"
    )
    message["From"] = sender
    message["To"] = email
    message.set_content(
        "A Department submitted a Program of Works item for review.\n\n"
        f"Department: {submission['department']}\n"
        f"Program title: {submission['name']}\n"
        f"Submission type: {submission['type']}\n"
        f"Submitted by: {submission['owner_username']}\n"
        f"Submission date: {submitted_at}\n"
        f"Planned program date: {submission['event_date']}\n"
        f"Status: {submission['status']}\n"
        "Attachments: "
        + (", ".join(attachment_names) if attachment_names else "None")
    )
    send_smtp_message(message, (host, port, username, password))


def send_password_reset_email(email, token, username):
    host, port, username_auth, password, sender, public_url = (
        password_reset_mail_settings()
    )
    reset_link = f"{public_url}/index.html#reset={quote(token, safe='')}"
    message = EmailMessage()
    message["Subject"] = "Reset your Program of Works password"
    message["From"] = sender
    message["To"] = email
    message.set_content(
        "A password reset was requested for your Program of Works account.\n\n"
        f"Username: {username}\n\n"
        f"Use this one-time link within {RESET_TOKEN_LIFETIME // 60} minutes:\n"
        f"{reset_link}\n\n"
        "If you did not request this, you can ignore this email."
    )
    send_smtp_message(message, (host, port, username_auth, password))
    return reset_link


def send_password_changed_confirmation_email(email, username):
    host, port, username_auth, password, sender = smtp_mail_settings(
        "Password-change confirmation"
    )
    message = EmailMessage()
    message["Subject"] = "Your Program of Works password was changed"
    message["From"] = sender
    message["To"] = email
    message.set_content(
        "Hello,\n\n"
        f"The password for your Program of Works account ({username}) was changed "
        "successfully.\n\n"
        "If you did not make this change, contact the system administrator "
        "immediately.\n\n"
        "For your security, your password is not included in this email."
    )
    send_smtp_message(message, (host, port, username_auth, password))


def send_department_account_confirmation_email(email, username, department):
    host, port, username_auth, password, sender = smtp_mail_settings(
        "Department account confirmation"
    )
    message = EmailMessage()
    message["Subject"] = "Your Program of Works department account is ready"
    message["From"] = sender
    message["To"] = email
    message.set_content(
        "Hello,\n\n"
        "Your Department account for the Program of Works website has been "
        "successfully created.\n\n"
        f"Department: {department}\n"
        f"Username: {username}\n\n"
        "You may now sign in using your username and password. "
        "For your security, your password is not included in this email.\n\n"
        "If you did not create this account, please contact the system administrator."
    )
    send_smtp_message(
        message, (host, port, username_auth, password)
    )


def send_submission_decision_email(
    email, submission_name, department, decision, comment, decision_at, returned=False
):
    host, port, username, password, sender = smtp_mail_settings(
        "Submission notification"
    )
    if returned:
        subject = f"Program of Works returned for correction: {submission_name}"
        summary = "has been returned for correction by the administrator."
    elif decision == "Approved":
        subject = f"Program of Works approved: {submission_name}"
        summary = "has been approved by the administrator."
    else:
        subject = f"Program of Works declined: {submission_name}"
        summary = "has been declined by the administrator."

    message = EmailMessage()
    message["Subject"] = subject
    message["From"] = sender
    message["To"] = email
    decision_date = datetime.fromtimestamp(
        decision_at, timezone.utc
    ).strftime("%Y-%m-%d %H:%M UTC")
    message.set_content(
        f"Your Program of Works submission, \"{submission_name}\", {summary}\n"
        f"Department: {department}\n"
        f"Decision: {decision}\n"
        f"Decision date: {decision_date}\n"
        + (f"\nAdministrator feedback:\n{comment}\n" if comment else "")
    )
    send_smtp_message(message, (host, port, username, password))


def reset_password_interactively(username):
    with database() as connection:
        row = connection.execute(
            "SELECT username FROM users WHERE LOWER(username) = LOWER(?)",
            (username,),
        ).fetchone()
    if row is None:
        raise SystemExit(f"No account exists for username: {username}")

    while True:
        password = getpass(f"Choose a new password for {row['username']} (at least 6 characters): ")
        confirmation = getpass("Confirm new password: ")
        try:
            validate_password(password)
        except APIError as error:
            print(str(error))
            continue
        if password != confirmation:
            print("Passwords do not match.")
            continue

        reset_user_password(row["username"], password)
        print(f"Password reset for {row['username']}.")
        return


def main():
    global DB_PATH
    parser = argparse.ArgumentParser(description="Program and event approval website")
    parser.add_argument(
        "command",
        nargs="?",
        choices=(
            "serve",
            "create-admin",
            "reset-admin",
            "reset-password",
            "set-admin-email",
            "backup-db",
        ),
        default="serve",
    )
    parser.add_argument("username", nargs="?")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=int(os.environ.get("PORT", "4173")))
    parser.add_argument("--db", type=Path, default=DB_PATH)
    parser.add_argument("--backup-path", type=Path)
    args = parser.parse_args()

    if args.command in {"reset-password"} and not args.username:
        parser.error(f"{args.command} requires a username")
    if args.command != "reset-password" and args.username:
        parser.error("username is only used with reset-password")
    if args.backup_path and args.command != "backup-db":
        parser.error("--backup-path is only used with backup-db")

    DB_PATH = args.db.expanduser().resolve()
    if args.command == "backup-db":
        try:
            destination = backup_database(args.backup_path)
        except (OSError, sqlite3.Error, ValueError) as error:
            raise SystemExit(f"Database backup failed: {error}") from error
        print(f"Database backup saved to {destination}")
        return

    initialize_database()

    if args.command == "create-admin":
        create_admin_interactively()
        return
    if args.command == "reset-admin":
        reset_admin_interactively()
        return
    if args.command == "reset-password":
        reset_password_interactively(args.username)
        return
    if args.command == "set-admin-email":
        set_admin_email_interactively()
        return

    ensure_admin_account()
    server = ThreadingHTTPServer((args.host, args.port), ApplicationHandler)
    server.daemon_threads = True
    print(f"Serving on http://{args.host}:{args.port}")
    print(f"Database: {DB_PATH}")
    print("Use HTTPS before sending passwords over an untrusted network.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping server.")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
