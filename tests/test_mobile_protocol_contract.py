import json
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


class MobileProtocolContractTest(unittest.TestCase):
    def test_relay_envelope_schema_keeps_v1_wire_contract(self):
        schema = json.loads(
            (ROOT / "protocol" / "relay-envelope-v1.schema.json").read_text(
                encoding="utf-8"
            )
        )
        self.assertFalse(schema["additionalProperties"])
        self.assertEqual(schema["properties"]["version"]["const"], 1)
        self.assertEqual(
            schema["properties"]["kind"]["enum"],
            ["command", "event", "snapshot"],
        )
        self.assertEqual(schema["properties"]["device_counter"]["minimum"], 1)
        self.assertEqual(
            set(schema["required"]),
            {
                "version",
                "envelope_id",
                "workspace_id",
                "sender_device_id",
                "recipient_device_id",
                "device_counter",
                "kind",
                "key_id",
                "nonce",
                "ciphertext",
                "signature",
                "created_at",
                "expires_at",
            },
        )
        self.assertNotIn("relay_seq", schema["required"])

    def test_public_error_schema_is_bounded_and_does_not_expose_details(self):
        schema = json.loads(
            (ROOT / "protocol" / "api-error-v1.schema.json").read_text(
                encoding="utf-8"
            )
        )
        error = schema["properties"]["error"]
        self.assertFalse(error["additionalProperties"])
        self.assertEqual(set(error["required"]), {"code", "message"})
        self.assertNotIn("traceback", error["properties"])
        self.assertNotIn("details", error["properties"])


if __name__ == "__main__":
    unittest.main()
