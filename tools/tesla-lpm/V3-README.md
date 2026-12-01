# Tesla LPM v3 — full staged autonomous parking control

**State:** implementation for staged verification. GitHub CI has *no car, no Tesla OAuth, no Fleet requests*; a green CI is not evidence a command worked on a real vehicle.

## Intended autonomous policy

- On a completed parking event **at Home**, low-power mode **ON**, regardless of battery.
- **Away**: battery **>=25% → OFF**, **<25% → ON**.
- **Driving, user inside, doors open, Sentry on when enabling LPM, climate/keeper/preconditioning running, invalid telemetry, geofence boundary, unpaired virtual key, or offline car → no actuation**.
- No automatic command in **July or August in Europe/Istanbul**.
- One completed drive ID may create at most one budgeted live data read and one command attempt; no retry after ambiguous outcomes.
- Cars without reliable telemetry intentionally do nothing rather than weaken safety.

## Dataflow and persistence

1. `lpm_daemon.py --mode observe` runs as systemd, checks **local TeslaMate PostgreSQL** every 30s (one lightweight read-only SELECT), watches completed drives even when MQTT state stays `online`.
2. Starting baseline is stored atomically in `~/.config/tesla-lpm/park-watch-car-1.json` mode 0600; previous drives are ignored. An event is settled at >=150s and considered at most 20 minutes old. If local park safety evidence is still inconclusive, the daemon retries the **local-only** decision until the time window closes.
3. `park_watcher.dry_plan` uses two independent local TeslaMate DB evidence paths and home geofence. Candidate target is calculated using the battery rule, but cannot authorize physical changes.
4. Only with **both** a separately requested `--mode actuate` and secure 0600 private gate may `event_controller.execute_once` reserve the one-shot `vehicle_data` Fleet call. The Fleet response must pass fresh block timestamps, P/speed, presence, door, location, Sentry/climate safeguards, and DB recheck.
5. `command_transport.send_once` verifies key pairing, local official Tesla CLI Docker image, private key and double gate, claims the event permanently **before** sending, reserves a single command cost, runs official Tesla CLI `low-power-mode on|off` and never retries. Tesla's CLI ACK is **not** physical status proof.

No active power management is performed by the systemd `observe` mode. Existing TeslaMate and observer services are not modified. To switch service modes, use the separately installed `manage-v3.sh`, not a background file flag.

## Local costs and limitations

- Official Tesla Fleet API pricing seen on 2026-12-01: data request $0.002; command $0.001; wake $0.02. Tesla provides an advertised $10/month discount for small developers (Tesla Developer billing docs). The program **never calls wake**.
- `api_budget.py` stores a private sqlite ledger with a $9.50 estimated monthly stop, daily event cap and monthly cap. It **does not know** other app traffic, taxes, billing adjustments, charges outside this application, or Tesla account usage.
- Tesla Developer account's separate billing limit (if available/configured) is the account-level protection. No program can promise a zero actual bill from this local estimated ledger.
- The official `tesla/vehicle-command` Docker image is checked **without internet-to-car communications** before enabling; the installer may fetch it from Docker Hub.
- Real vehicle feature and firmware support, the effect of the Tesla app's additional confirmation prompt, Fleet API endpoint latency, and vehicle acceptance cannot be proven by CI and require a separately authorized live test.

## Safe deployment path

1. Run `install-v3.sh` from a **pinned repository commit**. It fetches modules/tests into a temporary stage, compiles, runs offline tests, probes local DB, backs up existing code, installs control script and changes only `tesla-lpm-park-watch.service` to **observe** mode.
2. Inspect `journalctl -u tesla-lpm-park-watch.service` and `bash ~/tesla-lpm/manage-v3.sh status`. Check the next normal parking event for `KURU_TEST` / `BEKLE`.
3. Only after that and explicit user approval, review Tesla account billing cap and invoke `bash ~/tesla-lpm/manage-v3.sh enable`, which requires an exact typed billing/vehicle consent. **No system run performs this step automatically.**
4. Emergency/local switch off: `bash ~/tesla-lpm/manage-v3.sh disable`. This removes the actuation gate and reverts systemd to observe mode (does not change current vehicle LPM).
