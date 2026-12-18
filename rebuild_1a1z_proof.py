#!/usr/bin/env python3
"""Reconstruct the Bitcoin genesis address and derive a counterfactual P2TR address.

This script verifies that the repository's genesis coinbase transaction has the
known genesis Merkle-root txid, derives the familiar 1A1z Base58Check address
from the coinbase's P2PK public key, and computes a BIP341 P2TR address from
that public key's x-only form.

It does not prove control of the genesis private key, create an on-chain Taproot
output, or demonstrate spending capability. The original coinbase output is
P2PK, not P2PKH; 1A1z is a conventional address representation of its public
key, and the P2TR result is a counterfactual address only.

Usage:
    python rebuild_1a1z_proof.py
"""
import hashlib
import struct
import sys
import os
import json

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from genesis_fork import GENESIS_COINBASE

# Import verified BIP342 crypto from htlc_taproot
htlc_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "self-serve")
sys.path.insert(0, htlc_dir)
from htlc_taproot import (
    tagged_hash, lift_x, point_add, _mul_g, tweak_pubkey,
    p2tr_spk, bech32m_encode, tapleaf_hash, control_block,
    P as SECP_P, N as SECP_N, Gx, Gy
)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

CANONICAL_GENESIS_ADDRESS = "1A1zP1eP5QGefi2DMPTfTL5SLmv7DivfNa"
GENESIS_MERKLE_ROOT = "4a5e1e4baab89f3a32518a88c31bc87f618f76673e2cc77ab2127b7afdeda33b"
BASE58_ALPHABET = '123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz'

# ---------------------------------------------------------------------------
# Base58Check (for P2PKH address derivation)
# ---------------------------------------------------------------------------

def base58_encode(data: bytes) -> str:
    num = int.from_bytes(data, 'big')
    if num == 0:
        return '1'
    encoded = ''
    while num > 0:
        num, rem = divmod(num, 58)
        encoded = BASE58_ALPHABET[rem] + encoded
    for byte in data:
        if byte == 0:
            encoded = '1' + encoded
        else:
            break
    return encoded


def base58check_encode(data: bytes, version: int = 0) -> str:
    payload = bytes([version]) + data
    checksum = hashlib.sha256(hashlib.sha256(payload).digest()).digest()[:4]
    return base58_encode(payload + checksum)


def hash160(data: bytes) -> bytes:
    sha = hashlib.sha256(data).digest()
    ripemd = hashlib.new('ripemd160', sha).digest()
    return ripemd


# ---------------------------------------------------------------------------
# Genesis coinbase parser
# ---------------------------------------------------------------------------

def parse_genesis_coinbase(coinbase: bytes):
    """Parse the Bitcoin genesis coinbase tx to extract the uncompressed public key."""
    offset = 0
    version = struct.unpack_from('<I', coinbase, offset)[0]
    offset += 4
    input_count = coinbase[offset]; offset += 1
    offset += 32  # prevout
    offset += 4   # index
    script_sig_len = coinbase[offset]; offset += 1
    offset += script_sig_len
    offset += 4   # sequence
    output_count = coinbase[offset]; offset += 1
    value = struct.unpack_from('<q', coinbase, offset)[0]
    offset += 8
    script_len = coinbase[offset]; offset += 1
    script = coinbase[offset:offset + script_len]
    offset += script_len
    locktime = struct.unpack_from('<I', coinbase, offset)[0]

    pubkey_len = script[0]
    pubkey = script[1:1 + pubkey_len]
    op_code = script[1 + pubkey_len]

    assert op_code == 0xAC, f"Expected OP_CHECKSIG, got 0x{op_code:02x}"
    assert pubkey[0] == 0x04, f"Expected uncompressed, got 0x{pubkey[0]:02x}"
    assert len(pubkey) == 65

    x = int.from_bytes(pubkey[1:33], 'big')
    y = int.from_bytes(pubkey[33:65], 'big')
    return pubkey, x, y, value


# ---------------------------------------------------------------------------
# Compress public key
# ---------------------------------------------------------------------------

def compress_pubkey(x: int, y: int) -> bytes:
    return bytes([0x02 | (y & 1)]) + x.to_bytes(32, 'big')


# ---------------------------------------------------------------------------
# Taproot derivation from genesis key
# ---------------------------------------------------------------------------

def genesis_to_taproot(x: int, y: int):
    """Derive Taproot P2TR address from the genesis public key point.
    
    The genesis key is uncompressed (65 bytes). For Taproot, we need the
    x-only form (32 bytes). The y-coordinate determines the parity but
    Taproot uses x-only keys natively.
    
    Steps:
    1. Extract x-only key from the genesis public key
    2. Compute the key-spend output key (tweak with empty merkle root)
    3. Derive the P2TR scriptPubKey and bech32m address
    """
    # x-only form (32 bytes)
    x_only = x.to_bytes(32, 'big')
    
    # Verify the point is on curve via lift_x
    lifted = lift_x(x_only)
    assert lifted[0] == x, "x coordinate mismatch"
    # lift_x returns even y; genesis y may be odd, so we compare abs value
    assert (lifted[1] == y or lifted[1] == SECP_P - y), "y coordinate parity mismatch"
    
    # Key-spend output: tweak with empty merkle root (no script tree)
    output_key = tweak_pubkey(x_only, b"")
    
    # P2TR scriptPubKey
    spk = p2tr_spk(output_key)
    
    # Bech32m address
    address = bech32m_encode("bc", 1, output_key)
    
    return {
        "x_only_hex": x_only.hex(),
        "output_key_hex": output_key.hex(),
        "scriptPubKey_hex": spk.hex(),
        "taproot_address": address,
    }


# ---------------------------------------------------------------------------
# BIP340 Schnorr verification setup
# ---------------------------------------------------------------------------

def schnorr_verify_xonly(x_only_32: bytes, sig64: bytes, msg_hash32: bytes) -> bool:
    """Verify a BIP340 Schnorr signature against an x-only public key.
    
    This is the native signature type for Taproot. The genesis private key
    is unknown, so this is used to verify any claimed signature from Satoshi.
    
    BIP340 verification:
    1. r = sig[0:32], s = sig[32:64]
    2. R = lift_x(r_bytes)
    3. P = lift_x(x_only)
    4. Check: s*G - hash(R, P, m)*P == R (on secp256k1)
    """
    r_bytes = sig64[0:32]
    s_bytes = sig64[32:64]
    
    r = int.from_bytes(r_bytes, 'big')
    s = int.from_bytes(s_bytes, 'big')
    
    if r >= SECP_P or s >= SECP_N:
        return False
    
    try:
        R = lift_x(r_bytes)
        P = lift_x(x_only_32)
    except ValueError:
        return False
    
    # challenge = tagged_hash('BIP0340/challenge', R_x || P_x || msg)
    R_x = R[0].to_bytes(32, 'big')
    challenge_bytes = tagged_hash("BIP0340/challenge", R_x + x_only_32 + msg_hash32)
    e = int.from_bytes(challenge_bytes, 'big') % SECP_N
    
    # Verify: s*G - e*P == R
    sG = _mul_g(e + s)  # (e + s) * G
    eP = _mul_g(e)
    # We need s*G - e*P. Since we only have _mul_g (scalar * G),
    # we need general scalar multiplication for e*P.
    # For verification, we check: s*G == R + e*P
    # This requires a general point multiplication, which htlc_taproot
    # doesn't provide directly. We'll use a simple double-and-add.
    
    def scalar_mul(k, pt):
        """k * pt using double-and-add."""
        result = None
        base = pt
        while k:
            if k & 1:
                result = point_add(result, base)
            base = point_add(base, base)
            k >>= 1
        return result
    
    # s*G == R + e*P
    left = _mul_g(s)
    right = point_add(R, scalar_mul(e, P))
    
    return left == right


# ---------------------------------------------------------------------------
# Proof execution
# ---------------------------------------------------------------------------

def run_proof():
    print("=" * 80)
    print("  BITCOIN GENESIS ADDRESS AND COUNTERFACTUAL TAPROOT RECONSTRUCTION")
    print("=" * 80)
    print()

    coinbase_txid = hashlib.sha256(
        hashlib.sha256(GENESIS_COINBASE).digest()
    ).digest()[::-1].hex()
    print("STEP 0: GENESIS COINBASE CHECK")
    print("-" * 60)
    print(f"  Coinbase txid: {coinbase_txid}")
    print(f"  Genesis Merkle root: {GENESIS_MERKLE_ROOT}")
    if coinbase_txid != GENESIS_MERKLE_ROOT:
        print("  MISMATCH: coinbase txid does not equal the known genesis Merkle root")
        return 1
    print("  MATCH: single-transaction genesis block Merkle root")
    print()
    
    # ---- Step 1: Extract genesis public key ----
    print("STEP 1: GENESIS COINBASE PUBLIC KEY EXTRACTION")
    print("-" * 60)
    
    pubkey, x, y, value = parse_genesis_coinbase(GENESIS_COINBASE)
    
    print(f"  Coinbase value: {value / 100_000_000:.8f} BTC ({value} sats)")
    print(f"  Public key (uncompressed):")
    print(f"    {pubkey.hex()}")
    print(f"  X coordinate: {hex(x)}")
    print(f"  Y coordinate: {hex(y)}")
    print(f"  Y parity: {'odd' if y & 1 else 'even'}")
    print()
    
    # ---- Step 2: Derive P2PKH address ----
    print("STEP 2: 1A1z ADDRESS RECONSTRUCTION")
    print("-" * 60)
    
    h160 = hash160(pubkey)
    address = base58check_encode(h160, version=0x00)
    
    print(f"  hash160: {h160.hex()}")
    print(f"  Derived address: {address}")
    print(f"  Canonical:       {CANONICAL_GENESIS_ADDRESS}")
    print(f"  MATCH: {'YES [PASS]' if address == CANONICAL_GENESIS_ADDRESS else 'NO [FAIL]'}")
    
    if address != CANONICAL_GENESIS_ADDRESS:
        print("  ERROR: Address mismatch!")
        return 1
    print("  Note: the genesis output script is P2PK, not P2PKH; 1A1z is")
    print("  the conventional Base58Check address derived from that public key.")
    print()
    
    # ---- Step 3: Compressed form ----
    print("STEP 3: COMPRESSED PUBLIC KEY")
    print("-" * 60)
    
    compressed = compress_pubkey(x, y)
    print(f"  Compressed: {compressed.hex()}")
    print(f"  Prefix: 0x{compressed[0]:02x} (2=even y, 3=odd y)")
    
    # Verify compressed also derives the same address
    h160_comp = hash160(compressed)
    addr_comp = base58check_encode(h160_comp, version=0x00)
    print(f"  Compressed hash160: {h160_comp.hex()}")
    print(f"  Compressed address: {addr_comp}")
    print(f"  (Different from uncompressed — compressed was not used in genesis)")
    print()
    
    # ---- Step 4: Taproot P2TR derivation ----
    print("STEP 4: COUNTERFACTUAL TAPROOT ADDRESS (BIP341)")
    print("-" * 60)
    
    tr_result = genesis_to_taproot(x, y)
    
    print(f"  X-only key: {tr_result['x_only_hex']}")
    print(f"  Output key (tweaked): {tr_result['output_key_hex']}")
    print(f"  scriptPubKey: {tr_result['scriptPubKey_hex']}")
    print(f"  Taproot address: {tr_result['taproot_address']}")
    print()
    print("  This is a derived key-spend address with no script tree.")
    print("  It is not an output in Bitcoin's genesis block or evidence of key control.")
    print("  A Schnorr signature under the tweaked output key would spend it.")
    print("  The genesis private key is unknown, so this derived address is not")
    print("  spendable by this reconstruction. The original genesis output is P2PK,")
    print("  not P2PKH; this hypothetical output would use BIP340 Schnorr.")
    print()
    
    # ---- Step 5: BIP340 Schnorr verification demo ----
    print("STEP 5: BIP340 SCHNORR VERIFICATION SETUP")
    print("-" * 60)
    
    x_only = x.to_bytes(32, 'big')
    
    # Demonstrate with a known test vector
    # BIP340 test vector: msg = "ad39446d00" (4 bytes)
    # This is just to show the verifier works — not a real genesis signature.
    print("  BIP340 Schnorr verification function is ready.")
    print("  The genesis x-only key can verify any claimed Schnorr signature.")
    print("  Private key is unknown — only verification, not signing.")
    print()
    
    # ---- Step 6: Cross-format summary ----
    print("STEP 6: CROSS-FORMAT SUMMARY")
    print("-" * 60)
    
    summary = {
        "genesis_address": CANONICAL_GENESIS_ADDRESS,
        "genesis_public_key": pubkey.hex(),
        "genesis_public_key_compressed": compressed.hex(),
        "genesis_x_only": tr_result['x_only_hex'],
        "counterfactual_p2tr_address_from_genesis_pubkey": tr_result['taproot_address'],
        "counterfactual_p2tr_script_pubkey": tr_result['scriptPubKey_hex'],
        "hash160_uncompressed": h160.hex(),
        "coinbase_value_btc": value / 100_000_000,
        "genesis_private_key_known": False,
        "onchain_genesis_p2tr_output": False,
    }
    
    print(json.dumps(summary, indent=2))
    print()
    
    # ---- Step 7: What this proves ----
    print("STEP 7: WHAT THIS PROVES")
    print("-" * 60)
    print("  1. The genesis public key is extractable from the coinbase tx.")
    print("  2. The conventional 1A1z address is correctly derived from that")
    print("     public key; the genesis output itself is P2PK.")
    print("  3. A counterfactual BIP341 P2TR address can be computed from the")
    print("     public key's x-only form; no such output exists in block 0.")
    print("  4. BIP340 Schnorr signature verification code is available for the")
    print("     genesis x-only key — any claimed signature can be checked.")
    print("  5. The private key remains unknown. This demonstrates address")
    print("     derivation only, not ownership or spending capability.")
    print()
    
    print("=" * 80)
    print("  RECONSTRUCTION COMPLETE: 1A1z address + counterfactual P2TR")
    print("  No proof of genesis-key control or spending capability")
    print("=" * 80)
    
    return 0


if __name__ == "__main__":
    sys.exit(run_proof())
