"""Gets an access key from a bridge, which it only gives after someone presses its button."""
from __future__ import annotations

import http.client
import json
import threading
import time

from philips_controller.config import Bridge
from philips_controller.credentials import BridgeAccess
from philips_controller.systems.base import LightSystemError
from philips_controller.systems.hue.client import (
    PORT, BridgeNotAuthorized, BridgeUnreachable, certificate, connect, fingerprint,
)

APP_ID = "philips_controller#windows"  # how the bridge lists this app
BUTTON_NOT_PRESSED = 101
SECONDS = 60
INTERVAL = 1.0


def authorize(
    bridge: Bridge,
    cancelled: threading.Event,
    seconds: float = SECONDS,
    interval: float = INTERVAL,
    port: int = PORT,
) -> BridgeAccess | None:
    """Keep asking until the button is pressed. None if cancelled or out of time."""
    end = time.monotonic() + seconds
    while time.monotonic() < end and not cancelled.is_set():
        if access := request_access(bridge, port):
            return access
        cancelled.wait(interval)
    return None


def request_access(bridge: Bridge, port: int = PORT) -> BridgeAccess | None:
    """One attempt. None means that the button has not been pressed yet."""
    connection = connect(bridge.address, port)
    try:
        # The certificate names the bridge, so nothing else can answer in its place unnoticed.
        if bridge.id.encode() not in certificate(connection).lower():
            raise BridgeNotAuthorized(f"The device at {bridge.address} is not this Hue Bridge.")
        connection.request("POST", "/api", json.dumps({"devicetype": APP_ID}))
        reply = json.loads(connection.getresponse().read())
        result = reply[0]
        if "success" in result:
            return BridgeAccess(result["success"]["username"], fingerprint(connection))
        error = result["error"]
        if error["type"] == BUTTON_NOT_PRESSED:
            return None
        raise LightSystemError(f"The Hue Bridge refused: {error.get('description', error)}")
    except (OSError, http.client.HTTPException) as error:
        raise BridgeUnreachable(f"The Hue Bridge at {bridge.address} does not answer.") from error
    except (ValueError, KeyError, IndexError, TypeError) as error:
        raise LightSystemError("The Hue Bridge gave an unexpected answer.") from error
    finally:
        connection.close()
