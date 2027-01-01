"""Operator-configured Relay delivery gateway. Register one Webhook for page and notify.

POST endpoint with Idempotency-Key equal to delivery_id. The receiver must durably
deduplicate that key and expose GET endpoint/{delivery_id} for read-only reconciliation.
Only an echo of the four public fields plus delivered=true confirms delivery. A queued
acknowledgment does not confirm delivery. Never redirect or retry a POST.
"""

import json
import re
from dataclasses import dataclass, field
from http.client import HTTPSConnection
from urllib.parse import urlsplit

from . import monitor
from .identity import digest

LIMIT = 4096


class DeliveryError(Exception):
    """Only static messages may cross the worker boundary."""


def _unique(items):
    data = dict(items)
    if len(data) != len(items):
        raise DeliveryError("Ambiguous delivery receipt")
    return data


@dataclass(frozen=True)
class Webhook:
    project_id: str
    endpoint: str = field(repr=False)
    bearer: str = field(repr=False)
    timeout: float = 5
    connection: object = field(default=HTTPSConnection, repr=False)
    project = staticmethod(monitor.project)

    def __post_init__(self):
        if not (
            re.fullmatch(r"project_[a-f0-9]{32}", self.project_id)
            and re.fullmatch(r"[A-Za-z0-9._~+/-]{1,2048}={0,2}", self.bearer)
            and type(self.timeout) in (float, int)
            and 0 < self.timeout <= 10
            and re.fullmatch(
                r"https://[a-zA-Z0-9.-]+(?::[0-9]{1,5})?(?:/[a-zA-Z0-9_-][a-zA-Z0-9._-]*)+",
                self.endpoint,
            )
        ):
            raise ValueError("Invalid delivery configuration")
        try:
            url = urlsplit(self.endpoint)
            if not url.hostname or url.port == 0:
                raise ValueError
        except ValueError:
            raise ValueError("Invalid delivery endpoint") from None

    def apply(self, op, guard):
        return self._request(op, "POST", guard)

    def lookup(self, op):
        return self._request(op, "GET", None)

    def _request(self, op, method, guard):
        action = op.get("kind")
        intent = op.get("intent", {})
        iid, severity = intent.get("incident_id"), intent.get("severity")
        if not (
            op.get("project_id") == self.project_id
            and action in ("page", "notify")
            and severity in ("P0", "P1")
            and isinstance(iid, str)
            and re.fullmatch(r"inc_[a-f0-9]{32}", iid)
            and op.get("request_key") == f"{iid}:{action}"
        ):
            raise DeliveryError("Invalid notification scope")
        binding = dict(operation_id=op["id"], digest=op["digest"], generation=op["generation"])
        key = digest(["relay.delivery.v1", self.project_id, iid, action])
        public = dict(delivery_id=key, incident_id=iid, action=action, severity=severity)
        url = urlsplit(self.endpoint)
        headers = {"Authorization": "Bearer " + self.bearer, "Accept": "application/json"}
        path, body = url.path, None
        if method == "POST":
            body = json.dumps(public, separators=(",", ":")).encode()
            headers.update({"Content-Type": "application/json", "Idempotency-Key": key})
            current = guard()
            if current is not None and any(
                current[k] != op[k] for k in ("id", "project_id", "digest", "generation")
            ):
                raise DeliveryError("Notification operation changed")
        else:
            path += "/" + key
        try:
            # HTTPSConnection verifies the server certificate, ignores ambient proxy
            # settings and never follows redirects. Use a fresh connection per call.
            conn = self.connection(url.hostname, url.port or 443, timeout=self.timeout)
            try:
                conn.request(method, path, body=body, headers=headers)
                response = conn.getresponse()
                if method == "GET" and response.status in (202, 404):
                    return None
                if response.status not in ((200, 201) if method == "POST" else (200,)):
                    raise DeliveryError
                raw = response.read(LIMIT + 1)
                if len(raw) > LIMIT:
                    raise DeliveryError
                receipt = json.loads(raw, object_pairs_hook=_unique)
                if receipt.get("delivered") is not True or any(
                    receipt.get(k) != v for k, v in public.items()
                ):
                    raise DeliveryError
            finally:
                conn.close()
        except Exception:
            # Provider exceptions and response bodies can include credentials or signal data.
            raise DeliveryError("Delivery unconfirmed") from None
        return dict(binding, incident_id=iid, delivered=True, external_id=key)
