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
| Fault, Warning, Burner, Pump | Binary sensors |
| Active faults, Active warnings | Live error and warning bits, decoded to text |
| Last logged fault, Last logged fault time | Newest fault in the boiler's log, with a snapshot of temperatures, pressure, fan and flame at the time |
| Faults in the last 30 days | Count of logged faults, split into major, minor and control board errors; graph it to see whether faults are becoming more frequent |
| Fault log (event) | Fires once for each new fault: `major_error`, `minor_error`, `system_error` or `info` |

### Metrics over time

All measurements have a state class, so Home Assistant keeps detailed history
(10 days by default) and long-term hourly statistics (mean, min, max)
indefinitely. Use the History panel, or the History graph and Statistics graph
cards. For heavier analysis, Home Assistant's InfluxDB or Prometheus
integrations export these sensors unchanged.

### Fault details

- The **Fault log** event entity appears in the logbook and can trigger
  automations, for example a phone notification:

  ```yaml
  triggers:
    - trigger: state
      entity_id: event.ibc_vx_150_fault_log
  actions:
    - action: notify.mobile_app_your_phone
      data:
        title: "Boiler: {{ trigger.to_state.attributes.event_type }}"
        message: "{{ trigger.to_state.attributes.description }}"
  ```

- **Download diagnostics** (Settings > Devices > the boiler > ⋮) for the complete
  decoded fault log and every raw reading.

On first start the integration reads the whole log quietly; only entries that
appear after that fire events.

The boiler often writes two log entries for one fault, a second or two apart.
The integration merges them into one fault (one event, counted once); the
`log_nos` attribute lists the boiler log entries it came from.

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
VIRTUAL_ENV=.venv uv pip install pytest-homeassistant-custom-component ruff
.venv/bin/pytest -q
.venv/bin/ruff check . && .venv/bin/ruff format --check .
```

The fixtures in `tests/fixtures` are real responses from a VX 150.
