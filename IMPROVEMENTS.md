# qolsysgw code-quality audit (fork: alessandrorodi/qolsysgw)

Branch `improve/code-quality`, cut from `fix/panel-connection-keepalive` (49828bc).
Audit date: 2026-11-26. Scope: `apps/qolsysgw/` (gateway, `qolsys/*`, `mqtt/*`).

Hard constraint for every change: MQTT topics, entity IDs, unique IDs and payload
formats stay byte-for-byte the same. HA entities such as
`alarm_control_panel.qolsys_panel_partition1` and `binary_sensor.qolsys_panel_*` depend on them.

Status legend: **todo** / **done** (commit) / **left** (on purpose, see reason).

## P1: real bugs

| # | Where | Problem | Status |
|---|-------|---------|--------|
| 1 | `qolsys/socket.py` `send()` | Logs the full action JSON at DEBUG, **including the panel token and the disarm code** (`usercode`). `QolsysAction.redacted` exists for exactly this but is never used. | todo |
| 2 | `mqtt/listener.py` control listener | Logs the raw MQTT control payload at DEBUG. With `ha_check_user_code: false` that payload carries the code typed in HA. | todo |
| 3 | `qolsys/socket.py` `listen()` | A panel line that parses as JSON but is unexpected (missing `info_type`/`zone_event_type`, a list instead of an object, a bad UTF-8 byte) raises outside the narrow `except` list. The outer handler then **drops the panel connection**, marks every entity unavailable and reconnects. One bad line should be logged and skipped. | todo |
| 4 | `qolsys/socket.py` `listen()` `finally` | If `disconnected_callback` raises, the exception leaves the `while` loop and the listener task ends for good: no reconnects until AppDaemon restarts. | todo |
| 5 | `qolsys/socket.py`, `mqtt/listener.py`, `gateway.py` | Bare `except:` also catches `CancelledError`/`KeyboardInterrupt`. A cancel that lands while a callback or `wait_closed()` is awaited is swallowed, so an app reload can leave the old panel connection running. | todo |
| 6 | `mqtt/exceptions.py` `MqttException.at` | Property has no `return`. When the last error is an MQTT-side exception, the "Last Error" sensor gets a `None` (empty) state instead of the timestamp. | todo |
| 7 | `gateway.py` `initialize()` | Sync/async `get_plugin_config` is guessed from version ranges (rewritten 4 times upstream: #176, #177, 66aaa73, 3072b97; still wrong in #180). `versiontuple()` also crashes on versions like `4.6.0b1`. Checking whether the result is awaitable works on every version. | todo |
| 8 | `mqtt/listener.py` | Two warnings miss the `f` prefix and log a literal `{data}`. The event listener doesn't catch `UnknownQolsysSensorException` the way the socket does. | todo |
| 9 | `mqtt/utils.py` `rmdiacritics()` | `unicodedata.name(c)` raises on characters without a name (tab, newline, control chars), so a zone name containing one aborts discovery for everything after it. `name(c, '')` keeps every ID that works today identical. | todo |
| 10 | `qolsys/utils.py` `defaultLoggerCallback` | Calls an async callable without `await`: logs nothing and leaks a "coroutine was never awaited" warning. Only reached when no callback is passed (never in the app). | todo |

## P2: logging

| # | Where | Problem | Status |
|---|-------|---------|--------|
| 11 | `gateway.py` `_redirect_logging()` | Forces the **root** logger to DEBUG for the whole AppDaemon process. Every library and every other app then builds DEBUG records (eager f-strings such as `str(partition)` with all sensors on each notify), and they all get forwarded into this app's log. Fix: leave root alone and set only our loggers (`gateway`, `qolsys`, `mqtt`) to the app's own AppDaemon level (`self.logger`, which follows `log_level` in `apps.yaml`). With `log_level: DEBUG` the output is the same as today. | todo |
| 12 | `gateway.py` | A new `AppDaemonLoggingFilter` is stacked on the module logger on every app reload and never removed. Tracebacks are hand-formatted with blank lines between frames. | todo |

## P3: cleanup (behaviour-preserving)

| # | Where | Problem | Status |
|---|-------|---------|--------|
| 13 | dead code | `QolsysSocket.create_tasks` (unused), `QolsysEventAlarm.delay` (reads an attribute that never exists), a commented-out setter in `events.py`, `QolsysControlArmCustomBypass._require_config` (typo, no effect), the unused `MqttUpdater._callback`. | todo |
| 14 | `gateway.py` `mqtt_event_callback` | The same "look up partition or warn" block appears 6 times. | todo |
| 15 | `qolsys/socket.py` TLS | Stale "Replace with PROTOCOL_TLS_CLIENT?" comment (it already uses it). Move to a small `_ssl_context()` with a comment on why verification is off (see Security). | todo |
| 16 | typing | Hints use `callable` (the builtin) as a type and `int = None` without `Optional`. Fix in touched code only; no repo-wide typing pass. | todo |

## Security notes (documented, not "fixed")

- **TLS without verification** (`CERT_NONE`, `check_hostname=False`): needed because the panel
  serves a self-signed certificate with no usable hostname. Traffic is encrypted but not
  authenticated, so anyone on the LAN who can sit in the middle could read the panel token and
  disarm codes. `PROTOCOL_TLS_CLIENT` already enforces TLS 1.2+. Possible future opt-in: pin the
  panel certificate's SHA-256 fingerprint in config. Not done here because it needs the real
  panel to test.
- The MQTT `session_token` is published in the retained discovery config (command template), so
  anyone with read access to the broker can send arm/disarm commands. The broker ACL is the real
  boundary. Unchanged.
- Session-token comparison isn't constant-time. Negligible on a LAN. Unchanged.

## Left alone on purpose

- **ARM_NIGHT / unknown partition status** (upstream #160): `ha_status` raises `ValueError`, which
  also aborts configuration of the entities after it. Mapping it to `armed_night` is a feature
  change; al's panel doesn't use night mode.
- **Removed/renamed sensors stay in HA** (upstream #172): needs discovery-config cleanup, which is a
  behaviour change.
- **Errors feed the "Last Error" sensor through a global** (`QolsysException.STATE`): odd design, but
  changing it changes what the sensor shows.
- **Fire-and-forget MQTT publishes**: wrappers call `mqtt_publish` without awaiting. Ordering holds in
  practice; awaiting everywhere would be a large async refactor.
- **Multi-panel logging cross-talk**: `qolsys.*`/`mqtt.*` logs carry no app name, so with two
  instances each app logs both. al runs one panel.
- **`send()` while disconnected** raises a bare `Exception('No writer')`, which the listener logs.
  Making it a `QolsysException` would also light up the Last Error sensor (a behaviour change).
- **64 KiB line limit** on the panel stream (asyncio default). An INFO summary would need ~200 zones
  to hit it.
- **20 near-identical sensor subclasses**: explicit and greppable; the class names drive
  `find_subclass` and the updater's device-class map, so generating them buys little.

## Tests

- Baseline and final results: see the commit log and the report (pytest, `tests/unit` + `tests/integration`, flake8).
- End-to-end tests need Docker + Home Assistant and are not run.
