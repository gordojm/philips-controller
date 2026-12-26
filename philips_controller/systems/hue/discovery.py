"""Finds Hue Bridges on the local network, without Philips' cloud lookup."""
from __future__ import annotations

import http.client
import json
import socket
import struct
import time
from concurrent.futures import ThreadPoolExecutor

from philips_controller.config import Bridge
from philips_controller.systems.base import LightSystemError
from philips_controller.systems.hue.client import PORT, connect
from philips_controller.systems.wiz.protocol import local_addresses

MDNS = ("224.0.0.251", 5353)
OLD_MODELS = {"BSB001"}  # the round bridge, which lacks the current API

# "Who offers _hue._tcp.local?", asking for the answer to come straight back to this socket.
QUESTION = (
    struct.pack(">6H", 0, 0, 1, 0, 0, 0)
    + b"\x04_hue\x04_tcp\x05local\x00"
    + struct.pack(">2H", 12, 0x8001)
)


def discover(seconds: float = 2.0) -> list[Bridge]:
    addresses = _ask_who_is_there(seconds)
    if not addresses:
        return []
    with ThreadPoolExecutor(max_workers=8) as pool:
        bridges = pool.map(identify, addresses)
    return list({bridge.id: bridge for bridge in bridges if bridge}.values())


def identify(address: str, port: int = PORT) -> Bridge | None:
    """The bridge at this address, from the information it gives to anyone, or None."""
    try:
        connection = connect(address, port)
    except (LightSystemError, UnicodeError):
        return None
    try:
        connection.request("GET", "/api/0/config")
        info = json.loads(connection.getresponse().read())
        if info["modelid"] in OLD_MODELS:
            return None
        return Bridge(id=info["bridgeid"].lower(), name=info["name"], address=address)
    except (OSError, http.client.HTTPException, ValueError, KeyError, TypeError, AttributeError):
        return None
    finally:
        connection.close()


def _ask_who_is_there(seconds: float) -> set[str]:
    found: set[str] = set()
    sockets = []
    for own_address in local_addresses():
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.bind((own_address, 0))
        except OSError:
            sock.close()
            continue
        sock.settimeout(0.1)
        sockets.append(sock)
    try:
        rounds = 3
        for _ in range(rounds):
            for sock in sockets:
                try:
                    sock.sendto(QUESTION, MDNS)
                except OSError:
                    continue
            end = time.monotonic() + seconds / rounds
            while time.monotonic() < end and sockets:
                for sock in sockets:
                    try:
                        found.add(sock.recvfrom(4096)[1][0])
                    except OSError:
                        continue
    finally:
        for sock in sockets:
            sock.close()
    return found
