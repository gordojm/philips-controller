"""Scene ids built into the WiZ firmware."""
from __future__ import annotations

from philips_controller.text import normalize

SCENES = {
    1: "Ocean", 2: "Romance", 3: "Sunset", 4: "Party", 5: "Fireplace", 6: "Cozy",
    7: "Forest", 8: "Pastel colors", 9: "Wake up", 10: "Bedtime", 11: "Warm white",
    12: "Daylight", 13: "Cool white", 14: "Night light", 15: "Focus", 16: "Relax",
    17: "True colors", 18: "TV time", 19: "Plant growth", 20: "Spring", 21: "Summer",
    22: "Fall", 23: "Deep dive", 24: "Jungle", 25: "Mojito", 26: "Club",
    27: "Christmas", 28: "Halloween", 29: "Candlelight", 30: "Golden white",
    31: "Pulse", 32: "Steampunk", 33: "Diwali", 34: "White", 35: "Alarm",
}

_ID_BY_NAME = {normalize(name): scene_id for scene_id, name in SCENES.items()}
_ID_BY_NAME |= {"warm": 11, "cool": 13, "night": 14}


def scene_id(name: str) -> int | None:
    return _ID_BY_NAME.get(normalize(name))
