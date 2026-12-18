#!/usr/bin/env python3
"""
ScalarWaze Spooky Nonce — arctan(2) phase entanglement + Berry phase wormholes.

This explores nonce ordering across seven Fano domains. It does not invert
RandomX, break rx/0, or guarantee blocks. Hash work and block validity remain
unchanged; at each enabled step, a primary nonce and extra nonce may be tried.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import random
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

ROOT = Path(__file__).resolve().parents[1]
ARTIFACT = ROOT / "public" / "treasure" / "scalarwaze-spooky-nonce.json"

PHASE_ATAN2 = math.atan(2)
DOMAIN_COUNT = 7
MAX_NONCE = 2**32

SPOOKY_HONESTY = (
    "Spooky nonce pairs use arctan(2) phase entanglement and ancillary Berry phase "
    "along longitudinal scalar wormhole domains. Orchestration reorders nonce trials — "
    "RandomX validity unchanged; no PoW break."
)

BECH32_ALPHABET = "qpzry9x8gf2tvdw0s3jn54khce6mua7l"


def hash160(public_key: bytes) -> bytes:
    return hashlib.new("ripemd160", hashlib.sha256(public_key).digest()).digest()


def bech32_polymod(values: List[int]) -> int:
    generators = (0x3B6A57B2, 0x26508E6D, 0x1EA119FA, 0x3D4233DD,
                  0x2A1462B3)
    checksum = 1
    for value in values:
        top = checksum >> 25
        checksum = ((checksum & 0x1FFFFFF) << 5) ^ value
        for index, generator in enumerate(generators):
            if (top >> index) & 1:
                checksum ^= generator
    return checksum


def bech32_hrp_expand(hrp: str) -> List[int]:
    return [ord(character) >> 5 for character in hrp] + [0] + [
        ord(character) & 31 for character in hrp
    ]


def bech32_convert_bits(data: bytes, from_bits: int, to_bits: int) -> List[int]:
    accumulator = 0
    bit_count = 0
    result = []
    maximum = (1 << to_bits) - 1
    for value in data:
        accumulator = (accumulator << from_bits) | value
        bit_count += from_bits
        while bit_count >= to_bits:
            bit_count -= to_bits
            result.append((accumulator >> bit_count) & maximum)
    if bit_count:
        result.append((accumulator << (to_bits - bit_count)) & maximum)
    return result


def bech32_encode(hrp: str, witness_version: int, program: bytes) -> str:
    values = [witness_version] + bech32_convert_bits(program, 8, 5)
    checksum_values = bech32_hrp_expand(hrp) + values + [0] * 6
    polymod = bech32_polymod(checksum_values) ^ 1
    checksum = [(polymod >> (5 * (5 - index))) & 31 for index in range(6)]
    return hrp + "1" + "".join(
        BECH32_ALPHABET[value] for value in values + checksum
    )


def base58check_encode(payload: bytes) -> str:
    """Encode versioned Base58Check payload for P2PKH addresses."""
    leading_zeroes = len(payload) - len(payload.lstrip(b"\x00"))
    checksum = hashlib.sha256(hashlib.sha256(payload).digest()).digest()[:4]
    encoded = payload + checksum
    if not encoded:
        return ""
    base = 58
    digits = [0]
    for byte in encoded:
        carry = byte
        for index in range(len(digits)):
            carry += 256 * digits[index]
            digits[index] = carry % base
            carry //= base
        while carry:
            digits.append(carry % base)
            carry //= base
    result = "1" * leading_zeroes
    return result + "".join("123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
                            [digit] for digit in reversed(digits))


def nonce_address_views(nonce: int) -> Dict[str, Any]:
    """Derive public address fingerprints from a nonce-sized private scalar."""
    if not 1 <= nonce < 2**32:
        raise ValueError("nonce must be a 32-bit unsigned integer")

    import secp256k1

    point = secp256k1.priv_to_pub(nonce)
    compressed = secp256k1.compress(point)
    program = hash160(compressed)
    return {
        "forkPkhLock": "00" + program.hex(),
        "bitcoinP2WPKH": bech32_encode("bc", 0, program),
        "bitcoinP2PKH": base58check_encode(b"\x00" + program),
    }

FANO_LINES = (
    (0, 1, 3),
    (1, 2, 4),
    (2, 3, 5),
    (3, 4, 6),
    (4, 5, 0),
    (5, 6, 1),
    (6, 0, 2),
)


def epr_pair_hash(blob_hex: str, height: int, domain: int, wormhole_tick: int) -> str:
    """Correlate primary and extra nonce domains."""
    msg = f"spooky-epr|blob={blob_hex[:64]}|h={height}|d={domain}|τ={wormhole_tick}"
    return hashlib.sha256(msg.encode()).hexdigest()


def ancillary_lift(poc: float, domain: int) -> List[float]:
    """Build a normalized 7D ancillary coordinate."""
    base = max(0.0, min(1.0, poc))
    coords = []
    for vertex in range(DOMAIN_COUNT):
        angle = PHASE_ATAN2 * (vertex + 1) / DOMAIN_COUNT + base * math.pi
        coords.append(abs(math.sin(angle)))
    total = sum(coords) or 1.0
    return [coordinate / total for coordinate in coords]


def berry_phase_increment(
    coords: List[float],
    prev_coords: Optional[List[float]],
) -> float:
    """Compute a discrete Berry phase increment along successive 7D lifts."""
    if prev_coords is None or len(prev_coords) != len(coords):
        return PHASE_ATAN2 / DOMAIN_COUNT

    gamma = 0.0
    for previous, current in zip(prev_coords, coords):
        if previous > 1e-9 and current > 1e-9:
            gamma += math.atan2(current - previous, previous + current)
    return gamma


def longitudinal_wormhole_phase(tick: int, balance: float = 1.0) -> float:
    """Return the longitudinal scalar wormhole displacement in radians."""
    return (tick * PHASE_ATAN2 * balance) % (2.0 * math.pi)


def intanglement_phase(
    epr_hex: str,
    wormhole_phase: float,
    berry_accum: float,
) -> float:
    """Return the arctan(2) phase-entanglement angle for nonce stepping."""
    seed = int(epr_hex[:8], 16) / float(16**8)
    return PHASE_ATAN2 + wormhole_phase + berry_accum + seed * PHASE_ATAN2


class SpookyNonceSearcher:
    """EPR-entangled primary and extra nonce search across Fano domains."""

    def __init__(self, seed: Optional[int] = None) -> None:
        rng = random.Random(seed)
        self.primary_nonce = rng.randint(0, MAX_NONCE - 1)
        self.extra_nonce = rng.randint(0, MAX_NONCE - 1)
        self.domain = 0
        self.wormhole_tick = 0
        self.berry_accum = 0.0
        self._prev_ancillary: Optional[List[float]] = None
        self.pairs_tested = 0

    def next_pair(
        self,
        blob_hex: str,
        height: int = 0,
        poc: float = 0.0,
        balance: float = 1.0,
    ) -> Tuple[int, int]:
        """Return an entangled (primary_nonce, extra_nonce) pair."""
        epr = epr_pair_hash(blob_hex, height, self.domain, self.wormhole_tick)
        wormhole = longitudinal_wormhole_phase(self.wormhole_tick, balance)
        ancillary = ancillary_lift(poc, self.domain)
        berry_step = berry_phase_increment(ancillary, self._prev_ancillary)
        self.berry_accum = (self.berry_accum + berry_step) % (2.0 * math.pi)
        self._prev_ancillary = ancillary

        theta = intanglement_phase(epr, wormhole, self.berry_accum)
        entangle = int(epr[8:16], 16)

        primary_step = max(1, int((MAX_NONCE // 2**12) * abs(math.cos(theta))))
        extra_step = max(1, int((MAX_NONCE // 2**12) * abs(math.sin(theta + PHASE_ATAN2))))

        self.primary_nonce = (self.primary_nonce + primary_step) % MAX_NONCE
        self.extra_nonce = ((entangle ^ self.primary_nonce) + extra_step) % MAX_NONCE

        self.domain = (self.domain + 1) % DOMAIN_COUNT
        self.wormhole_tick += 1
        self.pairs_tested += 1
        return self.primary_nonce, self.extra_nonce

    def nonces_to_try(
        self,
        blob_hex: str,
        height: int = 0,
        poc: float = 0.0,
    ) -> List[int]:
        """Return the primary nonce first, followed by the extra nonce."""
        primary, extra = self.next_pair(blob_hex, height=height, poc=poc)
        if primary == extra:
            return [primary]
        return [primary, extra]

    def state(
        self,
        blob_hex: str = "",
        height: int = 0,
        poc: float = 0.0,
    ) -> Dict[str, Any]:
        epr = epr_pair_hash(blob_hex, height, self.domain, self.wormhole_tick)
        wormhole = longitudinal_wormhole_phase(self.wormhole_tick)
        ancillary = ancillary_lift(poc, self.domain)
        theta = intanglement_phase(epr, wormhole, self.berry_accum)
        domain_labels = ("alpha", "beta", "gamma", "delta", "epsilon", "zeta", "eta")
        return {
            "kind": "scalarwaze-spooky-nonce",
            "version": "1.0.0",
            "updatedAt": datetime.now(timezone.utc).isoformat(),
            "honesty": SPOOKY_HONESTY,
            "phaseAtan2Rad": PHASE_ATAN2,
            "phaseAtan2Deg": round(math.degrees(PHASE_ATAN2), 4),
            "eprPairHash": epr,
            "wormholeTick": self.wormhole_tick,
            "wormholePhaseRad": round(wormhole, 6),
            "berryAccumRad": round(self.berry_accum, 6),
            "intanglementThetaRad": round(theta, 6),
            "domain": self.domain,
            "domainLabel": domain_labels[self.domain],
            "primaryNonce": self.primary_nonce,
            "extraNonce": self.extra_nonce,
            "nonceAddressViews": {
                "primary": nonce_address_views(self.primary_nonce),
                "extra": nonce_address_views(self.extra_nonce),
                "notice": (
                    "These are address fingerprints only, not wallets. "
                    "The nonce-sized scalars have only 32 bits of entropy and "
                    "are brute-forceable; never fund these addresses."
                ),
            },
            "pairsTested": self.pairs_tested,
            "ancillaryCoords": [round(coordinate, 4) for coordinate in ancillary],
            "rails": [
                "theta = arctan(2) + Delta_tau_wormhole + gamma_Berry + EPR seed",
                "extra_nonce = EPR XOR primary + sin(theta) step",
                "Seven Fano domains - longitudinal scalar wormhole traversal",
                SPOOKY_HONESTY,
            ],
        }

    def write_artifact(
        self,
        blob_hex: str = "",
        height: int = 0,
        poc: float = 0.0,
    ) -> None:
        ARTIFACT.parent.mkdir(parents=True, exist_ok=True)
        ARTIFACT.write_text(
            json.dumps(self.state(blob_hex, height, poc), indent=2) + "\n",
            encoding="utf-8",
        )


def main() -> int:
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))

    from scripts.scalarwaze_poc import compute_poc

    parser = argparse.ArgumentParser(description="ScalarWaze spooky nonce optimizer")
    parser.add_argument("--blob", default="00" * 80)
    parser.add_argument("--height", type=int, default=0)
    parser.add_argument("--hashrate", type=float, default=1950.0)
    parser.add_argument("--seed", type=int, default=None)
    parser.add_argument("--primary-nonce", type=int, default=None)
    parser.add_argument("--extra-nonce", type=int, default=None)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()

    demo = [{"hashrate": args.hashrate * (0.9 + 0.02 * index)} for index in range(7)]
    poc = compute_poc(demo)
    searcher = SpookyNonceSearcher(seed=args.seed)
    if args.primary_nonce is not None or args.extra_nonce is not None:
        if args.primary_nonce is None or args.extra_nonce is None:
            parser.error("--primary-nonce and --extra-nonce must be used together")
        if not 0 <= args.primary_nonce < 2**32:
            parser.error("--primary-nonce must be in the range [0, 4294967295]")
        if not 0 <= args.extra_nonce < 2**32:
            parser.error("--extra-nonce must be in the range [0, 4294967295]")
        searcher.primary_nonce = args.primary_nonce
        searcher.extra_nonce = args.extra_nonce
        primary, extra = args.primary_nonce, args.extra_nonce
    else:
        primary, extra = searcher.next_pair(args.blob, height=args.height, poc=poc)
    state = searcher.state(args.blob, height=args.height, poc=poc)
    state["samplePair"] = {"primary": primary, "extra": extra, "poc": round(poc, 6)}
    searcher.write_artifact(args.blob, args.height, poc)

    if args.json:
        print(json.dumps(state, indent=2))
    else:
        print(
            f"theta=arctan(2)={PHASE_ATAN2:.4f} rad "
            f"pair=({primary}, {extra}) gamma={state['berryAccumRad']}"
        )
        for label, nonce in (("primary", primary), ("extra", extra)):
            views = nonce_address_views(nonce)
            print(f"{label} Bitcoin P2WPKH: {views['bitcoinP2WPKH']}")
            print(f"{label} fork PKH lock: {views['forkPkhLock']}")
        print(f"Wrote {ARTIFACT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
