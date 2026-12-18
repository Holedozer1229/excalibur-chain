# EXCAL Exchange Listing Application Kit

**Status:** Internal draft for project-owner review; not submitted to any venue.
**Prepared:** 2026-12-18

This kit is a factual starting point for a spot-market application to XeggeX,
TradeOgre, or another venue. A venue's listing rules, availability, custody
requirements, fees, and identity-verification policy must be confirmed through
its official channels before applying. Do not describe a venue as non-KYC or
promise access without its current written confirmation.

## Draft project description

> Aetherion-Excalibur (EXCAL) is an experimental, independently operated
> Bitcoin-derived proof-of-work chain. Its fork history references Bitcoin
> block 968,698. The protocol uses fixed-format output locks instead of general
> purpose Bitcoin Script. Experimental PQH and QHTLC lock designs are
> unaudited; the project does not claim that they provide proven
> post-quantum security. The source code, consensus specification, and
> verification limitations are published in the project repository.

This text intentionally makes no claims about investment returns, market
price, exchange access, independent audit, or current network-wide hashpower.

## Public project references

- Source repository: <https://github.com/Holedozer1229/excalibur-chain>
- Project site: <https://holedozer1229.github.io/excalibur-chain/>
- Consensus specification: `docs/CONSENSUS_SPEC.md`
- Proof-first verification guide: `docs/PROOF_FIRST.md`
- Whitepaper: `docs/aetherion-excalibur-whitepaper.md`
- Public contact listed in the repository: `sphinxqasi@gmail.com`

Confirm that the listed contact address is monitored and approved for exchange
applications before sending this material.

## Technical facts and publication limits

| Field | Current repository evidence | Application handling |
| --- | --- | --- |
| Asset name / ticker | Aetherion-Excalibur / EXCAL | Use as the proposed display name and ticker; venue must approve ticker availability. |
| Asset type | Native coin on an independently operated Bitcoin-derived fork | Do not describe EXCAL as a Bitcoin token or an ERC-20 asset. |
| Fork reference | Bitcoin block 968,698 | State as a protocol-history reference, not proof of Bitcoin balance ownership. |
| Smallest unit | 1 EXCAL = 100,000,000 swords | Confirm wallet and exchange rounding behavior before integration. |
| Supply limit | Repository documentation states 21,000,000 EXCAL | Verify current issuance and circulating supply from a validated chain before application. |
| Current tip / supply | README contains a historical verification snapshot dated 2026-11-14 | Do not reuse as current. Obtain fresh, independently checked values and timestamp them. |
| Consensus and locks | Fork-specific rules in `docs/CONSENSUS_SPEC.md`; experimental PQH/QHTLC designs | Attach the exact implementation commit and disclose that no independent audit is claimed. |
| Node ports | `docs/SKYNET_NODE.md` documents fork P2P TCP 9433 and private RPC TCP 9432 | Do not expose unauthenticated RPC publicly. Confirm the venue's required node interface. |
| Explorer / API | Project site and repository docs are available | Confirm that an explorer and reliable public API currently show the canonical live tip before listing. |
| Deposits / withdrawals | No completed exchange integration is evidenced by this repository | Mark unsupported until the venue integration, address parsing, confirmations, reorg handling, and end-to-end tests pass. |
| Trading pair / market maker | Not specified | Agree on the pair, liquidity obligations, market-maker identity, and risk controls before submission. |

Repository documentation is not a substitute for live-node verification. In
particular, reported tip heights and supply figures are time-sensitive, and
the repository states that a fresh checkout does not include the full
`chain.jsonl` history needed for its reference verification flow.

## Draft cover email

**Subject:** EXCAL spot-market listing inquiry — Aetherion-Excalibur

Hello [official listing contact],

I am contacting you on behalf of the Aetherion-Excalibur project to ask about
your current process and technical requirements for evaluating EXCAL for a
spot-market listing.

EXCAL is the native coin of an experimental Bitcoin-derived proof-of-work
chain. The public source, implementation-pinned consensus specification, and
project documentation are linked above. The project is prepared to provide
current network data and a technical integration contact after the venue's
requirements and secure communication channel are confirmed.

The project does not represent the experimental PQH/QHTLC designs as audited
or proven quantum-safe, and makes no promise of price, returns, liquidity, or
listing approval. Please share your current application process, technical
integration checklist, fees, custody requirements, and applicable
identity-verification and legal-compliance requirements.

Regards,

[Authorized representative name]
[Role and organization, if applicable]
[Project email and secure contact method]

## Required before any application is sent

- Confirm the applicant is authorized to represent the project and approve
  the exact claims, contacts, and attachments.
- Re-run chain verification against a trusted, current data source. Record the
  commit, network identifier, genesis/fork hashes, observed tip, timestamp,
  issuance, and circulating-supply method.
- Reconcile the published network parameters and user-facing documentation.
  Supply, block timing, lock activation, address formats, ports, and chain
  identifiers must agree with the running implementation.
- Provide an independently reachable, monitored node and explorer/API if the
  venue requires them. Test uptime, peer connectivity, backups, upgrades, and
  incident response on the actual host.
- Complete deposit/withdrawal integration tests on a venue-approved test
  environment, including invalid addresses, decimal precision, confirmations,
  reorgs, duplicate callbacks, and node outages. Do not accept customer funds
  before the venue's integration is approved.
- Provide binary reproducibility/checksums and a security contact. Clearly
  disclose the absence of an independent audit and any known consensus or
  operational limitations.
- Obtain appropriate legal review for the venue, jurisdictions, asset
  description, and any market-making arrangement. Follow the venue's own
  identity-verification rules; do not select or describe a venue as a way to
  bypass legal requirements.
- Confirm each venue's current listing route, fees, custody controls, and
  operational status through an official channel. No venue-specific
  requirements have been independently verified in this draft.

## Venue tracking

| Venue | Official application route verified? | Contact / date | Status |
| --- | --- | --- | --- |
| XeggeX | No | [to verify] | Not contacted |
| TradeOgre | No | [to verify] | Not contacted |
| Other venue | [to verify] | [to verify] | Not contacted |
