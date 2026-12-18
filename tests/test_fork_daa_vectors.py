import json
import importlib
import os
import unittest
from unittest.mock import patch

import genesis_fork as gf
import genealogy_verify as verifier


FIXTURE = os.path.join(
    os.path.dirname(__file__), "fixtures", "fork_daa_vectors.json"
)


class ForkDaaVectorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with open(FIXTURE, encoding="utf-8") as f:
            cls.vectors = json.load(f)["vectors"]
        original_network = next(
            name for name, params in gf.NETWORKS.items()
            if params is gf.network()
        )
        cls.stratum = importlib.import_module("stratum_fork")
        gf.use_network(original_network)

    def setUp(self):
        self.original_network = next(
            name for name, params in gf.NETWORKS.items()
            if params is gf.network()
        )
        gf.use_network("fork")

    def tearDown(self):
        gf.use_network(self.original_network)

    def test_node_verifier_and_stratum_match_normative_vectors(self):
        min_bits = gf.network()["min_bits"]
        for vector in self.vectors:
            with self.subTest(vector=vector["name"]):
                height = vector["height"]
                expected = int(vector["expected_bits"], 16)
                node_ctx = {}
                stratum_ctx = {}
                history = [(0, min_bits)] * height
                for ancestor in vector["ancestors"]:
                    ancestor_height = ancestor["height"]
                    bits = int(ancestor["bits"], 16)
                    node_ctx[ancestor_height] = {
                        "time": ancestor["time"],
                        "bits": bits,
                    }
                    stratum_ctx[ancestor_height] = (ancestor["time"], bits)
                    history[ancestor_height] = (ancestor["time"], bits)

                timestamp = history[-1][0] if history else 0
                self.assertEqual(
                    gf.required_bits(height, node_ctx, timestamp), expected
                )
                self.assertEqual(
                    verifier.expected_bits(height, history), expected
                )
                self.assertEqual(
                    self.stratum.required_bits(height, stratum_ctx), expected
                )

    def test_cumulative_clamp_vector_differs_from_single_window_result(self):
        vector = next(
            item for item in self.vectors
            if item["name"] == "cumulative-four-window-clamp"
        )
        height = vector["height"]
        ancestors = {
            item["height"]: (item["time"], int(item["bits"], 16))
            for item in vector["ancestors"]
        }
        last_bits = ancestors[height - 1][1]
        target_span = 60 * 60
        single_span = max(
            target_span // 4,
            min(
                target_span * 4,
                ancestors[height - 1][0] - ancestors[height - 60][0],
            ),
        )
        single_target = gf.bits_to_target(last_bits) * single_span // target_span
        single_target = min(
            single_target,
            gf.bits_to_target(gf.network()["min_bits"]),
        )
        self.assertNotEqual(
            gf.target_to_bits(single_target),
            int(vector["expected_bits"], 16),
        )

    def test_stratum_inherits_parent_bits_between_post_activation_boundaries(self):
        vector = next(
            item for item in self.vectors
            if item["name"] == "post-boundary-inherit-parent-bits"
        )
        parent_bits = int(vector["ancestors"][0]["bits"], 16)
        ctx = {vector["height"] - 1: (1_000_000_000, parent_bits)}
        self.assertEqual(
            self.stratum.strategy_bits(vector["height"], ctx, parent_bits),
            int(vector["expected_bits"], 16),
        )

    def test_stratum_refresh_retains_four_windows_for_the_cumulative_clamp(self):
        tip_height = 1000
        first_height = tip_height - 4 * self.stratum.WINDOW + 1
        blocks = {}
        for height in range(first_height, tip_height + 1):
            block_hash = f"{height:064x}"
            blocks[block_hash] = {
                "height": height,
                "time": 1_000_000 + height * self.stratum.SPACING,
                "bits": f"{gf.network()['min_bits']:08x}",
                "prev": f"{height - 1:064x}",
            }
        tip_hash = f"{tip_height:064x}"

        def fake_rpc(method, params=None):
            if method == "getbestblockhash":
                return tip_hash
            if method == "getblock":
                return blocks[params[0]]
            if method == "getnewaddress":
                return "02" + "11" * 32
            raise AssertionError(f"unexpected RPC method: {method}")

        chain = self.stratum.Chain()
        with patch.object(self.stratum, "rpc", side_effect=fake_rpc):
            self.assertTrue(chain.refresh())

        self.assertEqual(len(chain.ctx), 4 * self.stratum.WINDOW)
        self.assertIn(first_height, chain.ctx)
        self.assertNotIn(first_height - 1, chain.ctx)


if __name__ == "__main__":
    unittest.main()
