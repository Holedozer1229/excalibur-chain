"""Offline examples for the draft sighash and the CADUCEUS BIP 322 fixture.

These functions operate on public test data. They are neither a wallet nor a
Bitcoin consensus implementation. Run via verify_vectors.py from this directory.
"""
import base64
import hashlib
import struct

import secp256k1 as secp
from genesis_fork import ser_varint
from txscript import hash160, parse_tx, ser_tx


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
PATHS = {0x00: (21, (0,)), 0x02: (21, (0,)),
         0x03: (103, (1, 2)), 0x04: (101, (1, 2))}


def signing_example(raw_base_tx, spent, index, descriptor, path):
    """Return intermediate fields for one native hash-lock input, in hex."""
    tx = parse_tx(raw_base_tx)
    inputs = tx["vin"]
    if ser_tx(tx) != raw_base_tx or len(spent) != len(inputs):
        raise ValueError("noncanonical transaction or missing prevout data")
    if not 0 <= index < len(inputs) or inputs[index]["script"]:
        raise ValueError("bad index or nonempty native scriptSig")
    if not descriptor or descriptor[0] not in PATHS:
        raise ValueError("unsupported lock type")
    size, allowed = PATHS[descriptor[0]]
    if len(descriptor) != size or path not in allowed:
        raise ValueError("wrong descriptor size or path")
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
    # Epoch 0, ALL 1, ext_flag 1, no annex. See the draft's Sighash section.
    preimage = (b"\x00\x01" + u32(tx["version"]) + u32(tx["locktime"])
                + b"".join(fields.values()) + b"\x02" + u32(index)
                + program + bytes([path]))
    message = tagged("HashLockSighash", preimage)
    fields.update(program=program, preimage=preimage, message=message)
    if descriptor[0] in (2, 4):
        fields["trifold_digest"] = sha(message)
    return {k: v.hex() for k, v in fields.items()}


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
