# Proof-First EXCAL Lab

Start with reproducible checks, not a wallet or real funds. This lab uses a
private, disposable tEXCAL chain on your machine. It does not connect to
Bitcoin, the EXCAL fork network, or other testnet nodes.

## Requirements

- Python 3.10 or later
- A checkout of this repository

No Bitcoin wallet, seed phrase, API key, or package installation is required.

## 1. Run the fixed-lock regression tests

From the repository root:

```sh
python -m unittest tests.test_chainstate_spent_registry tests.test_pqh2_lock tests.test_trifold_lockbox_state
```

These tests exercise local consensus and one-time-leaf checks. They are
regression tests, not an independent cryptographic audit. A platform-specific
test may report as skipped.

## 2. Mine one block on a fresh local tEXCAL chain

### Windows PowerShell

```powershell
$testDir = Join-Path $env:TEMP ("excal-proof-" + [guid]::NewGuid().ToString("N"))
python .\excalibur.py --network testnet --max-blocks 1 --no-rpc --p2p-port 0 --pace 0 --datadir $testDir
```

### macOS or Linux

```sh
test_dir="$(mktemp -d)"
python3 excalibur.py --network testnet --max-blocks 1 --no-rpc --p2p-port 0 --pace 0 --datadir "$test_dir"
```

Success includes a `block 1:` line and a final `mined 1 blocks` line. The
command creates a local `wallet.json` containing a generated test miner key
inside the data directory. Do not reuse that key or data directory for mainnet
funds. Keep the directory private or remove it when finished.

This proves only that the local testnet node initialized and mined a block. It
does not test transactions, swaps, peer connectivity, the live EXCAL chain, or
the safety of funds.

## Full-chain genealogy verification

`genealogy_verify.py` needs the fork's `chain.jsonl` history. That file is
ignored by Git and is not included in a fresh checkout; the much smaller
`genealogy_checkpoint.json` is not a substitute for the full history. Obtain
the chain data from a source you can assess or sync it yourself, then run:

```sh
python genealogy_verify.py
```

The verifier checks the supplied header history and cross-checks the Bitcoin
anchor against a public endpoint. A failed anchor comparison is a verifier
failure; if the endpoint is unavailable, the result is explicitly partial.
When the local fork RPC is available, the verifier follows that node's active
tip—not a consensus view from independent peers. Without RPC, it falls back
to the highest-height record in the file, not the greatest-chainwork branch.
Neither mode proves global network canonicality. The embedded 25,344/25,351
vectors compare recorded header hashes only; they do not verify Trifold
signatures. The script checks headers, proof of work, difficulty transitions,
and AuxPoW attachments; it does not validate transactions, UTXO transitions,
or all consensus behavior. The verifier writes
`genealogy_checkpoint.json` in the current directory unless
`EXCAL_CHECKPOINT_FILE` points elsewhere.

## UTXO snapshot and reorganization boundaries

The optional Bitcoin block-968,698 UTXO snapshot is not present in this
checkout. Without it, `ChainState` builds the UTXO set from EXCAL fork blocks
only; no Bitcoin-balance mirror is established here. If snapshot files are
provided, the node checks their hash against local metadata and can require
the activation block's coinbase to commit to that hash. That commitment does
not prove that the snapshot correctly represents Bitcoin's UTXO set. Snapshot
activation height and hash are loaded from local files rather than fixed in
`validate_block`, so nodes with different configuration can use different
UTXO bases and acceptance rules.

The node also has a 100-block deep-reorganization guard with an exception
based on the local active tip's timestamp and local wall clock. It is enforced
by `ChainState`, not block consensus validation. It can cause nodes with
different clocks or active-chain state to disagree about activating a heavier
branch; it is not a deterministic finality rule.

See the [implementation-pinned consensus specification](CONSENSUS_SPEC.md)
for exact lock encodings, DAA behavior, AuxPoW checks, and additional limits.

## What the code can and cannot say about quantum security

The implementation is hash-only in Trifold spend verification: it derives
Lamport one-time secrets with SHA-256, hashes a 256-bit message digest, and
authenticates leaves through a ternary Merkle tree built with SHA-256. The
pattern constant is public and contributes no secret entropy. These are
implementation facts, not a proof that Trifold is secure.

There are material limits in the deployed lock encodings:

- PQH commits to a Trifold root with 160-bit HASH160. QHTLC commits to its
  descriptor with the same 160-bit hash. Under an idealized generic quantum
  preimage search, a 160-bit output offers about 2^80 queries—not a 128-bit
  post-quantum margin.
- The underlying Trifold tree uses 256-bit SHA-256 outputs. Generic quantum
  collision algorithms have roughly 2^85 query complexity for a 256-bit
  output, with large memory requirements. This is a primitive-level estimate,
  not a security reduction or a complete attack estimate for Trifold.
- PQH2 uses a full-width SHA-256 root commitment but is staged, not active.
  That wider commitment does not by itself establish the security of the
  Trifold signature scheme or its Merkle tree.
- Lamport leaves are one-time. Reusing a leaf can expose enough secret
  material to undermine signatures. Persistent counters and spent-leaf
  tracking mitigate reuse operationally; they do not replace a security proof.

No independent cryptographic review or formal security proof for Trifold was
found in this repository. Do not describe the current PQH/QHTLC implementation
as proven quantum-safe or use it to protect production funds on that basis.

## What this lab does not claim

Trifold/PQH is experimental and has not received independent cryptographic
review. A passing test suite or successful local block is not evidence that
the live chain is secure or that EXCAL is suitable for production funds.
Never import Bitcoin keys to try this lab.
