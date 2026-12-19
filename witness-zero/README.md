# Witness-Zero

Assembled 2026-12-18 from Lux's pasted fragments (CI release gate,
tamper matrix, workflow SHA audit, `wz_excal_validator.py`, and the
WZ-EXCAL-BTC-BRIDGE-01 / WZ-EXCAL-STRATUM-01 specs), with the audit
findings fixed and the whole thing tested end to end.

## Layout

- `scripts/ci_release_gate.sh` — modes `gate` (default),
  `tamper-matrix`, `ro-mismatch-smoke`, `all`.
- `scripts/audit_workflow_sha_pins.sh` — SHA-pin audit for workflows,
  including step-level `- uses:` lines and docker digest pins.
- `scripts/build.sh` — builds `build/witness-zero.pyz`, regenerates
  `wz_modules.sha256` and the RO snapshot `build/wz_modules.sha256.ro`.
- `src/wz_anchor_guard.py` — the one unified `BtcAnchorCheckpoint` API.
- `src/wz_excal_validator.py` — WZ1 frames, BRK-04, c16 transitions,
  EXCAL_SWAP stratum rules, `ExcalAuditLog` hash-chain.
- `src/wz_bridge.py` — bridge checkpoint + Merkle inclusion verifier.
- `src/wz_secp_orbit.py` — secp256k1 GLV orbit canonicalization with
  explicit factor direction (to-canonical vs from-canonical).
- `src/wz_brk04_sim.py` — BRK-04 dynamics runner (regret-vs-current
  heuristic, not equilibrium regret matching) + CLI;
  `scenarios/brk04-genesis-schism.json` is the supplied scenario.
- `scripts/deploy_spark.sh` — fail-closed Spark deploy: BRK-04
  manifest, SSH-signed annotated tag, allowlisted principal, clean
  tree at the tagged commit, digest-pinned image bound to manifest.
  No skip bypass; `DRY_RUN` must be exactly 0 or 1.
- `tests/` — unit tests and smoke tests, run inside the gate.

## Run

```bash
bash scripts/build.sh
FAIL_ON_SKIP=1 SUMMARY_JSON_PATH=build/tamper-summary.json \
  bash scripts/ci_release_gate.sh all
```

Optional attestation signing: set `SIGN_CMD` to a signer command
(argv words, no shell evaluation) invoked as
`cmd... <sidecar> <tmp-sig-output>`; the signature is published
atomically only if the signer exits 0 and produces output.

## What was fixed vs. the pastes

- Special-mode hygiene check was dead code (`& 0777` mask before the
  `& 07000` test): 4640/2640/1640 scripts passed and executed.
- RO-mismatch smoke deleted its log before grepping it: always failed.
- Workflow audit missed step-level `- uses:` lines entirely.
- Attestation verification checked hashes only; a forged PASS over
  FAIL cases verified clean. Now schema/counts/status/exit-code and
  the gate script's own digest are verified, and the self-check runs
  before any summary is published.
- RO snapshot was optional (delete it, gate passes) and the module
  manifest contents were never verified. Both are required and
  checked now; the manifest covers src/scripts/tests, so content
  tampering with clean modes fails the gate.
- Two incompatible `BtcAnchorCheckpoint` APIs and two incompatible
  attestation payloads under one schema name: unified.
- Validator fail-opens closed: BTC_FINAL ring with no checkpoint,
  checkpoint not bound to the log head, bridge frame fields ignored,
  duplicate frame keys, `c16:active` with GREEN ring, BTC_SETTLE on
  caller-asserted proof flags, off-by-one checkpoint seq, Merkle
  leaf not tied to the checkpoint txid.
- EXCAL_SWAP (WZ-EXCAL-STRATUM-01) implemented: prev demoted to
  stratum 16, next assigned stratum 1, ring AMBER/RED, c16 rules.

## Honest limits

- The audit chain hash is unkeyed. File-write access can rewrite or
  truncate it; use `verify_head` against an externally anchored
  checkpoint to detect that. Provenance is not finality.
- `sig=` fields are stored and hash-bound but NOT verified — no key
  scheme is defined in the specs. `sig_verified` is always False.
- Tribunal quorum is a caller-asserted boolean, recorded not proven.
- Bridge FINAL requires a Merkle inclusion proof tying the
  checkpoint txid into a block; confirmation counts alone return
  AMBER_HOLD. Without the raw transaction, inclusion does not prove
  the tx carries the commitment digest.
- Gate path overrides are confined to `REPO_ROOT`, but the invoker
  and `PATH` are trusted. This is a CI gate, not a sandbox.
- Nothing here anchors anything to Bitcoin mainnet, moves funds, or
  settles a swap. It validates frames, logs, and supplied proofs.
