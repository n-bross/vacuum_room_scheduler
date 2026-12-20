# Vacuum Room Scheduler

Home Assistant custom integration (`vacuum_room_scheduler`) that tracks room cleaning age, only starts cleaning when nobody is home, and uses TTS prompts for overdue rooms.

## Features (English)

- Tracks last vacuumed and last mopped timestamps per room (persistent storage across restarts)
- Uses room + segment mapping (e.g. Kitchen -> segment 16)
- Exposes per-room timestamp sensors for last vacuumed and last mopped
- Exposes per-room next-due sensors for vacuum and mop
- Watches the vacuum state in the background so external cleaning runs also update the timestamps
- Lets you configure separate vacuum and mop intervals plus prompt cooldown in the UI
- Can auto-discover rooms from Home Assistant and filter to the same floor as the vacuum
- Checks a presence `binary_sensor` before any vacuum start
- Automatically cleans overdue room tasks (vacuum/mop) only when nobody is home
- If people are home and a task is overdue, sends a TTS prompt with response options
- Handles responses like:
  - `jetzt` / `now`
  - `in 2 Stunden` / `in 2 hours`
  - `in 3 Tagen` / `in 3 days`
- Sends a reminder TTS about 10 minutes before a scheduled clean
- Supports preferred cleaning time window (for example 09:00-17:00)

### Controls (English)

The integration device gets these entities, so everything can be changed with one tap:

- `switch.…_automation`: turns automatic cleaning on/off. Off also drops pending schedules and stops prompts; finished runs are still recorded.
- `switch.…_vacation_mode`: every interval ×3 (at least 7 days), no TTS prompts.
- `select.…_<room>_when_someone_is_home`: per room what happens when the room is due while someone is home:
  - **Ask on the phone** (default): sends a notification with "Yes, now" / "No" buttons (Home Assistant companion app, needs the notify service below). "Yes" starts the room right away, "No" leaves it until the next question (after the prompt cooldown) or until nobody is home. Without a notify service it asks by voice (TTS) as before.
  - **Wait until nobody is home**: no question, cleans once everybody has left.
  - **Clean anyway**: cleans even while someone is home.

  When nobody is home, due rooms are always cleaned automatically (within the time window). Questions are only sent within the time window and only when the room is overdue by its interval; an open question disappears from the phone once the room gets cleaned.
- `number.…_<room>_interval`: per room every how many days (1-30) it is cleaned, vacuum and mop together. Defaults to the vacuum interval from the settings.
- `select.…_<room>_cleaning`: per room vacuum and mop (default), vacuum only, mop only, or off. If the vacuum has a `select.<vacuum>_cleaning_mode` entity (e.g. Dreame), it is switched to the matching mode before each start.
- `button.…_synchronize_rooms`: takes over rooms that are new on the vacuum's map (named after the matching Home Assistant area when possible, e.g. "Master Bedroom" -> "Schlafzimmer"). Rooms that are no longer on the map are reported and skipped until they are back.
- **All rooms + exceptions:** `number.…_all_rooms_interval`, `select.…_all_rooms_cleaning`, `select.…_all_rooms_when_someone_is_home` and `number.…_all_rooms_ask_after_days` apply to every room. `switch.…_<room>_own_settings` gives one room its own values (changing any of its controls turns it on); off, it follows all rooms again. Existing per-room values are migrated: the most common value becomes the setting for all rooms, rooms that differ keep theirs.
- Service `vacuum_room_scheduler.clean_room` (`room: Küche`): cleans one room right away (optional `repeats`) with its cleaning setting, regardless of presence and time window, and credits the run. Handy behind a script for Siri shortcuts ("Küche sauber machen").
- **Voice commands** (Settings → Devices & services → Vacuum Room Scheduler → *Add voice command*): name, rooms (empty = every room) and passes (1–3). Each one becomes a button with exactly that name and no device prefix, so through the HomeKit bridge Siri can press it ("Hey Siri, Küche sauber machen"). One command per room plus "Clean everything" are created once; change or delete them like any sub entry. There is also a "Send <vacuum> home" button.
- `time.…_cleaning_from` / `time.…_cleaning_until` set the time window (also night rest), `switch.…_no_cleaning_on_<weekday>` makes a weekday a quiet day. Both only stop automatic cleaning; buttons and the service still work.
- `select.…_vacuum_room_<name>_<id>`: one per room on the vacuum's map. Pick the Home Assistant area it belongs to, or "Not assigned" to leave it out. Moving an area to another vacuum room keeps its settings. New map rooms get their select automatically.
- `number.…_<room>_ask_after_days` (per room, default 2): while someone is home, a due room set to "Wait, ask after a few days" is cleaned as soon as nobody is home; only if it stays overdue this many days does the phone ask.
- `sensor.…_next_step`: when the scheduler next acts (starts, asks on the phone, or the next room is due). Its `plan` attribute lists per room the modes, the action (`clean`, `ask`, `answer`, `wait_home`, `planned`) and the time; `scripts/make_dashboard.py` turns it into a readable list.
- `sensor.…_status`: what is happening right now (automation off, cleaning, all clean, due and waiting for your answer, due but waiting for nobody home, due but waiting for the time window, due). Attributes list due rooms and the last failure.

### Failure notifications (English)

When the vacuum rejects a start, does not start within 15 minutes, ends a run in an error state, or cleans with the wrong mode, the integration creates a persistent notification and, if configured, calls the optional notify service (for example `notify.mobile_app_phone`). Each kind of failure is sent at most once every 6 hours.

## Installation via HACS (English)

1. Open HACS in Home Assistant.
2. Go to `Integrations`.
3. Open menu (`⋮`) -> `Custom repositories`.
4. Add this repository URL and select category `Integration`.
5. Search for `Vacuum Room Scheduler` in HACS and install it.
6. Restart Home Assistant.

## Setup (English)

1. Go to `Settings` -> `Devices & Services` -> `Add Integration`.
2. Search for `Vacuum Room Scheduler`.
3. Fill in:
   - Vacuum entity (domain `vacuum`)
   - Presence sensor (domain `binary_sensor`)
   - TTS service (for example `tts.google_translate_say` or `tts.speak`)
   - TTS entity (domain `tts`, only needed for `tts.speak`)
   - Media player entity (domain `media_player`)
   - Vacuum interval in days
   - Mop interval in days
   - Prompt cooldown in hours
   - Preferred window start/end (for example `09:00` to `17:00`)
4. Add rooms dynamically in the flow:
   - `Add room` -> room name + segment ID
   - `Discover rooms from Home Assistant` to import rooms on the same floor as the vacuum
   - When rooms are discovered, map each vacuum room to the matching Home Assistant area once
   - `Remove room` if needed
   - `Finish setup`

## Response Handling (English)

The integration supports two ways:

1. `input_select` updates: when an `input_select` changes to phrases like `jetzt`, `in 2 Stunden`, `in 3 Tagen`, the integration parses the value.
2. Service/event based conversation wiring:
   - Call service `vacuum_room_scheduler.handle_response`
   - Or fire event `vacuum_room_scheduler_response`
   - Optional `mode`: `vacuum`/`saugen` or `mop`/`wischen`

Service example:

```yaml
service: vacuum_room_scheduler.handle_response
data:
  response: "in 2 Stunden"
  room: "Kitchen"
  mode: "mop"
```

Event example:

```yaml
event_type: vacuum_room_scheduler_response
event_data:
  response: "jetzt"
  room: "Living Room"
  mode: "vacuum"
```

---

## Funktionen (Deutsch)

- Speichert pro Raum getrennte Zeitpunkte für letztes Saugen und letztes Wischen (persistent über Neustarts)
- Nutzt Raum-zu-Segment-Zuordnung (z. B. Küche -> Segment 16)
- Stellt pro Raum Zeitstempel-Sensoren für letztes Saugen und Wischen bereit
- Stellt pro Raum Sensoren für die nächste geplante Reinigung für Saugen und Wischen bereit
- Überwacht den Staubsauger im Hintergrund, damit auch externe Läufe die Zeitstempel aktualisieren
- Erlaubt getrennte Intervalle für Saugen und Wischen sowie die Wartezeit bis zur nächsten Nachfrage direkt in der UI
- Kann Räume automatisch aus Home Assistant erkennen und auf den gleichen Stock wie den Staubsauger filtern
- Prüft vor jedem Start einen Anwesenheits-`binary_sensor`
- Reinigt überfällige Aufgaben (Saugen/Wischen) nur, wenn niemand zu Hause ist
- Wenn jemand zu Hause ist und eine Aufgabe überfällig ist, erfolgt eine TTS-Nachfrage
- Verarbeitet Antworten wie:
  - `jetzt`
  - `in 2 Stunden`
  - `in 3 Tagen`
- Sendet etwa 10 Minuten vor geplanter Reinigung eine TTS-Erinnerung
- Unterstützt ein bevorzugtes Zeitfenster (z. B. 09:00-17:00)

### Bedienung (Deutsch)

Das Gerät der Integration bekommt diese Entitäten, alles lässt sich per Knopfdruck ändern:

- **Automatik** (Schalter): automatisches Reinigen an/aus. Aus verwirft auch geplante Termine und stoppt Nachfragen; fertige Läufe werden weiter erfasst.
- **Urlaubsmodus** (Schalter): jedes Intervall ×3 (mindestens 7 Tage), keine TTS-Nachfragen.
- **<Raum>: wenn jemand zu Hause ist** (Auswahl): pro Raum, was passiert, wenn der Raum fällig ist und jemand zu Hause ist:
  - **Auf dem Handy nachfragen** (Standard): schickt eine Nachricht mit den Knöpfen „Ja, jetzt“ / „Nein“ (Home-Assistant-App, braucht den Benachrichtigungs-Dienst unten). „Ja“ startet den Raum sofort, „Nein“ lässt ihn bis zur nächsten Nachfrage (nach der eingestellten Wartezeit) oder bis niemand mehr zu Hause ist. Ohne Benachrichtigungs-Dienst wird wie bisher per Sprachansage gefragt.
  - **Warten, bis niemand da ist**: keine Nachfrage, gereinigt wird, sobald alle weg sind.
  - **Trotzdem reinigen**: reinigt auch, wenn jemand zu Hause ist.

  Wenn niemand zu Hause ist, werden fällige Räume immer automatisch gereinigt (im Zeitfenster). Nachfragen kommen nur im Zeitfenster und nur, wenn der Raum sein Intervall überschritten hat; eine offene Nachfrage verschwindet vom Handy, sobald der Raum gereinigt wird.
- **<Raum> Intervall** (Zahl): pro Raum alle wie viele Tage (1-30) gereinigt wird, Saugen und Wischen zusammen. Standard ist das Saugen-Intervall aus den Einstellungen.
- **<Raum> Reinigung** (Auswahl): pro Raum Saugen und Wischen (Standard), nur saugen, nur wischen oder aus. Hat der Saugroboter eine Entität `select.<sauger>_cleaning_mode` (z. B. Dreame), wird sie vor jedem Start passend umgestellt.
- **Räume synchronisieren** (Knopf): übernimmt Räume, die neu in der Karte des Saugroboters sind (wenn möglich mit dem Namen des passenden Home-Assistant-Bereichs, z. B. „Master Bedroom“ -> „Schlafzimmer“). Räume, die nicht mehr in der Karte sind, werden gemeldet und übersprungen, bis sie wieder da sind.
- **Für alle Räume und Ausnahmen:** Intervall, Reinigung, „Wenn jemand da ist“ und „Nachfragen nach … Tagen“ gelten für alle Räume. Mit **„Eigene Einstellungen“** bekommt ein Raum eigene Werte (das passiert auch, sobald du einen seiner Werte änderst); aus, folgt er wieder allen Räumen. Das Dashboard zeigt vorne nur Plan, Roboter, Automatik, Urlaub und Räume; alles andere liegt unter „Einstellungen“.
- **Sprachbefehle** (Einstellungen → Geräte & Dienste → Vacuum Room Scheduler → *Sprachbefehl hinzufügen*): Name, Räume (leer = alle) und Durchgänge (1–3). Jeder Befehl wird ein Knopf mit genau diesem Namen; über die HomeKit-Bridge drückt Siri ihn („Hey Siri, Küche sauber machen“). Einmalig angelegt werden ein Befehl pro Raum und „Alles sauber machen“; ändern oder löschen geht dort wie bei jedem Untereintrag. Dazu gibt es den Knopf „Stauberling nach Hause“.
- **Nachtruhe und Ruhetage:** „Reinigen ab“ / „Reinigen bis“ legen fest, wann er automatisch loslegen darf, die Schalter „Ruhetag Montag“ … „Ruhetag Sonntag“ sperren ganze Tage. Knöpfe und Siri funktionieren trotzdem.
- **Saugerraum …** (Auswahl, je Raum der Karte): ordnet einen Raum des Saugroboters einem Home-Assistant-Bereich zu oder nimmt ihn mit „Nicht zugewiesen“ aus dem Plan. Wird ein Bereich einem anderen Raum zugeordnet, wandert er mit seinen Einstellungen dorthin. Neue Räume der Karte bekommen ihre Auswahl automatisch.
- **Nachfragen nach … Tagen** (pro Raum, Standard 2): Ist jemand da, wartet ein fälliger Raum mit „Warten, nach ein paar Tagen nachfragen“ einfach, bis niemand da ist. Erst wenn er so viele Tage überfällig bleibt, kommt die Frage aufs Handy.
- **Nächster Schritt** (Sensor): wann der Planer als Nächstes etwas tut. Das Attribut `plan` sagt pro Raum, ob gesaugt und/oder gewischt wird, ob er startet, auf dem Handy fragt oder wartet, bis niemand da ist, und wann. Das Dashboard zeigt das als Liste.
- **Status** (Sensor): was gerade passiert (Automatik aus, reinigt, alles sauber, fällig und wartet auf deine Antwort, fällig aber wartet bis niemand zu Hause ist, fällig aber wartet auf das Zeitfenster, fällig). Die Attribute zeigen fällige Räume und den letzten Fehler.

### Benachrichtigung bei Fehlern (Deutsch)

Wenn der Saugroboter einen Start ablehnt, nicht innerhalb von 15 Minuten losfährt, einen Lauf mit Fehler beendet oder im falschen Modus reinigt, erstellt die Integration eine Home-Assistant-Benachrichtigung und ruft, falls eingetragen, den optionalen Benachrichtigungs-Dienst auf (z. B. `notify.mobile_app_handy`). Jede Fehlerart wird höchstens alle 6 Stunden gemeldet.

## Installation über HACS (Deutsch)

1. HACS in Home Assistant öffnen.
2. Zu `Integrations` gehen.
3. Menü (`⋮`) -> `Custom repositories`.
4. Repository-URL hinzufügen und Kategorie `Integration` wählen.
5. `Vacuum Room Scheduler` in HACS suchen und installieren.
6. Home Assistant neu starten.

## Einrichtung (Deutsch)

1. `Einstellungen` -> `Geräte & Dienste` -> `Integration hinzufügen`.
2. `Vacuum Room Scheduler` auswählen.
3. Folgende Werte setzen:
   - Staubsauger-Entität (Domain `vacuum`)
   - Anwesenheitssensor (Domain `binary_sensor`)
   - TTS-Service (z. B. `tts.google_translate_say` oder `tts.speak`)
   - TTS-Entität (Domain `tts`, nur für `tts.speak` nötig)
   - Media-Player-Entität (Domain `media_player`)
   - Saugen-Intervall in Tagen
   - Wischen-Intervall in Tagen
   - Wartezeit bis zur nächsten Nachfrage in Stunden
   - Bevorzugtes Zeitfenster Start/Ende (z. B. `09:00` bis `17:00`)
4. Räume dynamisch im Assistenten verwalten:
   - `Raum hinzufügen` -> Raumname + Segment-ID
   - `Räume aus Home Assistant erkennen` für Räume auf demselben Stock wie der Staubsauger
   - Danach jeden Staubsauger-Raum einmal dem passenden Home-Assistant-Bereich zuordnen
   - `Raum entfernen` bei Bedarf
   - `Einrichtung abschließen`

## Antworten verarbeiten (Deutsch)

Zwei Wege sind unterstützt:

1. `input_select`: Wenn ein `input_select` auf Werte wie `jetzt`, `in 2 Stunden`, `in 3 Tagen` wechselt, wird die Antwort geparst.
2. Service/Event für Assist- oder Intent-Automationen:
   - Service `vacuum_room_scheduler.handle_response`
   - Event `vacuum_room_scheduler_response`
   - Optionales Feld `mode`: `vacuum`/`saugen` oder `mop`/`wischen`

Service-Beispiel:

```yaml
service: vacuum_room_scheduler.handle_response
data:
  response: "in 3 Tagen"
  room: "Küche"
  mode: "wischen"
```

Event-Beispiel:

```yaml
event_type: vacuum_room_scheduler_response
event_data:
  response: "jetzt"
  room: "Wohnzimmer"
  mode: "saugen"
```

## Notes

- Segment commands differ by vacuum model/integration. This integration tries `clean_segment` with common parameter formats and falls back to `vacuum.start`.
- The scheduler tracks vacuuming and mopping separately. Start command execution still uses the configured vacuum integration command, so set the robot's sweep/mop mode in its own integration.
- A room is only marked as cleaned when the run finishes without an error. If the vacuum reports a cleaning mode that differs from the requested one (for example sweep only for a mop task), the requested mode is not recorded and automatic retries back off for the prompt cooldown.
- Changing the vacuum entity in the options rebuilds the room list, because segment IDs belong to one vacuum's map.
- Preferred window applies to automatic and scheduled starts.

## Debug Room Discovery

If room discovery is unclear, run the standalone debug script against your Home Assistant config:

```bash
python3 scripts/discover_rooms_debug.py --ha-config /config --vacuum vacuum.your_robot
```

Optional:

```bash
python3 scripts/discover_rooms_debug.py --ha-config /config --vacuum vacuum.your_robot --state-file /path/to/exported_state.json
HA_TOKEN=<long-lived token> python3 scripts/discover_rooms_debug.py --ha-config /config --vacuum vacuum.your_robot --api-url https://ha.example:8123
```

Without `--state-file` the script reads `.storage/core.restore_state`. It only queries the live API when you pass a long-lived access token (`--token` or `HA_TOKEN`); plain `http://` is only allowed for localhost.

The script reads Home Assistant registry files and prints:

- the vacuum area and floor
- areas on the same floor
- the discovered room-to-segment mapping
- the final filtered room list
