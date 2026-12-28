#!/usr/bin/env python3
"""Run offline draft examples. Usage: python3 bip-drafts/verify_vectors.py [repo]"""
import argparse
import copy
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("repo", nargs="?", type=Path, default=REPO)
    REPO = parser.parse_args().repo.resolve()
sys.path[:0] = [str(HERE), str(REPO)]

import bitcoin_examples as examples
import bitcoin_trifold as btrifold
import caduceus as cap
import genesis_fork as network
import trifold_lockbox as tri
import txpq
import txscript as tx


def read(name):
    return json.loads((HERE / name).read_text(encoding="utf-8"))


def validate_lock(vector, height):
    prev = bytes.fromhex(vector["prev_txid_internal_hex"])
    lock = bytes.fromhex(vector["lock_hex"])
    spent = set()
    if vector["name"] == "pqh-spent-leaf-replay":
        root, sig = txpq.decode_witness(bytes.fromhex(vector["witness_hex"]))
        spent.add((root, sig["index"]))
    utxo = {(prev, 0): [(vector["input_value_sats"], lock, False, 0)]}
    raw = bytes.fromhex(vector["spend_tx_hex"])
    ok, reason, _ = tx.validate_tx(raw, utxo, height, spent_pairs=spent)
    return ("accept" if ok else "reject"), reason


def restore_example(snapshot, authority, invoke_signer):
    """Policy illustration only. The authority and writer lease are assumed inputs.

    A real signer must additionally reserve atomically against a trusted allocator.
    This example refuses stale data and never treats a local scan as authority.
    """
    if (not isinstance(authority, dict) or authority.get("exclusive") is not True
            or authority.get("complete") is not True):
        raise RuntimeError("unreconciled restore")
    for record in (snapshot, authority.get("checkpoint")):
        if (not isinstance(record, dict) or not isinstance(record.get("root"), str)
                or not record["root"] or type(record.get("height")) is not int
                or not 1 <= record["height"] <= 10
                or type(record.get("next_index")) is not int
                or not 0 <= record["next_index"] < 3 ** record["height"]):
            raise RuntimeError("unreconciled restore")
    if snapshot != authority["checkpoint"]:
        raise RuntimeError("unreconciled restore")
    return invoke_signer()


class DraftChecks(unittest.TestCase):
    def test_restore_policy_example(self):
        # The callback is a spy. This does not test a live allocator or a fallback key.
        invoke = Mock()
        old = {"root": "test-root", "height": 1, "next_index": 0}
        now = dict(old, next_index=1)
        source = {"exclusive": True, "complete": True, "checkpoint": now}
        exhausted = dict(now, next_index=3)
        for snapshot, evidence in [(old, None), (old, source),
                                   (None, dict(source, checkpoint=None)),
                                   (exhausted, dict(source, checkpoint=exhausted)),
                                   (now, dict(source, exclusive=False)),
                                   (now, dict(source, complete=False)),
                                   (dict(now, root="other"), source)]:
            with self.assertRaisesRegex(RuntimeError, "unreconciled"):
                restore_example(snapshot, evidence, invoke)
        invoke.assert_not_called()
        restore_example(now, source, invoke)
        invoke.assert_called_once_with()

    def test_excal_locks_and_knot_boundary(self):
        vectors = read("test-vectors.json")["consensus_lock_vectors"]
        named = {v["name"]: v for v in vectors}
        self.assertEqual(len(vectors), 16)
        self.assertEqual(len(named), 16)
        before = named["knot-pre-activation"]
        self.assertEqual(before["height"], 44519)
        self.assertEqual(before["spend_tx_hex"], named["knot-valid"]["spend_tx_hex"])
        for v in vectors:
            witness = bytes.fromhex(v["witness_hex"])
            self.assertEqual(v["witness_len"], len(witness))
            self.assertEqual(v["witness_sha256"], examples.sha(witness).hex())
            parsed = tx.parse_tx(bytes.fromhex(v["spend_tx_hex"]))
            self.assertEqual(parsed["vin"][0]["script"], witness)
        original = next(k for k, v in network.NETWORKS.items() if v is network.network())
        self.addCleanup(network.use_network, original)
        for mode in ("mainnet", "testnet", "fork"):
            network.use_network(mode)
            # Published master code says 44520. The live fork's KNOT
            # activation is reported as 51570; that discrepancy is
            # disclosed in the drafts and NOT resolved/asserted here.
            # This checks the published-code threshold only.
            self.assertEqual(network.knot_activation(), 44520)
            for v in vectors:
                result, reason = validate_lock(v, v["height"])
                self.assertEqual(result, v["expected"], (mode, v["name"], reason))
                self.assertEqual(reason, v["validator_reason"], (mode, v["name"]))
            self.assertEqual(validate_lock(before, 44520), ("accept", "ok"))
            print(f"{mode}: 16/16 EXCAL legacy results; published-code KNOT boundary 44519/44520 (live activation reported 51570 - discrepancy disclosed, not asserted)", flush=True)

    def test_trifold(self):
        vectors = read("trifold-test-vectors.json")["vectors"]
        cases = {v["name"]: v for v in vectors}
        self.assertEqual(len(vectors), 13)
        self.assertEqual(len(cases), 13)
        cases.pop("leaf_reuse_leakage")  # Informational only.
        valid = bytes.fromhex(cases["sign_height1_leaf0"]["witness_hex"])
        with tempfile.TemporaryDirectory() as tmp:
            for h in (1, 6):
                fixture = cases.pop(f"keygen_height{h}")
                key = tri.TrifoldKey(bytes.fromhex(fixture["seed_hex"]), h, state_dir=tmp)
                self.assertEqual(key.root.hex(), fixture["root_hex"])
                self.assertEqual(key.capacity, fixture["capacity"])
                for i in range(1 if h == 1 else 2):
                    v = cases.pop(f"sign_height{h}_leaf{i}")
                    msg = bytes.fromhex(v["message_hex"])
                    wire = txpq.encode_witness(key.root, key.sign(msg), h)
                    self.assertEqual(examples.sha(wire).hex(), v["witness_sha256"])
                    self.assertEqual(len(wire), v["witness_len"])
                    if "witness_hex" in v:
                        self.assertEqual(wire.hex(), v["witness_hex"])
                    root, sig = txpq.decode_witness(wire)
                    self.assertEqual(root.hex(), v["root_hex"])
                    self.assertEqual(sig["index"], v["index"])
                    self.assertTrue(txpq.trifold_verify(root, msg, sig))
        for name in ("invalid_wrong_message", "invalid_corrupted_path"):
            v = cases.pop(name)
            wire = bytes.fromhex(v["witness_hex"]) if "witness_hex" in v else valid
            root, sig = txpq.decode_witness(wire)
            self.assertEqual(root.hex(), v["root_hex"])
            self.assertFalse(txpq.trifold_verify(root, bytes.fromhex(v["message_hex"]), sig))
        malformed = {
            "invalid_index_out_of_range": valid[:33] + (3).to_bytes(3, "big") + valid[36:],
            "invalid_truncated": valid[:-1],
            "invalid_trailing_byte": valid + b"\x00",
            "invalid_height_zero": valid[:32] + b"\x00" + valid[33:],
            "invalid_height_16": valid[:32] + b"\x10" + valid[33:],
        }
        for label, wire in malformed.items():
            self.assertTrue(cases.pop(label)["decode_rejected"])
            with self.assertRaises(ValueError, msg=label):
                txpq.decode_witness(wire)
        self.assertFalse(cases)
        print("Trifold EXCAL legacy: 12/12 conformance cases. Informational example excluded.", flush=True)

    def test_interrupted_reservation_on_shared_store(self):
        # Two instances with one authoritative state file, not a rollback-proof service.
        with tempfile.TemporaryDirectory() as tmp:
            seed = examples.sha(b"DISPOSABLE interruption case only")
            first = tri.TrifoldKey(seed, 1, state_dir=tmp)
            other = tri.TrifoldKey(seed, 1, state_dir=tmp)
            with patch.object(first, "_sign_reserved", side_effect=RuntimeError("stop")):
                with self.assertRaisesRegex(RuntimeError, "stop"):
                    first.sign(b"interrupted")
            self.assertEqual(other.sign(b"second device")["index"], 1)
            self.assertEqual(first.sign(b"last leaf")["index"], 2)
            with self.assertRaisesRegex(RuntimeError, "exhausted"):
                other.sign(b"refuse")

    def test_bitcoin_digest_examples(self):
        fixture = read("bitcoin-sighash.json")
        raw = bytes.fromhex(fixture["base_tx"])
        spent = fixture["spent"]
        covered = set()
        for v in fixture["cases"]:
            i, path = v["input_index"], v["path"]
            desc = bytes.fromhex(v["descriptor"])
            got = examples.signing_example(raw, spent, i, desc, path)
            self.assertEqual(got, v["expected"], v["name"])
            self.assertEqual(len(bytes.fromhex(got["preimage"])), 208)
            covered.add((desc[0], path))
            changed = copy.deepcopy(spent)
            changed[(i + 1) % len(spent)]["sats"] += 1
            other = examples.signing_example(raw, changed, i, desc, path)
            self.assertNotEqual(other["message"], got["message"])
            with self.assertRaises(ValueError):
                examples.signing_example(raw, spent, i, desc, 3)
            with self.assertRaises(ValueError):
                examples.signing_example(raw, spent, i, b"\x06" + bytes(40), path)
            # Cut types: PKH 0x00 and HTLC 0x03 are rejected outright.
            for cut in (b"\x00" + bytes(20), b"\x03" + bytes(102)):
                with self.assertRaises(ValueError):
                    examples.signing_example(raw, spent, i, cut, 0)
        self.assertEqual(covered, {(2, 0), (4, 1), (4, 2)})
        self.assertEqual(len(fixture["cases"]), 3)
        print("Bitcoin draft: 3/3 signing messages PQH/QHTLC-only (unsigned fixtures)", flush=True)

    def test_weight(self):
        payload = btrifold.witness_len(6)  # 16420 + 64*6, Bitcoin profile
        weight = payload + len(examples.ser_varint(payload)) + 1 + 4 * 41
        self.assertEqual((payload, weight), (16804, 16972))
        self.assertEqual((1000000 // payload, 4000000 // payload, 4000000 // weight),
                         (59, 238, 235))


    def test_bitcoin_spending_checks(self):
        """PQH/QHTLC valid+invalid per branch, CLTV timeout boundary."""
        import struct as _st
        def raw_tx(locktime, seq=0xfffffffe):
            return (_st.pack("<I", 2) + b"\x01" + bytes(32) + _st.pack("<I", 0)
                    + b"\x00" + _st.pack("<I", seq) + b"\x01"
                    + _st.pack("<Q", 90000) + b"\x16\x00\x14" + bytes(20)
                    + _st.pack("<I", locktime))
        def message(desc, path, locktime, seq=0xfffffffe):
            spent = [{"sats": 100000,
                      "script_pubkey": (examples.TEST_PREFIX
                                        + examples.sha(desc)).hex()}]
            got = examples.signing_example(raw_tx(locktime, seq), spent, 0,
                                           desc, path)
            return bytes.fromhex(got["message"])
        checks = []
        with tempfile.TemporaryDirectory() as tmp:
            pqh_signer = btrifold.TrifoldSigner(
                examples.sha(b"PQH spend test seed"), 1, f"{tmp}/pqh.json",
                allow_new=True)
            claim_signer = btrifold.TrifoldSigner(
                examples.sha(b"claim spend test seed"), 1, f"{tmp}/c.json",
                allow_new=True)
            refund_signer = btrifold.TrifoldSigner(
                examples.sha(b"refund spend test seed"), 1, f"{tmp}/r.json",
                allow_new=True)
            secret = examples.sha(b"spend test secret")
            timeout = 800000
            pqh_desc = examples.pqh_descriptor(pqh_signer.root, 1)
            q_desc = examples.qhtlc_descriptor(
                examples.sha(secret), claim_signer.root, 1,
                refund_signer.root, 1, timeout)
            pqh_prog, q_prog = examples.sha(pqh_desc), examples.sha(q_desc)
            # PQH valid, then corrupted sibling invalid (same leaf/wire).
            m = message(pqh_desc, 0, 0)
            wire = pqh_signer.sign(m)
            checks.append(examples.validate_spend(pqh_prog, [wire], m, 0,
                                                  0xffffffff)[0])
            bad = bytearray(wire); bad[36 + 256 * 32] ^= 1
            checks.append(not examples.validate_spend(
                pqh_prog, [bytes(bad)], m, 0, 0xffffffff)[0])
            # Claim at/after timeout still valid (post-timeout race);
            # wrong secret invalid.
            m = message(q_desc, 1, timeout)
            wire = claim_signer.sign(m)
            checks.append(examples.validate_spend(
                q_prog, [q_desc, secret, wire], m, timeout, 0xfffffffe)[0])
            checks.append(not examples.validate_spend(
                q_prog, [q_desc, bytes(32), wire], m, timeout,
                0xfffffffe)[0])
            # Refund boundary: locktime == timeout valid.
            m = message(q_desc, 2, timeout)
            wire = refund_signer.sign(m)
            checks.append(examples.validate_spend(
                q_prog, [q_desc, wire], m, timeout, 0xfffffffe)[0])
            # Refund early: locktime == timeout-1 invalid.
            m = message(q_desc, 2, timeout - 1)
            wire = refund_signer.sign(m)
            checks.append(not examples.validate_spend(
                q_prog, [q_desc, wire], m, timeout - 1, 0xfffffffe)[0])
            # Refund with sequence disabling locktime invalid.
            m = message(q_desc, 2, timeout, seq=0xffffffff)
            wire = refund_signer.sign(m)
            checks.append(not examples.validate_spend(
                q_prog, [q_desc, wire], m, timeout, 0xffffffff)[0])
            # Descriptor-level rejects: same root, timeout >= 500M,
            # cut/unknown types, wrong program.
            for fn in (lambda: examples.qhtlc_descriptor(
                           examples.sha(secret), claim_signer.root, 1,
                           claim_signer.root, 1, timeout),
                       lambda: examples.qhtlc_descriptor(
                           examples.sha(secret), claim_signer.root, 1,
                           refund_signer.root, 1, 500_000_000),
                       lambda: examples.parse_descriptor(b"\x00" + bytes(20)),
                       lambda: examples.parse_descriptor(b"\x03" + bytes(102)),
                       lambda: examples.parse_descriptor(b"\x06" + bytes(40))):
                try:
                    fn(); checks.append(False)
                except ValueError:
                    checks.append(True)
            m = message(pqh_desc, 0, 0)
            checks.append(not examples.validate_spend(
                bytes(32), [wire], m, 0, 0xffffffff)[0])
        self.assertTrue(all(checks), checks)
        print(f"Bitcoin spending checks: {sum(checks)}/{len(checks)} "
              "(PQH, claim, refund boundary/early/sequence, rejects)",
              flush=True)

    def test_capsules(self):
        cases = read("test-vectors.json")["caduceus_vectors"]
        self.assertEqual(len(cases), 2)
        for v in cases:
            c = v["capsule"]
            ok, errors = cap.validate_capsule(c)
            self.assertEqual(ok, v["expected"] == "accept", errors)
            if ok:
                self.assertEqual(cap.canonical_bytes(c).hex(), v["canonical_bytes_hex"])
                self.assertEqual(cap.capsule_digest(c), v["capsule_digest"])
                self.assertFalse(cap.validate_capsule(dict(c, extra=True))[0])
                raw = cap.canonical_bytes(c)
                self.assertEqual(cap.parse_capsule(raw), c)
                with self.assertRaisesRegex(ValueError, "duplicate"):
                    cap.parse_capsule(b'{"version":"1",' + raw[1:])
                bad = copy.deepcopy(c)
                bad["networks"]["extra"] = 1
                self.assertFalse(cap.validate_capsule(bad)[0])
        print("CADUCEUS: 2/2 structural cases", flush=True)

    def test_bip322(self):
        v = read("caduceus-bip322.json")
        c = v["capsule"]
        self.assertTrue(cap.validate_capsule(c)[0])
        challenge = bytes.fromhex(v["expected_script_pubkey"])
        sig = c["signatures"]["source_chain"]
        msg = cap.signing_bytes(c)
        self.assertEqual(msg.hex(), v["message_hex"])
        self.assertEqual(cap.capsule_digest(c), v["capsule_digest"])
        self.assertEqual(examples.virtual_transactions(msg, challenge), v["expected"])
        self.assertTrue(examples.check_simple(msg, challenge, sig))
        self.assertFalse(examples.check_simple(msg, b"\x00\x14" + bytes(20), sig))
        self.assertEqual(cap.signing_bytes(dict(c, signatures={})), msg)
        other = cap.retunnel(c, "new_destination")
        self.assertEqual(other["signatures"], {})
        self.assertEqual(other["state"], c["state"])
        self.assertFalse(cap.validate_capsule(other)[0])
        with self.assertRaises(ValueError):
            cap.relay_emit(other)
        self.assertFalse(examples.check_simple(cap.signing_bytes(other), challenge, sig))
        self.assertEqual(c["signatures"]["source_chain"], sig)
        print("CADUCEUS: BIP 322 P2WPKH proof matched. Changed destination rejected.", flush=True)


if __name__ == "__main__":
    unittest.main(argv=[sys.argv[0]], verbosity=2)
