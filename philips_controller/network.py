"""Entry point to the light systems: the one place that knows which ones exist."""
from __future__ import annotations

from philips_controller.config import Config, ConfigStore
from philips_controller.systems.base import Findings, LightSystem
from philips_controller.systems.wiz import system as wiz
from philips_controller.systems.wiz.protocol import Transport


class Network:
    def __init__(self, transport: Transport | None = None):
        self._transport = transport or Transport()

    def systems(self, config: Config, store: ConfigStore | None = None) -> dict[str, LightSystem]:
        """The systems by name, ready to control the lights in this config."""
        return {wiz.NAME: wiz.WizSystem(config, self._transport, store)}

    def look_up(self, config: Config) -> Findings:
        """Find every light that can be controlled."""
        return wiz.look_up(self._transport)
