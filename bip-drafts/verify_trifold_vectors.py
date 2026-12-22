#!/usr/bin/env python3
"""Re-run public Trifold key, signing and decoding fixtures offline.

The historical reuse demonstration is excluded: recovery conformance
tests require refusal rather than issuing extra signatures with a used leaf.
"""
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from trifold_lockbox import TrifoldKey
from txpq import decode_witness, encode_witness, trifold_verify


class ReferenceVectors(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        data = json.loads((HERE / "trifold-test-vectors.json").read_text())
        cls.vectors = {v["name"]: v for v in data["vectors"]}
        cls.fixture_wire = bytes.fromhex(
            cls.vectors["sign_height1_leaf0"]["witness_hex"])

    def test_known_keys_and_signature_encoding(self):
        for height in (1, 6):
            with self.subTest(height=height), tempfile.TemporaryDirectory() as tmp:
                spec = self.vectors[f"keygen_height{height}"]
                k = TrifoldKey(bytes.fromhex(spec["seed_hex"]), height=height,
                               state_dir=tmp)
                self.assertEqual(k.root.hex(), spec["root_hex"])
                self.assertEqual(k.capacity, spec["capacity"])
                for idx in range(1 if height == 1 else 2):
                    with self.subTest(leaf=idx):
                        v = self.vectors[f"sign_height{height}_leaf{idx}"]
                        msg = bytes.fromhex(v["message_hex"])
                        sig = k.sign(msg)
                        self.assertEqual(sig["index"], v["index"])
                        self.assertEqual(k.root.hex(), v["root_hex"])
                        wire = encode_witness(k.root, sig, height)
                        self.assertEqual(len(wire), v["witness_len"])
                        self.assertEqual(hashlib.sha256(wire).hexdigest(),
                                         v["witness_sha256"])
                        if "witness_hex" in v:
                            self.assertEqual(wire.hex(), v["witness_hex"])
                        root, parsed = decode_witness(wire)
                        self.assertEqual(root, k.root)
                        self.assertTrue(trifold_verify(root, msg, parsed))

    def test_witness_verification_rejects_invalid_fixtures(self):
        for name in ("invalid_wrong_message", "invalid_corrupted_path"):
            with self.subTest(vector=name):
                v = self.vectors[name]
                wire = (bytes.fromhex(v["witness_hex"]) if "witness_hex" in v
                        else self.fixture_wire)
                if "witness_sha256" in v:
                    self.assertEqual(hashlib.sha256(wire).hexdigest(),
                                     v["witness_sha256"])
                root, sig = decode_witness(wire)
                self.assertEqual(root.hex(), v["root_hex"])
                self.assertFalse(trifold_verify(root, bytes.fromhex(v["message_hex"]), sig))

    def test_invalid_encoding_fixtures(self):
        w = self.fixture_wire
        cases = {
            "invalid_index_out_of_range": w[:33] + b"\x00\x00\x03" + w[36:],
            "invalid_truncated": w[:-1],
            "invalid_trailing_byte": w + b"\x00",
            "invalid_height_zero": w[:32] + b"\x00" + w[33:],
            "invalid_height_16": w[:32] + b"\x10" + w[33:],
        }
        for name, malformed in cases.items():
            with self.subTest(vector=name):
                self.assertTrue(self.vectors[name]["decode_rejected"])
                with self.assertRaises(ValueError):
                    decode_witness(malformed)


if __name__ == "__main__":
    unittest.main()
