"""CADUCEUS v1 application-layer capsule helpers.

The field value "369" identifies the legacy format. No BIP number is assigned.
Validation here covers structure and optional UTXO lookup. Applications must
separately verify the source attestation against a trusted script and check
the referenced chain state before acting. Geometry is opaque metadata.
"""

import copy
import hashlib
import json
import math
import os
import re

# Dimensions of the supported state families.
FAMILIES = {
    "hexagram_64d": 64,
    "epr_128d": 128,
    "caduceus_256d": 256,
}

_VERSION = "1"
_BIP = "369"

# Canonical-label / entanglement-label shapes from the draft's examples:
#   canonical_label:             "bip-322_genesis:{txid}:{vout}"
#   entanglement_chain_labels[]: "bip-143_segwit:{txid}:{vout}"
#                                "bip-322_attest:..."
_RE_322 = re.compile(r"^bip-322_[a-z0-9]+:[^\r\n]+$")
_RE_143 = re.compile(r"^bip-143_segwit:[0-9a-fA-F]{64}:[0-9]+$")


# --------------------------------------------------------------------------
# Canon 1. State vectors are derived locally. Floating point results do
# not enter the canonical capsule or signing bytes.
# --------------------------------------------------------------------------
def state_vector(state_type, index, params=None):
    """Deterministic dim-D state vector for (state_type, index).

    Expands SHA-256(seed || counter) into dim floats in [-1, 1], then
    L2-normalizes. Compare derived components with a numerical tolerance.
    """
    if state_type not in FAMILIES:
        raise ValueError(f"unknown state family: {state_type!r}")
    dim = FAMILIES[state_type]
    if not isinstance(index, int) or isinstance(index, bool):
        raise ValueError("index must be an integer")
    if not 0 <= index < dim:
        raise ValueError(f"index {index} out of range for {state_type} "
                         f"(dim {dim})")
    seed = hashlib.sha256(f"bip-369/{state_type}/{index}".encode()).digest()
    if params is not None:
        seed = hashlib.sha256(
            seed + json.dumps(params, sort_keys=True,
                              separators=(",", ":")).encode()).digest()
    out = []
    ctr = 0
    while len(out) < dim:
        block = hashlib.sha256(seed + ctr.to_bytes(4, "big")).digest()
        for i in range(0, 32, 8):
            u = int.from_bytes(block[i:i + 8], "big") / 2 ** 64  # [0, 1)
            out.append(u * 2.0 - 1.0)
            if len(out) == dim:
                break
        ctr += 1
    norm = math.sqrt(sum(x * x for x in out))
    return [x / norm for x in out]


def materialize(capsule):
    """Reconstruct the canonical state vector for a capsule (Canon 1)."""
    st = capsule["state"]
    return state_vector(st["type"], st["index"])


# --------------------------------------------------------------------------
# Capsule construction (§3.1 of the draft).
# --------------------------------------------------------------------------
def build_capsule(state_type="hexagram_64d", index=0, proper_time_fs=0,
                  direction=(0.0, 0.0, 0.0), wormhole_pulse_id=None,
                  source="excalibur_mainnet", destination="",
                  relayer="", canonical_label="",
                  entanglement_chain_labels=(),
                  bip322_sig="", bip143_sig=None, qr_sig=None):
    """Build a CADUCEUS v1 capsule. The source attestation can be added later."""
    if state_type not in FAMILIES:
        raise ValueError(f"unknown state family: {state_type!r}")
    dim = FAMILIES[state_type]
    if not isinstance(index, int) or isinstance(index, bool) \
            or not 0 <= index < dim:
        raise ValueError(f"index {index} out of range for {state_type}")
    if wormhole_pulse_id is None:
        wormhole_pulse_id = "pulse_" + os.urandom(8).hex()
    d = list(direction)
    if len(d) != 3:
        raise ValueError("direction must be a 3-vector")
    if not all(_is_num(component) for component in d):
        raise ValueError("direction components must be finite numbers")
    return {
        "version": _VERSION,
        "bip": _BIP,
        "networks": {
            "source": source,
            "destination": destination,
            "relayer": relayer,
        },
        "state": {
            "type": state_type,
            "index": index,
            "canonical_label": canonical_label,
            "entanglement_chain_labels": list(entanglement_chain_labels),
            "geometric_meta": {
                "proper_time_fs": proper_time_fs,
                "direction": [float(x) for x in d],
                "wormhole_pulse_id": wormhole_pulse_id,
            },
        },
        "signatures": {
            "source_chain": bip322_sig,
            **({"relayer": bip143_sig} if bip143_sig is not None else {}),
            **({"post_quantum": qr_sig} if qr_sig is not None else {}),
        },
    }


def parse_capsule(raw):
    """Decode a final v1 object before caller-side attestation checks."""
    def unique(pairs):
        obj = {}
        for key, value in pairs:
            if key in obj:
                raise ValueError("duplicate capsule field")
            obj[key] = value
        return obj

    if isinstance(raw, bytes):
        raw = raw.decode("utf-8")
    capsule = json.loads(raw, object_pairs_hook=unique)
    ok, reasons = validate_capsule(capsule)
    if not ok:
        raise ValueError("invalid capsule: " + ", ".join(reasons))
    return capsule


def canonical_bytes(capsule):
    """Encode the complete transport object, including all attestations."""
    return json.dumps(capsule, sort_keys=True, ensure_ascii=True,
                      allow_nan=False, separators=(",", ":")).encode("utf-8")


def signing_bytes(capsule):
    """Return the exact BIP 322 message for an unsigned or signed v1 capsule."""
    unsigned = {k: v for k, v in capsule.items() if k != "signatures"}
    # Check all covered fields even when preparing the first signature.
    ok, reasons = validate_capsule(dict(unsigned, signatures={"source_chain": "pending"}))
    if not ok:
        raise ValueError("invalid signing payload: " + ", ".join(reasons))
    return b"CADUCEUS/v1\n" + canonical_bytes(unsigned)


def capsule_digest(capsule):
    """SHA-256 hex digest of the canonical encoding."""
    return hashlib.sha256(canonical_bytes(capsule)).hexdigest()


# --------------------------------------------------------------------------
# Validation — the four Canons (§3.2 of the draft).
# --------------------------------------------------------------------------
def _is_num(x):
    if isinstance(x, bool) or not isinstance(x, (int, float)):
        return False
    try:
        return math.isfinite(x)
    except OverflowError:
        return False


def _parse_143_label(label):
    """Split a bip-143_segwit:{txid}:{vout} label. Returns (txid_bytes, vout)
    with txid in the byte order keying the UTXO set, or None."""
    m = _RE_143.fullmatch(label)
    if not m:
        return None
    parts = label.split(":")
    if len(parts[2]) > 10 or int(parts[2]) > 0xffffffff:
        return None
    return bytes.fromhex(parts[1]), int(parts[2])


def validate_capsule(capsule, chain=None):
    """Check CADUCEUS structure. Authentication is a separate step.

    chain: optional object with a `.utxo` dict keyed by
    (txid_bytes, vout) — used to check local outpoint labels against live
    UTXO state (§4.2 relay validation). Returns (ok, reasons).
    """
    reasons = []

    def bad(msg):
        reasons.append(msg)

    if not isinstance(capsule, dict):
        return False, ["capsule must be a JSON object"]
    allowed = {"version", "bip", "networks", "state", "signatures"}
    if set(capsule) != allowed:
        bad("capsule must have exactly version, bip, networks, state and signatures")
    if capsule.get("version") != _VERSION:
        bad(f"version must be {_VERSION!r}")
    if capsule.get("bip") != _BIP:
        bad(f"bip must be {_BIP!r}")

    nets = capsule.get("networks")
    if not isinstance(nets, dict):
        bad("networks must be an object")
    else:
        if set(nets) != {"source", "destination", "relayer"}:
            bad("unexpected or missing network field")
        for f in ("source", "destination", "relayer"):
            v = nets.get(f)
            if not isinstance(v, str) or not v:
                bad(f"networks.{f} must be a non-empty string")

    st = capsule.get("state")
    if not isinstance(st, dict):
        bad("state must be an object")
        st = {}
    if set(st) != {"type", "index", "canonical_label",
                   "entanglement_chain_labels", "geometric_meta"}:
        bad("unexpected or missing state field")
    stype = st.get("type")
    if not isinstance(stype, str) or stype not in FAMILIES:
        bad(f"state.type must be one of {sorted(FAMILIES)}")
    idx = st.get("index")
    if not isinstance(idx, int) or isinstance(idx, bool) or \
            (isinstance(stype, str) and stype in FAMILIES and not 0 <= idx < FAMILIES[stype]):
        bad("state.index out of range for its family")

    # Canon 2 — canonical attestation required: at least one BIP-143-style
    # or BIP-322-style label, each well-formed.
    cl = st.get("canonical_label")
    if not isinstance(cl, str) or not _RE_322.fullmatch(cl):
        bad("state.canonical_label must be a bip-322_* label")
    elabs = st.get("entanglement_chain_labels")
    if not isinstance(elabs, list) or not elabs:
        bad("state.entanglement_chain_labels must be a non-empty list")
        elabs = []
    for lab in elabs:
        if not isinstance(lab, str) or \
                not (_parse_143_label(lab) or _RE_322.fullmatch(lab)):
            bad(f"bad entanglement label: {lab!r}")

    # Canon 3 — ER-consistency: geometric_meta present and well-formed.
    # Invariance across tunneling is enforced by relay_emit/retunnel.
    gm = st.get("geometric_meta")
    if not isinstance(gm, dict):
        bad("state.geometric_meta must be an object")
        gm = {}
    if set(gm) != {"proper_time_fs", "direction", "wormhole_pulse_id"}:
        bad("unexpected or missing geometric_meta field")
    pt = gm.get("proper_time_fs")
    if not isinstance(pt, int) or isinstance(pt, bool) or pt < 0:
        bad("geometric_meta.proper_time_fs must be a non-negative integer")
    direction = gm.get("direction")
    if not isinstance(direction, list) or len(direction) != 3 or \
            not all(_is_num(x) for x in direction):
        bad("geometric_meta.direction must be a 3-vector of finite numbers")
    if not isinstance(gm.get("wormhole_pulse_id"), str) or \
            not gm.get("wormhole_pulse_id"):
        bad("geometric_meta.wormhole_pulse_id must be a non-empty string")

    sigs = capsule.get("signatures")
    if not isinstance(sigs, dict):
        bad("signatures must be an object")
        sigs = {}
    if not isinstance(sigs.get("source_chain"), str) or \
            not sigs.get("source_chain"):
        bad("signatures.source_chain (BIP-322 attestation) is required")
    # Canon 4 — post_quantum is optional and advisory; presence only.
    for name in ("post_quantum", "relayer"):
        if name in sigs and (not isinstance(sigs[name], str) or not sigs[name]):
            bad(f"signatures.{name}, if present, must be a non-empty string")
    if set(sigs) - {"source_chain", "relayer", "post_quantum"}:
        bad("unknown signature field")

    # Check CADUCEUS outpoint labels against a supplied chain view.
    if chain is not None and not reasons:
        utxo = getattr(chain, "utxo", {})
        for lab in elabs:
            parsed = _parse_143_label(lab)
            if parsed is None:
                continue  # BIP-322-style labels need no UTXO lookup
            key = (parsed[0], parsed[1])
            if key not in utxo:
                bad(f"outpoint label references unknown UTXO: {lab!r}")

    ok = not reasons
    return ok, reasons


def _check_er_consistency(before_gm, after_gm):
    """Canon 3: the tunnel must not modify geometric_meta."""
    if canonical_bytes(before_gm) != canonical_bytes(after_gm):
        raise ValueError(
            "Canon 3 violated: geometric_meta changed under tunneling")


# --------------------------------------------------------------------------
# Operation over chains (§4 of the draft): relay validation + emit on B.
# --------------------------------------------------------------------------
def relay_emit(capsule, chain=None):
    """Validate a capsule (§4.2) and emit the destination-chain state event
    (§4.3, mirroring the draft's StateTunneled Solidity event).

    Produces structural event data only. A caller must authenticate the
    signed capsule independently before trusting or forwarding any event.
    Canon 3 is enforced: geometric_meta is byte-identical before/after.
    """
    ok, reasons = validate_capsule(capsule, chain)
    if not ok:
        raise ValueError("capsule rejected: " + "; ".join(reasons))
    gm_before = copy.deepcopy(capsule["state"]["geometric_meta"])
    event = {
        "event": "StateTunneled",
        "sourceChainId": capsule["networks"]["source"],
        "destChainId": capsule["networks"]["destination"],
        "stateType": capsule["state"]["type"],
        "hexagramIndex": capsule["state"]["index"],
        "timeDeclinationFs": gm_before["proper_time_fs"],
        "directionVector": list(gm_before["direction"]),
        "wormholePulseId": gm_before["wormhole_pulse_id"],
        "canonicalLabel": capsule["state"]["canonical_label"],
        "capsuleDigest": capsule_digest(capsule),
    }
    gm_after = {"proper_time_fs": event["timeDeclinationFs"],
                "direction": event["directionVector"],
                "wormhole_pulse_id": event["wormholePulseId"]}
    _check_er_consistency(gm_before, gm_after)
    return event


def retunnel(capsule, new_destination):
    """Re-target a capsule at a new destination chain (§4.3 emit on B).

    A destination change returns an unsigned copy. Obtain a new attestation
    before relay. The original capsule and its metadata remain untouched.
    """
    if not isinstance(new_destination, str) or not new_destination:
        raise ValueError("destination must be a non-empty string")
    new = copy.deepcopy(capsule)
    if new["networks"]["destination"] != new_destination:
        new["networks"]["destination"] = new_destination
        new["signatures"] = {}
    _check_er_consistency(capsule["state"]["geometric_meta"],
                          new["state"]["geometric_meta"])
    return new
