# EXCAL discussion drafts

The December 19, 2026 posts on bitcoindev describe three unnumbered proposals. The December 22 revisions update the draft specifications, examples and CADUCEUS helpers. EXCAL consensus rules are unchanged. No Bitcoin deployment, witness version or BIP number has been assigned.

| Draft | Discussion | What changed |
| --- | --- | --- |
| [Opcode-free hash locks](bip-opcode-free-hash-locks.mediawiki) | [Locks thread](https://groups.google.com/g/bitcoindev/c/4mX3bzvFmz4) | Excludes EXCAL KNOT from the proposed Bitcoin paths. Defines a candidate message and branch encoding, compares P2MR and corrects weight and activation language. |
| [Trifold](bip-trifold-signatures.mediawiki) | [Signature thread](https://groups.google.com/g/bitcoindev/c/TGe3OkGRcG0) | Requires trustworthy reservation state after a restore. Distinguishes codec limits from the proposed carrier and narrows security claims. |
| [CADUCEUS](bip-caduceus-capsules.mediawiki) | [Applications discussion](https://groups.google.com/g/bitcoindev/c/4mX3bzvFmz4) | Separates the source message from the full envelope digest. A destination change requires new authorization. |

## Reproduce offline

From the repository root with Python 3.12 and the standard library, run

```sh
python3 -B bip-drafts/verify_vectors.py
python3 -B -m unittest discover -s tests -p test_trifold_lockbox_state.py
```

The first command returns a nonzero exit code on a mismatch. The optional path argument selects an EXCAL source directory. Use the same revision for the examples and the Python modules.

- The original negative KNOT case used height 51,569 and gave 15/16 results against the public code. The fixture now uses 44,519. The verifier also requires acceptance at 44,520 using the same bytes. It runs the 16 cases under each network setting. This tests the code threshold only. Historical activation requires confirmation against deployed releases and blocks.
- Of the 13 Trifold entries, 12 are conformance checks. The additional reuse illustration is informational. Signing uses public test seeds and temporary directories. The recovery policy example models a refusal to invoke a signer when external state is missing or inconsistent. The tests also exercise shared-file locking and interrupted signing. These checks do not provide a rollback-resistant allocator.
- The six [unsigned digest examples](bitcoin-sighash.json) use a single synthetic transaction. OP_16 is a serialization placeholder. The examples do not validate complete Bitcoin spends.
- Two legacy CADUCEUS fixtures test structure. The [signed example](caduceus-bip322.json) exercises a BIP 322 simple P2WPKH proof for the specified challenge. Outpoint labels are synthetic. The proof checker is limited to this test format. Applications need an independently trusted source script and chain view.

All examples are disposable. Never fund their outputs or use their test keys for assets.
