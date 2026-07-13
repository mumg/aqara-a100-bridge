# Aqara A100 → Wiren Board bridge

This project translates local MQTT reports from an Aqara A100 connected to an Aqara Hub M2 into retained Wiren Board controls.

The current version is deliberately read-only. It exposes lock state, door state, authentication events, alarms, RSSI, and Zigbee link quality. It does **not** create a writable `/on` control and cannot remotely unlock the door until a genuine Aqara control packet has been captured and verified.

## Configuration

- Aqara M2 MQTT host: set `source.host` in `/etc/aqara-a100-bridge.json`
- A100 DID: set `source.did` in `/etc/aqara-a100-bridge.json`
- Aqara reports: `zigbee/send`
- Wiren Board device: `/devices/aqara_a100`

See [PROTOCOL.md](PROTOCOL.md) for the captured resource mapping.

## Install on Wiren Board

The simplest installation method is the Debian package:

```sh
apt install ./aqara-a100-wb-bridge_0.1.3_all.deb
editor /etc/aqara-a100-bridge.json
systemctl enable --now aqara-a100-bridge
systemctl status aqara-a100-bridge
```

The package installs `/etc/aqara-a100-bridge.json` as a conffile. On a clean installation it leaves the service disabled until the `REPLACE_WITH_...` placeholders are replaced. For a manual/venv installation instead:

```sh
mkdir -p /opt/aqara-a100-bridge
cp aqara_a100_bridge.py aqara_protocol.py requirements.txt /opt/aqara-a100-bridge/
python3 -m venv /opt/aqara-a100-bridge/venv
/opt/aqara-a100-bridge/venv/bin/pip install -r /opt/aqara-a100-bridge/requirements.txt
cp config.example.json /etc/aqara-a100-bridge.json
cp aqara-a100-bridge.service /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now aqara-a100-bridge
```

If the Wiren Board MQTT broker requires authentication, add `username` and `password` to the `wirenboard` object. The same optional keys are supported in `source`.

Check the service:

```sh
systemctl status aqara-a100-bridge
journalctl -u aqara-a100-bridge -f
mosquitto_sub -h 127.0.0.1 -t '/devices/aqara_a100/#' -v
```

## State recovery

The A100 did not answer Lumi `cmd: read` requests, including requests sent once per second while the keypad was awake. The bridge therefore stores the last state atomically in `/var/lib/aqara-a100-bridge/state.json`.

After restart, retained values are restored with `state_fresh = 0`. Door and lock freshness are tracked separately in `door_state_fresh` and `lock_state_fresh`; `state_fresh` becomes `1` only when both have been observed live. Until then, the corresponding `door_open` or `locked` control also carries the standard Wiren Board `meta/error = r` flag. Automations that require current physical state should check these flags.

The `alarm` control is a 30-second pulse by default; `alarm_reason` remains available as the last reported reason. Change `alarm_hold_seconds` in the configuration if needed.

## Test

```sh
python3 -m unittest discover -s tests -v
```
