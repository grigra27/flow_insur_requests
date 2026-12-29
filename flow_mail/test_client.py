import hashlib
import json
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4

import requests

from .client import MailClient, MailError


class MailClientTests(TestCase):
    def setUp(self):
        self.base = "https://executor.invalid/internal/mail/v1"
        self.api = MailClient(self.base, "test-synthetic")
        self.group = str(uuid4())
        self.op = str(uuid4())
        self.request = self.enterContext(
            patch("requests.Session.request", autospec=True)
        )

    def respond(self, data, status=200):
        response = requests.Response()
        response.status_code = status
        response._content = (
            data if isinstance(data, bytes) else json.dumps(data).encode()
        )
        response._content_consumed = True
        self.request.return_value = response

    def test_https_only(self):
        for prefix in [
            "http://x",
            "https://name@x",
            "https://x?port=",
            "https://x#",
            "ftp://x",
        ]:
            with self.subTest(prefix=prefix), self.assertRaises(MailError):
                MailClient(prefix + "/internal/mail/v1", "test")
        with self.assertRaises(MailError):
            MailClient(self.base, "")
        self.respond({}, 302)
        with self.assertRaises(MailError) as caught:
            self.api.get_draft(self.group)
        self.assertEqual(caught.exception.code, "redirect_refused")
        args, options = self.request.call_args
        self.assertFalse(args[0].trust_env)
        self.assertEqual(args[1:], ("GET", self.base + "/drafts/" + self.group))
        self.assertFalse(options["allow_redirects"])
        self.assertTrue(options["verify"])
        self.assertTrue(options["timeout"])
        self.assertNotIn("test-synthetic", args[2])

    def test_scoped_and_disjoint_credentials(self):
        from django.test import override_settings

        with override_settings(
            FLOW_MAIL_API_TOKEN="",
            FLOW_MAIL_SCOPE_TOKENS={"read": "read-only"},
            FLOW_SERVICE_TOKEN="policy-token",
            FLOW_MAIL_CHECK_TOKEN="callback",
        ):
            self.respond({})
            client = MailClient(self.base)
            client.get_draft(self.group)
            self.assertEqual(
                self.request.call_args.kwargs["headers"]["Authorization"],
                "Bearer read-only",
            )
            with self.assertRaises(MailError):
                client.confirm(self.group, {})
            for denied in ("policy-token", "callback"):
                with self.assertRaises(MailError):
                    MailClient(self.base, denied).get_draft(self.group)
            self.request.assert_called_once()

    def test_batch_reuses_transport_without_sharing_identity(self):
        self.respond({})
        response = self.request.return_value
        def simulate(session, *args, **kwargs):
            self.assertFalse(session.cookies)
            self.assertNotIn("Authorization", session.headers)
            session.cookies.set("marker", "synthetic")
            return response
        self.request.side_effect = simulate
        self.api.get_draft(self.group)
        self.api.get_draft(self.group)
        other = MailClient(self.base, "second-token")
        other.get_draft(self.group)
        first, repeated, second = [c.args[0] for c in self.request.call_args_list]
        self.assertIs(first, repeated)
        self.assertIsNot(first, second)
        self.assertFalse(second.cookies)
        self.assertEqual(first.get_adapter(self.base).max_retries.total, 0)

    def test_two_scopes_cannot_share_a_secret(self):
        from django.test import override_settings
        with override_settings(
            FLOW_MAIL_API_TOKEN="",
            FLOW_MAIL_SCOPE_TOKENS={"read": "synthetic", "confirm": "synthetic"},
        ):
            with self.assertRaises(MailError):
                MailClient(self.base)
        self.request.assert_not_called()

    def test_timeout_never_issues_second_post(self):
        self.request.side_effect = requests.Timeout("do not log")
        with self.assertRaises(MailError) as caught:
            self.api.confirm(self.group, {"actor_id": 4})
        self.assertEqual(caught.exception.status, 503)
        self.assertNotIn("do not log", str(caught.exception))
        self.request.assert_called_once()

    def test_unknown_route_is_not_manual_permission(self):
        for obj in [
            {},
            {
                "routing_state": "new",
                "route_revision": "1",
                "to": [],
                "cc": [],
                "contacts": [],
            },
        ]:
            self.respond(obj)
            with self.assertRaises(MailError):
                self.api.resolve({})

    def test_errors_do_not_echo_server_messages(self):
        for payload in [b"secret <html>", {"code": "user@test.invalid"}]:
            self.respond(payload, 409)
            with self.assertRaises(MailError) as caught:
                self.api.operation(self.op)
            self.assertEqual(
                (caught.exception.status, caught.exception.code),
                (409, "mail_api_error"),
            )

    def test_response_id_must_match(self):
        self.respond(
            {"operation_id": str(uuid4()), "state": "accepted", "change_seq": 1}
        )
        with self.assertRaises(MailError):
            self.api.operation(self.op)
        with self.assertRaises(MailError):
            self.api.operation("../anything")
        self.request.assert_called_once()

    def test_verify_receipt_and_private_download(self):
        content = b"%PDF-synthetic"
        receipt = {
            "upload_id": str(uuid4()),
            "filename": "file.pdf",
            "size_bytes": len(content),
            "sha256": hashlib.sha256(content).hexdigest(),
            "media_type": "application/pdf",
        }
        self.respond(receipt)
        self.assertEqual(self.api.upload(self.group, 3, "file.pdf", content), receipt)
        self.respond(dict(receipt, sha256="changed"))
        with self.assertRaises(MailError):
            self.api.upload(self.group, 3, "file.pdf", content)
        self.respond(content)
        self.assertEqual(self.api.file(receipt["upload_id"], self.op), content)
        self.assertEqual(
            self.request.call_args.kwargs["params"], {"operation_id": self.op}
        )

    def test_executor_is_bound_per_operation(self):
        second = MailClient("https://other.invalid/internal/mail/v1", "other")
        self.respond({"operation_id": self.op, "state": "draft", "change_seq": 0})
        second.operation(self.op)
        self.api.operation(self.op)
        urls = [entry.args[2] for entry in self.request.call_args_list]
        self.assertEqual(
            [u.split("/")[2] for u in urls], ["other.invalid", "executor.invalid"]
        )
