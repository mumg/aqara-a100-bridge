# Aqara A100 / Hub M2 MQTT protocol notes

This document contains an anonymized mapping. Network addresses, device identifiers, wall-clock timestamps, and credential slot numbers have been removed.

## Connection

- Broker: configured by the user, TCP port `1883` in the observed setup
- Authentication/TLS: none observed in the tested local setup
- Event topic: `zigbee/send`
- Command topic: `zigbee/recv`
- Hub keepalive topic: `broker/ping` (about every 20 seconds)
- Lock DID: configured by the user

## Confirmed state resources

| Resource/event | Value | Meaning |
|---|---:|---|
| `13.31.85` | `0` | Main lock disengaged |
| `13.31.85` | `1` | Main lock engaged |
| `13.17.85` | `0` | Door-open group |
| `13.17.85` | `1` | Door-closed group |
| `13.19.85` | `0` | Door-open group |
| `13.19.85` | `1` | Door-closed group |
| `13.88.85` | `2` | Door opened |
| `13.88.85` | `3` | Door closed |
| `13.88.85` | `4` | Locked |
| `13.88.85` | `6` | Temporary external authorization window |
| `13.88.85` | `8` | Authorized outside-handle use |
| `8.0.2007` | `0..255` | Zigbee LQI, not battery percentage |

Binary `8.0.2264` events duplicate the state reports:

- subtype `0xa0` — unlock
- subtype `0xa1` — lock
- subtype `0xa4` — inside-handle unlock
- prefix `07000500` — door open
- prefix `07000501` — door closed
- final four bytes — little-endian device timestamp

## Authentication events

Successful credential records use a 32-bit value with this observed layout:

```text
0xSSMMIIII
```

- `SS` — result/status; `0x80` was observed for success
- `MM` — authentication method
- `IIII` — local credential slot identifier

The credential slot is metadata, not the fingerprint or PIN itself. The PIN value is not published over MQTT.

| Method | Resource | Value pattern | Binary subtype |
|---|---|---|---:|
| Fingerprint | `13.42.85` | `0x8001IIII` | `0x20` |
| PIN | `13.43.85` | `0x8002IIII` | `0x10` |

`13.18.85` was `0` for fingerprint and `1` for PIN in the controlled tests.

Rejected authentication is reported through `13.37.85`:

- `1` — PIN/password rejected
- `2` — fingerprint rejected

## Alarm events

`13.32.85` contains an alarm code. The controlled test confirmed:

- `0xc0de0009` — lock was not engaged before the configured timeout

The bridge also contains the public Xiaomi/Aqara error-code table for common wrong-credential, tamper, low-battery, and sensor/mechanical alarms.

## State reads

`openmiio_agent` uses `zigbee/recv` for commands and `zigbee/send` for reports. The broker accepted read-only `cmd: read` requests for the lock, door, event, and link-quality resources, but this A100 did not produce `read_rsp` while idle or during a keypad wake window.

The bridge therefore restores persisted last-known values after restart and publishes standard Wiren Board `meta/error = r` markers until fresh lock and door state events arrive.
