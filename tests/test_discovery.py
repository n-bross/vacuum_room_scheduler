"""Tests for room discovery helpers and the debug script."""

from __future__ import annotations

import importlib.util
import math
from pathlib import Path
import sys

from custom_components.vacuum_room_scheduler.room_discovery import (
    _as_segment_id,
    _coerce_room_mapping,
)

SCRIPT = Path(__file__).parents[1] / "scripts" / "discover_rooms_debug.py"
spec = importlib.util.spec_from_file_location("discover_rooms_debug", SCRIPT)
debug = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = debug
spec.loader.exec_module(debug)


def test_segment_id_rejects_fractions_and_infinity() -> None:
    for parse in (_as_segment_id, debug.as_segment_id):
        assert parse(16) == 16
        assert parse("16") == 16
        assert parse(16.0) == 16
        assert parse(2.9) is None
        assert parse(math.inf) is None
        assert parse("2.9") is None
        assert parse(True) is None


def test_id_to_name_maps_are_accepted() -> None:
    assert _coerce_room_mapping({"16": "Kitchen", "17": "Hall"}) == {
        "Kitchen": 16,
        "Hall": 17,
    }
    assert debug.coerce_room_mapping({"16": "Kitchen"}) == {"Kitchen": 16}


def test_debug_ignores_unrelated_numeric_attributes() -> None:
    state = {"attributes": {"consumables": {"main_brush_hours": 120}}}
    assert debug.discover_room_segments(state) == {}
    state["attributes"]["room_list"] = {"16": "Kitchen"}
    assert debug.discover_room_segments(state) == {"Kitchen": 16}


def test_debug_finds_nested_restore_state() -> None:
    restore = {
        "data": [
            {"state": {"entity_id": "vacuum.robot", "state": "docked"}, "extra_data": None}
        ]
    }
    assert debug.find_state(restore, "vacuum.robot")["state"] == "docked"


def test_debug_api_url_policy() -> None:
    assert debug.is_allowed_api_url("http://127.0.0.1:8123")
    assert debug.is_allowed_api_url("http://localhost:8123")
    assert debug.is_allowed_api_url("https://ha.example:8123")
    assert not debug.is_allowed_api_url("http://192.168.1.5:8123")
    assert not debug.is_allowed_api_url("ftp://127.0.0.1")


def test_debug_missing_state_file_fails(tmp_path, monkeypatch, capsys) -> None:
    monkeypatch.setattr(
        "sys.argv",
        [
            "x",
            "--ha-config",
            str(tmp_path),
            "--vacuum",
            "vacuum.robot",
            "--state-file",
            str(tmp_path / "missing.json"),
        ],
    )
    assert debug.main() == 2
    assert "not found" in capsys.readouterr().err
