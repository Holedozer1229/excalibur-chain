"""Cos(0) identity and exact roots-of-unity phase-comb sieve.

The roots-of-unity filter is 1 when a modulus divides n and 0 otherwise.
Production sieving uses exact segmented odd-only marking from p², not
floating-point phase sums. This remains Eratosthenes asymptotically, not a
cryptographic attack.
"""

from __future__ import annotations

from dataclasses import dataclass
import math
from math import isqrt
from typing import Sequence


RIEMANN_ZEROS_30: tuple[float, ...] = (
    14.134725, 21.022040, 25.010858, 30.424876, 32.935062,
    37.586178, 40.918719, 43.327073, 48.005151, 49.773832,
    52.970321, 56.446248, 59.347044, 60.831779, 65.112544,
    67.079811, 69.546402, 72.067158, 75.704691, 77.144840,
    79.337375, 82.910381, 84.735493, 87.425275, 88.809111,
    92.491899, 94.651344, 95.870634, 98.831194, 101.317851,
)


@dataclass(frozen=True)
class CosZeroIdentityReport:
    cos_zero: float
    phi_zero: float
    zero_count: int
    valid: bool
    formatted_report: str


@dataclass(frozen=True)
class SpectralSieveResult:
    limit: int
    primes: list[int]
    prime_count: int
    base_primes_used: list[int]
    bitset_bytes: int
    note: str
    workspace_bytes: int = 0


def phase_comb_filter(n: int, modulus: int) -> int:
    """Return the exact value of the roots-of-unity divisibility filter.

    The identity ``(1 / modulus) * sum(exp(2πikn/modulus))`` is 1 when
    ``modulus`` divides ``n`` and 0 otherwise. Modular arithmetic computes
    that result exactly, without floating-point phase sums.
    """
    if isinstance(n, bool) or not isinstance(n, int):
        raise TypeError("n must be an integer")
    if isinstance(modulus, bool) or not isinstance(modulus, int):
        raise TypeError("modulus must be an integer")
    if modulus < 2:
        raise ValueError("modulus must be at least 2")

    return int(n % modulus == 0)


def verify_cos_zero_identity(
    zeros: Sequence[float] = RIEMANN_ZEROS_30,
) -> CosZeroIdentityReport:
    """Report cos(0) = 1 and the positive reciprocal sum of supplied zeros."""
    zero_values = tuple(zeros)
    if any(
        isinstance(gamma, bool) or not isinstance(gamma, (int, float))
        for gamma in zero_values
    ):
        raise TypeError("zeros must contain real numeric values")
    if any(not math.isfinite(gamma) or gamma <= 0 for gamma in zero_values):
        raise ValueError("zeros must contain finite positive values")

    cos_zero = math.cos(0.0)
    phi_zero = sum(1.0 / gamma for gamma in zero_values)
    valid = cos_zero == 1.0 and phi_zero > 0.0 and math.isfinite(phi_zero)

    cos_mark = "✓" if cos_zero == 1.0 else "✗"
    phi_mark = "✓" if phi_zero > 0.0 else "✗"
    report = "\n".join(
        [
            "  [Cos(0) Identity]",
            f"  {cos_mark} cos(0) = {cos_zero:.1f} (identity operator eigenvalue)",
            f"  {phi_mark} φ(0) = Σ 1/γₖ = {phi_zero:.6f} > 0",
        ]
    )
    return CosZeroIdentityReport(
        cos_zero=cos_zero,
        phi_zero=phi_zero,
        zero_count=len(zero_values),
        valid=valid,
        formatted_report=report,
    )


def roots_of_unity_delta(p: int, n: int) -> float:
    """Evaluate the real roots-of-unity indicator for small-N inspection."""
    if isinstance(p, bool) or not isinstance(p, int):
        raise TypeError("p must be an integer")
    if isinstance(n, bool) or not isinstance(n, int):
        raise TypeError("n must be an integer")
    if p <= 0:
        raise ValueError("Modulus p must be a positive integer.")
    return sum(math.cos(2.0 * math.pi * k * n / p) for k in range(p)) / p


def spectral_sieve_primes(limit: int) -> SpectralSieveResult:
    """Sieve [2, limit] using segmented odd-only phase-comb masks.

    ``bitset_bytes`` remains the equivalent packed full-range bitmap size for
    compatibility. ``workspace_bytes`` reports the largest temporary marker
    buffer; the returned prime list is not included.
    """
    if isinstance(limit, bool) or not isinstance(limit, int):
        raise TypeError("limit must be an integer")
    if limit < 0:
        raise ValueError("Sieve limit N must be non-negative.")

    note = (
        "Segmented odd-only spectral reformulation of Eratosthenes: exact phase-comb "
        "marking starts at p^2, uses bytearray slices, and avoids floating-point sums."
    )
    if limit < 2:
        return SpectralSieveResult(limit, [], 0, [], 0, note)

    base_limit = isqrt(limit)
    base_flags = bytearray(b"\x01") * ((base_limit - 1) // 2)
    for index, is_prime in enumerate(base_flags):
        prime = 2 * index + 3
        if prime * prime > base_limit:
            break
        if is_prime:
            start = (prime * prime - 3) // 2
            count = (len(base_flags) - 1 - start) // prime + 1
            base_flags[start::prime] = b"\x00" * count

    base_primes_used = ([2] if base_limit >= 2 else []) + [
        2 * index + 3 for index, is_prime in enumerate(base_flags) if is_prime
    ]
    base_workspace_bytes = len(base_flags)
    del base_flags

    odd_candidate_count = (limit - 1) // 2
    segment_capacity = 1 << 15
    primes = [2]
    segment_workspace_bytes = 0

    for segment_start in range(0, odd_candidate_count, segment_capacity):
        segment_stop = min(segment_start + segment_capacity, odd_candidate_count)
        segment_size = segment_stop - segment_start
        low = 3 + 2 * segment_start
        high = 3 + 2 * (segment_stop - 1)
        segment = bytearray(b"\x01") * segment_size

        for prime in base_primes_used[1:]:
            if prime * prime > high:
                break
            first = max(prime * prime, ((low + prime - 1) // prime) * prime)
            if first % 2 == 0:
                first += prime
            if first <= high:
                start = (first - low) // 2
                count = (segment_size - 1 - start) // prime + 1
                segment[start::prime] = b"\x00" * count

        primes.extend(
            low + 2 * index for index, is_prime in enumerate(segment) if is_prime
        )
        segment_workspace_bytes = max(segment_workspace_bytes, segment_size)

    byte_len = (limit >> 3) + 1
    return SpectralSieveResult(
        limit=limit,
        primes=primes,
        prime_count=len(primes),
        base_primes_used=base_primes_used,
        bitset_bytes=byte_len,
        note=note,
        workspace_bytes=max(base_workspace_bytes, segment_workspace_bytes),
    )


def spectral_survives(
    n: int, limit: int, base_primes: Sequence[int] | None = None
) -> int:
    """Return 1 iff n survives prime masks through sqrt(limit), else 0."""
    if isinstance(n, bool) or not isinstance(n, int):
        raise TypeError("n must be an integer")
    if isinstance(limit, bool) or not isinstance(limit, int):
        raise TypeError("limit must be an integer")
    if limit < 0:
        raise ValueError("Sieve limit N must be non-negative.")
    if n < 2 or n > limit:
        return 0

    sqrt_limit = isqrt(limit)
    primes = (
        base_primes
        if base_primes is not None
        else spectral_sieve_primes(sqrt_limit).primes
    )
    for prime in primes:
        if prime > sqrt_limit:
            break
        if n >= prime * prime and n % prime == 0:
            return 0
    return 1


def spectral_sieve(limit: int) -> list[int]:
    """Return all primes less than or equal to ``limit``.

    Each prime's periodic divisibility mask is applied starting at its square,
    as in the Sieve of Eratosthenes. The roots-of-unity filter is represented
    with exact integer marking; no complex arithmetic is used.
    """
    if isinstance(limit, bool) or not isinstance(limit, int):
        raise TypeError("limit must be an integer")
    if limit < 2:
        return []
    return spectral_sieve_primes(limit).primes


def render_phase_comb(limit: int, columns: int = 16) -> str:
    """Render an exact, chunked view of which phase-combs strike each value."""
    if isinstance(limit, bool) or not isinstance(limit, int):
        raise TypeError("limit must be an integer")
    if isinstance(columns, bool) or not isinstance(columns, int):
        raise TypeError("columns must be an integer")
    if columns < 1:
        raise ValueError("columns must be at least 1")

    lines = [
        f"Phase-comb sieve through {limit}",
        "p = prime anchor; x = struck composite; . = untouched; * = prime survivor",
    ]
    if limit < 2:
        lines.append("No candidates in this range.")
        return "\n".join(lines)

    numbers = range(2, limit + 1)
    primes = spectral_sieve(limit)
    prime_set = set(primes)
    sieve_primes = [prime for prime in primes if prime * prime <= limit]
    cell_width = max(3, len(str(limit)) + 1)

    for offset in range(0, len(numbers), columns):
        block = numbers[offset:offset + columns]
        lines.append(f"{'n':<6}" + "".join(f"{number:>{cell_width}}" for number in block))
        for prime in sieve_primes:
            marks = []
            for number in block:
                if number == prime:
                    mark = "p"
                elif number >= prime * prime and phase_comb_filter(number, prime):
                    mark = "x"
                else:
                    mark = "."
                marks.append(f"{mark:>{cell_width}}")
            lines.append(f"p={prime:<4}" + "".join(marks))

        survivor_marks = ["*" if number in prime_set else "x" for number in block]
        lines.append(f"{'prime':<6}" + "".join(f"{mark:>{cell_width}}" for mark in survivor_marks))
        if offset + columns < len(numbers):
            lines.append("")

    return "\n".join(lines)


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Inspect the exact phase-comb sieve.")
    parser.add_argument("limit", type=int, nargs="?", default=100)
    parser.add_argument("--columns", type=int, default=16, help="numbers shown per block")
    args = parser.parse_args()
    identity_report = verify_cos_zero_identity()
    sieve_result = spectral_sieve_primes(args.limit)
    print(identity_report.formatted_report)
    print(
        f"pi({args.limit})={sieve_result.prime_count}, "
        f"bitset_bytes={sieve_result.bitset_bytes}, "
        f"primes_head={sieve_result.primes[:10]}"
    )
    print(render_phase_comb(args.limit, args.columns))