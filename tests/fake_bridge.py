"""A fake Hue Bridge: HTTPS on localhost, with a certificate made on the spot."""
from __future__ import annotations

import json
import ssl
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import trustme

from philips_controller.config import Bridge
from philips_controller.credentials import BridgeAccess

BRIDGE_ID = "001788fffe000001"
KEY = "made-up-key"
WHITES = {"mirek_minimum": 153, "mirek_maximum": 454}


class FakeCredentials(dict):
    def set(self, bridge_id: str, access: BridgeAccess) -> None:
        self[bridge_id] = access

    def delete(self, bridge_id: str) -> None:
        self.pop(bridge_id, None)


class FakeBridge:
    """Two rooms: "Studio" with lights h0 to h2 and "Hall" with h3, plus a scene in Studio."""

    def __init__(self, test, bridge_id: str = BRIDGE_ID):
        self.id = bridge_id
        self.button_pressed = False
        self.requests: list[tuple[str, str, dict | None]] = []
        self.keys_seen: set[str] = set()
        self.resources: dict[str, dict] = {}
        for number in range(4):
            self._add_light(f"h{number}", f"Hue lamp {number}")
        self._add_place("room", "r-studio", "Studio", ["d-h0", "d-h1", "d-h2"], "device")
        self._add_place("room", "r-hall", "Hall", ["d-h3"], "device")
        self.add_scene("s-arctic", "Arctic", "r-studio", ["h0", "h1", "h2"], 153)

        server = self._server = ThreadingHTTPServer(("127.0.0.1", 0), self._handler())
        server.daemon_threads = True
        self.port = server.server_address[1]
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        issued = trustme.CA().issue_cert(bridge_id, common_name=bridge_id)
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "certificate.pem"
            issued.private_key_and_cert_chain_pem.write_to_path(path)
            context.load_cert_chain(path)
        server.socket = context.wrap_socket(server.socket, server_side=True)
        threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True).start()
        test.addCleanup(self.close)

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()

    def as_bridge(self) -> Bridge:
        return Bridge(self.id, "Hue Bridge", "127.0.0.1")

    # -- contents -----------------------------------------------------------------

    def _add(self, kind: str, resource_id: str, **fields) -> None:
        self.resources[resource_id] = {"type": kind, "id": resource_id, **fields}

    def _add_light(self, light_id: str, name: str) -> None:
        owner = {"rid": f"d-{light_id}", "rtype": "device"}
        self._add(
            "light", light_id, owner=owner, metadata={"name": name}, on={"on": True},
            dimming={"brightness": 50.0, "min_dim_level": 0.2},
            color_temperature={"mirek": 366, "mirek_valid": True, "mirek_schema": WHITES},
        )
        self._add("device", f"d-{light_id}", metadata={"name": name})
        self._add("zigbee_connectivity", f"z-{light_id}", owner=owner, status="connected")

    def _add_place(self, kind, place_id, name, children, child_type) -> None:
        self._add(
            kind, place_id, metadata={"name": name},
            children=[{"rid": child, "rtype": child_type} for child in children],
            services=[{"rid": f"g-{place_id}", "rtype": "grouped_light"}],
        )

    def add_zone(self, zone_id: str, name: str, lights: list[str]) -> None:
        self._add_place("zone", zone_id, name, lights, "light")

    def add_scene(self, scene_id, name, place_id, lights, mirek) -> None:
        action = {
            "on": {"on": True}, "dimming": {"brightness": 80.0},
            "color_temperature": {"mirek": mirek},
        }
        self._add(
            "scene", scene_id, metadata={"name": name}, group={"rid": place_id, "rtype": "room"},
            actions=[{"target": {"rid": light}, "action": action} for light in lights],
        )

    def cut_power(self, light_id: str) -> None:
        self.resources[f"z-{light_id}"]["status"] = "connectivity_issue"

    def state(self, light_id: str) -> tuple[bool, float, int | None]:
        light = self.resources[light_id]
        return (
            light["on"]["on"], light["dimming"]["brightness"],
            light["color_temperature"]["mirek"],
        )

    @property
    def commands(self) -> list[tuple[str, dict]]:
        return [(path, body) for method, path, body in self.requests if method == "PUT"]

    # -- requests -----------------------------------------------------------------

    def _change(self, light_id: str, body: dict) -> None:
        for name, value in body.items():
            if name != "dynamics":
                self.resources[light_id][name] = {**self.resources[light_id].get(name, {}), **value}

    def _answer(self, method: str, path: str, key: str | None, body: dict | None):
        if path == "/api/0/config":
            return 200, {"bridgeid": self.id.upper(), "name": "Hue Bridge", "modelid": "BSB002"}
        if path == "/api":
            if not self.button_pressed:
                return 200, [{"error": {"type": 101, "description": "link button not pressed"}}]
            return 200, [{"success": {"username": KEY}}]
        if key != KEY:
            return 403, {}
        path = path.removeprefix("/clip/v2/resource").strip("/")
        self.requests.append((method, path, body))
        kind, _, resource_id = path.partition("/")
        if method == "GET":
            found = [
                r for r in self.resources.values()
                if kind in ("", r["type"]) and resource_id in ("", r["id"])
            ]
            return 200, {"data": found, "errors": []}
        if kind == "scene":
            for action in self.resources[resource_id]["actions"]:
                self._change(action["target"]["rid"], action["action"])
            return 200, {"data": [], "errors": []}
        if kind == "grouped_light":
            room = self.resources[resource_id.removeprefix("g-")]
            for child in room["children"]:
                self._change(child["rid"].removeprefix("d-"), body)
            return 200, {"data": [], "errors": []}
        if self.resources[f"z-{resource_id}"]["status"] != "connected":
            text = f"device (light) {resource_id} has communication issues, command may be lost"
            return 207, {"data": [], "errors": [{"description": text}]}
        self._change(resource_id, body)
        return 200, {"data": [], "errors": []}

    def _handler(bridge):
        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def _handle(self):
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length)) if length else None
                key = self.headers.get("hue-application-key")
                if key:
                    bridge.keys_seen.add(key)
                status, reply = bridge._answer(self.command, self.path, key, body)
                content = json.dumps(reply).encode()
                self.send_response(status)
                self.send_header("Content-Length", str(len(content)))
                self.end_headers()
                self.wfile.write(content)

            do_GET = do_PUT = do_POST = _handle

            def log_message(self, *_args):
                pass

        return Handler
