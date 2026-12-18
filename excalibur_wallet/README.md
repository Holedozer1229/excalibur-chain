# Excalibur Wallet

A P2P ledger wallet for the Excalibur fork — real keys, real chain,
real signatures. No demos, no simulated balances. Broadcast is a
separate, explicit, per-tx decision (`wallet broadcast --yes`).

- **Keys:** BIP39-style 12/24-word mnemonic, AES-256-CTR + HMAC
  encrypted at rest (600,000-iteration PBKDF2). The mnemonic is shown
  once at creation and never again. Shamir's Secret Sharing (k-of-n)
  seed backup via `wallet split` / `wallet restore --shares`. Restore
  secrets are entered through a hidden prompt, not command-line arguments.
  A valid BIP39 checksum detects some mistakes; it does not prove that
  the phrase came from strong randomness. Do not use patterned phrases.
- **Ledger:** RPC balance and UTXO listings require the node's complete,
  consensus-validated UTXO set. Sends use only that live view and refuse
  to sign when it is unavailable. The local `chain.jsonl` scan is an
  unvalidated diagnostic view; verified lightledger snapshots are
  checkpoint-bound and may be stale. P2P header sync (`ledger sync
  --via p2p`) walks back from a peer with header PoW + Merkle checks.
- **Aetherion QAI light ledger:** `checkpoint verify` checks the
  QAI-audited Trifold checkpoint attestations actually mined in the
  chain (Dr. Time lineage genesis ← 25344 ← 25351 ← 43750). If an
  attestation cannot be verified from real chain data, the wallet
  falls back to full local verification and says so.
- **URUU:** read-only view of the live zkSync Era contract
  `0x5B6C9d85465Cc6FFe84039183872239657D90208` (100,000,000 supply).
  No keys, no signing, no bridge execution.
- **Frostgate:** 3-of-5 FROST threshold vault (Aethergate Rust code,
  RFC 9591). Dealerless DKG, threshold signing, Taproot key-path
  spends. Testnet-only. The wallet shells out to the real Rust
  binary — the FROST math is never re-implemented in Python.
- **Send:** build + sign + verify locally under the full
  spend-and-sign protocol. **Broadcast** is a separate, explicit step
  (`wallet broadcast --file F --network fork|bitcoin --yes`): it
  re-checks the already-built tx (replay, local re-validation,
  inputs still unspent, mempool acceptance) before submitting, and
  only on your explicit `--yes` for that exact broadcast. Fork txs go
  to the fork node only; Bitcoin txs go to a Bitcoin Core node only.
- **Infancy security** (`wallet security`): replay (structural —
  fork locks are not Bitcoin scripts), eclipse (tip agreement across
  2+ sources before a P2P sync trusts a tip), 51%/reorg (payments
  settle at 6 confirmations, coinbase at 100), double-spend
  (pre-broadcast unspent check + mempool verification, no RBF).

## Install

Pure stdlib, Python 3.10+. No pip packages.

```sh
./excalibur --help
# Windows:
excalibur.bat --help
# or:
python3 -m excalibur_wallet --help
```

Default datadir: `~/workspace/excalibur-wallet-data` (override with
`--datadir` or `EXCAL_WALLET_DIR`). The passphrase comes from a 0600
file (`--passphrase-file`) or an interactive prompt — never from a
command-line argument.

## Commands

```
wallet create [--words 12|24]        new encrypted wallet (mnemonic shown once)
wallet restore                       restore from words (hidden prompt)
wallet restore --shares              restore from hidden SSS share input
wallet address [--index N]           show a receive address
wallet receive                       fresh receive address
wallet info                          summary (kind, indices, PQH, Frostgate)
wallet balance [--via rpc|local|snapshot]
wallet utxos [--lock HEX]            list UTXOs
wallet history [--limit N]
wallet send --to LOCK --amount AMT [--save FILE]  build+sign+verify (saves the tx for broadcast)
wallet broadcast --file FILE|--tx HEX --network fork|bitcoin --yes [--dry-run]  submit a built+verified tx
wallet confirmations --txid HEX --network fork|bitcoin  confirmations + settled?
wallet security [--peers HOST:PORT,...]  infancy security report
wallet locks                         lock types + activation at tip
wallet split --threshold K --shares N  Shamir-split the seed
wallet import-node --wallet FILE [--keyfile F]
wallet htlc create --secret HEX --claim-pubkey HEX --refund-pubkey HEX --timeout H
wallet htlc claim --utxo TXID:VOUT --dest LOCK --secret HEX [--fee N]
wallet htlc refund --utxo TXID:VOUT --dest LOCK [--fee N]
wallet qhtlc create --secret HEX --claim-root HEX --refund-root HEX --timeout H
wallet qhtlc claim|refund --utxo TXID:VOUT --dest LOCK [--fee N]
wallet pqh address                   Trifold-root PQH and staged PQH2 locks
wallet pqh spend --utxo TXID:VOUT --dest LOCK [--fee N] --yes
wallet knot lock|spend ...           TEST-CHAIN ONLY (KNOT staged, not activated)
ledger sync [--via rpc|local|p2p] [--wallet] [--peer HOST:PORT]
ledger tip
checkpoint verify [--file CHECKPOINT.json]
uruu info                            live URUU contract (name/symbol/supply)
uruu balance --address 0x...
frostgate init [--dir D] [--operators 5] [--threshold 3]
frostgate address [--dir D] [--network testnet|regtest|mainnet]
frostgate status [--dir D]
frostgate sign --message HEX32 [--signers 1,2,3]
frostgate spend --prev-txid T --prev-vout N --prev-value S --dest ADDR [--fee N]
node status                          fork node RPC + P2P status
```

Amounts: integer swords, or decimal EXCAL (`1.5` = 150,000,000 swords).
For `wallet restore --shares`, enter the required space-separated share
hex strings at the hidden prompt. Do not put mnemonics or shares in
command arguments; they can be retained in shell history or process lists.
Locks are hex: `00…` PKH, `ff` OPEN, `02…` legacy PQH, `07…` PQH2,
`03…` HTLC, `04…` QHTLC, `05…` BRIDGE. `06…` KNOT is staged.

## What each source means

| Source | What it proves |
|---|---|
| `live node RPC` | current tip + indexed UTXOs from your own fork node |
| `local chain scan` | full read-only replay of `chain.jsonl` (slow first run, cached) |
| `verified light snapshot` | lightledger overlay: SHA-256 + Merkle roots verified; fork-created UTXOs only |
| `P2P sync` | headers from a peer, PoW + Merkle verified; full tx validation stays the node's job |

## Honestly still open / blocked

- **Broadcast needs a node.** Fork broadcast submits to the fork
  node RPC (127.0.0.1:9432) — the node must be up. Bitcoin broadcast
  submits to a Bitcoin Core RPC (default 127.0.0.1:8332) and needs
  credentials: `EXCAL_BTC_RPC_USER` / `EXCAL_BTC_RPC_PASSWORD`, or
  `--btc-rpc-config <0600 bitcoin.conf>`. The wallet builds fork txs
  only — a Bitcoin broadcast takes a raw Bitcoin tx (`--tx HEX`),
  e.g. a BTC HTLC leg built elsewhere, and refuses fork txs on that
  path (replay protection). Every broadcast needs `--yes`, is logged
  to `broadcast_log.jsonl` (txid/network/height only), and is
  verified in the mempool after submit.
- **KNOT (0x06) staged, not activated** (proposed height 100,000).
  The wallet refuses KNOT outputs on the live fork; `wallet knot`
  builds test-chain-only txs validated at height 100,000.
- **PQH2 (0x07) staged, not active** (height 100,000). It commits to
  the full SHA-256 digest of the Trifold root instead of legacy PQH's
  160-bit HASH160 output. Do not fund PQH2 until all network nodes have
  upgraded and activation is coordinated; existing PQH outputs remain
  unchanged and spendable under their original rules.
- **Snapshot coverage:** lightledger snapshots cover fork-created
  UTXOs only — the Bitcoin snapshot base (block 968698) is not built
  on this VM.
- **URUU anchor leg:** the lightledger anchor contract is not
  deployed (needs Lux's deployer key + gas); checkpoints carry
  `uruu.contract = null`. The wormhole burn/claim path (EXCAL ↔ URUU)
  is designed in the wallet but not executed — no burn, no claim,
  no invented URUU balance.
- **P2P seeds:** `seeds.json` is empty on this VM, so `ledger sync
  --via p2p` defaults to the local node at 127.0.0.1:9433; pass
  `--peer` for a real seed. The tunnel-proxy dial path is unproven.
- **Frostgate:** testnet-only. The vault controls no existing address
  (not the EXCAL miner key, not any BTC mainnet address). The
  coordinator is trusted for liveness; `frost-secp256k1-tr` was
  outside the NCC audit scope of the FROST core. Local rehearsal
  keeps all 5 operator files on one machine; production splits them
  across 5 operator machines.
- **PyInstaller one-file executables** (Windows/Linux/macOS via
  GitHub releases) are not built yet — the package is pure stdlib and
  ready for it, but no binary has been produced.
- **Derivation is HMAC-SHA512, not BIP32** (documented in
  `excalibur_wallet/keys.py`). Addresses are stable for this wallet
  but are not BIP32/BIP44 addresses and will not match other wallets.

## Tests

```sh
python3 test_excalibur_wallet.py
```

Unit tests run on a synthetic chain (fake funding UTXOs validated
through the real `validate_tx`); live tests run against the real
fork chain, the live node RPC, the live zkSync Era contract, and the
real Frostgate Rust binary. Live tests skip (reported, not passed)
when the live service is unreachable.
