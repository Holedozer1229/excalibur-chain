"""Trifold2 Lamport OTS + ternary SHA-384 Merkle tree (draft reference code)."""
from __future__ import annotations
import hashlib
import hmac
from .core import HASH_SIZE, hkdf_extract, hkdf_expand, tagged_hash

BITS = 384
SECRETS_PER_LEAF = BITS * 2
SECRET_BYTES = HASH_SIZE
TREE_MIN_HEIGHT, TREE_MAX_HEIGHT = 1, 10

def _leaf_seed(prk: bytes, genesis_hash: bytes, index: int) -> bytes:
    if len(genesis_hash) != 32 or not 0 <= index <= 0xffffffff:
        raise ValueError("bad network hash or leaf index")
    info = b"EXCAL/QLOCK/V2/OTS-SECRET\x00" + genesis_hash + index.to_bytes(4, "big")
    return hkdf_expand(prk, info, 48)

def _secret(leaf_seed: bytes, pos: int, side: int) -> bytes:
    if not 0 <= pos < BITS or side not in (0, 1):
        raise ValueError("bad Lamport position/side")
    msg = b"EXCAL/QLOCK/V2/OTS-SECRET\x00" + pos.to_bytes(2, "big") + bytes([side])
    return hmac.new(leaf_seed, msg, hashlib.sha384).digest()

def _public(secret: bytes) -> bytes:
    return tagged_hash(b"OTS-PUBLIC", secret)

def _leaf_hash(pubkeys: list[bytes]) -> bytes:
    if len(pubkeys) != SECRETS_PER_LEAF or any(len(x) != 48 for x in pubkeys):
        raise ValueError("leaf requires exactly 768 SHA-384 public elements")
    return tagged_hash(b"OTS-LEAF", b"".join(pubkeys))

def _parent(a: bytes, b: bytes, c: bytes) -> bytes:
    if any(len(x) != 48 for x in (a,b,c)):
        raise ValueError("Merkle children must be 48 bytes")
    return tagged_hash(b"MERKLE-NODE", a,b,c)

def _bits(digest: bytes) -> list[int]:
    if len(digest) != 48:
        raise ValueError("Trifold2 message digest must be 48 bytes")
    return [(byte >> shift) & 1 for byte in digest for shift in range(7,-1,-1)]

class Trifold2Key:
    """Reference key object. Production wallet must add durable, atomic leaf reservation."""
    def __init__(self, seed: bytes, genesis_hash: bytes, height: int = 6):
        if len(seed) != 32 or len(genesis_hash) != 32:
            raise ValueError("seed and genesis hash must each be 32 bytes")
        if not TREE_MIN_HEIGHT <= height <= TREE_MAX_HEIGHT:
            raise ValueError("tree height out of range")
        self.seed, self.genesis_hash, self.height = seed, genesis_hash, height
        self.capacity = 3 ** height
        prk = hkdf_extract(genesis_hash + b"\x00" * 16, seed)
        self._prk = prk
        level = [self._make_leaf(i)[0] for i in range(self.capacity)]
        self._levels = [level]
        while len(level) > 1:
            level = [_parent(*level[i:i+3]) for i in range(0,len(level),3)]
            self._levels.append(level)
        self.root = level[0]

    def _make_leaf(self, index: int):
        ls = _leaf_seed(self._prk, self.genesis_hash, index)
        secrets, pubs = [], []
        for pos in range(BITS):
            pair = (_secret(ls,pos,0), _secret(ls,pos,1))
            secrets.append(pair)
            pubs.extend((_public(pair[0]), _public(pair[1])))
        return _leaf_hash(pubs), secrets, pubs

    def sign(self, digest: bytes, index: int) -> bytes:
        """Deterministic test/reference signer; never use without persistent burn-before-sign state."""
        bits = _bits(digest)
        if not 0 <= index < self.capacity:
            raise ValueError("leaf index outside tree")
        leaf_hash, secrets, pubs = self._make_leaf(index)
        revealed, hidden = [], []
        for i, bit in enumerate(bits):
            revealed.append(secrets[i][bit])
            hidden.append(pubs[2*i + (1-bit)])
        path, node_index = [], index
        for level in self._levels[:-1]:
            group_start = (node_index // 3) * 3
            slot = node_index % 3
            path.extend(level[group_start + j] for j in range(3) if j != slot)
            node_index //= 3
        body = b"".join(r + h for r,h in zip(revealed,hidden))
        return bytes([self.height]) + index.to_bytes(4,"big") + body + b"".join(path)

def verify_trifold2(root: bytes, digest: bytes, signature: bytes) -> bool:
    try:
        if len(root) != 48 or len(digest) != 48 or len(signature) < 5:
            return False
        height, index = signature[0], int.from_bytes(signature[1:5],"big")
        if not TREE_MIN_HEIGHT <= height <= TREE_MAX_HEIGHT or index >= 3**height:
            return False
        expected_len = 5 + BITS * 96 + height * 2 * 48
        if len(signature) != expected_len:
            return False
        bits = _bits(digest)
        off, pubs = 5, []
        for bit in bits:
            secret, hidden_pub = signature[off:off+48], signature[off+48:off+96]
            off += 96
            revealed_pub = _public(secret)
            pair = (revealed_pub, hidden_pub) if bit == 0 else (hidden_pub, revealed_pub)
            pubs.extend(pair)
        node = _leaf_hash(pubs)
        node_index = index
        for _ in range(height):
            slot = node_index % 3
            sibs = [signature[off:off+48], signature[off+48:off+96]]
            off += 96
            children, si = [], 0
            for child_slot in range(3):
                if child_slot == slot:
                    children.append(node)
                else:
                    children.append(sibs[si]); si += 1
            node = _parent(*children)
            node_index //= 3
        return hmac.compare_digest(node, root)
    except (ValueError, IndexError, OverflowError):
        return False
