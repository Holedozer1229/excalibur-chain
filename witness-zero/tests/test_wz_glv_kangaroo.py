import sys, unittest
sys.path.insert(0,'src')
from wz_glv_kangaroo import solve, G
from wz_secp_orbit import scalar_mult
class TestKangaroo(unittest.TestCase):
    def test_exact_sign_recovery(self):
        for s in (101003,3777,222617,151056,70192):
            r=solve(scalar_mult(s,G),2**17,2**18)
            self.assertTrue(r["exact"]); self.assertEqual(r["secret"],s)
    def test_bounded_failure_is_honest(self):
        r=solve(scalar_mult(200000,G),2**17,2**18,max_steps=10)
        self.assertFalse(r["exact"]); self.assertIsNone(r["secret"])
if __name__=='__main__': unittest.main()
