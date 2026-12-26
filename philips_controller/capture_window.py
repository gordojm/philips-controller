"""Dialog to save the lights' current state as a quick action."""
from __future__ import annotations

import tkinter as tk
from tkinter import messagebox, ttk

from philips_controller.capture import CaptureError, capture, extend, save_action, summarize
from philips_controller.config import ConfigStore, Light, QuickAction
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

        def lines(shown: QuickAction) -> str:
            return "\n".join(summarize(config, shown, controller.systems))

        existing = controller.find_action(action.name)
        if existing:
            text = f"Saved now:\n{lines(existing)}\n\nJust captured:\n{lines(action)}"
            extended = extend(controller, existing, action)
            if extended is None:
                if not messagebox.askokcancel(
                    TITLE, f'Replace "{existing.name}"?\n\n{text}', default="cancel",
                    parent=self._root,
                ):
                    return
            else:
                part, complete = extended
                text += '\n\n"Add to it" keeps what is saved and adds '
                same = part.steps == action.steps
                text += "what you just captured." if same else f"only:\n{lines(part)}"
                answer = ask_add_or_replace(
                    self._root, f'"{existing.name}" already exists.\n\n{text}'
                )
                if answer is None:
                    return
                if answer == "add":
                    action = complete
        summary = lines(action) + (f"\n\n{note}" if note else "")
        save_action(config, action)
        self._store.save(config)
        self._saved = True
        messagebox.showinfo(TITLE, f'Saved "{action.name}".\n\n{summary}', parent=self._root)
        self._root.destroy()


def ask_add_or_replace(parent: tk.Misc, text: str) -> str | None:
    """"add", "replace", or None if cancelled."""
    dialog = tk.Toplevel(parent)
    dialog.title(TITLE)
    dialog.transient(parent)
    dialog.resizable(False, False)
    answers: list[str] = []

    def answer(value: str) -> None:
        answers.append(value)
        dialog.destroy()

    frame = ttk.Frame(dialog, padding=16)
    frame.pack()
    ttk.Label(frame, text=text, wraplength=parent.winfo_fpixels("5i")).pack(anchor="w")
    buttons = ttk.Frame(frame)
    buttons.pack(anchor="e", pady=(16, 0))
    add = ttk.Button(buttons, text="Add to it", command=lambda: answer("add"))
    add.pack(side="left")
    ttk.Button(buttons, text="Replace", command=lambda: answer("replace")).pack(side="left", padx=8)
    ttk.Button(buttons, text="Cancel", command=dialog.destroy).pack(side="left")
    dialog.bind("<Return>", lambda _event: dialog.focus_get().invoke())
    dialog.bind("<Escape>", lambda _event: dialog.destroy())
    dialog.grab_set()
    add.focus_set()
    parent.wait_window(dialog)
    return answers[0] if answers else None
