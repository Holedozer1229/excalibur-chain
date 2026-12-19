#!/usr/bin/env python3
"""secp256k1 GLV orbit canonicalization.

The orbit of a point P under negation and the GLV endomorphism
lambda: (x, y) -> (beta*x, y) has six elements. The canonical
representative Q is the orbit element whose x is minimal among
{x, beta*x, beta^2*x} and whose y is even (y <= p//2).

Factor semantics, stated explicitly because the original fragment
left them ambiguous:
- ``factor_to_canonical`` is the scalar f with Q = f*P.
- ``factor_from_canonical`` is its inverse mod n, with P = f^-1*Q.
ORBIT_FACTORS below is indexed by (beta_pow, neg_y) and holds
factor_to_canonical values, matching the pasted table. Reconstruction
must use the inverse; using the table directly to reconstruct swaps
the lambda and lambda^2 cases.
"""
from __future__ import annotations

from typing import Optional, Tuple

AffPoint = Optional[Tuple[int, int]]

P_SECP = 0xFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFEFFFFFC2F
N_SECP = 0xFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFEBAAEDCE6AF48A03BBFD25E8CD0364141
BETA_SECP = 0x7AE96A2B657C07106E64479EAC3434E99CF0497512F58995C1396C28719501EE
LAMBDA_SECP = 0x5363AD4CC05C30E0A5261C028812645A122E22EA20816678DF02967C1B23BD72
LAMBDA2_SECP = (LAMBDA_SECP * LAMBDA_SECP) % N_SECP
G_SECP: Tuple[int, int] = (
    0x79BE667EF9DCBBAC55A06295CE870B07029BFCDB2DCE28D959F2815B16F81798,
    0x483ADA7726A3C4655DA4FBFC0E1108A8FD17B448A68554199C47D08FFB10D4B8,
)

# (factor_to_canonical, beta_pow, neg_y)
ORBIT_FACTORS: Tuple[Tuple[int, int, bool], ...] = (
    (1, 0, False),
    (N_SECP - 1, 0, True),
    (LAMBDA_SECP, 1, False),
    ((N_SECP - LAMBDA_SECP) % N_SECP, 1, True),
    (LAMBDA2_SECP, 2, False),
    ((N_SECP - LAMBDA2_SECP) % N_SECP, 2, True),
)
_FACTOR_TO = {(pow_, neg): f for f, pow_, neg in ORBIT_FACTORS}


def _validate_point(pt: AffPoint, p: int) -> Tuple[int, int]:
    if pt is None:
        raise ValueError("point at infinity has no affine orbit")
    x, y = pt
    if not (isinstance(x, int) and isinstance(y, int)):
        raise ValueError("point coordinates must be ints")
    if not (0 <= x < p and 0 <= y < p):
        raise ValueError("point coordinates out of field range")
    if (y * y - (x * x * x + 7)) % p != 0:
        raise ValueError("point is not on secp256k1")
    return x, y


def canonical_x_orbit_with_factor(
    pt: AffPoint, p: int = P_SECP, beta: int = BETA_SECP
) -> Tuple[int, int, bool]:
    """Return (canonical_x, beta_pow, neg_y) for a valid curve point."""
    x, y = _validate_point(pt, p)
    xs = (x, (beta * x) % p, (beta * beta % p * x) % p)
    beta_pow = min(range(3), key=lambda i: (xs[i], i))
    return xs[beta_pow], beta_pow, y > (p // 2)


def canonical_point(
    pt: AffPoint, p: int = P_SECP, beta: int = BETA_SECP
) -> Tuple[Tuple[int, int], int, int]:
    """Return (Q, factor_to_canonical, factor_from_canonical)."""
    x, y = _validate_point(pt, p)
    orb, beta_pow, neg_y = canonical_x_orbit_with_factor((x, y), p, beta)
    q_y = (p - y) % p if neg_y else y
    q = (orb, q_y)
    _validate_point(q, p)
    factor_to = _FACTOR_TO[(beta_pow, neg_y)]
    factor_from = pow(factor_to, -1, N_SECP)
    return q, factor_to, factor_from


def point_add(
    a: AffPoint, b: AffPoint, p: int = P_SECP
) -> AffPoint:
    if a is None:
        return b
    if b is None:
        return a
    x1, y1 = a
    x2, y2 = b
    if x1 == x2 and (y1 + y2) % p == 0:
        return None
    if a == b:
        slope = (3 * x1 * x1) * pow(2 * y1, -1, p) % p
    else:
        slope = (y2 - y1) * pow((x2 - x1) % p, -1, p) % p
    x3 = (slope * slope - x1 - x2) % p
    y3 = (slope * (x1 - x3) - y1) % p
    return x3, y3


def scalar_mult(k: int, pt: AffPoint, p: int = P_SECP) -> AffPoint:
    if pt is None or k % N_SECP == 0:
        return None
    k %= N_SECP
    result: AffPoint = None
    addend = pt
    while k:
        if k & 1:
            result = point_add(result, addend, p)
        addend = point_add(addend, addend, p)
        k >>= 1
    return result
