"""Client-side protocol for externally allocated Trifold2 leaves.

This module verifies signed reservation receipts from an external allocator.
It does NOT implement a durable, rollback-resistant allocator or witness quorum.
The caller must durably persist request_id before making the request and must
reuse that same request_id only for an exact retry of the same digest/context.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from .durable import ReservationError
from .trifold import Trifold2Key

REQUEST_DOMAIN = b"EXCAL/QLOCK/V2/RESERVATION-REQUEST\x00"
RECEIPT_DOMAIN = b"EXCAL/QLOCK/V2/RESERVATION-RECEIPT\x00"
MAX_SIGNER_ID_BYTES = 128


@dataclass(frozen=True)
class ReservationRequest:
    protocol: str
    genesis_hash: bytes
    trifold_root: bytes
    capacity: int
    signer_id: str
    request_id: bytes
    message_digest: bytes

    def validate(self) -> None:
        if self.protocol != "QLOCK2-TRIFOLD2":
            raise ValueError("unsupported reservation protocol")
        if len(self.genesis_hash) != 32 or len(self.trifold_root) != 48:
            raise ValueError("invalid network genesis or Trifold root length")
        if isinstance(self.capacity, bool) or not 1 <= self.capacity <= 0xFFFFFFFF:
            raise ValueError("capacity outside uint32 range")
        signer = self.signer_id.encode("utf-8")
        if not signer or len(signer) > MAX_SIGNER_ID_BYTES:
            raise ValueError("signer_id must encode to 1..128 UTF-8 bytes")
        if len(self.request_id) != 32:
            raise ValueError("request_id must be 32 bytes")
        if len(self.message_digest) != 48:
            raise ValueError("message_digest must be 48 bytes")

    def encode(self) -> bytes:
        self.validate()
        signer = self.signer_id.encode("utf-8")
        return (
            REQUEST_DOMAIN
            + bytes([len(signer)])
            + signer
            + self.genesis_hash
            + self.trifold_root
            + self.capacity.to_bytes(4, "big")
            + self.request_id
            + self.message_digest
        )


@dataclass(frozen=True)
class ReservationReceipt:
    request: ReservationRequest
    leaf_index: int
    authority_sequence: int
    checkpoint_hash: bytes
    authority_id: bytes
    signature: bytes

    def signing_bytes(self) -> bytes:
        self.request.validate()
        if not 0 <= self.leaf_index < self.request.capacity:
            raise ValueError("leaf index outside requested capacity")
        if not 1 <= self.authority_sequence <= 0xFFFFFFFFFFFFFFFF:
            raise ValueError("authority sequence outside uint64 range")
        if len(self.checkpoint_hash) != 48 or len(self.authority_id) != 32:
            raise ValueError("invalid checkpoint hash or authority ID length")
        return (
            RECEIPT_DOMAIN
            + self.authority_id
            + self.request.encode()
            + self.leaf_index.to_bytes(4, "big")
            + self.authority_sequence.to_bytes(8, "big")
            + self.checkpoint_hash
        )


class ReservationAuthority(Protocol):
    """Transport adapter contract; implementations must be independently durable."""

    def reserve(self, request: ReservationRequest) -> ReservationReceipt:
        ...


def verify_reservation_receipt(
    receipt: ReservationReceipt,
    expected_request: ReservationRequest,
    authority_public_key: bytes,
    expected_authority_id: bytes,
) -> bool:
    """Verify exact request binding and the pinned Ed25519 authority signature."""
    try:
        if receipt.request != expected_request:
            return False
        if receipt.authority_id != expected_authority_id:
            return False
        if len(authority_public_key) != 32 or len(receipt.signature) != 64:
            return False
        public_key = Ed25519PublicKey.from_public_bytes(authority_public_key)
        public_key.verify(receipt.signature, receipt.signing_bytes())
        return True
    except (ValueError, InvalidSignature, TypeError):
        return False


class AuthorityTrifold2Signer:
    """Trifold2 client that signs only after validating a pinned authority receipt.

    This is experimental client code. The authority's anti-rollback properties
    are external and are NOT established by this class.
    """

    def __init__(
        self,
        key: Trifold2Key,
        signer_id: str,
        authority: ReservationAuthority,
        authority_public_key: bytes,
        authority_id: bytes,
    ):
        if len(authority_public_key) != 32 or len(authority_id) != 32:
            raise ValueError("authority public key and ID must each be 32 bytes")
        self.key = key
        self.signer_id = signer_id
        self.authority = authority
        self.authority_public_key = bytes(authority_public_key)
        self.authority_id = bytes(authority_id)

    def sign_with_request_id(
        self, digest: bytes, request_id: bytes
    ) -> tuple[int, bytes, ReservationReceipt]:
        """Reserve remotely, verify receipt, then sign; never falls back locally.

        The caller MUST persist request_id before calling this method. On an
        ambiguous timeout, retry with the identical request_id and digest.
        Never retry that ID with a different digest.
        """
        request = ReservationRequest(
            protocol="QLOCK2-TRIFOLD2",
            genesis_hash=self.key.genesis_hash,
            trifold_root=self.key.root,
            capacity=self.key.capacity,
            signer_id=self.signer_id,
            request_id=bytes(request_id),
            message_digest=bytes(digest),
        )
        request.validate()
        try:
            receipt = self.authority.reserve(request)
        except Exception as exc:
            raise ReservationError("reservation authority unavailable; signing stopped") from exc
        if not verify_reservation_receipt(
            receipt, request, self.authority_public_key, self.authority_id
        ):
            raise ReservationError("invalid reservation receipt; signing stopped")
        try:
            signature = self.key.sign(digest, receipt.leaf_index)
        except Exception:
            # The external allocation remains consumed; never request a replacement
            # leaf automatically after a post-reservation signing failure.
            raise
        return receipt.leaf_index, signature, receipt


def raw_ed25519_public_key(private_key: Ed25519PrivateKey) -> bytes:
    """Small helper for test/deployment tooling; private key storage is external."""
    return private_key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
