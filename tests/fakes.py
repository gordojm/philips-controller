"""Fake bulbs that speak the WiZ protocol on localhost."""
from __future__ import annotations

import json
import socket
import threading
import time

from tests.fake_bridge import FakeBridge, FakeCredentials
from philips_controller.config import Config, Group, Light, Room
from philips_controller.network import Network
from philips_controller.systems.wiz.protocol import Transport


class FakeBulb:
    def __init__(self, ip: str, port: int, mac: str, pilot: dict | None = None, **system):
        self.ip, self.mac = ip, mac
        self.pilot = {"mac": mac, "state": True, "temp": 3000, "dimming": 60, **(pilot or {})}
        self.system = {"mac": mac, **system}
        self.user = {"fadeIn": 20, "fadeOut": 20}
        self.received: list[tuple[str, dict]] = []
        self.drop = 0  # packets to ignore before answering
        self.noise = False  # send an unrelated reply first
        self._socket = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self._socket.bind((ip, port))
        self.port = self._socket.getsockname()[1]
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()

    @property
    def sent_params(self) -> list[dict]:
        return [params for method, params in self.received if method == "setPilot"]

    def close(self) -> None:
        self._socket.close()
        self._thread.join(1)

    def _serve(self) -> None:
        while True:
            try:
                data, sender = self._socket.recvfrom(4096)
            except ConnectionResetError:
                continue
            except OSError:
                return
            message = json.loads(data)
            if self.drop:
                self.drop -= 1
                continue
            method, params = message["method"], message["params"]
            self.received.append((method, params))
            if self.noise:
                self._reply(sender, {"method": "other", "result": {"wrong": True}})
                self._socket.sendto(b"not json", sender)
            if method == "setPilot":
                self._set(params)
                self._reply(sender, {"method": method, "result": {"success": True}})
            else:
                result = {
                    "getPilot": self.pilot,
                    "getSystemConfig": self.system,
                    "getUserConfig": self.user,
                }.get(method, {})
                self._reply(sender, {"method": method, "result": result})

    def _set(self, params: dict) -> None:
        if "sceneId" in params or "temp" in params:
            for key in ("sceneId", "temp", "schdPsetId"):
                self.pilot.pop(key, None)
        self.pilot.update(params)

    def _reply(self, sender, message: dict) -> None:
        try:
            self._socket.sendto(json.dumps(message).encode(), sender)
        except OSError:
            pass


class FakeTransport(Transport):
    """Real sockets, but lookups only see the given bulbs."""

    def __init__(self, bulbs: list[FakeBulb], **options):
        super().__init__(port=bulbs[0].port if bulbs else 9, **{"timeout": 0.15, **options})
        self.bulbs = bulbs
        self.lookups = 0

    def discover(self, seconds=2.0, wanted=None):
        self.lookups += 1
        return {bulb.ip: bulb.system for bulb in self.bulbs}

    scan = discover


def wiz_network(bulbs: list[FakeBulb], **options) -> Network:
    """A home without a Hue Bridge. Never looks for a real one, or at real saved keys."""
    return Network(FakeTransport(bulbs, **options), FakeCredentials(), lambda: [])


def mixed_network(bulbs: list[FakeBulb], bridge: FakeBridge) -> Network:
    return Network(
        FakeTransport(bulbs), FakeCredentials(), lambda: [bridge.as_bridge()], bridge.port
    )


def start_bulbs(test, count: int, **options) -> list[FakeBulb]:
    bulbs: list[FakeBulb] = []
    for number in range(count):
        port = bulbs[0].port if bulbs else 0
        bulb = FakeBulb(f"127.0.0.{number + 2}", port, f"aa000000000{number}", **options)
        test.addCleanup(bulb.close)
        bulbs.append(bulb)
    return bulbs


def make_config(count: int = 3) -> Config:
    """One room with a group of two lights; the rest are single lights."""
    return Config(
        rooms=[Room("r1", "Studio", "user")],
        groups=[Group("g1", "Shelves", "user")],
        lights=[
            Light(
                f"aa000000000{n}", "wiz", f"Lamp {n}", "r1", address=f"127.0.0.{n + 2}",
                group_id="g1" if n < 2 else None, name_from="user", min_temp=2200, max_temp=6500,
            )
            for n in range(count)
        ],
    )


def wait_until(condition, seconds: float = 5.0) -> bool:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if condition():
            return True
        time.sleep(0.01)
    return False
