"""Verify the canonical Dr. Time countersignature bundle."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from trifold_lockbox import verify
from rebuild_dr_time_proof import (
    BAD_BLOCK_HASH,
    load_canonical_bundle,
    double_sha256_hex,
    sig_from_json,
    validate_canonical_bundle,
)


def main():
    try:
        bundle = load_canonical_bundle()
        bundle_errors = validate_canonical_bundle(bundle)
        header = bytes.fromhex(bundle["bad_block"]["header_hex"])
        root = bytes.fromhex(bundle["trifold_root"])
        sig = sig_from_json(bundle["signature"])
        signature_valid = verify(root, header, sig)
        header_valid = len(header) == 80 and double_sha256_hex(header) == BAD_BLOCK_HASH

        flipped = bytearray(header)
        flipped[40] ^= 0x01
        flip_valid = verify(root, bytes(flipped), sig)
    except Exception as exc:
        print(f"VERIFICATION FAILED: {exc}")
        return 1

    checks = {
        "Canonical bundle metadata": not bundle_errors,
        "Signature verification": signature_valid,
        "Header hash match": header_valid,
        "Bit-flip rejected": not flip_valid,
    }
    for label, valid in checks.items():
        print(f"{label}: {'PASS' if valid else 'FAIL'}")
    for error in bundle_errors:
        print(f"Bundle error: {error}")

    if all(checks.values()):
        print("\nAll verifications passed. The countersignature is valid.")
        return 0

    print("\nVERIFICATION FAILED")
    return 1


if __name__ == "__main__":
    sys.exit(main())
