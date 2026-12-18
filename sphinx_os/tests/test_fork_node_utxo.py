import json

import os

import tempfile

import threading

import unittest

from unittest.mock import patch



import genesis_fork as gf

from fork_node import ChainStore

import txscript





def genesis_record():

    gf.use_network("fork")

    header = gf.genesis_for("fork")

    block_hash = gf.sha256d(gf.ser_header(

        header["version"], header["prev"], header["merkle"], header["time"],

        header["bits"], header["nonce"]))

    return {

        "height": 0,

        "version": header["version"],

        "prev": header["prev"].hex(),

        "merkle": header["merkle"].hex(),

        "time": header["time"],

        "bits": header["bits"],

        "nonce": header["nonce"],

        "hash": block_hash.hex(),

        "txs": [],

    }





class TestForkNodeUtxoReplay(unittest.TestCase):

    def setUp(self):

        previous = next(name for name, params in gf.NETWORKS.items()

                        if params is gf.network())

        self.addCleanup(gf.use_network, previous)



    def _store(self, directory, record):

        path = os.path.join(directory, "chain.jsonl")

        with open(path, "w", encoding="utf-8") as f:

            f.write(json.dumps(record) + "\n")

        return ChainStore(path)



    def test_block_bytes_normalizes_auxpow_hex_fields(self):

        record = genesis_record()

        record["auxpow"] = {

            "parent_header": "01" * 80,

            "parent_coinbase": "02aabb",

            "coinbase_branch": ["03" * 32],

            "coinbase_index": 0,

        }



        block = ChainStore._block_bytes(record)



        self.assertEqual(block["auxpow"]["parent_header"], bytes.fromhex("01" * 80))

        self.assertEqual(block["auxpow"]["parent_coinbase"], bytes.fromhex("02aabb"))

        self.assertEqual(block["auxpow"]["coinbase_branch"], [bytes.fromhex("03" * 32)])

        self.assertEqual(block["auxpow"]["coinbase_index"], 0)



    def test_valid_fork_genesis_builds_complete_empty_utxo_set(self):

        with tempfile.TemporaryDirectory() as directory:

            store = self._store(directory, genesis_record())

            self.assertTrue(store.utxo_complete, store.utxo_error)

            self.assertEqual(store.utxo, {})

            self.assertEqual(store.getwalletutxos([]), {

                "complete": True, "utxos": [],

            })

    def test_wallet_history_reports_confirmed_receives_and_spends(self):
        wallet_address = "AA" * 20
        recipient_address = "BB" * 20
        wallet_lock = txscript.lock_pqh(bytes.fromhex(wallet_address))
        recipient_lock = txscript.lock_pqh(bytes.fromhex(recipient_address))

        coinbase = txscript.ser_tx({
            "version": 1,
            "vin": [{
                "prev": bytes(32), "idx": 0xffffffff,
                "script": b"coinbase", "seq": 0xffffffff,
            }],
            "vout": [{"value": 500, "script": wallet_lock}],
            "locktime": 0,
        })
        spend = txscript.ser_tx({
            "version": 1,
            "vin": [{
                "prev": txscript.txid_internal(coinbase), "idx": 0,
                "script": b"signature", "seq": 0xffffffff,
            }],
            "vout": [
                {"value": 300, "script": recipient_lock},
                {"value": 199, "script": wallet_lock},
            ],
            "locktime": 0,
        })
        pending_spend = txscript.ser_tx({
            "version": 1,
            "vin": [{
                "prev": txscript.txid_internal(spend), "idx": 1,
                "script": b"signature", "seq": 0xffffffff,
            }],
            "vout": [
                {"value": 100, "script": recipient_lock},
                {"value": 98, "script": wallet_lock},
            ],
            "locktime": 0,
        })
        store = ChainStore.__new__(ChainStore)
        store.lock = threading.Lock()
        store.utxo_complete = True
        store.utxo_error = None
        store.tip_height = 1
        store.by_height = {
            0: {"height": 0, "time": 900, "txs": []},
            1: {
                "height": 1, "time": 1_700_000_000,
                "txs": [coinbase.hex(), spend.hex()],
            },
        }
        store.mempool = {txscript.txid_display(pending_spend): pending_spend}

        result = store.getwallethistory([wallet_address])

        self.assertTrue(result["complete"])
        rows = {row["tx_id"]: row for row in result["transactions"]}
        self.assertEqual(len(rows), 3)
        received = rows[txscript.txid_display(coinbase)]
        self.assertEqual(received["type"], "receive")
        self.assertEqual(received["value"], 500)
        sent = rows[txscript.txid_display(spend)]
        self.assertEqual(sent["type"], "transfer")
        self.assertEqual(sent["value"], 300)
        self.assertEqual(sent["fee"], 1)
        self.assertEqual(sent["to"], recipient_address)
        self.assertEqual(sent["height"], 1)
        self.assertEqual(sent["confirmations"], 1)
        pending = rows[txscript.txid_display(pending_spend)]
        self.assertEqual(pending["type"], "transfer")
        self.assertEqual(pending["value"], 100)
        self.assertEqual(pending["status"], "unconfirmed")
        self.assertEqual(pending["confirmations"], 0)

    def test_wallet_history_extension_only_parses_new_block(self):
        wallet_address = "AA" * 20
        wallet_lock = txscript.lock_pqh(bytes.fromhex(wallet_address))

        def coinbase(script, tag):
            return txscript.ser_tx({
                "version": 1,
                "vin": [{
                    "prev": bytes(32), "idx": 0xffffffff,
                    "script": tag, "seq": 0xffffffff,
                }],
                "vout": [{"value": 500, "script": script}],
                "locktime": 0,
            })

        first_tx = coinbase(wallet_lock, b"first")
        second_tx = coinbase(wallet_lock, b"second")
        store = ChainStore.__new__(ChainStore)
        store.lock = threading.Lock()
        store.utxo_complete = True
        store.utxo_error = None
        store.tip_height = 1
        store.tip_hash = "11" * 32
        store.by_height = {
            0: {
                "height": 0, "hash": "00" * 32, "time": 900, "txs": [],
                "prev": "00" * 32,
            },
            1: {
                "height": 1, "hash": store.tip_hash, "time": 1_700_000_000,
                "prev": "00" * 32,
                "txs": [first_tx.hex()],
            },
        }
        store.mempool = {}

        initial = store.getwallethistory([wallet_address])
        self.assertEqual(len(initial["transactions"]), 1)

        store.tip_height = 2
        store.tip_hash = "22" * 32
        store.by_height[2] = {
            "height": 2, "hash": store.tip_hash, "time": 1_700_000_001,
            "prev": "11" * 32,
            "txs": [second_tx.hex()],
        }

        with patch("txscript.parse_tx", wraps=txscript.parse_tx) as parse_tx:
            updated = store.getwallethistory([wallet_address])

        self.assertEqual(parse_tx.call_count, 1)
        self.assertEqual(len(updated["transactions"]), 2)



    def test_bad_history_keeps_balance_and_spending_disabled(self):

        record = genesis_record()

        record["merkle"] = "00" * 32

        with tempfile.TemporaryDirectory() as directory:

            store = self._store(directory, record)

            self.assertFalse(store.utxo_complete)

            self.assertIn("header hash mismatch", store.utxo_error)

            self.assertFalse(store.getwalletutxos([])["complete"])

            with self.assertRaisesRegex(RuntimeError, "complete validated UTXO"):

                store.sendrawtransaction("00")



    def test_load_uses_tip_ancestry_when_snapshot_contains_side_branches(self):

        genesis = genesis_record()

        stale_height_one = dict(

            genesis, height=1, hash="aa" * 32, prev=genesis["hash"], time=1

        )

        active_height_one = dict(

            genesis, height=1, hash="bb" * 32, prev=genesis["hash"], time=2

        )

        active_height_two = dict(

            genesis, height=2, hash="cc" * 32,

            prev=active_height_one["hash"], time=3,

        )

        stale_height_two = dict(

            genesis, height=2, hash="dd" * 32,

            prev=stale_height_one["hash"], time=4,

        )



        with tempfile.TemporaryDirectory() as directory:

            path = os.path.join(directory, "chain.jsonl")

            with open(path, "w", encoding="utf-8") as chain_file:

                for record in (

                    genesis, stale_height_one, active_height_one,

                    active_height_two, stale_height_two,

                ):

                    chain_file.write(json.dumps(record) + "\n")



            with patch.object(ChainStore, "_rebuild_utxo", lambda _store: None):

                store = ChainStore(path)



        self.assertEqual(store.tip_height, 2)

        self.assertEqual(store.tip_hash, active_height_two["hash"])

        self.assertEqual(store.by_height[1]["hash"], active_height_one["hash"])

        self.assertEqual(store.by_height[2]["hash"], active_height_two["hash"])

        self.assertIn(stale_height_one["hash"], store.by_hash)

        self.assertIn(stale_height_two["hash"], store.by_hash)



    def test_lock_utxos_report_maturity_and_pending_spends(self):

        with tempfile.TemporaryDirectory() as directory:

            store = self._store(directory, genesis_record())

            lock = txscript.lock_pkh(bytes.fromhex("91" * 20))

            outpoint = (bytes.fromhex("82" * 32), 0)

            entry = (500, lock, True, 0)

            store.utxo[outpoint] = [entry]

            store.mempool_view = {outpoint: [entry]}

            store.tip_height = 98

            row = store.getutxos(lock.hex())[0]

            self.assertFalse(row["mature"])

            self.assertFalse(row["pending_spend"])

            self.assertFalse(row["spendable"])



            store.tip_height = 99

            store.mempool_view = {}

            row = store.getutxos(lock.hex())[0]

            self.assertTrue(row["mature"])

            self.assertTrue(row["pending_spend"])

            self.assertFalse(row["spendable"])


if __name__ == "__main__":

    unittest.main()
