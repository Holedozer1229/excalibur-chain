"""Experimental 3-of-4 witnessed, durable Trifold2 reservation allocator.

The allocator database is crash-durable but is NOT trusted to resist rollback.
Four independently persisted witness stores pin one allocator scope and sign only
strictly extending checkpoints. A receipt is usable only with three distinct
witness signatures. This is a reference model, not a deployed distributed service.
"""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
import sqlite3
import stat
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping, Sequence

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey, Ed25519PublicKey,
)
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from .authority import REQUEST_DOMAIN, ReservationRequest
from .durable import ReservationError
from .trifold import Trifold2Key

CHECKPOINT_DOMAIN = b"EXCAL/QLOCK/V2/WITNESS-CHECKPOINT\x00"
ALLOCATOR_DOMAIN = b"EXCAL/QLOCK/V2/ALLOCATOR-GENESIS\x00"
RECORD_DOMAIN = b"EXCAL/QLOCK/V2/RESERVATION-RECORD\x00"
QUORUM_SIZE = 3
WITNESS_COUNT = 4


class QuorumError(ReservationError):
    """Checkpoint quorum unavailable, conflicting, rolled back, or invalid."""


def _sha384(data: bytes) -> bytes:
    return hashlib.sha384(data).digest()


def _scope_bytes(genesis: bytes, root: bytes, capacity: int, allocator_id: bytes) -> bytes:
    if len(genesis) != 32 or len(root) != 48 or len(allocator_id) != 32:
        raise ValueError("invalid allocator scope field length")
    if isinstance(capacity, bool) or not 1 <= capacity <= 0xFFFFFFFF:
        raise ValueError("capacity outside uint32 range")
    return genesis + root + capacity.to_bytes(4, "big") + allocator_id


def initial_checkpoint_hash(scope: bytes) -> bytes:
    return _sha384(ALLOCATOR_DOMAIN + scope)


@dataclass(frozen=True)
class WitnessSignature:
    witness_id: bytes
    signature: bytes


@dataclass(frozen=True)
class QuorumReservationReceipt:
    request: ReservationRequest
    leaf_index: int
    sequence: int
    allocator_id: bytes
    previous_checkpoint: bytes
    record_hash: bytes
    checkpoint_hash: bytes
    checkpoint_payload: bytes
    signatures: tuple[WitnessSignature, ...]


def checkpoint_payload(
    allocator_id: bytes, sequence: int, previous_checkpoint: bytes,
    record_hash: bytes, request: ReservationRequest, leaf_index: int,
) -> bytes:
    request_bytes = request.encode()
    if len(allocator_id) != 32 or len(previous_checkpoint) != 48 or len(record_hash) != 48:
        raise ValueError("invalid checkpoint field length")
    if not 1 <= sequence <= 0xFFFFFFFFFFFFFFFF:
        raise ValueError("checkpoint sequence outside uint64 range")
    if not 0 <= leaf_index < request.capacity:
        raise ValueError("leaf index outside capacity")
    return (
        CHECKPOINT_DOMAIN + allocator_id + sequence.to_bytes(8, "big")
        + previous_checkpoint + record_hash + leaf_index.to_bytes(4, "big")
        + len(request_bytes).to_bytes(4, "big") + request_bytes
    )


def verify_quorum_receipt(
    receipt: QuorumReservationReceipt,
    expected_request: ReservationRequest,
    witness_public_keys: Mapping[bytes, bytes],
    expected_allocator_id: bytes,
) -> bool:
    """Verify request, allocator scope, record hash, checkpoint and 3 witnesses."""
    try:
        if receipt.request != expected_request or receipt.allocator_id != expected_allocator_id:
            return False
        if len(expected_allocator_id) != 32:
            return False
        expected_record_hash = _sha384(
            RECORD_DOMAIN + receipt.request.encode()
            + receipt.leaf_index.to_bytes(4, "big")
            + receipt.sequence.to_bytes(8, "big")
            + receipt.previous_checkpoint
        )
        if expected_record_hash != receipt.record_hash:
            return False
        expected_payload = checkpoint_payload(
            receipt.allocator_id, receipt.sequence, receipt.previous_checkpoint,
            receipt.record_hash, receipt.request, receipt.leaf_index,
        )
        if expected_payload != receipt.checkpoint_payload:
            return False
        if _sha384(expected_payload) != receipt.checkpoint_hash:
            return False
        if len(receipt.signatures) < QUORUM_SIZE:
            return False
        seen: set[bytes] = set()
        valid = 0
        signed = CHECKPOINT_DOMAIN + receipt.checkpoint_hash + receipt.checkpoint_payload
        for item in receipt.signatures:
            if item.witness_id in seen:
                return False
            seen.add(item.witness_id)
            raw = witness_public_keys.get(item.witness_id)
            if raw is None or len(raw) != 32 or len(item.signature) != 64:
                continue
            Ed25519PublicKey.from_public_bytes(raw).verify(item.signature, signed)
            valid += 1
        return valid >= QUORUM_SIZE
    except (ValueError, InvalidSignature, TypeError, OverflowError):
        return False


class WitnessStore:
    """One witness with its own SQLite file and Ed25519 key.

    Persist the accepted checkpoint before returning its signature. An exact
    retry is idempotent; any competing or non-extending checkpoint is rejected.
    Each witness database/key must be administered and backed up independently.
    """

    def __init__(
        self, state_path: str | os.PathLike[str], private_key: Ed25519PrivateKey,
        genesis_hash: bytes, trifold_root: bytes, capacity: int, allocator_id: bytes,
    ):
        self.path = Path(state_path).expanduser().absolute()
        self.private_key = private_key
        self.public_key = private_key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
        self.witness_id = hashlib.sha256(self.public_key).digest()
        self.scope = _scope_bytes(genesis_hash, trifold_root, capacity, allocator_id)
        self.genesis_checkpoint = initial_checkpoint_hash(self.scope)
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        try:
            db = sqlite3.connect(str(self.path), timeout=30, isolation_level=None)
            db.execute("PRAGMA busy_timeout=30000")
            db.execute("PRAGMA journal_mode=DELETE")
            db.execute("PRAGMA synchronous=FULL")
            return db
        except sqlite3.Error as exc:
            raise QuorumError("witness storage unavailable") from exc

    def _init_db(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        existed = self.path.exists()
        if self.path.is_symlink():
            raise QuorumError("witness database may not be a symlink")
        if existed and not stat.S_ISREG(self.path.lstat().st_mode):
            raise QuorumError("witness database is not a regular file")
        if not existed:
            fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            os.close(fd)
        os.chmod(self.path, 0o600)
        with closing(self._connect()) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS witness_meta(
                singleton INTEGER PRIMARY KEY CHECK(singleton=1),
                scope BLOB NOT NULL, sequence INTEGER NOT NULL, checkpoint_hash BLOB NOT NULL
            )""")
            db.execute("""CREATE TABLE IF NOT EXISTS accepted_checkpoints(
                sequence INTEGER PRIMARY KEY, checkpoint_hash BLOB NOT NULL,
                previous_hash BLOB NOT NULL, payload BLOB NOT NULL, signature BLOB NOT NULL
            )""")
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT scope FROM witness_meta WHERE singleton=1").fetchone()
            if row is None:
                db.execute("INSERT INTO witness_meta VALUES(1, ?, 0, ?)",
                           (self.scope, self.genesis_checkpoint))
            elif bytes(row[0]) != self.scope:
                raise QuorumError("witness database is pinned to another allocator scope")
            db.execute("COMMIT")

    def sign_checkpoint(
        self, sequence: int, previous_hash: bytes, payload: bytes, checkpoint_hash: bytes,
    ) -> WitnessSignature:
        if _sha384(payload) != checkpoint_hash:
            raise QuorumError("checkpoint payload hash mismatch")
        # Enforce this witness's provisioned scope from the signed bytes;
        # do not trust the allocator to choose a matching scope.
        prefix = len(CHECKPOINT_DOMAIN)
        if len(payload) < prefix + 144:
            raise QuorumError("truncated checkpoint payload")
        payload_allocator = payload[prefix:prefix + 32]
        payload_sequence = int.from_bytes(payload[prefix + 32:prefix + 40], "big")
        payload_previous = payload[prefix + 40:prefix + 88]
        payload_record = payload[prefix + 88:prefix + 136]
        leaf_index = int.from_bytes(payload[prefix + 136:prefix + 140], "big")
        request_length = int.from_bytes(payload[prefix + 140:prefix + 144], "big")
        request_bytes = payload[prefix + 144:]
        if payload_allocator != self.scope[-32:] or payload_sequence != sequence:
            raise QuorumError("checkpoint does not match witness allocator scope or sequence")
        if payload_previous != previous_hash or len(request_bytes) != request_length:
            raise QuorumError("checkpoint link or request length mismatch")
        req_prefix = len(REQUEST_DOMAIN)
        if len(request_bytes) < req_prefix + 1 or request_bytes[:req_prefix] != REQUEST_DOMAIN:
            raise QuorumError("invalid canonical reservation request")
        signer_length = request_bytes[req_prefix]
        if not 1 <= signer_length <= 128:
            raise QuorumError("invalid signer identifier length")
        cursor = req_prefix + 1 + signer_length
        if len(request_bytes) != cursor + 32 + 48 + 4 + 32 + 48:
            raise QuorumError("invalid reservation request length")
        try:
            request_bytes[req_prefix + 1:cursor].decode("utf-8")
        except UnicodeDecodeError as exc:
            raise QuorumError("signer identifier is not valid UTF-8") from exc
        req_genesis = request_bytes[cursor:cursor + 32]
        req_root = request_bytes[cursor + 32:cursor + 80]
        req_capacity = int.from_bytes(request_bytes[cursor + 80:cursor + 84], "big")
        if (req_genesis, req_root, req_capacity) != (
            self.scope[:32], self.scope[32:80], int.from_bytes(self.scope[80:84], "big")
        ):
            raise QuorumError("reservation request differs from witness-pinned scope")
        expected_record = _sha384(
            RECORD_DOMAIN + request_bytes + leaf_index.to_bytes(4, "big")
            + sequence.to_bytes(8, "big") + previous_hash
        )
        if expected_record != payload_record:
            raise QuorumError("reservation record hash mismatch")
        signed = CHECKPOINT_DOMAIN + checkpoint_hash + payload
        with closing(self._connect()) as db:
            try:
                db.execute("BEGIN IMMEDIATE")
                current_seq, current_hash = db.execute(
                    "SELECT sequence, checkpoint_hash FROM witness_meta WHERE singleton=1"
                ).fetchone()
                current_hash = bytes(current_hash)
                if sequence == current_seq:
                    row = db.execute(
                        "SELECT checkpoint_hash, signature FROM accepted_checkpoints WHERE sequence=?",
                        (sequence,),
                    ).fetchone()
                    if row is None or bytes(row[0]) != checkpoint_hash:
                        raise QuorumError("witness refuses equivocation at an accepted sequence")
                    signature = bytes(row[1])
                    db.execute("COMMIT")
                    return WitnessSignature(self.witness_id, signature)
                if sequence != current_seq + 1 or previous_hash != current_hash:
                    raise QuorumError("checkpoint does not extend witness's latest checkpoint")
                signature = self.private_key.sign(signed)
                db.execute(
                    "INSERT INTO accepted_checkpoints VALUES(?, ?, ?, ?, ?)",
                    (sequence, checkpoint_hash, previous_hash, payload, signature),
                )
                db.execute(
                    "UPDATE witness_meta SET sequence=?, checkpoint_hash=? WHERE singleton=1",
                    (sequence, checkpoint_hash),
                )
                db.execute("COMMIT")
                return WitnessSignature(self.witness_id, signature)
            except QuorumError:
                if db.in_transaction:
                    db.execute("ROLLBACK")
                raise
            except sqlite3.Error as exc:
                if db.in_transaction:
                    db.execute("ROLLBACK")
                raise QuorumError("witness durable checkpoint write failed") from exc

    def head(self) -> tuple[int, bytes]:
        with closing(self._connect()) as db:
            row = db.execute(
                "SELECT sequence, checkpoint_hash FROM witness_meta WHERE singleton=1"
            ).fetchone()
            return int(row[0]), bytes(row[1])


class QuorumAllocator:
    """SQLite-serialized allocator requiring a 3-of-4 witness checkpoint.

    The allocator commits a reservation and checkpoint proposal before contacting
    witnesses. An interrupted proposal remains pending and blocks later indices
    until the same checkpoint obtains quorum. A stale/rolled-back allocator DB
    cannot advance witnesses from their newer checkpoint head.
    """

    def __init__(
        self, state_path: str | os.PathLike[str], genesis_hash: bytes,
        trifold_root: bytes, capacity: int, allocator_id: bytes,
        witnesses: Sequence[WitnessStore],
    ):
        if len(witnesses) != WITNESS_COUNT:
            raise ValueError("exactly four configured witnesses are required")
        ids = [w.witness_id for w in witnesses]
        if len(set(ids)) != WITNESS_COUNT:
            raise ValueError("witness identities must be distinct")
        self.path = Path(state_path).expanduser().absolute()
        self.lock_path = self.path.with_name(self.path.name + ".lock")
        self.genesis_hash, self.trifold_root = bytes(genesis_hash), bytes(trifold_root)
        self.capacity, self.allocator_id = capacity, bytes(allocator_id)
        self.scope = _scope_bytes(self.genesis_hash, self.trifold_root, capacity, self.allocator_id)
        self.witnesses = tuple(witnesses)
        self.witness_public_keys = {w.witness_id: w.public_key for w in witnesses}
        self.genesis_checkpoint = initial_checkpoint_hash(self.scope)
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        try:
            db = sqlite3.connect(str(self.path), timeout=30, isolation_level=None)
            db.execute("PRAGMA busy_timeout=30000")
            db.execute("PRAGMA journal_mode=DELETE")
            db.execute("PRAGMA synchronous=FULL")
            return db
        except sqlite3.Error as exc:
            raise QuorumError("allocator storage unavailable") from exc

    def _init_db(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if self.path.is_symlink():
            raise QuorumError("allocator database may not be a symlink")
        if not self.path.exists():
            fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            os.close(fd)
        os.chmod(self.path, 0o600)
        with closing(self._connect()) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS allocator_meta(
                singleton INTEGER PRIMARY KEY CHECK(singleton=1),
                scope BLOB NOT NULL, next_index INTEGER NOT NULL,
                sequence INTEGER NOT NULL, checkpoint_hash BLOB NOT NULL
            )""")
            db.execute("""CREATE TABLE IF NOT EXISTS reservations(
                request_id BLOB PRIMARY KEY, request_bytes BLOB NOT NULL,
                leaf_index INTEGER NOT NULL, sequence INTEGER NOT NULL,
                previous_hash BLOB NOT NULL, record_hash BLOB NOT NULL,
                checkpoint_hash BLOB NOT NULL, payload BLOB NOT NULL,
                certificate TEXT
            )""")
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT scope FROM allocator_meta WHERE singleton=1").fetchone()
            if row is None:
                db.execute("INSERT INTO allocator_meta VALUES(1, ?, 0, 0, ?)",
                           (self.scope, self.genesis_checkpoint))
            elif bytes(row[0]) != self.scope:
                raise QuorumError("allocator database belongs to another scope")
            db.execute("COMMIT")

    def _reservation_row(self, request_id: bytes):
        with closing(self._connect()) as db:
            return db.execute(
                """SELECT request_bytes, leaf_index, sequence, previous_hash,
                          record_hash, checkpoint_hash, payload, certificate
                   FROM reservations WHERE request_id=?""", (request_id,)
            ).fetchone()

    def _certify(self, request: ReservationRequest, row) -> QuorumReservationReceipt:
        (request_bytes, index, sequence, previous_hash, record_hash,
         checkpoint_hash, payload, certificate) = row
        if bytes(request_bytes) != request.encode():
            raise QuorumError("idempotency key reused with different request fields")
        if certificate:
            items = json.loads(certificate)
            signatures = tuple(WitnessSignature(bytes.fromhex(x[0]), bytes.fromhex(x[1])) for x in items)
        else:
            signatures_list: list[WitnessSignature] = []
            for witness in self.witnesses:
                try:
                    signatures_list.append(witness.sign_checkpoint(
                        int(sequence), bytes(previous_hash), bytes(payload), bytes(checkpoint_hash)
                    ))
                except QuorumError:
                    continue
            signatures = tuple(signatures_list)
            if len(signatures) >= QUORUM_SIZE:
                cert = json.dumps([[x.witness_id.hex(), x.signature.hex()] for x in signatures],
                                  separators=(",", ":"))
                with closing(self._connect()) as db:
                    db.execute("BEGIN IMMEDIATE")
                    db.execute("UPDATE reservations SET certificate=? WHERE request_id=?",
                               (cert, request.request_id))
                    db.execute("COMMIT")
        receipt = QuorumReservationReceipt(
            request=request, leaf_index=int(index), sequence=int(sequence),
            allocator_id=self.allocator_id, previous_checkpoint=bytes(previous_hash),
            record_hash=bytes(record_hash), checkpoint_hash=bytes(checkpoint_hash),
            checkpoint_payload=bytes(payload), signatures=signatures,
        )
        if not verify_quorum_receipt(receipt, request, self.witness_public_keys, self.allocator_id):
            raise QuorumError("fewer than three valid witness signatures; signing must stop")
        return receipt

    @contextmanager
    def _exclusive_allocator_lock(self):
        """Serialize the whole proposal/certification cycle across local processes."""
        fd = os.open(self.lock_path, os.O_CREAT | os.O_RDWR, 0o600)
        try:
            os.fchmod(fd, 0o600)
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)

    def reserve(self, request: ReservationRequest) -> QuorumReservationReceipt:
        # A local flock closes the race between checking pending proposals and
        # committing the next one. Independent allocator clones have distinct
        # lock files and are arbitrated by the four witnesses instead.
        with self._exclusive_allocator_lock():
            return self._reserve_locked(request)

    def _reserve_locked(self, request: ReservationRequest) -> QuorumReservationReceipt:
        request.validate()
        if (request.genesis_hash, request.trifold_root, request.capacity) != (
            self.genesis_hash, self.trifold_root, self.capacity
        ):
            raise QuorumError("request does not match allocator's pinned network/root/capacity")
        # Exact retry: the same durable proposal is re-certified idempotently.
        existing = self._reservation_row(request.request_id)
        if existing is not None:
            return self._certify(request, existing)

        # Finish any prior committed-but-unwitnessed proposal before allocating again.
        with closing(self._connect()) as db:
            pending = db.execute(
                "SELECT request_id FROM reservations WHERE certificate IS NULL ORDER BY sequence"
            ).fetchall()
        for (pending_id,) in pending:
            pending_row = self._reservation_row(bytes(pending_id))
            # The original request is reconstructed from its canonical fixed layout.
            # A pending proposal can only be resumed by its exact caller; do not
            # guess/decode user fields from storage.
            if bytes(pending_id) != request.request_id:
                raise QuorumError("prior reservation checkpoint is pending; retry its request ID first")

        with closing(self._connect()) as db:
            try:
                db.execute("BEGIN IMMEDIATE")
                row = db.execute(
                    "SELECT next_index, sequence, checkpoint_hash FROM allocator_meta WHERE singleton=1"
                ).fetchone()
                if row is None:
                    raise QuorumError("allocator metadata missing")
                index, sequence, previous_hash = int(row[0]), int(row[1]), bytes(row[2])
                if index >= self.capacity:
                    raise QuorumError("one-time leaf pool exhausted")
                next_sequence = sequence + 1
                record_hash = _sha384(
                    RECORD_DOMAIN + request.encode() + index.to_bytes(4, "big")
                    + next_sequence.to_bytes(8, "big") + previous_hash
                )
                payload = checkpoint_payload(
                    self.allocator_id, next_sequence, previous_hash, record_hash, request, index
                )
                checkpoint_hash = _sha384(payload)
                db.execute(
                    """INSERT INTO reservations VALUES(?, ?, ?, ?, ?, ?, ?, ?, NULL)""",
                    (request.request_id, request.encode(), index, next_sequence, previous_hash,
                     record_hash, checkpoint_hash, payload),
                )
                db.execute(
                    "UPDATE allocator_meta SET next_index=?, sequence=?, checkpoint_hash=? WHERE singleton=1",
                    (index + 1, next_sequence, checkpoint_hash),
                )
                db.execute("COMMIT")
            except QuorumError:
                if db.in_transaction:
                    db.execute("ROLLBACK")
                raise
            except sqlite3.Error as exc:
                if db.in_transaction:
                    db.execute("ROLLBACK")
                raise QuorumError("allocator reservation commit failed") from exc
        return self._certify(request, self._reservation_row(request.request_id))


class QuorumTrifold2Signer:
    """Client that signs only after independently verifying a 3-of-4 receipt."""

    def __init__(
        self, key: Trifold2Key, signer_id: str, authority: QuorumAllocator,
        witness_public_keys: Mapping[bytes, bytes],
    ):
        self.key, self.signer_id, self.authority = key, signer_id, authority
        self.witness_public_keys = dict(witness_public_keys)

    def sign_with_request_id(self, digest: bytes, request_id: bytes):
        request = ReservationRequest(
            protocol="QLOCK2-TRIFOLD2", genesis_hash=self.key.genesis_hash,
            trifold_root=self.key.root, capacity=self.key.capacity,
            signer_id=self.signer_id, request_id=bytes(request_id),
            message_digest=bytes(digest),
        )
        receipt = self.authority.reserve(request)
        if not verify_quorum_receipt(receipt, request, self.witness_public_keys, self.authority.allocator_id):
            raise QuorumError("invalid witness quorum receipt; signing stopped")
        signature = self.key.sign(digest, receipt.leaf_index)
        return receipt.leaf_index, signature, receipt
