import asyncio
import hashlib
import json
import struct
import time
from unittest.mock import patch

import pytest

import genesis_fork as fork
import live_merge_mining as merge_mining
from live_merge_mining import (
    AUXPOW_MAGIC,
    AuxPowBuilder,
    SoloStratumClient,
    hash_meets_target,
    sha256d,
    sha256d_from_midstate,
)


def _coinbase_fragments(extranonce1_size, extranonce2_size):
    script_prefix = b"\x03\x01\x00\x00"
    script_suffix = b"\x03tag"
    script_size = len(script_prefix) + extranonce1_size + extranonce2_size + len(script_suffix)
    coinbase_1 = (
        struct.pack("<I", 2)
        + b"\x01"
        + bytes(32)
        + struct.pack("<I", 0xFFFFFFFF)
        + bytes([script_size])
        + script_prefix
    )
    coinbase_2 = (
        script_suffix
        + struct.pack("<I", 0xFFFFFFFF)
        + b"\x01"
        + struct.pack("<Q", 0)
        + b"\x01\x51"
        + struct.pack("<I", 0)
    )
    return coinbase_1, coinbase_2


def _merge_job(client, branches=()):
    coinbase_1, coinbase_2 = _coinbase_fragments(
        len(client.extranonce1), client.extranonce2_size
    )
    return {
        "job_id": "pool-job",
        "prev_hash": bytes.fromhex("22" * 32),
        "coinbase_1": coinbase_1,
        "coinbase_2": coinbase_2,
        "merkle_branches": list(branches),
        "version": 0x20000000,
        "bits": 0x207FFFFF,
        "ntime": 1_700_000_000,
        "target": merge_mining.bits_to_target(0x207FFFFF),
    }


def test_coinbase_txid_excludes_witness_serialization():
    client = SoloStratumClient("stratum+tcp://localhost:3333", "wallet")
    client.extranonce1 = bytes.fromhex("aabbccdd")
    client.extranonce2_size = 44
    job = _merge_job(client)
    legacy_coinbase = client._build_pool_coinbase(job, bytes(44))
    witness_coinbase = (
        legacy_coinbase[:4]
        + b"\x00\x01"
        + legacy_coinbase[4:-4]
        + b"\x01\x20"
        + bytes(32)
        + legacy_coinbase[-4:]
    )
    expected_script_sig, _ = merge_mining._coinbase_script_sig_and_txid(
        legacy_coinbase
    )

    script_sig, witness_txid = merge_mining._coinbase_script_sig_and_txid(
        witness_coinbase
    )

    assert script_sig == expected_script_sig
    assert witness_txid == sha256d(legacy_coinbase)


def test_missing_fork_tip_fails_closed_outside_explicit_dry_run():
    class UnavailableFork:
        def get_best_block_hash(self):
            raise ConnectionError("fork node offline")

    builder = AuxPowBuilder()
    with pytest.raises(RuntimeError, match="requires a reachable fork node"):
        builder.build_child_block(UnavailableFork())

    child, _, _ = builder.build_child_block(
        UnavailableFork(), allow_simulated_tip=True
    )
    assert child["prev"] == b"\x00" * 32
    assert child["bits"] == 0x1D00FFFF


def test_live_merge_template_does_not_hide_a_missing_fork_node():
    class UnavailableFork:
        def get_best_block_hash(self):
            raise ConnectionError("fork node offline")

    client = SoloStratumClient("stratum+tcp://localhost:3333", "wallet")
    client.btc_tip_cache = {
        "hash": "00" * 32,
        "height": 1,
        "bits": 0x1D00FFFF,
        "time": 1,
    }
    client.fork_rpc = UnavailableFork()
    client.extranonce2_size = 44

    with pytest.raises(RuntimeError, match="requires a reachable fork node"):
        client._build_merge_template({"ntime": 2}, 0x1D00FFFF)


def test_live_mining_stops_before_hashing_when_fork_node_is_unavailable():
    class UnavailableFork:
        def get_best_block_hash(self):
            raise ConnectionError("fork node offline")

    client = SoloStratumClient("stratum+tcp://localhost:3333", "wallet")
    client.running = True
    client.btc_tip_cache = {
        "hash": "00" * 32,
        "height": 1,
        "bits": 0x1D00FFFF,
        "time": 1,
    }
    client.fork_rpc = UnavailableFork()
    client.extranonce2_size = 44

    asyncio.run(client._mine_job({"target": 2**256 - 1, "bits": 0x1D00FFFF}))

    assert not client.running
    assert client.hashes == 0
    assert client.shares_submitted == 0


def test_merge_template_rejects_extranonce_slot_too_small_for_commitment():
    class UnusedFork:
        def get_best_block_hash(self):
            raise AssertionError("must reject before contacting the fork node")

    client = SoloStratumClient("stratum+tcp://localhost:3333", "wallet")
    client.extranonce2_size = 8
    client.fork_rpc = UnusedFork()

    with pytest.raises(RuntimeError, match="at least 44 bytes"):
        client._build_merge_template({}, 0x207FFFFF)


def test_eight_byte_pool_extranonce_stops_merge_mining_before_hashing():
    client = SoloStratumClient("stratum+tcp://localhost:3333", "wallet")
    client.running = True
    client.extranonce2_size = 8
    client.current_job = {"target": 2**256 - 1, "bits": 0x207FFFFF}

    asyncio.run(client._mine_job(client.current_job))

    assert not client.running
    assert client.hashes == 0
    assert client.shares_submitted == 0
    assert client.child_hits == 0


def test_merge_template_uses_the_pool_header_and_committed_pool_coinbase():
    class Fork:
        def get_best_block_hash(self):
            return "11" * 32

        def get_block(self, block_hash):
            assert block_hash == "11" * 32
            return {"height": 1, "time": 1_699_999_999, "bits": "207fffff"}

    client = SoloStratumClient("stratum+tcp://localhost:3333", "wallet")
    client.extranonce1 = bytes.fromhex("aabbccdd")
    client.extranonce2_size = 44
    client.fork_rpc = Fork()
    client.btc_tip_cache = {
        "hash": "44" * 32,
        "height": 99,
        "bits": 0x1D00FFFF,
        "time": 1,
    }
    branch = bytes.fromhex("33" * 32)
    job = _merge_job(client, [branch])

    child, child_target, parent_coinbase, merkle, parent_prefix, extranonce2 = (
        client._build_merge_template(job, job["bits"])
    )

    child_header = merge_mining.ser_header(
        child["version"], child["prev"], child["merkle"], child["time"],
        child["bits"], child["nonce"],
    )
    commitment = (
        AUXPOW_MAGIC
        + merge_mining.sha256d(child_header)
        + struct.pack("<II", 1, 0)
    )
    expected_coinbase = client._build_pool_coinbase(job, extranonce2)
    expected_merkle = merge_mining.sha256d(
        merge_mining.sha256d(expected_coinbase) + branch
    )

    assert child_target == merge_mining.bits_to_target(child["bits"])
    assert extranonce2 == commitment
    assert parent_coinbase == expected_coinbase
    assert commitment in parent_coinbase
    assert merkle == expected_merkle
    assert parent_prefix[:4] == struct.pack("<I", job["version"])
    assert parent_prefix[4:36] == job["prev_hash"]
    assert parent_prefix[36:68] == merkle
    assert parent_prefix[68:76] == struct.pack("<II", job["ntime"], job["bits"])

    parent_header = parent_prefix + struct.pack("<I", 123)
    auxpow = client.aux_builder.build_auxpow(
        parent_header, parent_coinbase, job["merkle_branches"], 0
    )
    assert auxpow["parent_header"] == parent_header.hex()
    assert auxpow["parent_coinbase"] == parent_coinbase.hex()
    assert auxpow["coinbase_branch"] == [branch.hex()]
    assert auxpow["coinbase_index"] == 0

    original_network = next(
        name for name, params in fork.NETWORKS.items() if params is fork.network()
    )
    fork.use_network("fork")
    try:
        parent_header = None
        for nonce in range(1000):
            candidate = parent_prefix + struct.pack("<I", nonce)
            if int.from_bytes(fork.sha256d(candidate), "big") <= child_target:
                parent_header = candidate
                break
        assert parent_header is not None
        child["auxpow"] = {
            "parent_header": parent_header,
            "parent_coinbase": parent_coinbase,
            "coinbase_branch": [branch],
            "coinbase_index": 0,
        }
        with patch("genesis_fork.validate_block", return_value=None):
            assert fork.validate_auxpow(
                child, {}, fork.network()["auxpow_activation"], []
            ) is None
    finally:
        fork.use_network(original_network)


def test_hash_meets_bitcoin_target_uses_little_endian_integer():
    target = 2

    assert hash_meets_target(bytes.fromhex("01" + "00" * 31), target)
    assert not hash_meets_target(bytes.fromhex("00" * 31 + "01"), target)


def test_stratum_endpoint_parsing_and_https_rejection():
    client = SoloStratumClient(
        "stratum+tcp://stratum.ckpool.org:3333", "wallet"
    )
    assert (client.host, client.port) == ("stratum.ckpool.org", 3333)

    with pytest.raises(ValueError, match="HTTPS is a website"):
        SoloStratumClient("https://solo.ckpool.com", "wallet")


def test_authorize_request_includes_worker_suffix():
    client = SoloStratumClient("solo.cat:3333", "wallet", worker="Aetherion")

    assert client._authorize_request()["params"] == ["wallet.Aetherion", "x"]


def test_midstate_hash_matches_full_header_hash():
    header = bytes(range(80))
    midstate = hashlib.sha256(header[:64])

    assert sha256d_from_midstate(midstate, header[64:]) == sha256d(header)


def test_subscribe_request_uses_flat_stratum_parameters():
    client = SoloStratumClient("stratum+tcp://localhost:3333", "wallet")

    assert client._subscribe_request() == {
        "id": 1,
        "method": "mining.subscribe",
        "params": ["AetherionEXCAL/1.0", ""],
    }


def test_pool_coinbase_includes_subscribed_extranonce1_and_submitted_extranonce2():
    client = SoloStratumClient("stratum+tcp://localhost:3333", "wallet")
    client.extranonce1 = bytes.fromhex("aabb")
    job = {"coinbase_1": bytes.fromhex("0102"), "coinbase_2": bytes.fromhex("0506")}

    coinbase = client._build_pool_coinbase(job, bytes.fromhex("0304"))

    assert coinbase == bytes.fromhex("0102aabb03040506")


def test_nonce_ranges_advance_without_repeating_work():
    client = SoloStratumClient("stratum+tcp://localhost:3333", "wallet")
    job = {}

    first = client._reserve_nonce_range(job, 10_000)
    second = client._reserve_nonce_range(job, 10_000)

    assert second == (first + 10_000) & 0xFFFFFFFF


def test_handshake_processes_notifications_before_matching_response():
    client = SoloStratumClient("solo.cat:3333", "wallet")
    messages = iter([
        {"id": "extra", "method": "mining.extranonce.subscribe", "params": []},
        {"method": "mining.set_difficulty", "params": [5]},
        {
            "method": "mining.notify",
            "params": [
                "job1", "00" * 32, "0102", "0304", [],
                "20000000", "207fffff", "5f5e1000",
            ],
        },
        {"id": 2, "result": True, "error": None},
    ])
    sent = []

    async def receive():
        return json.dumps(next(messages))

    async def send(message):
        sent.append(message)

    client._receive = receive
    client._send = send
    response = asyncio.run(client._await_response(2))

    assert response["result"]
    assert client.difficulty == 5
    assert client.current_job["job_id"] == "job1"
    assert sent[0]["result"] is True


def test_runtime_deadline_stops_the_mining_loop():
    client = SoloStratumClient("stratum+tcp://localhost:3333", "wallet", run_duration=30)
    client.running = True
    client.deadline = time.monotonic() - 1

    assert client._runtime_limit_reached()
    assert not client.running


def test_runtime_duration_accepts_24_hour_limit():
    client = SoloStratumClient(
        "stratum+tcp://localhost:3333", "wallet", run_duration=86400
    )

    assert client.run_duration == 86400


def test_runtime_duration_defaults_to_24_hour_limit():
    client = SoloStratumClient("stratum+tcp://localhost:3333", "wallet")

    assert client.run_duration == 86400


@pytest.mark.parametrize(
    "duration", [0, -1, 86401, float("inf"), float("nan")]
)
def test_runtime_duration_must_be_finite_and_at_most_24_hours(duration):
    with pytest.raises(ValueError, match="between 0 and 86400"):
        SoloStratumClient("stratum+tcp://localhost:3333", "wallet", run_duration=duration)