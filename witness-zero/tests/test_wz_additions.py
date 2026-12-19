#!/usr/bin/env python3
"""Tests for secp orbit canonicalization and the BRK-04 sim runner."""
import json
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from wz_brk04_sim import eval_predicate, simulate_run  # noqa: E402
from wz_secp_orbit import (  # noqa: E402
    BETA_SECP, G_SECP, LAMBDA_SECP, N_SECP, P_SECP,
    canonical_point, canonical_x_orbit_with_factor, scalar_mult,
)

SCENARIO_PATH = os.path.join(
    os.path.dirname(__file__), "..", "scenarios", "brk04-genesis-schism.json")


class TestOrbit(unittest.TestCase):
    def test_constants(self):
        self.assertEqual(pow(BETA_SECP, 3, P_SECP), 1)
        self.assertEqual(pow(LAMBDA_SECP, 3, N_SECP), 1)
        # lambda*G == (beta*Gx, Gy): the GLV endomorphism.
        lam_g = scalar_mult(LAMBDA_SECP, G_SECP)
        self.assertEqual(lam_g, (BETA_SECP * G_SECP[0] % P_SECP, G_SECP[1]))

    def test_reconstruction_both_directions(self):
        for k in (1, 2, 3, 7, 12345, 999999937, N_SECP - 1,
                  LAMBDA_SECP, LAMBDA_SECP * LAMBDA_SECP % N_SECP):
            p = scalar_mult(k, G_SECP)
            q, factor_to, factor_from = canonical_point(p)
            self.assertEqual(scalar_mult(factor_to, p), q, f"k={k}")
            self.assertEqual(scalar_mult(factor_from, q), p, f"k={k}")
            # Canonical form is orbit-invariant.
            for f in (1, N_SECP - 1, LAMBDA_SECP,
                      (N_SECP - LAMBDA_SECP) % N_SECP):
                other_q, _, _ = canonical_point(scalar_mult(f, p))
                self.assertEqual(other_q, q, f"k={k} f={f}")

    def test_invalid_points_rejected(self):
        with self.assertRaises(ValueError):
            canonical_x_orbit_with_factor(None)
        with self.assertRaises(ValueError):
            canonical_x_orbit_with_factor((0, 0))
        with self.assertRaises(ValueError):
            canonical_x_orbit_with_factor((G_SECP[0], G_SECP[1] + 1))


class TestSim(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with open(SCENARIO_PATH, encoding="utf-8") as fh:
            cls.scenario = json.load(fh)

    def test_nested_predicate_fires(self):
        self.assertTrue(eval_predicate(
            "shard_state.artifact_state.status == 'extracted'",
            self.scenario))
        self.assertFalse(eval_predicate(
            "shard_state.artifact_state.status == 'sealed'",
            self.scenario))
        self.assertTrue(eval_predicate(
            "shard_state.cache_cap_slots >= 4 and "
            "shard_state.audit_debt_threshold == 5", self.scenario))

    def test_override_schism_permanent_without_cooldown(self):
        result = simulate_run(self.scenario, rounds=50)
        self.assertTrue(result["override_applied"])
        self.assertEqual(result["shares"]["regime_6_genesis_schism"], 1.0)

    def test_override_schism_cooldown_counts_exactly(self):
        result = simulate_run(self.scenario, rounds=50, schism_cooldown=10)
        self.assertEqual(result["cooldown_rounds_used"], 10)
        # Post-cooldown dynamics may revisit schism; share is a floor.
        self.assertGreaterEqual(
            result["shares"]["regime_6_genesis_schism"], 10 / 50)

    def test_rounds_validation(self):
        with self.assertRaises(ValueError):
            simulate_run(self.scenario, rounds=0)

    def test_no_override_run_completes(self):
        scenario = dict(self.scenario)
        scenario["runner_constraints"] = {"event_overrides": []}
        result = simulate_run(scenario, rounds=200, seed=42)
        self.assertFalse(result["override_applied"])
        self.assertAlmostEqual(sum(result["shares"].values()), 1.0)


if __name__ == "__main__":
    unittest.main()
