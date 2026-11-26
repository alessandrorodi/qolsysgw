# AGENTS.md: how to work on this fork

These are instructions for AI coding agents and for people contributing to this repository.

## What this is

- **qolsysgw** is an [AppDaemon](https://appdaemon.readthedocs.io/) app. It bridges a Qolsys IQ alarm panel (a TLS socket on port 12345) to Home Assistant through MQTT discovery.
- This repository is a **maintained fork** of [XaF/qolsysgw](https://github.com/XaF/qolsysgw); see the notice at the top of `README.md`. Upstream is configured as the `upstream` remote.
- **`main` is live.** The owner's Home Assistant installs this repository's `main` branch through HACS. The fork has no releases, so HACS tracks the branch. Every merge into `main` becomes an update for a real alarm system.

## Layout

| Path | What it is |
|---|---|
| `apps/qolsysgw/gateway.py` | The AppDaemon app (`QolsysGateway`). Loads config, wires MQTT listeners and starts the panel socket tasks. |
| `apps/qolsysgw/qolsys/socket.py` | The panel connection: TLS connect, keep-alive, TCP keep-alive, and the reconnect loop. |
| `apps/qolsysgw/qolsys/` | The panel model and protocol: `events.py`, `actions.py`, `sensors.py`, `partition.py`, `state.py`, `control.py`, `config.py`, `exceptions.py`, `observable.py` and `utils.py`. |
| `apps/qolsysgw/mqtt/` | MQTT discovery and state publishing (`updater.py`, `listener.py`, …). |
| `tests/unit/`, `tests/integration/` | Fast tests. `tests/mock_modules/` stubs AppDaemon. |
| `tests/end-to-end/` | Full-stack tests run in CI with Docker (see `.github/workflows/build.yaml`). |

## Rules

1. **Never push to `main` directly.** Work on a branch (`fix/…`, `feat/…`, `docs/…`), open a PR against `alessandrorodi/qolsysgw`, and get the owner's OK before merging.
2. **Keep the external contract stable.** Don't change any of the following without explicit sign-off: MQTT topics, discovery payloads, `unique_id`s and entity IDs, `apps.yaml` option names and defaults, or the messages sent to the panel. Users' Home Assistant entities (for example `alarm_control_panel.qolsys_panel_partition1`) and their automations depend on them.
3. **It's a security system, so fail safe.**
   - Never silently swallow errors in arm, disarm or trigger paths.
   - Prefer reconnecting over sitting in an unknown state.
   - Entities must go `unavailable` while the panel link is down, not keep showing stale values.
4. **TLS uses `CERT_NONE` on purpose,** because the panel ships a self-signed certificate. Don't "fix" this without a certificate-pinning plan that works for existing installs.
5. **No secrets in the repo.** Panel tokens, user codes and MQTT credentials belong in the user's `apps.yaml` / `appdaemon.yaml`.
6. **Keep diffs focused.** One concern per commit, with tests for every fix. Behaviour-preserving refactors stay separate from bug fixes.

## Development

```bash
python -m venv .venv && . .venv/bin/activate      # Python >= 3.8
pip install -r tests/requirements.txt flake8 pytest pytest-subtests pytest-clarity
flake8 apps/ tests/
pytest --cache-clear tests/unit/ tests/integration/
```

- These match the `unit-integration-tests` job in `.github/workflows/build.yaml`.
- End-to-end tests (`tests/end-to-end/`) need Docker; CI runs them.
- `apps/qolsysgw/qolsys/socket.py` shadows Python's stdlib `socket` module if a script runs with that folder on `sys.path`. Run from the repo root, or use `python -I`.

## Syncing with upstream

```bash
git fetch upstream
git switch -c sync/upstream-YYYY-MM-DD origin/main
git merge upstream/main        # resolve, run the tests, open a PR into main
```

Fixes that are useful to everyone should also be offered upstream: open a PR from a branch based on `upstream/main`. Ask the owner first, since that posts publicly under their account.

## Deploying (the owner's install)

1. Set up HACS:
   - HACS → Custom repositories → `https://github.com/alessandrorodi/qolsysgw`, category **AppDaemon**.
   - HACS installs to `/config/appdaemon/apps/qolsysgw`.
2. The AppDaemon add-on reads apps from its own `addon_configs` folder by default. So `appdaemon.yaml` must contain `app_dir: /homeassistant/appdaemon/apps`, with `apps.yaml` in that folder. Otherwise HACS updates never reach the running app.
3. After a merge into `main`:
   1. Install the HACS update (it's labelled with the commit SHA).
   2. Restart the AppDaemon add-on.
   3. Check its log for `Establishing connection to <panel>:12345` and `TCP keep-alive enabled`.
   4. Check that the alarm entity shows a real state, not `unavailable`.
