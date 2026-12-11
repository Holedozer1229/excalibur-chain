"""Q-LOCK V2 canonical SHA-384 primitives. Draft, non-consensus."""
from __future__ import annotations
import hashlib
import hmac
import struct
from dataclasses import dataclass

VERSION = 2
HASH_SIZE = 48
GENESIS_SIZE = 32
TAG = b"EXCAL/QLOCK/V2/"

def tagged_hash(label: bytes, *parts: bytes) -> bytes:
    if not isinstance(label, bytes) or not label or b"\x00" in label:
        raise ValueError("label must be non-empty ASCII bytes without NUL")
    if any(not isinstance(p, bytes) for p in parts):
        raise TypeError("hash parts must be bytes")
    return hashlib.sha384(TAG + label + b"\x00" + b"".join(parts)).digest()

def hkdf_extract(salt: bytes, ikm: bytes) -> bytes:
    if len(salt) != HASH_SIZE or not ikm:
        raise ValueError("HKDF-SHA384 requires 48-byte salt and non-empty IKM")
    return hmac.new(salt, ikm, hashlib.sha384).digest()

def hkdf_expand(prk: bytes, info: bytes, length: int) -> bytes:
    if len(prk) < HASH_SIZE or not isinstance(info, bytes):
        raise ValueError("invalid HKDF PRK or info")
    if not 0 <= length <= 255 * HASH_SIZE:
        raise ValueError("HKDF output length out of range")
    out, t, counter = bytearray(), b"", 1
    while len(out) < length:
        t = hmac.new(prk, t + info + bytes([counter]), hashlib.sha384).digest()
        out.extend(t)
        counter += 1
    return bytes(out[:length])

def compact_size(n: int) -> bytes:
    if isinstance(n, bool) or not isinstance(n, int) or n < 0 or n > 0xffffffffffffffff:
        raise ValueError("CompactSize integer out of range")
    if n < 253:
        return bytes([n])
    if n <= 0xffff:
        return b"\xfd" + struct.pack("<H", n)
    if n <= 0xffffffff:
        return b"\xfe" + struct.pack("<I", n)
    return b"\xff" + struct.pack("<Q", n)

def _u32le(n: int) -> bytes:
    if isinstance(n, bool) or not isinstance(n, int) or not 0 <= n <= 0xffffffff:
        raise ValueError("uint32 out of range")
    return struct.pack("<I", n)

def _u64le(n: int) -> bytes:
    if isinstance(n, bool) or not isinstance(n, int) or not 0 <= n <= 0xffffffffffffffff:
        raise ValueError("uint64 out of range")
    return struct.pack("<Q", n)

def serialize_v2_message(*, genesis_hash: bytes, tx_version: int,
                         input_index: int, inputs: list[tuple[bytes, int, int]],
                         spent_amount: int, spent_script: bytes,
                         outputs: list[tuple[int, bytes]], locktime: int) -> bytes:
    """Canonical V2.0 ALL-mode signing preimage; txids are wire-order bytes."""
    if len(genesis_hash) != GENESIS_SIZE:
        raise ValueError("genesis hash must be 32 bytes")
    if not isinstance(tx_version, int) or isinstance(tx_version, bool) or not -(1 << 31) <= tx_version < (1 << 31):
        raise ValueError("transaction version out of range")
    if not 0 <= input_index < len(inputs):
        raise ValueError("input index out of range")
    if not isinstance(spent_script, bytes):
        raise TypeError("spent script must be bytes")
    body = bytearray()
    body += b"\x02" + genesis_hash + struct.pack("<i", tx_version)
    body += _u32le(input_index)
    txid, vout, sequence = inputs[input_index]
    if len(txid) != 32:
        raise ValueError("txid must be 32 wire-order bytes")
    body += txid + _u32le(vout) + _u64le(spent_amount)
    body += compact_size(len(spent_script)) + spent_script + _u32le(sequence)
    body += compact_size(len(inputs))
    for prev_txid, prev_vout, prev_sequence in inputs:
        if len(prev_txid) != 32:
            raise ValueError("txid must be 32 wire-order bytes")
        body += prev_txid + _u32le(prev_vout) + _u32le(prev_sequence)
    body += compact_size(len(outputs))
    for amount, script in outputs:
        if not isinstance(script, bytes):
            raise TypeError("output script must be bytes")
        body += _u64le(amount) + compact_size(len(script)) + script
    body += _u32le(locktime) + b"\x01"
    return bytes(body)

def message_digest(**kwargs) -> bytes:
    return tagged_hash(b"MSG", serialize_v2_message(**kwargs))

@dataclass(frozen=True)
class QHTLC2:
    genesis_hash: bytes
    secret_hash: bytes
    claim_root: bytes
    recovery_root: bytes
    timeout_height: int
    flags: int = 0

    def serialize(self) -> bytes:
        if len(self.genesis_hash) != 32:
            raise ValueError("genesis hash must be 32 bytes")
        if any(len(x) != 48 for x in (self.secret_hash, self.claim_root, self.recovery_root)):
            raise ValueError("QHTLC2 hashes and roots must be 48 bytes")
        if self.claim_root == self.recovery_root:
            raise ValueError("claim and recovery roots must differ")
        if not 1 <= self.timeout_height <= 0xffffffff:
            raise ValueError("timeout height out of range")
        if self.flags != 0:
            raise ValueError("unknown QHTLC2 flags")
        return b"\x02" + self.genesis_hash + self.secret_hash + self.claim_root + self.recovery_root + struct.pack(">I", self.timeout_height) + b"\x00"

    @classmethod
    def parse(cls, raw: bytes) -> "QHTLC2":
        if not isinstance(raw, bytes) or len(raw) != 182 or raw[0] != 2 or raw[-1] != 0:
            raise ValueError("malformed QHTLC2 descriptor")
        obj = cls(raw[1:33], raw[33:81], raw[81:129], raw[129:177], int.from_bytes(raw[177:181], "big"), raw[181])
        if obj.serialize() != raw:
            raise ValueError("non-canonical QHTLC2 descriptor")
        return obj

    def output_script(self) -> bytes:
        return b"\x14" + tagged_hash(b"QHTLC-DESC", self.serialize())

    def check_secret(self, secret: bytes) -> bool:
        return len(secret) == 48 and tagged_hash(b"QHTLC-CLAIM", self.genesis_hash, secret) == self.secret_hash

@dataclass(frozen=True)
class KNOT2:
    genesis_hash: bytes
    p: int
    q: int
    n_terms: int
    epsilon_u32: int
    commitment: bytes

    def serialize(self) -> bytes:
        if len(self.genesis_hash) != 32 or len(self.commitment) != 48:
            raise ValueError("bad KNOT2 hash width")
        if not (1 <= self.p <= 255 and 1 <= self.q <= 255):
            raise ValueError("p and q must be uint8 nonzero")
        import math
        if math.gcd(self.p, self.q) != 1:
            raise ValueError("p and q must be coprime")
        if not 1 <= self.n_terms <= 1000 or not 1 <= self.epsilon_u32 <= 0xffffffff:
            raise ValueError("KNOT2 parameter out of range")
        return b"\x02" + self.genesis_hash + bytes([self.p, self.q]) + struct.pack(">H", self.n_terms) + struct.pack(">I", self.epsilon_u32) + self.commitment

    @classmethod
    def parse(cls, raw: bytes) -> "KNOT2":
        if not isinstance(raw, bytes) or len(raw) != 89 or raw[0] != 2:
            raise ValueError("malformed KNOT2 descriptor")
        obj = cls(raw[1:33], raw[33], raw[34], int.from_bytes(raw[35:37], "big"), int.from_bytes(raw[37:41], "big"), raw[41:89])
        if obj.serialize() != raw:
            raise ValueError("non-canonical KNOT2 descriptor")
        return obj

    def output_script(self) -> bytes:
        return b"\x16" + tagged_hash(b"KNOT-DESC", self.serialize())

def knot2_commitment(genesis_hash: bytes, p: int, q: int, n_terms: int,
                     epsilon_u32: int, point_bytes: bytes, t_star: bytes) -> bytes:
    """Hash already-computed canonical point bytes and the full 256-bit secret.
    V2 point generation is deliberately a separate, still-to-be-specified function.
    """
    if len(genesis_hash) != 32 or len(point_bytes) != 48 or len(t_star) != 32:
        raise ValueError("KNOT2 requires 32-byte network/secret and 48-byte point")
    if not (1 <= p <= 255 and 1 <= q <= 255 and 1 <= n_terms <= 1000 and 1 <= epsilon_u32 <= 0xffffffff):
        raise ValueError("KNOT2 parameter out of range")
    import math
    if math.gcd(p, q) != 1:
        raise ValueError("p and q must be coprime")
    params = bytes([p, q]) + struct.pack(">H", n_terms) + struct.pack(">I", epsilon_u32)
    return tagged_hash(b"KNOT-COMMIT", genesis_hash, params, point_bytes, t_star)
