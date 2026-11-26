# Qolsys Gateway (`qolsysgw`)

Qolsys Gateway connects a **Qolsys IQ alarm panel** ([2][qolsys-panel-2], [2+][qolsys-panel-2-plus] or [4][qolsys-panel-4]) to **[Home Assistant][hass]**. It runs as an [AppDaemon][appdaemon] app:
- it holds a connection to the panel over its Control4 interface;
- it uses [MQTT discovery][hass-mqtt-discovery] to create the panel, partitions and sensors in Home Assistant, and keeps them up to date;
- it lets you arm, disarm and trigger the alarm from Home Assistant, by hand or in automations.

> [!IMPORTANT]
> **This is a maintained fork of [XaF/qolsysgw](https://github.com/XaF/qolsysgw).** As of 2026-11-26, upstream development has stalled:
> - its last merge was on 2026-09-27;
> - newer fixes ([#213](https://github.com/XaF/qolsysgw/pull/213), [#214](https://github.com/XaF/qolsysgw/pull/214)) are unreviewed;
> - long-standing connection issues ([#118](https://github.com/XaF/qolsysgw/issues/118), [#183](https://github.com/XaF/qolsysgw/issues/183), [#186](https://github.com/XaF/qolsysgw/issues/186)) are still open.
>
> The fork is a **drop-in replacement**. It uses the same `apps.yaml` options, MQTT topics and Home Assistant entities, so switching changes nothing in your setup. See [what's different](#whats-different-from-upstream) and [how to install it](#2-install-qolsys-gateway).

**Contents**
- [At a glance](#at-a-glance)
- [What's different from upstream](#whats-different-from-upstream)
- [How it works](#how-it-works)
- [Requirements](#requirements)
- [Installation](#installation)
  - [1. Prerequisites](#1-prerequisites)
  - [2. Install Qolsys Gateway](#2-install-qolsys-gateway)
  - [3. Enable Control4 on the panel](#3-enable-control4-on-the-panel)
  - [4. Configure `apps.yaml`](#4-configure-appsyaml)
  - [5. Restart and verify](#5-restart-and-verify)
- [Configuration reference](#configuration-reference)
- [Entities and control commands](#entities-and-control-commands)
- [Troubleshooting](#troubleshooting)
- [For developers and AI agents](#for-developers-and-ai-agents)
- [Acknowledgements and license](#acknowledgements-and-license)


## At a glance

| | |
|---|---|
| **Runs as** | AppDaemon app: `module: gateway`, `class: QolsysGateway` (in `apps.yaml`) |
| **Panel connection** | Control4 protocol over TLS, TCP port `12345`, authenticated with the panel's *secure token* |
| **Home Assistant connection** | MQTT, through AppDaemon's MQTT plugin, using Home Assistant MQTT discovery |
| **Supported panels** | IQ Panel 2 / 2+ (software ≥ 2.5.3), IQ Panel 4 (software ≥ 4.1) |
| **Entities created** | One `alarm_control_panel` per partition, one `binary_sensor` per zone/sensor, and `sensor.<panel_unique_id>_last_error` |
| **Default MQTT topics** | Events: `qolsys/qolsys_panel/event`. Control: `homeassistant/alarm_control_panel/qolsys_panel/set` |
| **Connection health** | App-level keep-alive every 4 min. TCP keep-alive detects a dead link in ~2 min, then it reconnects automatically. Entities go `unavailable` while disconnected. |
| **License** | MIT |


## What's different from upstream

Compared with upstream **v1.7.1**:

- **The keep-alive no longer dies.** Upstream's keep-alive task stopped for good after a single failed write, for example during a network blip. From then on, the panel dropped the idle connection every ~5 minutes and entities flapped to `unavailable`. The task now survives errors.
- **Dead connections are detected.** A panel that silently drops off the network (Wi-Fi loss, or a reboot without closing the socket) used to go unnoticed for 15+ minutes while Home Assistant showed stale states. TCP keep-alive now detects it in about 2 minutes, and the gateway reconnects.
- **No tight reconnect loop.** It now pauses for 1 s after the panel closes the connection.
- **One odd message no longer drops the connection.** A panel message the gateway can't parse used to disconnect it and mark every entity `unavailable`. Now the message is logged and the gateway asks the panel for a fresh summary. Only a second bad message within 60 s makes it reconnect.
- **Reconnecting can't stop for good.** An error while handling a disconnect used to end the panel listener until AppDaemon restarted.
- **Codes and tokens stay out of the logs.** Debug logs printed the panel token and the disarm code for every command sent to the panel, and the code typed in Home Assistant for every control message. Both are now redacted.
- **No AppDaemon version guessing.** Whether `get_plugin_config()` must be awaited is read from what AppDaemon returns, not guessed from version numbers (upstream [#180](https://github.com/XaF/qolsysgw/issues/180)).
- **Other apps' logging is left alone.** Upstream set the root logger of the whole AppDaemon process to DEBUG. Only the gateway's own loggers are set now, to the app's `log_level`.
- **Smaller fixes.** The `last_error` sensor gets its timestamp for MQTT-side errors too. Zone names containing a tab or newline no longer break discovery. Shutdown marks every entity `unavailable` even if one fails.
- **Upstream's unreleased fix [#212](https://github.com/XaF/qolsysgw/pull/212)** for the `last_error` sensor is included.

MQTT topics, discovery payloads, entity IDs and options are unchanged. The full list of changes and what was left alone is in [IMPROVEMENTS.md](IMPROVEMENTS.md).


## How it works

```
Qolsys IQ Panel ──TLS :12345 (Control4)──▶ qolsysgw (AppDaemon) ──MQTT──▶ Home Assistant
                ◀───── arm / disarm ──────                       ◀─────── control topic
```

1. **Panel connection.** The gateway opens a TLS connection to the panel using `panel_host`, `panel_port` and `panel_token`, then asks for a full summary of the panel, its partitions and its sensors.
2. **Panel events go to MQTT.** Every message from the panel is parsed and published on the **event topic**. The gateway listens to that same topic to update its state and publish Home Assistant discovery, state and availability messages. Because events take this loop, you can debug by publishing events to MQTT by hand.
3. **Home Assistant commands go to the panel.** Service calls on the `alarm_control_panel` entities (arm, disarm, trigger) arrive on the **control topic**, carrying a session token. The gateway checks them and forwards the action to the panel.
4. **Staying connected.**
   - A keep-alive is sent every 4 minutes, because the panel times out idle connections at about 5 minutes.
   - TCP keep-alive probes detect a dead link.
   - On any disconnect, entities are marked `unavailable` and the gateway reconnects with backoff (up to 60 s).
   - A panel message that can't be parsed is logged, and the gateway asks the panel for a fresh summary. A second one within 60 s makes it reconnect.


## Requirements

- **A Qolsys IQ Panel 2/2+ (software ≥ 2.5.3) or 4 (software ≥ 4.1)**, plus its **dealer code** (default `2222`). The installer code (default `1111`) is sometimes enough, but often the required menus aren't visible with it.
- **Home Assistant** with an **MQTT broker** and the **MQTT integration**.
- **AppDaemon** with the **HASS** and **MQTT** plugins configured.
- **HACS**, optional but recommended for updates.

> [!WARNING]
> This is a community project. It is not part of, or supported by, Home Assistant, and it is provided as is.
>
> Enabling the Control4 interface on your panel lets anything that has the secure token control your alarm system. Keep the token secret, and regenerate it if it ever leaks (see [step 3](#3-enable-control4-on-the-panel)).


## Installation

### 1. Prerequisites

1. **Home Assistant:** see the [installation docs][hass-install].
2. **MQTT broker:** see [Home Assistant's broker docs][hass-mqtt-broker]. On Home Assistant OS, the *Mosquitto broker* add-on is the usual choice; with Docker, use [`eclipse-mosquitto`][mqtt-docker]. Set a username and password.
3. **MQTT integration in Home Assistant:** *Settings → Devices & services → Add integration → MQTT*, then enter your broker's host, port and credentials.
4. **AppDaemon:** on Home Assistant OS, use the *AppDaemon* add-on. Otherwise follow [AppDaemon's install docs][appdaemon-install] or use the [`acockburn/appdaemon`][appdaemon-docker] image. Configure the [HASS plugin][appdaemon-hass-plugin] and the [MQTT plugin][appdaemon-mqtt-plugin].

<details><summary>Example <code>appdaemon.yaml</code></summary>

```yaml
appdaemon:
  time_zone: "America/New_York"   # your time zone
  latitude: !secret latitude
  longitude: !secret longitude
  elevation: !secret elevation
  # AppDaemon add-on + HACS only. See "AppDaemon add-on users" below:
  # app_dir: /homeassistant/appdaemon/apps

  plugins:
    HASS:                         # already set up for you in the add-on
      type: hass
      ha_url: "http://homeassistant:8123"
      token: !secret ha_token
    MQTT:
      type: mqtt
      namespace: mqtt             # must match `mqtt_namespace` in apps.yaml (default: mqtt)
      client_host: core-mosquitto # your broker (e.g. `mosquitto` in Docker)
      client_port: 1883
      client_user: appdaemon      # only if your broker requires authentication
      client_password: !secret mqtt_password
```
</details>

### 2. Install Qolsys Gateway

#### With HACS (recommended)

1. **Enable AppDaemon apps in HACS** (they're off by default): *Settings → Devices & services → HACS → Configure*, tick **Enable AppDaemon apps discovery & tracking**, and submit. On a fresh HACS install, wait until it has finished fetching repositories.
2. **Add this fork:** *HACS → ⋮ → Custom repositories*. Enter `https://github.com/alessandrorodi/qolsysgw` with category **AppDaemon**, then click *Add*.
3. **Remove upstream's version if you had it:** *HACS → Qolsys Gateway (XaF) → ⋮ → Remove*. Your `apps.yaml` is not touched.
4. **Download** *Qolsys Gateway* from `alessandrorodi/qolsysgw`. The fork has no tagged releases yet, so HACS tracks the `main` branch.

> [!IMPORTANT]
> **AppDaemon add-on users:** HACS installs apps into `/config/appdaemon/apps/`. The AppDaemon add-on (v0.15+) reads apps from its own folder by default (`/addon_configs/<slug>/apps/`), so HACS downloads and updates **never reach the running app**. Fix it once:
> 1. Add `app_dir: /homeassistant/appdaemon/apps` under `appdaemon:` in the add-on's `appdaemon.yaml`.
> 2. Put your `apps.yaml` in `/config/appdaemon/apps/`, next to `qolsysgw/`.
> 3. Restart the AppDaemon add-on. Its log should say `Using /homeassistant/appdaemon/apps as app_dir`.

#### Manually

Copy `apps/qolsysgw/` from this repository into your AppDaemon `apps/` directory, next to `apps.yaml`. To update, replace the folder and restart AppDaemon.

### 3. Enable Control4 on the panel

Skip this step if you already have the panel's Control4 *secure token*.

1. <details><summary><strong>Connect the panel to Wi-Fi</strong> (if not already)</summary>

   *Settings → Advanced Settings* (installer or dealer code) *→ Wi-Fi*. Tick *Enable Wi-Fi*, pick your network and enter the password.

   <p align="center"><img src="./docs/images/qolsys-connecting-to-wifi.png" alt="Qolsys documentation: connecting to Wi-Fi" width="738" /></p>
   </details>

2. <details><summary><strong>Enable 3rd-party connections and reveal the token</strong></summary>

   1. *Settings → Advanced Settings* (dealer code; the installer code *might* work) *→ Installation → Devices → Wi-Fi Devices → 3rd Party Connections*.
   2. Tick **Control4**. The panel reboots.
   3. Come back to the same menu and tap **Reveal secure token**. Note it: this is your `panel_token`.
   4. If the token ever leaks, tap **Regenerate secure token** and update `panel_token`.

   <p align="center"><img src="./docs/images/qolsys-3rd-party-connections.png" alt="Qolsys documentation: 3rd party connections" width="738" /></p>
   </details>

> [!TIP]
> Give the panel a fixed IP address (a DHCP reservation on your router) so that `panel_host` never changes.

### 4. Configure `apps.yaml`

The minimum configuration is:

```yaml
qolsys_panel:            # app name; any unique name works (one per panel)
  module: gateway        # do not change
  class: QolsysGateway   # do not change
  panel_host: 192.168.1.50          # panel IP or hostname, reachable from AppDaemon
  panel_token: !secret qolsys_token # the Control4 secure token from step 3
```

Most people also set `panel_user_code`, so that Home Assistant can disarm the panel. See the [configuration reference](#configuration-reference) and the [rules for codes](#rules-for-codes).

### 5. Restart and verify

Restart AppDaemon, then check:

1. **The AppDaemon log** shows `Establishing connection to <panel_host>:12345`, then `TCP keep-alive enabled`, then panel events. A repeating `error while listening` or `Connection closed by the panel` points to a wrong host or token, or a network problem (see [Troubleshooting](#troubleshooting)).
2. **Home Assistant** has a **Qolsys Panel** device under *Settings → Devices & services → MQTT*, with an `alarm_control_panel` per partition and a `binary_sensor` per sensor. None of them should be `unavailable`.


## Configuration reference

All options go under your app's key in `apps.yaml`. `null` means the option is unset.

### Panel connection

| Option | Default | Description |
|---|---|---|
| `panel_host` | **required** | Hostname or IP of the panel. Must be reachable from AppDaemon. |
| `panel_token` | **required** | Control4 secure token from the panel ([step 3](#3-enable-control4-on-the-panel)). |
| `panel_port` | `null` (= `12345`) | Control4 port. Only change it for NAT or port-forwarding setups. |
| `panel_mac` | `null` | Panel MAC address. Used to link the Home Assistant device with other integrations, such as your router. If unset, it's resolved with ARP, which needs the `arp` tool and host networking. Set it explicitly when AppDaemon runs in a container. |

### Arming behaviour

| Option | Default | Description |
|---|---|---|
| `arm_away_exit_delay` | `null` | Exit delay in seconds when arming away from Home Assistant. `0` arms instantly; `null` uses the panel's default. Note: with *Auto Stay* enabled on the panel, an exit delay with no door opened or closed results in *Arm Stay*. |
| `arm_stay_exit_delay` | `null` | Same as above, for arming stay. |
| `arm_away_bypass` | `null` | Bypass open sensors when arming away from Home Assistant. `true` always bypasses, `false` never does, and `null` lets the panel decide. Bypassed sensors are ignored until the next arming. |
| `arm_stay_bypass` | `null` | Same as above, for arming stay. |
| `arm_type_custom_bypass` | `arm_away` | Mode used for Home Assistant's `ARM_CUSTOM_BYPASS`: `arm_away` or `arm_stay`. It always bypasses open sensors. |

### Codes and the Home Assistant UI

| Option | Default | Description |
|---|---|---|
| `panel_user_code` | `null` | A valid panel user code that the gateway sends to disarm, and to arm when *secure arm* is on. Use a dedicated user code so you can rotate it. |
| `ha_user_code` | `null` | A different code to type in Home Assistant than the panel code. Numeric codes show a keypad; other codes show a text box. |
| `ha_check_user_code` | `true` | `true`: Home Assistant checks the code locally, so it never travels over MQTT. `false`: the code is sent to the gateway, which checks it. |
| `code_arm_required` | `false` | Require a code to arm. |
| `code_disarm_required` | `false` | Require a code to disarm. |
| `code_trigger_required` | `false` | Require a code to trigger the alarm. |
| `default_trigger_command` | `null` (= `TRIGGER`) | Command sent when you trigger from Home Assistant: `TRIGGER`, `TRIGGER_AUXILIARY`, `TRIGGER_FIRE` or `TRIGGER_POLICE` ([details](./docs/qolsysgw-control-commands.md)). |

#### Rules for codes

These rules are enforced at startup by `qolsys/config.py`:

- **Without `panel_user_code`:**
  - `ha_user_code`, `code_arm_required` and `code_trigger_required` are **errors**, because the panel can't check codes on arm or trigger.
  - `ha_check_user_code` is forced to `false`.
  - `code_disarm_required` is forced to `true`. The code typed in Home Assistant is what gets sent to the panel to disarm.
- **With `panel_user_code`:** Home Assistant (or the gateway, if `ha_check_user_code: false`) checks the typed code against `ha_user_code` if it's set, otherwise against `panel_user_code`. The gateway always disarms the panel with `panel_user_code`.

### Entities

| Option | Default | Description |
|---|---|---|
| `panel_unique_id` | `qolsys_panel` | Base unique ID for the device and every entity. Change it **before** first use, or when running several panels. Changing it later creates new entities. |
| `panel_device_name` | `Qolsys Panel` | Device name advertised to Home Assistant. You can rename it in the UI afterwards. |
| `default_sensor_device_class` | `safety` | Device class for panel sensor types that the gateway doesn't map explicitly. With `null`, unmapped sensors are not created. |
| `enable_static_sensors_by_default` | `false` | Enable sensors the panel never updates, such as Bluetooth presence, by default. You can still enable or disable each one in Home Assistant. |

### MQTT and AppDaemon

| Option | Default | Description |
|---|---|---|
| `mqtt_namespace` | `mqtt` | AppDaemon MQTT plugin namespace. Must match `namespace:` in `appdaemon.yaml`. |
| `mqtt_retain` | `true` | Retain availability and state messages, so Home Assistant gets them even if it subscribes late. AppDaemon's MQTT `birth_topic` and `will_topic` must be the same, so that AppDaemon going offline also marks the entities offline. |
| `discovery_topic` | `homeassistant` | Home Assistant MQTT discovery prefix. Must match `discovery_prefix` in Home Assistant. |
| `control_topic` | `{discovery_topic}/alarm_control_panel/{panel_unique_id}/set` | Topic for commands from Home Assistant. `{discovery_topic}` and `{panel_unique_id}` are substituted. |
| `event_topic` | `qolsys/{panel_unique_id}/event` | Topic where panel events are published and read back. `{panel_unique_id}` is substituted. |
| `user_control_token` | `null` | A fixed token accepted on the control topic in addition to the session token. Use it to send [control commands](./docs/qolsysgw-control-commands.md) from your own automations. `null` disables it. |

<details><summary>Full example with every option</summary>

```yaml
qolsys_panel:
  module: gateway
  class: QolsysGateway

  # Panel connection
  panel_host: 192.168.1.50
  panel_token: !secret qolsys_token
  panel_port: 12345
  panel_mac: aa:bb:cc:dd:11:22

  # Arming behaviour
  arm_away_exit_delay: 0          # automations arm instantly
  arm_stay_exit_delay: null       # panel default
  arm_away_bypass: true
  arm_stay_bypass: false
  arm_type_custom_bypass: arm_away

  # Codes and the Home Assistant UI
  panel_user_code: !secret qolsys_user_code
  ha_user_code: null
  ha_check_user_code: true
  code_arm_required: false
  code_disarm_required: true
  code_trigger_required: false
  default_trigger_command: TRIGGER_POLICE

  # Entities
  panel_unique_id: qolsys_panel
  panel_device_name: Qolsys Panel
  default_sensor_device_class: safety
  enable_static_sensors_by_default: false

  # MQTT and AppDaemon
  mqtt_namespace: mqtt
  mqtt_retain: true
  discovery_topic: homeassistant
  control_topic: "{discovery_topic}/alarm_control_panel/{panel_unique_id}/set"
  event_topic: "qolsys/{panel_unique_id}/event"
  user_control_token: null
```
</details>


## Entities and control commands

- **[Entities and attributes](./docs/qolsysgw-entities.md).** Covers the `last_error` sensor, and the partition attributes `secure_arm`, `alarm_type`, `last_error_*` and `disarm_failed`. It also lists the per-sensor attributes.
- **[Control commands](./docs/qolsysgw-control-commands.md).** Covers `DISARM`, `ARM_AWAY`, `ARM_HOME`, `ARM_NIGHT`, `ARM_VACATION`, `ARM_CUSTOM_BYPASS` and the `TRIGGER*` commands, with their payloads for the control topic.
- **[Known panel interactions](./docs/qolsys-panel-interactions.md).** Documents the raw Control4 messages and events.


## Troubleshooting

| Symptom | Likely cause | What to do |
|---|---|---|
| Entities flip to `unavailable` every few minutes | Keep-alive stopped. This is upstream's bug, and the fork fixes it. | Make sure you're running this fork, then restart AppDaemon. The log should show `TCP keep-alive enabled`. |
| `error while listening` repeats; nothing connects | Wrong `panel_host`, Control4 disabled, or the token changed | Ping the panel from the AppDaemon host. Re-check [step 3](#3-enable-control4-on-the-panel), and update `panel_token` if it was regenerated. |
| HACS shows the update as installed, but the old code still runs | The AppDaemon add-on reads a different apps folder | Set `app_dir`; see [AppDaemon add-on users](#with-hacs-recommended). |
| `Error trying to get the mac address` in the log; the device has no MAC in Home Assistant | No `arp` tool or host networking in the container (harmless) | Set `panel_mac` explicitly. |
| Disarm fails, and the partition's `last_error_desc` says `Invalid usercode` | `panel_user_code` isn't a valid panel user | Add the code as a user on the panel, or fix `panel_user_code`. |
| `Missing mandatory configuration key` / `Cannot use '…' if …` at startup | Missing or conflicting options | See the [configuration reference](#configuration-reference) and the [rules for codes](#rules-for-codes). |
| No entities appear at all | MQTT discovery prefix or namespace mismatch | Check `discovery_topic` against Home Assistant's `discovery_prefix`, and `mqtt_namespace` against `appdaemon.yaml`. |

To find the cause, look in the **AppDaemon log**. For every message the gateway sends and receives, set `log_level: DEBUG` on the app in `apps.yaml` (the panel token and user codes are redacted).


## For developers and AI agents

Read **[AGENTS.md](AGENTS.md)** before changing anything. It covers the repository layout, the rules, the test commands that match CI, syncing with upstream, and deployment. The essentials:

- **`main` is deployed.** HACS users track `main`, so every merge is a release. Work on a branch and open a PR.
- **The external contract is frozen.** MQTT topics, discovery payloads, `unique_id`s and entity IDs, `apps.yaml` option names and defaults, and panel messages must stay stable without explicit sign-off.
- **Where things live:**

  | File | What it handles |
  |---|---|
  | `apps/qolsysgw/gateway.py` | The app entry point |
  | `qolsys/config.py` | Options, defaults and the [code rules](#rules-for-codes) |
  | `qolsys/socket.py` | Panel connection, keep-alive and reconnect |
  | `qolsys/events.py`, `qolsys/actions.py` | Panel protocol |
  | `mqtt/updater.py` | Discovery, state and availability payloads |
  | `mqtt/listener.py` | Event and control topics |

- **Tests:**

  ```bash
  pip install -r tests/requirements.txt flake8 pytest pytest-subtests pytest-clarity
  flake8 apps/ tests/
  pytest --cache-clear tests/unit/ tests/integration/
  ```

  End-to-end tests (`tests/end-to-end/`) need Docker, and they run in CI.


## Acknowledgements and license

- **Original author:** Qolsys Gateway was written by Raphaël Beamonte ([@XaF](https://github.com/XaF)) and the [upstream contributors](https://github.com/XaF/qolsysgw/graphs/contributors). This fork builds on their work, and fixes of general interest are offered back upstream.
- **Earlier work:** the Control4 approach was first worked out in the [Home Assistant community thread][hass-community-thread]. [`ad-qolsys`][ad-qolsys] by [@roopesh][roopesh] inspired the original project, which shares no code with it.
- **License:** MIT, see [LICENSE](LICENSE).


<!-- Links, sorted alphabetically -->
[ad-qolsys]: https://github.com/roopesh/ad-qolsys
[appdaemon-docker]: https://hub.docker.com/r/acockburn/appdaemon/
[appdaemon-hass-plugin]: https://appdaemon.readthedocs.io/en/latest/CONFIGURE.html#configuration-of-the-hass-plugin
[appdaemon-install]: https://appdaemon.readthedocs.io/en/latest/INSTALL.html
[appdaemon-mqtt-plugin]: https://appdaemon.readthedocs.io/en/latest/CONFIGURE.html#configuration-of-the-mqtt-plugin
[appdaemon]: https://github.com/AppDaemon/appdaemon
[hass-community-thread]: https://community.home-assistant.io/t/qolsys-iq-panel-2-and-3rd-party-integration/231405
[hass-install]: https://www.home-assistant.io/installation/
[hass-mqtt-broker]: https://www.home-assistant.io/docs/mqtt/broker
[hass-mqtt-discovery]: https://www.home-assistant.io/docs/mqtt/discovery/
[hass]: https://www.home-assistant.io/
[mqtt-docker]: https://hub.docker.com/_/eclipse-mosquitto
[qolsys-panel-2]: https://qolsys.com/iq-panel-2/
[qolsys-panel-2-plus]: https://qolsys.com/iq-panel-2-plus/
[qolsys-panel-4]: https://qolsys.com/iq-panel-4/
[roopesh]: https://github.com/roopesh
