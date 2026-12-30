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

## The 13-Word Prophecy Axiom

> "Whosoever pulls this sword from this stone and anvil shall be rightwise
> king born of all England." — The Excalibur Axiom

`sword legend pull magic kingdom artist stone destroy forget fire steel honey question`

SHA-256: `87da299f5969e0e38e85840ff13b9aef2044dbfcfed1295a6d042a3bcc6b9181`

Every forge begins with these words. The axiom is **public provenance and a
domain separator, NOT secret entropy**: published words carry zero secret
bits, and no lock is ever derived from them alone. Security comes from
private entropy held offline; the prophecy binds identity, branding, and
timestamp. `verify_anchor.py` recomputes the axiom hash on every run, and
Anchor Records carry it as `prophecy_axiom_sha256`.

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

## Legend announcement (exact text — post only after strict AuxPoW
71,261 monitor PASS and founder approval)

---
The sword is pulled.

"Whosoever pulls this sword from this stone and anvil shall be rightwise king born of all England."

The 13-Word Prophecy Axiom — sword legend pull magic kingdom artist stone destroy forget fire steel honey question — is now anchored in EXCAL's Provenance Anchor, hash 87da299f…b9181, verified by anyone in 60 seconds with one stdlib script.

Public prophecy, private entropy. Bitcoin argues. EXCAL timestamps.
— Travis Dale Jones, Founder, AetherionEXCALibur
---
