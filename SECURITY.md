# Security Policy

## Reporting a vulnerability

Please report security issues privately — do not open a public issue for a
vulnerability that could put funds or keys at risk.

Use GitHub's private vulnerability reporting for this repository:
**Security tab → Report a vulnerability**
(https://github.com/Holedozer1229/excalibur-chain/security/advisories/new).

Include: what you found, how to reproduce it, and which component is affected
(node, wallet, self-serve swap kit, locks, or the offer page). Never include
private keys, seeds, or claim seeds in a report — nobody maintaining this
project will ever ask for them.

## Scope notes

- EXCAL locks (PKH/PQH/QHTLC/KNOT) are hash-based and have had no external
  code audit yet. Treat mainnet-value use accordingly.
- The BTC/EXCAL lots are hash-locked, counterparty-dependent exchanges, not
  trustless atomic swaps; the settlement order is disclosed on the offer page
  and in `self-serve/README.md`.
- Wallet testers should use the versioned release
  [v3.1.0](https://github.com/Holedozer1229/excalibur-chain/releases/tag/v3.1.0);
  chain snapshot releases are not wallet downloads.
