import unittest
from unittest.mock import patch

import genesis_fork as gf


class ValidationHistoryWindowTests(unittest.TestCase):
    def setUp(self):
        self.original_network = next(
            name for name, params in gf.NETWORKS.items()
            if params is gf.network()
        )

    def tearDown(self):
        gf.use_network(self.original_network)

    def test_context_span_tracks_difficulty_window_with_legacy_cap(self):
        for name, params in gf.NETWORKS.items():
            with self.subTest(network=name):
                gf.use_network(name)
                window = params.get("daa_window", params["retarget_interval"])
                expected = min(2016, max(11, 4 * window))
                self.assertEqual(gf._validation_context_span(), expected)

        gf.use_network("fork")
        self.assertEqual(gf._validation_context_span(), 240)

    def test_required_bits_matches_the_existing_full_context(self):
        for name, params in gf.NETWORKS.items():
            with self.subTest(network=name):
                gf.use_network(name)
                span = gf._validation_context_span()
                window = params.get("daa_window", params["retarget_interval"])
                spacing = params.get("daa_spacing", params["target_spacing"])
                heights = {
                    1, 11, 12, window - 1, window, window + 1,
                    4 * window, 10_000, 29_700, 29_760, 50_000,
                }

                for height in sorted(heights):
                    full = {
                        h: {"time": 1_000_000 + h * spacing,
                            "bits": params["min_bits"]}
                        for h in range(max(0, height - 2016), height)
                    }
                    reduced = {
                        h: {"time": 1_000_000 + h * spacing,
                            "bits": params["min_bits"]}
                        for h in range(max(0, height - span), height)
                    }
                    timestamp = 1_000_000 + height * spacing
                    self.assertEqual(
                        gf.required_bits(height, reduced, timestamp),
                        gf.required_bits(height, full, timestamp),
                        f"difficulty mismatch at {name} height {height}",
                    )

    def test_validate_block_builds_only_the_required_history_context(self):
        gf.use_network("fork")
        height = 10_000
        params = gf.network()
        bits = params["min_bits"]
        chain = [
            {"time": 1_700_000_000 + h * params["daa_spacing"],
             "bits": bits}
            for h in range(height)
        ]
        previous = {
            "version": 1,
            "prev": bytes(32),
            "merkle": bytes(32),
            "time": chain[-1]["time"],
            "bits": bits,
            "nonce": 0,
        }
        block = {
            "version": 1,
            "prev": gf._parent_hash(previous),
            "merkle": bytes(32),
            "time": previous["time"] + 1,
            "bits": bits,
            "nonce": 0,
            "txs": [b"coinbase"],
        }
        observed_context = {}

        def capture_context(block_height, context, timestamp):
            observed_context.update(context)
            return bits

        with patch.object(gf, "required_bits", side_effect=capture_context), \
                patch.object(gf, "merkle_root", return_value=bytes(32)), \
                patch.object(gf, "txid", return_value=bytes(32)), \
                patch.object(gf, "check_coinbase_lineage", return_value=True):
            self.assertIsNone(
                gf.validate_block(block, previous, height, chain, skip_pow=True)
            )

        self.assertEqual(len(observed_context), gf._validation_context_span())
        self.assertIn(height - 240, observed_context)
        self.assertNotIn(height - 241, observed_context)


if __name__ == "__main__":
    unittest.main()