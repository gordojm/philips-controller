"""Dialog to save the lights' current state as a quick action."""
from __future__ import annotations

import tkinter as tk
from tkinter import messagebox, ttk

from philips_controller.capture import CaptureError, capture, save_action, summarize
from philips_controller.config import ConfigStore, Light
from philips_controller.controller import Controller
from philips_controller.network import Network
from philips_controller.sync_window import use_native_resolution

TITLE = "Philips Controller - Capture quick action"
INSTRUCTIONS = (
    "1. Set the lights with the WiZ or Hue app on your phone.\n"
    "2. Wait until the lights have changed.\n"
    "3. Name it, choose which lights it controls, and click Capture."
)


class CaptureWindow:
    def __init__(self, store: ConfigStore, network: Network):
        self._store = store
        self._network = network
        self._saved = False
        config = store.load()

        use_native_resolution()
        self._root = tk.Tk()
        self._root.title(TITLE)
        self._root.resizable(False, False)
        self._root.bind("<Escape>", lambda _event: self._root.destroy())
        self._root.bind("<Return>", lambda _event: self._capture())
        frame = ttk.Frame(self._root, padding=12)
        frame.pack()
        ttk.Label(frame, text=INSTRUCTIONS).pack(anchor="w")

        ttk.Label(frame, text="Name").pack(anchor="w", pady=(12, 0))
        self._name = tk.StringVar()
        entry = ttk.Entry(frame, textvariable=self._name, width=44)
        entry.pack(fill="x")
        entry.focus_set()

        ttk.Label(frame, text="Lights it controls").pack(anchor="w", pady=(12, 0))
        self._choices: list[tuple[tk.BooleanVar, list[Light]]] = []
        for room in config.rooms:
            prefix = f"{room.name} / " if len(config.rooms) > 1 else ""
            for group in config.groups_in_room(room.id):
                self._add_choice(frame, prefix + group.name, config.lights_in("group", group.id))
            for light in config.single_lights(room.id):
                self._add_choice(frame, prefix + light.name, [light])

        buttons = ttk.Frame(frame)
        buttons.pack(fill="x", pady=(12, 0))
        ttk.Button(buttons, text="Cancel", command=self._root.destroy).pack(side="right")
        ttk.Button(buttons, text="Capture", command=self._capture).pack(side="right", padx=8)

    def show(self) -> bool:
        """True if an action was saved."""
        self._root.mainloop()
        return self._saved

    def _add_choice(self, frame: ttk.Frame, text: str, lights: list[Light]) -> None:
        chosen = tk.BooleanVar(value=True)
        ttk.Checkbutton(frame, text=text, variable=chosen).pack(anchor="w")
        self._choices.append((chosen, lights))

    def _capture(self) -> None:
        ids = {light.id for chosen, lights in self._choices if chosen.get() for light in lights}
        config = self._store.load()  # it may have changed while the dialog was open
        with Controller(config, self._network.systems(config, self._store)) as controller:
            self._capture_with(controller, ids)

    def _capture_with(self, controller: Controller, ids: set[str]) -> None:
        config = controller.config
        self._root.configure(cursor="wait")
        self._root.update_idletasks()
        try:
            action, note = capture(controller, self._name.get(), [x for x in config.lights if x.id in ids])
        except CaptureError as error:
            messagebox.showwarning(TITLE, str(error), parent=self._root)
            return
        finally:
            self._root.configure(cursor="")
        summary = "\n".join(summarize(config, action, controller.systems))
        if note:
            summary += f"\n\n{note}"
        existing = controller.find_action(action.name)
        if existing and not messagebox.askokcancel(
            TITLE, f'Replace "{existing.name}"?\n\n{summary}', default="cancel", parent=self._root
        ):
            return
        save_action(config, action)
        self._store.save(config)
        self._saved = True
        messagebox.showinfo(TITLE, f'Saved "{action.name}".\n\n{summary}', parent=self._root)
        self._root.destroy()
