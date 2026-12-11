# Q-LOCK V2 implementation status

**Branch:** `qlock-v2-spec`  
**State:** experimental reference implementation; not production-ready; not consensus-active.

## Implemented in this branch

- SHA-384 tagged hashing with protocol-domain separation.
- RFC 5869 HKDF-SHA-384 primitives.
- Canonical CompactSize and V2 transaction-message serialization.
- Fixed-width QHTLC2 descriptor parsing/serialization (182 bytes), network binding, distinct claim/recovery roots, and 48-byte output commitment.
- Fixed-width KNOT2 descriptor parsing/serialization (89 bytes), parameter validation, and 48-byte output commitment.
- Trifold2 Lamport OTS public/secret derivation, 384-bit message signing, ternary Merkle tree construction, signature encoding, and verification.
- Corrected Trifold2 HKDF-Extract to use the exact 32-byte genesis hash as the salt, matching the written protocol; added a direct-HMAC regression test.
- Added experimental SQLite-backed durable reservation: cross-process `BEGIN IMMEDIATE` serialization, `synchronous=FULL`, monotonic next-index state, burn-before-sign commit, root/network/capacity binding, private file permissions, deterministic connection closure, POSIX-only storage guard, and fail-closed errors.
- Added a contiguous-ledger integrity check: if burned rows do not exactly cover `[0, next_index)`, signing refuses to continue.
- Added tests for thread/process contention, restart recovery, abrupt process exit after reservation, failed signing, pool exhaustion, state identity mismatch, file permissions, and a corrupted/missing burn-record fail-closed case.
- A separate local Python 3.13 harness mirroring the reservation implementation passed 9 lifecycle checks (restart, crash-after-commit, thread/process uniqueness, failed signing, exhaustion, ledger corruption, root binding, and permissions). This is not a substitute for running the checked-in repository suite. The latest observed GitHub Actions run (#19, commit `682df33`) failed; the job reported no steps and its log artifact was unavailable, so the failure cause is unknown and CI remains unverified.
- Initial unit tests for serialization, descriptor round trips, domain separation, Trifold2 valid signatures, mutation rejection, and the exact HKDF salt.
- Added a branch-scoped GitHub Actions test workflow. The latest observed GitHub Actions run failed before reporting job steps or logs; CI remains unverified and no CI pass is claimed.

## Explicitly not implemented / not approved

- Production-grade anti-rollback protection for signer state. The design proposal is documented in `docs/security/QLOCK_V2_ANTI_ROLLBACK.md`; neither a hardware monotonic counter nor an independently witnessed append-only reservation authority has been selected, implemented, or tested. A restored/rolled-back database can still cause reuse.
- Integration into the wallet's actual signing path, backup/restore policy, state-file migration, and operational recovery procedures.
- V2 KNOT point-generation mapping from the full 256-bit `t_star` range. The commitment helper accepts canonical point bytes; it does not pretend the existing V1 128-bit point function is a V2 implementation.
- QHTLC2 witness parser, claim/recovery consensus validation, timeout/reorg state transitions, and chainstate integration.
- Full canonical transaction parser integration with EXCAL transaction and UTXO structures.
- Independently generated, checked-in known-answer vectors.
- Second independent implementation, differential/fuzz/property tests, and formal cryptographic review.

## Deployment boundary

Nothing in this branch is enabled by the default branch or existing nodes. Do not use this code to sign or lock production funds. The durable signer is experimental; database rollback, deletion, cloning, filesystem semantics, and hostile local modification remain outside its protection. Do not migrate balances, change wallet defaults, activate new opcodes/lock types, or merge into the default branch until all missing items are completed and independently reviewed.
