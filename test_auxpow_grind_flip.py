"""Height-gated AuxPoW grind flip: legacy big below/None, little at/above."""
import os, struct, unittest
from unittest.mock import patch
import genesis_fork as gf, auxlib, fork_sniper
HEIGHT = 23785
class GrindFlipTests(unittest.TestCase):
    def setUp(self):
        gf.use_network("fork"); self.saved = gf.network().get("auxpow_strict_activation")
    def tearDown(self):
        gf.network()["auxpow_strict_activation"] = self.saved
    def test_byteorder_gating(self):
        gf.network()["auxpow_strict_activation"] = None
        self.assertEqual(gf.auxpow_byteorder(10**9), "big")
        gf.network()["auxpow_strict_activation"] = HEIGHT
        self.assertEqual(gf.auxpow_byteorder(HEIGHT-1), "big")
        self.assertEqual(gf.auxpow_byteorder(HEIGHT), "little")
        self.assertEqual(gf.auxpow_byteorder(HEIGHT+1), "little")
    def test_core6_selection(self):
        gf.network()["auxpow_strict_activation"] = None
        path, order = fork_sniper.core6_for_height(HEIGHT)
        self.assertEqual(order, "big"); self.assertTrue(os.path.basename(path).startswith("btc_core6f"))
        gf.network()["auxpow_strict_activation"] = HEIGHT
        path, order = fork_sniper.core6_for_height(HEIGHT)
        self.assertEqual(order, "little"); self.assertNotIn("core6f", os.path.basename(path))
    def test_auxlib_grind_both_modes_validate(self):
        blk = {"version":1,"prev":bytes(32),"merkle":bytes(32),"time":1700000000,"bits":0x207FFFFF,"nonce":0,"txs":[]}
        cb, prefix = auxlib.build_parent(gf._header_hash_of(blk), "00"*32, 982300, 0x17030ecd, 1700000001)
        target = gf.bits_to_target(blk["bits"])
        for act, order in [(None,"big"),(HEIGHT,"little")]:
            gf.network()["auxpow_strict_activation"] = act
            nonce = auxlib.grind(prefix, target, procs=1, height=HEIGHT)
            self.assertIsNotNone(nonce)
            phdr = prefix + struct.pack("<I", nonce)
            self.assertLessEqual(int.from_bytes(gf.sha256d(phdr), order), target)
            blk["auxpow"] = {"parent_header":phdr,"parent_coinbase":cb,"coinbase_branch":[],"coinbase_index":0}
            with patch("genesis_fork.validate_block", return_value=None):
                self.assertIsNone(gf.validate_auxpow(blk, {}, HEIGHT, []), f"activation={act}")
if __name__ == "__main__":
    unittest.main()
