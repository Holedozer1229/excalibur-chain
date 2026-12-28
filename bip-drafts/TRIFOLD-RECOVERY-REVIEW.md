# Trifold recovery review

This patch is an EXCAL wallet-policy change and an unnumbered BIP draft correction. It does not change the Trifold witness, transaction validation, consensus, existing balances, or the experimental SHRINCS-inspired design.

## What the wallet change covers

- Wallet-owned CLI PQH and QHTLC signing after an explicit mnemonic or Shamir-seed restore is blocked.
- Wallet files with no signer provenance are treated as unclassified and cannot use wallet-owned Trifold signing. Reads, deterministic addresses and non-Trifold paths remain available. The read-only PQH address command warns against funding the lock.
- A newly generated wallet on its original storage continues using the existing persistent reservation code. A copied or rolled-back machine can carry an old “fresh” marker; that marker is not a freshness witness.
- This patch does not implement an independently durable reconciliation service and must not be used to unlock a restored signer. It does not cover every legacy GUI or external QHTLC claim-seed workflow.
- Before shipping this policy, decide how to support users with funds under unclassified wallet roots. Do not automatically re-enable those roots or recommend migrating funds without an authorized recovery path.

## Offline checks

```sh
python3 -m unittest discover -s tests -p 'test_trifold*state.py' -v
python3 -m unittest discover -s tests -p 'test_trifold_restore_policy.py' -v
python3 bip-drafts/verify_trifold_vectors.py -v
```

The public vector check covers 12 functional cases and intentionally excludes the reuse demonstration. It is a reference implementation check, not independent verification.

KNOT is an EXCAL-only lock excluded from the companion draft's proposal; its pre-activation vector expectation was corrected in the merged draft corrections. This patch does not change KNOT consensus or any existing vector.

## Before an upstream PR

- The draft is BSD-2-Clause in both the preamble and the copyright section (aligned in the merged draft corrections).
- Keep Trifold unnumbered, link its public discussion, and present a specific Bitcoin use case and independent evidence. Keep any SHRINCS-inspired two-path design in a separate experiment.
- Do not claim support for arbitrary stale snapshots, an external reservation authority, or production readiness. An upstream PR and BIP number are separate steps; only BIP editors assign numbers.
