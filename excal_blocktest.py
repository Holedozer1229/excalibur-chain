"""Disposable, accelerated EXCAL chain. Called only by standalone self-test."""
from pathlib import Path
import secrets
import tempfile
from unittest.mock import patch

import genesis_fork as gf
import txscript as tx
from chainstate import ChainState
from trifold_lockbox import TrifoldKey
from txpq import encode_witness
from excal_rosetta import payment, FEE, public


def run_blocks(check):
    # Scope the synthetic parameters to this dedicated single-threaded process.
    bits = 0x207fffff
    with tempfile.TemporaryDirectory() as d, patch.dict(
            gf.NETWORKS["testnet"], min_bits=bits, qlock_activation=1, qday_activation=1
            ), patch.object(ChainState, "_migrate_legacy", return_value=[]):
        state = ChainState(d).load()
        key = TrifoldKey(secrets.token_bytes(32), 1, state_dir=d)
        lock = tx.lock_pqh_for_root(key.root)

        def block(parent, tag=b"fixture", spend=None):
            prev = state.index[parent]
            height = prev["height"]+1
            cb = tx.make_coinbase_v2(height, bits, tag, FEE if spend else 0, public(3))
            if height == 1:
                t = tx.parse_tx(cb)
                t["vout"][0]["script"] = lock
                cb = tx.ser_tx(t)
            raws = [cb, spend] if spend else [cb]
            b = dict(version=1, prev=parent, time=prev["time"]+600, bits=bits,
                     merkle=gf.merkle_root([gf.txid(r) for r in raws]), txs=raws, nonce=0)
            while int.from_bytes(gf._header_hash_of(b), "big") > gf.bits_to_target(bits):
                b["nonce"] += 1
            return b

        def accept(b):
            response = state.submit_block(b)
            if not response["accepted"]:
                raise RuntimeError(response)
            return gf._header_hash_of(b)

        parent = bytes.fromhex(state.tip()["hash"])
        for n in range(1, tx.COINBASE_MATURITY+1):
            b = block(parent)
            parent = accept(b)
            if n == 1:
                funding = tx.txid_internal(b["txs"][0])
        t = payment(funding, tx.lock_pkh_for_pubkey(public(2)), gf.subsidy(1)-FEE)
        witness = encode_witness(key.root, key.sign(tx.sighash_all(t, 0, lock)), 1)
        t["vin"][0]["script"] = witness[:-1]+bytes([witness[-1]^1])
        tip = state.tip()
        path = Path(state.chain_path)
        before = path.read_bytes()
        invalid = block(parent, spend=tx.ser_tx(t))
        result = state.submit_block(invalid)
        check(not result["accepted"] and "bad PQH signature" in result["reason"]
              and state.tip() == tip and state.utxo.get((funding, 0)) and not state.spent_pqh_pairs
              and before == path.read_bytes() and gf._header_hash_of(invalid) not in state.index,
              "EXCAL submit_block rejection with unchanged chain "+result["reason"])
        t["vin"][0]["script"] = witness
        good = accept(block(parent, spend=tx.ser_tx(t)))
        check(state.tip()["hash"] == good.hex() and not state.utxo.get((funding, 0))
              and (key.root, 0) in state.spent_pqh_pairs, "valid sibling accepted")
        state = ChainState(d).load()
        check(state.tip()["hash"] == good.hex() and (key.root, 0) in state.spent_pqh_pairs,
              "confirmed leaf survives restart")
        alt = accept(block(parent, b"alternative"))
        best = accept(block(alt, b"alternative"))
        state = ChainState(d).load()
        check(state.tip()["hash"] == best.hex() and state.utxo.get((funding, 0))
              and not state.spent_pqh_pairs and state.spent_registry.is_spent(key.root, 0),
              "longer branch restores UTXO and preserves local leaf record after restart")
