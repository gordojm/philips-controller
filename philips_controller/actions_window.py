"""Window to rename and delete quick actions. Every change is saved right away."""
from __future__ import annotations

import tkinter as tk
from tkinter import messagebox, ttk

from philips_controller.capture import CaptureError, rename_action, summarize
from philips_controller.config import Config, ConfigStore, QuickAction
from philips_controller.network import Network
from philips_controller.sync_window import use_native_resolution

TITLE = "Philips Controller - Quick actions"


class ActionsWindow:
    def __init__(self, store: ConfigStore, network: Network):
        self._store = store
        self._network = network

        use_native_resolution()
        self._root = tk.Tk()
        self._root.title(TITLE)
        self._root.bind("<Escape>", lambda _event: self._root.destroy())
        scale = self._root.winfo_fpixels("1i") / 96
        ttk.Style(self._root).configure("Treeview", rowheight=round(24 * scale))
        frame = ttk.Frame(self._root, padding=12)
        frame.pack(fill="both", expand=True)
        frame.columnconfigure(0, weight=1)
        frame.rowconfigure(0, weight=1)

        self._tree = ttk.Treeview(frame, columns=("does",), height=10, selectmode="browse")
        self._tree.heading("#0", text="Name", anchor="w")
        self._tree.heading("does", text="What it does", anchor="w")
        self._tree.column("#0", width=round(180 * scale), stretch=False)
        self._tree.column("does", width=round(440 * scale))
        self._tree.grid(row=0, column=0, sticky="nsew")
        scrollbar = ttk.Scrollbar(frame, command=self._tree.yview)
        scrollbar.grid(row=0, column=1, sticky="ns")
        self._tree.configure(yscrollcommand=scrollbar.set)
        self._tree.bind("<<TreeviewSelect>>", self._on_select)
        self._tree.bind("<Delete>", lambda _event: self._delete())

        bottom = ttk.Frame(frame)
        bottom.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(12, 0))
        bottom.columnconfigure(0, weight=1)
        self._name = tk.StringVar()
        self._entry = ttk.Entry(bottom, textvariable=self._name)
        self._entry.grid(row=0, column=0, sticky="ew")
        self._entry.bind("<Return>", lambda _event: self._rename())
        self._rename_button = ttk.Button(bottom, text="Rename", command=self._rename)
        self._rename_button.grid(row=0, column=1, padx=(8, 0))
        self._delete_button = ttk.Button(bottom, text="Delete...", command=self._delete)
        self._delete_button.grid(row=0, column=2, padx=(8, 0))
        ttk.Button(bottom, text="Close", command=self._root.destroy).grid(
            row=0, column=3, padx=(24, 0)
        )
        self._refresh()
        self._root.update_idletasks()
        self._root.minsize(self._root.winfo_reqwidth(), self._root.winfo_reqheight())

    def show(self) -> None:
        self._root.mainloop()

    def _refresh(self, select: int | None = None) -> None:
        config = self._store.load()
        systems = self._network.systems(config)
        self._tree.delete(*self._tree.get_children())
        self._names = [action.name for action in config.quick_actions]
        for number, action in enumerate(config.quick_actions):
            does = "; ".join(summarize(config, action, systems))
            self._tree.insert("", "end", iid=str(number), text=action.name, values=(does,))
        if select is not None and self._names:
            row = str(min(select, len(self._names) - 1))
            self._tree.selection_set(row)
            self._tree.focus(row)
            self._tree.see(row)
        self._on_select()

    def _selected(self) -> int | None:
        selection = self._tree.selection()
        return int(selection[0]) if selection else None

    def _on_select(self, _event: object = None) -> None:
        number = self._selected()
        self._name.set("" if number is None else self._names[number])
        state = "disabled" if number is None else "!disabled"
        for widget in (self._entry, self._rename_button, self._delete_button):
            widget.state([state])

    def _current(self) -> tuple[int, Config, QuickAction] | None:
        """The selected action in the latest config, which may have changed meanwhile."""
        number = self._selected()
        if number is None:
            return None
        config = self._store.load()
        name = self._names[number]
        action = next((a for a in config.quick_actions if a.name == name), None)
        if action is None:
            self._refresh(number)
            return None
        return number, config, action

    def _rename(self) -> None:
        name = self._name.get()
        if (current := self._current()) is None:
            return
        number, config, action = current
        try:
            rename_action(config, action, name)
        except CaptureError as error:
            messagebox.showwarning(TITLE, str(error), parent=self._root)
            return
        self._store.save(config)
        self._refresh(number)

    def _delete(self) -> None:
        if (current := self._current()) is None or not messagebox.askokcancel(
            TITLE, f'Delete "{current[2].name}"?\n\nThis cannot be undone.',
            icon="warning", default="cancel", parent=self._root,
        ):
            return
        number, config, action = current
        config.quick_actions.remove(action)
        self._store.save(config)
        self._refresh(number)
