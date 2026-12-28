#!/usr/bin/env python3
"""Re-run Trifold fixtures offline: Bitcoin profile + EXCAL legacy.

Bitcoin profile vectors: bitcoin-trifold-vectors.json (bitcoin_trifold.py).
EXCAL legacy vectors: trifold-test-vectors.json (PATTERN, full ots_pub),
kept separate and labelled legacy. The historical reuse demonstration
is excluded: recovery conformance tests require refusal rather than
issuing extra signatures with a used leaf.
"""
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent)]
import bitcoin_trifold as bt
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


class BitcoinProfileVectors(unittest.TestCase):
    """Regenerate bitcoin-trifold-vectors.json from the public test seed."""

    @classmethod
    def setUpClass(cls):
        data = json.loads((HERE / "bitcoin-trifold-vectors.json").read_text())
        cls.vectors = {v["name"]: v for v in data["vectors"]}
        cls.seed = bytes.fromhex(cls.vectors["keygen_height1"]["seed_hex"])

    def test_keygen_sign_and_invalid(self):
        checks = 0
        with tempfile.TemporaryDirectory() as tmp:
            signers = {}
            for h in (1, 2, 6):
                v = self.vectors[f"keygen_height{h}"]
                signers[h] = bt.TrifoldSigner(self.seed, h,
                                              f"{tmp}/s{h}.json",
                                              allow_new=True)
                self.assertEqual(signers[h].root.hex(), v["root_hex"])
                self.assertEqual(signers[h].capacity, v["capacity"])
                checks += 1
            wire1 = None
            for name, burn in (("sign_height1_leaf0", 0),
                               ("sign_height2_leaf8_last", 8),
                               ("sign_height6_leaf0", 0)):
                v = self.vectors[name]
                signer = signers[v["height"]]
                for i in range(burn):
                    signer.sign(b"burn leaf %d" % i)
                wire = signer.sign(bytes.fromhex(v["message_hex"]))
                self.assertEqual(bt.decode_witness(wire)["index"], v["index"])
                self.assertEqual(len(wire), v["witness_len"])
                self.assertEqual(len(wire), 16420 + 64 * v["height"])
                self.assertEqual(hashlib.sha256(wire).hexdigest(),
                                 v["witness_sha256"])
                if "witness_hex" in v:
                    self.assertEqual(wire.hex(), v["witness_hex"])
                    wire1 = wire
                self.assertTrue(bt.verify(bytes.fromhex(v["root_hex"]),
                                          bytes.fromhex(v["message_hex"]),
                                          wire))
                checks += 1
            for name in ("invalid_wrong_message", "invalid_corrupted_secret",
                         "invalid_corrupted_sibling", "invalid_corrupted_path",
                         "invalid_wrong_root"):
                v = self.vectors[name]
                wire = (bytes.fromhex(v["witness_hex"])
                        if "witness_hex" in v else wire1)
                self.assertFalse(bt.verify(bytes.fromhex(v["root_hex"]),
                                           bytes.fromhex(v["message_hex"]),
                                           wire), name)
                checks += 1
            malformed = {
                "invalid_index_out_of_range":
                    wire1[:33] + (3).to_bytes(3, "big") + wire1[36:],
                "invalid_truncated": wire1[:-1],
                "invalid_trailing_byte": wire1 + b"\x00",
                "invalid_height_zero": wire1[:32] + b"\x00" + wire1[33:],
                "invalid_height_11": wire1[:32] + b"\x0b" + wire1[33:],
            }
            for name, wire in malformed.items():
                self.assertTrue(self.vectors[name]["decode_rejected"])
                with self.assertRaises(ValueError, msg=name):
                    bt.decode_witness(wire)
                checks += 1
        print(f"Trifold Bitcoin profile: {checks}/{checks} vector cases",
              flush=True)

    def test_state_fail_closed_and_sharding(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = f"{tmp}/state.json"
            # Restored seed without a record refuses (no allow_new).
            with self.assertRaises(RuntimeError):
                bt.TrifoldSigner(self.seed, 1, path)
            signer = bt.TrifoldSigner(self.seed, 1, path, allow_new=True,
                                      shard_start=0, shard_end=2)
            self.assertEqual(bt.decode_witness(signer.sign(b"a"))["index"], 0)
            # Reopen: counter persisted, next leaf is 1, then shard ends.
            signer = bt.TrifoldSigner(self.seed, 1, path,
                                      shard_start=0, shard_end=2)
            self.assertEqual(bt.decode_witness(signer.sign(b"b"))["index"], 1)
            with self.assertRaises(RuntimeError):
                signer.sign(b"c")
            # Tampered record (MAC) refuses.
            rec = json.loads(Path(path).read_text())
            rec["next_index"] = 0
            Path(path).write_text(json.dumps(rec))
            with self.assertRaises(RuntimeError):
                bt.TrifoldSigner(self.seed, 1, path,
                                 shard_start=0, shard_end=2)
        print("Trifold Bitcoin profile state: fail-closed restore, "
              "persistence, shard exhaustion, MAC tamper all refuse",
              flush=True)


if __name__ == "__main__":
    unittest.main()
