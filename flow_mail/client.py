"""HTTP boundary for the outgoing mail executor. No implicit POST retries."""
import hashlib
import json
import re
import uuid
import weakref
from contextlib import contextmanager
from urllib.parse import urlsplit

import requests
from django.conf import settings

from .attachments import MAX_FILE_BYTES, validate_file


class MailError(Exception):
    def __init__(self, code, status=0):
        self.code = code
        self.status = status
        super().__init__(code)


def _uuid(value):
    try:
        return str(uuid.UUID(str(value)))
    except (ValueError, TypeError):
        raise MailError("invalid_id", 422) from None


def _require(data, *fields):
    if not isinstance(data, dict) or any(f not in data for f in fields):
        raise MailError("invalid_response", 502)
    return data


class MailClient:
    def __init__(self, url=None, token=None):
        self.url = (settings.FLOW_MAIL_API_URL if url is None else url).rstrip("/")
        self._token = settings.FLOW_MAIL_API_TOKEN if token is None else token
        self._scopes = (
            {} if token is not None else getattr(settings, "FLOW_MAIL_SCOPE_TOKENS", {})
        )
        try:
            parts = urlsplit(self.url)
            valid = (
                parts.scheme == "https"
                and parts.hostname
                and parts.username is None
                and parts.password is None
                and not parts.query
                and not parts.fragment
                and "\\" not in self.url
                and parts.port != 0
                and parts.path.endswith("/internal/mail/v1")
            )
        except ValueError:
            valid = False
        if not valid or not (self._token or any(self._scopes.values())):
            raise MailError("mail_not_configured", 503)
        keys = [v for v in self._scopes.values() if v]
        if len(keys) != len(set(keys)) or self._token in keys:
            raise MailError("mail_not_configured", 503)
        # A client lives inside one editor, dispatch or reconciliation pass.
        # Reuse TCP/TLS for that one executor, never a cross-user session.
        self._http = requests.Session()
        self._http.trust_env = False
        self.close = weakref.finalize(self, self._http.close)

    @contextmanager
    def _channel(self):
        try:
            yield self._http
        finally:
            # Bearer authorization is supplied for each call. No cookie-based
            # identity may propagate from one API method to another.
            self._http.cookies.clear()

    def _call(self, method, path, *, binary=False, **kwargs):
        scope = {
            "/resolve": "resolve",
            "/uploads": "upload",
            "/drafts": "prepare",
        }.get(path, "read" if method == "GET" else path.rsplit("/", 1)[-1])
        token = self._scopes.get(scope) or self._token
        if (
            not token
            or any(c.isspace() for c in token)
            or token
            in (
                getattr(settings, "FLOW_SERVICE_TOKEN", ""),
                getattr(settings, "FLOW_MAIL_CHECK_TOKEN", ""),
            )
        ):
            raise MailError("mail_not_configured", 503)
        limit = MAX_FILE_BYTES if binary else 8 * 1024 * 1024
        try:
            with self._channel() as session:
                with session.request(
                    method,
                    self.url + path,
                    **kwargs,
                    headers={"Authorization": "Bearer " + token},
                    timeout=(4, 55 if scope in ("prepare", "confirm") else 35),
                    allow_redirects=False,
                    verify=True,
                    stream=True,
                ) as response:
                    status = response.status_code
                    if 300 <= status < 400:
                        raise MailError("redirect_refused", 502)
                    body = bytearray()
                    for piece in response.iter_content(chunk_size=65536):
                        if len(body) + len(piece) > limit:
                            raise MailError("response_too_large", 502)
                        body.extend(piece)
                    if binary and status == 200:
                        return bytes(body)
                    try:
                        data = json.loads(body)
                    except (ValueError, UnicodeError):
                        data = None
                    if not 200 <= status < 300:
                        code = data.get("code") if isinstance(data, dict) else None
                        if not isinstance(code, str) or not re.fullmatch(
                            r"[a-zA-Z0-9_]{1,64}", code
                        ):
                            code = "mail_api_error"
                        raise MailError(code, status)
                    if binary or not isinstance(data, dict):
                        raise MailError("invalid_response", 502)
                    return data
        except requests.RequestException:
            # After a lost confirm the application must reconcile the SAME IDs.
            raise MailError("mail_unavailable", 503) from None

    def resolve(self, payload):
        data = _require(
            self._call("POST", "/resolve", json=payload),
            "routing_state",
            "route_revision",
            "to",
            "cc",
            "contacts",
        )
        if data["routing_state"] not in ("ready", "no_rule", "blocked"):
            raise MailError("invalid_response", 502)
        return data

    def upload(self, group_id, actor_id, filename, data):
        try:
            media_type = validate_file(filename, data)
        except ValueError as exc:
            raise MailError(str(exc), 422) from None
        result = _require(
            self._call(
                "POST",
                "/uploads",
                data={"group_id": _uuid(group_id), "actor_id": actor_id},
                files={"file": (filename, data, media_type)},
            ),
            "upload_id",
            "sha256",
            "size_bytes",
            "filename",
            "media_type",
        )
        _uuid(result["upload_id"])
        if (
            result["sha256"] != hashlib.sha256(data).hexdigest()
            or result["size_bytes"] != len(data)
            or result["filename"] != filename
        ):
            raise MailError("file_mismatch", 409)
        return result

    def draft(self, payload):
        data = _require(
            self._call("POST", "/drafts", json=payload),
            "group_id",
            "revision",
            "preview_token",
            "expires_at",
            "operations",
            "totals",
            "sender",
            "reply_to",
        )
        if data["group_id"] != _uuid(payload["group_id"]):
            raise MailError("draft_mismatch", 409)
        return data

    def get_draft(self, group_id):
        return self._call("GET", f"/drafts/{_uuid(group_id)}")

    def confirm(self, group_id, payload):
        data = _require(
            self._call("POST", f"/drafts/{_uuid(group_id)}/confirm", json=payload),
            "group_id",
            "state",
        )
        if data["group_id"] != _uuid(group_id):
            raise MailError("draft_mismatch", 409)
        return data

    def operation(self, operation_id):
        data = _require(
            self._call("GET", f"/operations/{_uuid(operation_id)}"),
            "operation_id",
            "state",
            "change_seq",
        )
        if data["operation_id"] != _uuid(operation_id):
            raise MailError("operation_mismatch", 409)
        return data

    def cancel_draft(self, group_id, payload):
        return self._call("POST", f"/drafts/{_uuid(group_id)}/cancel", json=payload)

    def cancel_operation(self, operation_id, payload):
        return self._call(
            "POST", f"/operations/{_uuid(operation_id)}/cancel", json=payload
        )

    def file(self, file_id, operation_id):
        return self._call(
            "GET",
            f"/files/{_uuid(file_id)}",
            binary=True,
            params={"operation_id": _uuid(operation_id)},
        )
