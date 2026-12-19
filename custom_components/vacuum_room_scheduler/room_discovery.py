"""Room discovery helpers for Vacuum Room Scheduler."""

from __future__ import annotations

from collections.abc import Mapping
import logging
import math
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er

_LOGGER = logging.getLogger(__name__)

# Attributes always checked first for a room mapping.
PREFERRED_MAPPING_KEYS = (
    "room_mapping",
    "rooms",
    "segments",
    "segment_map",
    "room_map",
)
# The fallback scan only looks at attributes whose name suggests a room map, so
# unrelated numeric dicts (consumables, statistics) are not taken for rooms.
MAPPING_KEY_HINTS = ("room", "segment", "map")


def is_room_mapping_attribute(key: Any) -> bool:
    """Return True if an attribute name suggests it holds a room mapping."""
    name = str(key).casefold()
    return any(hint in name for hint in MAPPING_KEY_HINTS)


def discover_floor_area_names(
    hass: HomeAssistant, entity_id: str
) -> tuple[set[str], str | None]:
    """Return area names on the same floor as the given entity."""
    area_entries, area_name = _discover_floor_area_entries(hass, entity_id)
    names = _collect_area_names(area_entries)

    _LOGGER.debug(
        "Resolved floor areas for entity %s: area=%s floor_id=%s names=%s",
        entity_id,
        area_name,
        _floor_id_from_area_entries(area_entries),
        sorted(names),
    )
    return names, area_name


def discover_floor_area_ids(
    hass: HomeAssistant, entity_id: str
) -> tuple[set[str], str | None]:
    """Return area ids on the same floor as the given entity."""
    area_entries, area_name = _discover_floor_area_entries(hass, entity_id)
    ids = {
        str(getattr(candidate, "id", "")).strip()
        for candidate in area_entries
        if str(getattr(candidate, "id", "")).strip()
    }
    return ids, area_name


def discover_floor_area_options(hass: HomeAssistant, entity_id: str) -> dict[str, str]:
    """Return area-id -> display label for all areas on the same floor."""
    area_entries, _ = _discover_floor_area_entries(hass, entity_id)
    options: dict[str, str] = {}
    for candidate in sorted(area_entries, key=lambda item: (item.name or "").casefold()):
        area_id = str(getattr(candidate, "id", "")).strip()
        if not area_id:
            continue
        label = (candidate.name or area_id).strip()
        aliases = [
            str(alias).strip()
            for alias in getattr(candidate, "aliases", []) or []
            if str(alias).strip()
        ]
        if aliases:
            label = f"{label} ({', '.join(aliases[:2])})"
        options[area_id] = label
    return options


def discover_assignable_areas(hass: HomeAssistant, entity_id: str) -> dict[str, str]:
    """Return area id -> name of the areas a vacuum room can be assigned to.

    Areas on the vacuum's floor; all areas when no floor is known.
    """
    area_entries, _ = _discover_floor_area_entries(hass, entity_id)
    if not area_entries:
        area_entries = list(ar.async_get(hass).areas.values())
    return {
        area.id: (area.name or area.id).strip()
        for area in sorted(area_entries, key=lambda item: (item.name or "").casefold())
        if area.id
    }


# Preset room names of vacuum apps (Dreame, Roborock, ...) and the area names
# they usually correspond to in a German or English Home Assistant setup.
VACUUM_ROOM_ALIASES: dict[str, tuple[str, ...]] = {
    "living room": ("Wohnzimmer",),
    "master bedroom": ("Schlafzimmer",),
    "bedroom": ("Schlafzimmer",),
    "secondary bedroom": ("Kinderzimmer", "Gästezimmer"),
    "kitchen": ("Küche",),
    "dining room": ("Esszimmer",),
    "bathroom": ("Bad", "Badezimmer"),
    "balcony": ("Balkon",),
    "hallway": ("Flur", "Eingang", "Diele"),
    "study": ("Arbeitszimmer", "Büro"),
    "office": ("Büro", "Arbeitszimmer"),
    "utility room": ("Hauswirtschaftsraum", "Abstellraum"),
    "closet": ("Ankleide", "Abstellkammer"),
}


def suggest_room_for_segment(
    hass: HomeAssistant, entity_id: str, vacuum_room_name: str
) -> tuple[str, str | None]:
    """Return (room name, area id) for a room reported by the vacuum.

    Prefers a same-floor area whose name or alias matches the vacuum's name or
    one of its usual translations; otherwise keeps the vacuum's name.
    """
    candidates = [
        vacuum_room_name,
        *VACUUM_ROOM_ALIASES.get(_normalize_name(vacuum_room_name), ()),
    ]
    area_reg = ar.async_get(hass)
    for candidate in candidates:
        area_id = match_room_to_floor_area(hass, entity_id, candidate)
        if area_id is None:
            continue
        area = area_reg.async_get_area(area_id)
        return (area.name if area is not None else candidate), area_id
    return vacuum_room_name, None


def match_room_to_floor_area(hass: HomeAssistant, entity_id: str, room_name: str) -> str | None:
    """Find the best matching area id for a vacuum room name."""
    area_entries, _ = _discover_floor_area_entries(hass, entity_id)
    normalized = _normalize_name(room_name)
    for candidate in area_entries:
        candidate_names = [
            candidate.name,
            *(getattr(candidate, "aliases", []) or []),
        ]
        for candidate_name in candidate_names:
            if candidate_name and _normalize_name(str(candidate_name)) == normalized:
                return str(getattr(candidate, "id", "")).strip() or None
    return None


def discover_vacuum_segment_map(hass: HomeAssistant, vacuum_entity_id: str) -> dict[str, int]:
    """Try to discover room-name to segment-id mapping from vacuum state attributes."""
    state = hass.states.get(vacuum_entity_id)
    if state is None:
        _LOGGER.debug("No state found for vacuum entity %s", vacuum_entity_id)
        return {}

    attrs = dict(state.attributes)

    for key in PREFERRED_MAPPING_KEYS:
        if key not in attrs:
            continue
        mapping = _coerce_room_mapping(attrs[key])
        if mapping:
            _LOGGER.debug(
                "Discovered room mapping for %s from attribute %s: %s",
                vacuum_entity_id,
                key,
                mapping,
            )
            return mapping

    for key, value in attrs.items():
        if key in PREFERRED_MAPPING_KEYS or not is_room_mapping_attribute(key):
            continue
        mapping = _coerce_room_mapping(value)
        if mapping:
            _LOGGER.debug(
                "Discovered room mapping for %s from fallback attribute scan: %s",
                vacuum_entity_id,
                mapping,
            )
            return mapping

    _LOGGER.debug("No room mapping discovered for vacuum entity %s", vacuum_entity_id)
    return {}


def filter_rooms_by_allowed_names(
    rooms: Mapping[str, int], allowed_names: set[str]
) -> dict[str, int]:
    """Filter room mapping by case-insensitive allowed room names."""
    if not allowed_names:
        _LOGGER.debug("No allowed names provided, returning %s rooms unchanged", len(rooms))
        return dict(rooms)

    allowed_lookup = {_normalize_name(name) for name in allowed_names if name}
    return {
        room_name: segment_id
        for room_name, segment_id in rooms.items()
        if _normalize_name(room_name) in allowed_lookup
    }


def discover_rooms_on_same_floor(
    hass: HomeAssistant, vacuum_entity_id: str
) -> tuple[dict[str, int], str | None]:
    """Discover vacuum rooms and keep only rooms on same floor as the vacuum."""
    discovered = discover_vacuum_segment_map(hass, vacuum_entity_id)
    if not discovered:
        _LOGGER.debug("No rooms discovered at all for %s", vacuum_entity_id)
        return {}, None

    allowed_names, anchor_area_name = discover_floor_area_names(hass, vacuum_entity_id)
    if not allowed_names:
        _LOGGER.debug(
            "Returning unfiltered rooms for %s because no floor filter was available",
            vacuum_entity_id,
        )
        return discovered, anchor_area_name

    filtered = filter_rooms_by_allowed_names(discovered, allowed_names)
    if not filtered:
        _LOGGER.warning(
            "No discovered room names matched the HA floor areas for %s. "
            "Returning discovered rooms unchanged.",
            vacuum_entity_id,
        )
        return discovered, anchor_area_name

    _LOGGER.debug(
        "Filtered rooms for %s using allowed names %s -> %s",
        vacuum_entity_id,
        sorted(allowed_names),
        filtered,
    )
    return filtered, anchor_area_name


def _resolve_entity_area_id(hass: HomeAssistant, entity_id: str) -> str | None:
    """Resolve area id from entity or its device."""
    entity_reg = er.async_get(hass)
    entry = entity_reg.async_get(entity_id)
    if entry is None:
        return None

    if entry.area_id:
        return entry.area_id

    if not entry.device_id:
        return None

    device_reg = dr.async_get(hass)
    device = device_reg.async_get(entry.device_id)
    if device is None:
        return None

    return device.area_id


def _discover_floor_area_entries(
    hass: HomeAssistant, entity_id: str
) -> tuple[list[Any], str | None]:
    area_id = _resolve_entity_area_id(hass, entity_id)
    if area_id is None:
        _LOGGER.debug("No area_id resolved for entity %s", entity_id)
        return [], None

    area_reg = ar.async_get(hass)
    area_entry = area_reg.async_get_area(area_id)
    if area_entry is None:
        _LOGGER.debug("No area entry resolved for area_id %s (entity %s)", area_id, entity_id)
        return [], None

    floor_id = getattr(area_entry, "floor_id", None)
    if not floor_id:
        _LOGGER.debug(
            "Area %s for entity %s has no floor_id", area_entry.name, entity_id
        )
        return [], area_entry.name

    entries: list[Any] = [
        candidate
        for candidate in area_reg.areas.values()
        if getattr(candidate, "floor_id", None) == floor_id
    ]
    return entries, area_entry.name


def _collect_area_names(area_entries: list[Any]) -> set[str]:
    names: set[str] = set()
    for candidate in area_entries:
        names.add((getattr(candidate, "name", "") or "").strip())
        for alias in getattr(candidate, "aliases", []) or []:
            names.add(str(alias).strip())
    return {name for name in names if name}


def _floor_id_from_area_entries(area_entries: list[Any]) -> str | None:
    for candidate in area_entries:
        floor_id = getattr(candidate, "floor_id", None)
        if floor_id:
            return str(floor_id)
    return None


def _coerce_room_mapping(raw_value: Any) -> dict[str, int]:
    """Convert different room-mapping shapes to room-name->segment-id."""
    mapping: dict[str, int] = {}
    _collect_room_mapping(raw_value, mapping)
    return mapping


def _collect_room_mapping(raw_value: Any, mapping: dict[str, int], depth: int = 0) -> None:
    """Recursively scan nested values for room mappings."""
    if depth > 5 or not raw_value:
        return

    if isinstance(raw_value, Mapping):
        pair = _pair_from_item(raw_value)
        if pair is not None:
            room_name, segment_id = pair
            mapping[room_name] = segment_id
            return

        if _is_mapping_candidate(raw_value):
            mapping.update(_mapping_from_dict(raw_value))
        for value in raw_value.values():
            _collect_room_mapping(value, mapping, depth + 1)
        return

    if isinstance(raw_value, (list, tuple, set)):
        mapping.update(_mapping_from_iterable(raw_value))
        for item in raw_value:
            _collect_room_mapping(item, mapping, depth + 1)
        return


def _is_mapping_candidate(raw_mapping: Mapping[Any, Any]) -> bool:
    """Return True for dicts that look like room->segment mappings."""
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
        (_as_room_name(key) is not None and _as_segment_id(value) is not None)
        or (_as_segment_id(key) is not None and _as_room_name(value) is not None)
        for key, value in raw_mapping.items()
    ):
        return False

    for key in raw_mapping.keys():
        if str(key).strip().casefold() in metadata_keys:
            return False

    return True


def _mapping_from_dict(raw_mapping: Mapping[Any, Any]) -> dict[str, int]:
    mapping: dict[str, int] = {}

    for raw_key, raw_value in raw_mapping.items():
        key_name = _as_room_name(raw_key)
        key_id = _as_segment_id(raw_key)
        value_name = _as_room_name(raw_value)
        value_id = _as_segment_id(raw_value)

        if key_name is not None and value_id is not None:
            mapping[key_name] = value_id
            continue

        if value_name is not None and key_id is not None:
            mapping[value_name] = key_id

    return mapping


def _mapping_from_iterable(raw_items: list[Any] | tuple[Any, ...] | set[Any]) -> dict[str, int]:
    mapping: dict[str, int] = {}

    for item in raw_items:
        pair = _pair_from_item(item)
        if pair is None:
            continue
        room_name, segment_id = pair
        mapping[room_name] = segment_id

    return mapping


def _pair_from_item(item: Any) -> tuple[str, int] | None:
    if isinstance(item, Mapping):
        name = _first_room_name(
            item.get("name"),
            item.get("room"),
            item.get("room_name"),
            item.get("segment_name"),
            item.get("label"),
        )
        segment_id = _first_segment_id(
            item.get("segment_id"),
            item.get("segment"),
            item.get("id"),
            item.get("room_id"),
        )
        if name is not None and segment_id is not None:
            return name, segment_id
        return None

    if isinstance(item, (list, tuple)) and len(item) >= 2:
        first_name = _as_room_name(item[0])
        first_id = _as_segment_id(item[0])
        second_name = _as_room_name(item[1])
        second_id = _as_segment_id(item[1])

        if first_name is not None and second_id is not None:
            return first_name, second_id
        if second_name is not None and first_id is not None:
            return second_name, first_id

    return None


def _first_room_name(*values: Any) -> str | None:
    for value in values:
        name = _as_room_name(value)
        if name is not None:
            return name
    return None


def _first_segment_id(*values: Any) -> int | None:
    for value in values:
        segment_id = _as_segment_id(value)
        if segment_id is not None:
            return segment_id
    return None


def _as_room_name(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    cleaned = value.strip()
    if not cleaned:
        return None
    return cleaned


def _as_segment_id(value: Any) -> int | None:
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


def _normalize_name(value: str) -> str:
    return value.strip().casefold()
