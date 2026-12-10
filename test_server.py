import http.cookiejar
import http.client
import json
import sqlite3
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest.mock import patch

import server


class ApplicationAPITests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp_directory = tempfile.TemporaryDirectory()
        server.DB_PATH = Path(cls.temp_directory.name) / "test.sqlite3"
        server.initialize_database()
        cls.http_server = server.ThreadingHTTPServer(
            ("127.0.0.1", 0), server.ApplicationHandler
        )
        cls.server_thread = threading.Thread(
            target=cls.http_server.serve_forever, daemon=True
        )
        cls.server_thread.start()
        cls.base_url = f"http://127.0.0.1:{cls.http_server.server_port}"

    @classmethod
    def tearDownClass(cls):
        cls.http_server.shutdown()
        cls.http_server.server_close()
        cls.server_thread.join()
        cls.temp_directory.cleanup()

    def setUp(self):
        with server.database() as connection:
            connection.execute("DELETE FROM sessions")
            connection.execute("DELETE FROM submissions")
            connection.execute("DELETE FROM users")
        for attachment_path in server.attachment_directory().iterdir():
            attachment_path.unlink()
        server.create_user("admin", None, "admin-pass-123", "admin")
        server.create_user("mho-user", "MHO", "mho-pass-123", "department")
        server.create_user("mho-other", "MHO", "other-pass-123", "department")
        server.create_user("peso-user", "PESO", "peso-pass-123", "department")
        self.admin = self.client()
        self.mho = self.client()
        self.mho_other = self.client()
        self.peso = self.client()
        self.login(self.admin, "admin", "admin-pass-123")
        self.login(self.mho, "mho-user", "mho-pass-123")
        self.login(self.mho_other, "mho-other", "other-pass-123")
        self.login(self.peso, "peso-user", "peso-pass-123")

    def client(self):
        cookie_jar = http.cookiejar.CookieJar()
        opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(cookie_jar)
        )
        return opener

    def request(self, client, path, method="GET", payload=None):
        data = None if payload is None else json.dumps(payload).encode("utf-8")
        headers = {}
        if data is not None:
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request(
            self.base_url + path, data=data, headers=headers, method=method
        )
        try:
            response = client.open(request)
        except urllib.error.HTTPError as error:
            response = error
        return response.code, json.loads(response.read().decode("utf-8"))

    def multipart_request(self, client, path, fields, files):
        boundary = "----program-event-attachment-test"
        body = bytearray()
        for name, value in fields.items():
            body.extend(f"--{boundary}\r\n".encode("ascii"))
            body.extend(
                f'Content-Disposition: form-data; name="{name}"\r\n\r\n'.encode("ascii")
            )
            body.extend(value.encode("utf-8"))
            body.extend(b"\r\n")
        for filename, content in files:
            body.extend(f"--{boundary}\r\n".encode("ascii"))
            body.extend(
                (
                    'Content-Disposition: form-data; name="attachments"; '
                    f'filename="{filename}"\r\n'
                    "Content-Type: application/octet-stream\r\n\r\n"
                ).encode("ascii")
            )
            body.extend(content)
            body.extend(b"\r\n")
        body.extend(f"--{boundary}--\r\n".encode("ascii"))
        request = urllib.request.Request(
            self.base_url + path,
            data=bytes(body),
            headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
            method="POST",
        )
        try:
            response = client.open(request)
        except urllib.error.HTTPError as error:
            response = error
        return response.code, response.read(), response.headers

    def stream_multipart_request(self, client, path, fields, files):
        boundary = "----large-program-event-attachment-test"
        field_parts = []
        for name, value in fields.items():
            field_parts.append(
                (
                    f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n'
                    f"{value}\r\n"
                ).encode("utf-8")
            )
        file_headers = [
            (
                f'--{boundary}\r\nContent-Disposition: form-data; name="attachments"; '
                f'filename="{filename}"\r\nContent-Type: application/pdf\r\n\r\n'
            ).encode("ascii")
            for filename, _, _ in files
        ]
        closing = f"--{boundary}--\r\n".encode("ascii")
        content_length = (
            sum(map(len, field_parts))
            + sum(len(header) + size + 2 for header, (_, size, _) in zip(file_headers, files))
            + len(closing)
        )
        cookie_handler = next(
            handler
            for handler in client.handlers
            if isinstance(handler, urllib.request.HTTPCookieProcessor)
        )
        cookie_header = "; ".join(
            f"{cookie.name}={cookie.value}" for cookie in cookie_handler.cookiejar
        )
        connection = http.client.HTTPConnection(
            "127.0.0.1", self.http_server.server_port, timeout=60
        )
        try:
            connection.putrequest("POST", path)
            connection.putheader(
                "Content-Type", f"multipart/form-data; boundary={boundary}"
            )
            connection.putheader("Content-Length", str(content_length))
            connection.putheader("Cookie", cookie_header)
            connection.endheaders()
            for part in field_parts:
                connection.send(part)
            chunk = b"x" * (1024 * 1024)
            for header, (_, size, signature) in zip(file_headers, files):
                connection.send(header)
                connection.send(signature)
                remaining = size - len(signature)
                while remaining > 0:
                    chunk_size = min(remaining, len(chunk))
                    connection.send(chunk[:chunk_size])
                    remaining -= chunk_size
                connection.send(b"\r\n")
            connection.send(closing)
            response = connection.getresponse()
            return response.status, response.read(), response.headers
        finally:
            connection.close()

    def login(self, client, username, password):
        status, _ = self.request(
            client,
            "/api/login",
            "POST",
            {"username": username, "password": password},
        )
        self.assertEqual(status, 200)

    def create_submission(self, client, name="Test event"):
        status, result = self.request(
            client,
            "/api/submissions",
            "POST",
            {"type": "Program", "name": name, "date": "2026-12-10"},
        )
        self.assertEqual(status, 201)
        return result["submission"]

    def test_all_submission_types_are_accepted_and_legacy_types_are_rejected(self):
        for submission_type in server.SUBMISSION_TYPES:
            status, result = self.request(
                self.mho,
                "/api/submissions",
                "POST",
                {
                    "type": submission_type,
                    "name": f"{submission_type} submission",
                    "date": "2026-12-10",
                },
            )
            self.assertEqual(status, 201)
            self.assertEqual(result["submission"]["type"], submission_type)

        for submission_type in server.LEGACY_SUBMISSION_TYPES:
            status, _ = self.request(
                self.mho,
                "/api/submissions",
                "POST",
                {
                    "type": submission_type,
                    "name": "Legacy type submission",
                    "date": "2026-12-10",
                },
            )
            self.assertEqual(status, 400)

    def test_database_migration_preserves_existing_submissions_and_attachments(self):
        with tempfile.TemporaryDirectory() as temp_directory:
            database_path = Path(temp_directory) / "legacy.sqlite3"
            with sqlite3.connect(database_path) as connection:
                connection.executescript(
                    """
                    PRAGMA foreign_keys = ON;
                    CREATE TABLE users (
                        username TEXT PRIMARY KEY COLLATE NOCASE,
                        department TEXT,
                        email TEXT,
                        role TEXT NOT NULL CHECK (role IN ('admin', 'department')),
                        salt BLOB NOT NULL,
                        password_hash BLOB NOT NULL,
                        created_at INTEGER NOT NULL
                    );
                    INSERT INTO users VALUES (
                        'legacy-user', 'MHO', NULL, 'department', X'01', X'02', 1
                    );
                    CREATE TABLE submissions (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        owner_username TEXT NOT NULL REFERENCES users(username),
                        department TEXT NOT NULL,
                        type TEXT NOT NULL CHECK (type IN ('Program', 'Event')),
                        name TEXT NOT NULL,
                        event_date TEXT NOT NULL,
                        status TEXT NOT NULL CHECK (
                            status IN ('Pending', 'Approved', 'Declined')
                        ),
                        admin_comment TEXT NOT NULL DEFAULT '',
                        created_at INTEGER NOT NULL,
                        updated_at INTEGER NOT NULL
                    );
                    INSERT INTO submissions VALUES (
                        1, 'legacy-user', 'MHO', 'Event', 'Legacy event',
                        '2026-12-10', 'Pending', '', 1, 1
                    );
                    CREATE TABLE submission_attachments (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        submission_id INTEGER NOT NULL
                            REFERENCES submissions(id) ON DELETE CASCADE,
                        storage_name TEXT NOT NULL UNIQUE,
                        original_name TEXT NOT NULL,
                        mime_type TEXT NOT NULL,
                        size INTEGER NOT NULL,
                        created_at INTEGER NOT NULL
                    );
                    INSERT INTO submission_attachments VALUES (
                        1, 1, 'legacy-file', 'legacy.pdf', 'application/pdf', 10, 1
                    );
                    """
                )

            original_database_path = server.DB_PATH
            server.DB_PATH = database_path
            try:
                server.initialize_database()
                with server.database() as connection:
                    submission = connection.execute(
                        "SELECT type, name FROM submissions WHERE id = 1"
                    ).fetchone()
                    attachment = connection.execute(
                        "SELECT original_name FROM submission_attachments WHERE id = 1"
                    ).fetchone()
                    connection.execute(
                        """
                        INSERT INTO submissions
                            (owner_username, department, type, name, event_date, status,
                             created_at, updated_at)
                        VALUES ('legacy-user', 'MHO', 'Meeting', 'New meeting',
                                '2026-12-11', 'Pending', 2, 2)
                        """
                    )
                    violations = connection.execute(
                        "PRAGMA foreign_key_check"
                    ).fetchall()
                self.assertEqual(submission["type"], "Event")
                self.assertEqual(submission["name"], "Legacy event")
                self.assertEqual(attachment["original_name"], "legacy.pdf")
                self.assertEqual(violations, [])
            finally:
                server.DB_PATH = original_database_path

    def test_calendar_is_shared_with_all_users_and_only_includes_approved_items(self):
        mho_submission = self.create_submission(self.mho, "MHO approved event")
        peso_submission = self.create_submission(self.peso, "PESO approved program")
        pending_submission = self.create_submission(self.mho, "MHO pending event")
        declined_submission = self.create_submission(self.peso, "PESO declined program")
        self.assertEqual(pending_submission["status"], "Pending")

        for submission in (mho_submission, peso_submission):
            status, _ = self.request(
                self.admin,
                f"/api/submissions/{submission['id']}/review",
                "POST",
                {"status": "Approved", "comment": "Approved."},
            )
            self.assertEqual(status, 200)

        status, _ = self.request(
            self.admin,
            f"/api/submissions/{declined_submission['id']}/review",
            "POST",
            {"status": "Declined", "comment": "Needs changes."},
        )
        self.assertEqual(status, 200)

        for client in (self.admin, self.mho, self.peso):
            status, result = self.request(client, "/api/calendar")
            self.assertEqual(status, 200)
            self.assertEqual(
                {item["name"] for item in result["submissions"]},
                {"MHO approved event", "PESO approved program"},
            )
            self.assertTrue(
                all(
                    set(item) == {"id", "department", "type", "name", "date"}
                    for item in result["submissions"]
                )
            )

        status, _ = self.request(self.client(), "/api/calendar")
        self.assertEqual(status, 401)

    def test_only_admin_can_approve_or_decline(self):
        submission = self.create_submission(self.mho)

        status, _ = self.request(
            self.peso,
            f"/api/submissions/{submission['id']}/review",
            "POST",
            {"status": "Approved", "comment": ""},
        )
        self.assertEqual(status, 403)

        status, result = self.request(
            self.admin,
            f"/api/submissions/{submission['id']}/review",
            "POST",
            {"status": "Approved", "comment": "Approved."},
        )
        self.assertEqual(status, 200)
        self.assertEqual(result["submission"]["status"], "Approved")

    def test_department_submission_notifies_configured_admin(self):
        server.set_admin_email("admin@example.com")
        payload = {
            "type": "Program",
            "name": "Community health outreach",
            "date": "2026-12-20",
        }
        with patch("server.send_new_submission_admin_email") as send_email:
            status, result = self.request(
                self.mho, "/api/submissions", "POST", payload
            )

        self.assertEqual(status, 201)
        self.assertNotIn("notification_warning", result)
        self.assertNotIn("admin@example.com", json.dumps(result))
        send_email.assert_called_once()
        recipient, submission, attachments = send_email.call_args.args
        self.assertEqual(recipient, "admin@example.com")
        self.assertEqual(submission["department"], "MHO")
        self.assertEqual(submission["name"], "Community health outreach")
        self.assertEqual(submission["type"], "Program")
        self.assertEqual(submission["event_date"], "2026-12-20")
        self.assertEqual(submission["owner_username"], "mho-user")
        self.assertEqual(attachments, [])

    def test_admin_submission_does_not_send_new_submission_alert(self):
        server.set_admin_email("admin@example.com")
        with patch("server.send_new_submission_admin_email") as send_email:
            status, _ = self.request(
                self.admin,
                "/api/submissions",
                "POST",
                {
                    "department": "MHO",
                    "type": "Program",
                    "name": "Admin-created program",
                    "date": "2026-12-20",
                },
            )
        self.assertEqual(status, 201)
        send_email.assert_not_called()

    def test_new_submission_admin_email_contains_submission_details(self):
        smtp_settings = ("smtp.example.com", 587, "", "", "noreply@example.com")
        submission = {
            "created_at": 0,
            "department": "MHO",
            "name": "Community health outreach",
            "type": "Program",
            "owner_username": "mho-user",
            "event_date": "2026-12-20",
            "status": "Pending",
        }
        attachments = [{"original_name": "outreach-plan.pdf"}]
        with patch(
            "server.smtp_mail_settings", return_value=smtp_settings
        ), patch("server.send_smtp_message") as send_message:
            server.send_new_submission_admin_email(
                "admin@example.com", submission, attachments
            )

        message = send_message.call_args.args[0]
        content = message.get_content()
        self.assertEqual(message["To"], "admin@example.com")
        self.assertEqual(
            message["Subject"], "New Program of Works submission from MHO"
        )
        for expected in (
            "Department: MHO",
            "Program title: Community health outreach",
            "Submission type: Program",
            "Submitted by: mho-user",
            "Submission date: 1970-01-01 00:00 UTC",
            "Planned program date: 2026-12-20",
            "Status: Pending",
            "outreach-plan.pdf",
        ):
            self.assertIn(expected, content)

    def test_new_submission_email_failure_is_reported_after_submission_is_saved(self):
        server.set_admin_email("admin@example.com")
        with patch(
            "server.send_new_submission_admin_email",
            side_effect=OSError("SMTP server unavailable"),
        ) as send_email:
            status, result = self.request(
                self.mho,
                "/api/submissions",
                "POST",
                {
                    "type": "Meeting",
                    "name": "Planning meeting",
                    "date": "2026-12-21",
                },
            )

        self.assertEqual(status, 201)
        self.assertEqual(result["submission"]["name"], "Planning meeting")
        self.assertIn("notification_warning", result)
        self.assertIn("could not be sent", result["notification_warning"])
        send_email.assert_called_once()

    def test_admin_review_emails_submitter_for_approval_and_decline(self):
        with server.database() as connection:
            connection.execute(
                "UPDATE users SET email = ? WHERE username = ?",
                ("mho@example.com", "mho-user"),
            )

        expected_email_calls = []
        with patch("server.send_submission_decision_email") as send_email:
            for decision, comment in (
                ("Approved", "Approved for the upcoming schedule."),
                ("Declined", "Please update the implementation plan."),
            ):
                name = f"Notification test {decision.lower()}"
                submission = self.create_submission(self.mho, name)
                status, result = self.request(
                    self.admin,
                    f"/api/submissions/{submission['id']}/review",
                    "POST",
                    {"status": decision, "comment": comment},
                )
                self.assertEqual(status, 200)
                self.assertEqual(result["submission"]["status"], decision)
                self.assertNotIn("notification_warning", result)
                with server.database() as connection:
                    row = connection.execute(
                        "SELECT updated_at FROM submissions WHERE id = ?",
                        (submission["id"],),
                    ).fetchone()
                expected_email_calls.append(
                    (
                        "mho@example.com",
                        name,
                        "MHO",
                        decision,
                        comment,
                        row["updated_at"],
                        False,
                    )
                )
                status, _ = self.request(
                    self.admin,
                    f"/api/submissions/{submission['id']}/review",
                    "POST",
                    {"status": decision, "comment": comment},
                )
                self.assertEqual(status, 409)
                self.assertEqual(send_email.call_count, len(expected_email_calls))

        self.assertEqual(
            [call.args for call in send_email.call_args_list], expected_email_calls
        )

    def test_admin_review_succeeds_and_reports_when_email_delivery_fails(self):
        with server.database() as connection:
            connection.execute(
                "UPDATE users SET email = ? WHERE username = ?",
                ("mho@example.com", "mho-user"),
            )
        submission = self.create_submission(self.mho, "Email delivery failure")
        with patch(
            "server.send_submission_decision_email",
            side_effect=OSError("SMTP server unavailable"),
        ) as send_email:
            status, result = self.request(
                self.admin,
                f"/api/submissions/{submission['id']}/review",
                "POST",
                {"status": "Approved", "comment": ""},
            )
        self.assertEqual(status, 200)
        self.assertEqual(result["submission"]["status"], "Approved")
        self.assertIn("notification_warning", result)
        self.assertIn("could not be sent", result["notification_warning"])
        status, _ = self.request(
            self.admin,
            f"/api/submissions/{submission['id']}/review",
            "POST",
            {"status": "Approved", "comment": ""},
        )
        self.assertEqual(status, 409)
        send_email.assert_called_once()

    def test_admin_review_reports_missing_submitter_email(self):
        with server.database() as connection:
            connection.execute(
                "UPDATE users SET email = ? WHERE username = ?",
                ("other-mho@example.com", "mho-other"),
            )
        submission = self.create_submission(self.mho, "Missing email")
        with patch("server.send_submission_decision_email") as send_email:
            status, result = self.request(
                self.admin,
                f"/api/submissions/{submission['id']}/review",
                "POST",
                {"status": "Declined", "comment": "Please revise."},
            )
        self.assertEqual(status, 200)
        self.assertEqual(result["submission"]["status"], "Declined")
        self.assertIn("no registered email", result["notification_warning"])
        send_email.assert_not_called()

    def test_admin_created_submission_notifies_target_department(self):
        with server.database() as connection:
            connection.execute(
                "UPDATE users SET email = ? WHERE username = ?",
                ("admin@example.com", "admin"),
            )
            connection.execute(
                "UPDATE users SET email = ? WHERE username = ?",
                ("mho@example.com", "mho-user"),
            )
        status, result = self.request(
            self.admin,
            "/api/submissions",
            "POST",
            {
                "department": "MHO",
                "type": "Program",
                "name": "Admin-created department program",
                "date": "2026-12-10",
            },
        )
        self.assertEqual(status, 201)
        submission = result["submission"]
        with patch("server.send_submission_decision_email") as send_email:
            status, _ = self.request(
                self.admin,
                f"/api/submissions/{submission['id']}/review",
                "POST",
                {"status": "Approved", "comment": ""},
            )
        self.assertEqual(status, 200)
        with server.database() as connection:
            row = connection.execute(
                "SELECT updated_at FROM submissions WHERE id = ?",
                (submission["id"],),
            ).fetchone()
        send_email.assert_called_once_with(
            "mho@example.com",
            "Admin-created department program",
            "MHO",
            "Approved",
            "",
            row["updated_at"],
            False,
        )

    def test_admin_return_sends_correction_notification(self):
        with server.database() as connection:
            connection.execute(
                "UPDATE users SET email = ? WHERE username = ?",
                ("mho@example.com", "mho-user"),
            )
        submission = self.create_submission(self.mho, "Returned submission")
        with patch("server.send_submission_decision_email") as send_email:
            self.request(
                self.admin,
                f"/api/submissions/{submission['id']}/review",
                "POST",
                {"status": "Approved", "comment": ""},
            )
            send_email.reset_mock()
            status, result = self.request(
                self.admin,
                f"/api/submissions/{submission['id']}/return",
                "POST",
                {"comment": "Please update the delivery schedule."},
            )
        self.assertEqual(status, 200)
        self.assertEqual(result["submission"]["status"], "Declined")
        with server.database() as connection:
            row = connection.execute(
                "SELECT updated_at FROM submissions WHERE id = ?",
                (submission["id"],),
            ).fetchone()
        send_email.assert_called_once_with(
            "mho@example.com",
            "Returned submission",
            "MHO",
            "Declined",
            "Please update the delivery schedule.",
            row["updated_at"],
            True,
        )

    def test_submission_decision_email_contains_status_and_feedback(self):
        smtp_settings = ("smtp.example.com", 587, "", "", "noreply@example.com")
        for decision, returned, subject, expected_text in (
            (
                "Approved",
                False,
                "Program of Works approved: Bridge repair",
                "has been approved by the administrator.",
            ),
            (
                "Declined",
                False,
                "Program of Works declined: Bridge repair",
                "has been declined by the administrator.",
            ),
            (
                "Declined",
                True,
                "Program of Works returned for correction: Bridge repair",
                "has been returned for correction by the administrator.",
            ),
        ):
            with self.subTest(decision=decision, returned=returned):
                with patch(
                    "server.smtp_mail_settings", return_value=smtp_settings
                ), patch("server.send_smtp_message") as send_message:
                    server.send_submission_decision_email(
                        "mho@example.com",
                        "Bridge repair",
                        "MHO",
                        decision,
                        "Please review the timeline.",
                        0,
                        returned,
                    )
                message = send_message.call_args.args[0]
                self.assertEqual(message["To"], "mho@example.com")
                self.assertEqual(message["Subject"], subject)
                self.assertIn(expected_text, message.get_content())
                self.assertIn(
                    "Decision date: 1970-01-01 00:00 UTC", message.get_content()
                )
                self.assertIn("Please review the timeline.", message.get_content())

    def test_department_account_confirmation_email_content(self):
        smtp_settings = ("smtp.example.com", 587, "", "", "noreply@example.com")
        with patch(
            "server.smtp_mail_settings", return_value=smtp_settings
        ), patch("server.send_smtp_message") as send_message:
            server.send_department_account_confirmation_email(
                "mho@example.com", "mho-user", "MHO"
            )

        message = send_message.call_args.args[0]
        self.assertEqual(message["To"], "mho@example.com")
        self.assertEqual(message["From"], "noreply@example.com")
        self.assertEqual(
            message["Subject"],
            "Your Program of Works department account is ready",
        )
        self.assertIn("successfully created", message.get_content())
        self.assertIn("Department: MHO", message.get_content())
        self.assertIn("Username: mho-user", message.get_content())
        self.assertNotIn("password123", message.get_content())

    def test_only_admin_can_list_departments_for_admin_creation(self):
        status, _ = self.request(self.mho, "/api/admin/departments")
        self.assertEqual(status, 403)

        status, result = self.request(self.admin, "/api/admin/departments")
        self.assertEqual(status, 200)
        self.assertEqual(result["departments"], sorted(server.DEPARTMENTS))

    def test_admin_can_create_pending_submission_for_department(self):
        status, result = self.request(
            self.admin,
            "/api/submissions",
            "POST",
            {
                "department": "MHO",
                "type": "Program",
                "name": "Admin-created event",
                "date": "2026-12-10",
            },
        )
        self.assertEqual(status, 201)
        self.assertEqual(result["submission"]["department"], "MHO")
        self.assertEqual(result["submission"]["username"], "admin")
        self.assertEqual(result["submission"]["status"], "Pending")

        status, mho_result = self.request(self.mho, "/api/submissions")
        self.assertEqual(status, 200)
        self.assertEqual(
            [item["name"] for item in mho_result["submissions"]],
            ["Admin-created event"],
        )
        status, peso_result = self.request(self.peso, "/api/submissions")
        self.assertEqual(status, 200)
        self.assertEqual(peso_result["submissions"], [])

    def test_department_cannot_choose_another_department_when_submitting(self):
        status, result = self.request(
            self.mho,
            "/api/submissions",
            "POST",
            {
                "department": "PESO",
                "type": "Program",
                "name": "MHO event",
                "date": "2026-12-10",
            },
        )
        self.assertEqual(status, 201)
        self.assertEqual(result["submission"]["department"], "MHO")

    def test_admin_can_return_approved_submission_for_department_correction(self):
        submission = self.create_submission(self.mho, "Approved event")
        self.request(
            self.admin,
            f"/api/submissions/{submission['id']}/review",
            "POST",
            {"status": "Approved", "comment": ""},
        )

        status, _ = self.request(
            self.mho,
            f"/api/submissions/{submission['id']}/return",
            "POST",
            {"comment": "Please update the event date."},
        )
        self.assertEqual(status, 403)

        status, result = self.request(
            self.admin,
            f"/api/submissions/{submission['id']}/return",
            "POST",
            {"comment": "Please update the event date."},
        )
        self.assertEqual(status, 200)
        self.assertEqual(result["submission"]["status"], "Declined")
        self.assertEqual(result["submission"]["comment"], "Please update the event date.")

        status, result = self.request(
            self.mho,
            f"/api/submissions/{submission['id']}/correction",
            "POST",
            {"type": "Program", "name": "Corrected event", "date": "2026-12-11"},
        )
        self.assertEqual(status, 200)
        self.assertEqual(result["submission"]["status"], "Pending")
        self.assertEqual(result["submission"]["name"], "Corrected event")

    def test_department_can_immediately_remove_declined_attachment(self):
        content = b"%PDF-1.7\nold plan"
        status, body, _ = self.multipart_request(
            self.mho,
            "/api/submissions",
            {
                "type": "Benchmarking",
                "name": "Attachment to remove",
                "date": "2026-12-10",
            },
            [("old-plan.pdf", content)],
        )
        self.assertEqual(status, 201)
        submission = json.loads(body)["submission"]
        attachment_id = submission["attachments"][0]["id"]
        self.request(
            self.admin,
            f"/api/submissions/{submission['id']}/review",
            "POST",
            {"status": "Declined", "comment": "Replace the file."},
        )

        status, result = self.request(
            self.mho,
            f"/api/attachments/{attachment_id}",
            "DELETE",
        )
        self.assertEqual(status, 200)
        self.assertEqual(result["removed_attachment_id"], attachment_id)

        status, listing = self.request(self.mho, "/api/submissions")
        self.assertEqual(status, 200)
        listed_submission = next(
            item for item in listing["submissions"] if item["id"] == submission["id"]
        )
        self.assertEqual(listed_submission["attachments"], [])

    def test_declined_submission_can_be_resubmitted_with_attachments(self):
        original_content = b"%PDF-1.7\nold plan"
        status, body, _ = self.multipart_request(
            self.mho,
            "/api/submissions",
            {
                "type": "Benchmarking",
                "name": "Needs an attachment",
                "date": "2026-12-10",
            },
            [("old-plan.pdf", original_content)],
        )
        self.assertEqual(status, 201)
        submission = json.loads(body)["submission"]
        original_attachment_id = submission["attachments"][0]["id"]
        self.request(
            self.admin,
            f"/api/submissions/{submission['id']}/review",
            "POST",
            {"status": "Declined", "comment": "Attach the revised plan."},
        )
        content = b"%PDF-1.7\nrevised plan"
        status, body, _ = self.multipart_request(
            self.mho,
            f"/api/submissions/{submission['id']}/correction",
            {
                "type": "Benchmarking",
                "name": "Corrected project plan",
                "date": "2026-12-11",
                "remove_attachment_ids": json.dumps([original_attachment_id]),
            },
            [("revised-plan.pdf", content)],
        )
        self.assertEqual(status, 200)
        corrected = json.loads(body)["submission"]
        self.assertEqual(corrected["status"], "Pending")
        self.assertEqual(corrected["attachments"][0]["name"], "revised-plan.pdf")
        self.assertEqual(corrected["attachments"][0]["size"], len(content))

        response = self.mho.open(
            urllib.request.Request(
                self.base_url + corrected["attachments"][0]["url"], method="GET"
            )
        )
        self.assertEqual(response.read(), content)

    def test_department_can_correct_admin_created_item_for_its_department(self):
        status, result = self.request(
            self.admin,
            "/api/submissions",
            "POST",
            {
                "department": "MHO",
                "type": "Benchmarking",
                "name": "Admin-created program",
                "date": "2026-12-10",
            },
        )
        submission = result["submission"]
        self.request(
            self.admin,
            f"/api/submissions/{submission['id']}/review",
            "POST",
            {"status": "Declined", "comment": "Please correct the name."},
        )

        status, result = self.request(
            self.mho_other,
            f"/api/submissions/{submission['id']}/correction",
            "POST",
            {"type": "Benchmarking", "name": "Corrected program", "date": "2026-12-11"},
        )
        self.assertEqual(status, 200)
        self.assertEqual(result["submission"]["status"], "Pending")
        self.assertEqual(result["submission"]["department"], "MHO")

        status, _ = self.request(
            self.peso,
            f"/api/submissions/{submission['id']}/correction",
            "POST",
            {"type": "Benchmarking", "name": "Wrong department", "date": "2026-12-11"},
        )
        self.assertEqual(status, 404)

    def test_department_accounts_only_see_their_department(self):
        self.create_submission(self.mho, "MHO event")
        self.create_submission(self.peso, "PESO event")

        status, mho_result = self.request(self.mho, "/api/submissions")
        self.assertEqual(status, 200)
        self.assertEqual([item["name"] for item in mho_result["submissions"]], ["MHO event"])

        status, admin_result = self.request(self.admin, "/api/submissions")
        self.assertEqual(status, 200)
        self.assertEqual(
            {item["department"] for item in admin_result["submissions"]},
            {"MHO", "PESO"},
        )

    def test_department_can_upload_and_download_authorized_attachments(self):
        content = b"\x89PNG\r\n\x1a\nimage data"
        status, body, _ = self.multipart_request(
            self.mho,
            "/api/submissions",
            {
                "type": "Benchmarking",
                "name": "Community project",
                "date": "2026-12-10",
            },
            [(f"project-page-{index}.png", content) for index in range(6)],
        )
        self.assertEqual(status, 201)
        submission = json.loads(body)["submission"]
        self.assertEqual(len(submission["attachments"]), 6)
        attachment = submission["attachments"][0]
        self.assertEqual(attachment["name"], "project-page-0.png")
        self.assertEqual(attachment["size"], len(content))

        status, listing = self.request(self.admin, "/api/submissions")
        self.assertEqual(status, 200)
        self.assertEqual(listing["submissions"][0]["attachments"][0]["id"], attachment["id"])

        def download_request():
            return urllib.request.Request(
                self.base_url + attachment["url"], method="GET"
            )

        with self.assertRaises(urllib.error.HTTPError) as error:
            self.peso.open(download_request())
        self.assertEqual(error.exception.code, 404)

        response = self.mho_other.open(download_request())
        self.assertEqual(response.read(), content)
        self.assertIn("inline;", response.headers["Content-Disposition"])

        response = self.admin.open(download_request())
        self.assertEqual(response.read(), content)

        forced_download_request = urllib.request.Request(
            self.base_url + attachment["url"] + "?download=1",
            method="GET",
        )
        response = self.admin.open(forced_download_request)
        self.assertEqual(response.read(), content)
        self.assertIn("attachment;", response.headers["Content-Disposition"])

    def test_all_listed_departments_can_submit_attachments(self):
        departments = [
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
        ]
        self.assertEqual(server.DEPARTMENTS, set(departments))
        clients = {"MHO": self.mho, "PESO": self.peso}
        content = b"%PDF-1.7\nattachment"

        for index, department in enumerate(departments):
            client = clients.get(department)
            if client is None:
                username = f"dept-upload-{index}"
                server.create_user(
                    username, department, "department-pass-123", "department"
                )
                client = self.client()
                self.login(client, username, "department-pass-123")

            status, body, _ = self.multipart_request(
                client,
                "/api/submissions",
                {
                    "type": "Benchmarking",
                    "name": f"{department} attachment upload",
                    "date": "2026-12-10",
                },
                [(f"{department}.pdf", content)],
            )
            self.assertEqual(status, 201, department)
            submission = json.loads(body)["submission"]
            self.assertEqual(submission["department"], department)
            self.assertEqual(submission["attachments"][0]["name"], f"{department}.pdf")

    def test_upload_has_no_per_file_or_total_size_cap(self):
        file_size = 26 * 1024 * 1024
        status, body, _ = self.stream_multipart_request(
            self.mho,
            "/api/submissions",
            {
                "type": "Benchmarking",
                "name": "Large project",
                "date": "2026-12-10",
            },
            [
                ("large-a.pdf", file_size, b"%PDF-1.7\n"),
                ("large-b.pdf", file_size, b"%PDF-1.7\n"),
            ],
        )
        self.assertEqual(status, 201)
        attachments = json.loads(body)["submission"]["attachments"]
        self.assertEqual([item["size"] for item in attachments], [file_size, file_size])

    def test_upload_rejects_mismatched_and_disallowed_file_types(self):
        for filename, content in (
            ("notes.txt", b"not allowed"),
            ("fake.pdf", b"not a PDF"),
        ):
            status, body, _ = self.multipart_request(
                self.mho,
                "/api/submissions",
                {
                    "type": "Program",
                    "name": "Invalid upload",
                    "date": "2026-12-10",
                },
                [(filename, content)],
            )
            self.assertEqual(status, 415)
            self.assertIn("file", json.loads(body)["error"].lower())

        large_file = server.validate_uploaded_file(
            "large.pdf", b"%PDF-", 100 * 1024 * 1024
        )
        self.assertEqual(large_file["name"], "large.pdf")

    def test_only_owner_can_correct_own_declined_submission(self):
        submission = self.create_submission(self.mho, "Needs correction")
        self.request(
            self.admin,
            f"/api/submissions/{submission['id']}/review",
            "POST",
            {"status": "Declined", "comment": "Please fix the name."},
        )

        status, _ = self.request(
            self.mho_other,
            f"/api/submissions/{submission['id']}/correction",
            "POST",
            {"type": "Program", "name": "Changed by another user", "date": "2026-12-11"},
        )
        self.assertEqual(status, 404)

        status, result = self.request(
            self.mho,
            f"/api/submissions/{submission['id']}/correction",
            "POST",
            {"type": "Benchmarking", "name": "Corrected event", "date": "2026-12-11"},
        )
        self.assertEqual(status, 200)
        self.assertEqual(result["submission"]["status"], "Pending")
        self.assertEqual(result["submission"]["name"], "Corrected event")
        self.assertEqual(result["submission"]["comment"], "Please fix the name.")

    def test_department_signup_cannot_claim_admin_username(self):
        status, result = self.request(
            self.mho,
            "/api/signup",
            "POST",
            {"username": "admin", "department": "MHO", "password": "password123"},
        )
        self.assertEqual(status, 400)
        self.assertIn("reserved", result["error"])

    def test_department_signup_requires_and_saves_email(self):
        client = self.client()
        base_payload = {
            "username": "new-department-user",
            "department": "MHO",
            "password": "password123",
        }
        def verify_account_was_saved(email, username, department):
            with server.database() as connection:
                row = connection.execute(
                    "SELECT email, department FROM users WHERE username = ?",
                    (username,),
                ).fetchone()
            self.assertIsNotNone(row)
            self.assertEqual(row["email"], email)
            self.assertEqual(row["department"], department)

        with patch("server.send_department_account_confirmation_email") as send_email:
            send_email.side_effect = verify_account_was_saved
            status, result = self.request(
                client, "/api/signup", "POST", base_payload
            )
            self.assertEqual(status, 400)
            self.assertIn("email", result["error"].lower())
            send_email.assert_not_called()

            invalid_payload = {**base_payload, "email": "not-an-email"}
            status, result = self.request(
                client, "/api/signup", "POST", invalid_payload
            )
            self.assertEqual(status, 400)
            self.assertIn("email", result["error"].lower())
            send_email.assert_not_called()

            valid_payload = {**base_payload, "email": "mho@example.com"}
            status, result = self.request(
                client, "/api/signup", "POST", valid_payload
            )
        self.assertEqual(status, 201)
        self.assertTrue(result["notification_sent"])
        self.assertIn("confirmation email has been sent", result["message"])
        send_email.assert_called_once_with(
            "mho@example.com", "new-department-user", "MHO"
        )
        with server.database() as connection:
            row = connection.execute(
                "SELECT email FROM users WHERE username = ?",
                ("new-department-user",),
            ).fetchone()
        self.assertEqual(row["email"], "mho@example.com")

    def test_department_signup_reports_confirmation_email_failure(self):
        client = self.client()
        payload = {
            "username": "email-failure-user",
            "department": "PESO",
            "password": "password123",
            "email": "failure@example.com",
        }
        with patch(
            "server.send_department_account_confirmation_email",
            side_effect=OSError("SMTP server unavailable"),
        ) as send_email:
            status, result = self.request(client, "/api/signup", "POST", payload)

        self.assertEqual(status, 201)
        self.assertFalse(result["notification_sent"])
        self.assertIn("could not be sent", result["notification_warning"])
        with server.database() as connection:
            row = connection.execute(
                "SELECT email FROM users WHERE username = ?",
                ("email-failure-user",),
            ).fetchone()
        self.assertIsNotNone(row)
        self.assertEqual(row["email"], "failure@example.com")
        send_email.assert_called_once_with(
            "failure@example.com", "email-failure-user", "PESO"
        )

    def test_password_reset_changes_the_valid_login(self):
        server.reset_user_password("mho-user", "new-mho-password")

        status, _ = self.request(
            self.mho,
            "/api/login",
            "POST",
            {"username": "mho-user", "password": "mho-pass-123"},
        )
        self.assertEqual(status, 401)

        status, _ = self.request(self.mho, "/api/session")
        self.assertEqual(status, 401)

        new_client = self.client()
        status, _ = self.request(
            new_client,
            "/api/login",
            "POST",
            {"username": "mho-user", "password": "new-mho-password"},
        )
        self.assertEqual(status, 200)

    def test_secure_session_cookie_can_be_enabled_behind_tls_terminator(self):
        client = self.client()
        request = urllib.request.Request(
            self.base_url + "/api/login",
            data=json.dumps(
                {"username": "admin", "password": "admin-pass-123"}
            ).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with patch.dict("os.environ", {"EVENT_APP_SECURE_COOKIES": "true"}):
            response = client.open(request)
        self.assertEqual(response.code, 200)
        self.assertIn("; Secure", response.headers["Set-Cookie"])

    def test_configured_admin_email_updates_existing_admin_without_changing_credentials(self):
        with server.database() as connection:
            original = connection.execute(
                "SELECT username, password_hash FROM users WHERE role = 'admin'"
            ).fetchone()
        with patch.dict(
            server.os.environ, {"EVENT_APP_ADMIN_EMAIL": "admin@example.com"}
        ):
            self.assertEqual(server.ensure_admin_account(), original["username"])
        with server.database() as connection:
            updated = connection.execute(
                "SELECT email, password_hash FROM users WHERE role = 'admin'"
            ).fetchone()
        self.assertEqual(updated["email"], "admin@example.com")
        self.assertEqual(updated["password_hash"], original["password_hash"])

    def test_only_admin_can_save_admin_recovery_email(self):
        status, _ = self.request(
            self.mho,
            "/api/admin/email",
            "POST",
            {"email": "recovery@example.com"},
        )
        self.assertEqual(status, 403)

        status, result = self.request(
            self.admin,
            "/api/admin/email",
            "POST",
            {"email": "recovery@example.com"},
        )
        self.assertEqual(status, 200)
        self.assertIn("saved", result["message"])

        status, session = self.request(self.admin, "/api/session")
        self.assertEqual(status, 200)
        self.assertEqual(session["user"]["email"], "recovery@example.com")

    def test_admin_email_reset_link_is_one_time_and_revokes_sessions(self):
        server.set_admin_email("admin@example.com")
        with (
            patch("server.password_reset_mail_settings", return_value=("smtp", 587, "", "", "from@example.com", "http://localhost")),
            patch("server.send_password_reset_email") as send_email,
        ):
            status, response = self.request(
                self.admin,
                "/api/password-reset/request",
                "POST",
                {"email": "not-admin@example.com"},
            )
            self.assertEqual(status, 200)
            generic_message = response["message"]
            self.assertEqual(send_email.call_count, 0)

            status, response = self.request(
                self.admin,
                "/api/password-reset/request",
                "POST",
                {"email": "ADMIN@example.com"},
            )
            self.assertEqual(status, 200)
            send_email.assert_called_once()
            self.assertEqual(response["message"], generic_message)

        token = send_email.call_args.args[1]
        self.assertEqual(send_email.call_args.args[0], "admin@example.com")
        self.assertEqual(send_email.call_args.args[2], "admin")
        with patch("server.send_password_changed_confirmation_email") as confirmation:
            status, response = self.request(
                self.admin,
                "/api/password-reset/confirm",
                "POST",
                {"token": token, "password": "new-admin-password"},
            )
        confirmation.assert_called_once_with("admin@example.com", "admin")
        self.assertEqual(status, 200)
        self.assertIn("sign in", response["message"])

        status, _ = self.request(self.admin, "/api/session")
        self.assertEqual(status, 401)

        new_client = self.client()
        status, _ = self.request(
            new_client,
            "/api/login",
            "POST",
            {"username": "admin", "password": "new-admin-password"},
        )
        self.assertEqual(status, 200)

        status, result = self.request(
            new_client,
            "/api/password-reset/confirm",
            "POST",
            {"token": token, "password": "another-new-password"},
        )
        self.assertEqual(status, 400)
        self.assertIn("invalid or expired", result["error"])

    def test_department_password_reset_changes_password_and_sends_confirmation(self):
        with server.database() as connection:
            connection.execute(
                "UPDATE users SET email = ? WHERE username = ?",
                ("mho@example.com", "mho-user"),
            )
        with (
            patch("server.password_reset_mail_settings", return_value=("smtp", 587, "", "", "from@example.com", "http://localhost")),
            patch("server.send_password_reset_email") as send_reset_email,
        ):
            status, result = self.request(
                self.client(),
                "/api/password-reset/request",
                "POST",
                {"email": "MHO@example.com"},
            )
        self.assertEqual(status, 200)
        self.assertIn("associated with an account", result["message"])
        send_reset_email.assert_called_once()
        email, token, username = send_reset_email.call_args.args
        self.assertEqual((email, username), ("mho@example.com", "mho-user"))
        self.assertGreaterEqual(len(token), 32)
        with server.database() as connection:
            stored_token = connection.execute(
                "SELECT token_hash, expires_at FROM password_reset_tokens "
                "WHERE username = ?",
                (username,),
            ).fetchone()
        self.assertNotEqual(stored_token["token_hash"], token)
        self.assertGreater(stored_token["expires_at"], int(server.time.time()))

        with patch("server.send_password_changed_confirmation_email") as confirmation:
            status, result = self.request(
                self.client(),
                "/api/password-reset/confirm",
                "POST",
                {"token": token, "password": "new-mho-password"},
            )
        self.assertEqual(status, 200)
        self.assertIn("sign in", result["message"])
        confirmation.assert_called_once_with("mho@example.com", "mho-user")
        self.assertEqual(self.request(self.mho, "/api/session")[0], 401)

        new_client = self.client()
        status, _ = self.request(
            new_client,
            "/api/login",
            "POST",
            {"username": "mho-user", "password": "new-mho-password"},
        )
        self.assertEqual(status, 200)
        status, _ = self.request(
            self.client(),
            "/api/login",
            "POST",
            {"username": "mho-user", "password": "mho-pass-123"},
        )
        self.assertEqual(status, 401)

    def test_password_reset_reports_expired_link(self):
        server.set_admin_email("admin@example.com")
        with (
            patch("server.password_reset_mail_settings", return_value=("smtp", 587, "", "", "from@example.com", "http://localhost")),
            patch("server.send_password_reset_email") as send_email,
        ):
            status, _ = self.request(
                self.client(),
                "/api/password-reset/request",
                "POST",
                {"email": "admin@example.com"},
            )
        self.assertEqual(status, 200)
        token = send_email.call_args.args[1]
        token_hash = server.hashlib.sha256(token.encode("ascii")).hexdigest()
        with server.database() as connection:
            connection.execute(
                "UPDATE password_reset_tokens SET expires_at = 0 WHERE token_hash = ?",
                (token_hash,),
            )
        status, result = self.request(
            self.client(),
            "/api/password-reset/confirm",
            "POST",
            {"token": token, "password": "new-admin-password"},
        )
        self.assertEqual(status, 400)
        self.assertIn("invalid or expired", result["error"])

    def test_password_change_confirmation_email_excludes_password(self):
        smtp_settings = ("smtp.example.com", 587, "", "", "noreply@example.com")
        with patch(
            "server.smtp_mail_settings", return_value=smtp_settings
        ), patch("server.send_smtp_message") as send_message:
            server.send_password_changed_confirmation_email(
                "mho@example.com", "mho-user"
            )

        message = send_message.call_args.args[0]
        self.assertEqual(message["To"], "mho@example.com")
        self.assertIn("mho-user", message.get_content())
        self.assertIn("changed successfully", message.get_content())
        self.assertNotIn("mho-pass-123", message.get_content())

    def test_password_reset_email_contains_secure_link_without_password(self):
        smtp_settings = (
            "smtp.example.com",
            587,
            "",
            "",
            "noreply@example.com",
            "https://programs.example.com",
        )
        with patch(
            "server.password_reset_mail_settings", return_value=smtp_settings
        ), patch("server.send_smtp_message") as send_message:
            reset_link = server.send_password_reset_email(
                "mho@example.com", "one-time/token", "mho-user"
            )

        message = send_message.call_args.args[0]
        self.assertEqual(message["To"], "mho@example.com")
        self.assertEqual(
            message["Subject"], "Reset your Program of Works password"
        )
        self.assertIn("mho-user", message.get_content())
        self.assertIn(reset_link, message.get_content())
        self.assertIn("#reset=one-time%2Ftoken", reset_link)
        self.assertNotIn("mho-pass-123", message.get_content())

    def test_password_reset_email_failure_removes_token_and_allows_retry(self):
        with server.database() as connection:
            connection.execute(
                "UPDATE users SET email = ? WHERE username = ?",
                ("mho@example.com", "mho-user"),
            )
        with (
            patch("server.password_reset_mail_settings", return_value=("smtp", 587, "", "", "from@example.com", "http://localhost")),
            patch(
                "server.send_password_reset_email",
                side_effect=server.smtplib.SMTPException("SMTP unavailable"),
            ),
        ):
            status, result = self.request(
                self.client(),
                "/api/password-reset/request",
                "POST",
                {"email": "mho@example.com"},
            )
        self.assertEqual(status, 503)
        self.assertIn("could not send", result["error"].lower())
        with server.database() as connection:
            self.assertIsNone(
                connection.execute(
                    "SELECT 1 FROM password_reset_tokens WHERE username = ?",
                    ("mho-user",),
                ).fetchone()
            )
            self.assertIsNone(
                connection.execute(
                    "SELECT 1 FROM password_reset_throttle WHERE username = ?",
                    ("mho-user",),
                ).fetchone()
            )

    def test_password_change_email_failure_does_not_undo_password_reset(self):
        with server.database() as connection:
            connection.execute(
                "UPDATE users SET email = ? WHERE username = ?",
                ("mho@example.com", "mho-user"),
            )
        with (
            patch("server.password_reset_mail_settings", return_value=("smtp", 587, "", "", "from@example.com", "http://localhost")),
            patch("server.send_password_reset_email") as send_reset_email,
        ):
            self.request(
                self.client(),
                "/api/password-reset/request",
                "POST",
                {"email": "mho@example.com"},
            )
        token = send_reset_email.call_args.args[1]
        with patch(
            "server.send_password_changed_confirmation_email",
            side_effect=OSError("SMTP unavailable"),
        ):
            status, result = self.request(
                self.client(),
                "/api/password-reset/confirm",
                "POST",
                {"token": token, "password": "new-mho-password"},
            )
        self.assertEqual(status, 200)
        self.assertIn("password reset", result["message"].lower())
        self.assertIn("confirmation email could not be sent", result["notification_warning"])
        status, _ = self.request(
            self.client(),
            "/api/login",
            "POST",
            {"username": "mho-user", "password": "new-mho-password"},
        )
        self.assertEqual(status, 200)

    def test_reset_admin_credentials_updates_login(self):
        server.reset_admin_credentials("administrator", "new-admin-password")

        status, _ = self.request(
            self.admin,
            "/api/login",
            "POST",
            {"username": "admin", "password": "new-admin-password"},
        )
        self.assertEqual(status, 401)

        new_client = self.client()
        status, result = self.request(
            new_client,
            "/api/login",
            "POST",
            {"username": "administrator", "password": "new-admin-password"},
        )
        self.assertEqual(status, 200)
        self.assertEqual(result["user"]["username"], "administrator")

    def test_startup_creates_admin_from_environment_without_overwriting_it(self):
        original_database_path = server.DB_PATH
        with tempfile.TemporaryDirectory() as temp_directory:
            server.DB_PATH = Path(temp_directory) / "permanent-admin.sqlite3"
            try:
                server.initialize_database()
                with patch.dict(
                    server.os.environ,
                    {
                        "EVENT_APP_ADMIN_USERNAME": "admin",
                        "EVENT_APP_ADMIN_PASSWORD": "secure-test-admin-password",
                        "EVENT_APP_ADMIN_EMAIL": "",
                    },
                ):
                    self.assertEqual(server.ensure_admin_account(), "admin")
                with server.database() as connection:
                    original = connection.execute(
                        "SELECT username, role, salt, password_hash FROM users "
                        "WHERE role = 'admin'"
                    ).fetchone()
                with patch.dict(
                    server.os.environ,
                    {
                        "EVENT_APP_ADMIN_USERNAME": "admin",
                        "EVENT_APP_ADMIN_PASSWORD": "different-test-password",
                        "EVENT_APP_ADMIN_EMAIL": "",
                    },
                ):
                    self.assertEqual(server.ensure_admin_account(), "admin")
                with server.database() as connection:
                    row = connection.execute(
                        "SELECT username, role, salt, password_hash FROM users "
                        "WHERE role = 'admin'"
                    ).fetchone()
                self.assertEqual(row["username"], "admin")
                self.assertEqual(row["role"], original["role"])
                self.assertEqual(row["salt"], original["salt"])
                self.assertEqual(row["password_hash"], original["password_hash"])
                client = self.client()
                status, _ = self.request(
                    client,
                    "/api/login",
                    "POST",
                    {"username": "admin", "password": "secure-test-admin-password"},
                )
                self.assertEqual(status, 200)
                status, submissions = self.request(client, "/api/submissions")
                self.assertEqual(status, 200)
                self.assertEqual(submissions["submissions"], [])
            finally:
                server.DB_PATH = original_database_path

    def test_sqlite_backup_preserves_admin_and_submission_records(self):
        original_database_path = server.DB_PATH
        with tempfile.TemporaryDirectory() as temp_directory:
            temp_path = Path(temp_directory)
            server.DB_PATH = temp_path / "source.sqlite3"
            try:
                server.initialize_database()
                server.create_user(
                    "admin", None, "secure-admin-password", "admin"
                )
                server.create_user(
                    "mho-user", "MHO", "secure-department-password", "department"
                )
                with server.database() as connection:
                    connection.execute(
                        """
                        INSERT INTO submissions
                            (owner_username, department, type, name, event_date, status,
                             created_at, updated_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            "mho-user",
                            "MHO",
                            "Program",
                            "Persistent outreach",
                            "2026-12-20",
                            "Pending",
                            100,
                            100,
                        ),
                    )

                backup_directory = temp_path / "backups"
                with patch.dict(
                    server.os.environ,
                    {"EVENT_APP_BACKUP_DIR": str(backup_directory)},
                ):
                    backup_path = server.backup_database()

                self.assertTrue(backup_path.is_file())
                connection = sqlite3.connect(backup_path)
                try:
                    connection.row_factory = sqlite3.Row
                    self.assertEqual(
                        connection.execute("PRAGMA integrity_check").fetchone()[0],
                        "ok",
                    )
                    admin = connection.execute(
                        "SELECT username, role, salt, password_hash FROM users "
                        "WHERE username = 'admin'"
                    ).fetchone()
                    submission = connection.execute(
                        "SELECT name, status FROM submissions"
                    ).fetchone()
                finally:
                    connection.close()
                self.assertEqual(admin["role"], "admin")
                self.assertEqual(len(admin["salt"]), 16)
                self.assertNotEqual(admin["password_hash"], b"secure-admin-password")
                self.assertEqual(submission["name"], "Persistent outreach")
                self.assertEqual(submission["status"], "Pending")
                with self.assertRaises(FileExistsError):
                    server.backup_database(backup_path)

                cli_backup_path = backup_directory / "cli-backup.sqlite3"
                with patch.object(
                    server.sys,
                    "argv",
                    [
                        "server.py",
                        "backup-db",
                        "--db",
                        str(server.DB_PATH),
                        "--backup-path",
                        str(cli_backup_path),
                    ],
                ):
                    server.main()
                self.assertTrue(cli_backup_path.is_file())
            finally:
                server.DB_PATH = original_database_path

    def test_password_reset_reports_missing_smtp_configuration(self):
        server.set_admin_email("admin@example.com")
        with patch.dict(
            server.os.environ,
            {
                "EVENT_APP_SMTP_HOST": "",
                "EVENT_APP_SMTP_FROM": "",
                "EVENT_APP_SMTP_USERNAME": "",
                "EVENT_APP_SMTP_PASSWORD": "",
            },
        ):
            status, result = self.request(
                self.admin,
                "/api/password-reset/request",
                "POST",
                {"email": "admin@example.com"},
            )
        self.assertEqual(status, 503)
        self.assertIn("not configured", result["error"])


if __name__ == "__main__":
    unittest.main()
