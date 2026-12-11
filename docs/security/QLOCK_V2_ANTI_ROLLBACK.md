# Q-LOCK V2 signer anti-rollback design

**Status:** experimental reference implementation exists on `qlock-v2-spec`; tests are authored but not yet executed. Not deployed, independently audited, or approved for funds.  
**Scope:** wallet-side Trifold2 one-time-leaf allocation. This document does not change consensus, transaction formats, signatures, or existing EXCAL balances.

## 1. Security invariant

For each tuple

`(network_genesis, trifold_root, tree_capacity)`

a leaf index may be allocated at most once across every process, host, restored backup, and signer clone that can access the corresponding signing key.

A reservation must become irreversible in the anti-rollback authority before the signer derives or emits a Lamport signature for that leaf. If the authority is unavailable or its state cannot be authenticated, signing stops. Skipping a leaf is acceptable; reusing one is not.

The SQLite ledger in `qlock_v2/durable.py` is a local crash-consistency mechanism only. It is not an anti-rollback authority. Restoring an old database, cloning it, replacing it, or rolling back a VM snapshot can restore an old `next_index`; the current code cannot detect every such event.

## 2. Candidate A — hardware monotonic counter

A supported single-host deployment could bind one hardware-backed monotonic NV counter to each signer identity (network genesis, Trifold root, capacity).

Reservation sequence:

1. Validate the signer identity and the hardware counter's provisioned identity.
2. Atomically increment the hardware counter.
3. Derive the leaf index from the returned counter value using a documented, fixed zero/one-based convention.
4. Persist a local receipt/cache containing the counter identity, returned value, signer identity, and allocation metadata.
5. Only after the increment succeeds, derive and emit the one-time signature.
6. If any later step fails, leave that index permanently consumed.

A crash after step 2 wastes an index but does not reuse it. A restored SQLite database cannot roll back the hardware counter; on restart, the signer must reconcile the local ledger against the hardware value and fail closed on any ambiguity.

Required engineering before adoption:

- Select and test an actual TPM/platform API and supported hardware; do not assume all TPMs expose a suitable counter.
- Specify provisioning, authorization, counter capacity/endurance, firmware/clear behavior, device replacement, and disaster recovery.
- Prove that the counter increment is atomic and non-decrementable under the stated attacker model.
- Bind the counter to the exact signer identity and prevent accidental reuse across roots or networks.
- Define exclusive ownership: a counter must not be reset, re-provisioned, or shared by an untrusted process.
- Treat loss, reset, replacement, or unreadable counter state as permanent signer retirement; never reconstruct a counter from the SQLite file or a backup.
- Test power loss at every boundary, including after hardware increment and before receipt persistence.

Limitations: a single hardware counter naturally protects one device, not multiple independent signing hosts. TPM counter support and endurance vary. This is not a portable implementation until a specific platform is selected and audited.

## 3. Candidate B — independent append-only reservation authority

For multi-host signing, use a separately administered reservation service as the sole allocator. The service must not share the signer host's backup, filesystem, cloud account, or snapshot rollback domain.

A request includes:

- protocol/domain identifier;
- network genesis hash;
- Trifold Merkle root;
- tree capacity;
- stable signer/key identifier;
- unique request ID (for idempotent retries).

The authority performs one atomic, durable append/sequence allocation and returns a verifiable receipt binding all request fields to the allocated leaf index and authority sequence. The signer verifies the receipt and its authority identity before signing. Retrying the same request ID returns the same receipt; a different request ID consumes a new index. A lost response may waste an index but must never cause reuse.

Minimum authority requirements:

- append-only, authenticated allocation records;
- atomic serialization across all clients and regions;
- durable commit before receipt issuance;
- independently witnessed or quorum-backed checkpoints so a restored authority database cannot silently roll back;
- authenticated, replay-resistant client requests and signed receipts;
- key/root/network/capacity binding and capacity exhaustion handling;
- independent operator and credential separation from the wallet host;
- documented availability, outage, compromise, key rotation, retention, and recovery policies;
- public or independently auditable verification of sequence continuity and checkpoint consistency.

A single remote database without independent witnesses is not sufficient: it can itself be restored or cloned. A quorum or transparency design must state its trust assumptions and demonstrate split-view/rollback detection. No service should be described as trustless merely because it is remote.

## 4. Required signer state machine

`UNPROVISIONED -> ACTIVE -> RETIRED`

- `UNPROVISIONED`: no signing; provision and verify the external authority identity.
- `ACTIVE`: reserve from exactly one configured authority; verify each receipt; sign only after a unique reservation is irrevocably committed.
- `RETIRED`: no further signing if authority identity changes, state is missing, a counter resets, receipts conflict, sequence continuity is ambiguous, capacity is exhausted, or the authority is unavailable beyond policy.

There is no automatic fallback from hardware/remote authority to SQLite, another authority, a restored backup, or an in-memory counter. Authority changes require a new Trifold root/key and a separately reviewed migration plan; never reuse the old one-time key under a fresh counter.

## 5. Threat model and mandatory tests

Test at minimum:

- concurrent reservations from threads, processes, and independent hosts;
- duplicate request IDs, lost responses, retries, and reordered responses;
- crash/power loss before and after authority commit, receipt delivery, local persistence, and signature emission;
- restoration of old signer database and full VM snapshot;
- cloned signer state on a second host;
- authority restart, failover, stale replica, split brain, and attempted rollback;
- receipt tampering, wrong genesis/root/capacity, replay, and forged authority identity;
- counter reset, device replacement, counter exhaustion, and authorization failure;
- pool exhaustion and all fail-closed paths.

The acceptance property is stronger than “all tests passed”: for every test trace, no two successful signature operations may use the same leaf index for the same one-time key. Lost allocations are permitted. A second independent implementation must verify receipts and reproduce the allocation history.

## 6. Release gate

Do not integrate this proposal into wallet signing until a concrete authority has been selected, implemented, independently reviewed, and tested against the complete threat model. The current SQLite signer remains experimental and must not handle funds. No consensus activation, wallet default change, balance migration, merge, or production signing is authorized by this design document.


## 7. Experimental client code (not an allocator)

The branch now includes `qlock_v2/authority.py`. It defines a canonical request binding the protocol, network genesis, Trifold root, capacity, signer ID, 32-byte idempotency request ID, and 48-byte message digest. It verifies an Ed25519-signed receipt against a pinned authority ID/public key before allowing Trifold2 signing. Authority outage, mismatched request context, or invalid signature fails closed; there is no SQLite fallback.

The caller is responsible for persisting the request ID before sending the request. An ambiguous timeout must be retried with the exact same request ID and digest. The allocator must return the identical receipt for an exact retry and reject reuse of a request ID with any changed field.

**Important limitation:** the current receipt includes an opaque checkpoint hash, but this client does not verify witness signatures, quorum certificates, checkpoint consistency proofs, or gossip. A valid Ed25519 signature proves only that the pinned authority signed the receipt. It does not prove the allocator is append-only or rollback resistant. The accompanying in-memory authority is test-only. No network service, persistent allocator, witness implementation, or wallet integration has been built.


## 8. Experimental 3-of-4 reference implementation

The branch contains `qlock_v2/quorum.py` and `tests/qlock_v2/test_quorum.py`.

The reference model pins an allocator scope consisting of network genesis, Trifold2 root, tree capacity, and allocator ID. Each of four witness stores has its own Ed25519 key and SQLite database. A checkpoint binds the allocator ID, monotonically increasing sequence, previous checkpoint hash, reservation record hash, full canonical reservation request, and leaf index. A witness commits its accepted checkpoint and signature to its own database before returning the signature. Exact retries return the same signature; a conflicting checkpoint at an already accepted sequence is refused.

The allocator serializes local processes with a POSIX file lock, durably records a reservation proposal before asking witnesses, and requires at least three distinct valid witness signatures before returning a usable receipt. If the response is lost, the caller retries the identical request ID and request fields. If fewer than three witnesses sign, the proposal remains pending and blocks different reservations; the exact request must be retried. This intentionally sacrifices availability rather than allowing a competing history to advance.

### Quorum safety assumptions

For two 3-of-4 quorums, the intersection contains at least two witnesses. If no more than one witness is Byzantine, at least one witness in the intersection is honest. Because an honest witness durably refuses to sign two different checkpoint hashes at the same sequence, two conflicting checkpoint histories cannot both obtain a quorum under those assumptions.

This is a conditional safety argument, not a trustless guarantee. It depends on:
- no more than one Byzantine witness;
- independent administration, credentials, private-key custody, backup and failure domains;
- honest witness databases not being restored, cloned, or rolled back;
- correct Ed25519 and SHA-384 implementations;
- durable SQLite/filesystem semantics on each witness host.

### Known limitations and required next gates

- No deployed network service or independent operators exist; current tests use local witness processes and SQLite files.
- Witnesses do not have a catch-up protocol for a checkpoint they missed. The remaining three can continue, but a recovered witness may remain permanently behind.
- The POSIX `flock` only serializes allocator processes sharing the same lock file. Split-brain allocator clones on separate hosts rely on the independent witness quorum.
- Witness database rollback, cloning, host compromise, key theft, collusion, and correlated administration are not solved by this prototype.
- No network authentication/transport, witness enrollment or key rotation, operator recovery, quorum membership change, public checkpoint gossip, or independent consistency monitor is implemented.
- The new test file covers allocator rollback, cloned-allocator split brain, lost-response retry, concurrent requests, one-witness outage, partial-quorum recovery, idempotency misuse, receipt tampering, and Trifold2 client integration. The checked-in tests have not yet been run; CI has not reported a run for the latest test commit.
- A second independent verifier, cross-host fault-injection environment, security review, and operational audit remain mandatory.

This implementation narrows the missing layer but does not establish production-grade anti-rollback or make the signer suitable for funds. Keep the allocator and `QuorumTrifold2Signer` experimental and disconnected from production wallets until every release gate is independently satisfied.


## 9. Receipt and witness scope hardening

The witness implementation now parses the checkpoint payload itself and checks the embedded allocator ID, sequence, previous checkpoint, canonical reservation request, network genesis, Trifold root, and capacity against its provisioned scope before signing. It independently recomputes the reservation-record hash. The receipt verifier independently recomputes that record hash and requires the expected allocator ID in addition to the exact request and three distinct pinned witness signatures. This closes a prior gap in which a witness could have signed an opaque allocator-supplied hash without validating the checkpoint's scope.

The quorum test file now contains 14 tests, including 16-way thread contention and 12 reservations across six separate processes. These are authored, not yet executed. The workflow file is currently present only on `qlock-v2-spec`; it is absent from `master`, so GitHub Actions will not trigger push runs for this branch until a workflow is present on the default branch. No change to `master` has been made to bootstrap CI. The workflow now installs a bounded `cryptography` dependency before running unittest discovery.
