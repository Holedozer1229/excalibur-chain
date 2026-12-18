import json
import os
import tempfile
import unittest

import genesis_fork as gf
from chainstate import ChainState
from spent_leaf_registry import SpentLeafRegistry


class SpentLeafRegistryChainTests(unittest.TestCase):
    def test_replace_with_persists_chain_view_and_removes_stale_entries(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "spent.jsonl")
            registry = SpentLeafRegistry(path)
            stale_root = bytes.fromhex("11" * 32)
            active_root = bytes.fromhex("22" * 32)
            registry.reserve(stale_root, 3)

            refs = {
                (active_root.hex(), 5): {
                    "txid": "ab" * 32,
                    "height": 17,
                },
            }
            registry.replace_with(refs)

            self.assertEqual(registry.as_set(), {(active_root, 5)})
            self.assertEqual(
                registry.first_spend(active_root, 5),
                {"root": active_root.hex(), "index": 5,
                 "txid": "ab" * 32, "height": 17},
            )
            with open(path, encoding="utf-8") as f:
                self.assertEqual(
                    [json.loads(line) for line in f],
                    [{"root": active_root.hex(), "index": 5,
                      "txid": "ab" * 32, "height": 17}],
                )
            self.assertEqual(SpentLeafRegistry(path).as_set(), {(active_root, 5)})

    def test_fresh_chainstate_load_initializes_empty_spent_registry(self):
        old_network = next(
            name for name, params in gf.NETWORKS.items()
            if params is gf.network()
        )
        self.addCleanup(gf.use_network, old_network)
        with tempfile.TemporaryDirectory() as directory:
            state = ChainState(directory, net="testnet").load()
            self.assertEqual(state.tip()["height"], 0)
            self.assertEqual(state.spent_registry.as_set(), set())


if __name__ == "__main__":
    unittest.main()
