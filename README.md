# WiZ Controller

Control your WiZ lights from a Windows PC: right-click the desktop, use the tray icon, or type a command. It talks to the bulbs over your local network, without the cloud.

- Switch a room, a group or a single light on and off.
- Set the brightness, the color temperature or any built-in WiZ scene.
- Save what your lights are doing as a quick action, and repeat it with one click.

## Requirements

- Windows 11. Windows 10 has not been tested.
- [Python](https://www.python.org/downloads/) 3.11 or later, and [uv](https://docs.astral.sh/uv/getting-started/installation/).
- WiZ lights already set up in the WiZ app, on the same network as the PC.
- Local communication allowed in the WiZ app settings.

## Install

```powershell
uv tool install git+https://github.com/gordojm/wiz-controller
wiz sync
```

If Windows does not find `wiz`, run `uv tool update-shell` and open a new terminal.

## First run

`wiz sync` finds your lights and opens a window with the rooms and groups stored in the bulbs. The bulbs do not store names, so you add them:

1. Select a room, group or light. Its lights dim up and down so you can tell which ones they are.
2. Type a name and click "Rename".
3. Click "Finish" to save.

To build your own groups, click "Reset groups...". This does not change anything in the WiZ app.

After the first sync, the app offers to add the desktop menu and to open the tray icon when Windows starts. Your bulbs' favorites become your first quick actions.

## Desktop menu and tray icon

Both show the same menu: quick actions, on and off, brightness, "Capture new quick action..." and "Sync lights...". The tray icon also has "Open on startup".

```powershell
wiz menu install     # add the desktop menu
wiz tray             # show the tray icon
wiz startup on       # show it every time Windows starts
```

The desktop menu may be under "Show more options".

## Quick actions

The bulbs do not share the quick actions you made in the WiZ app, so you copy them once:

1. Run the quick action in the WiZ app.
2. Choose "Capture new quick action..." in either menu.
3. Name it, choose which lights it controls, and click "Capture".

`wiz actions` lists them and `wiz delete NAME` removes one.

## Commands

Put the name of a room, group or light first. Without a name, the command applies to all lights.

| Command | Result |
|---|---|
| `wiz` | Shows what each light is doing |
| `wiz desk off` | Switches off the group "Desk" |
| `wiz desk 40` | Sets it to 40% brightness |
| `wiz desk +` | Raises the brightness by 10 |
| `wiz 3000k` | Sets all lights to 3000K |
| `wiz focus` | Applies the Focus scene |
| `wiz rhythm` | Returns to the rhythm set in the WiZ app |

`wiz help` shows the rest.

## Uninstall

Choose "Exit" in the tray icon, then run:

```powershell
wiz menu uninstall
wiz startup off
uv tool uninstall wiz-controller
```

Your setup stays in `%APPDATA%\wiz-controller`. Delete that folder to remove it too.

## Development

```powershell
uv sync
uv run python -m unittest
```

The tests use simulated bulbs, so they never touch your lights.
