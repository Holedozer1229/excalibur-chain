import hashlib
import hmac
import unittest
from qlock_v2.core import KNOT2, QHTLC2, compact_size, message_digest, tagged_hash
from qlock_v2.trifold import Trifold2Key, verify_trifold2

class CoreTests(unittest.TestCase):
    def test_sha384_domain_separation(self):
        self.assertEqual(len(tagged_hash(b"MSG", b"x")), 48)
        self.assertNotEqual(tagged_hash(b"MSG", b"x"), tagged_hash(b"OTHER", b"x"))

    def test_compact_size_canonical_encodings(self):
        self.assertEqual(compact_size(252), b"\xfc")
        self.assertEqual(compact_size(253), b"\xfd\xfd\x00")
        self.assertEqual(compact_size(65536), b"\xfe\x00\x00\x01\x00")
        with self.assertRaises(ValueError):
            compact_size(-1)

    def test_qhtlc2_roundtrip_and_rejects_bad_length(self):
        d = QHTLC2(bytes(range(32)), b"a"*48, b"b"*48, b"c"*48, 500000)
        raw = d.serialize()
        self.assertEqual(len(raw), 182)
        self.assertEqual(QHTLC2.parse(raw), d)
        self.assertEqual(len(d.output_script()), 49)
        with self.assertRaises(ValueError):
            QHTLC2.parse(raw + b"\x00")
        with self.assertRaises(ValueError):
            QHTLC2(bytes(range(32)), b"a"*48, b"b"*48, b"b"*48, 500000).serialize()

    def test_knot2_roundtrip_and_width(self):
        d = KNOT2(bytes(range(32)), 2, 3, 12, 1 << 30, b"k"*48)
        raw = d.serialize()
        self.assertEqual(len(raw), 89)
        self.assertEqual(KNOT2.parse(raw), d)
        self.assertEqual(len(d.output_script()), 49)
        with self.assertRaises(ValueError):
            KNOT2.parse(raw[:-1])

    def test_message_digest_binds_input_and_network(self):
        g = bytes(range(32))
        args = dict(genesis_hash=g, tx_version=1, input_index=0,
                    inputs=[(b"x"*32, 2, 0xfffffffe)], spent_amount=123,
                    spent_script=b"\x51", outputs=[(100,b"\x51")], locktime=0)
        h = message_digest(**args)
        self.assertEqual(len(h), 48)
        args["spent_amount"] += 1
        self.assertNotEqual(h, message_digest(**args))

class TrifoldTests(unittest.TestCase):
    def test_hkdf_extract_uses_exact_genesis_hash_salt(self):
        seed = bytes(range(32))
        genesis = bytes(reversed(range(32)))
        key = Trifold2Key(seed, genesis, height=1)
        # Independent direct HMAC calculation of RFC 5869 HKDF-Extract.
        expected_prk = hmac.new(genesis, seed, hashlib.sha384).digest()
        self.assertEqual(key._prk, expected_prk)

    def test_sign_verify_and_adversarial_mutations(self):
        seed, genesis, digest = bytes(range(32)), bytes(reversed(range(32))), b"m"*48
        key = Trifold2Key(seed, genesis, height=1)
        sig = key.sign(digest, 1)
        self.assertEqual(len(sig), 5 + 384*96 + 2*96)
        self.assertTrue(verify_trifold2(key.root, digest, sig))
        self.assertFalse(verify_trifold2(key.root, b"n"*48, sig))
        bad = bytearray(sig); bad[-1] ^= 1
        self.assertFalse(verify_trifold2(key.root, digest, bytes(bad)))
        self.assertFalse(verify_trifold2(key.root, digest, sig+b"\x00"))

if __name__ == "__main__":
    unittest.main()
