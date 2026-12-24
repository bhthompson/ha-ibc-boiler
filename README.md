# IBC Boiler for Home Assistant

A Home Assistant integration for IBC condensing boilers with a networked
controller. It reads the boiler's local web interface every 30 seconds and
turns it into sensors with history, plus a decoded copy of the boiler's own
fault log.

**Read-only.** It never changes a boiler setting. Not affiliated with or
endorsed by IBC Technologies.

Tested with an IBC VX 150 (firmware 2.02.1). Other IBC boilers that show the
same web interface (SL, CX, EX and VX series) use the same API and should work;
reports are welcome.

## What you get

| Entity | Notes |
|---|---|
| Status | Heating, Standby, Circulating, Purging, Igniting... |
| Supply, return, target, flue and outdoor temperature | |
| Supply-return difference | Temperature delta across the boiler |
| Heat output | BTU/h (the boiler's MBH x 1000) |
| Gas used | Cumulative gas in therms, integrated from the firing rate; for the Energy dashboard. Estimates gas **input**, not heat delivered, so it will differ from your gas meter |
| Water pressure, flow rate, fan speed | |
| Flame current | µA, from the ignition module (diagnostic) |
| Burner run time, burner starts | Lifetime counters; good for cycles-per-day graphs |
| Powered-on time, lifetime errors, fault log entries | Diagnostic |
| Indoor, air, secondary loop, tank, vessel temperature | Only created if that probe is connected |
| Fault, Warning, Burner, Pump | Binary sensors; Fault and Warning list what is wrong in their `faults` / `warnings` attribute |
| Failed ignition trials, Ignition lockouts | Running totals, on boilers with a SIM ignition module (see [Ignition health](#ignition-health)) |
| Last ignition trials | Trials the last start took: 1 is a clean start. Attributes give the result (`lit`, `lockout`, `abandoned`, `timed_out`), how long it took and the flame current when it lit |
| Flame current (last burn) | Average flame current over the last burn, with its minimum, maximum and length; a falling trend can mean a worn or dirty flame sensor |
| Ignition call without demand | Problem sensor, on boilers with a SIM ignition module: the SIM has been calling for heat for 2 minutes while the controller is in Standby (see [Stuck ignition call](#stuck-ignition-call)) |
| Active faults, Active warnings | Live error and warning bits, decoded to text. On boilers with a SIM ignition module, the boiler's "See SIM status" is replaced by what the SIM reports, e.g. "SIM no flame, SIM max trials" |
| Last logged fault, Last logged fault time | Newest logged fault, with a snapshot of temperatures, pressure, fan and flame at the time. Kept even after the boiler's own log is cleared (see [Saved fault history](#saved-fault-history)) |
| Faults in the last 30 days | Count of logged faults, split into major, minor and control board errors; graph it to see whether faults are becoming more frequent |
| Fault alert (event) | Fires when a live fault starts: `major_error`, `minor_error`, `system_error` or `other`. Use this one for notifications |
| Fault log (event) | Fires once for each new entry in the boiler's fault log: `major_error`, `minor_error`, `system_error` or `info` |

### Metrics over time

All measurements have a state class, so Home Assistant keeps detailed history
(10 days by default) and long-term hourly statistics (mean, min, max)
indefinitely. Use the History panel, or the History graph and Statistics graph
cards. For heavier analysis, Home Assistant's InfluxDB or Prometheus
integrations export these sensors unchanged.

### Fault details

- The **Fault alert** event entity fires when a fault appears in the boiler's
  live status. It appears in the logbook and can trigger automations, for
  example a phone notification:

  ```yaml
  triggers:
    - trigger: state
      entity_id: event.ibc_vx_150_fault_alert
  actions:
    - action: notify.mobile_app_your_phone
      data:
        title: "Boiler: {{ trigger.to_state.attributes.event_type }}"
        message: "{{ trigger.to_state.attributes.description }}"
  ```

  The boiler's own log does **not** record every fault: ignition lockouts
  ("Ignition trials exceeded") are missing from it, so the **Fault log** event
  never fires for them. Fault alert covers them.

  After an ignition lockout the boiler retries every few minutes, clearing the
  fault for about a minute in between. A fault that comes back within 30
  minutes is the same fault, so a lockout alerts once, not on every retry. A
  fault already active when Home Assistant starts is alerted at startup.

- **Ignition call without demand** turns on, and Fault alert fires (as
  `other`, or with the lockout's own type), when the ignition module calls
  for heat while the controller is in Standby; see below.

- **Download diagnostics** (Settings > Devices > the boiler > ⋮) for the complete
  decoded fault log, the saved fault history and every raw reading.

On first start the integration reads the whole log quietly; only entries that
appear after that fire events.

The boiler often writes two log entries for one fault, a second or two apart.
The integration merges them into one fault (one event, counted once); the
`log_nos` attribute lists the boiler log entries it came from.

### Stuck ignition call

Normally the SIM ignition module's call for heat starts only after the
controller leaves Standby, and ends the moment a burn does. A SIM that keeps
calling while the controller is in Standby is stuck: it keeps trying to light
with no demand, and locks out on "Ignition trials exceeded" every few
minutes. A power cycle clears it. **Ignition call without demand** turns on
once that has lasted 2 minutes; its `calling_since` attribute says when it
began. Because it also fires a Fault alert, an automation on Fault alert
notifies you of it too.

### Ignition health

On boilers with a SIM ignition module, the integration also reads the SIM on
its own: every 5 seconds, and every second while it is trying to light. A
start takes about 20 seconds and a failed trial opens the gas valve for only
2 to 5, too quick for the 30-second poll. Each start is followed from the
SIM's call for heat to its result:

- A **trial** is the gas valve opening. A clean start lights on the first;
  each trial that does not light is a **failed ignition trial**.
- After three failed trials the SIM **locks out** ("Ignition trials
  exceeded") and retries a few minutes later; each lockout counts.

The boiler's own "Trials" counter stays at 0 even through lockouts, so these
counts come only from the integration. They are saved as they change and kept
across restarts; `tracking_since` says when counting began. Failed trials that
start to appear on clean-looking starts, or a falling **Flame current (last
burn)**, are early signs of igniter or flame sensor wear, before a lockout.

For starts per day, graph **Burner starts** with a Statistics graph card
(stat type "change", period "day").

### Saved fault history

The boiler's log holds 250 entries, and a firmware update clears it. Home
Assistant saves every entry it reads, so the history outlives the boiler's
log: Last logged fault and Faults in the last 30 days are built from it, and
the diagnostics download includes all of it (up to 1,000 entries). Entries the
boiler no longer holds have a `log_no` of `null`. The **Fault log entries**
sensor still counts what the boiler holds; its `saved_in_home_assistant`
attribute counts the history. The history starts from what the boiler holds
when the integration is first set up, and is deleted when the boiler is
removed from Home Assistant.

**System errors** (`system_error`) are faults inside the boiler's control
board, such as an I2C or CAN bus communication error, logged without any
burner or water fault. They are shown as, for example, "Control board error:
I2C bus 0 communication (no burner fault)". An occasional one is not a burner
problem, but if they become frequent, mention them to your installer.

## Installation

### HACS (custom repository)

1. HACS > ⋮ > Custom repositories.
2. Add `https://github.com/bhthompson/ha-ibc-boiler` with type **Integration**.
3. Install **IBC Boiler**, then restart Home Assistant.

### Manual

Copy `custom_components/ibc_boiler` into your Home Assistant `config/custom_components/`
folder and restart.

## Setup

Settings > Devices & services > Add integration > **IBC Boiler**, then enter
the boiler's IP address. A DHCP reservation in your router keeps it stable; if
the address changes, use **Reconfigure** on the integration.

## How it works

The boiler's web interface loads its data from
`/cgi-bin/bc2-cgi?json={"object_no":100,"object_request":N,"boiler_no":0}`.
`object_no` 100 means "read"; this integration only ever sends 100, and never
requests error log index 255 (which clears the log on some firmware).
Temperatures are reported in °C x 4. The fault codes are decoded with the same
tables the boiler's own web pages use.

## Development

```sh
uv venv .venv --python 3.14
VIRTUAL_ENV=.venv uv pip install "pytest-homeassistant[bluetooth]" ruff
.venv/bin/pytest -q
.venv/bin/ruff check . && .venv/bin/ruff format --check .
```

The fixtures in `tests/fixtures` are real responses from a VX 150.
