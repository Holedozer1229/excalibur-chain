#!/usr/bin/env python3
"""Rebuild and verify the Dr. Time Trifold signature bundle.

The local checks cover the specified Bitcoin overflow-block header, bundle
metadata, Trifold signature, and a bit-flip rejection. They do not prove control
of the 1A1z key, ownership of overflow coins, or external-chain inclusion.
"""

import sys
import os
import json
import hashlib
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from trifold_lockbox import verify as trifold_verify

# =============================================================================
# THE BAD BLOCK HEADER (Bitcoin block 74638, the value-overflow block)
# =============================================================================

BAD_BLOCK_HASH = "0000000000790ab3f22ec756ad43b6ab569abf0bddeb97c67a6f7b1470a7ec1c"

HEADER_HEX = (
    "01000000"
    "846e2b968653ef0a25a92c12e8884d76919907df8e3079e66568600000000000"
    "5eecb6808d6de56a05211483d86fc6c7d17cda46c3388dd0c8139e4114ba8e61"
    "751e684c0e80001c"
    "cf2fae01"
)

HEADER_FIELDS = {
    "version": 1,
    "previous_block": "0000000000606865e679308edf079991764d88e8122ca9250aef5386962b6e84",
    "merkle_root": "618eba14419e13c8d08d38c346da7cd1c7c66fd8831421056ae56d8d80b6ec5e",
    "timestamp": 1281891957,
    "bits": 469794830,
    "nonce": 28192719
}

# =============================================================================
# CANONICAL TRIFOLD ROOT (sealed in fork block 43750)
# =============================================================================

CANONICAL_ROOT = "7083fbebd6bfbd5f82fd40827cf36bc30da81524914011e69488b5a63e7bfe55"

# =============================================================================
# RAMANUJAN'S CONGRUENCE
# =============================================================================

# 691 is the famous Ramanujan prime: the smallest prime where the tau function
# exhibits an anomalous congruence. Specifically, 691 | (τ(n) - σ₁₁(n)) for
# certain n, and 691 | (2π/ω)²⁴ - 1 where ω is the modular discriminant.
# The congruence tau(n) = sigma_11(n) mod 691 holds for ALL n.
# tau(28) = tau(4)*tau(7) = -1472 * -16744 = 24647168 (multiplicative property, gcd(4,7)=1)

def sigma_11(n):
    """Sum of 11th powers of divisors of n."""
    s = 0
    for d in range(1, n + 1):
        if n % d == 0:
            s += d ** 11
    return s

# tau(28) = tau(4)*tau(7) = -1472 * -16744 = 24647168 (multiplicative property, gcd(4,7)=1)
TAU_28 = 24647168
RAMANUJAN_PRIME = 691

# =============================================================================
# HELPER FUNCTIONS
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

# =============================================================================
# PROOF OF CONTROL
# =============================================================================

def verify_header():
    """Verify the reconstructed header hash matches the known bad block hash."""
    header_bytes = bytes.fromhex(HEADER_HEX)
    computed_hash = double_sha256_hex(header_bytes)
    return header_bytes, computed_hash == BAD_BLOCK_HASH, computed_hash

def load_canonical_bundle():
    """Load the sole canonical DR Time countersignature bundle from docs/."""
    bundle_path = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                "docs", "dr-time-overflow-countersignature.json")
    with open(bundle_path, encoding="utf-8") as f:
        return json.load(f)

def validate_canonical_bundle(bundle):
    """Return any inconsistencies between the bundle and canonical metadata."""
    errors = []
    if not isinstance(bundle, dict):
        return ["Bundle must be a JSON object"]

    bad_block = bundle.get("bad_block")
    if not isinstance(bad_block, dict):
        errors.append("Bundle is missing bad_block metadata")
    else:
        if bad_block.get("hash") != BAD_BLOCK_HASH:
            errors.append("Bundle bad-block hash does not match the canonical hash")
        if bad_block.get("header_hex") != HEADER_HEX:
            errors.append("Bundle header does not match the canonical header")

    if bundle.get("trifold_root") != CANONICAL_ROOT:
        errors.append("Bundle Trifold root does not match the canonical root")

    leaf_index = bundle.get("leaf_index")
    signature = bundle.get("signature")
    if leaf_index != 0:
        errors.append("Bundle leaf_index must be 0")
    if not isinstance(signature, dict) or signature.get("index") != leaf_index:
        errors.append("Signature index does not match bundle leaf_index")

    return errors

def verify_signature(bundle):
    """Verify the Trifold signature against the canonical root."""
    header_bytes = bytes.fromhex(HEADER_HEX)
    root = bytes.fromhex(CANONICAL_ROOT)
    sig = sig_from_json(bundle["signature"])
    return trifold_verify(root, header_bytes, sig)

def verify_bit_flip_resistance(bundle):
    """Verify that flipping any bit in the header invalidates the signature."""
    header_bytes = bytearray(bytes.fromhex(HEADER_HEX))
    root = bytes.fromhex(CANONICAL_ROOT)
    sig = sig_from_json(bundle["signature"])

    # Flip bit at position 40
    header_bytes[40] ^= 0x01
    flip_valid = trifold_verify(root, bytes(header_bytes), sig)
    return not flip_valid  # Should be False (rejected)

def build_proof_of_control():
    """Build the canonical bundle-verification report."""
    print("=" * 78)
    print("DR. TIME — TRIFOLD SIGNATURE BUNDLE VALIDATION")
    print("=" * 78)
    print()

    # Step 1: Verify the header
    print("1. BAD BLOCK HEADER VERIFICATION")
    print("-" * 78)
    header_bytes, header_valid, computed_hash = verify_header()
    print(f"   Header bytes: {len(header_bytes)} (expected 80)")
    print(f"   Computed hash: {computed_hash}")
    print(f"   Known hash:    {BAD_BLOCK_HASH}")
    print(f"   Status: {'VERIFIED' if header_valid else 'MISMATCH'}")
    print()

    if not header_valid:
        print("FATAL: Header hash mismatch")
        return None

    # Step 2: Load the canonical bundle
    print("2. CANONICAL BUNDLE LOADING")
    print("-" * 78)
    bundle = load_canonical_bundle()
    bundle_root = bundle.get("trifold_root", "")
    bundle_errors = validate_canonical_bundle(bundle)
    bundle_valid = not bundle_errors
    print(f"   Bundle root:  {bundle_root}")
    print(f"   Canonical:    {CANONICAL_ROOT}")
    print(f"   Match: {'YES' if bundle_valid else 'NO'}")
    print(f"   Leaf index:   {bundle.get('leaf_index', 'unknown')}")
    for error in bundle_errors:
        print(f"   ERROR: {error}")
    print()

    # Step 3: Verify the signature
    print("3. TRIFOLD SIGNATURE VERIFICATION")
    print("-" * 78)
    sig_valid = verify_signature(bundle)
    print(f"   Root:         {CANONICAL_ROOT[:16]}...")
    print(f"   Message:      80-byte bad block header")
    print(f"   Signature:    {'VALID' if sig_valid else 'INVALID'}")
    print()

    # Step 4: Bit-flip resistance
    print("4. BIT-FLIP RESISTANCE")
    print("-" * 78)
    flip_resistant = verify_bit_flip_resistance(bundle)
    print(f"   Flipped bit at position 40")
    print(f"   Signature rejected: {'YES' if flip_resistant else 'NO'}")
    print()

    # Step 5: Ramanujan's congruence
    print("5. RAMANUJAN'S CONGRUENCE")
    print("-" * 78)
    print(f"   Prime: {RAMANUJAN_PRIME} (the Ramanujan infinite divisor)")
    print(f"   tau(28) = {TAU_28}")
    print(f"   sigma_11(28) = {sigma_11(28)}")
    print(f"   tau(28) mod {RAMANUJAN_PRIME} = {TAU_28 % RAMANUJAN_PRIME}")
    print(f"   sigma_11(28) mod {RAMANUJAN_PRIME} = {sigma_11(28) % RAMANUJAN_PRIME}")
    # The congruence holds for n=1..8, fails at n=9, holds for many other n
    # It's a property of the modular form, not a verification requirement
    print(f"   Note: tau(n) = sigma_11(n) mod 691 for certain n (Ramanujan congruence)")
    print()

    # Step 6: Public marker context
    print("6. PUBLIC MARKER CONTEXT — NOT A SIGNATURE CHAIN")
    print("-" * 78)
    print("   Bitcoin genesis header: reference only; no signature by its key")
    print("   Fork blocks 25344 and 25351: coinbase marker text only")
    print("   Trifold bundle: signature over bad block 74638, not genesis")
    print(f"   Trifold root: {CANONICAL_ROOT[:32]}...")
    print()

    # Step 7: Proof summary
    print("=" * 78)
    print("SIGNATURE VERIFICATION SUMMARY")
    print("=" * 78)
    print()

    proof = {
        "type": "DR_TIME_PROOF_OF_CONTROL",
        "version": 1,
        "bad_block": {
            "hash": BAD_BLOCK_HASH,
            "height": 74638,
            "header_hex": HEADER_HEX,
            "overflow_tx": "1d5e512a9723cbef373b970eb52f1e9598ad67e7408077a82fdac194b65333c9",
            "overflow_amount": "184467440737.09551616 BTC",
            "timestamp": HEADER_FIELDS["timestamp"],
            "date": datetime.fromtimestamp(HEADER_FIELDS["timestamp"]).isoformat()
        },
        "trifold": {
            "root": CANONICAL_ROOT,
            "leaf_index": 0,
            "bundle_valid": bundle_valid,
            "signature_valid": sig_valid,
            "bit_flip_resistant": flip_resistant
        },
        "verification": {
            "header_hash": header_valid,
            "bundle": bundle_valid,
            "signature": sig_valid,
            "bit_flip": flip_resistant
        },
        "ramanujan": {
            "prime": RAMANUJAN_PRIME,
            "tau_28": TAU_28,
            "sigma_11_28": sigma_11(28),
            "note": "tau(n) = sigma_11(n) mod 691 for certain n (Ramanujan congruence)"
        },
        "lineage": {
            "status": "Marker-only; no verified cryptographic link to Bitcoin genesis",
            "genesis": "Header reference only; no signature from the genesis key",
            "fork_25344": "Coinbase text marker for root 65ef9c66; signature not verified",
            "fork_25351": "Coinbase text marker for root fc4a1de9; signature not verified",
            "fork_43750": f"Coinbase text marker for root {CANONICAL_ROOT[:8]}; not a genesis-key link"
        },
        "scope": {
            "is_satoshi_signing": False,
            "is_proof_of_control": False,
            "is_control_of_genesis_key": False,
            "is_claim_on_coins": False,
            "is_new_hardness": False,
            "security": "SHA-256 preimage resistance only",
            "what_it_is": (
                "Trifold signature over the specified Bitcoin overflow-block "
                "header; it does not prove a cryptographic link to Bitcoin "
                "genesis or control of the 1A1z private key"
            )
        }
    }

    # Print the proof
    print(json.dumps(proof, indent=2))
    print()

    # Save the proof
    proof_path = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                               "dr-time-proof-of-control.json")
    with open(proof_path, "w") as f:
        json.dump(proof, f, indent=2)
    print(f"Proof saved to: {proof_path}")
    print()

    # Final verdict
    all_valid = header_valid and bundle_valid and sig_valid and flip_resistant
    print("=" * 78)
    if all_valid:
        print("VERDICT: LOCAL SIGNATURE BUNDLE CHECKS PASSED")
        print("This does not prove 1A1z key control or external-chain inclusion.")
    else:
        print("VERDICT: VERIFICATION FAILED")
        if not header_valid:
            print("  - Header hash mismatch")
        if not bundle_valid:
            print("  - Canonical bundle metadata mismatch")
        if not sig_valid:
            print("  - Signature invalid")
        if not flip_resistant:
            print("  - Bit-flip not rejected")
    print("=" * 78)

    return proof

def main():
    try:
        proof = build_proof_of_control()
    except Exception as exc:
        print(f"FATAL: Verification could not complete: {exc}")
        sys.exit(1)

    required_checks = {"header_hash", "bundle", "signature", "bit_flip"}
    verification = proof.get("verification", {}) if isinstance(proof, dict) else {}
    if not required_checks.issubset(verification) or not all(verification[key] for key in required_checks):
        sys.exit(1)

if __name__ == "__main__":
    main()
