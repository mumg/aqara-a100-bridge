#!/usr/bin/env python3
"""MQTT bridge from Aqara Hub M2/A100 events to Wiren Board controls."""

from __future__ import annotations

import argparse
import json
import logging
import os
import signal
import threading
from pathlib import Path
from typing import Any

import paho.mqtt.client as mqtt

from aqara_protocol import A100Decoder


LOG = logging.getLogger("aqara-a100-bridge")


CONTROL_META: dict[str, dict[str, Any]] = {
    "door_open": {"type": "switch", "readonly": True, "order": 1, "title": {"en": "Door open", "ru": "Дверь открыта"}},
    "locked": {"type": "switch", "readonly": True, "order": 2, "title": {"en": "Locked", "ru": "Замок заперт"}},
    "state_fresh": {"type": "switch", "readonly": True, "order": 3, "title": {"en": "Door and lock state live", "ru": "Состояние двери и замка актуально"}},
    "door_state_fresh": {"type": "switch", "readonly": True, "order": 4, "title": {"en": "Door state live", "ru": "Состояние двери актуально"}},
    "lock_state_fresh": {"type": "switch", "readonly": True, "order": 5, "title": {"en": "Lock state live", "ru": "Состояние замка актуально"}},
    "source_connected": {"type": "switch", "readonly": True, "order": 6, "title": {"en": "M2 MQTT connected", "ru": "Связь с MQTT M2"}},
    "last_action": {"type": "text", "readonly": True, "order": 7, "title": {"en": "Last action", "ru": "Последнее действие"}},
    "last_auth_method": {"type": "text", "readonly": True, "order": 6, "title": {"en": "Authentication method", "ru": "Способ авторизации"}},
    "last_auth_success": {"type": "switch", "readonly": True, "order": 7, "title": {"en": "Authentication successful", "ru": "Авторизация успешна"}},
    "last_credential_id": {"type": "value", "readonly": True, "order": 8, "title": {"en": "Credential slot", "ru": "Номер ключа пользователя"}},
    "last_auth_failure": {"type": "text", "readonly": True, "order": 9, "title": {"en": "Last authentication failure", "ru": "Последняя ошибка авторизации"}},
    "alarm": {"type": "alarm", "readonly": True, "order": 10, "title": {"en": "Alarm", "ru": "Тревога"}},
    "alarm_reason": {"type": "text", "readonly": True, "order": 11, "title": {"en": "Alarm reason", "ru": "Причина тревоги"}},
    "sensor_mismatch": {"type": "alarm", "readonly": True, "order": 12, "title": {"en": "Door sensor mismatch", "ru": "Расхождение датчиков двери"}},
    "rssi": {"type": "value", "units": "dB", "readonly": True, "order": 13, "title": {"en": "RSSI", "ru": "Уровень сигнала RSSI"}},
    "link_quality": {"type": "value", "min": 0, "max": 255, "readonly": True, "order": 14, "title": {"en": "Zigbee link quality", "ru": "Качество связи Zigbee"}},
    "last_event": {"type": "unixtime", "readonly": True, "order": 15, "title": {"en": "Last hub event", "ru": "Последнее событие хаба"}},
    "device_last_event": {"type": "unixtime", "readonly": True, "order": 16, "title": {"en": "Last lock event", "ru": "Последнее событие замка"}},
    "last_raw_event": {"type": "text", "readonly": True, "hidden": True, "order": 90, "title": {"en": "Raw lock event", "ru": "Сырое событие замка"}},
}

PUBLISHED_CONTROLS = set(CONTROL_META)


def mqtt_client(client_id: str) -> mqtt.Client:
    try:
        return mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=client_id)
    except AttributeError:  # paho-mqtt 1.x on older Wiren Board images
        return mqtt.Client(client_id=client_id)


def reason_code_value(reason: Any) -> int:
    return int(getattr(reason, "value", reason))


def configure_auth(client: mqtt.Client, config: dict[str, Any]) -> None:
    username = config.get("username")
    if username:
        client.username_pw_set(username, config.get("password"))


def load_json(path: Path, default: dict[str, Any]) -> dict[str, Any]:
    try:
        with path.open("r", encoding="utf-8") as source:
            value = json.load(source)
            return value if isinstance(value, dict) else default
    except FileNotFoundError:
        return default
    except (OSError, json.JSONDecodeError):
        LOG.exception("Cannot load %s", path)
        return default


def atomic_save(path: Path, value: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    with temporary.open("w", encoding="utf-8") as target:
        json.dump(value, target, ensure_ascii=False, sort_keys=True, indent=2)
        target.flush()
        os.fsync(target.fileno())
    os.replace(temporary, path)


class WirenBoardPublisher:
    def __init__(self, config: dict[str, Any], state: dict[str, Any]):
        self.config = config
        self.state = state
        self.device_id = config.get("device_id", "aqara_a100")
        self.prefix = f"/devices/{self.device_id}"
        self.connected = False
        self.client = mqtt_client(config.get("client_id", "aqara-a100-wb"))
        configure_auth(self.client, config)
        self.client.will_set(f"{self.prefix}/meta/error", "r", qos=1, retain=True)
        self.client.on_connect = self._on_connect
        self.client.on_disconnect = self._on_disconnect

    def _on_connect(self, client: mqtt.Client, userdata: Any, flags: Any, rc: Any, properties: Any = None) -> None:
        rc = reason_code_value(rc)
        if rc != 0:
            LOG.error("Wiren Board MQTT connection failed: rc=%s", rc)
            return
        self.connected = True
        LOG.info("Connected to Wiren Board MQTT")
        self.publish_metadata()
        client.publish(f"{self.prefix}/meta/error", "", qos=1, retain=True)
        self.publish_state(self.state)

    def _on_disconnect(self, client: mqtt.Client, userdata: Any, *args: Any) -> None:
        rc = reason_code_value(args[-2] if len(args) >= 2 else args[-1])
        self.connected = False
        if rc:
            LOG.warning("Wiren Board MQTT disconnected: rc=%s", rc)

    def connect(self) -> None:
        self.client.connect_async(self.config.get("host", "127.0.0.1"), int(self.config.get("port", 1883)), 30)
        self.client.loop_start()

    def stop(self) -> None:
        if self.connected:
            self.client.publish(f"{self.prefix}/meta/error", "r", qos=1, retain=True).wait_for_publish()
        self.client.disconnect()
        self.client.loop_stop()

    def publish_metadata(self) -> None:
        device_meta = {
            "driver": "aqara-a100-bridge",
            "title": {"en": "Aqara A100 lock", "ru": "Замок Aqara A100"},
        }
        self.client.publish(f"{self.prefix}/meta", json.dumps(device_meta, ensure_ascii=False), qos=1, retain=True)
        for control, meta in CONTROL_META.items():
            topic = f"{self.prefix}/controls/{control}/meta"
            self.client.publish(topic, json.dumps(meta, ensure_ascii=False), qos=1, retain=True)

    def publish_state(self, state: dict[str, Any]) -> None:
        if not self.connected:
            return
        for key, value in state.items():
            if key not in PUBLISHED_CONTROLS or value is None:
                continue
            if isinstance(value, bool):
                payload = "1" if value else "0"
            else:
                payload = str(value)
            self.client.publish(f"{self.prefix}/controls/{key}", payload, qos=1, retain=True)
        self._publish_freshness_errors(state)

    def _publish_freshness_errors(self, state: dict[str, Any]) -> None:
        if not self.connected:
            return
        pairs = (("door_open", "door_state_fresh"), ("locked", "lock_state_fresh"))
        for control, freshness in pairs:
            if freshness not in state:
                continue
            error = "" if state.get(freshness) else "r"
            self.client.publish(f"{self.prefix}/controls/{control}/meta/error", error, qos=1, retain=True)


class Bridge:
    def __init__(self, config: dict[str, Any]):
        self.config = config
        source = config["source"]
        self.did = source["did"]
        self.state_file = Path(config.get("state_file", "/var/lib/aqara-a100-bridge/state.json"))
        previous = load_json(self.state_file, {})
        previous["state_fresh"] = False
        previous["door_state_fresh"] = False
        previous["lock_state_fresh"] = False
        previous.setdefault("alarm", False)
        previous.setdefault("sensor_mismatch", False)
        previous["source_connected"] = False
        self.decoder = A100Decoder(self.did, previous)
        self.wb = WirenBoardPublisher(config.get("wirenboard", {}), self.decoder.state)
        self.source = mqtt_client(source.get("client_id", "aqara-a100-source"))
        configure_auth(self.source, source)
        self.source.on_connect = self._source_connect
        self.source.on_disconnect = self._source_disconnect
        self.source.on_message = self._source_message
        self.stop_event = threading.Event()
        self.state_lock = threading.Lock()
        self.alarm_timer: threading.Timer | None = None

    def _persist_and_publish(self, updates: dict[str, Any]) -> None:
        if not updates:
            return
        with self.state_lock:
            try:
                atomic_save(self.state_file, self.decoder.state)
            except OSError:
                LOG.exception("Cannot save state to %s", self.state_file)
            self.wb.publish_state(updates)

    def _source_connect(self, client: mqtt.Client, userdata: Any, flags: Any, rc: Any, properties: Any = None) -> None:
        rc = reason_code_value(rc)
        if rc != 0:
            LOG.error("Aqara M2 MQTT connection failed: rc=%s", rc)
            return
        LOG.info("Connected to Aqara M2 MQTT")
        client.subscribe("zigbee/send", qos=0)
        self.decoder.state["source_connected"] = True
        self._persist_and_publish({"source_connected": True})

    def _source_disconnect(self, client: mqtt.Client, userdata: Any, *args: Any) -> None:
        rc = reason_code_value(args[-2] if len(args) >= 2 else args[-1])
        LOG.warning("Aqara M2 MQTT disconnected: rc=%s", rc)
        self.decoder.state["source_connected"] = False
        self._persist_and_publish({"source_connected": False})

    def _source_message(self, client: mqtt.Client, userdata: Any, message: mqtt.MQTTMessage) -> None:
        try:
            payload = json.loads(message.payload)
        except (UnicodeDecodeError, json.JSONDecodeError):
            LOG.warning("Invalid JSON on %s", message.topic)
            return

        result = self.decoder.feed(payload)
        if result.unknown_resources:
            LOG.debug("Unknown A100 resources: %s", result.unknown_resources)
        if result.updates:
            LOG.info("A100 update: %s", result.updates)
            self._persist_and_publish(result.updates)
            if result.updates.get("alarm") is True:
                self._schedule_alarm_clear()

    def _schedule_alarm_clear(self) -> None:
        if self.alarm_timer:
            self.alarm_timer.cancel()
        hold_seconds = float(self.config.get("alarm_hold_seconds", 30))
        self.alarm_timer = threading.Timer(hold_seconds, self._clear_alarm)
        self.alarm_timer.daemon = True
        self.alarm_timer.start()

    def _clear_alarm(self) -> None:
        if not self.decoder.state.get("alarm"):
            return
        self.decoder.state["alarm"] = False
        self._persist_and_publish({"alarm": False})

    def run(self) -> None:
        self.wb.connect()
        source = self.config["source"]
        self.source.connect_async(source["host"], int(source.get("port", 1883)), 30)
        self.source.loop_start()
        self.stop_event.wait()
        self.source.disconnect()
        self.source.loop_stop()
        self.wb.stop()

    def stop(self, signum: int | None = None, frame: Any = None) -> None:
        if self.alarm_timer:
            self.alarm_timer.cancel()
        self.stop_event.set()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", default="/etc/aqara-a100-bridge.json")
    parser.add_argument("--log-level", default="INFO", choices=("DEBUG", "INFO", "WARNING", "ERROR"))
    args = parser.parse_args()
    logging.basicConfig(level=getattr(logging, args.log_level), format="%(asctime)s %(levelname)s %(message)s")
    config = load_json(Path(args.config), {})
    if not config.get("source", {}).get("host") or not config.get("source", {}).get("did"):
        raise SystemExit("source.host and source.did are required")
    bridge = Bridge(config)
    signal.signal(signal.SIGTERM, bridge.stop)
    signal.signal(signal.SIGINT, bridge.stop)
    bridge.run()


if __name__ == "__main__":
    main()
