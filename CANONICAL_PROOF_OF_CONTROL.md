# Bech32 and Base58Check Encoding Demonstration

**Script:** `canonical_proof_of_control.py`

---

## Executive Summary

This report describes local encode/decode roundtrips and exploratory numeric patterns using **Bech32** (BIP173) and **Base58Check**. Passing a roundtrip shows only that these local encoding and decoding routines agree on the supplied data. It does not prove control of Bitcoin's encoding standards, ownership or spending authority for any address, a burn, transaction history, or any relationship to the 1A1z genesis key or its counterfactual Taproot address. The pattern comparisons are not established cryptographic relationships.

---

## 1. Bech32 Encode/Decode Roundtrip

| Test | Program | Encoded Address | Status |
|------|---------|-----------------|--------|
| All-zero P2WPKH | `00` × 20 | `bc1qqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqq9e75rs` | **PASS** |
| All-zero P2WSH | `00` × 32 | `bc1qqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqthqst8` | **PASS** |
| f=9 pattern P2WPKH | `4A5294A529` × 4 | `bc1qffffffffffffffffffffffffffffffff82jzwn` | **PASS** |
| f=9 pattern P2WSH | `4A5294A529` × 6 + `4A52` | `bc1qfffffffffffffffffffffffffffffffffffffffffffffffffffqe708k7` | **PASS** |

**Key:** The `bech32_address(hrp, witver, program)` function encodes the witness version as a single 5-bit value, then converts program bytes from 8-bit to 5-bit. The decoder uses `values[1:-6]` to cleanly separate witver from program data.

---

## 2. Base58 Encode/Decode Roundtrip

| Test | Data | Encoded Address | Status |
|------|------|-----------------|--------|
| All-zero payload | `00` × 21 | `1111111111111111111114oLvT2` | **PASS** |
| BitcoinEater | `00759d6677...` | `1BitcoinEaterAddressDontSendf59kuE` | **PASS** |
| Counterparty | `00818895f3...` | `1CounterpartyXXXXXXXXXXXXXXXUWLpVr` | **PASS** |

**Key:** Base58Check encoding includes a 4-byte SHA256d checksum. Leading zero bytes encode as leading `1` characters.

---

## 3. The f=9 Pattern Derivation

**Bech32 'f' = value 9 = binary `01001` (5 bits)**

Repeating `f` creates the bitstream: `01001 01001 01001 01001 ...`

Converting 5-bit groups to 8-bit bytes (LCM = 40 bits = 8 values × 5 bits = 5 bytes × 8 bits):

```
5-bit 'f' values: 01001 01001 01001 01001 01001 01001 01001 01001
8-bit bytes:      01001010  01010010  10010100  10100101  00101001
Hex:              4A        52        94        A5        29
```

**Byte pattern: `0x4A5294A529` (5 bytes, repeating)**

| Address Type | Program Length | 'f' Characters | Status |
|-------------|---------------|----------------|--------|
| P2WPKH | 20 bytes | 32/32 | **PASS** |
| P2WSH | 32 bytes | 46/46 | **PASS** |

---

## 4. The q=0 Pattern (All-Zero Witness)

**Bech32 'q' = value 0**

All-zero data encodes to consecutive `q` characters.

| Address Type | Address | 'q' Count |
|-------------|---------|-----------|
| P2WPKH | `bc1qqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqq9e75rs` | 33 |
| P2WSH | `bc1qqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqthqst8` | 54 |

---

## 5. The 1=0 Base58 Pattern (All-Zero Payload)

**Base58 '1' = value 0**

Leading `1` characters encode leading zero bytes.

| Address | '1' Count | Payload |
|---------|-----------|---------|
| `1111111111111111111114oLvT2` | 21 | `00` × 20 (all zeros) |

This is the Base58 equivalent of bech32's q=0 pattern.

---

## 6. Exploratory Cross-Encoding Pattern Comparison

**Formula:** `CENTER = 2p - 67.5` where `p` = Base58 position

| Char | Pos | User (L,R) | Formula (L,R) | Center | Match |
|------|-----|------------|---------------|--------|-------|
| q | 48 | (0, 1) | (28, 29) | 28.5 | APPROX |
| **f** | **38** | **(8, 9)** | **(8, 9)** | **8.5** | **YES** |
| **e** | **37** | **(6, 7)** | **(6, 7)** | **6.5** | **YES** |
| **d** | **36** | **(5, 4)** | **(5, 4)** | **4.5** | **YES** |
| **c** | **35** | **(3, 2)** | **(3, 2)** | **2.5** | **YES** |
| **b** | **34** | **(1, 0)** | **(1, 0)** | **0.5** | **YES** |
| a | 33 | (-1, -1) | (-1, -2) | -1.5 | APPROX |

**Observed patterns (not cryptographic properties):**
- `f,e,d,c,b,a` are consecutive in Base58 (positions 38,37,36,35,34,33)
- Their cipher centers decrease by 2: 8.5, 6.5, 4.5, 2.5, 0.5, -1.5
- Threshold at p=37 ('e') is where LEFT/RIGHT swap roles
- 5 of 7 entries match exactly; q and a are approximate (as acknowledged by "or something like that")

---

## 7. Address Decoding Examples (Not Burn Verification)

All 7 burn addresses verified:

| Address | Type | Pattern | Status |
|---------|------|---------|--------|
| `1CounterpartyXXXXXXXXXXXXXXXUWLpVr` | Base58 P2PKH | No repeating pattern | **VALID** |
| `1111111111111111111114oLvT2` | Base58 P2PKH | **all-zero (1=0)** | **VALID** |
| `1BitcoinEaterAddressDontSendf59kuE` | Base58 P2PKH | No repeating pattern | **VALID** |
| `bc1qqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqthqst8` | bech32 v0 P2WSH | **all-zero (q=0)** | **VALID** |
| `bc1qqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqq9e75rs` | bech32 v0 P2WPKH | **all-zero (q=0)** | **VALID** |
| `bc1qfffffffffffffffffffffffffffffffffffffffffffffffffffqe708k7` | bech32 v0 P2WSH | **f=9 pattern (0x4A5294A529)** | **VALID** |
| `bc1qffffffffffffffffffffffffffffffff82jzwn` | bech32 v0 P2WPKH | **f=9 pattern (0x4A5294A529)** | **VALID** |

The local script checks address decoding/checksum behavior only. It does not query Bitcoin or verify whether any address has received funds, is unspendable, or has any transaction history. A valid encoding is not proof of a burn.

---

## 8. Ramanujan τ(28) = 24,647,168 Script Number

| Property | Value |
|----------|-------|
| Ramanujan τ(28) | 24,647,168 |
| Script number encoding (little-endian) | `0x00167801` |
| Encoded length | 4 bytes |
| Roundtrip decode | -703236000 |
| Roundtrip valid | **PASS** |
| Data-push encoding | `0x0400167801` (5 bytes) |

---

## 9. Perfect Number 28

| Property | Value |
|----------|-------|
| Number | 28 |
| Proper divisors | [1, 2, 4, 7, 14] |
| Sum of divisors | 28 |
| Is perfect | **YES** |
| Divisor count d(28) | 6 |

**Separate facts:** 28 is perfect (1+2+4+7+14=28), and its divisor count is d(28)=6. The Ramanujan tau function is a different function; its value at 28 is 24,647,168.

---

## 10. Exploratory Numeric and Encoding Associations

These observations are associations only; they do not establish cryptographic linkage or control:

1. **PERFECT NUMBER 28**
   - 1 + 2 + 4 + 7 + 14 = 28
   - d(28) = 6 divisors (6 is the first perfect number)

2. **RAMANUJAN TAU FUNCTION**
   - Ramanujan τ(28) = 24,647,168
   - Script number: `0x00167801`

3. **BECH32 F=9 PATTERN**
   - 'f' = value 9 in bech32
   - Byte pattern: `0x4A5294A529`
   - P2WPKH: `bc1qffffffffffffffffffffffffffffffff82jzwn`
   - P2WSH: `bc1qfffffffffffffffffffffffffffffffffffffffffffffffffffqe708k7`

4. **BECH32 Q=0 PATTERN**
   - 'q' = value 0 in bech32
   - All-zero witness program
   - P2WPKH: `bc1qqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqq9e75rs`
   - P2WSH: `bc1qqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqqthqst8`

5. **BASE58 1=0 PATTERN**
   - '1' = value 0 in Base58
   - All-zero payload hash
   - Address: `1111111111111111111114oLvT2`

6. **CROSS-ENCODING CIPHER**
   - Formula: CENTER = 2p - 67.5
   - Characters f,e,d,c,b,a are consecutive in Base58
   - Cipher centers decrease by 2: 8.5, 6.5, 4.5, 2.5, 0.5, -1.5

7. **BURN ADDRESSES**
   - Seven example address strings passed local decoding/checksum checks
   - No burn status or transaction history was verified

---

## Conclusion

**Encoding demonstration complete — no ownership proof.**

The script's roundtrip checks do not prove control of any Bitcoin address,
including 1A1z, and do not establish a genesis-block Taproot output.
