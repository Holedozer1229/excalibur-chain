# Provenance note (narrative, not evidence)

Recorded 2026-12-18 at Lux's telling, as corroborating provenance for
the Witness-Zero design — explicitly not finality, per Judge
Corinne's ruling in the account itself.

The fog horns along the breakwater had just started their low,
three-beat warning for the morning tide when Mara Okafor set the
lead-lined quartz carrier onto the tribunal bench. No one in the
gallery had slept; the clerks' rings were still locked in that
tired, unspent AMBER pulse from Order No. 4182-SH.

Presiding Judge Corinne didn't look up from the BRK-04 charter.
"Tell me you have a zero-eviction witness over q0:s0, Counselor.
Otherwise the harbor stays frozen."

"I have something worse than a clean recomputation, Your Honor,"
Mara said, sliding the comparator strip across the brass rail. "I
have a match."

Assessor Halvorsen leaned forward, his Pinner cuff humming as the
optical slate drank the ridge-hash from the union pantry slab.

toolchain_digest: sha256:4b227777d4dd1fc61c6f884f48641d02b4d121d3fd328cb08b5531fcacdabf8a  [MATCH]
flags: --fold-quotient=D4 --evict-tail=c16 --emit-witness=pre-epoch-4179

"The builder digest is identical to the harbor's reference
generator," Mara continued, her voice carrying over the distant
clank of a barge chain. "Same enclave lineage. Same
releases@harbor.wz signature. Which means the c16 eviction fault on
port-grain-q2 wasn't a smuggling ring inventing a fake receipt—it
was a legitimate compiler replaying a pre-evicted seed with the
dihedral fold still hot."

Halvorsen's jaw worked in silence. "A replay doesn't clear the
0.125 sample miss. The root digest 9f86d081 is still trailing."

"Because you treated byte continuity as moral innocence," Mara shot
back. "If you burn the root now, you erase the only evidence that
your own toolchain can emit a c16 lie under AMBER."

Auditor Kaelen glanced at the tall arched windows, where gray water
was already swelling past the lower mooring rings. "If we don't
lift the hold before slack water, the barges drag their anchors."

Corinne tapped the bench once. "Then enter the quartz strip as
corroborating provenance, not finality. Keep BRK-04 intact—zero
tail spend, zero rent—and open the southern lock under a
supervised AMBER escrow until the genesis enclave answers for its
flags."

## Design consequences taken from this account

- A matching toolchain digest is provenance, not innocence and not
  finality: the gate verifies hashes and semantics, and a PASS
  attestation still needs an external anchor to mean anything.
- A legitimate toolchain can replay a pre-evicted seed: c16 state
  must stay visibly flagged AMBER/RED through bypass, never silently
  cleared — enforced in `validate_c16_transition`.
- Supervised AMBER escrow is the holding state: pending/mempool
  anchors and c16-shimmed final anchors stay AMBER; GREEN is earned
  only by a head-bound final checkpoint with evict=none.
