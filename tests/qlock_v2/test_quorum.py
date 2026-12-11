import hashlib
import shutil
import tempfile
import unittest
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from qlock_v2.authority import ReservationRequest
from qlock_v2.quorum import (
    QUORUM_SIZE,
    QuorumAllocator,
    QuorumError,
    QuorumTrifold2Signer,
    RECORD_DOMAIN,
    checkpoint_payload,
    WitnessStore,
    verify_quorum_receipt,
)
from qlock_v2.trifold import Trifold2Key, verify_trifold2



def _reserve_in_separate_process(args):
    root, db_path, n, genesis, trifold_root, capacity, allocator_id, seeds = args
    root = Path(root)
    witnesses = [
        WitnessStore(
            root / f"witness-{i}.sqlite",
            Ed25519PrivateKey.from_private_bytes(seeds[i]),
            genesis, trifold_root, capacity, allocator_id,
        )
        for i in range(4)
    ]
    allocator = QuorumAllocator(
        db_path, genesis, trifold_root, capacity, allocator_id, witnesses
    )
    request = ReservationRequest(
        protocol="QLOCK2-TRIFOLD2",
        genesis_hash=genesis,
        trifold_root=trifold_root,
        capacity=capacity,
        signer_id="multiprocess-test",
        request_id=n.to_bytes(32, "big"),
        message_digest=n.to_bytes(4, "big") * 12,
    )
    receipt = allocator.reserve(request)
    return receipt.leaf_index, receipt.sequence

class QuorumAllocatorTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.genesis = b"G" * 32
        self.trifold_root = b"R" * 48
        self.capacity = 100
        self.allocator_id = b"A" * 32
        self.witnesses = [
            WitnessStore(
                self.root / f"witness-{i}.sqlite",
                Ed25519PrivateKey.from_private_bytes(bytes([i + 1]) * 32),
                self.genesis, self.trifold_root, self.capacity, self.allocator_id,
            )
            for i in range(4)
        ]
        self.public_keys = {w.witness_id: w.public_key for w in self.witnesses}
        self.db_path = self.root / "allocator.sqlite"
        self.allocator = QuorumAllocator(
            self.db_path, self.genesis, self.trifold_root, self.capacity,
            self.allocator_id, self.witnesses,
        )

    def tearDown(self):
        self.tmp.cleanup()

    def request(self, n):
        return ReservationRequest(
            protocol="QLOCK2-TRIFOLD2",
            genesis_hash=self.genesis,
            trifold_root=self.trifold_root,
            capacity=self.capacity,
            signer_id="test-signer",
            request_id=n.to_bytes(32, "big"),
            message_digest=n.to_bytes(4, "big") * 12,
        )

    def test_three_of_four_receipt_verifies(self):
        receipt = self.allocator.reserve(self.request(1))
        self.assertGreaterEqual(len(receipt.signatures), QUORUM_SIZE)
        self.assertTrue(verify_quorum_receipt(receipt, self.request(1), self.public_keys, self.allocator_id))
        self.assertEqual(receipt.leaf_index, 0)
        self.assertEqual(receipt.sequence, 1)

    def test_lost_response_exact_retry_returns_same_receipt(self):
        request = self.request(2)

        class DropFirstResponse:
            def __init__(inner_self):
                inner_self.dropped = False

            def reserve(inner_self, exact_request):
                receipt = self.allocator.reserve(exact_request)
                if not inner_self.dropped:
                    inner_self.dropped = True
                    raise TimeoutError("simulated response lost after allocator commit")
                return receipt

        transport = DropFirstResponse()
        with self.assertRaises(TimeoutError):
            transport.reserve(request)
        recovered = transport.reserve(request)
        self.assertEqual(recovered.leaf_index, 0)
        self.assertEqual(recovered.sequence, 1)
        self.assertTrue(verify_quorum_receipt(recovered, request, self.public_keys, self.allocator_id))

    def test_idempotency_key_cannot_bind_two_digests(self):
        request = self.request(3)
        self.allocator.reserve(request)
        changed = replace(request, message_digest=b"Z" * 48)
        with self.assertRaises(QuorumError):
            self.allocator.reserve(changed)

    def test_allocator_database_rollback_is_detected(self):
        stale = self.root / "allocator-stale.sqlite"
        shutil.copy2(self.db_path, stale)
        self.allocator.reserve(self.request(4))
        rolled_back = QuorumAllocator(
            stale, self.genesis, self.trifold_root, self.capacity,
            self.allocator_id, self.witnesses,
        )
        with self.assertRaises(QuorumError):
            rolled_back.reserve(self.request(5))

    def test_split_brain_allocators_cannot_certify_conflicting_successors(self):
        clone = self.root / "allocator-clone.sqlite"
        shutil.copy2(self.db_path, clone)
        other = QuorumAllocator(
            clone, self.genesis, self.trifold_root, self.capacity,
            self.allocator_id, self.witnesses,
        )
        first = self.allocator.reserve(self.request(6))
        self.assertTrue(verify_quorum_receipt(first, self.request(6), self.public_keys, self.allocator_id))
        with self.assertRaises(QuorumError):
            other.reserve(self.request(7))

    def test_concurrent_reservations_are_unique_and_contiguous(self):
        requests = [self.request(100 + i) for i in range(16)]
        with ThreadPoolExecutor(max_workers=8) as pool:
            receipts = list(pool.map(self.allocator.reserve, requests))
        self.assertEqual(sorted(r.leaf_index for r in receipts), list(range(16)))
        self.assertEqual(sorted(r.sequence for r in receipts), list(range(1, 17)))
        self.assertTrue(all(verify_quorum_receipt(r, r.request, self.public_keys, self.allocator_id) for r in receipts))


    def test_concurrent_reservations_across_processes_are_unique(self):
        seeds = [bytes([i + 1]) * 32 for i in range(4)]
        jobs = [
            (str(self.root), str(self.db_path), 200 + i, self.genesis,
             self.trifold_root, self.capacity, self.allocator_id, seeds)
            for i in range(12)
        ]
        with ProcessPoolExecutor(max_workers=6) as pool:
            allocations = list(pool.map(_reserve_in_separate_process, jobs))
        indices = sorted(item[0] for item in allocations)
        sequences = sorted(item[1] for item in allocations)
        self.assertEqual(indices, list(range(12)))
        self.assertEqual(sequences, list(range(1, 13)))

    def test_one_unavailable_witness_still_allows_quorum(self):
        witness = self.witnesses[0]
        original = witness.sign_checkpoint
        witness.sign_checkpoint = lambda *args, **kwargs: (_ for _ in ()).throw(
            QuorumError("simulated witness outage")
        )
        try:
            receipt = self.allocator.reserve(self.request(8))
        finally:
            witness.sign_checkpoint = original
        self.assertEqual(len(receipt.signatures), 3)
        self.assertTrue(verify_quorum_receipt(receipt, self.request(8), self.public_keys, self.allocator_id))

    def test_partial_quorum_recovers_only_on_exact_retry(self):
        originals = [w.sign_checkpoint for w in self.witnesses]
        for witness in self.witnesses[:2]:
            witness.sign_checkpoint = lambda *args, **kwargs: (_ for _ in ()).throw(
                QuorumError("simulated witness outage")
            )
        request = self.request(9)
        try:
            with self.assertRaises(QuorumError):
                self.allocator.reserve(request)
        finally:
            for witness, original in zip(self.witnesses, originals):
                witness.sign_checkpoint = original
        receipt = self.allocator.reserve(request)
        self.assertTrue(verify_quorum_receipt(receipt, request, self.public_keys, self.allocator_id))
        self.assertEqual(receipt.leaf_index, 0)

    def test_two_signatures_are_not_a_quorum(self):
        receipt = self.allocator.reserve(self.request(10))
        insufficient = replace(receipt, signatures=receipt.signatures[:2])
        self.assertFalse(verify_quorum_receipt(insufficient, receipt.request, self.public_keys, self.allocator_id))

    def test_tampered_signature_is_rejected(self):
        receipt = self.allocator.reserve(self.request(11))
        first = receipt.signatures[0]
        altered_first = replace(first, signature=b"\x00" * 64)
        altered = replace(receipt, signatures=(altered_first,) + receipt.signatures[1:])
        self.assertFalse(verify_quorum_receipt(altered, receipt.request, self.public_keys, self.allocator_id))

    def test_receipt_record_hash_and_allocator_scope_are_recomputed(self):
        receipt = self.allocator.reserve(self.request(12))
        wrong_record = replace(receipt, record_hash=b"X" * 48)
        wrong_allocator = replace(receipt, allocator_id=b"Y" * 32)
        self.assertFalse(verify_quorum_receipt(
            wrong_record, receipt.request, self.public_keys, self.allocator_id
        ))
        self.assertFalse(verify_quorum_receipt(
            wrong_allocator, receipt.request, self.public_keys, self.allocator_id
        ))

    def test_witness_refuses_request_from_another_pinned_scope(self):
        request = replace(self.request(13), genesis_hash=b"X" * 32)
        sequence, leaf = 1, 0
        previous = self.allocator.genesis_checkpoint
        record_hash = hashlib.sha384(
            RECORD_DOMAIN + request.encode() + leaf.to_bytes(4, "big")
            + sequence.to_bytes(8, "big") + previous
        ).digest()
        payload = checkpoint_payload(
            self.allocator_id, sequence, previous, record_hash, request, leaf
        )
        checkpoint_hash = hashlib.sha384(payload).digest()
        with self.assertRaises(QuorumError):
            self.witnesses[0].sign_checkpoint(
                sequence, previous, payload, checkpoint_hash
            )

    def test_trifold_signer_uses_verified_quorum_before_signing(self):
        key = Trifold2Key(bytes(range(32)), bytes(reversed(range(32))), height=2)
        witnesses = [
            WitnessStore(
                self.root / f"client-witness-{i}.sqlite",
                Ed25519PrivateKey.from_private_bytes(bytes([i + 11]) * 32),
                key.genesis_hash, key.root, key.capacity, b"C" * 32,
            )
            for i in range(4)
        ]
        keys = {w.witness_id: w.public_key for w in witnesses}
        allocator = QuorumAllocator(
            self.root / "client-allocator.sqlite", key.genesis_hash, key.root,
            key.capacity, b"C" * 32, witnesses,
        )
        signer = QuorumTrifold2Signer(key, "client-signer", allocator, keys)
        digest = b"D" * 48
        leaf, signature, receipt = signer.sign_with_request_id(digest, b"I" * 32)
        self.assertEqual(leaf, 0)
        self.assertTrue(verify_quorum_receipt(receipt, receipt.request, keys, b"C" * 32))
        self.assertTrue(verify_trifold2(key.root, digest, signature))


if __name__ == "__main__":
    unittest.main()
