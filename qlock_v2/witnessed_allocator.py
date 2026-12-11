"""Test-only SQLite allocator with a 3-of-4 non-equivocating witness checkpoint."""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

DOMAIN = b"EXCAL/QLOCK/V2/WITNESS-CHECKPOINT\x00"
QUORUM = 3
WITNESS_COUNT = 4


class AllocatorError(RuntimeError):
    pass


def _connect(path: Path) -> sqlite3.Connection:
    db = sqlite3.connect(str(path), timeout=30, isolation_level=None)
    db.execute("PRAGMA busy_timeout=30000")
    db.execute("PRAGMA journal_mode=DELETE")
    db.execute("PRAGMA synchronous=FULL")
    return db


def _canon(obj: dict) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")


@dataclass(frozen=True)
class Checkpoint:
    sequence: int
    previous_hash: bytes
    request: dict
    leaf_index: int
    checkpoint_hash: bytes

    def body(self) -> bytes:
        if self.sequence < 1 or len(self.previous_hash) != 48 or len(self.checkpoint_hash) != 48:
            raise ValueError("invalid checkpoint fields")
        raw = _canon({
            "sequence": self.sequence,
            "previous_hash": self.previous_hash.hex(),
            "request": self.request,
            "leaf_index": self.leaf_index,
        })
        expected = hashlib.sha384(DOMAIN + raw).digest()
        if expected != self.checkpoint_hash:
            raise ValueError("checkpoint hash mismatch")
        return DOMAIN + raw + self.checkpoint_hash


@dataclass(frozen=True)
class WitnessSignature:
    witness_id: str
    public_key: bytes
    signature: bytes


@dataclass(frozen=True)
class QuorumCertificate:
    checkpoint: Checkpoint
    signatures: tuple[WitnessSignature, ...]

    def verify(self, pinned_keys: dict[str, bytes]) -> bool:
        valid = set()
        try:
            body = self.checkpoint.body()
            for item in self.signatures:
                expected = pinned_keys.get(item.witness_id)
                if expected is None or item.public_key != expected or item.witness_id in valid:
                    continue
                Ed25519PublicKey.from_public_bytes(expected).verify(item.signature, body)
                valid.add(item.witness_id)
            return len(valid) >= QUORUM
        except (ValueError, InvalidSignature, TypeError):
            return False


class SQLiteWitness:
    """One independently administered witness with a durable per-sequence lock."""

    def __init__(self, witness_id: str, path: str | os.PathLike[str],
                 private_key: Ed25519PrivateKey | None = None):
        if not witness_id or len(witness_id.encode("utf-8")) > 128:
            raise ValueError("invalid witness id")
        self.witness_id = witness_id
        self.path = Path(path).absolute()
        self.private_key = private_key or Ed25519PrivateKey.generate()
        self.public_key = self.private_key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(_connect(self.path)) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS witness_meta (
                singleton INTEGER PRIMARY KEY CHECK(singleton=1),
                sequence INTEGER NOT NULL, checkpoint_hash BLOB NOT NULL)""")
            db.execute("""INSERT OR IGNORE INTO witness_meta VALUES(1, 0, ?)""", (bytes(48),))
            db.execute("""CREATE TABLE IF NOT EXISTS witness_locks (
                sequence INTEGER PRIMARY KEY, checkpoint_hash BLOB NOT NULL,
                body BLOB NOT NULL, signature BLOB NOT NULL)""")

    def latest(self) -> tuple[int, bytes]:
        with closing(_connect(self.path)) as db:
            row = db.execute("SELECT sequence, checkpoint_hash FROM witness_meta WHERE singleton=1").fetchone()
            return int(row[0]), bytes(row[1])

    def sign_checkpoint(self, checkpoint: Checkpoint) -> WitnessSignature:
        body = checkpoint.body()
        with closing(_connect(self.path)) as db:
            db.execute("BEGIN IMMEDIATE")
            seq, head = db.execute(
                "SELECT sequence, checkpoint_hash FROM witness_meta WHERE singleton=1"
            ).fetchone()
            if checkpoint.sequence <= seq:
                prior = db.execute(
                    "SELECT checkpoint_hash, body, signature FROM witness_locks WHERE sequence=?",
                    (checkpoint.sequence,),
                ).fetchone()
                if prior and bytes(prior[0]) == checkpoint.checkpoint_hash and bytes(prior[1]) == body:
                    db.execute("COMMIT")
                    return WitnessSignature(self.witness_id, self.public_key, bytes(prior[2]))
                db.execute("ROLLBACK")
                raise AllocatorError("witness refuses equivocation or stale checkpoint")
            if checkpoint.sequence != seq + 1 or checkpoint.previous_hash != bytes(head):
                db.execute("ROLLBACK")
                raise AllocatorError("witness checkpoint is not the exact next link")
            signature = self.private_key.sign(body)
            db.execute("INSERT INTO witness_locks VALUES(?,?,?,?)",
                       (checkpoint.sequence, checkpoint.checkpoint_hash, body, signature))
            db.execute("UPDATE witness_meta SET sequence=?, checkpoint_hash=? WHERE singleton=1",
                       (checkpoint.sequence, checkpoint.checkpoint_hash))
            db.execute("COMMIT")
            return WitnessSignature(self.witness_id, self.public_key, signature)


class DurableWitnessedAllocator:
    """Single-writer SQLite allocator; witnesses are separate durable failure domains.

    An unfinished pending checkpoint blocks all different requests. Retry its request
    ID exactly. The allocator never treats fewer than three witness signatures as commit.
    """

    def __init__(self, path: str | os.PathLike[str], witnesses: Iterable[SQLiteWitness]):
        self.path = Path(path).absolute()
        self.witnesses = tuple(witnesses)
        if len(self.witnesses) != WITNESS_COUNT:
            raise ValueError("exactly four witnesses are required")
        ids = [w.witness_id for w in self.witnesses]
        if len(set(ids)) != WITNESS_COUNT:
            raise ValueError("witness IDs must be unique")
        self.pinned_keys = {w.witness_id: w.public_key for w in self.witnesses}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(_connect(self.path)) as db:
            db.execute("""CREATE TABLE IF NOT EXISTS allocator_meta (
                singleton INTEGER PRIMARY KEY CHECK(singleton=1),
                sequence INTEGER NOT NULL, checkpoint_hash BLOB NOT NULL,
                next_leaf INTEGER NOT NULL)""")
            db.execute("INSERT OR IGNORE INTO allocator_meta VALUES(1,0,?,0)", (bytes(48),))
            db.execute("""CREATE TABLE IF NOT EXISTS allocator_identity (
                singleton INTEGER PRIMARY KEY CHECK(singleton=1),
                genesis BLOB NOT NULL, root BLOB NOT NULL,
                capacity INTEGER NOT NULL, signer_id TEXT NOT NULL)""")
            db.execute("""CREATE TABLE IF NOT EXISTS reservations (
                request_id BLOB PRIMARY KEY, request BLOB NOT NULL, leaf_index INTEGER NOT NULL,
                sequence INTEGER NOT NULL, checkpoint_hash BLOB NOT NULL,
                certificate BLOB, state TEXT NOT NULL)""")

    @staticmethod
    def _request_bytes(request: dict) -> bytes:
        required = {"genesis", "root", "capacity", "signer_id", "request_id", "message_digest"}
        if set(request) != required:
            raise ValueError("request fields do not match protocol")
        if len(bytes.fromhex(request["genesis"])) != 32 or len(bytes.fromhex(request["root"])) != 48:
            raise ValueError("invalid genesis or root")
        if len(bytes.fromhex(request["request_id"])) != 32 or len(bytes.fromhex(request["message_digest"])) != 48:
            raise ValueError("invalid request ID or digest")
        cap = request["capacity"]
        if isinstance(cap, bool) or not isinstance(cap, int) or not 1 <= cap <= 0xFFFFFFFF:
            raise ValueError("invalid capacity")
        if not request["signer_id"] or len(request["signer_id"].encode("utf-8")) > 128:
            raise ValueError("invalid signer ID")
        return _canon(request)

    def _check_witness_head(self, sequence: int, checkpoint_hash: bytes) -> None:
        heads = [w.latest() for w in self.witnesses]
        # Any witness ahead of the allocator proves its local DB is stale/rolled back.
        if any(s > sequence for s, _ in heads):
            raise AllocatorError("allocator rollback detected by an independent witness")
        # Require a quorum to agree exactly with allocator state before extending it.
        matching = sum(1 for s, h in heads if s == sequence and h == checkpoint_hash)
        if matching < QUORUM:
            raise AllocatorError("no witness quorum agrees with allocator checkpoint")

    def reserve(self, request: dict, *, lose_response: bool = False) -> dict:
        request_bytes = self._request_bytes(request)
        request_id = bytes.fromhex(request["request_id"])
        # Keep the allocator write lock across witness RPCs. Other allocator
        # processes serialize here; a crash rolls back local state, while
        # witness locks let an exact retry reconstruct the same checkpoint.
        with closing(_connect(self.path)) as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                identity = (bytes.fromhex(request["genesis"]), bytes.fromhex(request["root"]),
                            request["capacity"], request["signer_id"])
                bound = db.execute(
                    "SELECT genesis, root, capacity, signer_id FROM allocator_identity WHERE singleton=1"
                ).fetchone()
                if bound is None:
                    db.execute("INSERT INTO allocator_identity VALUES(1,?,?,?,?)", identity)
                elif tuple(bound) != identity:
                    raise AllocatorError("allocator is permanently bound to another genesis/root/capacity/signer")
                meta = db.execute(
                    "SELECT sequence, checkpoint_hash, next_leaf FROM allocator_meta WHERE singleton=1"
                ).fetchone()
                seq, head, next_leaf = int(meta[0]), bytes(meta[1]), int(meta[2])
                prior = db.execute(
                    "SELECT request, leaf_index, sequence, checkpoint_hash, certificate, state "
                    "FROM reservations WHERE request_id=?", (request_id,)
                ).fetchone()
                if prior:
                    if bytes(prior[0]) != request_bytes:
                        raise AllocatorError("request ID reused with different fields")
                    if prior[5] != "COMMITTED":
                        raise AllocatorError("unexpected non-committed reservation row")
                    receipt = json.loads(bytes(prior[4]).decode("ascii"))
                    db.execute("COMMIT")
                    if lose_response:
                        raise TimeoutError("simulated lost response after durable commit")
                    return receipt

                pending = db.execute(
                    "SELECT request_id FROM reservations WHERE state='PENDING'"
                ).fetchone()
                if pending:
                    raise AllocatorError("allocator contains an unresolved pending checkpoint")
                if next_leaf >= request["capacity"]:
                    raise AllocatorError("leaf capacity exhausted")
                leaf, sequence = next_leaf, seq + 1
                raw = {
                    "sequence": sequence, "previous_hash": head.hex(),
                    "request": request, "leaf_index": leaf,
                }
                checkpoint_hash = hashlib.sha384(DOMAIN + _canon(raw)).digest()
                cp = Checkpoint(sequence, head, request, leaf, checkpoint_hash)

                # A witness may already have locked this exact checkpoint if
                # the allocator crashed before its SQLite transaction committed.
                # Any other ahead/forked witness state is a hard stop.
                heads = [w.latest() for w in self.witnesses]
                for witness_seq, witness_hash in heads:
                    if witness_seq > seq and not (
                        witness_seq == sequence and witness_hash == checkpoint_hash
                    ):
                        raise AllocatorError("allocator rollback or split-brain detected")
                    if witness_seq == seq and witness_hash != head:
                        raise AllocatorError("witness checkpoint disagrees with allocator head")
                matching_base = sum(1 for witness_seq, witness_hash in heads
                                    if witness_seq == seq and witness_hash == head)
                matching_candidate = sum(1 for witness_seq, witness_hash in heads
                                         if witness_seq == sequence and witness_hash == checkpoint_hash)
                if matching_base + matching_candidate < QUORUM:
                    raise AllocatorError("fewer than three witnesses can extend this exact history")

                signatures = []
                for witness in self.witnesses:
                    try:
                        signatures.append(witness.sign_checkpoint(cp))
                    except AllocatorError:
                        # A witness may already have signed this exact checkpoint
                        # and returned it idempotently; any conflict is excluded.
                        continue
                cert = QuorumCertificate(cp, tuple(signatures))
                if not cert.verify(self.pinned_keys):
                    raise AllocatorError("fewer than three valid witness signatures; refusing allocation")

                encoded = _canon({
                    "checkpoint": {
                        "sequence": sequence, "previous_hash": head.hex(),
                        "request": request, "leaf_index": leaf,
                        "checkpoint_hash": checkpoint_hash.hex(),
                    },
                    "signatures": [
                        {"witness_id": sig.witness_id, "public_key": sig.public_key.hex(),
                         "signature": sig.signature.hex()} for sig in signatures
                    ],
                })
                db.execute(
                    "INSERT INTO reservations VALUES(?,?,?,?,?,?,'COMMITTED')",
                    (request_id, request_bytes, leaf, sequence, checkpoint_hash, encoded),
                )
                db.execute(
                    "UPDATE allocator_meta SET sequence=?, checkpoint_hash=?, next_leaf=? WHERE singleton=1",
                    (sequence, checkpoint_hash, leaf + 1),
                )
                db.execute("COMMIT")
            except Exception:
                if db.in_transaction:
                    db.execute("ROLLBACK")
                raise
        if lose_response:
            raise TimeoutError("simulated lost response after durable commit")
        return json.loads(encoded.decode("ascii"))


class WitnessedAuthorityTrifold2Signer:
    """Experimental Trifold2 client that requires a verified 3-of-4 certificate."""

    def __init__(self, key, signer_id: str, allocator: DurableWitnessedAllocator):
        self.key = key
        self.signer_id = signer_id
        self.allocator = allocator

    def sign_with_request_id(self, digest: bytes, request_id: bytes):
        from .durable import ReservationError

        if len(digest) != 48 or len(request_id) != 32:
            raise ValueError("digest must be 48 bytes and request ID 32 bytes")
        request = {
            "genesis": self.key.genesis_hash.hex(),
            "root": self.key.root.hex(),
            "capacity": self.key.capacity,
            "signer_id": self.signer_id,
            "request_id": bytes(request_id).hex(),
            "message_digest": bytes(digest).hex(),
        }
        try:
            receipt = self.allocator.reserve(request)
        except Exception as exc:
            raise ReservationError("witnessed allocator unavailable; signing stopped") from exc
        if not self.allocator.verify_receipt(receipt):
            raise ReservationError("invalid 3-of-4 witness certificate; signing stopped")
        checkpoint = receipt.get("checkpoint", {})
        if checkpoint.get("request") != request:
            raise ReservationError("witness certificate does not bind exact signing request")
        leaf = checkpoint.get("leaf_index")
        if isinstance(leaf, bool) or not isinstance(leaf, int) or not 0 <= leaf < self.key.capacity:
            raise ReservationError("witness certificate leaf is outside Trifold2 capacity")
        signature = self.key.sign(digest, leaf)
        return leaf, signature, receipt


    def verify_receipt(self, receipt: dict) -> bool:
        try:
            c = receipt["checkpoint"]
            cp = Checkpoint(int(c["sequence"]), bytes.fromhex(c["previous_hash"]),
                            c["request"], int(c["leaf_index"]), bytes.fromhex(c["checkpoint_hash"]))
            signatures = tuple(WitnessSignature(s["witness_id"], bytes.fromhex(s["public_key"]),
                                                bytes.fromhex(s["signature"]))
                               for s in receipt["signatures"])
            return QuorumCertificate(cp, signatures).verify(self.pinned_keys)
        except (KeyError, TypeError, ValueError):
            return False
