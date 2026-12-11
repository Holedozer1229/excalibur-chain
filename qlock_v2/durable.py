"""Crash-safe, monotonic Trifold2 one-time-leaf reservation.

This is experimental wallet-side state, not consensus code. Each leaf is committed
as burned in SQLite before signing starts. A crash can waste a leaf but cannot
make this implementation reuse one, provided the state database is not rolled
back, copied from an older backup, or maliciously modified.
"""
from __future__ import annotations

import os
import stat
from contextlib import closing
import sqlite3
import time
from pathlib import Path

from .trifold import Trifold2Key


class ReservationError(RuntimeError):
    """Signer state is unavailable, inconsistent, or exhausted."""


class DurableTrifold2Signer:
    """Serialize concurrent signers and burn each leaf before producing a signature.

    The SQLite BEGIN IMMEDIATE transaction is the cross-thread/process mutex.
    FULL synchronous mode and a committed transaction precede the call to
    Trifold2Key.sign(). The DB is bound to the exact network, root and capacity.
    """

    def __init__(self, key: Trifold2Key, state_path: str | os.PathLike[str],
                 *, busy_timeout_ms: int = 30_000):
        if busy_timeout_ms < 1:
            raise ValueError("busy_timeout_ms must be positive")
        if os.name != "posix":
            raise ReservationError(
                "this reference signer requires POSIX permission and directory-fsync semantics"
            )
        self.key = key
        self.path = Path(state_path).expanduser().absolute()
        self.busy_timeout_ms = busy_timeout_ms
        self._prepare_path()
        self._initialize()

    def _prepare_path(self) -> None:
        parent = self.path.parent
        if not parent.exists() or not parent.is_dir():
            raise ReservationError("signer-state parent directory must already exist")
        if self.path.is_symlink():
            raise ReservationError("refusing symlink signer-state database")
        if self.path.exists():
            try:
                existing = self.path.lstat()
            except OSError as exc:
                raise ReservationError("cannot inspect signer-state file") from exc
            if not stat.S_ISREG(existing.st_mode):
                raise ReservationError("signer-state path is not a regular file")
            if existing.st_uid != os.getuid() or existing.st_nlink != 1:
                raise ReservationError("signer-state file must be user-owned with one hard link")
        existed = self.path.exists()
        if not existed:
            try:
                fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            except FileExistsError:
                # Another process won first-time creation; validate it below.
                pass
            else:
                os.close(fd)
                self._fsync_directory(parent)
        try:
            os.chmod(self.path, 0o600)
        except OSError as exc:
            raise ReservationError("cannot secure signer-state file permissions") from exc

    @staticmethod
    def _fsync_directory(directory: Path) -> None:
        # POSIX directory fsync makes the newly created filename durable.
        if os.name == "posix":
            fd = os.open(directory, os.O_RDONLY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)

    def _connect(self) -> sqlite3.Connection:
        db = None
        try:
            db = sqlite3.connect(
                str(self.path), timeout=self.busy_timeout_ms / 1000,
                isolation_level=None,
            )
            db.execute(f"PRAGMA busy_timeout={int(self.busy_timeout_ms)}")
            db.execute("PRAGMA journal_mode=DELETE")
            db.execute("PRAGMA synchronous=FULL")
            db.execute("PRAGMA foreign_keys=ON")
            return db
        except (sqlite3.Error, OSError) as exc:
            if db is not None:
                db.close()
            raise ReservationError("cannot open durable signer state") from exc

    @staticmethod
    def _validate_burned_prefix(db: sqlite3.Connection, next_index: int, capacity: int) -> None:
        if isinstance(next_index, bool) or not isinstance(next_index, int):
            raise ReservationError("signer-state next index is not an integer")
        if not 0 <= next_index <= capacity:
            raise ReservationError("signer-state next index is outside tree capacity")
        count, first, last = db.execute(
            "SELECT COUNT(*), MIN(leaf_index), MAX(leaf_index) FROM burned_leaves"
        ).fetchone()
        if next_index == 0:
            valid = count == 0 and first is None and last is None
        else:
            valid = count == next_index and first == 0 and last == next_index - 1
        if not valid:
            raise ReservationError("burned-leaf ledger is inconsistent; refusing to sign")

    def _initialize(self) -> None:
        try:
            with closing(self._connect()) as db:
                db.execute("""
                    CREATE TABLE IF NOT EXISTS signer_meta (
                        singleton INTEGER PRIMARY KEY CHECK(singleton=1),
                        genesis BLOB NOT NULL,
                        root BLOB NOT NULL,
                        capacity INTEGER NOT NULL,
                        next_index INTEGER NOT NULL
                    )
                """)
                db.execute("""
                    CREATE TABLE IF NOT EXISTS burned_leaves (
                        leaf_index INTEGER PRIMARY KEY,
                        burned_ns INTEGER NOT NULL,
                        reason TEXT NOT NULL
                    )
                """)
                db.execute("BEGIN IMMEDIATE")
                row = db.execute(
                    "SELECT genesis, root, capacity, next_index FROM signer_meta WHERE singleton=1"
                ).fetchone()
                identity = (self.key.genesis_hash, self.key.root, self.key.capacity)
                if row is None:
                    db.execute(
                        "INSERT INTO signer_meta VALUES(1, ?, ?, ?, 0)", identity
                    )
                elif tuple(row[:3]) != identity:
                    raise ReservationError(
                        "state database belongs to a different genesis, root, or tree capacity"
                    )
                if row is not None:
                    self._validate_burned_prefix(db, row[3], self.key.capacity)
                db.execute("COMMIT")
        except ReservationError:
            raise
        except sqlite3.Error as exc:
            raise ReservationError("cannot initialize durable signer state") from exc

    def reserve_next(self) -> int:
        """Durably burn and return the next unused leaf index."""
        try:
            with closing(self._connect()) as db:
                db.execute("BEGIN IMMEDIATE")
                row = db.execute(
                    "SELECT next_index, capacity FROM signer_meta WHERE singleton=1"
                ).fetchone()
                if row is None or row[1] != self.key.capacity:
                    raise ReservationError("signer-state metadata missing or inconsistent")
                index, capacity = row
                self._validate_burned_prefix(db, index, capacity)
                if index >= capacity:
                    raise ReservationError("Trifold2 one-time leaf pool exhausted")
                db.execute(
                    "INSERT INTO burned_leaves(leaf_index, burned_ns, reason) VALUES(?, ?, ?)",
                    (index, time.time_ns(), "reserved-before-sign"),
                )
                db.execute(
                    "UPDATE signer_meta SET next_index=? WHERE singleton=1",
                    (index + 1,),
                )
                db.execute("COMMIT")
                return index
        except ReservationError:
            raise
        except sqlite3.Error as exc:
            raise ReservationError("leaf reservation failed; signer must fail closed") from exc

    def sign_next(self, digest: bytes) -> tuple[int, bytes]:
        """Burn first, then sign. Any later exception permanently wastes that leaf."""
        index = self.reserve_next()
        try:
            signature = self.key.sign(digest, index)
        except Exception:
            # Do not unburn: a failure after reservation is intentionally a gap.
            raise
        return index, signature

    def burned_indices(self) -> tuple[int, ...]:
        """Diagnostic view; never used to infer that an unrecorded leaf is safe."""
        try:
            with closing(self._connect()) as db:
                rows = db.execute(
                    "SELECT leaf_index FROM burned_leaves ORDER BY leaf_index"
                ).fetchall()
                return tuple(row[0] for row in rows)
        except sqlite3.Error as exc:
            raise ReservationError("cannot read signer-state database") from exc

    def next_index(self) -> int:
        try:
            with closing(self._connect()) as db:
                row = db.execute(
                    "SELECT next_index FROM signer_meta WHERE singleton=1"
                ).fetchone()
                if row is None:
                    raise ReservationError("signer-state metadata missing")
                return row[0]
        except sqlite3.Error as exc:
            raise ReservationError("cannot read signer-state database") from exc
