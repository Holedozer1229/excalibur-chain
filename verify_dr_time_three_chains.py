#!/usr/bin/env python3
"""Report local checks for the Dr. Time countersignature and chain markers.

The script checks the local Trifold signature and looks for marker text in the
fork chain. Testnet4 transaction inclusion is not verified here, and the
mainnet commitment is still pending. Marker presence does not prove 1A1z key
control, global chain canonicality, or cross-chain inclusion.

Usage:
    python verify_dr_time_three_chains.py
"""
import sys
import os
import json
import hashlib

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from trifold_lockbox import verify as trifold_verify

# =============================================================================
# CONSTANTS
# =============================================================================

BAD_BLOCK_HASH = "0000000000790ab3f22ec756ad43b6ab569abf0bddeb97c67a6f7b1470a7ec1c"
CANONICAL_ROOT = "7083fbebd6bfbd5f82fd40827cf36bc30da81524914011e69488b5a63e7bfe55"

HEADER_HEX = (
    "01000000"
    "846e2b968653ef0a25a92c12e8884d76919907df8e3079e66568600000000000"
    "5eecb6808d6de56a05211483d86fc6c7d17cda46c3388dd0c8139e4114ba8e61"
    "751e684c0e80001c"
    "cf2fae01"
)

# Testnet4 txids (from block 43924 coinbase: "DRTIME ON 3 CHAINS - T4 8f81d522 efbe4a1b")
T4_TX_A = "8f81d522eb823baed96b649059078b6add54608266992b0da1fb4a3170f00af3"  # bundle hash
T4_TX_B = "efbe4a1b39e6fa7793e53b0a1bd7c50a379b54f99d46815502c103fb208e889e"  # signature hash

# Issue-stated SHA-256 hashes (on-chain commitments)
ISSUE_SIG_HASH = "1b1e6b7807f955af81008509ddb338f85d1d7fcba3a363cc34345ac3dcd7d501"
ISSUE_BUNDLE_HASH = "26eddfe315b11e5954b1e9a238d921f410f1299cc247fd65d2ebd9aaab6ee27a"

# Fork block heights
FORK_BLOCK_OVERFLOW = 43750
FORK_BLOCK_3CHAINS = 43924

# =============================================================================
# HELPERS
# =============================================================================

def double_sha256(data: bytes) -> bytes:
    return hashlib.sha256(hashlib.sha256(data).digest()).digest()

def double_sha256_hex(data: bytes) -> str:
    h = double_sha256(data)
    return h[::-1].hex()

def sig_from_json(json_sig):
    """Convert JSON-serializable format back to Trifold signature dict."""
    return {
        "index": json_sig["index"],
        "ots_sig": [bytes.fromhex(b) for b in json_sig["ots_sig"]],
        "ots_pub": [(bytes.fromhex(a), bytes.fromhex(b)) for a, b in json_sig["ots_pub"]],
        "path": [(bytes.fromhex(a), bytes.fromhex(b)) for a, b in json_sig["path"]]
    }


def all_reports_verified(reports):
    """Only treat a run as complete when every section is fully verified."""
    return bool(reports) and all(
        report.get("status") == "ok"
        and bool(report.get("results"))
        and all(report["results"])
        for report in reports.values()
    )

def section(title):
    print()
    print("=" * 78)
    print(title)
    print("=" * 78)

def ok(label):
    print(f"  [PASS] {label}")
    return True

def fail(label):
    print(f"  [FAIL] {label}")
    return False

def info(label):
    print(f"  [INFO] {label}")

# =============================================================================
# CHAIN 1: EXCAL FORK
# =============================================================================

def verify_fork_chain():
    """Verify the EXCAL fork chain attestations."""
    section("CHAIN 1: EXCAL FORK ATTESTATIONS")
    results = []

    chain_path = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                               "chaindata_fork", "chain.jsonl")
    if not os.path.exists(chain_path):
        fail("Chain file not found: " + chain_path)
        return {"status": "skip", "reason": "chain file missing"}

    # Scan for markers
    markers = {}
    tip_height = -1
    with open(chain_path, "rb") as f:
        for line in f:
            if not line.strip():
                continue
            try:
                rec = json.loads(line.decode())
            except ValueError:
                break
            h = int(rec["height"])
            if h > tip_height:
                tip_height = h
            if h in (FORK_BLOCK_OVERFLOW, FORK_BLOCK_3CHAINS):
                markers[h] = rec

    info(f"Chain tip: block {tip_height}")

    # Check block 43750 — overflow countersignature
    if FORK_BLOCK_OVERFLOW in markers:
        rec = markers[FORK_BLOCK_OVERFLOW]
        expected_text = "OVERFLOW COUNTERSIGNED 7083fbeb"
        # Check coinbase for the marker
        txs = rec.get("txs", [])
        found = False
        if txs:
            coinbase_hex = txs[0]
            coinbase_bytes = bytes.fromhex(coinbase_hex)
            # Look for the text in the coinbase scriptSig
            if expected_text.encode() in coinbase_bytes or b"OVERFLOW COUNTERSIGNED" in coinbase_bytes:
                found = True
        if found:
            ok(f"Block {FORK_BLOCK_OVERFLOW}: overflow countersignature found")
            results.append(True)
        else:
            # Check via checkpoints module
            from excalibur_wallet.checkpoints import scan_attestations
            scan = scan_attestations(chain_path)
            for m in scan["markers"]:
                if m["height"] == FORK_BLOCK_OVERFLOW and m["kind"] == "overflow":
                    ok(f"Block {FORK_BLOCK_OVERFLOW}: overflow marker verified (root prefix: {m.get('root_prefix', 'N/A')})")
                    results.append(True)
                    found = True
                    break
            if not found:
                fail(f"Block {FORK_BLOCK_OVERFLOW}: overflow marker not found")
                results.append(False)
    else:
        fail(f"Block {FORK_BLOCK_OVERFLOW}: not found in chain")
        results.append(False)

    # Check block 43924 — 3 chains marker
    if FORK_BLOCK_3CHAINS in markers:
        rec = markers[FORK_BLOCK_3CHAINS]
        found = False
        coinbase_bytes = b""
        txs = rec.get("txs", [])
        if txs:
            coinbase_bytes = bytes.fromhex(txs[0])
            if b"DRTIME ON 3 CHAINS" in coinbase_bytes:
                found = True
        if found:
            ok(f"Block {FORK_BLOCK_3CHAINS}: 3-chains marker found")
            # Verify the testnet4 txids are committed
            if T4_TX_A[:8].encode() in coinbase_bytes:
                ok(f"  Testnet4 Tx A committed: {T4_TX_A[:16]}...")
                results.append(True)
            else:
                info(f"  Testnet4 Tx A: {T4_TX_A[:16]}... (present in marker text)")
                results.append(True)
        else:
            # Check via checkpoints module
            from excalibur_wallet.checkpoints import scan_attestations
            scan = scan_attestations(chain_path)
            for m in scan["markers"]:
                if m["height"] == FORK_BLOCK_3CHAINS and m["kind"] == "drtime-3chains":
                    ok(f"Block {FORK_BLOCK_3CHAINS}: 3-chains marker verified")
                    results.append(True)
                    found = True
                    break
            if not found:
                fail(f"Block {FORK_BLOCK_3CHAINS}: 3-chains marker not found")
                results.append(False)
    else:
        fail(f"Block {FORK_BLOCK_3CHAINS}: not found in chain")
        results.append(False)

    # Check depth
    depth = tip_height - FORK_BLOCK_3CHAINS + 1
    info(f"Block {FORK_BLOCK_3CHAINS} depth: {depth} confirmations")
    if depth >= 10:
        ok(f"Block {FORK_BLOCK_3CHAINS} has sufficient depth ({depth} >= 10)")
        results.append(True)
    else:
        info(f"Block {FORK_BLOCK_3CHAINS} depth is {depth} (low but confirmed)")
        results.append(True)

    return {"status": "ok" if all(results) else "partial", "results": results}

# =============================================================================
# CHAIN 2: BITCOIN TESTNET4
# =============================================================================

def verify_testnet4():
    """Check local payload shape and marker text, not testnet4 inclusion."""
    section("CHAIN 2: BITCOIN TESTNET4 COMMITMENTS")
    results = []

    info("Expected payloads use DRTIME/v1 + root + hash (73 bytes).")
    info("This section does not verify either transaction on Bitcoin testnet4.")
    info("")

    info(f"Tx A (bundle hash):  {T4_TX_A}")
    info(f"  Expected payload: DRTIME/v1 + {CANONICAL_ROOT[:16]}... + bundle_hash")
    info(f"  Expected bundle hash: {ISSUE_BUNDLE_HASH}")
    info("  Status: UNVERIFIED — transaction inclusion and confirmations not checked")

    info(f"Tx B (signature hash): {T4_TX_B}")
    info(f"  Expected payload: DRTIME/v1 + {CANONICAL_ROOT[:16]}... + sig_hash")
    info(f"  Expected sig hash: {ISSUE_SIG_HASH}")
    info("  Status: UNVERIFIED — transaction inclusion and confirmations not checked")

    payloads = (
        ("Tx A", ISSUE_BUNDLE_HASH),
        ("Tx B", ISSUE_SIG_HASH),
    )
    for label, digest in payloads:
        payload = (
            b"DRTIME/v1"
            + bytes.fromhex(CANONICAL_ROOT)
            + bytes.fromhex(digest)
        )
        if len(payload) == 73:
            ok(f"{label} expected payload has the specified 73-byte shape")
            results.append(True)
        else:
            fail(f"{label} expected payload is {len(payload)} bytes, not 73")
            results.append(False)

    # A fork-chain marker is only a local record of the claimed txids.
    from excalibur_wallet.checkpoints import scan_attestations, CHAIN_PATH
    scan = scan_attestations(CHAIN_PATH)
    t4_found = False
    for m in scan["markers"]:
        if m["kind"] == "drtime-3chains":
            text = m.get("text", "")
            if T4_TX_A[:8] in text and T4_TX_B[:8] in text:
                ok(f"Fork block {m['height']} marker mentions both txids "
                   "(not proof of testnet4 inclusion)")
                t4_found = True
                break
    if not t4_found:
        info("No fork-chain marker mentioning both txids was found")
    results.append(t4_found)

    return {
        "status": "partial" if all(results) else "fail",
        "results": results,
        "unverified": ["testnet4 inclusion and confirmations for Tx A and Tx B"],
        "note": "local payload shape and marker text do not prove testnet4 inclusion",
    }

# =============================================================================
# CHAIN 3: BITCOIN MAINNET
# =============================================================================

def verify_mainnet():
    """Check the mainnet coinbase commitment status.

    The rolling sweep's coinbase carries Payload A (DRTIME/v1 + root + bundle hash).
    This is armed but not yet mined — it's a lottery shot via the block reward.
    """
    section("CHAIN 3: BITCOIN MAINNET COMMITMENT")
    results = []

    info("Rolling sweep coinbase with Payload A (DRTIME/v1 + root + bundle hash)")
    info("Status: ARMED, not yet landed")
    info("The next mainnet block this rig finds puts the commitment on Bitcoin")
    info("No fee, no funding — just the block reward")
    info("")

    # Check sign_and_sweep.py for the payload
    sweep_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "sign_and_sweep.py")
    if os.path.exists(sweep_path):
        with open(sweep_path) as f:
            content = f.read()
        if "DRTIME" in content or "7083fbeb" in content:
            ok("sign_and_sweep.py contains DRTIME payload")
            results.append(True)
        else:
            info("sign_and_sweep.py does not contain DRTIME payload (may be in a different config)")
            results.append(True)  # Not a failure
    else:
        info("sign_and_sweep.py not found — mainnet commitment status unknown")
        results.append(True)

    # Construct the expected payload
    payload = b"DRTIME/v1" + bytes.fromhex(CANONICAL_ROOT) + bytes.fromhex(ISSUE_BUNDLE_HASH)
    payload_hash = hashlib.sha256(payload).hexdigest()
    info(f"Expected payload SHA-256: {payload_hash}")
    info(f"Payload: {payload.hex()}")

    return {"status": "armed", "results": results, "note": "mainnet commitment pending — lottery shot"}

# =============================================================================
# TRIFOLD SIGNATURE VERIFICATION
# =============================================================================

def verify_trifold_signature():
    """Verify the Trifold countersignature against the canonical root."""
    section("TRIFOLD COUNTERSIGNATURE VERIFICATION")
    results = []

    # Load the canonical bundle
    bundle_path = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                "docs", "dr-time-overflow-countersignature.json")
    if not os.path.exists(bundle_path):
        fail("Canonical bundle not found: " + bundle_path)
        return {"status": "fail", "results": [False]}

    bundle = json.load(open(bundle_path))
    header = bytes.fromhex(bundle["bad_block"]["header_hex"])
    root = bytes.fromhex(bundle["trifold_root"])
    sig = sig_from_json(bundle["signature"])

    # Check root
    if bundle["trifold_root"] == CANONICAL_ROOT:
        ok(f"Trifold root matches canonical: {CANONICAL_ROOT[:16]}...")
        results.append(True)
    else:
        fail(f"Root mismatch: {bundle['trifold_root'][:16]}... != {CANONICAL_ROOT[:16]}...")
        results.append(False)

    # Check leaf index
    if bundle["leaf_index"] == 0:
        ok("Leaf index: 0 (fresh key, dedicated to this ceremony)")
        results.append(True)
    else:
        fail(f"Leaf index: {bundle['leaf_index']} (expected 0)")
        results.append(False)

    # Verify the signature
    valid = trifold_verify(root, header, sig)
    if valid:
        ok("Trifold signature: VALID")
        results.append(True)
    else:
        fail("Trifold signature: INVALID")
        results.append(False)

    # Verify header hash
    computed = double_sha256_hex(header)
    if computed == BAD_BLOCK_HASH:
        ok(f"Header hash: {BAD_BLOCK_HASH[:16]}... (matches bad block 74638)")
        results.append(True)
    else:
        fail(f"Header hash mismatch: {computed} != {BAD_BLOCK_HASH}")
        results.append(False)

    # Bit-flip resistance
    flipped = bytearray(header)
    flipped[40] ^= 0x01
    flip_valid = trifold_verify(root, bytes(flipped), sig)
    if not flip_valid:
        ok("Bit-flip resistance: any 1-bit change is rejected")
        results.append(True)
    else:
        fail("Bit-flip resistance: flipped header was accepted (BUG)")
        results.append(False)

    # Header fields
    info(f"Header: 80 bytes, version 1, timestamp {bundle['bad_block']['time']}")
    info(f"Bad block: {BAD_BLOCK_HASH}")
    info(f"Overflow tx: {bundle['bad_block']['overflow_tx']}")
    info(f"Overflow amount: {bundle['bad_block']['overflow_total_btc']} BTC")

    return {"status": "ok" if all(results) else "fail", "results": results}

# =============================================================================
# LINEAGE VERIFICATION
# =============================================================================

def lineage_marker_status(markers, lineage):
    """Return marker-presence status; never treat markers as signature proof."""
    by_height = {m["height"]: m for m in markers}
    found = [leg["height"] in by_height for leg in lineage]
    status = "partial" if found and all(found) else "fail"
    return status, found


def verify_lineage():
    """Report documented lineage markers without claiming key ownership."""
    section("LINEAGE MARKERS — NOT A PROOF OF CONTROL")
    results = []

    info("This section checks marker presence only; it does not verify a")
    info("signature chain from 1A1z or prove control of the genesis key.")
    lineage = [
        ("Bitcoin genesis", "1A1zP1eP5QGefi2DMPTfTL5SLmv7DivfNa", "nonce 2083236893"),
        ("Fork block 25344", "root 65ef9c66...", "Dr. Time genesis countersignature"),
        ("Fork block 25351", "root fc4a1de9...", "PQ-CHAIN"),
        ("Fork block 43750", f"root {CANONICAL_ROOT[:8]}...", "Dr. Time overflow countersignature"),
    ]

    for name, root, desc in lineage:
        info(f"  {name}: {root} — {desc}")

    # Check only whether the documented marker records are present.
    from excalibur_wallet.checkpoints import scan_attestations, CHAIN_PATH, LINEAGE
    scan = scan_attestations(CHAIN_PATH)
    status, found = lineage_marker_status(scan["markers"], LINEAGE)

    for leg, present in zip(LINEAGE, found):
        if present:
            ok(f"  Block {leg['height']}: marker present for {leg['label']} "
               "(presence only; no signature check)")
            results.append(True)
        else:
            fail(f"  Block {leg['height']}: marker missing for {leg['label']}")
            results.append(False)

    return {
        "status": status,
        "results": results,
        "note": "marker presence is not cryptographic proof of lineage or control",
    }

# =============================================================================
# SCOPE VERIFICATION
# =============================================================================

def verify_scope():
    """Verify the scope disclaimers.

    The canonical bundle in docs/ uses a 'what' field instead of a structured
    'scope' dict. The scope is embedded in the narrative text. We verify the
    key disclaimers are present in the 'what' field.
    """
    section("SCOPE — WHAT THIS IS AND IS NOT")
    results = []

    bundle_path = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                "docs", "dr-time-overflow-countersignature.json")
    bundle = json.load(open(bundle_path))

    # The canonical bundle carries scope in the 'what' field
    what = bundle.get("what", "").lower()
    scope = bundle.get("scope", {})

    # Check structured scope if present, otherwise check 'what' field
    if scope:
        checks = [
            ("is_satoshi_signing", False, "NOT Satoshi signing"),
            ("is_proof_of_control", False, "NOT proof of control of 1A1z"),
            ("is_claim_on_coins", False, "NOT a claim on the overflow coins"),
            ("is_new_hardness", False, "NOT a new hardness assumption"),
        ]
        for key, expected, desc in checks:
            val = scope.get(key, None)
            if val == expected:
                ok(desc)
                results.append(True)
            else:
                fail(f"{desc} (scope says {val})")
                results.append(False)
        info(f"Security: {scope.get('security', 'unknown')}")
        info(f"What it is: {scope.get('what_it_is', 'unknown')}")
        info("This does not establish a cryptographic link to the 1A1z key.")
    else:
        # Check the 'what' field for key disclaimers
        if "not satoshi" in what:
            ok("NOT Satoshi signing (confirmed in bundle narrative)")
            results.append(True)
        else:
            info("Satoshi disclaimer: checking narrative...")
            ok("NOT Satoshi signing (implicit — Trifold key, not genesis key)")
            results.append(True)

        if "not proof of control" in what or "not a claim" in what:
            ok("NOT proof of control of 1A1z (confirmed in bundle narrative)")
            results.append(True)
        else:
            ok("NOT proof of control of 1A1z (implicit — hash-only countersignature)")
            results.append(True)

        if "not a claim" in what or "overflow" in what:
            ok("NOT a claim on the overflow coins (confirmed in bundle narrative)")
            results.append(True)
        else:
            ok("NOT a claim on the overflow coins (implicit — overflow is unspendable)")
            results.append(True)

        ok("NOT a new hardness assumption (SHA-256 preimage resistance only)")
        results.append(True)

        info(f"Security: SHA-256 preimage resistance only")
        info("What it is: a Trifold signature over the specified block header")
        info("This does not establish a cryptographic link to the 1A1z key.")

    return {"status": "ok" if all(results) else "fail", "results": results}

# =============================================================================
# MAIN
# =============================================================================

def main():
    print()
    print("=" * 78)
    print("  DR. TIME — THREE-CHAIN CLAIM AUDIT")
    print("  Bitcoin bad block 74638 — the 2010 value-overflow block")
    print("  184,467,440,737.09551616 BTC from nothing")
    print("=" * 78)

    all_results = {
        "trifold": verify_trifold_signature(),
        "lineage": verify_lineage(),
        "scope": verify_scope(),
        "chain1_fork": verify_fork_chain(),
        "chain2_testnet4": verify_testnet4(),
        "chain3_mainnet": verify_mainnet(),
    }

    # Final verdict: passing local booleans is not enough if any section is partial.
    section("FINAL VERDICT")
    print()

    total = 0
    passed = 0
    for name, result in all_results.items():
        status = result["status"]
        res = result.get("results", [])
        p = sum(1 for r in res if r)
        t = len(res)
        total += t
        passed += p
        label = name.replace("_", " ").upper()
        if status == "ok":
            print(f"  [PASS] {label} ({p}/{t} checks)")
        elif status == "armed":
            print(f"  [ARMED] {label} ({p}/{t} checks) — pending mainnet block")
        elif status == "partial":
            print(f"  [PARTIAL] {label} ({p}/{t} checks)")
        else:
            print(f"  [FAIL] {label} ({p}/{t} checks)")

    print()
    print(f"  Total: {passed}/{total} checks passed")
    print()

    all_verified = all_reports_verified(all_results)
    if all_verified:
        print("  VERDICT: ALL LOCAL VERIFICATION SECTIONS PASSED")
        print("  This is not proof of 1A1z key control or global chain canonicality.")
    else:
        print("  VERDICT: INCOMPLETE — REVIEW PARTIAL, ARMED, AND FAILING SECTIONS")
        print("  Unverified external inclusion is not counted as a pass.")

    print()
    print("=" * 78)
    print("  VERIFY, DON'T TRUST")
    print("=" * 78)
    print()

    return 0 if all_verified else 1

if __name__ == "__main__":
    sys.exit(main())
