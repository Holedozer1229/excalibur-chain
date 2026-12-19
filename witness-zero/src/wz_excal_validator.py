#!/usr/bin/env python3
"""Witness-Zero WZ1 frame validator and ExcalAuditLog hash-chain.

Enforces BRK-04 invariants, c16:active / c16:bypassed quarantine
transitions, EXCAL_SWAP stratum reassignment rules
(WZ-EXCAL-STRATUM-01), BTC anchor ring parity
(WZ-EXCAL-BTC-BRIDGE-01), and an append-only NDJSON SHA-256 chain.

Honest limits, stated plainly:
- The chain hash is unkeyed. Anyone with write access to the log file
  can rewrite it from genesis or truncate the tail; a prefix verifies
  clean. Detecting that needs an external head commitment -- use
  ``verify_head`` with a checkpoint anchored outside the file.
- ``sig=`` frame fields are stored and bound into the entry hash, but
  no key scheme is defined in the specs, so signatures are NOT
  verified. ``sig_verified`` is always False. A signature field is
  provenance, not authentication, and never finality.
- Tribunal quorum is a caller-asserted boolean. It is recorded, not
  proven.
"""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
from dataclasses import dataclass, field
from typing import Any, Dict, FrozenSet, List, Optional, Sequence, Tuple

from wz_anchor_guard import AnchorState, BtcAnchorCheckpoint, GENESIS_HASH

VALID_C16_STATES = frozenset({"none", "c16:active", "c16:bypassed"})
VALID_RINGS = frozenset(
    {"GREEN", "AMBER", "BTC_FINAL", "RED", "GOLD", "AMETHYST", "DARK_CRYSTAL"}
)
# Ring parity by anchor state. BTC_FINAL + c16 shim stays AMBER per
# WZ-EXCAL-BTC-BRIDGE-01 section 3; that case is handled in
# validate_anchor_ring_parity via the evict argument.
ANCHOR_STATE_ALLOWED_RINGS: Dict[AnchorState, FrozenSet[str]] = {
    AnchorState.PENDING_ANCHOR: frozenset({"AMBER"}),
    AnchorState.MEMPOOL_SEEN: frozenset({"AMBER"}),
    AnchorState.BTC_FINAL: frozenset({"GREEN", "BTC_FINAL"}),
    AnchorState.RED: frozenset({"RED", "DARK_CRYSTAL"}),
}
FRAME_FIELDS = frozenset({
    "op", "shard", "target", "seq", "epoch", "stratum", "relay_st",
    "evict", "ring", "brk", "anchor_state", "checkpoint_digest",
    "head_hash", "btc_net", "txid", "vout", "confs",
    "prev", "prev_st", "next", "next_st", "sig",
})
_HEX64 = re.compile(r"^[0-9a-f]{64}$")
_UINT = re.compile(r"^(0|[1-9][0-9]*)$")
_IDENT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,255}$")


class ValidationError(ValueError):
    """Raised when a WZ1 frame, BRK-04 invariant, or audit log fails."""


class AuditChainError(ValidationError):
    """Raised when the audit hash-chain itself is broken."""


@dataclass(frozen=True)
class Brk04Policy:
    tail_spend_cap_usd: float = 0.0
    rent_extraction_allowed: bool = False

    def verify(self) -> None:
        if self.tail_spend_cap_usd != 0.0:
            raise ValidationError(
                f"BRK-04 violation: tail_spend_cap_usd={self.tail_spend_cap_usd} != 0.0"
            )
        if self.rent_extraction_allowed is not False:
            raise ValidationError(
                "BRK-04 violation: rent_extraction_allowed must be False"
            )


@dataclass(frozen=True)
class AuditEntry:
    seq: int
    epoch: int
    op: str
    target: str
    stratum: int
    evict: str
    ring: str
    prev_hash: str
    entry_hash: str
    brk_cap: float = 0.0
    brk_rent: bool = False
    tribunal_quorum_witnessed: bool = False
    btc_final_proof: bool = False
    anchor_state: Optional[str] = None
    checkpoint_digest: Optional[str] = None
    # Frame fields bound into the entry hash (bridge + stratum specs).
    shard: Optional[str] = None
    head_hash: Optional[str] = None
    btc_net: Optional[str] = None
    txid: Optional[str] = None
    vout: Optional[int] = None
    confs: Optional[int] = None
    prev_src: Optional[str] = None
    prev_st: Optional[int] = None
    next_src: Optional[str] = None
    next_st: Optional[int] = None
    sig: Optional[str] = None
    sig_verified: bool = False

    def canonical_payload(self) -> bytes:
        obj = {
            "seq": self.seq, "epoch": self.epoch, "op": self.op,
            "target": self.target, "stratum": self.stratum,
            "evict": self.evict, "ring": self.ring,
            "prev_hash": self.prev_hash, "brk_cap": self.brk_cap,
            "brk_rent": self.brk_rent,
            "tribunal_quorum_witnessed": self.tribunal_quorum_witnessed,
            "btc_final_proof": self.btc_final_proof,
            "anchor_state": self.anchor_state,
            "checkpoint_digest": self.checkpoint_digest,
            "shard": self.shard, "head_hash": self.head_hash,
            "btc_net": self.btc_net, "txid": self.txid,
            "vout": self.vout, "confs": self.confs,
            "prev_src": self.prev_src, "prev_st": self.prev_st,
            "next_src": self.next_src, "next_st": self.next_st,
            "sig": self.sig, "sig_verified": self.sig_verified,
        }
        return json.dumps(obj, sort_keys=True, separators=(",", ":")).encode("utf-8")

    def compute_hash(self) -> str:
        return hashlib.sha256(self.canonical_payload()).hexdigest()

    def to_record(self) -> Dict[str, Any]:
        return {
            "seq": self.seq, "epoch": self.epoch, "op": self.op,
            "target": self.target, "stratum": self.stratum,
            "evict": self.evict, "ring": self.ring,
            "prev_hash": self.prev_hash, "entry_hash": self.entry_hash,
            "brk_cap": self.brk_cap, "brk_rent": self.brk_rent,
            "tribunal_quorum_witnessed": self.tribunal_quorum_witnessed,
            "btc_final_proof": self.btc_final_proof,
            "anchor_state": self.anchor_state,
            "checkpoint_digest": self.checkpoint_digest,
            "shard": self.shard, "head_hash": self.head_hash,
            "btc_net": self.btc_net, "txid": self.txid,
            "vout": self.vout, "confs": self.confs,
            "prev_src": self.prev_src, "prev_st": self.prev_st,
            "next_src": self.next_src, "next_st": self.next_st,
            "sig": self.sig, "sig_verified": self.sig_verified,
        }


def parse_wz1_frame(frame: str) -> Dict[str, str]:
    """Parse a pipe-delimited WZ1 frame. Duplicate/unknown keys fail closed."""
    parts = [p.strip() for p in frame.strip().split("|")]
    if not parts or parts[0] != "WZ1":
        raise ValidationError("Frame must start with WZ1")
    parsed: Dict[str, str] = {}
    for token in parts[1:]:
        if not token:
            raise ValidationError("Empty WZ1 token")
        if "=" not in token:
            raise ValidationError(f"Malformed WZ1 token: {token!r}")
        k, v = token.split("=", 1)
        k, v = k.strip(), v.strip()
        if k not in FRAME_FIELDS:
            raise ValidationError(f"Unknown WZ1 field: {k!r}")
        if k in parsed:
            raise ValidationError(f"Duplicate WZ1 field: {k!r}")
        if not v:
            raise ValidationError(f"Empty WZ1 value for {k!r}")
        parsed[k] = v
    return parsed


def _parse_uint(raw: Optional[str], name: str, *, lo: int, hi: int) -> int:
    if raw is None or not _UINT.match(raw):
        raise ValidationError(f"Invalid {name}: {raw!r}")
    value = int(raw)
    if not (lo <= value <= hi):
        raise ValidationError(f"{name} out of range [{lo},{hi}]: {value}")
    return value


def _parse_brk04(raw_brk: Optional[str]) -> Brk04Policy:
    if not raw_brk:
        raise ValidationError("Missing brk=BRK-04:<cap>:<rent> field")
    pieces = raw_brk.split(":")
    if len(pieces) != 3 or pieces[0] != "BRK-04":
        raise ValidationError(f"Invalid BRK-04 field: {raw_brk!r}")
    try:
        cap = float(pieces[1])
    except ValueError as exc:
        raise ValidationError(f"Invalid BRK-04 cap: {pieces[1]!r}") from exc
    rent_str = pieces[2].lower()
    if rent_str not in {"true", "false"}:
        raise ValidationError(f"Invalid BRK-04 rent flag: {pieces[2]!r}")
    policy = Brk04Policy(
        tail_spend_cap_usd=cap, rent_extraction_allowed=(rent_str == "true")
    )
    policy.verify()
    return policy


def _latest_target_state(
    entries: Sequence[AuditEntry], target: str
) -> Tuple[str, Optional[int]]:
    for entry in reversed(entries):
        if entry.target == target:
            return entry.evict, entry.stratum
    return "none", None


def validate_anchor_ring_parity(
    *,
    ring: str,
    evict: str = "none",
    anchor_state: Optional[str] = None,
    checkpoint_digest: Optional[str] = None,
    checkpoint: Optional[BtcAnchorCheckpoint] = None,
) -> Tuple[Optional[str], Optional[str]]:
    """Return resolved (anchor_state, checkpoint_digest) or raise.

    A BTC_FINAL ring with no anchor state and no checkpoint is a claim
    of Bitcoin finality with zero Bitcoin evidence: rejected.
    """
    if ring not in VALID_RINGS:
        raise ValidationError(f"Invalid WZ-SOVEREIGN-01 ring: {ring!r}")
    if checkpoint is not None:
        expected_digest = checkpoint.checkpoint_digest()
        if checkpoint_digest is not None and checkpoint_digest != expected_digest:
            raise ValidationError("Checkpoint digest mismatch")
        checkpoint_digest = expected_digest
        if anchor_state is not None and anchor_state != checkpoint.state.value:
            raise ValidationError(
                f"AnchorState mismatch: entry has {anchor_state!r}, "
                f"checkpoint has {checkpoint.state.value!r}"
            )
        anchor_state = checkpoint.state.value
    if checkpoint_digest is not None and anchor_state is None:
        raise ValidationError("checkpoint_digest provided without anchor_state")
    if anchor_state is None:
        if ring == "BTC_FINAL":
            raise ValidationError(
                "BTC_FINAL ring without anchor_state/checkpoint: "
                "finality claimed with no Bitcoin evidence"
            )
        return None, None
    try:
        state_enum = AnchorState(anchor_state)
    except ValueError as exc:
        raise ValidationError(f"Unknown AnchorState: {anchor_state!r}") from exc
    allowed = ANCHOR_STATE_ALLOWED_RINGS[state_enum]
    if state_enum is AnchorState.BTC_FINAL and evict in (
        "c16:active", "c16:bypassed"
    ):
        # Bridge spec section 3: final anchor + c16 shim stays AMBER.
        allowed = frozenset({"AMBER"})
    if ring not in allowed:
        raise ValidationError(
            f"Ring/AnchorState disagreement: ring={ring!r} is not valid for "
            f"AnchorState.{state_enum.name} (allowed: {sorted(allowed)})"
        )
    return anchor_state, checkpoint_digest


def validate_c16_transition(
    *,
    op: str,
    target: str,
    stratum: int,
    evict: str,
    ring: str,
    prior_entries: Sequence[AuditEntry],
    tribunal_quorum_witnessed: bool = False,
    btc_final_proof: bool = False,
    quarantine_stratum: Optional[int] = None,
) -> None:
    if evict not in VALID_C16_STATES:
        raise ValidationError(f"Invalid c16 eviction state: {evict!r}")
    if ring not in VALID_RINGS:
        raise ValidationError(f"Invalid WZ-SOVEREIGN-01 ring: {ring!r}")
    prev_evict, _ = _latest_target_state(prior_entries, target)
    q_stratum = quarantine_stratum if quarantine_stratum is not None else stratum

    if evict == "c16:active":
        if q_stratum != 16:
            raise ValidationError(
                f"c16:active requires quarantine stratum=16 for {target}, "
                f"got {q_stratum}"
            )
        if ring not in ("AMBER", "RED"):
            raise ValidationError(
                f"c16:active must stay visibly flagged AMBER/RED, got {ring}"
            )
        if op == "BTC_SETTLE":
            raise ValidationError(
                f"Cannot settle BTC_FINAL while {target} is in c16:active quarantine"
            )
        return

    if evict == "c16:bypassed":
        if prev_evict != "c16:active":
            raise ValidationError(
                f"Illegal c16:bypassed transition for {target}: "
                f"prior state is {prev_evict!r}, must be 'c16:active'"
            )
        if not tribunal_quorum_witnessed:
            raise ValidationError(
                f"c16:bypassed for {target} requires tribunal quorum witness"
            )
        if ring not in ("AMBER", "RED"):
            raise ValidationError(
                f"c16:bypassed must stay visibly flagged AMBER/RED, got {ring}"
            )
        if op == "BTC_SETTLE" and not btc_final_proof:
            raise ValidationError(
                f"c16:bypassed cannot settle BTC without final proof"
            )
        return

    if prev_evict == "c16:active":
        raise ValidationError(
            f"Silent eviction mask blocked for {target}: cannot jump directly "
            f"from c16:active to 'none' without c16:bypassed + quorum"
        )
    if prev_evict == "c16:bypassed" and not (
        tribunal_quorum_witnessed or btc_final_proof
    ):
        raise ValidationError(
            f"Cannot clear c16:bypassed for {target} to 'none' without "
            f"tribunal quorum witness or BTC_FINAL proof"
        )


def _strict_entry(data: Dict[str, Any], line_no: int) -> AuditEntry:
    required = {
        "seq", "epoch", "op", "target", "stratum", "evict", "ring",
        "prev_hash", "entry_hash",
    }
    allowed = required | {
        "brk_cap", "brk_rent", "tribunal_quorum_witnessed",
        "btc_final_proof", "anchor_state", "checkpoint_digest",
        "shard", "head_hash", "btc_net", "txid", "vout", "confs",
        "prev_src", "prev_st", "next_src", "next_st", "sig",
        "sig_verified",
    }
    keys = set(data)
    if not required.issubset(keys) or not keys.issubset(allowed):
        raise AuditChainError(
            f"Audit record line {line_no}: missing/unknown keys "
            f"(missing={sorted(required - keys)}, unknown={sorted(keys - allowed)})"
        )

    def req_int(name: str) -> int:
        v = data[name]
        if not isinstance(v, int) or isinstance(v, bool):
            raise AuditChainError(f"line {line_no}: {name} must be int")
        return v

    def opt_int(name: str) -> Optional[int]:
        v = data.get(name)
        if v is None:
            return None
        if not isinstance(v, int) or isinstance(v, bool):
            raise AuditChainError(f"line {line_no}: {name} must be int or null")
        return v

    def req_str(name: str) -> str:
        v = data[name]
        if not isinstance(v, str):
            raise AuditChainError(f"line {line_no}: {name} must be str")
        return v

    def opt_str(name: str) -> Optional[str]:
        v = data.get(name)
        if v is not None and not isinstance(v, str):
            raise AuditChainError(f"line {line_no}: {name} must be str or null")
        return v

    def opt_bool(name: str) -> bool:
        v = data.get(name, False)
        if not isinstance(v, bool):
            raise AuditChainError(f"line {line_no}: {name} must be bool")
        return v

    cap = data.get("brk_cap", 0.0)
    if not isinstance(cap, (int, float)) or isinstance(cap, bool):
        raise AuditChainError(f"line {line_no}: brk_cap must be a number")
    return AuditEntry(
        seq=req_int("seq"), epoch=req_int("epoch"), op=req_str("op"),
        target=req_str("target"), stratum=req_int("stratum"),
        evict=req_str("evict"), ring=req_str("ring"),
        prev_hash=req_str("prev_hash"), entry_hash=req_str("entry_hash"),
        brk_cap=float(cap), brk_rent=opt_bool("brk_rent"),
        tribunal_quorum_witnessed=opt_bool("tribunal_quorum_witnessed"),
        btc_final_proof=opt_bool("btc_final_proof"),
        anchor_state=opt_str("anchor_state"),
        checkpoint_digest=opt_str("checkpoint_digest"),
        shard=opt_str("shard"), head_hash=opt_str("head_hash"),
        btc_net=opt_str("btc_net"), txid=opt_str("txid"),
        vout=opt_int("vout"), confs=opt_int("confs"),
        prev_src=opt_str("prev_src"), prev_st=opt_int("prev_st"),
        next_src=opt_str("next_src"), next_st=opt_int("next_st"),
        sig=opt_str("sig"), sig_verified=opt_bool("sig_verified"),
    )


class ExcalAuditLog:
    """Append-only, fsync-backed NDJSON SHA-256 hash-chain for EXCAL events."""

    GENESIS_HASH = GENESIS_HASH

    def __init__(self, path: str) -> None:
        self.path = path
        self.entries: List[AuditEntry] = []
        if os.path.exists(path):
            with open(path, "r", encoding="utf-8") as fh:
                self.entries = self._parse_and_verify(fh.read())

    def _parse_and_verify(self, text: str) -> List[AuditEntry]:
        entries: List[AuditEntry] = []
        lines = text.split("\n")
        if lines and lines[-1] == "":
            lines.pop()  # single trailing newline
        for line_no, raw in enumerate(lines, start=1):
            if not raw.strip():
                raise AuditChainError(f"Blank NDJSON line {line_no}")

            def no_dupes(pairs: List[Tuple[str, Any]]) -> Dict[str, Any]:
                obj: Dict[str, Any] = {}
                for k, v in pairs:
                    if k in obj:
                        raise AuditChainError(
                            f"Duplicate JSON key {k!r} at line {line_no}"
                        )
                    obj[k] = v
                return obj

            try:
                data = json.loads(raw, object_pairs_hook=no_dupes)
            except json.JSONDecodeError as exc:
                raise AuditChainError(
                    f"Corrupt NDJSON at line {line_no}: {exc}"
                ) from exc
            if not isinstance(data, dict):
                raise AuditChainError(f"NDJSON line {line_no} is not an object")
            entry = _strict_entry(data, line_no)
            self._verify_entry_against_chain(entry, entries)
            entries.append(entry)
        return entries

    def verify_chain(self) -> List[AuditEntry]:
        """Re-verify the in-memory chain; return entries (spec API)."""
        prior: List[AuditEntry] = []
        for entry in self.entries:
            self._verify_entry_against_chain(entry, prior)
            prior.append(entry)
        return list(self.entries)

    def verify_head(self, expected_seq: int, expected_hash: str) -> None:
        """Detect truncation/rollback against an external head commitment."""
        if expected_seq == 0:
            if self.entries or expected_hash != GENESIS_HASH:
                raise AuditChainError("Head mismatch: expected empty log")
            return
        if len(self.entries) < expected_seq:
            raise AuditChainError(
                f"Log truncated: {len(self.entries)} entries, "
                f"expected head at seq {expected_seq}"
            )
        head = self.entries[expected_seq - 1]
        if head.seq != expected_seq or head.entry_hash != expected_hash:
            raise AuditChainError(
                f"Head mismatch at seq {expected_seq}: "
                f"log={head.entry_hash} expected={expected_hash}"
            )

    @classmethod
    def _verify_entry_against_chain(
        cls,
        entry: AuditEntry,
        prior: Sequence[AuditEntry],
        checkpoint: Optional[BtcAnchorCheckpoint] = None,
    ) -> None:
        Brk04Policy(
            tail_spend_cap_usd=entry.brk_cap,
            rent_extraction_allowed=entry.brk_rent,
        ).verify()
        if entry.sig_verified:
            raise ValidationError(
                "sig_verified=True is not supported: no key scheme defined"
            )
        expected_prev = prior[-1].entry_hash if prior else cls.GENESIS_HASH
        expected_seq = prior[-1].seq + 1 if prior else 1
        if entry.prev_hash != expected_prev:
            raise AuditChainError(
                f"Audit chain break at seq={entry.seq}: prev_hash mismatch"
            )
        if entry.seq != expected_seq:
            raise AuditChainError(
                f"Audit sequence gap: got {entry.seq}, expected {expected_seq}"
            )
        if prior and entry.epoch < prior[-1].epoch:
            raise AuditChainError(
                f"Epoch regression at seq={entry.seq}: "
                f"{entry.epoch} < {prior[-1].epoch}"
            )
        if not (1 <= entry.stratum <= 16):
            raise ValidationError(f"stratum out of range: {entry.stratum}")
        if entry.compute_hash() != entry.entry_hash:
            raise AuditChainError(f"Entry hash mismatch at seq={entry.seq}")
        validate_anchor_ring_parity(
            ring=entry.ring, evict=entry.evict,
            anchor_state=entry.anchor_state,
            checkpoint_digest=entry.checkpoint_digest,
            checkpoint=checkpoint,
        )
        validate_c16_transition(
            op=entry.op, target=entry.target, stratum=entry.stratum,
            evict=entry.evict, ring=entry.ring, prior_entries=prior,
            tribunal_quorum_witnessed=entry.tribunal_quorum_witnessed,
            btc_final_proof=entry.btc_final_proof,
            quarantine_stratum=(
                entry.prev_st if entry.op == "EXCAL_SWAP" else None
            ),
        )

    def append_frame(
        self,
        frame: str,
        *,
        tribunal_quorum_witnessed: bool = False,
        checkpoint: Optional[BtcAnchorCheckpoint] = None,
    ) -> AuditEntry:
        fields = parse_wz1_frame(frame)
        brk = _parse_brk04(fields.get("brk"))
        op = fields.get("op", "")
        if not _IDENT.match(op):
            raise ValidationError(f"Invalid op: {op!r}")
        if "epoch" not in fields:
            raise ValidationError("Missing epoch field")
        epoch = _parse_uint(fields["epoch"], "epoch", lo=0, hi=2**64 - 1)
        shard = fields.get("shard")
        target = fields.get("target", shard or "unknown")
        if not _IDENT.match(target):
            raise ValidationError(f"Invalid target: {target!r}")
        if shard is not None and not _IDENT.match(shard):
            raise ValidationError(f"Invalid shard: {shard!r}")
        evict = fields.get("evict", "none")
        ring = fields.get("ring", "AMBER")

        # Stratum-swap fields (WZ-EXCAL-STRATUM-01).
        prev_src = fields.get("prev")
        next_src = fields.get("next")
        prev_st = (
            _parse_uint(fields["prev_st"], "prev_st", lo=1, hi=16)
            if "prev_st" in fields else None
        )
        next_st = (
            _parse_uint(fields["next_st"], "next_st", lo=1, hi=16)
            if "next_st" in fields else None
        )
        if op == "EXCAL_SWAP":
            if not shard or not prev_src or not next_src:
                raise ValidationError(
                    "EXCAL_SWAP requires shard, prev, and next"
                )
            if prev_st != 16:
                raise ValidationError(
                    "EXCAL_SWAP prev anchor must be demoted to stratum 16"
                )
            if next_st != 1:
                raise ValidationError(
                    "EXCAL_SWAP next anchor must be assigned stratum 1"
                )
            if prev_src == next_src:
                raise ValidationError("EXCAL_SWAP prev and next must differ")
            if ring not in ("AMBER", "RED"):
                raise ValidationError(
                    "EXCAL_SWAP ring must be AMBER (contested) or RED"
                )
            stratum = 1
        else:
            stratum = _parse_uint(
                fields.get("stratum", fields.get("relay_st", "1")),
                "stratum", lo=1, hi=16,
            )

        # Bridge fields (WZ-EXCAL-BTC-BRIDGE-01), bound into the hash.
        head_hash = fields.get("head_hash")
        if head_hash is not None and not _HEX64.match(head_hash):
            raise ValidationError("head_hash must be 64 lowercase hex chars")
        txid = fields.get("txid")
        if txid is not None and not _HEX64.match(txid):
            raise ValidationError("txid must be 64 lowercase hex chars")
        btc_net = fields.get("btc_net")
        vout = (
            _parse_uint(fields["vout"], "vout", lo=0, hi=2**32 - 1)
            if "vout" in fields else None
        )
        confs = (
            _parse_uint(fields["confs"], "confs", lo=0, hi=10**9)
            if "confs" in fields else None
        )
        sig = fields.get("sig")
        if sig is not None and not re.match(r"^[0-9a-fA-F]+$", sig):
            raise ValidationError("sig must be hex")

        parent = os.path.dirname(os.path.abspath(self.path))
        os.makedirs(parent, exist_ok=True)
        created = not os.path.exists(self.path)
        flags = os.O_RDWR | os.O_CREAT | os.O_APPEND
        if hasattr(os, "O_NOFOLLOW"):
            flags |= os.O_NOFOLLOW
        fd = os.open(self.path, flags, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            # Re-read under lock: never append onto a stale in-memory head.
            os.lseek(fd, 0, os.SEEK_SET)
            chunks = []
            while True:
                chunk = os.read(fd, 65536)
                if not chunk:
                    break
                chunks.append(chunk)
            entries = self._parse_and_verify(b"".join(chunks).decode("utf-8"))
            seq = (
                _parse_uint(fields["seq"], "seq", lo=1, hi=2**63 - 1)
                if "seq" in fields
                else (entries[-1].seq + 1 if entries else 1)
            )

            # Checkpoint binds the head being anchored: the prior entry.
            btc_final_proof = False
            if checkpoint is not None:
                prior_seq = entries[-1].seq if entries else 0
                prior_hash = entries[-1].entry_hash if entries else GENESIS_HASH
                if checkpoint.seq != prior_seq or checkpoint.head_hash != prior_hash:
                    raise ValidationError(
                        "Checkpoint does not bind prior head: "
                        f"checkpoint seq={checkpoint.seq} "
                        f"head={checkpoint.head_hash}, log prior "
                        f"seq={prior_seq} head={prior_hash}"
                    )
                if shard is not None and checkpoint.shard != shard:
                    raise ValidationError("Checkpoint shard mismatch")
                if head_hash is not None and head_hash != checkpoint.head_hash:
                    raise ValidationError("Frame head_hash != checkpoint head_hash")
                if txid is not None and txid != checkpoint.txid:
                    raise ValidationError("Frame txid != checkpoint txid")
                if vout is not None and vout != checkpoint.vout:
                    raise ValidationError("Frame vout != checkpoint vout")
                if btc_net is not None and btc_net != checkpoint.btc_net:
                    raise ValidationError("Frame btc_net != checkpoint btc_net")
                if confs is not None and confs != checkpoint.confirmations:
                    raise ValidationError("Frame confs != checkpoint confirmations")
                btc_final_proof = checkpoint.is_final()
            if op == "BTC_SETTLE" and not btc_final_proof:
                raise ValidationError(
                    "BTC_SETTLE requires a final, head-bound checkpoint; "
                    "caller-asserted confs/proof flags are not finality"
                )
            if op == "BTC_ANCHOR" and checkpoint is None:
                raise ValidationError("BTC_ANCHOR requires a checkpoint object")

            anchor_state, checkpoint_digest = validate_anchor_ring_parity(
                ring=ring, evict=evict,
                anchor_state=fields.get("anchor_state"),
                checkpoint_digest=fields.get("checkpoint_digest"),
                checkpoint=checkpoint,
            )
            draft = AuditEntry(
                seq=seq, epoch=epoch, op=op, target=target,
                stratum=stratum, evict=evict, ring=ring,
                prev_hash=entries[-1].entry_hash if entries else GENESIS_HASH,
                entry_hash="", brk_cap=brk.tail_spend_cap_usd,
                brk_rent=brk.rent_extraction_allowed,
                tribunal_quorum_witnessed=tribunal_quorum_witnessed,
                btc_final_proof=btc_final_proof,
                anchor_state=anchor_state,
                checkpoint_digest=checkpoint_digest,
                shard=shard, head_hash=head_hash, btc_net=btc_net,
                txid=txid, vout=vout, confs=confs,
                prev_src=prev_src, prev_st=prev_st,
                next_src=next_src, next_st=next_st, sig=sig,
                sig_verified=False,
            )
            entry = AuditEntry(
                **{**draft.__dict__, "entry_hash": draft.compute_hash()}
            )
            self._verify_entry_against_chain(entry, entries, checkpoint=checkpoint)
            line = (json.dumps(entry.to_record(), sort_keys=True) + "\n").encode()
            view = memoryview(line)
            written = 0
            while written < len(line):
                written += os.write(fd, view[written:])
            os.fsync(fd)
            if created:
                dir_fd = os.open(parent, os.O_RDONLY)
                try:
                    os.fsync(dir_fd)
                finally:
                    os.close(dir_fd)
            entries.append(entry)
            self.entries = entries
            return entry
        finally:
            os.close(fd)


def _expect_fail(fn: Any, label: str) -> None:
    try:
        fn()
    except ValidationError:
        return
    raise AssertionError(f"Expected ValidationError for: {label}")


def _run_self_tests() -> None:
    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
        log = ExcalAuditLog(os.path.join(tmp, "excal_audit.ndjson"))
        first = log.append_frame(
            "WZ1|op=ESCROW_HOLD|shard=port-grain-q2|seq=1|epoch=4184"
            "|target=port-grain-q2|stratum=1|evict=none|ring=AMBER"
            "|brk=BRK-04:0.0:false"
        )
        cp_final = BtcAnchorCheckpoint(
            shard="port-grain-q2", seq=1, epoch=4184,
            head_hash=first.entry_hash, btc_net="regtest",
            txid="a" * 64, vout=0, confirmations=6,
            order_id="Order-4182-SH",
        )
        # AMBER ring + final checkpoint + evict=none: rejected (must be GREEN).
        _expect_fail(
            lambda: log.append_frame(
                "WZ1|op=BTC_SETTLE|shard=port-grain-q2|epoch=4184"
                "|ring=AMBER|brk=BRK-04:0.0:false",
                checkpoint=cp_final,
            ),
            "AMBER ring with BTC_FINAL checkpoint, evict=none",
        )
        # BTC_FINAL ring with no checkpoint: rejected.
        _expect_fail(
            lambda: log.append_frame(
                "WZ1|op=BTC_SETTLE|shard=port-grain-q2|epoch=4184"
                "|ring=BTC_FINAL|brk=BRK-04:0.0:false"
            ),
            "BTC_FINAL ring without checkpoint",
        )
        # Checkpoint bound to the wrong head: rejected.
        bad_cp = BtcAnchorCheckpoint(
            shard="port-grain-q2", seq=1, epoch=4184,
            head_hash="c" * 64, txid="a" * 64, confirmations=6,
        )
        _expect_fail(
            lambda: log.append_frame(
                "WZ1|op=BTC_SETTLE|shard=port-grain-q2|epoch=4184"
                "|ring=GREEN|brk=BRK-04:0.0:false",
                checkpoint=bad_cp,
            ),
            "checkpoint head mismatch",
        )
        entry = log.append_frame(
            "WZ1|op=BTC_SETTLE|shard=port-grain-q2|epoch=4184"
            "|ring=GREEN|brk=BRK-04:0.0:false",
            checkpoint=cp_final,
        )
        assert entry.checkpoint_digest == cp_final.checkpoint_digest()
        assert entry.anchor_state == "BTC_FINAL"
        reloaded = ExcalAuditLog(log.path)
        assert len(reloaded.entries) == 2
        reloaded.verify_head(2, entry.entry_hash)
        print("wz_excal_validator.py checkpoint & ring parity tests passed.")


if __name__ == "__main__":
    _run_self_tests()
