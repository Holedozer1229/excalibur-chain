import multiprocessing
import os
import tempfile
from contextlib import closing
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

from qlock_v2.durable import DurableTrifold2Signer, ReservationError
from qlock_v2.trifold import Trifold2Key, verify_trifold2


def _reserve_in_process(path, seed, genesis):
    key = Trifold2Key(seed, genesis, height=3)
    signer = DurableTrifold2Signer(key, path)
    return signer.reserve_next()


def _reserve_then_crash(path, seed, genesis):
    key = Trifold2Key(seed, genesis, height=3)
    signer = DurableTrifold2Signer(key, path)
    signer.reserve_next()
    os._exit(0)


class DurableReservationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "trifold2-state.sqlite")
        self.seed = bytes(range(32))
        self.genesis = bytes(reversed(range(32)))
        self.key = Trifold2Key(self.seed, self.genesis, height=3)

    def tearDown(self):
        self.tmp.cleanup()

    def signer(self):
        return DurableTrifold2Signer(self.key, self.path)

    def test_reservation_persists_across_reopen_and_burns_before_sign(self):
        signer = self.signer()
        index = signer.reserve_next()
        self.assertEqual(index, 0)
        reopened = self.signer()
        self.assertEqual(reopened.next_index(), 1)
        self.assertEqual(reopened.burned_indices(), (0,))
        index2, signature = reopened.sign_next(b"x" * 48)
        self.assertEqual(index2, 1)
        self.assertTrue(verify_trifold2(self.key.root, b"x" * 48, signature))
        self.assertEqual(self.signer().burned_indices(), (0, 1))

    def test_crash_after_commit_does_not_restore_leaf(self):
        ctx = multiprocessing.get_context("spawn")
        proc = ctx.Process(
            target=_reserve_then_crash,
            args=(self.path, self.seed, self.genesis),
        )
        proc.start()
        proc.join(20)
        self.assertFalse(proc.is_alive(), "crash simulation process hung")
        self.assertEqual(proc.exitcode, 0)
        self.assertEqual(self.signer().next_index(), 1)
        self.assertEqual(self.signer().burned_indices(), (0,))

    def test_concurrent_threads_receive_unique_indices(self):
        key = Trifold2Key(self.seed, self.genesis, height=4)
        signer = DurableTrifold2Signer(key, self.path)
        with ThreadPoolExecutor(max_workers=8) as pool:
            indices = list(pool.map(lambda _: signer.reserve_next(), range(30)))
        self.assertEqual(sorted(indices), list(range(30)))
        self.assertEqual(len(set(indices)), 30)

    def test_concurrent_processes_receive_unique_indices(self):
        ctx = multiprocessing.get_context("spawn")
        with ctx.Pool(4) as pool:
            indices = pool.starmap(
                _reserve_in_process,
                [(self.path, self.seed, self.genesis)] * 18,
            )
        self.assertEqual(sorted(indices), list(range(18)))
        self.assertEqual(len(set(indices)), 18)

    def test_failed_signing_keeps_leaf_burned(self):
        signer = self.signer()
        with patch.object(self.key, "sign", side_effect=RuntimeError("simulated crash")):
            with self.assertRaises(RuntimeError):
                signer.sign_next(b"z" * 48)
        self.assertEqual(self.signer().burned_indices(), (0,))
        self.assertEqual(self.signer().reserve_next(), 1)

    def test_pool_exhaustion_fails_closed(self):
        small_key = Trifold2Key(self.seed, self.genesis, height=1)
        signer = DurableTrifold2Signer(small_key, self.path)
        self.assertEqual([signer.reserve_next() for _ in range(3)], [0, 1, 2])
        with self.assertRaises(ReservationError):
            signer.reserve_next()

    def test_state_is_bound_to_genesis_and_root(self):
        other = Trifold2Key(self.seed, b"g" * 32, height=1)
        with self.assertRaises(ReservationError):
            DurableTrifold2Signer(other, self.path)

    def test_missing_burn_record_fails_closed(self):
        signer = self.signer()
        self.assertEqual(signer.reserve_next(), 0)
        import sqlite3
        with closing(sqlite3.connect(self.path)) as db:
            db.execute("DELETE FROM burned_leaves WHERE leaf_index=0")
            db.commit()
        with self.assertRaises(ReservationError):
            self.signer().reserve_next()

    def test_database_permissions_are_private(self):
        self.signer()
        if os.name == "posix":
            mode = os.stat(self.path).st_mode
            self.assertEqual(mode & 0o777, 0o600)


if __name__ == "__main__":
    unittest.main()
