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
wartet auf deine Antwort auf dem Handy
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
            friendly = s["attributes"].get("friendly_name", slug)
            name = friendly.removeprefix("Vacuum Room Scheduler ").rsplit(" ", 1)[0]
            rooms.append((slug, name))
    rooms.sort(key=lambda r: r[1].casefold())

    overview = {
        "type": "grid",
        "cards": [
            {"type": "heading", "heading": "Saugroboter", "icon": "mdi:robot-vacuum"},
            tile(
                VACUUM,
                "Stauberling",
                features=[
                    {
                        "type": "vacuum-commands",
                        "commands": ["start_pause", "stop", "return_home"],
                    }
                ],
                features_position="bottom",
                grid_options={"columns": 12},
            ),
            tile(f"sensor.{P}_status", "Status", grid_options={"columns": 12}),
            {"type": "markdown", "content": PLAN_TEMPLATE, "grid_options": {"columns": 12}},
            tile(f"switch.{P}_automation", "Automatik", tap_action={"action": "toggle"}),
            tile(f"switch.{P}_vacation_mode", "Urlaubsmodus", tap_action={"action": "toggle"}),
            tile(
                f"number.{P}_ask_after_days_without_cleaning",
                "Nachfragen nach … Tagen",
                features=[{"type": "numeric-input", "style": "buttons"}],
                features_position="inline",
                grid_options={"columns": 12},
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
    mapping = {
        "type": "grid",
        "cards": [
            {"type": "heading", "heading": "Räume vom Sauger", "icon": "mdi:map-marker-path"},
            *(
                tile(
                    s["entity_id"],
                    s["attributes"].get("friendly_name", s["entity_id"])
                    .removeprefix("Vacuum Room Scheduler ")
                    .removeprefix("Vacuum room ")
                    .removeprefix("Saugerraum "),
                    features=[{"type": "select-options"}],
                    features_position="inline",
                    grid_options={"columns": 12},
                )
                for s in segments
            ),
        ],
    }

    sections = [overview, mapping]
    for slug, name in rooms:
        cards = [
            {"type": "heading", "heading": name, "icon": "mdi:floor-plan"},
            tile(
                f"number.{P}_{slug}_interval",
                "Alle … Tage",
                features=[{"type": "numeric-input", "style": "buttons"}],
                features_position="inline",
                grid_options={"columns": 12},
            ),
            tile(
                f"select.{P}_{slug}_cleaning",
                "Reinigung",
                features=[{"type": "select-options"}],
                features_position="inline",
                grid_options={"columns": 12},
            ),
            tile(
                f"select.{P}_{slug}_when_someone_is_home",
                "Wenn jemand da ist",
                features=[{"type": "select-options"}],
                features_position="inline",
                grid_options={"columns": 12},
            ),
        ]
        for eid, label in (
            (f"sensor.{P}_{slug}_last_vacuumed", "Zuletzt gesaugt"),
            (f"sensor.{P}_{slug}_next_vacuum_due", "Nächstes Mal"),
        ):
            if eid in by_id:
                cards.append(tile(eid, label, grid_options={"columns": 6}))
        sections.append({"type": "grid", "cards": cards})

    config = {
        "title": "Saugroboter",
        "views": [
            {
                "title": "Saugroboter",
                "path": "start",
                "icon": "mdi:robot-vacuum",
                "type": "sections",
                "max_columns": 4,
                "sections": sections,
            }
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
