import unittest

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from qlock_v2.authority import (
    AuthorityTrifold2Signer,
    ReservationReceipt,
    ReservationRequest,
    raw_ed25519_public_key,
    verify_reservation_receipt,
)
from qlock_v2.durable import ReservationError
from qlock_v2.trifold import Trifold2Key, verify_trifold2


class MemoryWitnessedAuthority:
    """Test double only: not durable, distributed, or rollback resistant."""

    def __init__(self):
        self.private_key = Ed25519PrivateKey.generate()
        self.authority_id = b"A" * 32
        self.next_by_root = {}
        self.by_request = {}
        self.sequence = 0

    def reserve(self, request):
        request.validate()
        prior = self.by_request.get(request.request_id)
        if prior is not None:
            if prior.request != request:
                raise ValueError("request ID reused with different request")
            return prior
        identity = (request.genesis_hash, request.trifold_root, request.signer_id)
        index = self.next_by_root.get(identity, 0)
        if index >= request.capacity:
            raise ValueError("capacity exhausted")
        self.next_by_root[identity] = index + 1
        self.sequence += 1
        unsigned = ReservationReceipt(
            request=request,
            leaf_index=index,
            authority_sequence=self.sequence,
            checkpoint_hash=b"C" * 48,
            authority_id=self.authority_id,
            signature=b"",
        )
        receipt = ReservationReceipt(
            request=request,
            leaf_index=index,
            authority_sequence=self.sequence,
            checkpoint_hash=b"C" * 48,
            authority_id=self.authority_id,
            signature=self.private_key.sign(unsigned.signing_bytes()),
        )
        self.by_request[request.request_id] = receipt
        return receipt


class AuthorityClientTests(unittest.TestCase):
    def setUp(self):
        self.key = Trifold2Key(bytes(range(32)), bytes(reversed(range(32))), height=2)
        self.authority = MemoryWitnessedAuthority()
        self.client = AuthorityTrifold2Signer(
            self.key,
            "test-signer",
            self.authority,
            raw_ed25519_public_key(self.authority.private_key),
            self.authority.authority_id,
        )

    def test_receipt_verified_before_signing(self):
        digest = b"D" * 48
        index, signature, receipt = self.client.sign_with_request_id(digest, b"1" * 32)
        self.assertEqual(index, 0)
        self.assertTrue(verify_trifold2(self.key.root, digest, signature))
        self.assertTrue(verify_reservation_receipt(
            receipt, receipt.request,
            raw_ed25519_public_key(self.authority.private_key),
            self.authority.authority_id,
        ))

    def test_exact_retry_returns_same_leaf(self):
        digest, request_id = b"D" * 48, b"2" * 32
        first = self.client.sign_with_request_id(digest, request_id)
        second = self.client.sign_with_request_id(digest, request_id)
        self.assertEqual(first[0], second[0])
        self.assertEqual(first[1], second[1])
        self.assertEqual(first[2], second[2])

    def test_request_id_cannot_be_reused_for_different_digest(self):
        request_id = b"3" * 32
        self.client.sign_with_request_id(b"D" * 48, request_id)
        with self.assertRaises(ReservationError):
            self.client.sign_with_request_id(b"E" * 48, request_id)

    def test_tampered_receipt_fails_before_signing(self):
        class TamperingAuthority:
            def reserve(inner_self, request):
                receipt = self.authority.reserve(request)
                return ReservationReceipt(
                    request=receipt.request,
                    leaf_index=receipt.leaf_index + 1,
                    authority_sequence=receipt.authority_sequence,
                    checkpoint_hash=receipt.checkpoint_hash,
                    authority_id=receipt.authority_id,
                    signature=receipt.signature,
                )
        client = AuthorityTrifold2Signer(
            self.key, "test-signer", TamperingAuthority(),
            raw_ed25519_public_key(self.authority.private_key),
            self.authority.authority_id,
        )
        with self.assertRaises(ReservationError):
            client.sign_with_request_id(b"F" * 48, b"4" * 32)

    def test_wrong_authority_key_fails_closed(self):
        wrong_key = Ed25519PrivateKey.generate()
        client = AuthorityTrifold2Signer(
            self.key, "test-signer", self.authority,
            raw_ed25519_public_key(wrong_key), self.authority.authority_id,
        )
        with self.assertRaises(ReservationError):
            client.sign_with_request_id(b"G" * 48, b"5" * 32)

    def test_authority_outage_fails_closed(self):
        class Offline:
            def reserve(inner_self, request):
                raise OSError("offline")
        client = AuthorityTrifold2Signer(
            self.key, "test-signer", Offline(),
            raw_ed25519_public_key(self.authority.private_key),
            self.authority.authority_id,
        )
        with self.assertRaises(ReservationError):
            client.sign_with_request_id(b"H" * 48, b"6" * 32)


if __name__ == "__main__":
    unittest.main()
