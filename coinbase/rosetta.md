# EXCAL Rosetta synthetic conformance

E-08 remains **NOT VERIFIED**. This is an isolated exercise of EXCAL validation and Rosetta message formats. The old JSON configurations are historical proposals. Both configured networks remain offline. No release, listing, external validation or production service is implied.

## Reproduce from the project root

Use Python 3.12 in a clean temporary checkout. Neither command requires an existing wallet.

```sh
python skynet_autonomous_node.py --rosetta-selftest
python excal_wallet.py --rosetta-selftest
python -m PyInstaller -y AetherionEXCAL-AutonomousNode.spec
python -m PyInstaller -y AetherionEXCAL.spec
dist/AetherionEXCAL-AutonomousNode --rosetta-selftest
dist/AetherionEXCAL --rosetta-selftest
```

For the separate HTTP schema check, install jsonschema and obtain [api.json from Mesh v1.4.13](https://github.com/coinbase/mesh-specifications/blob/v1.4.13/api.json). The runner checks its SHA-256 before use.

```sh
python coinbase/tests/check_synthetic.py api.json http.json
```

For interactive testing use either entry point with only `--rosetta-synthetic`. It listens on 127.0.0.1 port 18087 until interrupted. Do not expose or proxy this development server. For example, in a second shell run

```sh
curl -sS -H 'Content-Type: application/json' -d '{"network_identifier":{"blockchain":"excal","network":"synthetic"}}' http://127.0.0.1:18087/network/status
```

## Coverage and boundaries

* Network list, options and status describe only excal/synthetic. TEXCAL amounts use eight decimals and integer strings.
* POST /block and /block/transaction expose two deterministic fixture records with synthetic hashes and timestamps. The initial reward has native height zero. The transfer uses a mature height context of 60002. There are no intervening fixture records. The validator receives an artificial subsidy. Native transaction identifiers come from txscript.
* POST /account/balance and /account/coins expose three fixture scripts as script-prefixed hex. Balances include immature rewards. Coins represent unspent outputs without a spendability guarantee. Inputs debit the full amount. Outputs credit recipients. Their difference is the fee. No separate fee debit occurs.
* POST /mempool and /mempool/transaction use fixture state. The in-process test rolls back and replays the spend. The interactive server starts with an empty pool.
* POST /construction/{derive,preprocess,metadata,payloads,combine,parse,hash} exercises compressed PKH with one fixed, already replayed transfer. The static test key is public and must never receive funds. No user keys are accepted for signing. POST /construction/submit always refuses. Trifold is tested inside EXCAL validation only. NFT and bridge construction are unsupported.
* SkyNetClient peer responses and the vault module are replaced in the self-test. Peer discovery logic runs without starting network workers. No synchronization or real partition result is claimed.
* A separate ChainState test uses a disposable directory, testnet genesis, easy proof of work, activation at height one and the native 100-block maturity interval. It disables legacy chain-file import in that process. It solves each candidate and calls submit_block directly without a mempool. No production parameters are written. The competing branch test distinguishes active leaves from durable signing history.
* OpenAPI checks use Draft 4 structural validation of selected request and response bodies. They do not establish protocol semantics or official CLI conformance.

Still required are independently verified chain identity and release builds, canonical live indexing and reorg reconciliation, spendable coin selection, reviewed signing vectors and authorization coverage, controlled submission on a dedicated test network, real peer convergence, official CLI checks and independent review. Bitcoin Core submitblock is a separate target.
