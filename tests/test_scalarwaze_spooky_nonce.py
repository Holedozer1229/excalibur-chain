import math

from scripts.scalarwaze_poc import compute_poc
from scripts.scalarwaze_spooky_nonce import (
    PHASE_ATAN2,
    SpookyNonceSearcher,
    berry_phase_increment,
    nonce_address_views,
)


def test_phase_anchor_matches_arctan_two():
    assert math.isclose(PHASE_ATAN2, math.atan(2.0), rel_tol=0.0, abs_tol=1e-12)


def test_compute_poc_is_normalized():
    poc = compute_poc([{"hashrate": 100.0}, {"hashrate": 50.0}])
    assert poc == 0.75
    assert compute_poc([]) == 0.0


def test_searcher_returns_distinct_32_bit_nonces():
    searcher = SpookyNonceSearcher(seed=42)
    primary, extra = searcher.next_pair("00" * 80, height=7, poc=0.3)
    assert 0 <= primary < 2**32
    assert 0 <= extra < 2**32
    assert searcher.pairs_tested == 1


def test_repeated_calls_advance_domain():
    searcher = SpookyNonceSearcher(seed=42)
    searcher.next_pair("abcd", poc=0.3)
    assert searcher.domain == 1
    assert searcher.wormhole_tick == 1


def test_berry_phase_requires_previous_coordinates():
    assert berry_phase_increment([0.5, 0.5], None) == PHASE_ATAN2 / 7


def test_nonce_address_views_include_fork_and_bitcoin_addresses():
    views = nonce_address_views(2506578281)
    assert views["forkPkhLock"].startswith("00")
    assert len(views["forkPkhLock"]) == 42
    assert views["bitcoinP2WPKH"] == "bc1qgxnwdfl4a9qlelz6ww4j2yx23ketwk4g5ane5f"
    assert views["bitcoinP2PKH"].startswith("1")
    assert "privateScalar" not in views
