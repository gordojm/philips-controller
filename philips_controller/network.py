"""Entry point to the light systems: the one place that knows which ones exist."""
from __future__ import annotations

import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor

from philips_controller.config import Bridge, Config, ConfigStore
from philips_controller.credentials import Credentials, WindowsCredentials
from philips_controller.systems.base import Findings, LightSystem
from philips_controller.systems.hue import discovery, pairing
from philips_controller.systems.hue import system as hue
from philips_controller.systems.hue.client import PORT
from philips_controller.systems.wiz import system as wiz
from philips_controller.systems.wiz.protocol import Transport


class Network:
    def __init__(
        self,
        transport: Transport | None = None,
        credentials: Credentials | None = None,
        discover_bridges: Callable[[], list[Bridge]] = discovery.discover,
        hue_port: int = PORT,
    ):
        self._transport = Transport() if transport is None else transport
        self._credentials = WindowsCredentials() if credentials is None else credentials
        self._discover_bridges = discover_bridges
        self._hue_port = hue_port

    def systems(self, config: Config, store: ConfigStore | None = None) -> dict[str, LightSystem]:
        """The systems by name, ready to control the lights in this config."""
        return {
            "wiz": wiz.WizSystem(config, self._transport, store),
            "hue": hue.HueSystem(
                config, self._credentials, store, self._hue_port, self._discover_bridges
            ),
        }

    def look_up(self, config: Config) -> Findings:
        """Find every light that can be controlled, and bridges waiting for authorization."""
        with ThreadPoolExecutor(max_workers=2) as pool:
            lookups = [
                pool.submit(wiz.look_up, self._transport),
                pool.submit(
                    hue.look_up, config, self._credentials, self._hue_port, self._discover_bridges
                ),
            ]
            findings = Findings()
            for lookup in lookups:
                findings.add(lookup.result())
        return findings

    # -- bridges ------------------------------------------------------------------

    def find_bridges(self) -> list[Bridge]:
        return self._discover_bridges()

    def identify_bridge(self, address: str) -> Bridge | None:
        """The Hue Bridge at an address typed by the user."""
        return discovery.identify(address, self._hue_port)

    def authorize(self, bridge: Bridge, cancelled: threading.Event) -> bool:
        """Wait for the bridge's button and keep the access it gives."""
        access = pairing.authorize(bridge, cancelled, port=self._hue_port)
        if access is None:
            return False
        self._credentials.set(bridge.id, access)
        return True

    def forget_bridge(self, bridge_id: str) -> None:
        self._credentials.delete(bridge_id)
