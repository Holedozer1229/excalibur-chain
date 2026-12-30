# The Provenance Anchor

*Bitcoin argues. EXCAL timestamps.*

EXCAL is the public notary chain for Bitcoin's quantum transition: headline
blocks commit a public **Anchor Record** — EXCAL height and hash, Bitcoin tip,
SHA-256 of the live post-quantum BIP drafts, Satoshi Exposure Counter reading,
Quantum Canary status, swap-lot status — timestamped in a hash-only chain
anyone can replay. Priority by replay, not by press release.

## Verify in 60 seconds

```bash
python3 verify_anchor.py <height> --chain chain.jsonl [--anchor anchor.json]
```

Stdlib only. Canonical prev-link replay (orphans excluded), strict AuxPoW
OP_RETURN commitment check at/after activation height 71,261, draft-hash
cross-check against the Anchor Record. PASS/FAIL per line.

Badge text: `[![Provenance Anchor](https://img.shields.io/badge/Provenance%20Anchor-verify%20in%2060s-orange)](docs/PROVENANCE_ANCHOR.md)`

## Honest limits

Anchor proves timestamp/provenance, NOT correctness, security, or identity.
Single implementation, no independent audit. No BIP number claimed; editors
assign after discussion. No security proof claimed. KNOT bearer-reveal
front-running, Trifold 16,804-byte stateful witness, and the BIP-360 P2MR
comparison (~1% overhead) are disclosed in `bip-drafts/ultimate-proposal.mediawiki`.

## Launch announcement (exact text — post only after strict AuxPoW
71,261 monitor PASS and founder approval)

---
Introducing the Provenance Anchor.

Every EXCAL headline block now commits a public Anchor Record: EXCAL height and hash, Bitcoin tip, hashes of our live post-quantum BIP drafts, the Satoshi Exposure Counter reading, and Quantum Canary status — timestamped in a hash-only chain anyone can replay.

Bitcoin argues. EXCAL timestamps.

Verify it yourself in 60 seconds with one stdlib script. No account, no trust, no token sale. Priority by replay, not by press release.
— Travis Dale Jones, Founder, AetherionEXCALibur
---
