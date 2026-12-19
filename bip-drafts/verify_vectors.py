#!/usr/bin/env python3
"""Re-verify test-vectors.json against the EXCAL reference validator.
Usage: python3 verify_vectors.py [path-to-excalibur-public]
Defaults to ~/workspace/excalibur-public. Exit 0 iff all vectors match."""
import sys, os, json, hashlib
repo = sys.argv[1] if len(sys.argv) > 1 else os.path.expanduser("~/workspace/excalibur-public")
sys.path.insert(0, repo)
import txscript as tx
data = json.load(open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "test-vectors.json")))
fails = 0
for v in data["consensus_lock_vectors"]:
    raw = bytes.fromhex(v["spend_tx_hex"]); lock = bytes.fromhex(v["lock_hex"])
    prev = bytes.fromhex(v["prev_txid_internal_hex"])
    spent = set()
    if v["name"] == "pqh-spent-leaf-replay":
        root = bytes.fromhex(v["witness_hex"])[:32]
        idx = int.from_bytes(bytes.fromhex(v["witness_hex"])[33:36], "big")
        spent = {(root, idx)}
    utxo = {(prev, 0): [(v["input_value_sats"], lock, False, 0)]}
    ok, reason, _ = tx.validate_tx(raw, utxo, v["height"], spent_pairs=spent)
    got = "accept" if ok else "reject"
    status = "OK " if got == v["expected"] else "FAIL"
    if got != v["expected"]: fails += 1
    print(f"{status} {v['name']}: expected {v['expected']}, got {got} ({reason})")
print(f"{len(data['consensus_lock_vectors'])-fails}/{len(data['consensus_lock_vectors'])} consensus vectors verified")
sys.exit(1 if fails else 0)
