import unittest

from aqara_protocol import A100Decoder, decode_credential


DID = "lumi.ANONYMIZED_A100"


def report(resource, value, timestamp=1700000000000, rssi=-60):
    return {
        "cmd": "report",
        "did": DID,
        "time": timestamp,
        "rssi": rssi,
        "params": [{"res_name": resource, "value": value}],
    }


class ProtocolTest(unittest.TestCase):
    def setUp(self):
        self.decoder = A100Decoder(DID)

    def test_credential_layout(self):
        self.assertEqual(
            decode_credential(0x80010001),
            {"status": 0x80, "method_code": 1, "credential_id": 1},
        )
        self.assertEqual(decode_credential(0x80020001)["credential_id"], 1)

    def test_fingerprint_and_pin(self):
        self.decoder.feed(report("13.42.85", 0x80010001))
        self.assertEqual(self.decoder.state["last_auth_method"], "fingerprint")
        self.assertTrue(self.decoder.state["last_auth_success"])
        self.assertEqual(self.decoder.state["last_credential_id"], 1)

        self.decoder.feed(report("13.43.85", 0x80020001))
        self.assertEqual(self.decoder.state["last_auth_method"], "pin")
        self.assertEqual(self.decoder.state["last_credential_id"], 1)

    def test_auth_failures(self):
        self.decoder.feed(report("13.37.85", 1))
        self.assertEqual(self.decoder.state["last_auth_failure"], "pin")
        self.decoder.feed(report("13.37.85", 2))
        self.assertEqual(self.decoder.state["last_auth_failure"], "fingerprint")
        self.assertFalse(self.decoder.state["last_auth_success"])

    def test_lock_and_door(self):
        self.decoder.feed(report("13.31.85", 1))
        self.assertTrue(self.decoder.state["locked"])
        self.assertTrue(self.decoder.state["lock_state_fresh"])
        self.assertFalse(self.decoder.state["state_fresh"])
        self.decoder.feed(report("13.31.85", 0))
        self.assertFalse(self.decoder.state["locked"])

        self.decoder.feed(report("13.17.85", 0))
        self.decoder.feed(report("13.19.85", 0))
        self.assertTrue(self.decoder.state["door_open"])
        self.assertFalse(self.decoder.state["sensor_mismatch"])
        self.assertTrue(self.decoder.state["door_state_fresh"])
        self.assertTrue(self.decoder.state["state_fresh"])

        self.decoder.feed(report("13.17.85", 1))
        self.assertTrue(self.decoder.state["sensor_mismatch"])
        self.decoder.feed(report("13.19.85", 1))
        self.assertFalse(self.decoder.state["door_open"])
        self.assertFalse(self.decoder.state["sensor_mismatch"])

    def test_action_codes(self):
        self.decoder.feed(report("13.88.85", 2))
        self.assertEqual(self.decoder.state["last_action"], "door_opened")
        self.assertTrue(self.decoder.state["door_open"])
        self.decoder.feed(report("13.88.85", 4))
        self.assertTrue(self.decoder.state["locked"])

    def test_alarm(self):
        self.decoder.feed(report("13.32.85", 0xC0DE0009))
        self.assertTrue(self.decoder.state["alarm"])
        self.assertEqual(self.decoder.state["alarm_reason"], "not_locked_in_time")

    def test_heartbeat_link_quality(self):
        message = {
            "cmd": "heartbeat",
            "time": 1700000000391,
            "params": [{
                "did": DID,
                "res_list": [
                    {"res_name": "8.0.2007", "value": 201},
                    {"res_name": "13.62.85", "value": 1699999900},
                ],
            }],
        }
        self.decoder.feed(message)
        self.assertEqual(self.decoder.state["link_quality"], 201)
        self.assertEqual(self.decoder.state["device_last_event"], 1699999900)
        self.assertFalse(self.decoder.state["state_fresh"])

    def test_other_device_is_ignored(self):
        message = report("13.31.85", 1)
        message["did"] = "lumi.other"
        self.assertFalse(self.decoder.feed(message).updates)


if __name__ == "__main__":
    unittest.main()
