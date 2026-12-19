#!/usr/bin/env python3
"""Unit tests for the Witness-Zero validator, bridge, and stratum swap."""
import hashlib
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from wz_anchor_guard import AnchorState, BtcAnchorCheckpoint  # noqa: E402
from wz_bridge import merkle_root_from_branch, verify_bridge_checkpoint  # noqa: E402
from wz_excal_validator import (  # noqa: E402
    AuditChainError,
    ExcalAuditLog,
    ValidationError,
    parse_wz1_frame,
)

BRK = "brk=BRK-04:0.0:false"


def frame(op, epoch=4184, ring="AMBER", evict="none", shard="port-grain-q2",
          extra=""):
    return (f"WZ1|op={op}|shard={shard}|epoch={epoch}|target={shard}"
            f"|stratum=1|evict={evict}|ring={ring}|{BRK}{extra}")


class LogCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "audit.ndjson")
        self.log = ExcalAuditLog(self.path)

    def tearDown(self):
        self.tmp.cleanup()


class TestFrames(LogCase):
    def test_duplicate_key_rejected(self):
        with self.assertRaises(ValidationError):
            parse_wz1_frame("WZ1|op=A|op=B")

    def test_unknown_key_rejected(self):
        with self.assertRaises(ValidationError):
            parse_wz1_frame("WZ1|op=A|surprise=1")

    def test_brk04_enforced(self):
        with self.assertRaises(ValidationError):
            self.log.append_frame(frame("HOLD").replace("0.0:false", "1.0:false"))
        with self.assertRaises(ValidationError):
            self.log.append_frame(frame("HOLD").replace("0.0:false", "0.0:true"))

    def test_missing_epoch_is_validation_error(self):
        with self.assertRaises(ValidationError):
            self.log.append_frame(f"WZ1|op=HOLD|{BRK}")


class TestC16(LogCase):
    def test_active_bypass_clear_flow(self):
        self.log.append_frame(
            frame("QUARANTINE", evict="c16:active").replace(
                "stratum=1", "stratum=16"))
        with self.assertRaises(ValidationError):  # silent clear
            self.log.append_frame(frame("HOLD", epoch=4185))
        with self.assertRaises(ValidationError):  # bypass without quorum
            self.log.append_frame(frame("BYPASS", epoch=4185,
                                        evict="c16:bypassed"))
        self.log.append_frame(frame("BYPASS", epoch=4185,
                                    evict="c16:bypassed"),
                              tribunal_quorum_witnessed=True)
        with self.assertRaises(ValidationError):  # clear without quorum/proof
            self.log.append_frame(frame("HOLD", epoch=4186))
        self.log.append_frame(frame("HOLD", epoch=4186),
                              tribunal_quorum_witnessed=True)

    def test_active_green_rejected(self):
        with self.assertRaises(ValidationError):
            self.log.append_frame(
                frame("QUARANTINE", evict="c16:active", ring="GREEN")
                .replace("stratum=1", "stratum=16"))


class TestStratumSwap(LogCase):
    def swap(self, prev_st=16, next_st=1, ring="AMBER", evict="c16:bypassed"):
        return (f"WZ1|op=EXCAL_SWAP|shard=escrow-transit-09|epoch=4184"
                f"|prev=pinners.root.9f86d081|prev_st={prev_st}"
                f"|next=unmapped.quartz.q0|next_st={next_st}"
                f"|evict={evict}|{BRK}|ring={ring}|sig={'ab' * 32}")

    def test_swap_requires_prior_active_for_bypass(self):
        with self.assertRaises(ValidationError):
            self.log.append_frame(self.swap(),
                                  tribunal_quorum_witnessed=True)

    def test_swap_flow(self):
        self.log.append_frame(
            frame("QUARANTINE", shard="escrow-transit-09",
                  evict="c16:active").replace("stratum=1", "stratum=16"))
        entry = self.log.append_frame(self.swap(),
                                      tribunal_quorum_witnessed=True)
        self.assertEqual(entry.prev_st, 16)
        self.assertEqual(entry.next_st, 1)
        self.assertFalse(entry.sig_verified)  # stored, never verified
        reloaded = ExcalAuditLog(self.path)
        self.assertEqual(len(reloaded.entries), 2)

    def test_swap_bad_strata_rejected(self):
        self.log.append_frame(
            frame("QUARANTINE", shard="escrow-transit-09",
                  evict="c16:active").replace("stratum=1", "stratum=16"))
        with self.assertRaises(ValidationError):
            self.log.append_frame(self.swap(prev_st=15),
                                  tribunal_quorum_witnessed=True)
        with self.assertRaises(ValidationError):
            self.log.append_frame(self.swap(next_st=2),
                                  tribunal_quorum_witnessed=True)
        with self.assertRaises(ValidationError):
            self.log.append_frame(self.swap(ring="GREEN"),
                                  tribunal_quorum_witnessed=True)


class TestBridge(LogCase):
    def setUp(self):
        super().setUp()
        self.first = self.log.append_frame(frame("ESCROW_HOLD"))
        self.cp = BtcAnchorCheckpoint(
            shard="port-grain-q2", seq=1, epoch=4184,
            head_hash=self.first.entry_hash, btc_net="regtest",
            txid="a" * 64, vout=0, confirmations=6,
            order_id="Order-4182-SH")

    def test_btc_final_ring_without_checkpoint_rejected(self):
        with self.assertRaises(ValidationError):
            self.log.append_frame(frame("BTC_SETTLE", ring="BTC_FINAL"))

    def test_settle_with_bound_final_checkpoint(self):
        entry = self.log.append_frame(frame("BTC_SETTLE", ring="GREEN"),
                                      checkpoint=self.cp)
        self.assertEqual(entry.anchor_state, "BTC_FINAL")

    def test_checkpoint_wrong_head_rejected(self):
        bad = BtcAnchorCheckpoint(
            shard="port-grain-q2", seq=1, epoch=4184,
            head_hash="c" * 64, txid="a" * 64, confirmations=6)
        with self.assertRaises(ValidationError):
            self.log.append_frame(frame("BTC_SETTLE", ring="GREEN"),
                                  checkpoint=bad)

    def test_verify_final_needs_merkle_proof(self):
        self.assertEqual(
            verify_bridge_checkpoint(self.log, self.cp), "AMBER_HOLD")
        root = merkle_root_from_branch(self.cp.txid, [], 0)
        self.assertEqual(
            verify_bridge_checkpoint(
                self.log, self.cp, tx_merkle_leaf_hex=self.cp.txid,
                merkle_branch_hex=[], tx_index=0,
                block_merkle_root_hex=root),
            "FINAL")

    def test_verify_wrong_leaf_rejected(self):
        root = merkle_root_from_branch("b" * 64, [], 0)
        with self.assertRaises(AuditChainError):
            verify_bridge_checkpoint(
                self.log, self.cp, tx_merkle_leaf_hex="b" * 64,
                merkle_branch_hex=[], tx_index=0,
                block_merkle_root_hex=root)

    def test_verify_seq_is_one_based(self):
        # Checkpoint on the only entry (seq 1) must verify, not overflow.
        root = merkle_root_from_branch(self.cp.txid, [], 0)
        self.assertEqual(
            verify_bridge_checkpoint(
                self.log, self.cp, tx_merkle_leaf_hex=self.cp.txid,
                merkle_branch_hex=[], tx_index=0,
                block_merkle_root_hex=root),
            "FINAL")

    def test_raw_tx_commitment_binding(self):
        digest = bytes.fromhex(self.cp.commitment_digest())
        raw = b"\x01\x00\x00\x00" + digest + b"\x00\x00\x00\x00"
        txid = hashlib.sha256(hashlib.sha256(raw).digest()).digest()[::-1].hex()
        cp = BtcAnchorCheckpoint(
            shard="port-grain-q2", seq=1, epoch=4184,
            head_hash=self.first.entry_hash, txid=txid, confirmations=6)
        # Digest in cp differs (txid is in the digest): rebuild raw with
        # the digest of a checkpoint whose txid we then recompute is
        # circular, so instead assert the mismatch path fails closed.
        with self.assertRaises(AuditChainError):
            verify_bridge_checkpoint(self.log, cp, raw_tx_hex=raw.hex())

    def test_required_confirmations_floor(self):
        with self.assertRaises(ValueError):
            BtcAnchorCheckpoint(
                shard="s", seq=0, epoch=0, head_hash="0" * 64,
                required_confirmations=0)

    def test_state_derivation(self):
        pending = BtcAnchorCheckpoint(
            shard="s", seq=0, epoch=0, head_hash="0" * 64)
        self.assertIs(pending.state, AnchorState.PENDING_ANCHOR)
        seen = BtcAnchorCheckpoint(
            shard="s", seq=0, epoch=0, head_hash="0" * 64,
            txid="a" * 64, confirmations=1)
        self.assertIs(seen.state, AnchorState.MEMPOOL_SEEN)


class TestLogIntegrity(LogCase):
    def test_tamper_detected_on_reload(self):
        self.log.append_frame(frame("HOLD"))
        with open(self.path) as fh:
            record = json.loads(fh.readline())
        record["ring"] = "GREEN"
        with open(self.path, "w") as fh:
            fh.write(json.dumps(record, sort_keys=True) + "\n")
        with self.assertRaises(AuditChainError):
            ExcalAuditLog(self.path)

    def test_truncation_detected_by_verify_head(self):
        e1 = self.log.append_frame(frame("HOLD"))
        e2 = self.log.append_frame(frame("HOLD", epoch=4185))
        with open(self.path) as fh:
            first_line = fh.readline()
        with open(self.path, "w") as fh:
            fh.write(first_line)
        reloaded = ExcalAuditLog(self.path)  # prefix verifies clean...
        with self.assertRaises(AuditChainError):  # ...head check catches it
            reloaded.verify_head(2, e2.entry_hash)
        reloaded.verify_head(1, e1.entry_hash)

    def test_strict_types_on_load(self):
        self.log.append_frame(frame("HOLD"))
        with open(self.path) as fh:
            record = json.loads(fh.readline())
        record["seq"] = "1"
        with open(self.path, "w") as fh:
            fh.write(json.dumps(record, sort_keys=True) + "\n")
        with self.assertRaises(AuditChainError):
            ExcalAuditLog(self.path)


if __name__ == "__main__":
    unittest.main()
