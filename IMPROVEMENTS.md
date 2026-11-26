# qolsysgw code-quality audit (fork: alessandrorodi/qolsysgw)

Branch `improve/code-quality`, cut from `fix/panel-connection-keepalive` (49828bc), with the fork's
`main` (AGENTS.md, README rewrite) merged in. Audit and fixes: 2026-11-26. Scope: `apps/qolsysgw/`
(gateway, `qolsys/*`, `mqtt/*`). Follows AGENTS.md; user-visible changes are listed in the README's
"What's different from upstream".

Hard constraint for every change: MQTT topics, entity IDs, unique IDs and payload
formats stay byte-for-byte the same. HA entities such as
`alarm_control_panel.qolsys_panel_partition1` and `binary_sensor.qolsys_panel_*` depend on them.
This was checked by replay (see Tests).

Status: **done** (commit) / **left** (on purpose, see reason).

## P1: real bugs

| # | Where | Problem | Status |
|---|-------|---------|--------|
| 1 | `qolsys/socket.py` `send()` | Logged the full action JSON at DEBUG, **including the panel token and the disarm code** (`usercode`). `QolsysAction.redacted` existed for exactly this but was never used. | done 68281b9 |
| 2 | `mqtt/listener.py` control listener | Logged the raw MQTT control payload at DEBUG, which carries the code typed in HA (with `ha_check_user_code: false`) and the session token. | done 68281b9 |
| 3 | `qolsys/socket.py` `listen()` | A panel line that is JSON but unexpected (a list, missing `info_type`/`zone_event_type`) or not UTF-8 **dropped the panel connection**, marked every entity unavailable and reconnected. Now it is logged and a full summary is requested, which resyncs the state the way a reconnect did. A second bad line within 60 s still reconnects (AGENTS.md fail-safe rule). | done ca97547, 8eaf3ae |
| 4 | `qolsys/socket.py` `listen()` `finally` | An exception from `disconnected_callback` ended the listener for good (no reconnects until AppDaemon restarted). | done ca97547 |
| 5 | socket, listener, gateway | Bare `except:` also caught `CancelledError`, so a cancel during a callback or `wait_closed()` was swallowed (an old connection could survive an app reload). | done ca97547, 4374bb5, 09ad880 |
| 6 | `mqtt/exceptions.py` `MqttException.at` | Property had no `return`: the Last Error sensor got an empty state for MQTT-side errors. | done b8bd183 |
| 7 | `gateway.py` `initialize()` | Sync/async `get_plugin_config` was guessed from version ranges (rewritten 4 times upstream, still wrong in #180); `versiontuple()` crashed on `4.6.0b1`. Now awaits only if the result is awaitable. | done 826d954 |
| 8 | `mqtt/listener.py` | Two warnings lacked the `f` prefix (logged `{data}`). Unknown sensor types and unexpected parse errors propagated into AppDaemon. | done 4374bb5 |
| 9 | `mqtt/utils.py` `rmdiacritics()` | `unicodedata.name()` raised on unnamed characters (tab, newline), aborting discovery. IDs that worked before are unchanged. | done 5fbc6e5 |
| 10 | `qolsys/utils.py` `defaultLoggerCallback` | Called an async callable without `await`. | done 4374bb5 |

## P2: logging

| # | Where | Problem | Status |
|---|-------|---------|--------|
| 11 | `gateway.py` `_redirect_logging()` | Forced the **root** logger, shared by the whole AppDaemon process, to DEBUG. Now only our loggers (`gateway`, `qolsys`, `mqtt`) are set, to the app's own AppDaemon level (`log_level` in `apps.yaml`). With `log_level: DEBUG` the output is the same as before. | done b22661b |
| 12 | `gateway.py` | One more `AppDaemonLoggingFilter` stacked on every reload; hand-made tracebacks with blank lines; `emit()` could raise into the caller. | done b22661b |

## P3: cleanup (behaviour-preserving)

| # | Where | Problem | Status |
|---|-------|---------|--------|
| 13 | dead code | `QolsysEventAlarm.delay` (could only raise), commented-out setter, `_require_config` typo, an always-true `hasattr`, the unused `MqttUpdater` callback. `QolsysSocket.create_tasks` **kept**: `qolsys` is also published as a library. | done badd9d3 |
| 14 | `gateway.py` | The partition lookup was repeated 6 times, now `_find_partition()`. `terminate()` also stopped at its first unguarded publish; now every entity is attempted (bug fix, tested). | done 09ad880 |
| 15 | `qolsys/socket.py` TLS | Moved to `_ssl_context()` with the reason verification is off; stale comment removed. Same settings. | done 1497b56 |
| 16 | typing | `callable` used as a type, `int = None` without `Optional`; fixed in the touched constructors only. | done 1497b56 |

Test-suite fixes found on the way:
- cf1acb4: the mock panel bound IPv4 and IPv6 to different random ports, so on Windows the
  integration suite failed outright in about two of three runs. It now binds one port.
- 85dcbfb: `test_utils.py` could not be run on its own.

## Security notes (documented, not "fixed")

- **TLS without verification** (`CERT_NONE`, `check_hostname=False`): required, because the panel
  serves a self-signed certificate with no usable hostname. Traffic is encrypted but not
  authenticated: anyone on the LAN who can get in the middle could read the panel token and disarm
  codes. Python 3.10+ still requires TLS 1.2+ here. A possible future opt-in is pinning the panel
  certificate's SHA-256 fingerprint in config; not done because it needs the real panel to test.
- The MQTT `session_token` is in the retained discovery config (command template), so anyone who can
  read the broker can send arm/disarm commands. The broker ACL is the real boundary. Unchanged.
- The session-token comparison is not constant-time. Negligible on a LAN. Unchanged.

## Left alone on purpose

- **ARM_NIGHT / unknown partition status** (upstream #160): `ha_status` raises `ValueError`, which
  also aborts configuring the entities after it. Mapping it to `armed_night` is a feature change;
  al's panel doesn't use night mode.
- **Removed/renamed sensors stay in HA** (upstream #172): needs discovery cleanup (behaviour change).
- **Errors feed the Last Error sensor through a global** (`QolsysException.STATE`): odd, but changing
  it changes what the sensor shows.
- **Fire-and-forget MQTT publishes**: wrappers don't await `mqtt_publish`. Ordering holds in
  practice; awaiting everywhere is a large async refactor.
- **Multi-panel logging cross-talk**: `qolsys.*`/`mqtt.*` records carry no app name, so with two
  instances each app logs both. al runs one panel.
- **`send()` while disconnected** raises a bare `Exception('No writer')`, which gets logged. Making it a
  `QolsysException` would also light up the Last Error sensor (behaviour change).
- **64 KiB line limit** on the panel stream (asyncio default); an INFO summary would need ~200 zones.
- **20 near-identical sensor subclasses**: the class names drive `find_subclass` and the device-class
  map, so generating them buys little.
- **Runtime `set_log_level()`**: our loggers take the app's level at startup; AppDaemon's
  `set_log_level()` (unused by this app) would not reach them until a reload.

## Tests

PC: Windows 11, Python 3.10.11, pytest 9.2.0, callee 0.3.1, flake8 7.4.1 (throwaway venv, not committed).
Command: `pytest --cache-clear tests/unit/ tests/integration/` and `flake8 apps/ tests/`.

| | Result |
|---|---|
| Before (49828bc) | 134 passed, 159 subtests; flake8 clean. Integration tests flaky on Windows (port bug above): one run passed, 2 of 3 runs of `test_gateway_control.py` failed 40/40. |
| After (this branch) | **154 passed, 187 subtests; flake8 clean** (20 new tests). |
| MQTT output replay | One scripted session (summary, zone open/close/tamper/update/add, exit/entry delay, arm, alarm, error, secure arm, unknown event, 6 MQTT controls including a rejected code, terminate) run through 49828bc and this branch: **187 publishes and 6 panel messages, byte-identical** (re-run after 8eaf3ae) after masking the random session token and timestamps. |

Known flake: in `D:\repos\qolsysgw` itself, 1–4 of the 40 `test_gateway_control.py` tests sometimes
miss their 0.1 s timeouts. The same files copied to a temp folder pass every run, and so does every
commit exported on its own, so this is local timing, not the code. End-to-end tests (Docker + Home
Assistant) were not run.
