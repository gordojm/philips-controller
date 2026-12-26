"""HTTPS requests to a Hue Bridge (CLIP API v2)."""
from __future__ import annotations

import hashlib
import http.client
import json
import ssl
import threading
import time
from collections.abc import Callable
from typing import Any

from philips_controller.credentials import BridgeAccess
from philips_controller.systems.base import LightSystemError

PORT = 443
TIMEOUT = 4.0
UNREACHABLE_TEXT = "communication issues"  # how the bridge reports a bulb without power

Resource = dict[str, Any]


class BridgeUnreachable(LightSystemError):
    pass


class BridgeNotAuthorized(LightSystemError):
    pass


class RateLimit:
    """Allows short bursts, up to `per_second` commands on average."""

    def __init__(self, per_second: float, burst: int, clock: Callable[[], float] = time.monotonic):
        self._per_second = per_second
        self._burst = burst
        self._clock = clock
        self._available = float(burst)
        self._updated = clock()

    def try_take(self) -> bool:
        now = self._clock()
        self._available += (now - self._updated) * self._per_second
        self._available = min(float(self._burst), self._available)
        self._updated = now
        if self._available < 1:
            return False
        self._available -= 1
        return True

    def take(self) -> None:
        while not self.try_take():
            time.sleep(0.02)


def connect(address: str, port: int = PORT) -> http.client.HTTPSConnection:
    """Open a connection without trusting the bridge yet.

    Its certificate comes from Philips' own authority and does not name the address, so the
    standard validation cannot work. Callers compare the certificate themselves instead.
    """
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    connection = http.client.HTTPSConnection(address, port, timeout=TIMEOUT, context=context)
    try:
        connection.connect()
    except OSError as error:
        connection.close()
        raise BridgeUnreachable(f"The Hue Bridge at {address} does not answer.") from error
    return connection


def certificate(connection: http.client.HTTPSConnection) -> bytes:
    return connection.sock.getpeercert(binary_form=True)


def fingerprint(connection: http.client.HTTPSConnection) -> str:
    return hashlib.sha256(certificate(connection)).hexdigest()


class HueClient:
    def __init__(self, address: str, access: BridgeAccess, port: int = PORT):
        self._address = address
        self._access = access
        self._port = port
        self._connection: http.client.HTTPSConnection | None = None
        self._lock = threading.Lock()
        # Limits recommended in the Hue documentation.
        self.light_limit = RateLimit(per_second=10, burst=10)
        self.group_limit = RateLimit(per_second=1, burst=1)

    def get(self, path: str = "") -> list[Resource]:
        """Resources of one type ("light", "scene/<id>"...), or all of them."""
        status, reply = self._request("GET", path)
        if status != 200:
            raise LightSystemError(f"The Hue Bridge answered with an error ({status}).")
        return reply.get("data", [])

    def put(self, path: str, body: dict[str, Any]) -> str | None:
        """Change a resource. Returns what went wrong, if anything."""
        status, reply = self._request("PUT", path, body)
        errors = [error.get("description", "") for error in reply.get("errors", [])]
        if errors:
            return "; ".join(errors)
        return None if status in (200, 207) else f"the bridge answered with an error ({status})"

    def close(self) -> None:
        if self._connection:
            self._connection.close()
            self._connection = None

    def _request(
        self, method: str, path: str, body: dict[str, Any] | None = None
    ) -> tuple[int, dict[str, Any]]:
        url = "/clip/v2/resource" + (f"/{path}" if path else "")
        content = json.dumps(body) if body is not None else None
        with self._lock:
            for attempt in (1, 2):
                reused = self._connection is not None
                try:
                    return self._send(method, url, content)
                except (OSError, http.client.HTTPException) as error:
                    self.close()
                    if not reused or attempt == 2:  # an idle connection may have been dropped
                        raise BridgeUnreachable(
                            f"The Hue Bridge at {self._address} does not answer."
                        ) from error
        raise AssertionError("unreachable")

    def _send(self, method: str, url: str, content: str | None) -> tuple[int, dict[str, Any]]:
        if self._connection is None:
            connection = connect(self._address, self._port)
            if fingerprint(connection) != self._access.fingerprint:
                connection.close()
                raise BridgeNotAuthorized(
                    "The Hue Bridge identifies itself differently than when you connected it. "
                    'Connect it again in "Sync lights..." if you replaced or reset it.'
                )
            self._connection = connection
        headers = {"hue-application-key": self._access.key, "Content-Type": "application/json"}
        self._connection.request(method, url, body=content, headers=headers)
        response = self._connection.getresponse()
        data = response.read()
        if response.status in (401, 403):
            raise BridgeNotAuthorized(
                'The Hue Bridge no longer accepts this app. Connect it again in "Sync lights...".'
            )
        try:
            reply = json.loads(data)
        except ValueError:
            reply = {}
        return response.status, reply if isinstance(reply, dict) else {}
