# EXCAL discussion drafts

Unnumbered discussion drafts. No Bitcoin deployment, witness version or
BIP number has been assigned, and no audit or security proof is claimed.
Testing is local to the author's implementation.

December 28, 2026 revision: after bitcoin/bips PRs #2441/#2442 were
closed by the editor as premature (mailing-list discussion first,
iterate near-final), the drafts were corrected in this repository only.
Nothing was commented, reopened or pushed to bitcoin/bips. Changes:
PKH/HTLC Schnorr types cut (PQH + QHTLC only, full-width roots, CLTV
refund semantics, dispatch table and cheap-checks-first validation,
sighash tag `HashLock/Sighash`); Trifold frozen as a distinct Bitcoin
profile (no PATTERN, height-bound leaf seeds, pair-hash leaf
compression, tagged hashes, h 1..10, witness 16420+64h bytes) with a
standalone verifier and new vectors. EXCAL legacy encodings/vectors are
kept separate and labelled legacy. The published EXCAL code's
KNOT_ACTIVATION=44520 disagrees with the reported live activation
51570; that discrepancy is disclosed in the drafts, not asserted away.

| Draft | Discussion | What it defines |
| --- | --- | --- |
| [Opcode-free hash locks](bip-opcode-free-hash-locks.mediawiki) | [Locks thread](https://groups.google.com/g/bitcoindev/c/4mX3bzvFmz4) | PQH + QHTLC fixed formats under a future witness version; honest P2MR/BIP-360 comparison (~1% byte saving, verifier simplicity is the only claim). |
| [Trifold](bip-trifold-signatures.mediawiki) | [Signature thread](https://groups.google.com/g/bitcoindev/c/TGe3OkGRcG0) | Stateful hash-based signatures, Bitcoin profile; dominated on size vs XMSS/SLH-DSA/SHRINCS, niche is verifier simplicity. Single-device, no static-seed restore. |
| [CADUCEUS](bip-caduceus-capsules.mediawiki) | [Applications discussion](https://groups.google.com/g/bitcoindev/c/4mX3bzvFmz4) | Separates the source message from the full envelope digest. A destination change requires new authorization. |

## Reproduce offline

From the repository root with Python 3 and the standard library:

```sh
python3 -B bip-drafts/verify_trifold_vectors.py
python3 -B bip-drafts/verify_vectors.py
```

Both return nonzero on mismatch. Expected results (December 28, 2026):

- Trifold Bitcoin profile: 16/16 vector cases
  ([bitcoin-trifold-vectors.json](bitcoin-trifold-vectors.json),
  regenerated from the public test seed by
  [bitcoin_trifold.py](bitcoin_trifold.py)), plus fail-closed restore,
  counter persistence, shard exhaustion and MAC-tamper refusal.
  EXCAL legacy Trifold: 12/12 conformance cases
  ([trifold-test-vectors.json](trifold-test-vectors.json), labelled
  legacy; the reuse illustration is informational and excluded).
- Bitcoin sighash: 3/3 unsigned digest cases, PQH/QHTLC only
  ([bitcoin-sighash.json](bitcoin-sighash.json); OP_16 is a
  serialization placeholder, never fund). Spending checks: 13/13
  (valid/invalid per branch, refund timeout boundary, cut/unknown
  type rejects).
- EXCAL legacy locks: 16/16 under each network setting, checking the
  published-code KNOT threshold 44519/44520 only. The live fork's KNOT
  activation is reported as 51570; the discrepancy with the published
  code (44520) is disclosed, not resolved or asserted here.
- CADUCEUS: 2/2 structural cases plus the BIP 322 P2WPKH proof.

All examples are disposable. Never fund their outputs or use their
test keys for assets.
