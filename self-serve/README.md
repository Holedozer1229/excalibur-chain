# Legacy BTC/EXCAL lots: new funding paused

**Do not send BTC or create a new funding transaction for these three lots.** This kit is documented here for people who already funded and for historical verification. Current availability is unknown; past confirmation does not establish current spendability.

**Settlement model:** These legacy lots are hash-locked, counterparty-dependent exchanges, not trustless atomic swaps. If the maker has claimed your BTC, that funding output can no longer be refunded. Claiming EXCAL requires both the secret revealed by the BTC claim and the claim seed delivered to you. If the EXCAL claim does not confirm in time, the maker may be able to recover the EXCAL at the lot’s fork timeout.

[Already funded? See claim and refund guidance.](#existing-funding-claim-or-refund)

## Public parameters (verify them yourself — do not trust this file alone)

Per lot, in `lots/1k.json`, `lots/1excal.json` and `lots/pilot001.json` (the scripts read them):

| Item | 1,000 EXCAL lot | 1 EXCAL lot | 0.001 EXCAL pilot lot |
|---|---|---|---|
| Funding txid | `4873ebb3…` (fork block 42899) | `449fb35d…` (fork block 42900) | `6ee1f5da…` (fork block 43571) |
| QHTLC lock | `04522033…` | `04584460…` | `04e1f59c…` |
| Secret hash (SHA256) | `d1baf924…` | `95d706ed…` | `59db7d74…` |
| Claim root | `91f33e7f…` | `1f4a1780…` | `1efd23e3…` |
| Refund root | `9471855e…` | `749c23e1…` | `66df77c5…` |
| EXCAL refund timeout | fork height 62898 | fork height 62899 | fork height 63557 |
| OP_RETURN tag | `EXCAL1K` | `EXCAL1` | `EXCALPILOT` |
| GitHub issue | #2 | #3 | #4 |

Shared: BTC claim key (Lux) `02e83113…`, BTC claim destination
`bc1qj37xg5qmyedwfe70cz0f385cxmf6642kcznjdg`, signal output 1,000 sats,
BTC HTLC timeout = the Bitcoin tip height when you build the funding
transaction + 144 blocks (~24h). The watcher currently checks only that
the parsed timeout is positive; it does NOT yet verify a minimum refund
window relative to the funding confirmation height. Treat that as an
open safety limitation and do not rely on the stated ~24h as a guaranteed
post-confirmation refund window.

## Existing funding: claim or refund

Use these steps only to resolve a transaction you already funded. First check the on-chain status of your actual BTC funding output and the EXCAL lot. If the maker has not spent your BTC output, check the timeout encoded in your own funding transaction. The legacy refund path is available only after that timeout and only while the output remains unspent.

If you need help, use the relevant lot thread: [lot #2](https://github.com/Holedozer1229/excalibur-chain/issues/2), [lot #3](https://github.com/Holedozer1229/excalibur-chain/issues/3), or [lot #4](https://github.com/Holedozer1229/excalibur-chain/issues/4). Do not share your wallet recovery phrase, private keys, delivery key, or decrypted claim seed.

### Check for your encrypted claim seed
The swap watcher sees the 1,000-sat signal and verifies your HTLC
before delivering anything: the posted witness script must hash to the
funded P2WSH output, the funding transaction must be confirmed (6+
confirmations) with its txid matching, and the maker key, secret hash,
timeout, and amount must match the lot (the 1 EXCAL lot takes exactly
1 BTC, the pilot exactly 0.001 BTC). It then publishes the EXCAL claim
seed **encrypted to your delivery pubkey** in
`claim-seeds/<lot>-<funding_txid>.json`. Only you can decrypt it (see
`decrypt_seed.py`). The raw seed is never published — that is what stops
anyone front-running your claim after the secret appears.

### Check whether the maker claimed your BTC
Lux spends your HTLC with the secret + his miner key. The secret is
then public in his claim transaction's witness (read it on
mempool.space). If Lux never claims, refund your BTC after your HTLC
timeout (your refund pubkey, `refund_tx_template` in `btc_htlc.py`).

### Claim EXCAL for the lot you already funded
```
python3 decrypt_seed.py --ciphertext claim-seeds/1k-<funding_txid>.json \
    --delivery-key delivery_key.txt
python3 taker_claim.py --secret <secret revealed by the maker’s BTC claim> \
    --claim-seed <from decrypt_seed.py> \
    --destination <your EXCAL LEGACY address, starting with 1...> [--lot 1k|1excal|pilot001]
```
**Your EXCAL destination must be a legacy address (1...).** The fork
accepts only its own opcode-free locks as outputs — a bc1q address is
not valid on the fork, and the script refuses it rather than building
an invalid claim. Use the legacy address for your key (same hash160 as
a Bitcoin legacy address).
`taker_claim.py` verifies the claim locally before printing the signed transaction. See your lot's support thread for the submission route. A signed claim is not a confirmation; check the fork for the resulting transaction.

- **Claim promptly if eligible.** The applicable EXCAL timeout is the one for your lot above, not a shared deadline.
- **Keep `delivery_key.txt` private.** It is needed to decrypt the claim seed. Do not accept substitute seeds offered by others.

## Files

- `taker_htlc.py` — legacy funding builder retained in the source; do not use it for these paused lots.
- `decrypt_seed.py` — decrypt the published claim seed (needs `pip install cryptography`).
- `taker_claim.py` — build + sign the EXCAL claim (needs the excalibur-chain repo modules).
- `deliver_seed.py` — Lux-side watcher: verify funding, publish the encrypted seed.
- `claim_btc.py` — Lux-side: claim the BTC HTLC (dry run unless `--sign-and-broadcast`).
- `claim-seeds/` — published encrypted seeds, one file per funding, named `<lot>-<funding_txid>.json`.
