# EXCAL Fork Consensus Specification

**Status:** implementation-pinned specification of the fork rules in this
checkout, not a claim of independent protocol review. The normative behavior
is defined by `genesis_fork.py`, `txscript.py`, and `chainstate.py`; an
implementation that differs from these rules is incompatible. The DAA vectors
in [`tests/fixtures/fork_daa_vectors.json`](../tests/fixtures/fork_daa_vectors.json)
are shared conformance cases for the node validator, genealogy verifier, and
Stratum helper. Those implementations are all Python; the vectors are not
evidence of a separate-language implementation.

This specification covers the `fork` network only. Heights below are EXCAL
heights unless explicitly identified as Bitcoin heights. It describes current
code behavior, including legacy behavior and local node policy; it does not
establish which chain tip is globally canonical.

## 1. Chain identity and units

- The fork's block 0 is anchored to the Bitcoin mainnet header at height
  968,698. The anchor fields are embedded in `genesis_fork.py` and
  `genealogy_verify.py`.
- The smallest unit is one sword; `1 EXCAL = 100,000,000` swords.
- The subsidy starts at 50 EXCAL and is right-shifted once every 210,000
  blocks. Transaction values and fees are integer swords.
- The configured fork DAA uses a 60-block window and 60-second target spacing.
  The minimum compact target is `0x1f000100`.
- AuxPoW is enabled at height 23,785. Lock activations are listed in section 5.

## 2. Block and proof-of-work validation

### 2.1 Header and linkage

A header serializes as 80 bytes: version, previous-block hash, Merkle root,
timestamp, compact target, and nonce. The integer fields are little-endian;
hashes are kept in the node's internal byte order. The child header's `prev`
must equal the hash of its parent.

For a self-mined block, the validator computes SHA256d of the serialized
header, interprets the digest as a big-endian integer, and requires it to be
less than or equal to the target decoded from `bits`. Retarget outputs are
encoded using the repository's compact-target conversion and blocks must carry
the exact required `bits`, subject to the inherited-bits grace rule in section
3.

### 2.2 Timestamps

- A block timestamp must not be less than its parent's timestamp.
- If 11 ancestor timestamps are available, the block timestamp must be
  strictly greater than their median. The full-history node has this context;
  a caller that supplies incomplete history can cause this check to be skipped.
- A timestamp more than 7,200 seconds ahead of the validating machine's
  `time.time()` is rejected. This is a wall-clock acceptance check, not a
  globally deterministic timestamp rule; clock differences can affect nodes
  near the boundary.

### 2.3 Coinbase and transaction commitment

The header Merkle root must equal the Merkle root of the block's transaction
IDs. The first transaction must have a null prevout and its coinbase
scriptSig's first push must be the block's `bits` encoded as little-endian
uint32. The validator does not require a BIP34 height push.

The coinbase value must equal the subsidy plus validated transaction fees.
Coinbase outputs are not passed through the ordinary output-lock checks in
`validate_tx`; the node's coinbase builders use PKH or OPEN after Lockbox
activation, but that builder convention is not an output-lock consensus check
in the current validator.

### 2.4 AuxPoW

At and above height 23,785 a block may supply an AuxPoW attachment. The
validator:

1. validates the child block as usual except for the child's own PoW check;
2. requires an 80-byte parent header whose SHA256d hash meets the child's
   target;
3. verifies the parent coinbase transaction against the parent header's
   Merkle root using the supplied branch; and
4. requires a merged-mining commitment naming the exact child header hash,
   with tree size 1 and nonce 0.

The parent chain's target, consensus, and canonicality are not verified. An
AuxPoW proof demonstrates work meeting this child target only.

## 3. Difficulty adjustment

Let `h` be the candidate EXCAL height, `W = 60`, `S = 60`, and
`T = W * S = 3,600` seconds. `target(bits)` is the compact target decoder in
`genesis_fork.py`. The minimum target is `target(0x1f000100)`.

### 3.1 Activation and boundary behavior

- For `h < 60`, required bits are `0x1f000100`.
- For `60 <= h < 74`, required bits remain `0x1f000100`.
- For `74 <= h < 29,700`, the 60-block retarget calculation below is applied
  at every block.
- For `h >= 29,700`, a height not divisible by 60 inherits the parent's bits.
  A height divisible by 60 applies the retarget calculation below.
- Independently of the era above, the block validator accepts the parent's
  bits at any non-boundary height when they differ from the calculated bits.
  This inherited-bits grace path is part of the accepted consensus behavior.
  Stratum deliberately mines with inherited bits off-boundary.

### 3.2 Single-window adjustment

At a retarget, let `first` be the ancestor at `h - 60`, `last` the ancestor at
`h - 1`, and `span = last.time - first.time`. If `span <= 0`, set it to 1.
Clamp it to `[900, 14,400]`, then calculate:

```text
new_target = floor(target(last.bits) * span / 3,600)
new_target = min(new_target, target(0x1f000100))
```

Convert `new_target` to compact bits by the validator's `target_to_bits`
routine.

### 3.3 Four-window cumulative clamp

When the ancestor at `h - 240` is present, also calculate
`long_span = last.time - ancestor[h - 240].time`. If it is non-positive, set
it to 1. Clamp it to `[3,600, 57,600]`, and calculate:

```text
long_target = floor(target(last.bits) * long_span / 14,400)
long_target = min(long_target, target(0x1f000100))
long_bits = target_to_bits(long_target)
adjusted_long_target = target(long_bits)
ratio = floor(adjusted_long_target * 100 / target(last.bits))
```

If `ratio > 400` or `ratio < 25`, the validator returns the compact encoding
of:

```text
min(int(sqrt(target(last.bits) * adjusted_long_target)),
    target(0x1f000100))
```

The current Python validator uses binary64 `** 0.5` followed by `int`, not an
integer square-root routine. Implementations must match the pinned vector
outputs; replacing this arithmetic with a different rounding rule is a
consensus change and must not be done silently.

If the ratio is within the inclusive range `[25, 400]`, or the four-window
ancestor is unavailable, the single-window result is used. The production
node retains four DAA windows of context.

### 3.4 DAA conformance vectors

Run `python -m unittest tests.test_fork_daa_vectors`. The fixture covers the
warmup, DAA activation, pre-boundary retarget, cumulative-clamp branch, and
post-boundary parent-bits rule. The cumulative vector intentionally produces
different results with and without the four-window clamp. Tests compare
`genesis_fork.required_bits`, `genealogy_verify.expected_bits`, and
`stratum_fork.required_bits`, and verify that Stratum refresh retains the
four-window context required by the cumulative clamp. They do not prove
compatibility with unimplemented non-Python nodes.

## 4. Transactions and UTXO rules

Transactions use the legacy wire format parsed by `txscript.parse_tx`.
Consensus validation requires version 1, at least one input and output,
locktime 0, no trailing bytes, no duplicate inputs in a transaction, and no
duplicate transaction IDs in a block. Inputs must reference existing,
unspent UTXOs. Coinbase outputs require 100 blocks of maturity.

Input signatures commit using the repository's legacy `SIGHASH_ALL`
construction where specified below. Transaction outputs may not exceed
21,000,000 EXCAL individually or in aggregate. Outputs must not exceed inputs;
the difference is the fee. Outputs below 546 swords are rejected as dust,
except outputs using the legacy OP_TRUE script. Transactions are applied in
block order, so a later transaction may spend an earlier transaction's output
in the same block.

The validator requires a chain-wide spent-leaf set when validating a block.
For Trifold spends, `(root, leaf_index)` is one-time across PQH, PQH2, and
QHTLC inputs. Reusing the same pair in a transaction, block, or active chain
is rejected.

## 5. Lock encodings and spend rules

Lock type is determined by the exact scriptPubKey length and leading byte.
Unknown forms are rejected for ordinary transaction inputs and outputs.
The lock activation height controls both ordinary outputs and spends unless
otherwise noted.

| Lock | ScriptPubKey | Activation | Spend authorization |
| --- | --- | ---: | --- |
| PKH | `00 || HASH160(pubkey)` (21 bytes) | 0 | Compressed 33-byte or uncompressed 65-byte public key, 64-byte ECDSA signature, and trailing `01` SIGHASH_ALL; scriptSig is 98 or 130 bytes. |
| OPEN | `ff` (1 byte) | 0 | Empty scriptSig; anyone may spend. |
| PQH | `02 || HASH160(root)` (21 bytes) | 25,212 | Trifold witness; `HASH160(root)` must match the lock and the signature must verify the transaction's SIGHASH_ALL digest. |
| HTLC | `03 || HASH160(descriptor)` (21 bytes) | 36,010 | ECDSA claim or refund as defined below. |
| BRIDGE | `05 || x_coordinate` (33 bytes) | 39,200 | PKH-shaped ECDSA witness; presented key's x-coordinate must match the lock. |
| QHTLC | `04 || HASH160(descriptor)` (21 bytes) | 40,040 | Trifold claim or refund as defined below. |
| KNOT | `06 || HASH160(descriptor)` (21 bytes) | 44,520 | 16-byte secret parameter plus 40-byte descriptor; recomputed deterministic knot commitment must match. |
| PQH2 | `07 || SHA256(root)` (33 bytes) | 100,000 configured | Trifold witness with a full-width root commitment. This is a future configured activation at the current recorded chain tip. |

Fork Lockbox activation is height 0. Legacy 35-byte P2PK outputs and the
one-byte OP_TRUE output are not allowed in ordinary transaction outputs after
that activation, but existing legacy UTXOs remain spendable. P2PK uses the
limited legacy signature evaluator; this is not general Bitcoin Script.
Legacy OP_TRUE spends, like OPEN spends, require an empty scriptSig.

The current validator does not apply the ordinary output-lock filter to
coinbase outputs. The table therefore specifies ordinary transaction outputs
and spends, not every output a malformed or custom coinbase could create.

### 5.1 Trifold witness

The Trifold witness encoding is:

```text
root[32] || tree_height[u8] || leaf_index[3-byte big-endian] ||
256 * signature_item[32] ||
256 * public_pair[32 || 32] ||
tree_height * authentication_pair[32 || 32]
```

Height is 1 through 15 and the index must be less than `3 ** height`. The
encoded size is `24,612 + 64 * tree_height` bytes. Validation delegates
signature semantics to `txpq.trifold_verify`; this specification does not
claim a formal security proof or post-quantum security level.

### 5.2 HTLC

The 102-byte descriptor is:

```text
secret_hash[32] || claim_pubkey[33] || refund_pubkey[33] ||
timeout_height[4-byte big-endian]
```

The lock is `03 || HASH160(descriptor)`. Claim witness is
`01 || claim_pubkey[33] || signature[64] || 01 || secret[32] || descriptor`,
exactly 233 bytes. Refund witness is
`02 || refund_pubkey[33] || signature[64] || 01 || descriptor`, exactly 201
bytes. A claim requires `SHA256(secret) == secret_hash`; a refund requires
candidate block height greater than or equal to `timeout_height`. The
descriptor must hash to the output lock. The transaction locktime remains 0.

### 5.3 QHTLC

The 100-byte descriptor is:

```text
secret_hash[32] || claim_root[32] || refund_root[32] ||
timeout_height[4-byte big-endian]
```

The lock is `04 || HASH160(descriptor)`. Claim witness is
`01 || Trifold_witness || secret[32] || descriptor`; refund witness is
`02 || Trifold_witness || descriptor`. The descriptor must hash to the lock,
claim and refund roots must differ, and the witness root must match the
selected path. A claim requires `SHA256(secret) == secret_hash`; a refund is
valid only at or after the descriptor timeout. The Trifold leaf is subject to
the chain-wide one-time-leaf rule.

### 5.4 KNOT

The descriptor is 40 bytes: `p[1] || q[1] || N[2-byte big-endian] ||
epsilon_u32[4-byte big-endian] || commitment[32]`. `p` and `q` are 1..255
and coprime; `N` is 1..1000; `epsilon_u32` is 1..2^32-1. The witness is
`t_star[16-byte big-endian] || descriptor[40]`. Validation recomputes the
commitment using `knot_math`'s fixed-point integer arithmetic and checks the
descriptor hash. There is one spend path and no timeout/refund path.

## 6. Special height rule

At height 50,000, a valid block must contain at least one output of exactly
1 EXCAL locked to `fusion_pqh_lock()` in `txscript.py`. This is a
height-specific consensus rule in the current validator.

## 7. Snapshot, fork choice, and trust boundaries

### 7.1 Bitcoin UTXO snapshot

The optional fork snapshot files are expected under `fork_balances/`, notably
`snapshot_968698.dat`, its metadata, and `activation.json`. They are absent
from this checkout. Without them, `ChainState` explicitly builds its UTXO
state from EXCAL fork blocks only. This checkout therefore does not establish
that Bitcoin balances at block 968,698 were imported or mirrored.

If snapshot files are supplied, the node checks the data hash against
metadata, optionally checks an activation configuration, and requires the
activation block's coinbase scriptSig to push the configured snapshot hash.
That proves that the block commits to those bytes, not that the snapshot
correctly represents Bitcoin's UTXO set. The activation height and hash are
loaded from local files rather than fixed in `validate_block`; nodes with
different or absent files can therefore use different UTXO bases or acceptance
rules. Independent snapshot construction and agreement on its hash and
activation are prerequisites for treating it as consensus state.

### 7.2 Header verifier limits

`genealogy_verify.py` checks the supplied header history, PoW, DAA, and
AuxPoW attachments. It does not validate transaction scripts, transaction
ordering, UTXO transitions, or snapshot correctness. When RPC is unavailable,
its highest-height-record fallback is not greatest-chainwork fork choice.
Neither it nor a passing vector proves global canonicality.

### 7.3 Reorganization guard is local policy

The node's fork-choice code accumulates work from each child target and picks
the tip with the greatest recorded work. `ChainState.submit_block` also has a
node-local guard: it refuses an active-chain reorganization deeper than 100
blocks unless the local active tip timestamp is more than `2 * 100 * 60`
seconds behind that machine's wall clock. This guard is not in block
consensus validation, and its stale-tip exception depends on local clock and
local active-chain state. Nodes can consequently disagree about whether to
activate a heavier branch. Do not present this as a deterministic consensus
finality rule or a substitute for independent network security.

## 8. Security and implementation caveats

The lock encodings and Trifold verification behavior above are code facts, not
an independent audit. PQH and QHTLC use 160-bit HASH160 commitments; PQH2 is
configured for a 256-bit SHA-256 root commitment at height 100,000. These
widths alone do not prove the security of Trifold or establish a quantum
security level. The protocol is experimental, the Python implementations are
not independent language implementations, and snapshot/reorg behavior has the
trust boundaries stated above.
