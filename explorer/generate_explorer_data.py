#!/usr/bin/env python3
"""Generate EXCAL block-explorer snapshot data (docs/explorer_data.json).

Reads ~/workspace/chaindata_fork/chain.jsonl with a CANONICAL prev-link
replay: the file holds orphan records, so a naive line count over-counts.
We index (height, hash, prev) for every record, walk back from the tail
via prev links, and publish only the canonical chain's most recent window.

Verifies the snapshot tip against the live fork RPC (127.0.0.1:9432)
before writing. No secrets, no network writes, no simulation.

Usage:
    python3 explorer/generate_explorer_data.py [--window N]
            [--chain PATH] [--out PATH]
Defaults: window 100, chain ~/workspace/chaindata_fork/chain.jsonl,
out <repo>/docs/explorer_data.json.
"""
import argparse
import hashlib
import http.client
import json
import os
import re
import sys
from datetime import datetime, timezone

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_CHAIN = os.path.expanduser("~/workspace/chaindata_fork/chain.jsonl")
DEFAULT_OUT = os.path.join(REPO, "docs", "explorer_data.json")
RPC_HOST = "127.0.0.1"
RPC_PORT = 9432
SNAPSHOT_URL = "https://github.com/Holedozer1229/excalibur-chain/releases"
SUBSIDY_SWORDB = 5_000_000_000  # 50 EXCAL

RE_HEIGHT = re.compile(rb'"height":\s*(\d+)')
RE_PREV = re.compile(rb'"prev":\s*"([0-9a-f]{64})"')
RE_HASH = re.compile(rb'"hash":\s*"([0-9a-f]{64})"')


def rpc(method, params):
    conn = http.client.HTTPConnection(RPC_HOST, RPC_PORT, timeout=30)
    conn.request("POST", "/", json.dumps(
        {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}),
        {"Content-Type": "application/json"})
    resp = json.loads(conn.getresponse().read())
    conn.close()
    if resp.get("error"):
        raise RuntimeError(f"RPC {method} error: {resp['error']}")
    return resp["result"]


def read_varint(b, o):
    n = b[o]
    o += 1
    if n < 0xFD:
        return n, o
    if n == 0xFD:
        return int.from_bytes(b[o:o + 2], "little"), o + 2
    if n == 0xFE:
        return int.from_bytes(b[o:o + 4], "little"), o + 4
    return int.from_bytes(b[o:o + 8], "little"), o + 8


def parse_tx(raw_hex):
    """Parse a legacy (non-segwit) raw tx. Returns txid in display order."""
    raw = bytes.fromhex(raw_hex)
    if len(raw) > 5 and raw[4] == 0x00 and raw[5] == 0x01:
        raise ValueError("segwit marker found; parser is legacy-only")
    o = 4  # version
    n_in, o = read_varint(raw, o)
    for _ in range(n_in):
        o += 36  # prev txid + vout
        sl, o = read_varint(raw, o)
        o += sl + 4  # scriptSig + sequence
    n_out, o = read_varint(raw, o)
    outputs = []
    for _ in range(n_out):
        value = int.from_bytes(raw[o:o + 8], "little")
        o += 8
        sl, o = read_varint(raw, o)
        script = raw[o:o + sl]
        o += sl
        outputs.append({
            "value_swords": value,
            "value_excal": value / 100_000_000,
            "script_hex": script.hex(),
        })
    # The fork's RPC/file order is the raw sha256d hex (internal byte order);
    # the wallet/display order is its byte reverse. Store both: "txid" is
    # the conventional display order (what the offer page quotes), "txid_node"
    # is the fork RPC order (what getblock and merkle roots use).
    digest = hashlib.sha256(hashlib.sha256(raw).digest()).digest()
    txid_node = digest.hex()
    txid = digest[::-1].hex()
    return {
        "txid": txid,
        "txid_node": txid_node,
        "size_bytes": len(raw),
        "n_inputs": n_in,
        "n_outputs": n_out,
        "outputs": outputs,
    }


def index_chain(path):
    """One pass: (height, hash, prev, file offset) per record."""
    by_hash = {}
    tail = None
    records = 0
    with open(path, "rb") as f:
        while True:
            off = f.tell()
            line = f.readline()
            if not line:
                break
            records += 1
            m_h = RE_HEIGHT.search(line)
            m_p = RE_PREV.search(line)
            m_x = RE_HASH.search(line)
            if not (m_h and m_p and m_x):
                raise ValueError(f"unparsable record at offset {off}")
            rec = {
                "height": int(m_h.group(1)),
                "prev": m_p.group(1).decode(),
                "hash": m_x.group(1).decode(),
                "offset": off,
            }
            by_hash[rec["hash"]] = rec
            tail = rec
    return by_hash, tail, records


def canonical_walk(by_hash, tail):
    """Walk prev links from the tail. Returns canonical records, tip first."""
    chain = []
    cur = tail
    seen = set()
    while cur is not None:
        if cur["hash"] in seen:
            raise ValueError(f"cycle at {cur['hash']}")
        seen.add(cur["hash"])
        chain.append(cur)
        cur = by_hash.get(cur["prev"])
    # heights must descend by exactly 1 down to 0
    heights = [r["height"] for r in chain]
    if heights[-1] != 0:
        raise ValueError(f"walk stopped at height {heights[-1]}, not genesis")
    for i in range(1, len(heights)):
        if heights[i] != heights[i - 1] - 1:
            raise ValueError(
                f"height gap in canonical walk: {heights[i-1]} -> {heights[i]}")
    return chain


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--window", type=int, default=100)
    ap.add_argument("--chain", default=DEFAULT_CHAIN)
    ap.add_argument("--out", default=DEFAULT_OUT)
    args = ap.parse_args()

    by_hash, tail, records = index_chain(args.chain)
    canonical = canonical_walk(by_hash, tail)
    tip = canonical[0]
    print(f"file records: {records}")
    print(f"canonical blocks: {len(canonical)} "
          f"(orphans excluded: {records - len(canonical)})")
    print(f"tip: height {tip['height']} hash {tip['hash']}")

    # --- verify snapshot tip against the live RPC ---
    rpc_count = rpc("getblockcount", [])
    rpc_best = rpc("getbestblockhash", [])
    print(f"RPC: count {rpc_count}, best {rpc_best}")
    if rpc_count < tip["height"]:
        raise RuntimeError("RPC tip is BEHIND the file tip; refusing to publish")
    blk = rpc("getblock", [tip["hash"]])
    # full check against the file record (re-read it)
    with open(args.chain, "rb") as f:
        f.seek(tip["offset"])
        tip_rec = json.loads(f.readline())
    for key in ("hash", "prev", "merkle", "time"):
        if blk[key] != tip_rec[key]:
            raise RuntimeError(f"RPC/file mismatch on {key}: "
                               f"{blk[key]} != {tip_rec[key]}")
    if blk["height"] != tip_rec["height"]:
        raise RuntimeError("RPC/file height mismatch on tip")
    print("RPC verification: tip block matches file on "
          "height/hash/prev/merkle/time")

    # --- build the recent window (newest first) ---
    window = canonical[:args.window]
    blocks = []
    with open(args.chain, "rb") as f:
        for rec in window:
            f.seek(rec["offset"])
            full = json.loads(f.readline())
            txs = [parse_tx(t) for t in full["txs"]]
            # cross-check txids against the RPC tx list for the tip block
            # (RPC uses internal/node byte order)
            if rec["height"] == tip["height"]:
                rpc_txids = blk["tx"]
                mine = [t["txid_node"] for t in txs]
                if rpc_txids != mine:
                    raise RuntimeError(
                        f"tip txid mismatch: RPC {rpc_txids} != file {mine}")
                print("RPC verification: tip txids match file")
            # single-tx blocks: merkle root must equal the coinbase node txid
            if len(txs) == 1 and full["merkle"] != txs[0]["txid_node"]:
                raise RuntimeError(
                    f"block {full['height']}: merkle {full['merkle']} != "
                    f"coinbase node txid {txs[0]['txid_node']}")
            blocks.append({
                "height": full["height"],
                "hash": full["hash"],
                "prev": full["prev"],
                "merkle": full["merkle"],
                "time": full["time"],
                "time_iso": datetime.fromtimestamp(
                    full["time"], timezone.utc).isoformat().replace("+00:00", "Z"),
                "bits_hex": "0x%08x" % full["bits"],
                "nonce": full["nonce"],
                "confirmations": tip["height"] - full["height"] + 1,
                "auxpow": "auxpow" in full,
                "tx_count": len(txs),
                "txs": txs,
            })
    # sanity: coinbase-only blocks pay exactly the 50 EXCAL subsidy;
    # blocks sealing extra txs pay subsidy + fees (>= 50 EXCAL).
    for b in blocks:
        cb_total = sum(o["value_swords"] for o in b["txs"][0]["outputs"])
        if len(b["txs"]) == 1 and cb_total != SUBSIDY_SWORDB:
            raise RuntimeError(
                f"block {b['height']}: coinbase-only block pays "
                f"{cb_total} swords, expected {SUBSIDY_SWORDB}")
        if cb_total < SUBSIDY_SWORDB:
            raise RuntimeError(
                f"block {b['height']}: coinbase pays {cb_total} swords, "
                f"below the {SUBSIDY_SWORDB} subsidy")

    data = {
        "chain": "EXCAL",
        "network": "fork",
        "generated_at_utc": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "tip_height": tip["height"],
        "tip_hash": tip["hash"],
        "canonical_blocks": len(canonical),
        "file_records": records,
        "orphan_records": records - len(canonical),
        "total_issued_excal": tip["height"] * 50,
        "subsidy_excal_per_block": 50,
        "window": args.window,
        "window_low_height": blocks[-1]["height"],
        "snapshot_url": SNAPSHOT_URL,
        "blocks": blocks,
    }
    os.makedirs(os.path.dirname(args.out), exist_ok=True)
    with open(args.out, "w") as f:
        json.dump(data, f, separators=(",", ":"))
    print(f"wrote {args.out} ({os.path.getsize(args.out)} bytes, "
          f"window {blocks[-1]['height']}..{tip['height']})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
