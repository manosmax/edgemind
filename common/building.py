"""The building layout from config/rooms.yaml: floors, rooms and their motes."""

from __future__ import annotations

from dataclasses import dataclass, field
from functools import cache

from common.config import load_yaml


@dataclass(frozen=True)
class Place:
    floor: str
    room: str


@dataclass
class Room:
    id: str
    name: str
    floor: str
    motes: list[int] = field(default_factory=list)


@dataclass
class Building:
    name: str
    rooms: dict[str, Room]  # room id -> Room
    floors: dict[str, str]  # floor id -> floor name

    def place_of(self, mote: int) -> Place | None:
        for room in self.rooms.values():
            if mote in room.motes:
                return Place(room.floor, room.id)
        return None

    def mote_places(self) -> dict[int, Place]:
        return {m: Place(r.floor, r.id) for r in self.rooms.values() for m in r.motes}

    def rooms_on(self, floor: str) -> list[Room]:
        return [r for r in self.rooms.values() if r.floor == floor]


@cache
def load_building(path: str = "config/rooms.yaml") -> Building:
    cfg = load_yaml(path)
    rooms: dict[str, Room] = {}
    floors: dict[str, str] = {}
    for floor in cfg["floors"]:
        floor_id = str(floor["id"])
        floors[floor_id] = floor.get("name", floor_id)
        for r in floor["rooms"]:
            rooms[r["id"]] = Room(r["id"], r.get("name", r["id"]), floor_id, list(r["motes"]))
    return Building(cfg.get("building", "building"), rooms, floors)
