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
- Added an experimental 3-of-4 witnessed allocator in `qlock_v2/quorum.py`: four separately persisted Ed25519 witness identities, per-witness SQLite checkpoint locks, witness-side parsing and enforcement of genesis/root/capacity/allocator ID, independently recomputed reservation-record hashes, SHA-384 hash-linked checkpoints, durable reservation proposals, idempotent exact-request recovery, a process-wide POSIX `flock` allocator lock, and fail-closed 3-signature receipt verification that also pins allocator ID and recomputes the reservation-record hash. `QuorumTrifold2Signer` verifies the witness certificate before using a Trifold2 leaf. This is a local reference implementation; no independent witness service has been deployed.
- A separate local Python 3.13 harness mirroring the reservation implementation passed 9 lifecycle checks (restart, crash-after-commit, thread/process uniqueness, failed signing, exhaustion, ledger corruption, root binding, and permissions). This is not a substitute for running the checked-in repository suite. The latest observed GitHub Actions run (#19, commit `682df33`) failed; the job reported no steps and its log artifact was unavailable, so the failure cause is unknown and CI remains unverified.
- Initial unit tests for serialization, descriptor round trips, domain separation, Trifold2 valid signatures, mutation rejection, and the exact HKDF salt.
- Added `tests/qlock_v2/test_quorum.py` for allocator rollback, cloned-allocator split brain, lost-response exact retry, concurrent reservations (16 requests / 8 threads and 12 requests across 6 processes), one-witness outage, partial-quorum recovery, idempotency misuse, insufficient/tampered certificates, and Trifold2 signer integration. These 14 tests are authored but have NOT been executed in this environment. The workflow exists only on `qlock-v2-spec`; it is absent from `master`, so GitHub Actions will not trigger it for branch pushes until the workflow is installed on the default branch or the repository's CI bootstrap is otherwise enabled. No GitHub Actions run or status check was returned; CI remains unverified. Earlier observed Actions runs #21–#23 failed before reporting job steps; cause unknown.

## Explicitly not implemented / not approved

- Production-grade anti-rollback protection. The new allocator is a test/reference model, not a deployed multi-operator service. The safety argument assumes at most one Byzantine witness and three honest witnesses whose durable stores and private keys are independently administered and not rolled back or cloned. The implementation does not protect a witness whose own database/key is restored, cloned, or compromised; it has no witness catch-up protocol after a missed checkpoint, network transport/authentication, key rotation/recovery procedure, independent checkpoint gossip, or external operational audit. A 3-of-4 certificate is not proof against collusion or correlated administrative failure.
- Integration into the wallet's actual signing path, backup/restore policy, state-file migration, and operational recovery procedures. `QuorumTrifold2Signer` is an experimental client adapter only; no production wallet path calls it.
- V2 KNOT point-generation mapping from the full 256-bit `t_star` range. The commitment helper accepts canonical point bytes; it does not pretend the existing V1 128-bit point function is a V2 implementation.
- QHTLC2 witness parser, claim/recovery consensus validation, timeout/reorg state transitions, and chainstate integration.
- Full canonical transaction parser integration with EXCAL transaction and UTXO structures.
- Independently generated, checked-in known-answer vectors.
- Independent witness deployment, second independent implementation, differential/fuzz/property tests, formal cryptographic review, and adversarial tests executed on the checked-in suite.

## Deployment boundary

Nothing in this branch is enabled by the default branch or existing nodes. Do not use this code to sign or lock production funds. The durable signer is experimental; database rollback, deletion, cloning, filesystem semantics, and hostile local modification remain outside its protection. Do not migrate balances, change wallet defaults, activate new opcodes/lock types, or merge into the default branch until all missing items are completed and independently reviewed.
