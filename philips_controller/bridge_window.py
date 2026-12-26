"""Dialogs to connect a Hue Bridge."""
from __future__ import annotations

import queue
import threading
import time
import tkinter as tk
from tkinter import messagebox, simpledialog, ttk

from philips_controller.config import Bridge
from philips_controller.network import Network
from philips_controller.systems.base import LightSystemError
from philips_controller.systems.hue.pairing import SECONDS

TITLE = "Philips Controller - Connect Hue Bridge"
POLL_MS = 100


def find_by_address(parent: tk.Misc, network: Network) -> Bridge | None:
    address = simpledialog.askstring(
        TITLE,
        "Address of your Hue Bridge, for example 192.0.2.10.\n"
        "The Hue app shows it in the bridge's settings.",
        parent=parent,
    )
    if not address or not address.strip():
        return None
    bridge = network.identify_bridge(address.strip())
    if bridge is None:
        messagebox.showwarning(
            TITLE,
            f"No Hue Bridge answers at {address.strip()}.\n\n"
            "The older round bridge is not supported.",
            parent=parent,
        )
    return bridge


def connect_bridge(parent: tk.Misc, network: Network, bridge: Bridge) -> bool:
    """Ask to press the bridge's button and wait for it. True once it is authorized."""
    return _ConnectDialog(parent, network, bridge).show()


class _ConnectDialog:
    def __init__(self, parent: tk.Misc, network: Network, bridge: Bridge):
        self._parent = parent
        self._network = network
        self._bridge = bridge
        self._cancelled = threading.Event()
        self._results: queue.Queue[bool | Exception] = queue.Queue()
        self._authorized = False
        self._end = time.monotonic() + SECONDS

        self._window = tk.Toplevel(parent)
        self._window.title(TITLE)
        self._window.transient(parent)
        self._window.resizable(False, False)
        self._window.protocol("WM_DELETE_WINDOW", self._cancel)
        self._window.bind("<Escape>", lambda _event: self._cancel())
        frame = ttk.Frame(self._window, padding=20)
        frame.pack()
        ttk.Label(
            frame,
            text=f"Press the round button on top of your Hue Bridge ({bridge.address}).",
        ).pack(anchor="w")
        ttk.Label(
            frame,
            text="You only need to do this once. It lets this app control your Hue lights.",
        ).pack(anchor="w", pady=(4, 12))
        self._progress = ttk.Progressbar(frame, maximum=SECONDS, length=420)
        self._progress.pack(fill="x")
        self._left = tk.StringVar()
        ttk.Label(frame, textvariable=self._left).pack(anchor="w", pady=(4, 12))
        ttk.Button(frame, text="Cancel", command=self._cancel).pack(anchor="e")

    def show(self) -> bool:
        def work() -> None:
            try:
                self._results.put(self._network.authorize(self._bridge, self._cancelled))
            except Exception as error:  # shown to the user by _poll
                self._results.put(error)

        threading.Thread(target=work, daemon=True).start()
        self._poll()
        self._window.grab_set()
        self._window.focus_set()
        self._parent.wait_window(self._window)
        return self._authorized

    def _poll(self) -> None:
        try:
            result = self._results.get_nowait()
        except queue.Empty:
            left = max(0, round(self._end - time.monotonic()))
            self._left.set(f"Waiting for the button... {left} s left")
            self._progress["value"] = SECONDS - left
            self._window.after(POLL_MS, self._poll)
            return
        if self._cancelled.is_set():
            # If the button was pressed just before cancelling, the access is not wanted.
            if result is True:
                self._network.forget_bridge(self._bridge.id)
        elif isinstance(result, Exception):
            text = str(result) if isinstance(result, LightSystemError) else f"It failed: {result}"
            messagebox.showerror(TITLE, text, parent=self._window)
        elif result:
            self._authorized = True
        else:
            messagebox.showwarning(
                TITLE, "The button was not pressed in time. Try again.", parent=self._window
            )
        self._window.destroy()

    def _cancel(self) -> None:
        """Ask the worker to stop. _poll closes the window as soon as it has."""
        self._cancelled.set()
        self._left.set("Cancelling...")
