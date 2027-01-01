"""Shared fixtures for Vacuum Room Scheduler tests."""

pytest_plugins = "pytest_homeassistant_custom_component"

import pytest


@pytest.fixture(autouse=True)
def ask_right_away(monkeypatch, request):
    """Most tests expect a due room to be asked about at once.

    Tests marked ``ask_delay`` keep the real default (ask after a few days).
    """
    if request.node.get_closest_marker("ask_delay") is None:
        monkeypatch.setattr(
            "custom_components.vacuum_room_scheduler.DEFAULT_ASK_AFTER_DAYS", 0
        )


@pytest.fixture(autouse=True)
def no_quiet_hours(monkeypatch):
    """Tests run at any time of day: no quiet hours unless a test sets them."""
    monkeypatch.setattr(
        "custom_components.vacuum_room_scheduler.DEFAULT_QUIET_START", "00:00:00"
    )
    monkeypatch.setattr(
        "custom_components.vacuum_room_scheduler.DEFAULT_QUIET_END", "00:00:00"
    )


def pytest_configure(config):
    config.addinivalue_line("markers", "ask_delay: keep the default ask-after delay")
