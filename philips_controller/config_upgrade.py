"""Converts config files written by earlier versions."""
from __future__ import annotations

from typing import Any

from philips_controller.systems.wiz.scenes import SCENES


def upgrade_from_1(raw: dict[str, Any]) -> dict[str, Any]:
    """Version 1 only knew WiZ lights."""

    def named(item: dict[str, Any]) -> dict[str, Any]:
        return {
            "name": item["name"],
            "name_from": "user" if item["named"] else "placeholder",
        }

    def light(item: dict[str, Any]) -> dict[str, Any]:
        return {
            **named(item),
            "id": item["mac"],
            "system": "wiz",
            "address": item["ip"],
            "room_id": item["room_id"],
            "group_id": item["group_id"],
            "stored_room_id": item["room_id"],
            "stored_group_id": item["stored_group_id"],
            "min_brightness": item["min_dimming"],
            "min_temp": item["min_temp"],
            "max_temp": item["max_temp"],
        }

    def step(item: dict[str, Any]) -> dict[str, Any]:
        target = {"target": item["target"], "target_id": item["target_id"]}
        params = item["params"]
        if params.keys() == {"state", "sceneId"} and params["sceneId"] in SCENES:
            return {**target, "scene": SCENES[params["sceneId"]]}
        return {**target, "settings": {"wiz": params}}

    return {
        "version": 2,
        "rooms": [{"id": room["id"], **named(room)} for room in raw["rooms"]],
        "groups": [{"id": group["id"], **named(group)} for group in raw["groups"]],
        "lights": [light(item) for item in raw["lights"]],
        "quick_actions": [
            {"name": action["name"], "steps": [step(item) for item in action["steps"]]}
            for action in raw["quick_actions"]
        ],
        "bridges": [],
        "scenes": [],
        "grouping": raw["grouping"],
    }
