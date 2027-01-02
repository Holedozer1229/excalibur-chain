# TRIFOLD Ω⁶ — Post-Compromise Consensus Security and Conservation of Recovery Authority

Bitcoin developers and cryptographic researchers,

I propose TRIFOLD Ω⁶, an experimental architecture investigating post-compromise consensus security.

**The objective is not an unbreakable private key. It is a protocol that remains defensible even when the operational private key has already been broken.**

### Fundamental principle

Signing authority ≠ Settlement authority.

TRIFOLD separates three dimensions of authorization:

- Cryptographic authority: who can initiate a transaction.
- Temporal authority: when a transaction can settle.
- Recovery authority: who can replace compromised signing authority.

### Proposed consensus invariants

1. **Conservation:** Protected principal cannot escape through unauthorized outputs, partial spends or fees.
2. **Maturity:** Settlement cannot occur before the mandatory consensus-enforced delay.
3. **Recovery:** An independent 3-of-4 guardian quorum can authorize replacement of compromised operational authority.
4. **Continuity:** Non-settlement transitions preserve the recovery policy.
5. **Compatibility:** Existing legacy wallet spending rules remain unchanged.

### Adversarial security model

Assume the adversary possesses:

- The complete operational signing seed.
- Control of one of four independent guardians.
- The ability to generate valid operational signatures.
- The ability to broadcast competing transactions and exploit transaction ordering and reorganizations.

The proposed invariant prohibits both premature settlement and bypass of the mandatory pending state on any consensus-valid chain.

### Independent adversarial challenge

I invite Bitcoin developers and independent cryptographic researchers, including Adam Back, to challenge these proposed invariants.

The decisive experiment is native Bitcoin Core regtest validation using direct `submitblock`, bypassing mempool policy.

A single reproducible consensus-valid counterexample would falsify the proposed invariant.

### SHRINCS interoperability

SHRINCS provides a potential compact hash-based authorization mechanism. TRIFOLD aims to provide a recoverable authorization lifecycle.

The proposed combination addresses distinct cryptographic and post-compromise security objectives.

### Research status and limitations

- Formal verification remains outstanding.
- Native Bitcoin Core consensus enforcement remains unverified.
- Actual SHRINCS integration remains outstanding.
- Recovery is conditional on guardian availability, transaction inclusion and chain history.
- Eventual theft following expiration of the settlement delay remains possible.
- All experimental development must remain isolated from live funds.
- No mainnet activation or legacy wallet migration is proposed.

Related vault and covenant research must also be considered when evaluating novelty.

Repository:
https://github.com/Holedozer1229/excalibur-chain

**Assume the key is broken.  
Preserve the recovery boundary.  
Prove it through consensus.**

Travis Dale Jones  
Founder, AetherionEXCALibur
