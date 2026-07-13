"""Stateful decoder for Aqara A100 Lumi resource reports."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Iterable


ACTION_CODES = {
    2: "door_opened",
    3: "door_closed",
    4: "locked",
    6: "authorization_window",
    8: "outside_handle",
}

AUTH_FAILURES = {
    1: "pin",
    2: "fingerprint",
}

ALARMS = {
    0xC0DE0000: "frequent_wrong_pin",
    0xC0DE0001: "frequent_wrong_fingerprint",
    0xC0DE0002: "pin_input_timeout",
    0xC0DE0003: "lock_picking",
    0xC0DE0004: "reset_button_pressed",
    0xC0DE0005: "frequent_wrong_key",
    0xC0DE0006: "foreign_body_in_keyhole",
    0xC0DE0007: "key_not_removed",
    0xC0DE0008: "frequent_wrong_nfc",
    0xC0DE0009: "not_locked_in_time",
    0xC0DE000A: "frequent_multi_method_failure",
    0xC0DE000B: "frequent_face_failure",
    0xC0DE000C: "frequent_vein_failure",
    0xC0DE000D: "coercion_alarm",
    0xC0DE000E: "inside_unlock_after_arming",
    0xC0DE000F: "frequent_palmprint_failure",
    0xC0DE0010: "safe_moved",
    0xC0DE1000: "battery_below_10_percent",
    0xC0DE1001: "battery_below_5_percent",
    0xC0DE1002: "fingerprint_sensor_fault",
    0xC0DE1003: "accessory_battery_low",
    0xC0DE1004: "mechanical_failure",
    0xC0DE1005: "lock_sensor_fault",
}


@dataclass
class DecodeResult:
    updates: dict[str, Any] = field(default_factory=dict)
    unknown_resources: list[dict[str, Any]] = field(default_factory=list)


def decode_credential(value: int) -> dict[str, int]:
    """Decode the 0xSSMMIIII credential record observed on the A100."""
    value = int(value)
    return {
        "status": (value >> 24) & 0xFF,
        "method_code": (value >> 16) & 0xFF,
        "credential_id": value & 0xFFFF,
    }


def iter_resources(message: dict[str, Any], expected_did: str) -> Iterable[tuple[str, Any]]:
    cmd = message.get("cmd")
    if cmd == "heartbeat":
        for device in message.get("params", []):
            if device.get("did") != expected_did:
                continue
            for item in device.get("res_list", []):
                if "res_name" in item:
                    yield item["res_name"], item.get("value")
        return

    if cmd not in ("report", "read_rsp") or message.get("did") != expected_did:
        return

    for key in ("params", "results"):
        for item in message.get(key, []):
            if "res_name" in item and item.get("error_code", 0) == 0:
                yield item["res_name"], item.get("value")


class A100Decoder:
    """Translate Lumi resources into stable, automation-friendly fields."""

    def __init__(self, did: str, initial_state: dict[str, Any] | None = None):
        self.did = did
        self.state: dict[str, Any] = dict(initial_state or {})

    def _set(self, result: DecodeResult, key: str, value: Any) -> None:
        if self.state.get(key) != value:
            self.state[key] = value
            result.updates[key] = value

    def _refresh_door_state(self, result: DecodeResult) -> None:
        first = self.state.get("door_sensor_13_17")
        second = self.state.get("door_sensor_13_19")

        if first is not None and second is not None:
            mismatch = first != second
            self._set(result, "sensor_mismatch", mismatch)
            if not mismatch:
                self._set(result, "door_open", not bool(first))
        elif first is not None:
            self._set(result, "door_open", not bool(first))
        elif second is not None:
            self._set(result, "door_open", not bool(second))

    def _refresh_overall_freshness(self, result: DecodeResult) -> None:
        fresh = bool(self.state.get("door_state_fresh")) and bool(self.state.get("lock_state_fresh"))
        self._set(result, "state_fresh", fresh)

    def feed(self, message: dict[str, Any]) -> DecodeResult:
        result = DecodeResult()
        resources = list(iter_resources(message, self.did))
        if not resources:
            return result

        if "rssi" in message:
            self._set(result, "rssi", int(message["rssi"]))

        timestamp_ms = message.get("time")
        if isinstance(timestamp_ms, (int, float)):
            self._set(result, "last_event", int(timestamp_ms // 1000))

        for resource, value in resources:
            if resource == "13.31.85":
                locked = bool(int(value))
                self._set(result, "locked", locked)
                self._set(result, "lock_state_fresh", True)
                self._set(result, "last_action", "locked" if locked else "unlocked")

            elif resource in ("13.17.85", "13.19.85"):
                key = "door_sensor_13_17" if resource == "13.17.85" else "door_sensor_13_19"
                self._set(result, key, int(value))
                self._set(result, "door_state_fresh", True)
                self._refresh_door_state(result)

            elif resource == "13.88.85":
                code = int(value)
                action = ACTION_CODES.get(code, f"action_{code}")
                self._set(result, "action_code", code)
                self._set(result, "last_action", action)
                if code == 2:
                    self._set(result, "door_open", True)
                    self._set(result, "door_state_fresh", True)
                elif code == 3:
                    self._set(result, "door_open", False)
                    self._set(result, "door_state_fresh", True)
                elif code == 4:
                    self._set(result, "locked", True)
                    self._set(result, "lock_state_fresh", True)

            elif resource in ("13.42.85", "13.43.85"):
                method = "fingerprint" if resource == "13.42.85" else "pin"
                record = decode_credential(int(value))
                self._set(result, "last_auth_method", method)
                self._set(result, "last_auth_success", record["status"] == 0x80)
                self._set(result, "last_credential_id", record["credential_id"])
                self._set(result, "last_auth_method_code", record["method_code"])

            elif resource == "13.37.85":
                code = int(value)
                method = AUTH_FAILURES.get(code, f"method_{code}")
                self._set(result, "last_auth_method", method)
                self._set(result, "last_auth_success", False)
                self._set(result, "last_auth_failure", method)
                self._set(result, "last_action", "authorization_failed")

            elif resource == "13.32.85":
                code = int(value)
                reason = ALARMS.get(code, f"alarm_0x{code:08x}")
                self._set(result, "alarm", True)
                self._set(result, "alarm_code", code)
                self._set(result, "alarm_reason", reason)
                self._set(result, "last_action", "alarm")

            elif resource == "8.0.2007":
                # Lumi integration sources identify this resource as Zigbee LQI.
                self._set(result, "link_quality", int(value))

            elif resource == "13.62.85":
                self._set(result, "device_last_event", int(value))

            elif resource == "8.0.2264":
                self._set(result, "last_raw_event", str(value))

            else:
                result.unknown_resources.append({"res_name": resource, "value": value})

        self._refresh_overall_freshness(result)
        return result
