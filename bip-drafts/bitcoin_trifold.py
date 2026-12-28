#!/usr/bin/env python3
"""Standalone reference for the Trifold *Bitcoin profile* (discussion draft).

Stdlib only. This is NOT the EXCAL legacy encoding: there is no PATTERN
constant, the leaf seed binds the tree height, each Lamport pair is
compressed to one pair hash, and the witness carries the revealed secret
plus the sibling public element per bit position instead of the full
512-element one-time public key.

No BIP number, audit, or security proof is claimed. Local test code only.
Never fund outputs controlled by keys generated from published test seeds.
"""
import hashlib
import hmac
import json
import os
from pathlib import Path

MIN_HEIGHT = 1
MAX_HEIGHT = 10
WITNESS_FIXED = 16420  # 36 header + 256*32 revealed + 256*32 siblings


def H(data):
    return hashlib.sha256(data).digest()


def tagged(tag, data):
    """BIP-340-style tagged hash: SHA256(SHA256(tag)||SHA256(tag)||data)."""
    t = H(tag.encode("ascii"))
    return H(t + t + data)


def witness_len(h):
    if type(h) is not int or not MIN_HEIGHT <= h <= MAX_HEIGHT:
        raise ValueError("height outside 1..10")
    return WITNESS_FIXED + 64 * h


def _check_seed_h(seed, h):
    if not isinstance(seed, (bytes, bytearray)) or len(seed) != 32:
        raise ValueError("seed must be 32 bytes")
    witness_len(h)  # validates h


def leaf_seed(seed, h, i):
    """H("TRIFOLD/LEAF" || seed || h_byte || i32be). No PATTERN constant."""
    _check_seed_h(seed, h)
    if type(i) is not int or not 0 <= i < 3 ** h:
        raise ValueError("leaf index out of range")
    return H(b"TRIFOLD/LEAF" + bytes(seed) + bytes([h]) + i.to_bytes(4, "big"))


def _secret(ls, p, s):
    return H(b"TRIFOLD/SEC" + ls + p.to_bytes(2, "big") + bytes([s]))


def _leaf_public_pairs(seed, h, i):
    """Return (secrets, publics): 256x2 lists for leaf i."""
    ls = leaf_seed(seed, h, i)
    secrets = [[_secret(ls, p, s) for s in (0, 1)] for p in range(256)]
    publics = [[H(secrets[p][s]) for s in (0, 1)] for p in range(256)]
    return secrets, publics


def _pair_hash(pub0, pub1):
    return H(pub0 + pub1)


def leaf_hash_from_pairs(h, i, pair_hashes):
    """tagged("Trifold/Leaf", h_byte || i32be || pair_hash[0..255])."""
    if len(pair_hashes) != 256 or any(len(x) != 32 for x in pair_hashes):
        raise ValueError("need 256 pair hashes")
    return tagged("Trifold/Leaf", bytes([h]) + i.to_bytes(4, "big")
                  + b"".join(pair_hashes))


def _node(level, child0, child1, child2):
    """tagged("Trifold/Node", level_byte || child0 || child1 || child2).

    Level 0 is the bottom internal level (parents of leaves).
    """
    return tagged("Trifold/Node", bytes([level]) + child0 + child1 + child2)


def build_tree(seed, h):
    """Return (root, levels); levels[0] is the leaf-hash list."""
    _check_seed_h(seed, h)
    level = []
    for i in range(3 ** h):
        _, publics = _leaf_public_pairs(seed, h, i)
        level.append(leaf_hash_from_pairs(
            h, i, [_pair_hash(publics[p][0], publics[p][1]) for p in range(256)]))
    levels = [level]
    lvl = 0
    while len(level) > 1:
        level = [_node(lvl, level[j], level[j + 1], level[j + 2])
                 for j in range(0, len(level), 3)]
        levels.append(level)
        lvl += 1
    return level[0], levels


def keygen(seed, h):
    """Return the 32-byte root (public key) for (seed, h)."""
    return build_tree(seed, h)[0]


def message_digest(root, i, message):
    """tagged("Trifold/Message", root || i32be || message)."""
    if len(root) != 32 or type(i) is not int or i < 0:
        raise ValueError("bad root or index")
    return tagged("Trifold/Message", root + i.to_bytes(4, "big") + message)


def _bit(digest, p):
    return (digest[p // 8] >> (7 - (p % 8))) & 1


def encode_witness(root, h, i, revealed, siblings, path):
    if len(root) != 32 or len(revealed) != 256 or len(siblings) != 256:
        raise ValueError("bad witness component count")
    if len(path) != 2 * h:
        raise ValueError("bad path length")
    wire = (root + bytes([h]) + i.to_bytes(3, "big")
            + b"".join(revealed) + b"".join(siblings) + b"".join(path))
    if len(wire) != witness_len(h):
        raise ValueError("bad witness length")
    return wire


def decode_witness(wire):
    """Strict decode. Returns dict; raises ValueError on any malformation."""
    if not isinstance(wire, (bytes, bytearray)):
        raise ValueError("witness must be bytes")
    wire = bytes(wire)
    if len(wire) < 36:
        raise ValueError("truncated witness")
    root, h = wire[:32], wire[32]
    if not MIN_HEIGHT <= h <= MAX_HEIGHT:
        raise ValueError("height outside 1..10")
    if len(wire) != witness_len(h):
        raise ValueError("witness length does not match height")
    i = int.from_bytes(wire[33:36], "big")
    if i >= 3 ** h:
        raise ValueError("leaf index beyond tree capacity")
    off = 36
    revealed = [wire[off + 32 * p:off + 32 * (p + 1)] for p in range(256)]
    off += 256 * 32
    siblings = [wire[off + 32 * p:off + 32 * (p + 1)] for p in range(256)]
    off += 256 * 32
    path = [wire[off + 32 * j:off + 32 * (j + 1)] for j in range(2 * h)]
    return {"root": root, "height": h, "index": i, "revealed": revealed,
            "siblings": siblings, "path": path}


def verify(expected_root, message, wire):
    """Verify a Bitcoin-profile witness against expected_root and message.

    Cheap structural checks run before any hashing of witness contents.
    Returns True/False; malformed encodings return False here (use
    decode_witness directly if the distinction matters).
    """
    if not isinstance(expected_root, (bytes, bytearray)) or len(expected_root) != 32:
        return False
    try:
        w = decode_witness(wire)
    except ValueError:
        return False
    if w["root"] != bytes(expected_root):
        return False
    h, i = w["height"], w["index"]
    digest = message_digest(w["root"], i, message)
    pair_hashes = []
    for p in range(256):
        revealed_pub = H(w["revealed"][p])
        if _bit(digest, p) == 0:
            pair_hashes.append(_pair_hash(revealed_pub, w["siblings"][p]))
        else:
            pair_hashes.append(_pair_hash(w["siblings"][p], revealed_pub))
    node = leaf_hash_from_pairs(h, i, pair_hashes)
    j = i
    for level in range(h):
        t = j % 3
        sib = w["path"][2 * level:2 * level + 2]
        children = sib[:t] + [node] + sib[t:]
        node = _node(level, children[0], children[1], children[2])
        j //= 3
    return hmac.compare_digest(node, w["root"])


# --- Durable single-device signer state -------------------------------------
# Record (JSON): {"profile":"trifold-bitcoin-v1","root":hex,"height":h,
#   "next_index":n,"shard_start":a,"shard_end":b,"mac":hex}
# mac = HMAC-SHA256(key=H("Trifold/StateKey"||seed),
#                   msg="Trifold/State"||root||h_byte||next32be||a32be||b32be)
# Reservation writes a temp file in the same directory, fsyncs it,
# atomically renames over the record, then fsyncs the directory, all
# BEFORE any signature material is produced. This is single-device
# state: it does not reconcile clones, restores, or competing writers.

def _state_mac(seed, root, h, next_index, shard_start, shard_end):
    key = H(b"Trifold/StateKey" + bytes(seed))
    msg = (b"Trifold/State" + root + bytes([h])
           + next_index.to_bytes(4, "big") + shard_start.to_bytes(4, "big")
           + shard_end.to_bytes(4, "big"))
    return hmac.new(key, msg, hashlib.sha256).hexdigest()


def _fsync_dir(path):
    fd = os.open(str(path), os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


class TrifoldSigner:
    """Stateful signer. Fail-closed: an absent state record is only
    created when allow_new=True (fresh root); a restored seed without
    its record must refuse, never restart from index 0."""

    def __init__(self, seed, h, state_path, allow_new=False,
                 shard_start=0, shard_end=None):
        _check_seed_h(seed, h)
        self.seed = bytes(seed)
        self.height = h
        self.capacity = 3 ** h
        self.root, self._levels = build_tree(seed, h)
        self.state_path = Path(state_path)
        if shard_end is None:
            shard_end = self.capacity
        if not (0 <= shard_start < shard_end <= self.capacity):
            raise ValueError("bad shard range")
        self.shard_start, self.shard_end = shard_start, shard_end
        if self.state_path.exists():
            self.next_index = self._load()
        elif allow_new:
            self.next_index = shard_start
            self._persist(self.next_index)
        else:
            raise RuntimeError(
                "no state record: refusing to sign (fail-closed restore); "
                "pass allow_new=True only for a genuinely fresh root")

    def _record(self, next_index):
        return {"profile": "trifold-bitcoin-v1", "root": self.root.hex(),
                "height": self.height, "next_index": next_index,
                "shard_start": self.shard_start, "shard_end": self.shard_end,
                "mac": _state_mac(self.seed, self.root, self.height,
                                  next_index, self.shard_start, self.shard_end)}

    def _persist(self, next_index):
        tmp = self.state_path.with_suffix(self.state_path.suffix + ".tmp")
        data = json.dumps(self._record(next_index), sort_keys=True).encode()
        with open(tmp, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, self.state_path)  # atomic rename, same directory
        _fsync_dir(self.state_path.parent)

    def _load(self):
        try:
            rec = json.loads(self.state_path.read_text(encoding="utf-8"))
        except Exception as exc:
            raise RuntimeError("corrupt state record: refusing to sign") from exc
        ok = (isinstance(rec, dict)
              and rec.get("profile") == "trifold-bitcoin-v1"
              and rec.get("root") == self.root.hex()
              and rec.get("height") == self.height
              and rec.get("shard_start") == self.shard_start
              and rec.get("shard_end") == self.shard_end
              and type(rec.get("next_index")) is int
              and self.shard_start <= rec["next_index"] <= self.shard_end
              and isinstance(rec.get("mac"), str)
              and hmac.compare_digest(rec["mac"], _state_mac(
                  self.seed, self.root, self.height, rec["next_index"],
                  self.shard_start, self.shard_end)))
        if not ok:
            raise RuntimeError("state record mismatch/MAC failure: refusing")
        return rec["next_index"]

    def sign(self, message):
        """Reserve the next leaf durably, then sign. Returns witness bytes.
        A reserved leaf is burned even if the caller drops the result."""
        if self.next_index >= self.shard_end:
            raise RuntimeError("tree/shard exhausted: migrate to a fresh root")
        i = self.next_index
        self._persist(i + 1)          # durable reservation first
        self.next_index = i + 1
        secrets, publics = _leaf_public_pairs(self.seed, self.height, i)
        digest = message_digest(self.root, i, message)
        revealed, siblings = [], []
        for p in range(256):
            bit = _bit(digest, p)
            revealed.append(secrets[p][bit])
            siblings.append(publics[p][1 - bit])
        path, j = [], i
        for level in range(self.height):
            nodes = self._levels[level]
            base = (j // 3) * 3
            path.extend(nodes[base + k] for k in range(3) if base + k != j)
            j //= 3
        return encode_witness(self.root, self.height, i, revealed, siblings, path)
