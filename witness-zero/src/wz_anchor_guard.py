#!/usr/bin/env python3
"""Unified Witness-Zero BTC anchor checkpoint types.

One checkpoint API for the validator, the bridge verifier, and the spec:
a checkpoint binds the audit-log head *being anchored* -- the entry at
``seq`` whose ``entry_hash`` is ``head_hash`` -- to a Bitcoin transaction
outpoint.  ``seq == 0`` with the genesis hash anchors an empty log.

State is derived, never asserted: confirmations at or above the required
depth are BTC_FINAL, a seen-but-unconfirmed tx is MEMPOOL_SEEN, a queued
checkpoint with no txid is PENDING_ANCHOR, and an explicit reorg flag is
RED.  Caller-asserted confirmation counts are still caller-asserted; the
bridge verifier only returns FINAL with a Merkle inclusion proof tying
the checkpoint txid into a block.
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from enum import Enum
from typing import Optional

GENESIS_HASH = "0" * 64
_HEX64 = re.compile(r"^[0-9a-f]{64}$")
_SHARD = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
BTC_NETWORKS = frozenset({"mainnet", "signet", "regtest", "testnet"})


class AnchorState(str, Enum):
    PENDING_ANCHOR = "PENDING_ANCHOR"
    MEMPOOL_SEEN = "MEMPOOL_SEEN"
    BTC_FINAL = "BTC_FINAL"
    RED = "RED"


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


@dataclass(frozen=True)
class BtcAnchorCheckpoint:
    shard: str
    seq: int
    epoch: int
    head_hash: str
    btc_net: str = "regtest"
    txid: str = ""
    vout: int = 0
    confirmations: int = 0
    required_confirmations: int = 6
    order_id: Optional[str] = None
    reorg: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.shard, str) or not _SHARD.match(self.shard):
            raise ValueError(f"Invalid shard id: {self.shard!r}")
        if not _is_int(self.seq) or self.seq < 0:
            raise ValueError(f"Invalid checkpoint seq: {self.seq!r}")
        if not _is_int(self.epoch) or not (0 <= self.epoch < 2**64):
            raise ValueError(f"Invalid checkpoint epoch: {self.epoch!r}")
        if not isinstance(self.head_hash, str) or not _HEX64.match(self.head_hash):
            raise ValueError("head_hash must be 64 lowercase hex chars")
        if self.seq == 0 and self.head_hash != GENESIS_HASH:
            raise ValueError("seq 0 checkpoint must bind the genesis hash")
        if self.btc_net not in BTC_NETWORKS:
            raise ValueError(f"Invalid btc_net: {self.btc_net!r}")
        if self.txid and not _HEX64.match(self.txid):
            raise ValueError("txid must be empty or 64 lowercase hex chars")
        if not _is_int(self.vout) or self.vout < 0:
            raise ValueError(f"Invalid vout: {self.vout!r}")
        if not _is_int(self.confirmations) or self.confirmations < 0:
            raise ValueError(f"Invalid confirmations: {self.confirmations!r}")
        if not _is_int(self.required_confirmations) or self.required_confirmations < 1:
            raise ValueError("required_confirmations must be >= 1")
        if self.confirmations > 0 and not self.txid:
            raise ValueError("confirmations > 0 requires a txid")
        if self.order_id is not None and (
            not isinstance(self.order_id, str)
            or not self.order_id
            or "|" in self.order_id
            or any(c.isspace() for c in self.order_id)
        ):
            raise ValueError(f"Invalid order_id: {self.order_id!r}")
        if not isinstance(self.reorg, bool):
            raise ValueError("reorg must be a bool")

    @property
    def state(self) -> AnchorState:
        if self.reorg:
            return AnchorState.RED
        if self.txid and self.confirmations >= self.required_confirmations:
            return AnchorState.BTC_FINAL
        if self.txid:
            return AnchorState.MEMPOOL_SEEN
        return AnchorState.PENDING_ANCHOR

    def is_final(self) -> bool:
        return self.state is AnchorState.BTC_FINAL

    def commitment_digest(self) -> str:
        """Domain-separated SHA-256 digest committed inside the BTC witness."""
        msg = (
            "WZ-EXCAL-BTC-v1"
            f"|{self.shard}|{self.seq}|{self.epoch}|{self.head_hash}"
            f"|{self.btc_net}|{self.txid}|{self.vout}|{self.order_id or ''}"
        ).encode("ascii")
        return hashlib.sha256(msg).hexdigest()

    # Back-compat alias: one digest, two historical names.
    def checkpoint_digest(self) -> str:
        return self.commitment_digest()
