"""Create/update a "Saugroboter" dashboard via the HA websocket API (stdlib only).

Re-run after "Synchronize rooms" so new rooms get their section.
Usage (HA SSH add-on): SUPERVISOR_TOKEN=... VACUUM_ENTITY_ID=vacuum.x python3 make_dashboard.py

Runs inside the HA SSH add-on: SUPERVISOR_TOKEN in the environment, talks to
ws://supervisor/core/websocket.
"""

import base64
import json
import os
import socket
import struct
import sys

TOKEN = os.environ["SUPERVISOR_TOKEN"]
HOST = "supervisor"
URL_PATH = "dashboard-saugroboter"
P = "vacuum_room_scheduler"
VACUUM = os.environ.get("VACUUM_ENTITY_ID", "vacuum.stauberling")


class WS:
    def __init__(self) -> None:
        self.sock = socket.create_connection((HOST, 80), timeout=30)
        key = base64.b64encode(os.urandom(16)).decode()
        self.sock.sendall(
            (
                "GET /core/websocket HTTP/1.1\r\n"
                f"Host: {HOST}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n"
                f"Authorization: Bearer {TOKEN}\r\n\r\n"
            ).encode()
        )
        resp = b""
        while b"\r\n\r\n" not in resp:
            resp += self.sock.recv(1)
        if b" 101 " not in resp.split(b"\r\n")[0]:
            sys.exit(f"handshake failed: {resp[:200]!r}")
        self.next_id = 1

    def _recv_exact(self, n: int) -> bytes:
        buf = b""
        while len(buf) < n:
            chunk = self.sock.recv(n - len(buf))
            if not chunk:
                raise ConnectionError("closed")
            buf += chunk
        return buf

    def recv(self) -> dict:
        data = b""
        while True:
            b1, b2 = self._recv_exact(2)
            length = b2 & 0x7F
            if length == 126:
                length = struct.unpack(">H", self._recv_exact(2))[0]
            elif length == 127:
                length = struct.unpack(">Q", self._recv_exact(8))[0]
            data += self._recv_exact(length)
            if b1 & 0x80:
                return json.loads(data)

    def send(self, payload: dict) -> None:
        raw = json.dumps(payload).encode()
        mask = os.urandom(4)
        header = bytes([0x81])
        n = len(raw)
        if n < 126:
            header += bytes([0x80 | n])
        elif n < 65536:
            header += bytes([0x80 | 126]) + struct.pack(">H", n)
        else:
            header += bytes([0x80 | 127]) + struct.pack(">Q", n)
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(raw))
        self.sock.sendall(header + mask + masked)

    def call(self, msg_type: str, **data) -> dict:
        msg_id = self.next_id
        self.next_id += 1
        self.send({"id": msg_id, "type": msg_type, **data})
        while True:
            msg = self.recv()
            if msg.get("id") == msg_id:
                return msg


# German explanation of the plan: which room, vacuum and/or mop, what and when.
PLAN_TEMPLATE = """{%- macro zeit(iso) -%}
{%- set t = as_local(as_datetime(iso)) -%}
{%- set d = (t.date() - now().date()).days -%}
{%- if t <= now() + timedelta(minutes=1) -%}jetzt
{%- else -%}{{ ('heute' if d == 0 else 'morgen' if d == 1 else 'am ' ~ t.strftime('%d.%m.')) ~ ' um ' ~ t.strftime('%H:%M') }}
{%- endif -%}
{%- endmacro -%}
{%- set s = 'sensor.vacuum_room_scheduler_next_step' -%}
{%- set plan = state_attr(s, 'plan') or [] -%}
{%- if not is_state('switch.vacuum_room_scheduler_automation', 'on') -%}
Die Automatik ist aus, es wird nichts geplant.
{%- elif plan | length == 0 -%}
Keine Räume geplant.
{%- else -%}
**Was als Nächstes passiert**
{% for p in plan %}
{%- set m = p.modes | join(' + ') | replace('vacuum', 'Saugen') | replace('mop', 'Wischen') %}
- **{{ p.room }}** ({{ m }}): {% if p.action == 'clean' -%}
startet {{ zeit(p.at) }}
{%- elif p.action == 'ask' -%}
fragt {{ zeit(p.at) }} auf dem Handy nach, weil schon länger immer jemand da war
{%- elif p.action == 'answer' -%}
wartet auf deine Antwort auf dem Handy{% if p.at %}, fragt sonst {{ zeit(p.at) }} nochmal{% endif %}
{%- elif p.action == 'wait_home' and p.ask_at -%}
fällig, reinigt sobald niemand da ist. Ist {{ zeit(p.ask_at) }} immer noch jemand da, fragt er auf dem Handy nach
{%- elif p.action == 'wait_home' -%}
fällig, reinigt sobald niemand da ist
{%- else -%}
wieder fällig {{ zeit(p.at) }}
{%- endif %}
{%- endfor %}

<small>Gereinigt und gefragt wird nur zwischen {{ state_attr(s, 'window_start') }} und {{ state_attr(s, 'window_end') }} Uhr. Gerade ist {{ 'jemand' if state_attr(s, 'someone_home') else 'niemand' }} da.</small>
{%- endif -%}"""


ROOM_ICONS = {
    "küche": "mdi:countertop-outline",
    "wohnzimmer": "mdi:sofa-outline",
    "schlafzimmer": "mdi:bed-outline",
    "eingang": "mdi:door",
    "flur": "mdi:door",
    "bad": "mdi:shower",
    "badezimmer": "mdi:shower",
    "büro": "mdi:desk",
    "arbeitszimmer": "mdi:desk",
    "kinderzimmer": "mdi:teddy-bear",
    "balkon": "mdi:balcony",
}


WEEKDAYS = [('monday', 'Montag'), ('tuesday', 'Dienstag'), ('wednesday', 'Mittwoch'), ('thursday', 'Donnerstag'), ('friday', 'Freitag'), ('saturday', 'Samstag'), ('sunday', 'Sonntag')]


def room_icon(name: str) -> str:
    return ROOM_ICONS.get(name.casefold(), "mdi:floor-plan")


def tile(entity: str, name: str | None = None, **extra) -> dict:
    card = {"type": "tile", "entity": entity}
    if name:
        card["name"] = name
    card.update(extra)
    return card


def main() -> None:
    ws = WS()
    assert ws.recv()["type"] == "auth_required"
    ws.send({"type": "auth", "access_token": TOKEN})
    assert ws.recv()["type"] == "auth_ok", "auth failed"

    states = ws.call("get_states")["result"]
    by_id = {s["entity_id"]: s for s in states}
    rooms = []  # (slug, display name)
    for s in states:
        eid = s["entity_id"]
        if eid.startswith(f"number.{P}_") and eid.endswith("_interval"):
            slug = eid[len(f"number.{P}_") : -len("_interval")]
            if slug == "all_rooms":
                continue
            friendly = s["attributes"].get("friendly_name", slug)
            name = friendly.removeprefix("Vacuum Room Scheduler ").rsplit(" ", 1)[0]
            rooms.append((slug, name))
    rooms.sort(key=lambda r: r[1].casefold())

    # Which smart-home room each room of the vacuum's map is.
    segments = sorted(
        (
            s
            for s in states
            if s["entity_id"].startswith(f"select.{P}_")
            and "segment_id" in s["attributes"]
            and s["state"] != "unavailable"
        ),
        key=lambda s: s["attributes"]["segment_id"],
    )
    def control(entity: str, name: str) -> dict:
        """A number with -/+ or a select with its options, full width."""
        feature = (
            {"type": "numeric-input", "style": "buttons"}
            if entity.startswith("number.")
            else {"type": "select-options"}
        )
        return tile(
            entity,
            name,
            features=[feature],
            features_position="inline",
            grid_options={"columns": 12},
        )

    def settings(prefix: str) -> list[dict]:
        """The four settings, for all rooms (prefix all_rooms) or one room."""
        return [
            control(f"number.{P}_{prefix}_interval", "Alle … Tage"),
            control(f"select.{P}_{prefix}_cleaning", "Reinigung"),
            control(f"select.{P}_{prefix}_when_someone_is_home", "Wenn jemand da ist"),
            control(f"number.{P}_{prefix}_ask_after_days", "Nachfragen nach … Tagen"),
        ]

    settings_path = f"/{URL_PATH}/einstellungen"

    # --- Overview: what happens, the robot, two switches, the rooms. ---
    overview = [
        {
            "type": "grid",
            "column_span": 2,
            "cards": [
                {
                    "type": "heading",
                    "heading": "Saugroboter",
                    "icon": "mdi:robot-vacuum",
                    "badges": [{"type": "entity", "entity": f"sensor.{P}_status", "show_state": True}],
                },
                tile(
                    VACUUM,
                    "Stauberling",
                    features=[
                        {"type": "vacuum-commands", "commands": ["start_pause", "stop", "return_home"]}
                    ],
                    features_position="bottom",
                    grid_options={"columns": 12},
                ),
                {"type": "markdown", "content": PLAN_TEMPLATE, "grid_options": {"columns": 12}},
            ],
        },
        {
            "type": "grid",
            "cards": [
                {"type": "heading", "heading": "Steuerung", "heading_style": "subtitle"},
                tile(f"switch.{P}_automation", "Automatik", tap_action={"action": "toggle"},
                     grid_options={"columns": 6}),
                tile(f"switch.{P}_vacation_mode", "Urlaub", tap_action={"action": "toggle"},
                     grid_options={"columns": 6}),
                {"type": "heading", "heading": "Räume", "heading_style": "subtitle"},
                *(
                    tile(
                        f"sensor.{P}_{slug}_next_vacuum_due",
                        name,
                        icon=room_icon(name),
                        state_content=["state"],
                        tap_action={"action": "navigate", "navigation_path": settings_path},
                        grid_options={"columns": 6},
                    )
                    for slug, name in rooms
                    if f"sensor.{P}_{slug}_next_vacuum_due" in by_id
                ),
                {
                    "type": "button",
                    "name": "Einstellungen",
                    "icon": "mdi:cog-outline",
                    "show_state": False,
                    "tap_action": {"action": "navigate", "navigation_path": settings_path},
                    "grid_options": {"columns": 12, "rows": 1},
                },
            ],
        },
    ]

    # --- Settings (sub view): for all rooms, the exceptions, the map. ---
    settings_sections = [
        {
            "type": "grid",
            "cards": [
                {"type": "heading", "heading": "Für alle Räume", "icon": "mdi:home-outline"},
                *settings("all_rooms"),
            ],
        }
    ,
        {
            "type": "grid",
            "cards": [
                {"type": "heading", "heading": "Wann er saugen darf", "icon": "mdi:clock-outline"},
                {
                    "type": "entities",
                    "entities": [
                        {"entity": f"time.{P}_cleaning_from", "name": "Frühestens ab"},
                        {"entity": f"time.{P}_cleaning_until", "name": "Spätestens bis"},
                    ],
                },
                {"type": "heading", "heading": "Ruhezeit (nichts, auch kein Absaugen)", "heading_style": "subtitle"},
                {
                    "type": "entities",
                    "entities": [
                        {"entity": f"time.{P}_quiet_hours_from", "name": "Ab"},
                        {"entity": f"time.{P}_quiet_hours_until", "name": "Bis"},
                    ],
                },
                {"type": "heading", "heading": "Ruhetage", "heading_style": "subtitle"},
                {
                    "type": "entities",
                    "entities": [
                        {"entity": f"switch.{P}_no_cleaning_on_{day}", "name": name}
                        for day, name in WEEKDAYS
                    ],
                },
            ],
        },
    ]
    for slug, name in rooms:
        own = f"switch.{P}_{slug}_own_settings"
        shown = [{"condition": "state", "entity": own, "state": "on"}]
        settings_sections.append(
            {
                "type": "grid",
                "cards": [
                    {"type": "heading", "heading": name, "icon": room_icon(name)},
                    control(f"select.{P}_{slug}_door", "Tür dorthin"),
                    tile(own, "Eigene Einstellungen", tap_action={"action": "toggle"},
                         grid_options={"columns": 12}),
                    *({**card, "visibility": shown} for card in settings(slug)),
                ],
            }
        )
    settings_sections.append(
        {
            "type": "grid",
            "cards": [
                {"type": "heading", "heading": "Räume vom Sauger", "icon": "mdi:map-marker-path"},
                *(
                    control(
                        s["entity_id"],
                        s["attributes"].get("friendly_name", s["entity_id"])
                        .removeprefix("Vacuum Room Scheduler ")
                        .removeprefix("Vacuum room ")
                        .removeprefix("Saugerraum "),
                    )
                    for s in segments
                ),
                tile(
                    f"button.{P}_synchronize_rooms",
                    "Räume synchronisieren",
                    tap_action={
                        "action": "perform-action",
                        "perform_action": "button.press",
                        "target": {"entity_id": f"button.{P}_synchronize_rooms"},
                    },
                    grid_options={"columns": 12},
                ),
            ],
        }
    )

    config = {
        "title": "Saugroboter",
        "views": [
            {
                "title": "Saugroboter",
                "path": "start",
                "icon": "mdi:robot-vacuum",
                "type": "sections",
                "max_columns": 3,
                "sections": overview,
            },
            {
                "title": "Einstellungen",
                "path": "einstellungen",
                "icon": "mdi:cog-outline",
                "type": "sections",
                "subview": True,
                "back_path": f"/{URL_PATH}/start",
                "max_columns": 4,
                "sections": settings_sections,
            },
        ],
    }

    dashboards = ws.call("lovelace/dashboards/list")["result"]
    if not any(d.get("url_path") == URL_PATH for d in dashboards):
        res = ws.call(
            "lovelace/dashboards/create",
            url_path=URL_PATH,
            title="Saugroboter",
            icon="mdi:robot-vacuum",
            show_in_sidebar=True,
            require_admin=False,
            mode="storage",
        )
        print("create:", res.get("success"), res.get("error"))
    res = ws.call("lovelace/config/save", url_path=URL_PATH, config=config)
    print("save:", res.get("success"), res.get("error"))
    print("rooms:", rooms)


main()
