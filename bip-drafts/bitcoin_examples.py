"""Offline examples for the draft hash-lock sighash and CADUCEUS fixture.

Bitcoin profile only: PQH (0x02) and QHTLC (0x04). The earlier PKH
(0x00) and HTLC (0x03) Schnorr types were cut as redundant with
P2WPKH/P2TR/Script HTLC and curve-vulnerable; they are rejected here.
These functions operate on public test data. They are neither a wallet
nor a Bitcoin consensus implementation. Run via verify_vectors.py.
"""
import base64
import hashlib
import struct

import bitcoin_trifold as trifold
import secp256k1 as secp
from genesis_fork import ser_varint
from txscript import hash160, parse_tx, ser_tx

SIGHASH_TAG = "HashLock/Sighash"
MAX_TIMEOUT = 500_000_000  # timeout is a block height, CLTV-style


def sha(data):
    return hashlib.sha256(data).digest()


def sha256d(data):
    return sha(sha(data))


def tagged(tag, data):
    prefix = sha(tag.encode("ascii"))
    return sha(prefix + prefix + data)


def u32(n):
    return struct.pack("<I", n)


def amount(n):
    if not 0 <= n <= 21_000_000 * 100_000_000:
        raise ValueError("satoshi amount outside Bitcoin range")
    return struct.pack("<Q", n)


def varbytes(data):
    return ser_varint(len(data)) + data


# For the test only, use OP_16 as the placeholder version. No allocation.
TEST_PREFIX = bytes.fromhex("6020")
# type -> (descriptor length, allowed path bytes). 0=PQH, 1=claim, 2=refund.
PATHS = {0x02: (34, (0,)), 0x04: (103, (1, 2))}


def pqh_descriptor(root, h):
    """0x02 || root(32) || h(1). Full-width root, no hash160 truncation."""
    if len(root) != 32:
        raise ValueError("root must be 32 bytes")
    trifold.witness_len(h)  # h in 1..10
    return b"\x02" + bytes(root) + bytes([h])


def qhtlc_descriptor(secret_hash, claim_root, claim_h,
                     refund_root, refund_h, timeout):
    """0x04 || secret_hash(32) || claim_root(32) || claim_h(1)
    || refund_root(32) || refund_h(1) || timeout(4, big-endian height)."""
    if len(secret_hash) != 32 or len(claim_root) != 32 or len(refund_root) != 32:
        raise ValueError("hashes/roots must be 32 bytes")
    trifold.witness_len(claim_h)
    trifold.witness_len(refund_h)
    if claim_root == refund_root:
        raise ValueError("claim and refund roots must differ")
    if type(timeout) is not int or not 0 <= timeout < MAX_TIMEOUT:
        raise ValueError("timeout must be a height < 500,000,000")
    return (b"\x04" + bytes(secret_hash) + bytes(claim_root) + bytes([claim_h])
            + bytes(refund_root) + bytes([refund_h])
            + timeout.to_bytes(4, "big"))


def parse_descriptor(descriptor):
    """Parse a PQH/QHTLC descriptor; reject every other type/length."""
    if not descriptor or descriptor[0] not in PATHS:
        raise ValueError("unknown lock type (only PQH 0x02 / QHTLC 0x04)")
    size, _ = PATHS[descriptor[0]]
    if len(descriptor) != size:
        raise ValueError("wrong descriptor length")
    if descriptor[0] == 0x02:
        root, h = descriptor[1:33], descriptor[33]
        trifold.witness_len(h)
        return {"type": 0x02, "root": root, "height": h}
    d = {"type": 0x04, "secret_hash": descriptor[1:33],
         "claim_root": descriptor[33:65], "claim_height": descriptor[65],
         "refund_root": descriptor[66:98], "refund_height": descriptor[98],
         "timeout": int.from_bytes(descriptor[99:103], "big")}
    trifold.witness_len(d["claim_height"])
    trifold.witness_len(d["refund_height"])
    if d["claim_root"] == d["refund_root"]:
        raise ValueError("claim and refund roots must differ")
    if d["timeout"] >= MAX_TIMEOUT:
        raise ValueError("timeout must be a height < 500,000,000")
    return d


def signing_example(raw_base_tx, spent, index, descriptor, path):
    """Return intermediate sighash fields for one hash-lock input, in hex.

    SIGHASH_ALL only, for non-interactive spends: every input and output
    is committed. Implementations MUST cache the five aggregate hashes
    per transaction (they do not depend on the input being checked);
    recomputing them per input is a quadratic-hashing DoS vector.
    """
    tx = parse_tx(raw_base_tx)
    inputs = tx["vin"]
    if ser_tx(tx) != raw_base_tx or len(spent) != len(inputs):
        raise ValueError("noncanonical transaction or missing prevout data")
    if not 0 <= index < len(inputs) or inputs[index]["script"]:
        raise ValueError("bad index or nonempty native scriptSig")
    parse_descriptor(descriptor)
    _, allowed = PATHS[descriptor[0]]
    if path not in allowed:
        raise ValueError("wrong path for lock type")
    program = sha(descriptor)
    scripts = [bytes.fromhex(s["script_pubkey"]) for s in spent]
    if scripts[index] != TEST_PREFIX + program:
        raise ValueError("wrong descriptor for spent output")
    fields = {
        "sha_prevouts": sha(b"".join(i["prev"] + u32(i["idx"]) for i in inputs)),
        "sha_amounts": sha(b"".join(amount(s["sats"]) for s in spent)),
        "sha_scriptpubkeys": sha(b"".join(map(varbytes, scripts))),
        "sha_sequences": sha(b"".join(u32(i["seq"]) for i in inputs)),
        "sha_outputs": sha(b"".join(amount(o["value"]) + varbytes(o["script"])
                                    for o in tx["vout"])),
    }
    # Epoch 0, SIGHASH_ALL 1, ext_flag 1, no annex. See draft Sighash.
    preimage = (b"\x00\x01" + u32(tx["version"]) + u32(tx["locktime"])
                + b"".join(fields.values()) + b"\x02" + u32(index)
                + program + bytes([path]))
    message = tagged(SIGHASH_TAG, preimage)
    fields.update(program=program, preimage=preimage, message=message)
    return {k: v.hex() for k, v in fields.items()}


def validate_spend(program, stack, message, n_lock_time, n_sequence):
    """Spending checks for one PQH/QHTLC input. Returns (ok, reason).

    Normative cheap-checks-first order (mirrors the draft):
    1. stack-shape dispatch; 2. descriptor type/length/height/timeout/
    root-distinctness; 3. branch cheap checks (secret hash, CLTV
    locktime/sequence, Trifold header root+height match, strict
    witness decode); 4. program hash; 5. Trifold verification (last,
    most expensive). `message` is the sighash m for the selected path.
    Transaction finality (nLockTime vs block height/MTP, BIP 113) and
    all other consensus rules are the carrier's, not checked here.
    """
    if len(program) != 32 or not all(isinstance(x, (bytes, bytearray))
                                     for x in stack):
        return False, "bad program or stack"
    stack = [bytes(x) for x in stack]
    # 1. Dispatch on stack shape.
    if len(stack) == 1:
        kind, path, wire = "PQH", 0, stack[0]
        if len(wire) < 36:
            return False, "truncated PQH witness"
        descriptor = b"\x02" + wire[:32] + wire[32:33]
        secret = None
    elif len(stack) in (2, 3) and len(stack[0]) == 103:
        descriptor = stack[0]
        if len(stack) == 3:
            kind, path, secret, wire = "QHTLC-claim", 1, stack[1], stack[2]
        else:
            kind, path, secret, wire = "QHTLC-refund", 2, None, stack[1]
    else:
        return False, "unknown stack shape"
    # 2. Descriptor checks.
    try:
        d = parse_descriptor(descriptor)
        header = trifold.decode_witness(wire)  # strict length/h/index
    except ValueError as exc:
        return False, str(exc)
    if kind == "PQH" and d["type"] != 0x02:
        return False, "PQH descriptor mismatch"
    if kind != "PQH" and d["type"] != 0x04:
        return False, "QHTLC descriptor mismatch"
    # 3. Branch cheap checks.
    if kind == "PQH":
        root, h = d["root"], d["height"]
    elif kind == "QHTLC-claim":
        root, h = d["claim_root"], d["claim_height"]
        if len(secret) != 32 or sha(secret) != d["secret_hash"]:
            return False, "secret mismatch"
    else:
        root, h = d["refund_root"], d["refund_height"]
        # CLTV-style: height timeout, locktime at/after it, sequence
        # must not disable locktime. Claim path has no time condition.
        if not (d["timeout"] <= n_lock_time < MAX_TIMEOUT):
            return False, "refund before timeout (nLockTime)"
        if n_sequence == 0xffffffff:
            return False, "refund nSequence disables nLockTime"
    if header["root"] != root or header["height"] != h:
        return False, "trifold root/height does not match descriptor"
    # 4. Program commitment.
    if sha(descriptor) != bytes(program):
        return False, "descriptor does not hash to program"
    # 5. Expensive check last.
    if not trifold.verify(root, message, wire):
        return False, "trifold verification failed"
    return True, "ok"


def virtual_transactions(message, challenge):
    """BIP 322 simple P2WPKH, with the BIP 143 ALL signing digest."""
    if len(challenge) != 22 or challenge[:2] != b"\x00\x14":
        raise ValueError("this fixture supports only P2WPKH")
    zero = u32(0)
    msg_hash = tagged("BIP0322-signed-message", message)
    to_spend = (zero + b"\x01" + bytes(32) + u32(0xffffffff)
                + varbytes(b"\x00\x20" + msg_hash) + zero
                + b"\x01" + amount(0) + varbytes(challenge) + zero)
    outpoint = sha256d(to_spend) + zero
    output = amount(0) + varbytes(b"\x6a")
    to_sign = zero + b"\x01" + outpoint + b"\x00" + zero + b"\x01" + output + zero
    script_code = b"\x76\xa9\x14" + challenge[2:] + b"\x88\xac"
    signing = (zero + sha256d(outpoint) + sha256d(zero) + outpoint
               + varbytes(script_code) + amount(0) + zero
               + sha256d(output) + zero + u32(1))
    return {
        "message_hash": msg_hash.hex(),
        "to_spend_tx_hash": sha256d(to_spend)[::-1].hex(),
        "to_sign_tx_hash": sha256d(to_sign)[::-1].hex(),
        "bip143_digest": sha256d(signing).hex(),
    }


def check_simple(message, challenge, signature):
    """Check this fixture's two-item P2WPKH witness against an external script."""
    if not signature.startswith("smp"):
        return False
    try:
        w = base64.b64decode(signature[3:], validate=True)
        if len(w) < 45 or w[0] != 2 or not 9 <= w[1] <= 73:
            return False
        end = 2 + w[1]
        if len(w) != end + 34 or w[end - 1:end + 1] != b"\x01\x21":
            return False
        pubkey = w[end + 1:]
        if pubkey[0] not in (2, 3) or challenge != b"\x00\x14" + hash160(pubkey):
            return False
        r, s = secp.der_decode(w[2:end - 1])
        digest = virtual_transactions(message, challenge)["bip143_digest"]
        return secp.verify(pubkey, r.to_bytes(32, "big") + s.to_bytes(32, "big"),
                           bytes.fromhex(digest))
    except ValueError:
        return False
