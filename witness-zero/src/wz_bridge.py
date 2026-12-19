#!/usr/bin/env python3
"""WZ-EXCAL-BTC-BRIDGE-01 checkpoint + Merkle inclusion verifier.

Fail-closed rules:
- The checkpoint must bind the exact audit entry at ``seq`` (1-based;
  seq 0 is genesis). Off-by-one indexing is a bug, not a convention.
- FINAL requires all of: required confirmations, a Merkle inclusion
  proof, and the Merkle leaf equal to the checkpoint txid. Caller-
  asserted confirmation counts alone return AMBER_HOLD.
- If the raw transaction is supplied, its txid must recompute and the
  commitment digest bytes must appear in it (OP_RETURN-style payload
  search; this is a binding check, not a full script parse). Without
  the raw tx, inclusion proves the txid is in a block, not that the
  tx carries this commitment -- that limit is stated, not hidden.
"""
from __future__ import annotations

import hashlib
import hmac
import re
from typing import Optional, Sequence

from wz_anchor_guard import BtcAnchorCheckpoint, GENESIS_HASH
from wz_excal_validator import AuditChainError, ExcalAuditLog, ValidationError

_HEX64 = re.compile(r"^[0-9a-f]{64}$")


def _check_hex64(name: str, value: str) -> None:
    if not isinstance(value, str) or not _HEX64.match(value):
        raise ValidationError(f"{name} must be 64 lowercase hex chars")


def merkle_root_from_branch(
    leaf_hash_hex: str, branch_hex: Sequence[str], index: int
) -> str:
    """Bitcoin-style internal-byte-order Merkle root from a proof branch."""
    _check_hex64("leaf_hash_hex", leaf_hash_hex)
    if not isinstance(index, int) or isinstance(index, bool) or index < 0:
        raise ValidationError(f"Invalid Merkle index: {index!r}")
    if len(branch_hex) > 32:
        raise ValidationError("Merkle branch too deep (>32)")
    if index >= (1 << len(branch_hex)):
        raise ValidationError("Merkle index out of range for branch depth")
    cur = bytes.fromhex(leaf_hash_hex)[::-1]
    idx = index
    for sibling_hex in branch_hex:
        _check_hex64("branch sibling", sibling_hex)
        sib = bytes.fromhex(sibling_hex)[::-1]
        pair = (sib + cur) if (idx & 1) else (cur + sib)
        cur = hashlib.sha256(hashlib.sha256(pair).digest()).digest()
        idx >>= 1
    return cur[::-1].hex()


def verify_bridge_checkpoint(
    log: ExcalAuditLog,
    checkpoint: BtcAnchorCheckpoint,
    *,
    tx_merkle_leaf_hex: Optional[str] = None,
    merkle_branch_hex: Optional[Sequence[str]] = None,
    tx_index: Optional[int] = None,
    block_merkle_root_hex: Optional[str] = None,
    raw_tx_hex: Optional[str] = None,
) -> str:
    """Return 'FINAL' or 'AMBER_HOLD'; raise on mismatch or reorg risk."""
    entries = log.verify_chain()
    if checkpoint.reorg:
        raise AuditChainError("Checkpoint flagged REORG_OR_MISMATCH: freeze")
    if checkpoint.seq == 0:
        if checkpoint.head_hash != GENESIS_HASH:
            raise AuditChainError("Genesis checkpoint head mismatch")
    else:
        if checkpoint.seq > len(entries):
            raise AuditChainError(
                f"Checkpoint seq {checkpoint.seq} out of log range "
                f"({len(entries)} entries)"
            )
        entry = entries[checkpoint.seq - 1]  # seq is 1-based
        if entry.seq != checkpoint.seq or not hmac.compare_digest(
            entry.entry_hash, checkpoint.head_hash
        ):
            raise AuditChainError(
                f"Head hash mismatch at seq {checkpoint.seq}: "
                f"log={entry.entry_hash} cp={checkpoint.head_hash}"
            )
        if checkpoint.epoch < entry.epoch:
            raise AuditChainError("Checkpoint epoch regresses below entry epoch")

    if raw_tx_hex is not None:
        try:
            raw = bytes.fromhex(raw_tx_hex)
        except ValueError as exc:
            raise ValidationError(f"raw_tx_hex is not hex: {exc}") from exc
        computed_txid = hashlib.sha256(
            hashlib.sha256(raw).digest()
        ).digest()[::-1].hex()
        if not checkpoint.txid or not hmac.compare_digest(
            computed_txid, checkpoint.txid
        ):
            raise AuditChainError(
                f"Raw tx txid mismatch: computed={computed_txid} "
                f"checkpoint={checkpoint.txid}"
            )
        if bytes.fromhex(checkpoint.commitment_digest()) not in raw:
            raise AuditChainError(
                "Commitment digest not found in raw transaction payload"
            )

    proof_supplied = any(
        v is not None
        for v in (tx_merkle_leaf_hex, merkle_branch_hex, block_merkle_root_hex)
    )
    if proof_supplied:
        if not (
            tx_merkle_leaf_hex
            and merkle_branch_hex is not None
            and tx_index is not None
            and block_merkle_root_hex
        ):
            raise ValidationError("Incomplete Merkle inclusion proof parameters")
        _check_hex64("block_merkle_root_hex", block_merkle_root_hex)
        if not checkpoint.txid or not hmac.compare_digest(
            tx_merkle_leaf_hex, checkpoint.txid
        ):
            raise AuditChainError(
                "Merkle leaf is not the checkpoint txid: inclusion of "
                "some other transaction proves nothing here"
            )
        computed_root = merkle_root_from_branch(
            tx_merkle_leaf_hex, merkle_branch_hex, tx_index
        )
        if not hmac.compare_digest(computed_root, block_merkle_root_hex):
            raise AuditChainError("Bitcoin Merkle root proof mismatch")
        if checkpoint.is_final():
            return "FINAL"
        return "AMBER_HOLD"

    # No inclusion proof: confirmation counts are caller-asserted.
    return "AMBER_HOLD"
