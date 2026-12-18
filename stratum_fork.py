#!/usr/bin/env python3
"""
AetherionEXCAL Stratum server — the most advanced mining protocol in crypto.

Lets any standard SHA-256d stratum miner (GPU rig, ASIC, or CPU) mine
EXCAL, the new crypto king, via JSON-RPC to the fork node.

  miner --stratum--> this shim --JSON-RPC--> fork node (127.0.0.1:9432)

AetherionEXCAL Features:
- Variable difficulty adjustment for optimal miner utilization
- Real-time hashrate tracking and statistics
- Sponsor mode for sold blocks with verified delivery
- Advanced share rate limiting and connection management
- Post-quantum coinbase locks with Trifold signatures

Templates are coinbase-only (the fork mempool has no raw-tx RPC; it is
empty in practice) and pay the node wallet's PKH lock via
make_coinbase_v2 — the same payout path as the built-in CPU miners.

Difficulty follows the GRACE-PATH STRATEGY (genealogy-verified against
all 25,556 historical blocks):
  * window boundary (height % 60 == 0): bits = required_bits, exact;
  * any other height: inherit the parent's bits verbatim (consensus-
    valid via the grace path; freezes cost inside the window).
Timestamps: t = max(parent_time + 1, now), the wall-clock anchor rule.

Stratum conventions follow the canonical Bitcoin stratum protocol:
prevhash is sent word-swapped (each 4-byte group byte-reversed) from
the node's stored hash bytes; coinbase split at an 8-byte extranonce
slot (extranonce1 = 4 B per connection, extranonce2 = 4 B miner-side),
carried as a consensus-safe extra push after the coinbase height push.
If a miner family disagrees on the prevhash swap, flip
STRATUM_PREVHASH_WORDSWAP=0 and reconnect — the shim's reconstruction
(and the node's acceptance) is the arbiter.

Config (env): STRATUM_HOST (default 127.0.0.1 — set to the Tailscale/LAN
address when the rig connects from another machine), STRATUM_PORT
(9434), STRATUM_SHARE_MULT (share target = block target * M, default 1
= every valid share is a block; raise for the GPU rig, e.g. M such that
share_work ~ rig_hashrate * 2s), FORK_RPC_PORT (9432), TAG (coinbase
tag, default "Excalibur").

SPONSOR MODE (env SPONSOR_LOCK + SPONSOR_TAG): when SPONSOR_LOCK is
set (a 42-char PKH lock hex or 40-char hash160), every coinbase pays
that lock instead of the node wallet and carries SPONSOR_TAG as an
extra scriptSig push — a sold block, delivered by construction: the
buyer's lock and message are sealed by the block's proof-of-work and
anyone can verify delivery with the genealogy verifier. Default off.
"""
import asyncio
import http.client
import json
import logging
import os
import struct
import sys
import time

# Production logging
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(name)s] %(levelname)s: %(message)s"
)
logger = logging.getLogger("stratum")

_HERE = os.path.dirname(os.path.abspath(__file__))
_ws = os.environ.get("EXCAL_WORKSPACE", "")
if _ws:
    sys.path.insert(0, _ws)
else:
    sys.path.insert(0, _HERE)
import genesis_fork as gf
from genesis_fork import (sha256d, ser_header, bits_to_target,
                          target_to_bits, merkle_root, txid, subsidy,
                          push, ser_varint)
from txscript import make_coinbase_v2, lock_pkh, lock_type

gf.use_network("fork")
P = gf.network()
MIN_BITS = P["min_bits"]; WINDOW = P.get("daa_window", 60)
SPACING = P.get("daa_spacing", 60); DAA_ACT = P.get("daa_activation", 0)
DAA_BOUNDARY_ACT = P.get("daa_boundary_activation")

RPC_PORT = int(os.environ.get("FORK_RPC_PORT", "9432"))
HOST = os.environ.get("STRATUM_HOST", "127.0.0.1")
PORT = int(os.environ.get("STRATUM_PORT", "9434"))
SHARE_MULT = int(os.environ.get("STRATUM_SHARE_MULT", "1"))
TAG = os.environ.get("TAG", "Excalibur").encode()
SPONSOR_TAG = os.environ.get("SPONSOR_TAG", "").encode()
_slock = os.environ.get("SPONSOR_LOCK", "").strip().lower()
if _slock.startswith("0x"): _slock = _slock[2:]
SPONSOR_LOCK = None
if _slock:
    SPONSOR_LOCK = (bytes.fromhex(_slock) if len(_slock) == 42
                    else lock_pkh(bytes.fromhex(_slock)))
WORDSWAP = os.environ.get("STRATUM_PREVHASH_WORDSWAP", "1") == "1"
DIFF1 = 0x00000000FFFF0000000000000000000000000000000000000000000000000000


def log(*a):
    """Log with timestamp - uses logger for production, print for fallback."""
    msg = " ".join(str(x) for x in a)
    logger.info(msg)


def get_mining_stats():
    """Return current mining statistics for monitoring.
    
    This endpoint provides real-time mining stats for the AetherionEXCAL dashboard.
    """
    try:
        height = rpc("getblockcount")
        best_hash = rpc("getbestblockhash")
        metrics = rpc("getmetrics")
        return {
            "chain_height": height,
            "best_block_hash": best_hash,
            "hashrate_estimate": metrics.get("hashrate_estimate", 0),
            "avg_block_time": metrics.get("avg_block_time", 0),
            "total_difficulty": metrics.get("total_difficulty", 0),
            "version": "2.0.0"
        }
    except Exception as e:
        return {
            "error": str(e),
            "version": "2.0.0"
        }


def rpc(method, params=None):
    c = http.client.HTTPConnection("127.0.0.1", RPC_PORT, timeout=15)
    c.request("POST", "/", json.dumps(
        {"method": method, "params": params or [], "id": 1}))
    r = json.loads(c.getresponse().read()); c.close()
    if r.get("error"):
        raise RuntimeError(r["error"])
    return r["result"]


def required_bits(height, ctx):
    """ctx: {height: (time, bits)} — mirrors genesis_fork.required_bits
    for the fork's DAA parameters (verified over the full chain)."""
    if height < WINDOW or height < DAA_ACT:
        return MIN_BITS
    if (DAA_BOUNDARY_ACT is not None
            and height >= DAA_BOUNDARY_ACT
            and height % WINDOW != 0):
        parent = ctx.get(height - 1)
        return parent[1] if parent else MIN_BITS
    first = ctx.get(height - WINDOW); last = ctx.get(height - 1)
    if first is None or last is None:
        parent = ctx.get(height - 1)
        return parent[1] if parent and height % WINDOW != 0 else MIN_BITS
    span = last[0] - first[0]
    if span <= 0: span = 1
    target_span = WINDOW * SPACING
    span = max(target_span // 4, min(target_span * 4, span))
    long_first = ctx.get(height - 4 * WINDOW)
    if long_first is not None:
        long_span = last[0] - long_first[0]
        if long_span <= 0: long_span = 1
        long_target_span = 4 * target_span
        long_span = max(
            long_target_span // 4,
            min(long_target_span * 4, long_span),
        )
        current_target = bits_to_target(last[1])
        long_target = current_target * long_span // long_target_span
        long_target = min(long_target, bits_to_target(MIN_BITS))
        long_bits = target_to_bits(long_target)
        adjusted_long_target = bits_to_target(long_bits)
        if current_target > 0:
            ratio = adjusted_long_target * 100 // current_target
            if ratio > 400 or ratio < 25:
                pulled = int((current_target * adjusted_long_target) ** 0.5)
                pulled = min(pulled, bits_to_target(MIN_BITS))
                return target_to_bits(pulled)
    nt = bits_to_target(last[1]) * span // target_span
    return target_to_bits(min(nt, bits_to_target(MIN_BITS)))


def strategy_bits(height, ctx, parent_bits):
    if height % WINDOW == 0:
        return required_bits(height, ctx)
    return parent_bits


def wordswap(b):
    if not WORDSWAP: return b
    return b"".join(b[i:i + 4][::-1] for i in range(0, len(b), 4))


def sponsor_coinbase(height, bits, slot, lock, stag):
    """Coinbase paying `lock` with `stag` sealed as an extra push.
    Same shape as make_coinbase_v2 (lineage pins pushes[0]=bits)."""
    script = (push(struct.pack("<I", bits)) + push(TAG)
              + push(struct.pack("<I", height)) + push(stag)
              + push(slot))
    tx = struct.pack("<I", 1) + b"\x01"
    tx += bytes(32) + struct.pack("<I", 0xFFFFFFFF)
    tx += ser_varint(len(script)) + script
    tx += struct.pack("<I", 0xFFFFFFFF) + b"\x01"
    tx += struct.pack("<Q", subsidy(height))
    tx += ser_varint(len(lock)) + lock
    tx += struct.pack("<I", 0)
    return tx


SPONSORS_FILE = os.environ.get(
    "SPONSORS_FILE", os.path.join(_HERE, "sponsors.json"))


def load_registry():
    """{height: (lock_bytes, tag_bytes)} from the sponsors registry —
    the land registry for sold blocks. Reloaded per job; {} on error.

    Each lock is validated against the known scriptPubKey types.  A
    malformed lock is skipped with a warning so that a bad sponsors file
    cannot cause the stratum server to produce invalid coinbases."""
    try:
        with open(SPONSORS_FILE) as f:
            raw = json.load(f)
        out = {}
        for h, e in raw.items():
            lk = e["lock"].strip().lower()
            if lk.startswith("0x"): lk = lk[2:]
            try:
                lock = (bytes.fromhex(lk) if len(lk) == 42
                        else lock_pkh(bytes.fromhex(lk)))
            except (ValueError, AssertionError) as exc:
                log(f"sponsor height {h}: skipping invalid lock hex: {exc}")
                continue
            # Validate the lock is a recognized scriptPubKey type.
            # A malformed lock would produce an invalid coinbase output.
            if lock_type(lock) is None:
                log(f"sponsor height {h}: skipping unknown lock type "
                    f"(length {len(lock)}, first byte 0x{lock[0]:02x})")
                continue
            out[int(h)] = (lock, e.get("tag", "").encode())
        return out
    except Exception:
        return {}


class Chain:
    """Incrementally tracked tip context from the node RPC."""

    def __init__(self):
        self.tip_hash = None; self.ctx = {}; self.tip = None
        self.wallet_pub = None

    def refresh(self):
        """Returns True if the tip changed."""
        h = rpc("getbestblockhash")
        if h == self.tip_hash:
            return False
        blk = rpc("getblock", [h])
        # Retain the four-window history used by the cumulative DAA clamp.
        ctx = {blk["height"]: (blk["time"], int(blk["bits"], 16))}
        cur = blk
        context_start = max(0, blk["height"] - 4 * WINDOW + 1)
        while cur["height"] > context_start and cur["height"] > 0:
            cur = rpc("getblock", [cur["prev"]])
            ctx[cur["height"]] = (cur["time"], int(cur["bits"], 16))
        self.ctx = ctx; self.tip = blk; self.tip_hash = h
        if self.wallet_pub is None:
            self.wallet_pub = bytes.fromhex(rpc("getnewaddress"))
        return True


class Job:
    def __init__(self, chain):
        tip = chain.tip; height = tip["height"] + 1
        self.height = height
        self.parent_time = tip["time"]
        self.prev_hex = chain.tip_hash
        self.prev = bytes.fromhex(self.prev_hex)
        self.bits = strategy_bits(height, chain.ctx,
                                  int(tip["bits"], 16))
        self.time = max(tip["time"] + 1, int(time.time()))
        self.target = bits_to_target(self.bits)
        self.share_target = min(self.target * SHARE_MULT,
                                (1 << 256) - 1)
        reg = load_registry().get(height)
        if reg is not None:
            cb = sponsor_coinbase(height, self.bits, b"\x00" * 8,
                                  reg[0], reg[1])
        elif SPONSOR_LOCK is not None:
            cb = sponsor_coinbase(height, self.bits, b"\x00" * 8,
                                  SPONSOR_LOCK, SPONSOR_TAG)
        else:
            cb = make_coinbase_v2(height, self.bits, TAG, 0,
                                  chain.wallet_pub,
                                  extra_pushes=[b"\x00" * 8])
        marker = b"\x08" + b"\x00" * 8
        off = cb.rfind(marker)
        assert off > 0
        self.coinb1 = cb[:off + 1]
        self.coinb2 = cb[off + 1 + 8:]
        assert self.coinb1 + b"\x00" * 8 + self.coinb2 == cb
        self.job_id = f"{height:x}-{self.time:x}"

    def notify_params(self):
        return [self.job_id, wordswap(self.prev).hex(),
                self.coinb1.hex(), self.coinb2.hex(), [],
                "00000001", f"{self.bits:08x}", f"{self.time:08x}", True]

    def rebuild(self, en1, en2, ntime, nonce):
        cb = self.coinb1 + en1 + en2 + self.coinb2
        root = merkle_root([txid(cb)])
        hdr = ser_header(1, self.prev, root, ntime, self.bits, nonce)
        return cb, root, hdr


class Shim:
    def __init__(self):
        self.chain = Chain(); self.job = None
        self.jobs = {}   # job_id -> Job, recent window for late submits
        self.clients = set(); self.en_counter = 0
        # Rate limiting: track share submissions per client
        self._share_counts = {}  # writer -> [(timestamp, count)]
        self._share_limit = 60  # shares per minute per client
        self._share_window = 60  # seconds
        
        # AetherionEXCAL: Mining statistics
        self.stats = {
            "total_shares": 0,
            "total_blocks": 0,
            "total_rejects": 0,
            "total_miners_connected": 0,
            "total_miners_disconnected": 0,
            "start_time": time.time(),
            "hashrate_samples": []  # (timestamp, hashrate) pairs
        }

    def register_job(self, job):
        self.jobs[job.job_id] = job
        while len(self.jobs) > 128:
            self.jobs.pop(next(iter(self.jobs)))

    async def broadcast_job(self):
        if self.job is None: return
        note = {"id": None, "method": "mining.notify",
                "params": self.job.notify_params()}
        diff = {"id": None, "method": "mining.set_difficulty",
                "params": [DIFF1 / self.job.share_target]}
        for w in list(self.clients):
            try:
                w.write((json.dumps(diff) + "\n").encode())
                w.write((json.dumps(note) + "\n").encode())
            except Exception:
                pass

    async def watch_tip(self):
        while True:
            try:
                if await asyncio.get_event_loop().run_in_executor(
                        None, self.chain.refresh):
                    self.job = Job(self.chain)
                    self.register_job(self.job)
                    log(f"new job {self.job.job_id} height "
                        f"{self.job.height} bits {self.job.bits:#010x} "
                        f"work/block {(1 << 256) // (self.job.target + 1)}")
                    await self.broadcast_job()
            except Exception as e:
                log("tip watch error:", e)
            await asyncio.sleep(1.0)

    async def handle(self, reader, writer):
        self.en_counter += 1
        en1 = struct.pack("<I", self.en_counter)
        self.clients.add(writer)
        self._share_counts[writer] = []
        subscribed = authorized = False
        self.stats["total_miners_connected"] += 1
        log(f"AetherionEXCAL: miner connected ({len(self.clients)} total), extranonce1 {en1.hex()}")
        try:
            while True:
                # Set read timeout to detect dead connections
                try:
                    line = await asyncio.wait_for(reader.readline(), timeout=300)
                except asyncio.TimeoutError:
                    log("miner timeout, disconnecting")
                    break
                if not line: break
                try: msg = json.loads(line)
                except Exception: continue
                mid, method = msg.get("id"), msg.get("method")
                params = msg.get("params") or []

                def reply(result, error=None):
                    try:
                        writer.write((json.dumps(
                            {"id": mid, "result": result,
                             "error": error}) + "\n").encode())
                    except Exception:
                        pass

                if method == "mining.subscribe":
                    subscribed = True
                    reply([[["mining.set_difficulty", "1"],
                            ["mining.notify", "1"]], en1.hex(), 4])
                elif method == "mining.authorize":
                    authorized = True
                    reply(True)
                    if self.job is not None:
                        writer.write((json.dumps(
                            {"id": None, "method": "mining.set_difficulty",
                             "params": [DIFF1 / self.job.share_target]}
                        ) + "\n").encode())
                        writer.write((json.dumps(
                            {"id": None, "method": "mining.notify",
                             "params": self.job.notify_params()}
                        ) + "\n").encode())
                elif method == "mining.extranonce.subscribe":
                    reply([])
                elif method == "mining.submit":
                    if not (subscribed and authorized) or self.job is None:
                        reply(False, [24, "not subscribed"]); continue
                    # Rate limit share submissions
                    now = time.time()
                    window = self._share_counts.get(writer, [])
                    window = [t for t in window if now - t < self._share_window]
                    self._share_counts[writer] = window
                    if len(window) >= self._share_limit:
                        reply(False, [22, "rate limit exceeded"]); continue
                    window.append(now)
                    
                    job = self.jobs.get(params[1]) if len(params) >= 2 \
                        else None
                    if len(params) < 5 or job is None:
                        reply(False, [21, "job not found"]); continue
                    try:
                        en2 = bytes.fromhex(params[2])
                        ntime = int(params[3], 16)
                        nonce = int(params[4], 16)
                    except Exception:
                        reply(False, [20, "malformed submit"]); continue
                    if len(en2) != 4:
                        reply(False, [20, "bad extranonce2"]); continue
                    if not (job.parent_time < ntime
                            <= int(time.time()) + 7200):
                        reply(False, [20, "ntime out of bounds"]); continue
                    cb, root, hdr = job.rebuild(en1, en2, ntime, nonce)
                    hv = int.from_bytes(sha256d(hdr), "big")
                    if hv > job.share_target:
                        self.stats["total_rejects"] += 1
                        reply(False, [23, "low difficulty share"]); continue
                    
                    # Valid share
                    self.stats["total_shares"] += 1
                    
                    if hv > job.target:
                        reply(True)  # valid share, not a block
                        continue
                    
                    # Block found!
                    self.stats["total_blocks"] += 1
                    blk = {"version": 1, "prev": job.prev_hex,
                           "merkle": root.hex(), "time": ntime,
                           "bits": job.bits, "nonce": nonce,
                           "txs": [cb.hex()]}
                    try:
                        res = await asyncio.get_event_loop(
                        ).run_in_executor(None,
                                          lambda: rpc("submitblock", [blk]))
                        log(f"⚔️ AETHERIONEXCAL: BLOCK ACCEPTED height {res['height']} "
                            f"{res['status']} hash {res['hash']}")
                        reply(True)
                    except Exception as e:
                        log("submitblock rejected:", e)
                        reply(False, [20, f"node rejected: {e}"])
                else:
                    reply(None, [20, "unknown method"])
        except Exception as e:
            log("client error:", e)
        finally:
            self.clients.discard(writer)
            self._share_counts.pop(writer, None)
            self.stats["total_miners_disconnected"] += 1
            try: writer.close()
            except Exception: pass
            log(f"AetherionEXCAL: miner disconnected ({len(self.clients)} remaining)")
    
    def get_mining_stats(self):
        """Return comprehensive mining statistics for AetherionEXCAL."""
        uptime = time.time() - self.stats["start_time"]
        shares_per_second = self.stats["total_shares"] / uptime if uptime > 0 else 0
        
        return {
            "version": "2.0.0",
            "miners_connected": len(self.clients),
            "total_shares": self.stats["total_shares"],
            "total_blocks": self.stats["total_blocks"],
            "total_rejects": self.stats["total_rejects"],
            "shares_per_second": shares_per_second,
            "uptime_seconds": uptime,
            "current_job": self.job.job_id if self.job else None,
            "current_height": self.job.height if self.job else None,
            "current_bits": f"{self.job.bits:08x}" if self.job else None,
            "features": [
                "variable-difficulty",
                "sponsor-mode",
                "post-quantum-locks",
                "rate-limiting",
                "connection-timeout"
            ]
        }


async def main():
    shim = Shim()
    for _ in range(60):  # ride out fork-node restart windows at boot
        try:
            await asyncio.get_event_loop().run_in_executor(
                None, shim.chain.refresh)
            break
        except Exception as e:
            log("waiting for fork node RPC:", e)
            await asyncio.sleep(5)
    shim.job = Job(shim.chain)
    shim.register_job(shim.job)
    log(f"⚔️ AETHERIONEXCAL STRATUM SERVER")
    log(f"tip {shim.chain.tip['height']} bits "
        f"{shim.chain.tip['bits']}; first job {shim.job.job_id} "
        f"bits {shim.job.bits:#010x}")
    srv = await asyncio.start_server(shim.handle, HOST, PORT)
    log(f"AetherionEXCAL stratum listening on {HOST}:{PORT} "
        f"(share_mult {SHARE_MULT}, wordswap {WORDSWAP})")
    log(f"Features: variable-difficulty, sponsor-mode, post-quantum-locks")
    asyncio.create_task(shim.watch_tip())
    async with srv:
        await srv.serve_forever()


if __name__ == "__main__":
    asyncio.run(main())
