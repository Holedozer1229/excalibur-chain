import unittest
from unittest.mock import patch

import rebuild_dr_time_proof
import verify_dr_time


class CanonicalBundleTests(unittest.TestCase):
    def test_docs_bundle_is_the_canonical_bundle(self):
        bundle = rebuild_dr_time_proof.load_canonical_bundle()

        self.assertEqual(bundle["trifold_root"], rebuild_dr_time_proof.CANONICAL_ROOT)
        self.assertEqual(bundle["signature"]["index"], bundle["leaf_index"])
        self.assertEqual(rebuild_dr_time_proof.validate_canonical_bundle(bundle), [])

    def test_bundle_metadata_mismatch_is_rejected(self):
        bundle = rebuild_dr_time_proof.load_canonical_bundle()
        bundle["trifold_root"] = "22fde9dea780cad07f918385b5d7f855b7abb01365f9ecf82dfbfc0e3ebf8fdc"

        errors = rebuild_dr_time_proof.validate_canonical_bundle(bundle)

        self.assertTrue(any("root" in error.lower() for error in errors))


class StandaloneVerifierExitTests(unittest.TestCase):
    def test_main_exits_nonzero_for_bundle_mismatch(self):
        with patch.object(verify_dr_time, "load_canonical_bundle", return_value={"trifold_root": "bad"}):
            self.assertEqual(verify_dr_time.main(), 1)


class RebuildVerifierExitTests(unittest.TestCase):
    def test_main_exits_nonzero_when_any_verification_fails(self):
        failed_proof = {
            "verification": {
                "header_hash": True,
                "bundle": True,
                "signature": False,
                "bit_flip": True,
            }
        }
        with patch.object(rebuild_dr_time_proof, "build_proof_of_control", return_value=failed_proof):
            with self.assertRaises(SystemExit) as raised:
                rebuild_dr_time_proof.main()

        self.assertEqual(raised.exception.code, 1)


if __name__ == "__main__":
    unittest.main()