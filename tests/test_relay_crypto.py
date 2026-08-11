import copy
import json
import unittest
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

from tliao_relay_crypto import (
    RelayCryptoError,
    canonical_json,
    decode_base64,
    derive_pairing_key,
    encode_base64,
    envelope_aad,
    open_payload,
    seal_payload,
    sign_envelope,
    verify_envelope_signature,
)


ROOT = Path(__file__).resolve().parents[1]


class RelayCryptoTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.vector = json.loads(
            (ROOT / "protocol" / "relay-crypto-v1-test-vector.json").read_text(
                encoding="utf-8"
            )
        )

    def test_fixed_vector_is_identical_for_both_x25519_sides(self):
        vector = self.vector
        hub_private = bytes.fromhex(vector["hub_x25519_private_hex"])
        mobile_private = bytes.fromhex(vector["mobile_x25519_private_hex"])
        hub_public = X25519PrivateKey.from_private_bytes(hub_private).public_key()
        mobile_public = X25519PrivateKey.from_private_bytes(mobile_private).public_key()
        hub_public_raw = hub_public.public_bytes(
            serialization.Encoding.Raw, serialization.PublicFormat.Raw
        )
        mobile_public_raw = mobile_public.public_bytes(
            serialization.Encoding.Raw, serialization.PublicFormat.Raw
        )
        self.assertEqual(encode_base64(hub_public_raw), vector["hub_x25519_public_base64"])
        self.assertEqual(
            encode_base64(mobile_public_raw), vector["mobile_x25519_public_base64"]
        )
        arguments = {
            "workspace_id": "workspace-vector-1",
            "hub_device_id": "hub-vector-1",
            "mobile_device_id": "mobile-vector-1",
        }
        hub_key = derive_pairing_key(hub_private, mobile_public_raw, **arguments)
        mobile_key = derive_pairing_key(mobile_private, hub_public_raw, **arguments)
        self.assertEqual(hub_key, mobile_key)
        self.assertEqual(encode_base64(hub_key), vector["content_key_base64"])

    def test_fixed_vector_encrypts_decrypts_and_signs(self):
        vector = self.vector
        envelope = copy.deepcopy(vector["envelope"])
        unsigned = {key: value for key, value in envelope.items() if key != "signature"}
        key = decode_base64(vector["content_key_base64"], expected_length=32)
        nonce = bytes.fromhex(vector["nonce_hex"])
        self.assertEqual(envelope_aad(unsigned).decode("utf-8"), vector["aad_utf8"])
        ciphertext = seal_payload(
            canonical_json(vector["payload"]),
            content_key=key,
            nonce=nonce,
            aad=envelope_aad(unsigned),
        )
        self.assertEqual(encode_base64(ciphertext), vector["ciphertext_base64"])
        self.assertEqual(
            open_payload(
                ciphertext, content_key=key, nonce=nonce, aad=envelope_aad(unsigned)
            ),
            canonical_json(vector["payload"]),
        )
        signing_private = bytes.fromhex(vector["mobile_ed25519_private_hex"])
        signing_public = Ed25519PrivateKey.from_private_bytes(signing_private).public_key()
        signing_public_raw = signing_public.public_bytes(
            serialization.Encoding.Raw, serialization.PublicFormat.Raw
        )
        self.assertEqual(
            encode_base64(signing_public_raw), vector["mobile_ed25519_public_base64"]
        )
        signature = sign_envelope(unsigned, signing_private)
        self.assertEqual(signature, vector["signature_base64"])
        signed = {**unsigned, "signature": signature}
        verify_envelope_signature(signed, signing_public_raw)

    def test_tampering_wrong_key_and_wrong_aad_are_rejected(self):
        vector = self.vector
        envelope = copy.deepcopy(vector["envelope"])
        key = decode_base64(vector["content_key_base64"], expected_length=32)
        nonce = bytes.fromhex(vector["nonce_hex"])
        ciphertext = bytearray(decode_base64(vector["ciphertext_base64"]))
        ciphertext[-1] ^= 1
        with self.assertRaises(RelayCryptoError):
            open_payload(
                bytes(ciphertext),
                content_key=key,
                nonce=nonce,
                aad=envelope_aad(envelope),
            )
        with self.assertRaises(RelayCryptoError):
            open_payload(
                decode_base64(vector["ciphertext_base64"]),
                content_key=bytes(32),
                nonce=nonce,
                aad=envelope_aad(envelope),
            )
        changed = {**envelope, "recipient_device_id": "wrong-device"}
        with self.assertRaises(RelayCryptoError):
            open_payload(
                decode_base64(vector["ciphertext_base64"]),
                content_key=key,
                nonce=nonce,
                aad=envelope_aad(changed),
            )

    def test_signature_covers_ciphertext_and_header_but_not_relay_seq(self):
        vector = self.vector
        public_key = decode_base64(
            vector["mobile_ed25519_public_base64"], expected_length=32
        )
        with_seq = {**vector["envelope"], "relay_seq": 42}
        verify_envelope_signature(with_seq, public_key)
        for field in ("ciphertext", "device_counter", "expires_at"):
            changed = copy.deepcopy(with_seq)
            changed[field] = (
                changed[field] + "A" if isinstance(changed[field], str) else changed[field] + 1
            )
            with self.assertRaises(RelayCryptoError, msg=field):
                verify_envelope_signature(changed, public_key)


if __name__ == "__main__":
    unittest.main()
