"""Producer half of the strict AuxPoW gate: build_parent (auxlib and
fork_sniper copies) must embed the exact OP_RETURN commitment
6a 2c || fa be 6d 6d || child_hash(internal) || <II 1,0 as a coinbase
output, while keeping the legacy scriptSig blob. Synthetic only:
easy child target, validate_block stubbed, no network, no submission.
"""
import struct
import unittest
from unittest.mock import patch

import genesis_fork as gf
import auxlib
import fork_sniper

HEIGHT = 23785  # auxpow_activation on fork network
BTC_TIP = "00" * 32


def _child():
    return {"version": 1, "prev": bytes(32), "merkle": bytes(32),
            "time": 1_700_000_000, "bits": 0x207FFFFF, "nonce": 0,
            "txs": []}


def _grind(prefix76, target, byteorder):
    nonce = 0
    while True:
        phdr = prefix76 + struct.pack("<I", nonce)
        if int.from_bytes(gf.sha256d(phdr), byteorder) <= target:
            return phdr
        nonce += 1


class ProducerOpReturnTests(unittest.TestCase):
    def setUp(self):
        self.original = next(n for n, p in gf.NETWORKS.items()
                             if p is gf.network())
        gf.use_network("fork")
        self.saved_strict = gf.network().get("auxpow_strict_activation")

    def tearDown(self):
        gf.network()["auxpow_strict_activation"] = self.saved_strict
        gf.use_network(self.original)

    def _check(self, build_parent):
        blk = _child()
        chash = gf._header_hash_of(blk)
        cb, prefix = build_parent(chash, BTC_TIP, 982300, 0x17030ecd,
                                  1_700_000_001)
        expected = (b"\x6a\x2c" + gf.AUXPOW_MAGIC + chash
                    + struct.pack("<II", 1, 0))
        self.assertEqual(len(expected), 46)
        self.assertIn(expected, cb)               # OP_RETURN output
        self.assertIn(b"\x2c" + expected[2:], cb)  # legacy scriptSig push
        target = gf.bits_to_target(blk["bits"])
        for strict, order in [(True, "little"), (False, "big")]:
            gf.network()["auxpow_strict_activation"] = \
                HEIGHT if strict else None
            phdr = _grind(prefix, target, order)
            blk["auxpow"] = {"parent_header": phdr, "parent_coinbase": cb,
                             "coinbase_branch": [], "coinbase_index": 0}
            with patch("genesis_fork.validate_block", return_value=None):
                self.assertIsNone(
                    gf.validate_auxpow(blk, {}, HEIGHT, []),
                    f"strict={strict}")
        # Strict gate must reject the same parent for a different child.
        gf.network()["auxpow_strict_activation"] = HEIGHT
        other = _child(); other["nonce"] = 7
        other["auxpow"] = blk["auxpow"]
        with patch("genesis_fork.validate_block", return_value=None):
            self.assertEqual(
                gf.validate_auxpow(other, {}, HEIGHT, []),
                "auxpow: missing OP_RETURN merged-mining commitment")

    def test_auxlib_build_parent(self):
        self._check(auxlib.build_parent)

    def test_fork_sniper_build_parent(self):
        self._check(fork_sniper.build_parent)


if __name__ == "__main__":
    unittest.main()
