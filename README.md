# Philips Controller

Control your WiZ and Philips Hue lights from a Windows PC: right-click the desktop, use the tray icon, or type a command. It works over your local network, without the cloud.

- Switch a room, a group or a single light on and off.
- Set the brightness, the color temperature or a scene.
- Put WiZ and Hue lights in the same group.
- Save what your lights are doing as a quick action, and repeat it with one click.

This is an unofficial app. It is not affiliated with Philips, Signify or WiZ.

## Requirements

- Windows 11. Windows 10 has not been tested.
- [Python](https://www.python.org/downloads/) 3.11 or later, and [uv](https://docs.astral.sh/uv/getting-started/installation/).
- For WiZ: lights already set up in the WiZ app, with local communication allowed in its settings.
- For Hue: a square Hue Bridge, with the lights already set up in the Hue app. The older round bridge does not work.
- The PC on the same network as the lights and the bridge.

## Install

```powershell
uv tool install git+https://github.com/gordojm/philips-controller
lights sync
```

If Windows does not find `lights`, run `uv tool update-shell` and open a new terminal.

## First run

`lights sync` opens a window with the lights it finds.

1. If you have a Hue Bridge, click "Connect..." and press the round button on the bridge within a minute. You only do this once.
2. Select a room, group or light. Its lights dim up and down so you can tell which ones they are.
3. To change its name, type a new one and click "Rename". WiZ bulbs do not store names, so theirs start as "Room 1" or "Group 1". Hue names come from the Hue app.
4. Click "Finish" to save.

To mix WiZ and Hue lights in a group, they must be in the same room. Select one of the rooms, click "Merge into room...", and then build the group. To build all groups yourself, click "Reset groups...". None of this changes the WiZ or Hue apps.

After the first sync, the app offers to add the desktop menu and to open the tray icon when Windows starts. The favorites stored in your WiZ bulbs become your first quick actions.

## Desktop menu and tray icon

Both show the same menu: quick actions, on and off, brightness, Hue scenes, "Capture new quick action...", "Manage quick actions..." and "Sync lights...". The tray icon also has "Open on startup".

```powershell
lights menu install     # add the desktop menu
lights tray             # show the tray icon
lights startup on       # show it every time Windows starts
```

The desktop menu may be under "Show more options".

After you add or change scenes in the Hue app, run "Sync lights..." to update the menu.

## Quick actions

WiZ bulbs do not share the quick actions you made in the WiZ app, so you copy them once:

1. Run the quick action in the WiZ app.
2. Choose "Capture new quick action..." in either menu.
3. Name it, choose which lights it controls, and click "Capture".

You can capture Hue lights in the same way, together with WiZ lights or on their own. To add more lights to a quick action, capture them with the same name and choose "Add to it".

To rename or delete quick actions, choose "Manage quick actions..." in either menu. In a terminal, `lights actions` lists them and `lights delete NAME` removes one.

## Commands

Put the name of a room, group or light first. Without a name, the command applies to all lights.

| Command | Result |
|---|---|
| `lights` | Shows what each light is doing |
| `lights desk off` | Switches off the group "Desk" |
| `lights desk 40` | Sets it to 40% brightness |
| `lights desk +` | Raises the brightness by 10 |
| `lights 3000k` | Sets all lights to 3000K |
| `lights focus` | Applies the Focus scene |
| `lights rhythm` | Returns to the rhythm set in the WiZ app |

`lights help` shows the rest.

## What works on each system

On, off, brightness and color temperature work on both, and so do the scenes "Warm white", "Daylight" and "Cool white". Other WiZ scenes and `rhythm` only change WiZ lights. Hue scenes only change Hue lights. If both systems have a scene with the same name, each light uses its own.

## Moving from WiZ Controller

This app used to be called WiZ Controller, and its command was `wiz`. Choose "Exit" in the old tray icon, then run:

```powershell
uv tool uninstall wiz-controller
uv tool install git+https://github.com/gordojm/philips-controller
lights
```

Your lights, groups, quick actions, desktop menu and startup setting are kept.

## Uninstall

Choose "Exit" in the tray icon, then run:

```powershell
lights bridge disconnect     # only if you connected a Hue Bridge
lights menu uninstall
lights startup off
uv tool uninstall philips-controller
```

Your setup stays in `%APPDATA%\philips-controller`. Delete that folder to remove it too. The access to the Hue Bridge is kept apart, in Windows Credential Manager, and `lights bridge disconnect` deletes it.

## Development

```powershell
uv sync
uv run python -m unittest
```

The tests use simulated bulbs and a simulated bridge, so they never touch your lights.
