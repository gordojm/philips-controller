"""UDP transport for the local WiZ API (JSON messages on port 38899)."""
from __future__ import annotations

import json
import select
import socket
import time
from collections.abc import Collection, Iterable, Mapping
from typing import Any

PORT = 38899
BROADCAST_ADDRESS = "255.255.255.255"
MAX_DATAGRAM = 4096

Params = dict[str, Any]
Reply = dict[str, Any]


def encode(method: str, params: Params | None = None) -> bytes:
    return json.dumps({"method": method, "params": params or {}}).encode()


def decode(data: bytes) -> Reply | None:
    try:
        message = json.loads(data)
    except ValueError:
        return None
    return message if isinstance(message, dict) else None


def local_addresses() -> list[str]:
    """IPv4 address of every active adapter, so lookups are not tied to the default one."""
    try:
        addresses = socket.gethostbyname_ex(socket.gethostname())[2]
    except OSError:
        addresses = []
    usable = [ip for ip in addresses if not ip.startswith(("127.", "169.254."))]
    return usable or ["0.0.0.0"]


class Transport:
    """Talks to many bulbs at once through a single socket."""

    def __init__(self, port: int = PORT, attempts: int = 4, timeout: float = 0.35):
        self.port = port
        self.attempts = attempts
        self.timeout = timeout

    def request_many(self, requests: Mapping[str, tuple[str, Params]]) -> dict[str, Reply]:
        """Send one request per IP and return the replies that arrived.

        UDP loses packets, so bulbs that have not answered are asked again.
        """
        replies: dict[str, Reply] = {}
        with _open_socket() as sock:
            for _ in range(self.attempts):
                pending = {ip: r for ip, r in requests.items() if ip not in replies}
                if not pending:
                    break
                for ip, (method, params) in pending.items():
                    self._send(sock, ip, encode(method, params))
                deadline = time.monotonic() + self.timeout
                while len(replies) < len(requests):
                    received = _receive([sock], deadline)
                    if received is None:
                        break
                    ip, reply = received
                    if ip in requests and _answers(reply, requests[ip][0]):
                        replies.setdefault(ip, reply)
        return replies

    def request(self, ip: str, method: str, params: Params | None = None) -> Reply | None:
        return self.request_many({ip: (method, params or {})}).get(ip)

    def discover(
        self, seconds: float = 2.0, wanted: Collection[str] | None = None
    ) -> dict[str, Params]:
        """Broadcast on every adapter. Returns the system config of each bulb, by IP.

        With `wanted` (MAC addresses) it returns as soon as all of them answered.
        """
        message = encode("getSystemConfig")
        sockets = _open_sockets(local_addresses())
        try:
            def broadcast() -> None:
                for sock in sockets:
                    self._send(sock, BROADCAST_ADDRESS, message)

            return self._collect(sockets, broadcast, seconds, wanted)
        finally:
            _close(sockets)

    def scan(self, seconds: float = 3.0) -> dict[str, Params]:
        """Ask every address of each adapter's /24 directly, for networks that block broadcast."""
        message = encode("getSystemConfig")
        addresses = [ip for ip in local_addresses() if ip != "0.0.0.0"]
        sockets = _open_sockets(addresses)
        try:
            def ask_everyone() -> None:
                for own_ip, sock in zip(addresses, sockets):
                    prefix = own_ip.rsplit(".", 1)[0]
                    for host in range(1, 255):
                        self._send(sock, f"{prefix}.{host}", message)
                        if host % 16 == 0:
                            time.sleep(0.02)  # avoid dropping packets while ARP resolves

            return self._collect(sockets, ask_everyone, seconds)
        finally:
            _close(sockets)

    def send_many(self, sock: socket.socket, requests: Mapping[str, tuple[str, Params]]) -> None:
        """Send without waiting for replies. For animations, where a lost frame is harmless."""
        for ip, (method, params) in requests.items():
            self._send(sock, ip, encode(method, params))

    def _send(self, sock: socket.socket, ip: str, message: bytes) -> None:
        try:
            sock.sendto(message, (ip, self.port))
        except OSError:
            pass  # unreachable right now: same outcome as a lost packet

    def _collect(self, sockets, send, seconds, wanted=None) -> dict[str, Params]:
        found: dict[str, Params] = {}
        missing = {mac.lower() for mac in wanted} if wanted else None
        rounds = 3
        end = time.monotonic() + seconds
        for number in range(1, rounds + 1):
            send()
            deadline = end if number == rounds else time.monotonic() + seconds / rounds
            while (received := _receive(sockets, deadline)) is not None:
                ip, reply = received
                result = reply.get("result")
                if not _answers(reply, "getSystemConfig") or not isinstance(result, dict):
                    continue
                if "mac" not in result:
                    continue
                found[ip] = result
                if missing is not None:
                    missing.discard(result["mac"].lower())
                    if not missing:
                        return found
        return found


def open_sender() -> socket.socket:
    """Socket for `send_many`. The caller closes it."""
    return _open_socket()


def _answers(reply: Reply, method: str) -> bool:
    # Parse errors come back without a method name.
    return reply.get("method", method) == method


def _open_socket(bind_ip: str = "0.0.0.0") -> socket.socket:
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    try:
        sock.bind((bind_ip, 0))
    except OSError:
        sock.close()
        raise
    return sock


def _open_sockets(addresses: Iterable[str]) -> list[socket.socket]:
    sockets = []
    for ip in addresses:
        try:
            sockets.append(_open_socket(ip))
        except OSError:
            continue  # adapter went away
    return sockets


def _close(sockets: Iterable[socket.socket]) -> None:
    for sock in sockets:
        sock.close()


def _receive(sockets: list[socket.socket], deadline: float) -> tuple[str, Reply] | None:
    """Next valid message as (ip, reply), or None once the deadline passes."""
    while (remaining := deadline - time.monotonic()) > 0:
        if not sockets:
            time.sleep(remaining)
            return None
        readable, _, _ = select.select(sockets, [], [], remaining)
        for sock in readable:
            try:
                data, address = sock.recvfrom(MAX_DATAGRAM)
            except OSError:
                continue  # Windows reports "port unreachable" from an earlier send here
            reply = decode(data)
            if reply is not None:
                return address[0], reply
    return None
