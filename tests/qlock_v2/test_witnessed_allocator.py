import json
import shutil
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from qlock_v2.trifold import Trifold2Key, verify_trifold2
from qlock_v2.witnessed_allocator import (
    AllocatorError,
    DurableWitnessedAllocator,
    SQLiteWitness,
    WitnessedAuthorityTrifold2Signer,
)


class WitnessedAllocatorTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.witnesses = [
            SQLiteWitness(f"w{i}", self.root / f"w{i}.sqlite",
                          Ed25519PrivateKey.from_private_bytes(bytes([i + 1]) * 32))
            for i in range(4)
        ]
        self.db_path = self.root / "allocator.sqlite"
        self.allocator = DurableWitnessedAllocator(self.db_path, self.witnesses)

    def tearDown(self):
        self.tmp.cleanup()

    @staticmethod
    def request(number, *, root=None):
        return {
            "genesis": (b"G" * 32).hex(),
            "root": (root or b"R" * 48).hex(),
            "capacity": 100,
            "signer_id": "test-signer",
            "request_id": number.to_bytes(32, "big").hex(),
            "message_digest": (number.to_bytes(4, "big") * 12).hex(),
        }

    def test_three_of_four_signed_checkpoint_verifies(self):
        receipt = self.allocator.reserve(self.request(1))
        self.assertTrue(self.allocator.verify_receipt(receipt))
        self.assertEqual(receipt["checkpoint"]["sequence"], 1)
        self.assertGreaterEqual(len(receipt["signatures"]), 3)

    def test_lost_response_retry_returns_identical_committed_receipt(self):
        req = self.request(2)
        with self.assertRaises(TimeoutError):
            self.allocator.reserve(req, lose_response=True)
        receipt = self.allocator.reserve(req)
        self.assertTrue(self.allocator.verify_receipt(receipt))
        self.assertEqual(receipt["checkpoint"]["leaf_index"], 0)
        self.assertEqual(receipt["checkpoint"]["sequence"], 1)

    def test_request_id_reuse_with_changed_digest_is_rejected(self):
        req = self.request(3)
        self.allocator.reserve(req)
        changed = dict(req)
        changed["message_digest"] = (b"Z" * 48).hex()
        with self.assertRaises(AllocatorError):
            self.allocator.reserve(changed)

    def test_allocator_database_rollback_is_detected_by_witnesses(self):
        stale = self.root / "stale.sqlite"
        # Snapshot allocator state before any witnessed allocation.
        shutil.copy2(self.db_path, stale)
        self.allocator.reserve(self.request(4))
        rolled_back = DurableWitnessedAllocator(stale, self.witnesses)
        with self.assertRaises(AllocatorError):
            rolled_back.reserve(self.request(5))

    def test_split_brain_allocators_cannot_commit_conflicting_successors(self):
        clone = self.root / "allocator-clone.sqlite"
        shutil.copy2(self.db_path, clone)
        other = DurableWitnessedAllocator(clone, self.witnesses)
        first = self.allocator.reserve(self.request(6))
        self.assertTrue(self.allocator.verify_receipt(first))
        with self.assertRaises(AllocatorError):
            other.reserve(self.request(7))

    def test_concurrent_reservations_are_unique_and_contiguous(self):
        requests = [self.request(100 + i) for i in range(16)]
        with ThreadPoolExecutor(max_workers=8) as pool:
            receipts = list(pool.map(self.allocator.reserve, requests))
        indices = sorted(r["checkpoint"]["leaf_index"] for r in receipts)
        sequences = sorted(r["checkpoint"]["sequence"] for r in receipts)
        self.assertEqual(indices, list(range(16)))
        self.assertEqual(sequences, list(range(1, 17)))
        self.assertTrue(all(self.allocator.verify_receipt(r) for r in receipts))

    def test_tampered_quorum_signature_is_rejected(self):
        receipt = self.allocator.reserve(self.request(8))
        altered = json.loads(json.dumps(receipt))
        altered["signatures"][0]["signature"] = (b"\x00" * 64).hex()
        self.assertFalse(self.allocator.verify_receipt(altered))

    def test_two_signatures_are_not_a_quorum(self):
        receipt = self.allocator.reserve(self.request(9))
        altered = json.loads(json.dumps(receipt))
        altered["signatures"] = altered["signatures"][:2]
        self.assertFalse(self.allocator.verify_receipt(altered))

    def test_trifold_signer_requires_and_accepts_quorum_receipt(self):
        key = Trifold2Key(bytes(range(32)), bytes(reversed(range(32))), height=2)
        allocator = DurableWitnessedAllocator(self.root / "client.sqlite", self.witnesses)
        signer = WitnessedAuthorityTrifold2Signer(key, "client-signer", allocator)
        digest = b"D" * 48
        leaf, signature, receipt = signer.sign_with_request_id(digest, b"I" * 32)
        self.assertEqual(leaf, 0)
        self.assertTrue(allocator.verify_receipt(receipt))
        self.assertTrue(verify_trifold2(key.root, digest, signature))


if __name__ == "__main__":
    unittest.main()
