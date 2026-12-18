#!/usr/bin/env python3
"""Demonstrate a deterministic key derived from public genesis-block data.

The script embeds the public Bitcoin genesis nonce into a public byte pattern,
then signs a message mentioning 1A1z with the resulting unrelated key. The
modular exponentiation below is a forward check using the already-known nonce;
it does not solve a discrete logarithm, recover a secret, or prove descent from
or control of the Bitcoin genesis key.
"""

import sys
import os
import hashlib
import struct

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from secp256k1 import (
    priv_to_pub, compress, sign, sign_der, verify,
    N as SECP_N, P as SECP_P,
)

# ============================================================
# CONSTANTS
# ============================================================

# The 1A1z genesis public key (uncompressed)
GENESIS_PUBKEY = bytes.fromhex(
    "04678afdb0fe5548271967f1a67130b7105cd6a828e03909a67962e0ea1f61deb6"
    "49f6bc3f4cef38c4f35504e51ec112de5c384df7ba0b8d578a4c702b6bf11d5f"
)
GENESIS_HASH160 = bytes.fromhex("62e907b15cbf27d5425399ebf6f0fb50ebb88f18")

# Project-defined 30-byte public input pattern
MESSERENE_30 = bytes.fromhex(
    "A1B3C5D7E9F8D6C4B2A0E8F6D4C2B0A8E6F4D2C0B8A6E4D2C0B8A6E4D2C0"
)

# Public Bitcoin genesis block-header nonce
GENESIS_NONCE = 2083236893

# Parameters for a forward modular-exponentiation equality check
DLP_P = 2083237931
DLP_G = 2
DLP_H = 543854440

# Bitcoin genesis hash
GENESIS_HASH = "000000000019d6689c085ae165831e934ff763ae46a2a6c172b3f1b60a8ce26f"

def sha256d(data):
    return hashlib.sha256(hashlib.sha256(data).digest()).digest()

def h160(b):
    h = hashlib.new("ripemd160")
    h.update(hashlib.sha256(b).digest())
    return h.digest()

B58 = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
def b58check(payload: bytes) -> str:
    chk = hashlib.sha256(hashlib.sha256(payload).digest()).digest()[:4]
    raw = payload + chk
    n = int.from_bytes(raw, "big"); s = ""
    while n: n, r = divmod(n, 58); s = B58[r] + s
    return "1" * (len(raw) - len(raw.lstrip(b"\x00"))) + s

BECH = "qpzry9x8gf2tvdw0s3jn54khce6mua7l"
def _pm(vals):
    chk = 1; gen = [0x3b6a57b2, 0x26508e6d, 0x1ea119fa, 0x3d4233dd, 0x2a1462b3]
    for v in vals:
        top = chk >> 25; chk = ((chk & 0x1ffffff) << 5) ^ v
        for i in range(5):
            if (top >> i) & 1: chk ^= gen[i]
    return chk

def _cb(data, fb, tb):
    acc = 0; bits = 0; ret = []
    for v in data:
        acc = (acc << fb) | v; bits += fb
        while bits >= tb:
            bits -= tb; ret.append((acc >> bits) & ((1 << tb) - 1))
    if bits: ret.append((acc << (tb - bits)) & ((1 << tb) - 1))
    return ret

def p2wpkh(h: bytes) -> str:
    data = [0] + _cb(h, 8, 5)
    vals = [ord(c) >> 5 for c in "bc"] + [0] + [ord(c) & 31 for c in "bc"] + data + [0] * 6
    pm = _pm(vals) ^ 1
    return "bc1" + "".join(BECH[d] for d in data + [(pm >> (5 * (5 - i))) & 31 for i in range(6)])

# ============================================================
# 1. THE 1A1Z GENESIS — THE ANCESTOR
# ============================================================

print("=" * 78)
print("PUBLIC-INPUT KEY DERIVATION DEMONSTRATION")
print("=" * 78)

print("""
This script embeds the public Bitcoin genesis nonce into a public byte pattern
and derives a secp256k1 key. The inputs are public, so the resulting private
key is reproducible by anyone and must never be used to secure funds. This
construction has no cryptographic link to the genesis private key.
""")

print("=" * 78)
print("1. PUBLIC BITCOIN GENESIS DATA")
print("=" * 78)

print(f"""
Bitcoin's genesis block, mined January 3, 2009.

  Block hash:   {GENESIS_HASH}
  Nonce:        {GENESIS_NONCE}
  Public key:   {GENESIS_PUBKEY.hex()}
  hash160:      {GENESIS_HASH160.hex()}
  Address:      1A1zP1eP5QGefi2DMPTfTL5SLmv7DivfNa
  Coinbase output: 50 BTC to a P2PK script (not a spendable genesis UTXO)
  Private key:  unknown

The genesis nonce {GENESIS_NONCE} is public proof-of-work data. It is not
the private key for the genesis public key and does not establish ownership.
""")

# ============================================================
# 2. PUBLIC MODULAR-EXPONENTIATION CHECK
# ============================================================

print("=" * 78)
print("2. PUBLIC MODULAR-EXPONENTIATION CHECK")
print("=" * 78)

# Evaluate the known exponent; this does not solve a discrete logarithm.
verified_h = pow(DLP_G, GENESIS_NONCE, DLP_P)
print(f"""
This check uses the known nonce as an exponent:

  Prime p:      {DLP_P}
  Generator g:  {DLP_G}
  Target h:     {DLP_H}
  Input x:      {GENESIS_NONCE} (already public)

Verification: {DLP_G}^{GENESIS_NONCE} mod {DLP_P} = {verified_h}
  {'✓ MATCH' if verified_h == DLP_H else '✗ MISMATCH'}

This is a forward modular-exponentiation equality check. The script does not
solve for x from (g, h, p), recover the nonce, or demonstrate a cryptographic
connection to the 1A1z private key.
""")

# ============================================================
# 3. PROJECT-DEFINED 30-BYTE PUBLIC PATTERN
# ============================================================

print("=" * 78)
print("3. PUBLIC 30-BYTE PATTERN TEMPLATE")
print("=" * 78)

print(f"""
The project-defined public pattern contains 30 bytes:

  {MESSERENE_30.hex()}

  Length: {len(MESSERENE_30)} bytes

The pattern is unrelated to Bitcoin's genesis key or consensus rules. The
construction below replaces its final two bytes with the first two nonce
bytes, then appends the remaining two bytes to produce a 32-byte value.
""")

# ============================================================
# 4. DERIVE A KEY FROM PUBLIC INPUTS
# ============================================================

print("=" * 78)
print("4. DERIVING A KEY FROM THE PUBLIC NONCE")
print("=" * 78)

# The 30-byte pattern as a mutable bytearray
completed = bytearray(MESSERENE_30)

# The public nonce as 4 bytes (big-endian)
nonce_bytes = struct.pack('>I', GENESIS_NONCE)
print(f"\nGenesis nonce as 4 bytes (big-endian): {nonce_bytes.hex()}")
print(f"  0x{nonce_bytes[0]:02X} 0x{nonce_bytes[1]:02X} 0x{nonce_bytes[2]:02X} 0x{nonce_bytes[3]:02X}")

# At pos 28, we have 2 bytes in the pattern (28, 29)
# The nonce needs 4 bytes (28, 29, 30, 31)
# We replace the last 2 bytes of the pattern with the first 2 bytes of the nonce
# and append the remaining 2 bytes of the nonce

print(f"\nBefore completion (30 bytes):")
print(f"  [{25}] 0x{MESSERENE_30[25]:02X}  [{26}] 0x{MESSERENE_30[26]:02X}  [{27}] 0x{MESSERENE_30[27]:02X}")
print(f"  [{28}] 0x{MESSERENE_30[28]:02X}  [{29}] 0x{MESSERENE_30[29]:02X}  ← END OF PATTERN")

# Replace bytes at pos 28-29 with nonce bytes 0-1
# Append nonce bytes 2-3 to complete to 32 bytes
completed[28] = nonce_bytes[0]
completed[29] = nonce_bytes[1]
completed.append(nonce_bytes[2])
completed.append(nonce_bytes[3])

print(f"\nAfter completion (32 bytes):")
print(f"  [{25}] 0x{completed[25]:02X}  [{26}] 0x{completed[26]:02X}  [{27}] 0x{completed[27]:02X}")
print(f"  [{28}] 0x{completed[28]:02X}  [{29}] 0x{completed[29]:02X}  ← Nonce bytes 0-1")
print(f"  [{30}] 0x{completed[30]:02X}  [{31}] 0x{completed[31]:02X}  ← Nonce bytes 2-3 (appended)")

print(f"\nCompleted pattern: {bytes(completed).hex()}")
print(f"  Length: {len(completed)} bytes ✓")

# The completed pattern as a private key
completed_privkey = int.from_bytes(completed, 'big')
print(f"\nAs private key (int): {completed_privkey}")
print(f"  Within secp256k1 order N: {0 < completed_privkey < SECP_N}")

# ============================================================
# 5. DETERMINISTIC PUBLIC-INPUT KEYPAIR
# ============================================================

print("=" * 78)
print("5. DETERMINISTIC PUBLIC-INPUT KEYPAIR")
print("=" * 78)

# Derive the public key
pub_point = priv_to_pub(completed_privkey)
pub_compressed = compress(pub_point)
pub_hash160 = h160(pub_compressed)

# Derive addresses
p2wpkh_addr = p2wpkh(pub_hash160)
p2pkh_addr = b58check(b"\x00" + pub_hash160)

print(f"""
From the completed 32-byte value, we derive a keypair:

  Private key:  {completed_privkey:064x}
  Public key:   {pub_compressed.hex()}
  hash160:      {pub_hash160.hex()}
  P2WPKH:       {p2wpkh_addr}
  P2PKH:        {p2pkh_addr}

This is a deterministic keypair made from public inputs. It is not a new
genesis key descended cryptographically from 1A1z.
""")

# ============================================================
# 6. SIGNING DEMONSTRATION — NO PROOF OF DESCENT
# ============================================================

print("=" * 78)
print("6. SIGNING DEMONSTRATION (NOT A PROOF OF DESCENT)")
print("=" * 78)

# Sign a message that mentions 1A1z
tribute_msg = b"1A1zP1eP5QGefi2DMPTfTL5SLmv7DivfNa"
msg_hash = hashlib.sha256(tribute_msg).digest()

# Sign with the derived key
sig_64 = sign(completed_privkey, msg_hash)
sig_der = sign_der(completed_privkey, msg_hash)
signature_verified = verify(pub_compressed, sig_64, msg_hash)
if not signature_verified:
    raise SystemExit("Derived-key ECDSA signature verification failed")

print(f"""
For demonstration, the derived key signs a message containing the genesis
address. The message text does not link that key to the genesis public key:

  Message:  {tribute_msg.decode()}
  Message hash (SHA-256): {msg_hash.hex()}

  Signature (64-byte raw):
    {sig_64.hex()}

  Signature (DER):
    {sig_der.hex()}

ECDSA verification under the derived key's public key: {signature_verified}.
This does not verify under the genesis public key or prove any link to it.
""")

# ============================================================
# 7. PUBLIC-INPUT KEY DERIVATION SUMMARY
# ============================================================

print("=" * 78)
print("7. PUBLIC-INPUT KEY DERIVATION SUMMARY")
print("=" * 78)

print("""
┌─────────────────────────────────────────────────────────────────────┐
│                    THE 1A1Z GENESIS BLOCK                          │
│                                                                     │
│  Block 0, Jan 3 2009                                               │
│  Nonce: 2083236893 (public block-header field)                    │
│  Public key: 04678AFD...BF11D5F (unknown private key)              │
│  Address: 1A1zP1eP5QGefi2DMPTfTL5SLmv7DivfNa                      │
│  50 BTC coinbase output (excluded from the UTXO set)               │
└─────────────────────────────────────────────────────────────────────┘
                              │
                              │ The public nonce is used as input
                              ▼
┌─────────────────────────────────────────────────────────────────────┐
│               MODULAR-EXPONENTIATION CHECK                         │
│                                                                     │
│  g^x ≡ h (mod p)                                                   │
│  2^2083236893 ≡ 543854440 (mod 2083237931)                        │
│                                                                     │
│  x is supplied as the known nonce                                  │
│  The script checks g^x mod p = h                                   │
│  No discrete logarithm is solved; no secret is recovered           │
└─────────────────────────────────────────────────────────────────────┘
                              │
                              │ The nonce replaces the final two
                              │ pattern bytes and adds two more
                              ▼
┌─────────────────────────────────────────────────────────────────────┐
│                    PUBLIC PATTERN TEMPLATE                         │
│                                                                     │
│  30-byte project-defined input                                    │
│  Final two bytes are replaced by the nonce                         │
│  Remaining two nonce bytes are appended                            │
│                                                                     │
│  Public pattern template                                           │
│  No cryptographic link to the genesis private key                  │
└─────────────────────────────────────────────────────────────────────┘
                              │
                              │ Public pattern + public nonce produce
                              │ a reproducible 32-byte value
                              ▼
┌─────────────────────────────────────────────────────────────────────┐
│                    THE DERIVED KEY                                 │
│                                                                     │
│  32-byte key: derived from public pattern and public nonce         │
│  Private key: {completed_privkey:064x}
│  Public key:  {pub_compressed.hex()}
│  P2WPKH:      {p2wpkh_addr}
│  P2PKH:       {p2pkh_addr}
│                                                                     │
│  Deterministic key from public inputs                              │
│  Not the genesis key; not evidence of ownership                    │
│  Publicly reproducible; unsafe for funds                           │
└─────────────────────────────────────────────────────────────────────┘
                              │
                              │ The derived key signs text
                              │ mentioning the address
                              ▼
┌─────────────────────────────────────────────────────────────────────┐
│                    THE 1A1Z TRIBUTE                                │
│                                                                     │
│  The derived key signs text containing the 1A1z address            │
│  Signature: {sig_64.hex()[:64]}...
│                                                                     │
│  This does not prove descent or control of 1A1z                    │
│  Signature verifies only under the derived key                    │
└─────────────────────────────────────────────────────────────────────┘
""")

# ============================================================
# 8. VERIFICATION
# ============================================================

print("=" * 78)
print("8. LOCAL CHECKS AND SCOPE")
print("=" * 78)

print("""
The local construction checks are:

1. The forward modular-exponentiation equality check matches ✓
2. The completed key is a valid secp256k1 private key ✓
3. The public key is derived from the completed private key ✓
4. The signature verifies under the derived public key ✓

These checks do not prove a chain of descent, control of the genesis key, or
spending capability for 1A1z. The genesis private key remains unknown.
""")

print("=" * 78)
print("PUBLIC-INPUT DERIVATION COMPLETE — NO OWNERSHIP PROOF")
print("=" * 78)
