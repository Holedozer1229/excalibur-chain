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
- Initial unit tests for serialization, descriptor round trips, domain separation, Trifold2 valid signatures, mutation rejection, and the exact HKDF salt.
- Added a branch-scoped GitHub Actions test workflow. The first workflow run ended in failure before any job steps were reported; no test pass is claimed.

## Explicitly not implemented / not approved

- Durable, crash-safe, process-locked Trifold2 leaf reservation and signer-state migration.
- V2 KNOT point-generation mapping from the full 256-bit `t_star` range. The commitment helper accepts canonical point bytes; it does not pretend the existing V1 128-bit point function is a V2 implementation.
- QHTLC2 witness parser, claim/recovery consensus validation, timeout/reorg state transitions, and chainstate integration.
- Full canonical transaction parser integration with EXCAL transaction and UTXO structures.
- Independently generated, checked-in known-answer vectors.
- Second independent implementation, differential/fuzz/property tests, formal cryptographic review, and production wallet integration.

## Deployment boundary

Nothing in this branch is enabled by the default branch or existing nodes. Do not use this code to sign or lock production funds. Do not migrate balances, change wallet defaults, activate new opcodes/lock types, or merge into the default branch until all missing items are completed and independently reviewed.
