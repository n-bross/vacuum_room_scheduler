#!/usr/bin/env python3
"""Debug room discovery against Home Assistant storage files.

Usage:
  python3 scripts/discover_rooms_debug.py \
    --ha-config /path/to/homeassistant/config \
    --vacuum vacuum.my_robot

Optional:
  --state-file /path/to/exported_state.json
  --token <long-lived access token>   (or env HA_TOKEN) to read the live state
  --api-url https://ha.example:8123   (default http://127.0.0.1:8123)

The script reads:
  - .storage/core.area_registry
  - .storage/core.floor_registry
  - .storage/core.entity_registry
  - .storage/core.device_registry
  - the vacuum state from --state-file, else the live API (only when a token
    is given explicitly), else .storage/core.restore_state

Stored sessions in .storage/auth are never used. The live API requires HTTPS
unless the URL points at this machine (loopback).

It prints:
  - the vacuum area/floor
  - all areas on the same floor
  - the room->segment map found on the vacuum
  - the final filtered room list
"""

from __future__ import annotations

import argparse
import ipaddress
import json
import math
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any


PREFERRED_MAPPING_KEYS = ("room_mapping", "rooms", "segments", "segment_map", "room_map")
MAPPING_KEY_HINTS = ("room", "segment", "map")


def is_room_mapping_attribute(key: Any) -> bool:
    name = str(key).casefold()
    return any(hint in name for hint in MAPPING_KEY_HINTS)


@dataclass
class AreaEntry:
    area_id: str
    name: str
    floor_id: str | None
    aliases: list[str]


def main() -> int:
    args = parse_args()
    storage = Path(args.ha_config) / ".storage"

    area_registry = load_storage_json(storage / "core.area_registry")
    floor_registry = load_storage_json(storage / "core.floor_registry")
    entity_registry = load_storage_json(storage / "core.entity_registry")
    device_registry = load_storage_json(storage / "core.device_registry")
    vacuum_entity = args.vacuum
    token = args.token or os.environ.get("HA_TOKEN")

    if args.state_file:
        state_path = Path(args.state_file)
        if not state_path.is_file():
            print(f"ERROR: --state-file not found: {state_path}", file=sys.stderr)
            return 2
        state_source: Any = load_storage_json(state_path)
        source_label = f"file:{state_path}"
    else:
        restore_path = storage / "core.restore_state"
        state_source = load_storage_json(restore_path)
        source_label = f"storage:{restore_path}"
        if token:
            if not is_allowed_api_url(args.api_url):
                print(
                    "ERROR: --api-url must use https:// unless it points at "
                    "localhost/loopback.",
                    file=sys.stderr,
                )
                return 2
            live_state = load_live_state(args.api_url, token, vacuum_entity)
            if live_state is not None:
                state_source = live_state
                source_label = f"api:{args.api_url}"

    area_entries = parse_area_registry(area_registry)
    floor_names = parse_floor_registry(floor_registry)

    vacuum_state = find_state(state_source, vacuum_entity)
    if vacuum_state is None:
        print(f"ERROR: no state found for {vacuum_entity}")
        return 2

    print(f"State source: {source_label}")

    vacuum_area_id = resolve_entity_area_id(
        entity_registry, device_registry, vacuum_entity
    )
    vacuum_area = area_entries.get(vacuum_area_id or "")
    if vacuum_area is None:
        print(f"Vacuum entity: {vacuum_entity}")
        print("Vacuum area: <unknown>")
    else:
        floor_name = floor_names.get(vacuum_area.floor_id or "", "<none>")
        print(f"Vacuum entity: {vacuum_entity}")
        print(f"Vacuum area: {vacuum_area.name} (floor: {floor_name})")

    segments = discover_room_segments(vacuum_state)
    print()
    print("Room mapping found on vacuum:")
    if segments:
        for room_name, segment_id in sorted(segments.items()):
            print(f"  - {room_name}: segment {segment_id}")
    else:
        print("  <none>")

    same_floor_areas = []
    if vacuum_area and vacuum_area.floor_id:
        same_floor_areas = [
            area
            for area in area_entries.values()
            if area.floor_id == vacuum_area.floor_id
        ]

    print()
    print("Areas on the same floor:")
    if same_floor_areas:
        for area in sorted(same_floor_areas, key=lambda item: item.name.casefold()):
            aliases = f" aliases: {', '.join(area.aliases)}" if area.aliases else ""
            print(
                f"  - {area.name} (area_id: {area.area_id}, floor_id: {area.floor_id})"
                f"{aliases}"
            )
    else:
        print("  <none>")

    print()
    print("Filtered rooms:")
    if same_floor_areas:
        allowed = {
            normalize_name(name)
            for area in same_floor_areas
            for name in [area.name, *area.aliases]
            if name
        }
        filtered = {
            room_name: segment_id
            for room_name, segment_id in segments.items()
            if normalize_name(room_name) in allowed
        }
        if not filtered and segments:
            print("  ! No exact room-name matches on this floor; showing discovered rooms")
            filtered = dict(segments)
    else:
        filtered = dict(segments)

    if filtered:
        for room_name, segment_id in sorted(filtered.items()):
            print(f"  - {room_name}: segment {segment_id}")
    else:
        print("  <none>")

    unmatched = sorted(set(segments) - set(filtered))
    if unmatched:
        print()
        print("Unmatched discovered room names:")
        for name in unmatched:
            print(f"  - {name}")

    return 0


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("--ha-config", required=True, help="Home Assistant config dir")
    parser.add_argument("--vacuum", required=True, help="Vacuum entity_id")
    parser.add_argument(
        "--api-url",
        default="http://127.0.0.1:8123",
        help="Home Assistant base URL for the live API",
    )
    parser.add_argument(
        "--token",
        help="Long-lived access token for the live API (default: env HA_TOKEN)",
    )
    parser.add_argument(
        "--state-file",
        help="Optional JSON file with state export for testing",
    )
    return parser.parse_args()


def load_storage_json(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    with path.open("r", encoding="utf-8") as handle:
        return json.load(handle)


def parse_area_registry(data: dict[str, Any]) -> dict[str, AreaEntry]:
    areas: dict[str, AreaEntry] = {}
    raw_areas = data.get("data", {}).get("areas", [])
    for area in raw_areas:
        if not isinstance(area, dict):
            continue
        area_id = str(area.get("id", "")).strip()
        name = str(area.get("name", "")).strip()
        floor_id = area.get("floor_id")
        floor_id = str(floor_id).strip() if floor_id not in (None, "") else None
        if area_id and name:
            aliases = [
                str(alias).strip()
                for alias in area.get("aliases", [])
                if str(alias).strip()
            ]
            areas[area_id] = AreaEntry(
                area_id=area_id, name=name, floor_id=floor_id, aliases=aliases
            )
    return areas


def parse_floor_registry(data: dict[str, Any]) -> dict[str, str]:
    floors: dict[str, str] = {}
    raw_floors = data.get("data", {}).get("floors", [])
    for floor in raw_floors:
        if not isinstance(floor, dict):
            continue
        floor_id = str(floor.get("floor_id", "")).strip()
        name = str(floor.get("name", "")).strip()
        if floor_id and name:
            floors[floor_id] = name
    return floors


def resolve_entity_area_id(
    entity_registry: dict[str, Any],
    device_registry: dict[str, Any],
    entity_id: str,
) -> str | None:
    entities = entity_registry.get("data", {}).get("entities", [])
    for entity in entities:
        if not isinstance(entity, dict):
            continue
        if entity.get("entity_id") != entity_id:
            continue
        area_id = entity.get("area_id")
        if area_id:
            return str(area_id)
        device_id = entity.get("device_id")
        if not device_id:
            return None
        return resolve_device_area_id(device_registry, str(device_id))
    return None


def resolve_device_area_id(device_registry: dict[str, Any], device_id: str) -> str | None:
    devices = device_registry.get("data", {}).get("devices", [])
    for device in devices:
        if not isinstance(device, dict):
            continue
        if device.get("id") != device_id:
            continue
        area_id = device.get("area_id")
        if area_id:
            return str(area_id)
    return None


def find_state(state_source: Any, entity_id: str) -> dict[str, Any] | None:
    if isinstance(state_source, dict) and state_source.get("entity_id") == entity_id:
        return state_source

    data = state_source.get("data", state_source) if isinstance(state_source, dict) else state_source

    states = data.get("states") if isinstance(data, dict) else None
    if isinstance(states, dict):
        state = states.get(entity_id)
        if isinstance(state, dict):
            return state

    if isinstance(data, list):
        for item in data:
            if not isinstance(item, dict):
                continue
            if item.get("entity_id") == entity_id:
                return item
            # core.restore_state: [{"state": {"entity_id": ..., ...}, ...}]
            nested = item.get("state")
            if isinstance(nested, dict) and nested.get("entity_id") == entity_id:
                return nested

    for key in ("states", "state"):
        candidate = data.get(key) if isinstance(data, dict) else None
        if isinstance(candidate, list):
            for item in candidate:
                if isinstance(item, dict) and item.get("entity_id") == entity_id:
                    return item

    return None


def discover_room_segments(vacuum_state: dict[str, Any]) -> dict[str, int]:
    attrs = vacuum_state.get("attributes", {})
    if not isinstance(attrs, dict):
        return {}

    for key in PREFERRED_MAPPING_KEYS:
        value = attrs.get(key)
        mapping = coerce_room_mapping(value)
        if mapping:
            return mapping

    # Only scan attributes whose name suggests a room map, so unrelated numeric
    # dicts (consumables, statistics) are not reported as rooms.
    for key, value in attrs.items():
        if key in PREFERRED_MAPPING_KEYS or not is_room_mapping_attribute(key):
            continue
        mapping = coerce_room_mapping(value)
        if mapping:
            return mapping

    return {}


def coerce_room_mapping(raw_value: Any) -> dict[str, int]:
    mapping: dict[str, int] = {}
    collect_room_mapping(raw_value, mapping)
    return mapping


def collect_room_mapping(raw_value: Any, mapping: dict[str, int], depth: int = 0) -> None:
    if depth > 5 or not raw_value:
        return
    if isinstance(raw_value, dict):
        pair = pair_from_item(raw_value)
        if pair is not None:
            room_name, segment_id = pair
            mapping[room_name] = segment_id
            return

        if is_mapping_candidate(raw_value):
            mapping.update(mapping_from_dict(raw_value))
        for value in raw_value.values():
            collect_room_mapping(value, mapping, depth + 1)
        return
    if isinstance(raw_value, (list, tuple, set)):
        mapping.update(mapping_from_iterable(raw_value))
        for item in raw_value:
            collect_room_mapping(item, mapping, depth + 1)
        return


def is_mapping_candidate(raw_mapping: dict[Any, Any]) -> bool:
    metadata_keys = {
        "id",
        "name",
        "room",
        "room_name",
        "segment",
        "segment_id",
        "segment_name",
        "label",
        "icon",
        "date",
        "index",
        "custom_name",
        "floor_id",
        "entity_id",
        "state",
        "type",
        "selected_map_id",
        "selected_map_index",
    }
    # Accept name -> id as well as id -> name maps such as {"16": "Kitchen"}.
    if not any(
        (as_room_name(key) is not None and as_segment_id(value) is not None)
        or (as_segment_id(key) is not None and as_room_name(value) is not None)
        for key, value in raw_mapping.items()
    ):
        return False
    for key in raw_mapping.keys():
        if str(key).strip().casefold() in metadata_keys:
            return False
    return True


def is_allowed_api_url(api_url: str) -> bool:
    """Allow HTTPS anywhere, plain HTTP only for loopback hosts."""
    parsed = urllib.parse.urlparse(api_url)
    if parsed.scheme == "https" and parsed.hostname:
        return True
    if parsed.scheme != "http" or not parsed.hostname:
        return False
    if parsed.hostname == "localhost":
        return True
    try:
        return ipaddress.ip_address(parsed.hostname).is_loopback
    except ValueError:
        return False


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Refuse redirects so the bearer token never leaves the configured server."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D102
        return None


def load_live_state(api_url: str, token: str, entity_id: str) -> dict[str, Any] | None:
    """Fetch the entity state from the live API, or None with a diagnostic."""
    quoted_entity = urllib.parse.quote(entity_id, safe=".")
    url = f"{api_url.rstrip('/')}/api/states/{quoted_entity}"
    request = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}"})
    opener = urllib.request.build_opener(_NoRedirectHandler)

    def fail(reason: str) -> None:
        print(
            f"WARNING: live API lookup failed ({reason}); using saved state.",
            file=sys.stderr,
        )

    try:
        with opener.open(request, timeout=10) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as err:
        if 300 <= err.code < 400:
            fail(f"HTTP {err.code} redirect refused")
        elif err.code in (401, 403):
            fail(f"HTTP {err.code}, check the access token")
        else:
            fail(f"HTTP {err.code}")
        return None
    except (urllib.error.URLError, TimeoutError, OSError) as err:
        fail(f"connection error: {getattr(err, 'reason', err)}")
        return None
    except (UnicodeDecodeError, json.JSONDecodeError):
        fail("response was not valid JSON")
        return None

    if not isinstance(payload, dict) or payload.get("entity_id") != entity_id:
        fail("unexpected response shape")
        return None
    return payload


def mapping_from_dict(raw_mapping: dict[Any, Any]) -> dict[str, int]:
    mapping: dict[str, int] = {}
    for raw_key, raw_value in raw_mapping.items():
        key_name = as_room_name(raw_key)
        key_id = as_segment_id(raw_key)
        value_name = as_room_name(raw_value)
        value_id = as_segment_id(raw_value)
        if key_name is not None and value_id is not None:
            mapping[key_name] = value_id
            continue
        if value_name is not None and key_id is not None:
            mapping[value_name] = key_id
    return mapping


def mapping_from_iterable(raw_items: list[Any] | tuple[Any, ...] | set[Any]) -> dict[str, int]:
    mapping: dict[str, int] = {}
    for item in raw_items:
        pair = pair_from_item(item)
        if pair is not None:
            room_name, segment_id = pair
            mapping[room_name] = segment_id
    return mapping


def pair_from_item(item: Any) -> tuple[str, int] | None:
    if isinstance(item, dict):
        name = first_room_name(
            item.get("name"),
            item.get("room"),
            item.get("room_name"),
            item.get("segment_name"),
            item.get("label"),
        )
        segment_id = first_segment_id(
            item.get("segment_id"),
            item.get("segment"),
            item.get("id"),
            item.get("room_id"),
        )
        if name is not None and segment_id is not None:
            return name, segment_id
        return None

    if isinstance(item, (list, tuple)) and len(item) >= 2:
        first_name = as_room_name(item[0])
        first_id = as_segment_id(item[0])
        second_name = as_room_name(item[1])
        second_id = as_segment_id(item[1])
        if first_name is not None and second_id is not None:
            return first_name, second_id
        if second_name is not None and first_id is not None:
            return second_name, first_id

    return None


def first_room_name(*values: Any) -> str | None:
    for value in values:
        name = as_room_name(value)
        if name is not None:
            return name
    return None


def first_segment_id(*values: Any) -> int | None:
    for value in values:
        segment_id = as_segment_id(value)
        if segment_id is not None:
            return segment_id
    return None


def as_room_name(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    cleaned = value.strip()
    return cleaned or None


def as_segment_id(value: Any) -> int | None:
    """Return a non-negative integer segment id, rejecting fractions and junk."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        segment_id = value
    elif isinstance(value, float):
        if not math.isfinite(value) or not value.is_integer():
            return None
        segment_id = int(value)
    elif isinstance(value, str):
        cleaned = value.strip()
        if not (cleaned.isascii() and cleaned.isdigit()):
            return None
        segment_id = int(cleaned)
    else:
        return None
    if segment_id < 0:
        return None
    return segment_id


def normalize_name(value: str) -> str:
    return value.strip().casefold()


if __name__ == "__main__":
    raise SystemExit(main())
