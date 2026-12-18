import hashlib
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import genesis_fork
import txpq
import txscript
from excalibur_wallet.locks import lock_status, parse_lock_hex
from excalibur_wallet.wallet import Wallet
from trifold_lockbox import TrifoldKey


class PQH2LockTests(unittest.TestCase):
    def test_pqh2_lock_commits_to_full_sha256_root(self):
        root = bytes.fromhex("12" * 32)

        lock = txscript.lock_pqh2_for_root(root)

        self.assertEqual(lock, b"\x07" + hashlib.sha256(root).digest())
        self.assertEqual(len(lock), 33)
        self.assertEqual(txscript.lock_type(lock), "pqh2")
        self.assertNotEqual(lock, txscript.lock_pqh_for_root(root))
        self.assertEqual(parse_lock_hex(lock.hex()), lock)

    def test_pqh2_is_staged_and_wallet_tracks_both_formats(self):
        self.assertEqual(genesis_fork.NETWORKS["fork"]["pqh2_activation"],
                         100_000)
        status = {entry["type"]: entry for entry in lock_status(99_999)}
        self.assertFalse(status["pqh2"]["active"])

        wallet = Wallet.__new__(Wallet)
        wallet._data = {"kind": "mnemonic", "next_receive": 0,
                        "next_change": 0}
        wallet.trifold_key = lambda: SimpleNamespace(
            root=bytes.fromhex("78" * 32))

        watched = wallet.watched_locks()

        self.assertIn(wallet.pqh_lock(), watched)
        self.assertIn(wallet.pqh2_lock(), watched)

    def test_pqh2_spend_is_rejected_before_activation(self):
        with tempfile.TemporaryDirectory() as state_dir:
            key = TrifoldKey(bytes.fromhex("23" * 32), height=1,
                             state_dir=state_dir)
            lock = txscript.lock_pqh2_for_root(key.root)
            raw, utxo = self._signed_spend(key, lock)

            with patch.object(txscript, "pqh2_activation", return_value=100), \
                    patch.object(txscript, "qlock_activation", return_value=0):
                ok, reason, _fee = txscript.validate_tx(
                    raw, utxo, 99, spent_pairs=set())

        self.assertFalse(ok)
        self.assertIn("non-standard scriptPubKey", reason)

    def test_pqh2_spend_is_accepted_at_activation(self):
        with tempfile.TemporaryDirectory() as state_dir:
            key = TrifoldKey(bytes.fromhex("34" * 32), height=1,
                             state_dir=state_dir)
            lock = txscript.lock_pqh2_for_root(key.root)
            raw, utxo = self._signed_spend(key, lock)

            with patch.object(txscript, "pqh2_activation", return_value=100), \
                    patch.object(txscript, "qlock_activation", return_value=0):
                ok, reason, fee = txscript.validate_tx(
                    raw, utxo, 100, spent_pairs=set())

        self.assertTrue(ok, reason)
        self.assertEqual(fee, 10_000)

    def test_pqh2_output_is_rejected_before_activation(self):
        prev = bytes.fromhex("56" * 32)
        lock = txscript.lock_pqh2_for_root(bytes.fromhex("67" * 32))
        tx = {
            "version": 1,
            "vin": [{"prev": prev, "idx": 0, "script": b"",
                     "seq": 0xFFFFFFFF}],
            "vout": [{"value": 90_000, "script": lock}],
            "locktime": 0,
        }

        with patch.object(txscript, "pqh2_activation", return_value=100), \
                patch.object(txscript, "qlock_activation", return_value=0):
            ok, reason, _fee = txscript.validate_tx(
                txscript.ser_tx(tx),
                {(prev, 0): [(100_000, txscript.lock_open(), False, 0)]},
                99, spent_pairs=set())

        self.assertFalse(ok)
        self.assertIn("non-standard scriptPubKey", reason)

    def test_pqh2_output_is_accepted_at_activation(self):
        prev = bytes.fromhex("89" * 32)
        lock = txscript.lock_pqh2_for_root(bytes.fromhex("9a" * 32))
        tx = {
            "version": 1,
            "vin": [{"prev": prev, "idx": 0, "script": b"",
                     "seq": 0xFFFFFFFF}],
            "vout": [{"value": 90_000, "script": lock}],
            "locktime": 0,
        }

        with patch.object(txscript, "pqh2_activation", return_value=100), \
                patch.object(txscript, "qlock_activation", return_value=0):
            ok, reason, fee = txscript.validate_tx(
                txscript.ser_tx(tx),
                {(prev, 0): [(100_000, txscript.lock_open(), False, 0)]},
                100, spent_pairs=set())

        self.assertTrue(ok, reason)
        self.assertEqual(fee, 10_000)

    @staticmethod
    def _signed_spend(key, lock):
        prev = bytes.fromhex("45" * 32)
        tx = {
            "version": 1,
            "vin": [{"prev": prev, "idx": 0, "script": b"",
                     "seq": 0xFFFFFFFF}],
            "vout": [{"value": 90_000,
                      "script": txscript.lock_pkh(bytes(20))}],
            "locktime": 0,
        }
        sighash = txscript.sighash_all(tx, 0, lock)
        tx["vin"][0]["script"] = txpq.encode_witness(
            key.root, key.sign(sighash), key.height)
        return txscript.ser_tx(tx), {
            (prev, 0): [(100_000, lock, False, 0)],
        }


if __name__ == "__main__":
    unittest.main()