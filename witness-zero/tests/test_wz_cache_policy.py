import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from wz_cache_policy import (  # noqa: E402
    DEFAULT_CACHE_CAP_BYTES,
    CachePolicy,
    SliceCache,
    ring_signal,
)


class TestCachePolicy(unittest.TestCase):
    def test_defaults_match_memo(self):
        p = CachePolicy()
        self.assertEqual(p.cache_cap_bytes, 131072)
        self.assertEqual(DEFAULT_CACHE_CAP_BYTES, 131072)
        self.assertEqual(p.ttl_epochs, 4)
        self.assertFalse(p.orientation_pinned)

    def test_cap_eviction_is_lru_and_emits_c16_amber(self):
        c = SliceCache(CachePolicy(cache_cap_bytes=1000, ttl_epochs=99))
        c.put("a", 400, epoch=1)
        c.put("b", 400, epoch=1)
        self.assertTrue(c.get("a"))  # refresh a; b is now LRU
        events = c.put("c", 400, epoch=1)
        self.assertEqual([e.key for e in events], ["b"])
        self.assertEqual(events[0].reason, "cap")
        self.assertEqual(events[0].ring, "AMBER")
        self.assertEqual(events[0].evict_tag, "c16:active")
        self.assertIn("a", c)
        self.assertNotIn("b", c)
        self.assertLessEqual(c.bytes_used, 1000)

    def test_ttl_purge_unpinned_only(self):
        c = SliceCache(CachePolicy(cache_cap_bytes=10**9, ttl_epochs=4))
        c.put("old", 10, epoch=4179)
        c.put("pinned-old", 10, epoch=4179, pinned=True)
        c.put("fresh", 10, epoch=4183)
        events = c.purge_expired(epoch=4184)  # 4184-4179=5 > 4
        self.assertEqual([e.key for e in events], ["old"])
        self.assertEqual(events[0].reason, "ttl")
        self.assertIn("pinned-old", c)
        self.assertIn("fresh", c)

    def test_ttl_boundary_not_purged(self):
        c = SliceCache(CachePolicy(cache_cap_bytes=10**9, ttl_epochs=4))
        c.put("edge", 10, epoch=4180)
        self.assertEqual(c.purge_expired(epoch=4184), [])  # age 4, not >4
        self.assertIn("edge", c)

    def test_pinned_yield_cap(self):
        c = SliceCache(CachePolicy(cache_cap_bytes=100, ttl_epochs=99))
        c.put("pin", 90, epoch=1, pinned=True)
        events = c.put("pin2", 90, epoch=1, pinned=True)
        self.assertEqual(events, [])
        self.assertEqual(c.bytes_used, 180)  # pins outrank the cap

    def test_oversize_unpinned_rejected(self):
        c = SliceCache(CachePolicy(cache_cap_bytes=100))
        with self.assertRaises(ValueError):
            c.put("huge", 101, epoch=1)

    def test_ring_signal_rules(self):
        self.assertEqual(ring_signal(signature_ok=True), "AMBER")
        self.assertEqual(ring_signal(signature_ok=False), "RED")
        self.assertEqual(
            ring_signal(signature_ok=True, tail_spend_cap_usd=0.01), "RED"
        )
        self.assertEqual(
            ring_signal(signature_ok=True, rent_extraction_allowed=True),
            "RED",
        )

    def test_invalid_policy_rejected(self):
        with self.assertRaises(ValueError):
            CachePolicy(cache_cap_bytes=0)
        with self.assertRaises(ValueError):
            CachePolicy(ttl_epochs=-1)


if __name__ == "__main__":
    unittest.main()
