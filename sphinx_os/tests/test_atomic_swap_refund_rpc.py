import threading
import unittest
from types import SimpleNamespace

import txscript
from fork_node import ChainStore


class FakeSwapProtocol:
    def __init__(self, swap):
        self._swaps = {swap.swap_id: swap}
        self.refund_calls = []

    def refund_excal(self, swap_id, refund_txid):
        self.refund_calls.append((swap_id, refund_txid))
        return SimpleNamespace(swap_id=swap_id)

    @staticmethod
    def get_swap_summary(swap_id):
        return {"swap_id": swap_id, "status": "refund_excal"}


def serialize_tx(inputs, outputs):
    return txscript.ser_tx({
        "version": 1,
        "vin": inputs,
        "vout": outputs,
        "locktime": 0,
    })


class TestAtomicSwapRefundRPC(unittest.TestCase):
    def setUp(self):
        self.secret_hash = b"\x51" * 32
        self.claim_pubkey = b"\x02" + b"\x52" * 32
        self.refund_pubkey = b"\x03" + b"\x53" * 32
        self.descriptor = txscript.htlc_descriptor(
            self.secret_hash, self.claim_pubkey, self.refund_pubkey, 5
        )
        self.funding_raw = serialize_tx(
            [{
                "prev": b"\x00" * 32, "idx": 0, "script": b"",
                "seq": 0xFFFFFFFF,
            }],
            [{
                "value": 1000,
                "script": txscript.lock_htlc_for_descriptor(self.descriptor),
            }],
        )
        self.funding_txid = txscript.txid_display(self.funding_raw)
        self.refund_raw = serialize_tx(
            [{
                "prev": bytes.fromhex(self.funding_txid)[::-1],
                "idx": 0,
                "script": (
                    bytes([txscript.HTLC_REFUND])
                    + self.refund_pubkey
                    + b"\x00" * 64
                    + bytes([txscript.SIGHASH_ALL])
                    + self.descriptor
                ),
                "seq": 0xFFFFFFFF,
            }],
            [{"value": 900, "script": b"\xff"}],
        )
        self.refund_txid = txscript.txid_display(self.refund_raw)
        swap = SimpleNamespace(
            swap_id="swap-1",
            secret_hash=self.secret_hash,
            excal_htlc=SimpleNamespace(
                funding_txid=self.funding_txid,
                funding_vout=0,
                funding_amount=1000,
            ),
        )
        protocol = FakeSwapProtocol(swap)
        self.store = ChainStore.__new__(ChainStore)
        self.store.lock = threading.Lock()
        self.store.utxo_complete = True
        self.store.utxo_error = ""
        self.store.by_height = {
            1: {"txs": [self.funding_raw.hex()]},
            10: {"txs": [self.refund_raw.hex()]},
        }
        self.store.btc_bridge = SimpleNamespace(protocol=protocol)
        self.protocol = protocol

    def test_confirmed_refund_spending_recorded_htlc_is_accepted(self):
        result = self.store.refund_atomic_swap(
            "swap-1", "excal", self.refund_txid
        )

        self.assertEqual(result["status"], "refund_excal")
        self.assertEqual(
            self.protocol.refund_calls,
            [("swap-1", self.refund_txid)],
        )

    def test_arbitrary_unconfirmed_transaction_id_is_rejected(self):
        with self.assertRaisesRegex(RuntimeError, "not confirmed"):
            self.store.refund_atomic_swap("swap-1", "excal", "ab" * 32)

        self.assertEqual(self.protocol.refund_calls, [])

    def test_confirmed_transaction_not_spending_swap_htlc_is_rejected(self):
        unrelated_raw = serialize_tx(
            [{
                "prev": b"\x61" * 32, "idx": 0, "script": b"",
                "seq": 0xFFFFFFFF,
            }],
            [{"value": 900, "script": b"\xff"}],
        )
        self.store.by_height[10]["txs"] = [unrelated_raw.hex()]
        unrelated_txid = txscript.txid_display(unrelated_raw)

        with self.assertRaisesRegex(ValueError, "does not spend"):
            self.store.refund_atomic_swap("swap-1", "excal", unrelated_txid)

        self.assertEqual(self.protocol.refund_calls, [])

    def test_confirmed_claim_transaction_cannot_be_recorded_as_refund(self):
        claim_raw = txscript.parse_tx(self.refund_raw)
        claim_raw["vin"][0]["script"] = (
            bytes([txscript.HTLC_CLAIM])
            + self.claim_pubkey
            + b"\x00" * 64
            + bytes([txscript.SIGHASH_ALL])
            + b"\x54" * 32
            + self.descriptor
        )
        claim_raw = txscript.ser_tx(claim_raw)
        self.store.by_height[10]["txs"] = [claim_raw.hex()]
        claim_txid = txscript.txid_display(claim_raw)

        with self.assertRaisesRegex(ValueError, "refund path"):
            self.store.refund_atomic_swap("swap-1", "excal", claim_txid)

        self.assertEqual(self.protocol.refund_calls, [])

    def test_confirmed_refund_before_htlc_timeout_is_rejected(self):
        self.store.by_height = {
            1: {"txs": [self.funding_raw.hex()]},
            4: {"txs": [self.refund_raw.hex()]},
        }

        with self.assertRaisesRegex(ValueError, "timeout"):
            self.store.refund_atomic_swap(
                "swap-1", "excal", self.refund_txid
            )

        self.assertEqual(self.protocol.refund_calls, [])


if __name__ == "__main__":
    unittest.main()
