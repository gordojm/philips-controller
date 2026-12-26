"""Window to look up lights, name them and organize them into groups."""
from __future__ import annotations

import ctypes
import queue
import sys
import threading
import tkinter as tk
from collections.abc import Sequence
from tkinter import messagebox, simpledialog, ttk

from philips_controller.blink import Blinker
from philips_controller.bridge_window import connect_bridge, find_by_address
from philips_controller.config import (
    Bridge, Config, ConfigMissing, ConfigStore, Group, Light, Room,
)
from philips_controller.network import Network
from philips_controller.sync import SyncError, SyncSession
from philips_controller.systems.base import SYSTEM_LABELS, Findings

TITLE = "Philips Controller - Sync lights"
POLL_MS = 100
NOTHING_FOUND = (
    "No lights answered.\n\n"
    "Check that:\n"
    "  - the lights have power (wall switch on)\n"
    "  - this PC is on the same network as the lights\n"
    "  - for WiZ, local communication is allowed in the WiZ app settings\n"
    "  - for Hue, the bridge is plugged into your router\n"
    "  - the firewall is not blocking Python\n"
)


def sync(
    store: ConfigStore, network: Network, bridges: Sequence[Bridge] = ()
) -> Config | None:
    """Open the window. Returns the saved config, or None if the user closed it.

    `bridges` were just connected, and may not be found by the usual lookup.
    """
    try:
        config = store.load()
    except ConfigMissing:
        config = None
    session = SyncSession(config)
    session.extra_bridges = {bridge.id: bridge for bridge in bridges}
    return SyncWindow(store, network, session).show()


class SyncWindow:
    def __init__(self, store: ConfigStore, network: Network, session: SyncSession):
        self._store = store
        self._network = network
        self._session = session
        self._blinker = Blinker(lambda: network.systems(session.config))
        self._results: queue.Queue[Findings | Exception] = queue.Queue()
        self._searching = False
        self._saved: Config | None = None
        self._items: dict[str, Room | Group | Light] = {}
        self._selected: str | None = None

        use_native_resolution()
        self._root = tk.Tk()
        self._root.title(TITLE)
        self._root.protocol("WM_DELETE_WINDOW", self._cancel)
        self._build()

    def show(self) -> Config | None:
        self._search()
        self._root.mainloop()
        return self._saved

    # -- layout -----------------------------------------------------------------

    def _build(self) -> None:
        scale = self._root.winfo_fpixels("1i") / 96
        ttk.Style(self._root).configure("Treeview", rowheight=round(24 * scale))
        frame = ttk.Frame(self._root, padding=12)
        frame.pack(fill="both", expand=True)
        frame.columnconfigure(0, weight=1)
        frame.rowconfigure(1, weight=1)

        self._message = tk.StringVar()
        ttk.Label(frame, textvariable=self._message).grid(row=0, column=0, sticky="w")
        self._search_button = ttk.Button(frame, text="Search again", command=self._search)
        self._search_button.grid(row=0, column=1, sticky="e")

        self._tree = ttk.Treeview(frame, columns=("status",), height=14, selectmode="browse")
        self._tree.heading("#0", text="Name", anchor="w")
        self._tree.heading("status", text="Status", anchor="w")
        self._tree.column("#0", width=round(300 * scale))
        self._tree.column("status", width=round(240 * scale))
        self._tree.grid(row=1, column=0, columnspan=2, sticky="nsew", pady=8)
        self._tree.bind("<<TreeviewSelect>>", self._on_select)
        self._tree.bind("<Button-1>", self._on_click)
        self._tree.bind("<Double-1>", lambda _event: None)  # its second click is not a deselect
        self._root.bind("<Escape>", lambda _event: self._deselect())

        naming = ttk.LabelFrame(frame, text="Selected (its lights blink)", padding=8)
        naming.grid(row=2, column=0, columnspan=2, sticky="ew")
        naming.columnconfigure(0, weight=1)
        self._name = tk.StringVar()
        entry = ttk.Entry(naming, textvariable=self._name)
        entry.grid(row=0, column=0, sticky="ew")
        entry.bind("<Return>", lambda _event: self._rename())
        self._name_entry = entry
        self._rename_button = ttk.Button(naming, text="Rename", command=self._rename)
        self._rename_button.grid(row=0, column=1, padx=(8, 0))
        self._blink_button = ttk.Button(naming, text="Blink again", command=self._blink)
        self._blink_button.grid(row=0, column=2, padx=(8, 0))
        self._deselect_button = ttk.Button(naming, text="Deselect", command=self._deselect)
        self._deselect_button.grid(row=0, column=3, padx=(8, 0))
        self._merge_button = ttk.Button(naming, text="Merge into room...", command=self._merge)
        self._merge_button.grid(row=0, column=4, padx=(8, 0))

        grouping = ttk.LabelFrame(frame, text="Groups", padding=8)
        grouping.grid(row=3, column=0, columnspan=2, sticky="ew", pady=8)
        grouping.columnconfigure(1, weight=1)
        ttk.Button(grouping, text="New group...", command=self._create_group).grid(row=0, column=0)
        self._group = tk.StringVar()
        self._group_box = ttk.Combobox(grouping, textvariable=self._group, state="readonly")
        self._group_box.grid(row=0, column=1, sticky="ew", padx=8)
        self._group_box.bind("<<ComboboxSelected>>", lambda _event: self._update_buttons())
        self._add_button = ttk.Button(grouping, text="Add light to group", command=self._add)
        self._add_button.grid(row=0, column=2)
        self._remove_button = ttk.Button(grouping, text="Remove from group", command=self._remove)
        self._remove_button.grid(row=0, column=3, padx=(8, 0))

        self._bridges = ttk.LabelFrame(frame, text="Hue Bridge", padding=8)
        self._bridges.grid(row=4, column=0, columnspan=2, sticky="ew", pady=(0, 8))
        self._bridges.columnconfigure(0, weight=1)
        self._show_bridges()

        bottom = ttk.Frame(frame)
        bottom.grid(row=5, column=0, columnspan=2, sticky="ew")
        bottom.columnconfigure(2, weight=1)
        self._reset_button = ttk.Button(bottom, text="Reset groups...", command=self._reset)
        self._reset_button.grid(row=0, column=0)
        self._import_button = ttk.Button(
            bottom, text="Import groups again...", command=self._import
        )
        self._import_button.grid(row=0, column=1, padx=8)
        ttk.Button(bottom, text="Cancel", command=self._cancel).grid(row=0, column=3)
        self._finish_button = ttk.Button(bottom, text="Finish", command=self._finish)
        self._finish_button.grid(row=0, column=4, padx=(8, 0))

        self._root.update_idletasks()
        self._root.minsize(self._root.winfo_reqwidth(), self._root.winfo_reqheight())
        self._update_buttons()

    # -- lookup -----------------------------------------------------------------

    def _search(self) -> None:
        if self._searching:
            return
        self._searching = True
        self._message.set("Looking for lights...")
        self._show_bridges()
        self._update_buttons()

        def work() -> None:
            try:
                self._results.put(self._network.look_up(self._session.known_bridges()))
            except Exception as error:  # shown to the user by _poll
                self._results.put(error)

        threading.Thread(target=work, daemon=True).start()
        self._root.after(POLL_MS, self._poll)

    def _poll(self) -> None:
        try:
            result = self._results.get_nowait()
        except queue.Empty:
            self._root.after(POLL_MS, self._poll)
            return
        self._searching = False
        if isinstance(result, Exception):
            self._message.set("The search failed.")
            messagebox.showerror(TITLE, f"The search failed: {result}", parent=self._root)
        else:
            self._session.merge(result)
            self._message.set(self._summary(len(self._session.online)))
        self._refresh()
        if not isinstance(result, Findings):
            return
        if not self._session.online and not self._session.unauthorized:
            messagebox.showwarning(TITLE, NOTHING_FOUND, parent=self._root)
        if self._session.notes:
            messagebox.showinfo(TITLE, "\n\n".join(self._session.notes), parent=self._root)
        self._suggest_merging()

    def _summary(self, found: int) -> str:
        offline = len(self._session.config.lights) - found
        text = f"{found} light{'s' * (found != 1)} found"
        if offline:
            text += f", {offline} offline"
        if self._session.unauthorized and not self._session.disconnected:
            return f"{text}. To add your Hue lights, connect the Hue Bridge below."
        unnamed = any(item.name_from == "placeholder" for item in self._session.config.rooms)
        unnamed |= any(item.name_from == "placeholder" for item in self._session.config.groups)
        return text + (". Select a room or group to see it blink and name it." if unnamed else ".")

    # -- tree -------------------------------------------------------------------

    def _refresh(self, select: Room | Group | Light | None = None) -> None:
        config = self._session.config
        select = select or self._current()
        self._tree.delete(*self._tree.get_children())
        self._items.clear()
        shown_groups = set()
        for room in config.rooms:
            room_row = self._add_row("", room)
            for group in config.groups_in_room(room.id):
                shown_groups.add(group.id)
                group_row = self._add_row(room_row, group)
                for light in config.lights_in("group", group.id):
                    if light.room_id == room.id:
                        self._add_row(group_row, light)
            for light in config.single_lights(room.id):
                self._add_row(room_row, light)
        for group in config.groups:
            if group.id not in shown_groups:
                self._add_row("", group)

        names = [group.name for group in config.groups]
        self._group_box["values"] = names
        if self._group.get() not in names:
            self._group.set(names[0] if len(names) == 1 else "")
        # Keep the selection without treating it as a new one, which would blink again.
        row = next((row for row, item in self._items.items() if item is select), None)
        self._selected = row
        if row:
            self._tree.selection_set(row)
            self._tree.see(row)
        self._name.set(self._current().name if row else "")
        self._show_bridges()
        self._update_buttons()

    def _add_row(self, parent: str, item: Room | Group | Light) -> str:
        row = self._tree.insert(
            parent, "end", text=item.name, values=(self._status(item),), open=True
        )
        self._items[row] = item
        return row

    def _status(self, item: Room | Group | Light) -> str:
        if isinstance(item, Light):
            system = SYSTEM_LABELS[item.system]
            if item.id not in self._session.online:
                return f"{system}, offline"
            return system if item.group_id else f"{system}, no group"
        if isinstance(item, Group):
            count = len(self._session.config.lights_in("group", item.id))
        else:
            count = len(self._session.config.lights_in("room", item.id))
        text = f"{count} light{'s' * (count != 1)}"
        return text if item.name_from != "placeholder" else f"{text}, needs a name"

    def _current(self) -> Room | Group | Light | None:
        return self._items.get(self._selected) if self._selected else None

    def _on_select(self, _event: object) -> None:
        selection = self._tree.selection()
        row = selection[0] if selection else None
        if row == self._selected:
            return
        self._selected = row
        item = self._current()
        self._name.set(item.name if item else "")
        self._name_entry.selection_range(0, "end")
        self._update_buttons()
        self._blink()

    def _on_click(self, event: tk.Event) -> str | None:
        """Clicking the selected row again, or the empty area, deselects it."""
        if self._tree.identify_region(event.x, event.y) in ("heading", "separator"):
            return None
        if "indicator" in self._tree.identify_element(event.x, event.y):
            return None  # the expand/collapse arrow
        row = self._tree.identify_row(event.y)
        if row and row != self._selected:
            return None
        self._deselect()
        return "break"

    def _deselect(self) -> None:
        self._selected = None
        self._tree.selection_set(())
        self._name.set("")
        self._update_buttons()
        self._stop_blinking()

    def _stop_blinking(self) -> None:
        self._blinker.blink([])  # eases the current lights back

    def _blink(self) -> None:
        item = self._current()
        config = self._session.config
        if isinstance(item, Light):
            lights = [item]
        elif isinstance(item, Group):
            lights = config.lights_in("group", item.id)
        elif isinstance(item, Room):
            lights = config.lights_in("room", item.id)
        else:
            lights = []
        self._blinker.blink([light for light in lights if light.id in self._session.online])

    def _update_buttons(self) -> None:
        item = self._current()
        config = self._session.config
        light = item if isinstance(item, Light) else None
        offline = light is not None and light.id not in self._session.online
        states = {
            self._search_button: not self._searching,
            self._rename_button: item is not None,
            self._name_entry: item is not None,
            self._blink_button: item is not None and not offline,
            self._deselect_button: item is not None,
            self._merge_button: isinstance(item, Room) and len(config.rooms) > 1,
            self._add_button: bool(light and light.group_id is None and self._group.get()),
            self._remove_button: bool(light and (light.group_id or offline)),
            self._reset_button: bool(config.groups),
            self._import_button: bool(config.lights),
            self._finish_button: bool(config.lights) and not self._searching,
        }
        for widget, enabled in states.items():
            widget.state(["!disabled" if enabled else "disabled"])
        forget = offline and light.group_id is None
        self._remove_button["text"] = "Forget light" if forget else "Remove from group"

    # -- actions ----------------------------------------------------------------

    def _attempt(self, action, select=None) -> None:
        """Run an edit, showing why if it is not allowed."""
        try:
            result = action()
        except SyncError as error:
            messagebox.showwarning(TITLE, str(error), parent=self._root)
            return
        self._stop_blinking()  # the lights have been identified by now
        self._refresh(select or result)

    def _rename(self) -> None:
        item = self._current()
        same = self._session.find(self._name.get())
        if isinstance(item, Room) and isinstance(same, Room) and same is not item:
            self._offer_merge(item, same)
        elif item:
            self._attempt(lambda: self._session.rename(item, self._name.get()))

    def _create_group(self) -> None:
        name = simpledialog.askstring(TITLE, "Name of the new group:", parent=self._root)
        if name is None:
            return
        try:
            group = self._session.create_group(name)
        except SyncError as error:
            messagebox.showwarning(TITLE, str(error), parent=self._root)
            return
        self._refresh()
        self._group.set(group.name)
        self._update_buttons()

    def _add(self) -> None:
        light = self._current()
        group = next((g for g in self._session.config.groups if g.name == self._group.get()), None)
        if isinstance(light, Light) and group:
            self._attempt(lambda: self._session.add_to_group(light, group))

    def _remove(self) -> None:
        light = self._current()
        if not isinstance(light, Light):
            return
        if light.group_id is None:
            self._attempt(lambda: self._session.remove_light(light))
        else:
            self._attempt(lambda: self._session.remove_from_group(light))

    # -- rooms ------------------------------------------------------------------

    def _suggest_merging(self) -> None:
        while self._session.same_rooms:
            room, other = self._session.same_rooms.pop()
            if room in self._session.config.rooms and other in self._session.config.rooms:
                self._offer_merge(room, other)

    def _offer_merge(self, room: Room, into: Room) -> None:
        if messagebox.askyesno(
            TITLE,
            f'There is already a room called "{into.name}". Are both the same place?\n\n'
            "If so, they become one room and their lights can share groups.",
            parent=self._root,
        ):
            self._attempt(lambda: self._session.merge_rooms(room, into), select=into)

    def _merge(self) -> None:
        room = self._current()
        if not isinstance(room, Room):
            return
        others = [other for other in self._session.config.rooms if other is not room]
        name = choose(self._root, f"Merge {room.name} into:", [other.name for other in others])
        into = next((other for other in others if other.name == name), None)
        if into:
            self._attempt(lambda: self._session.merge_rooms(room, into), select=into)

    # -- bridges ----------------------------------------------------------------

    def _show_bridges(self) -> None:
        for widget in self._bridges.winfo_children():
            widget.destroy()
        config = self._session.config
        connected = [b for b in config.bridges if b not in self._session.unauthorized]
        waiting = self._session.unauthorized
        row = 0
        for bridge in (*connected, *waiting):
            is_waiting = bridge in waiting
            count = sum(light.bridge_id == bridge.id for light in config.lights)
            status = "not connected" if is_waiting else f"connected, {count} lights"
            ttk.Label(self._bridges, text=f"{bridge.name} ({bridge.address}): {status}").grid(
                row=row, column=0, sticky="w", pady=2
            )
            ttk.Button(
                self._bridges,
                text="Connect..." if is_waiting else "Disconnect...",
                command=lambda b=bridge, w=is_waiting: (
                    self._connect(b) if w else self._disconnect(b)
                ),
                state="disabled" if self._searching else "normal",
            ).grid(row=row, column=1, padx=(8, 0), pady=2)
            row += 1
        if row == 0:
            text = "Looking for one..." if self._searching else "None found."
            ttk.Label(self._bridges, text=text).grid(row=0, column=0, sticky="w")
            ttk.Button(
                self._bridges, text="Enter address...", command=self._enter_address,
                state="disabled" if self._searching else "normal",
            ).grid(row=0, column=1)

    def _connect(self, bridge: Bridge) -> None:
        self._deselect()
        if connect_bridge(self._root, self._network, bridge):
            self._session.disconnected.discard(bridge.id)
            known = self._session.config.bridge(bridge.id)
            if known:
                known.address = bridge.address
            self._session.extra_bridges[bridge.id] = bridge
            self._search()

    def _enter_address(self) -> None:
        bridge = find_by_address(self._root, self._network)
        if bridge:
            self._connect(bridge)

    def _disconnect(self, bridge: Bridge) -> None:
        count = sum(light.bridge_id == bridge.id for light in self._session.config.lights)
        if self._confirm(
            f"This removes {bridge.name} and its {count} lights from this app, and forgets "
            "its authorization. To add them again you will need to press the bridge's button."
            "\n\nThe Hue app is not affected, and nothing is saved until you click Finish."
        ):
            self._attempt(lambda: self._session.remove_bridge(bridge))

    def _reset(self) -> None:
        groups = self._session.config.groups
        names = ", ".join(group.name for group in groups)
        if self._confirm(
            f"This removes {len(groups)} group{'s' * (len(groups) != 1)} and their names: {names}."
            "\n\nAll lights become ungrouped so you can build the groups yourself. "
            "The WiZ and Hue apps are not affected, and nothing is saved until you click Finish."
        ):
            self._attempt(self._session.reset_groups)
            self._message.set("Create a group, then select a light to see it blink and add it.")

    def _import(self) -> None:
        if self._confirm(
            "This replaces the current groups with the ones made in the WiZ and Hue apps."
            "\n\nGroups you created here will be removed, and merged rooms will be separate "
            "again. Nothing is saved until you click Finish."
        ):
            self._attempt(self._session.import_groups)
            self._message.set("Groups imported.")
            self._suggest_merging()

    def _confirm(self, text: str) -> bool:
        return messagebox.askokcancel(
            TITLE, text, icon="warning", default="cancel", parent=self._root
        )

    def _finish(self) -> None:
        config = self._session.finish()
        try:
            self._store.save(config)
        except OSError as error:
            messagebox.showerror(TITLE, f"Could not save: {error}", parent=self._root)
            return
        for bridge_id in self._session.disconnected:
            self._network.forget_bridge(bridge_id)
        self._saved = config
        self._close()

    def _cancel(self) -> None:
        if self._session.changed and not messagebox.askokcancel(
            TITLE, "Close without saving?", default="cancel", parent=self._root
        ):
            return
        self._close()

    def _close(self) -> None:
        self._root.withdraw()
        self._blinker.close()  # eases the lights back before leaving
        self._root.destroy()


def choose(parent: tk.Misc, prompt: str, options: list[str]) -> str | None:
    """Ask for one of a few options. None if cancelled."""
    dialog = tk.Toplevel(parent)
    dialog.title(TITLE)
    dialog.transient(parent)
    dialog.resizable(False, False)
    frame = ttk.Frame(dialog, padding=16)
    frame.pack()
    ttk.Label(frame, text=prompt).grid(row=0, column=0, columnspan=2, sticky="w")
    chosen = tk.StringVar(value=options[0])
    ttk.Combobox(frame, textvariable=chosen, values=options, state="readonly", width=36).grid(
        row=1, column=0, columnspan=2, pady=12
    )
    result: list[str] = []

    def accept() -> None:
        result.append(chosen.get())
        dialog.destroy()

    ttk.Button(frame, text="OK", command=accept).grid(row=2, column=0, sticky="e")
    ttk.Button(frame, text="Cancel", command=dialog.destroy).grid(row=2, column=1, padx=(8, 0))
    dialog.bind("<Return>", lambda _event: accept())
    dialog.bind("<Escape>", lambda _event: dialog.destroy())
    dialog.grab_set()
    dialog.focus_set()
    parent.wait_window(dialog)
    return result[0] if result else None


def use_native_resolution() -> None:
    """Without this, Windows stretches the window and the text looks blurry."""
    if sys.platform == "win32":
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
