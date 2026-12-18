import json
import os
import tempfile
import unittest
from unittest.mock import patch

import genesis_fork as gf
import fork_node


class LazyBlockStorageTests(unittest.TestCase):
    def test_loaded_indexes_keep_headers_and_load_block_bodies_on_demand(self):
        gf.use_network("fork")
        genesis = gf.genesis_for("fork")
        genesis_hash = gf.sha256d(gf.ser_header(
            genesis["version"], genesis["prev"], genesis["merkle"],
            genesis["time"], genesis["bits"], genesis["nonce"],
        ))
        transaction = b"sample transaction body"
        merkle = b"\x11" * 32
        block = {
            "height": 1,
            "version": 1,
            "prev": genesis_hash.hex(),
            "merkle": merkle.hex(),
            "time": genesis["time"] + 1,
            "bits": gf.network()["min_bits"],
            "nonce": 0,
            "hash": gf.sha256d(gf.ser_header(
                1, genesis_hash, merkle, genesis["time"] + 1,
                gf.network()["min_bits"], 0,
            )).hex(),
            "txs": [transaction.hex()],
            "auxpow": {
                "parent_header": "ab" * 80,
                "parent_coinbase": "cd" * 4096,
                "coinbase_branch": [],
                "coinbase_index": 0,
            },
        }
        genesis_record = {
            "height": 0,
            "version": genesis["version"],
            "prev": genesis["prev"].hex(),
            "merkle": genesis["merkle"].hex(),
            "time": genesis["time"],
            "bits": genesis["bits"],
            "nonce": genesis["nonce"],
            "hash": genesis_hash.hex(),
            "txs": [],
        }

        with tempfile.TemporaryDirectory() as directory:
            chain_path = os.path.join(directory, "chain.jsonl")
            with open(chain_path, "w", encoding="utf-8") as chain_file:
                chain_file.write(json.dumps(genesis_record) + "\n")
                chain_file.write(json.dumps(block) + "\n")

            with patch.object(fork_node.ChainStore, "_rebuild_utxo"):
                store = fork_node.ChainStore(chain_path)

            indexed = store.by_hash[block["hash"]]
            self.assertNotIn("txs", indexed)
            self.assertNotIn("auxpow", indexed)
            self.assertEqual(store.getblock(block["hash"])["txs"],
                             [transaction.hex()])
            self.assertEqual(store.getblocksummary(1)["tx_count"], 1)

            with open(chain_path, "r+b") as chain_file:
                chain_data = chain_file.read()
                original = transaction.hex().encode("ascii")
                replacement = (b"ff" * len(transaction))
                self.assertIn(original, chain_data)
                chain_file.seek(0)
                chain_file.write(chain_data.replace(original, replacement, 1))

            with self.assertRaises(ValueError):
                store.getblock(block["hash"])


if __name__ == "__main__":
    unittest.main()