#!/usr/bin/env python3
"""fork_node.py — AetherionEXCAL RPC server for the Excalibur fork chain.

Serves JSON-RPC on port 9432 (configurable via FORK_RPC_PORT env var).
Loads chain.jsonl from the project root (or EXCAL_CHAIN_FILE env var)
and answers the RPC methods that stratum_fork.py and genealogy_verify.py
need: getblockcount, getbestblockhash, getblock, getnewaddress, submitblock.

AetherionEXCAL Features:
- Advanced metrics and monitoring endpoints
- Governance proposal and voting system
- Staking validator management
- Smart contract deployment and execution
- Network health and peer statistics
- Treasury and burn tracking
- Lightning Network channel info

Pure stdlib, no external dependencies. Serve-only (--no-mine) on Windows.
"""
import hashlib
import http.server
import json
import logging
import os
import struct
import sys
import threading
import time

import genesis_fork as gf

# Production logging
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(name)s] %(levelname)s: %(message)s"
)
logger = logging.getLogger("fork_node")

_HERE = os.path.dirname(os.path.abspath(__file__))
CHAIN_FILE = os.environ.get("EXCAL_CHAIN_FILE") or (
    sys.argv[1] if len(sys.argv) > 1 else os.path.join(_HERE, "chain.jsonl")
)
RPC_PORT = int(os.environ.get("FORK_RPC_PORT", "9432"))

_STARTUP_PROGRESS_LOCK = threading.Lock()
_STARTUP_PROGRESS = {
    "status": "idle",
    "phase": "idle",
    "progress": 0,
    "message": "Node is not running",
    "current": None,
    "total": None,
    "_active": False,
}


def _begin_startup():
    with _STARTUP_PROGRESS_LOCK:
        _STARTUP_PROGRESS.update({
            "status": "starting",
            "phase": "starting",
            "progress": 0,
            "message": "Starting node",
            "current": None,
            "total": None,
            "_active": True,
        })


def _set_startup_progress(phase, progress, message, current=None, total=None):
    with _STARTUP_PROGRESS_LOCK:
        if (not _STARTUP_PROGRESS["_active"]
                or _STARTUP_PROGRESS["status"] != "starting"):
            return
        _STARTUP_PROGRESS.update({
            "phase": phase,
            "progress": max(0, min(99, float(progress))),
            "message": message,
            "current": current,
            "total": total,
        })


def _finish_startup():
    with _STARTUP_PROGRESS_LOCK:
        if not _STARTUP_PROGRESS["_active"]:
            return
        _STARTUP_PROGRESS.update({
            "status": "ready",
            "phase": "ready",
            "progress": 100,
            "message": "Node ready",
            "current": None,
            "total": None,
        })


def _fail_startup():
    with _STARTUP_PROGRESS_LOCK:
        if not _STARTUP_PROGRESS["_active"]:
            return
        _STARTUP_PROGRESS.update({
            "status": "failed",
            "phase": "failed",
            "message": "Node startup failed",
            "current": None,
            "total": None,
        })


def _get_startup_progress():
    with _STARTUP_PROGRESS_LOCK:
        return {key: value for key, value in _STARTUP_PROGRESS.items()
                if key != "_active"}


# --- consensus helpers (mirrors genesis_fork.py) ---

# Import Camelot game API for RPC endpoints
try:
    import camelot_api
    HAS_CAMELOT = True
except ImportError:
    HAS_CAMELOT = False
    camelot_api = None

def sha256d(b: bytes) -> bytes:
    return hashlib.sha256(hashlib.sha256(b).digest()).digest()


def ser_header(version, prev, merkle, t, bits, nonce):
    if isinstance(prev, str):
        prev = bytes.fromhex(prev)
    if isinstance(merkle, str):
        merkle = bytes.fromhex(merkle)
    return struct.pack("<I", version) + prev + merkle + struct.pack("<III", t, bits, nonce)


def bits_to_target(bits):
    exp = bits >> 24
    mant = bits & 0xFFFFFF
    if exp <= 3:
        return mant >> (8 * (3 - exp))
    return mant << (8 * (exp - 3))


# --- chain store ---

class ChainStore:
    """Thread-safe in-memory store loaded from chain.jsonl.
    
    AetherionEXCAL enhancements:
    - Block time statistics and difficulty tracking
    - Governance state management
    - Staking validator registry
    - Smart contract storage
    - Metrics collection
    """

    def __init__(self, path):
        self.path = path
        gf.use_network("fork")
        self.by_hash = {}
        self.by_height = {}
        self._block_offsets = {}
        self.tip_height = -1
        self.tip_hash = None
        self.lock = threading.Lock()
        self._wallet_history_lock = threading.Lock()
        self._wallet_history_state = None
        self._wallet_history_cache = None
        
        # Height checkpoint file — persists tip height & hash so the wallet
        # can validate the chain even after a node disconnect.
        self._checkpoint_path = str(path) + ".height"
        self._load_checkpoint()
        
        # AetherionEXCAL: Advanced state
        self.governance_proposals = {}  # {proposal_id: proposal_data}
        self.staking_validators = {}    # {validator_id: validator_data}
        self.smart_contracts = {}       # {contract_address: contract_code}
        self.utxo = {}
        self.utxo_complete = False
        self.utxo_error = "chain UTXO state has not been validated"
        self.spent_pairs = set()
        self._validated_headers = None
        self.mempool = {}
        self.mempool_view = None
        self.mempool_spent_pairs = set()
        
        # Camelot game state
        if HAS_CAMELOT:
            self.game_store = camelot_api.GameStateStore()
        else:
            self.game_store = None
        self.metrics = {
            "blocks_processed": 0,
            "start_time": time.time(),
            "last_block_time": None,
            "avg_block_time": 0,
            "total_difficulty": 0,
            "hashrate_estimate": 0
        }
        
        # BTC-EXCAL Atomic Swap Bridge
        try:
            from sphinx_os.nexus.btc_bridge import BtcBridge
            swap_dir = os.path.join(os.path.dirname(os.path.abspath(self.path)), "swaps")
            self.btc_bridge = BtcBridge(data_dir=swap_dir)
        except Exception as e:
            logger.warning(f"Could not initialize BtcBridge in ChainStore: {e}")
            self.btc_bridge = None
        
        self._load()
        self._calculate_metrics()
        
        # Sync checkpoint with loaded chain state
        self._checkpoint_height = self.tip_height
        self._checkpoint_hash = self.tip_hash
        
        # Save checkpoint after loading so the file reflects the current chain state
        self._save_checkpoint()
    
    def _load_checkpoint(self):
        """Load the last saved height checkpoint (if any)."""
        try:
            with open(self._checkpoint_path, "r") as f:
                data = json.loads(f.read().strip())
                self._checkpoint_height = data.get("height", -1)
                self._checkpoint_hash = data.get("hash", None)
                logger.info(f"Loaded height checkpoint: height={self._checkpoint_height}, hash={self._checkpoint_hash[:16] if self._checkpoint_hash else 'None'}...")
        except (FileNotFoundError, json.JSONDecodeError):
            self._checkpoint_height = -1
            self._checkpoint_hash = None
    
    def _save_checkpoint(self):
        """Save the current tip height and hash to the checkpoint file."""
        try:
            data = json.dumps({
                "height": self.tip_height,
                "hash": self.tip_hash,
                "timestamp": time.time()
            })
            tmp_path = self._checkpoint_path + ".tmp"
            with open(tmp_path, "w") as f:
                f.write(data)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp_path, self._checkpoint_path)
            logger.info(f"Saved height checkpoint: height={self.tip_height}")
        except OSError as e:
            logger.warning(f"Failed to save height checkpoint: {e}")
    
    def get_checkpoint(self):
        """Get the last saved height checkpoint."""
        with self.lock:
            return {
                "height": self._checkpoint_height,
                "hash": self._checkpoint_hash,
                "current_height": self.tip_height,
                "current_hash": self.tip_hash,
            }
    
    def save_checkpoint(self):
        """Public method to save checkpoint (called on shutdown)."""
        with self.lock:
            self._save_checkpoint()

    def _load(self):
        logger.info(f"Loading chain from {self.path} ...")
        _set_startup_progress("indexing", 0, "Indexing chain data")
        t0 = time.time()
        loaded_blocks = 0
        try:
            with open(self.path, "rb") as f:
                file_size = os.fstat(f.fileno()).st_size
                while True:
                    offset = f.tell()
                    line = f.readline()
                    if not line:
                        break
                    if not line.strip():
                        continue
                    rec = json.loads(line.decode("utf-8"))
                    h = rec["hash"]
                    self.by_hash[h] = self._header_record(rec)
                    self._block_offsets[h] = (
                        offset, len(line), hashlib.sha256(line).digest()
                    )
                    if rec["height"] > self.tip_height:
                        self.tip_height = rec["height"]
                        self.tip_hash = h
                    loaded_blocks += 1
                    if loaded_blocks % 1000 == 0:
                        progress = 25 * f.tell() / max(file_size, 1)
                        _set_startup_progress(
                            "indexing", progress, "Indexing chain data",
                            current=loaded_blocks,
                        )
                    if loaded_blocks % 5000 == 0:
                        logger.info(
                            "Read %d chain records; current tip height %d",
                            loaded_blocks, self.tip_height,
                        )
        except FileNotFoundError:
            logger.warning(f"Chain file not found: {self.path}, starting empty")
            return
        except json.JSONDecodeError as e:
            logger.error(f"Corrupted chain data: {e}")
            raise

        # A snapshot may contain blocks from side branches at heights also
        # present on the active chain. Keep every block in by_hash, then build
        # the height index from the selected tip's parent links instead of
        # letting file order choose a block independently at each height.
        if self.tip_hash is not None:
            _set_startup_progress("selecting_chain", 25,
                                  "Selecting the active chain")
            active_by_height = {}
            current = self.by_hash.get(self.tip_hash)
            expected_height = self.tip_height
            active_blocks = 0
            while current is not None:
                current_height = current.get("height")
                if current_height != expected_height:
                    raise ValueError(
                        "active chain height discontinuity: "
                        f"expected {expected_height}, found {current_height}"
                    )
                active_by_height[expected_height] = current
                active_blocks += 1
                if active_blocks % 1000 == 0:
                    progress = 25 + 5 * active_blocks / max(self.tip_height + 1, 1)
                    _set_startup_progress(
                        "selecting_chain", progress,
                        "Selecting the active chain", current=active_blocks,
                        total=self.tip_height + 1,
                    )
                if expected_height == 0:
                    break

                parent_hash = current.get("prev")
                parent = self.by_hash.get(parent_hash)
                if parent is None and isinstance(parent_hash, str):
                    parent = self.by_hash.get(parent_hash.lower())
                if parent is None:
                    raise ValueError(
                        "active chain is missing parent "
                        f"{parent_hash} for height {expected_height}"
                    )
                current = parent
                expected_height -= 1

            if 0 not in active_by_height:
                raise ValueError("active chain does not reach genesis")
            self.by_height = active_by_height
        _set_startup_progress("rebuilding_state", 30,
                              "Validating chain and rebuilding balances")

        elapsed = time.time() - t0
        side_blocks = len(self.by_hash) - len(self.by_height)
        logger.info(f"Loaded {len(self.by_hash)} blocks ({side_blocks} side-branch), "
                    f"tip height {self.tip_height} "
                    f"({self.tip_hash[:16] if self.tip_hash else 'none'}...) in {elapsed:.1f}s")
        self._rebuild_utxo()

    @staticmethod
    def _header_record(rec):
        """Keep the chain index small; block bodies remain in the JSONL file."""
        return {key: rec[key] for key in (
            "height", "version", "prev", "merkle", "time", "bits",
            "nonce", "hash",
        )}

    def _load_block_record(self, record):
        """Load a full block record from disk, or pass through in-memory fixtures."""
        if record is None or "txs" in record:
            return record

        location = getattr(self, "_block_offsets", {}).get(record.get("hash"))
        if location is None:
            raise ValueError(f"block body location unavailable for {record.get('hash')}")
        offset, length, expected_digest = location
        with open(self.path, "rb") as f:
            f.seek(offset)
            raw = f.read(length)
        if len(raw) != length:
            raise ValueError(f"truncated block record at offset {offset}")
        if hashlib.sha256(raw).digest() != expected_digest:
            raise ValueError(f"block record changed at offset {offset}")
        full_record = json.loads(raw.decode("utf-8"))
        for key in (
            "height", "version", "prev", "merkle", "time", "bits",
            "nonce", "hash",
        ):
            if full_record.get(key) != record.get(key):
                raise ValueError(f"block index mismatch for {record.get('hash')}")
        return full_record

    @staticmethod
    def _block_bytes(rec):
        """Normalize a persisted block record for consensus validation."""
        bits = rec["bits"]
        if isinstance(bits, str):
            bits = int(bits, 16)
        prev = rec["prev"]
        merkle = rec["merkle"]
        block = {
            "version": int(rec["version"]),
            "prev": bytes.fromhex(prev) if isinstance(prev, str) else bytes(prev),
            "merkle": bytes.fromhex(merkle) if isinstance(merkle, str)
                      else bytes(merkle),
            "time": int(rec["time"]), "bits": int(bits),
            "nonce": int(rec["nonce"]),
            "txs": [bytes.fromhex(tx) if isinstance(tx, str) else bytes(tx)
                    for tx in rec.get("txs", [])],
        }
        auxpow = rec.get("auxpow")
        if isinstance(auxpow, dict):
            def raw(value):
                return bytes.fromhex(value) if isinstance(value, str) else bytes(value)

            block["auxpow"] = {
                "parent_header": raw(auxpow["parent_header"]),
                "parent_coinbase": raw(auxpow["parent_coinbase"]),
                "coinbase_branch": [raw(item) for item in auxpow["coinbase_branch"]],
                "coinbase_index": int(auxpow["coinbase_index"]),
            }
        elif auxpow is not None:
            block["auxpow"] = auxpow
        return block

    @staticmethod
    def _header_only(rec):
        """Normalize just the header fields needed for DAA/history checks."""
        bits = rec["bits"]
        if isinstance(bits, str):
            bits = int(bits, 16)
        prev, merkle = rec["prev"], rec["merkle"]
        return {
            "version": int(rec["version"]),
            "prev": bytes.fromhex(prev) if isinstance(prev, str) else bytes(prev),
            "merkle": bytes.fromhex(merkle) if isinstance(merkle, str)
                      else bytes(merkle),
            "time": int(rec["time"]), "bits": int(bits),
            "nonce": int(rec["nonce"]), "txs": [],
        }

    def _rebuild_utxo(self):
        """Replay and validate every active-chain transaction before enabling RPC."""
        import txscript

        total_heights = self.tip_height + 1
        _set_startup_progress(
            "rebuilding_state", 30,
            "Validating chain and rebuilding balances", current=0,
            total=total_heights,
        )
        utxo = {}
        spent_pairs = set()
        validated = []
        try:
            if self.tip_height < 0:
                raise ValueError("chain is empty")
            logger.info("Validating active chain and rebuilding UTXO state through height %d",
                        self.tip_height)
            gf.verify_genesis("fork")
            previous = None
            for height in range(self.tip_height + 1):
                header = self.by_height.get(height)
                if header is None:
                    raise ValueError(f"chain history is missing height {height}")
                rec = self._load_block_record(header)
                blk = self._block_bytes(rec)
                header_hash = gf.sha256d(gf.ser_header(
                    blk["version"], blk["prev"], blk["merkle"], blk["time"],
                    blk["bits"], blk["nonce"]))
                if rec.get("hash") != header_hash.hex():
                    raise ValueError(f"header hash mismatch at height {height}")
                if height == 0:
                    genesis = gf.genesis_for("fork")
                    if any(blk[k] != genesis[k] for k in (
                            "version", "prev", "merkle", "time", "bits", "nonce")):
                        raise ValueError("chain does not start at the fork genesis")
                    if blk["txs"]:
                        raise ValueError("fork genesis must not contain transactions")
                else:
                    if blk["prev"] != previous:
                        raise ValueError(f"parent hash mismatch at height {height}")
                    next_spent = set(spent_pairs)
                    validator = (
                        gf.validate_auxpow if "auxpow" in blk
                        else gf.validate_block
                    )
                    bad = validator(
                        blk, validated[-1], height, validated, utxo=utxo,
                        spent_pairs=next_spent)
                    if bad:
                        raise ValueError(f"block {height} failed validation: {bad}")
                    txscript.apply_block_txs(blk["txs"], utxo, height)
                    spent_pairs = next_spent
                if height and height % 5000 == 0:
                    logger.info("Validated active chain through height %d", height)
                if height % 500 == 0 or height == self.tip_height:
                    progress = 30 + 64 * (height + 1) / max(total_heights, 1)
                    _set_startup_progress(
                        "rebuilding_state", progress,
                        "Validating chain and rebuilding balances",
                        current=height + 1, total=total_heights,
                    )
                previous = header_hash
                validated.append({key: blk[key] for key in (
                    "version", "prev", "merkle", "time", "bits", "nonce")}
                    | {"txs": []})
            self.utxo = utxo
            self.spent_pairs = spent_pairs
            self.mempool_view = {key: list(entries) for key, entries in utxo.items()}
            self.mempool_spent_pairs = set(spent_pairs)
            self.utxo_complete = True
            self.utxo_error = None
            self._validated_headers = validated
            logger.info("Validated UTXO state: %d outputs, %d spent Trifold leaves",
                        len(utxo), len(spent_pairs))
        except Exception as exc:
            self.utxo = {}
            self.spent_pairs = set()
            self.mempool_view = None
            self.mempool_spent_pairs = set()
            self.utxo_complete = False
            self.utxo_error = str(exc)
            self._validated_headers = None
            logger.error("UTXO state unavailable; balance and spending remain disabled: %s",
                         exc)
        _set_startup_progress(
            "finalizing", 95,
            "Finalizing node state" if self.utxo_complete else
            "Finalizing with limited wallet state",
            current=total_heights, total=total_heights,
        )
    
    def _calculate_metrics(self):
        """Calculate chain-wide metrics for AetherionEXCAL dashboard."""
        with self.lock:
            if not self.by_height:
                return

            total_diff = 0
            total_blocks = len(self.by_height)
            for index, rec in enumerate(self.by_height.values()):
                bits = rec.get("bits", 0)
                if isinstance(bits, str):
                    bits = int(bits, 16)
                target = bits_to_target(bits)
                if target > 0:
                    total_diff += (
                        0x00000000FFFF0000000000000000000000000000000000000000000000000000
                        // target
                    )
                if index % 1000 == 0:
                    progress = 95 + 4 * (index + 1) / total_blocks
                    _set_startup_progress(
                        "calculating_metrics", progress,
                        "Calculating chain metrics", current=index + 1,
                        total=total_blocks,
                    )
            self.metrics["total_difficulty"] = total_diff
            self.metrics["blocks_processed"] = len(self.by_height)
            self.metrics["last_block_time"] = self.by_height.get(
                self.tip_height, {}
            ).get("time")
            if len(self.by_height) < 2:
                return
            
            # Calculate average block time
            block_times = []
            for i in range(1, min(100, len(self.by_height))):
                if i in self.by_height and (i-1) in self.by_height:
                    current = self.by_height[i]
                    parent = self.by_height[i-1]
                    block_times.append(current["time"] - parent["time"])
            
            if block_times:
                self.metrics["avg_block_time"] = sum(block_times) / len(block_times)
            
            # Estimate hashrate (blocks per second * difficulty)
            if self.metrics["avg_block_time"] > 0:
                self.metrics["hashrate_estimate"] = total_diff / (self.metrics["avg_block_time"] * len(self.by_height))

    def _update_metrics_for_block(self, block, height):
        """Update chain metrics without rescanning the entire chain per block."""
        target = bits_to_target(block["bits"])
        if target > 0:
            difficulty = (
                0x00000000FFFF0000000000000000000000000000000000000000000000000000
                // target
            )
            self.metrics["total_difficulty"] += difficulty

        if height < 100:
            block_times = [
                self.by_height[index]["time"] - self.by_height[index - 1]["time"]
                for index in range(1, height + 1)
            ]
            self.metrics["avg_block_time"] = (
                sum(block_times) / len(block_times) if block_times else 0
            )

        self.metrics["blocks_processed"] = height + 1
        self.metrics["last_block_time"] = block["time"]
        if self.metrics["avg_block_time"] > 0:
            self.metrics["hashrate_estimate"] = (
                self.metrics["total_difficulty"]
                / (self.metrics["avg_block_time"] * (height + 1))
            )

    def _rec_to_rpc(self, rec):
        """Convert a chain record to the RPC response format.
        stratum_fork.py expects bits as a hex string (int(blk['bits'], 16))."""
        out = dict(rec)
        out["bits"] = f"{rec['bits']:08x}"
        return out

    def getblockcount(self):
        with self.lock:
            return self.tip_height

    def getbestblockhash(self):
        with self.lock:
            return self.tip_hash

    def getblock(self, block_hash):
        with self.lock:
            rec = self.by_hash.get(block_hash)
            if rec is None:
                return None
            rec = self._load_block_record(rec)
            return self._rec_to_rpc(rec)

    def _block_summary(self, rec):
        import txscript

        txs = rec.get("txs", [])
        txids = [
            txscript.txid_display(bytes.fromhex(tx) if isinstance(tx, str) else bytes(tx))
            for tx in txs
        ]
        bits = rec["bits"]
        return {
            "height": rec["height"],
            "hash": rec["hash"],
            "prev": rec.get("prev"),
            "merkle": rec.get("merkle"),
            "time": rec["time"],
            "bits": f"{bits:08x}" if isinstance(bits, int) else bits,
            "nonce": rec["nonce"],
            "tx_count": len(txids),
            "txids": txids,
        }

    def getblocksummary(self, identifier):
        with self.lock:
            if isinstance(identifier, int) and not isinstance(identifier, bool):
                rec = self.by_height.get(identifier)
            else:
                rec = self.by_hash.get(str(identifier).lower())
            rec = self._load_block_record(rec)
            return self._block_summary(rec) if rec is not None else None

    def getrecentblocks(self, count=12):
        try:
            count = max(1, min(int(count), 50))
        except (TypeError, ValueError):
            count = 12
        with self.lock:
            start = self.tip_height
            recent = [
                self.by_height[height]
                for height in range(start, max(-1, start - count), -1)
                if height in self.by_height
            ]
        return [self._block_summary(self._load_block_record(rec))
                for rec in recent]

    def getmempoolinfo(self):
        import txscript

        with self.lock:
            raw_transactions = list(self.mempool.values())
        node = getattr(ForkRPCHandler, "p2p_node", None)
        if node is not None:
            raw_transactions.extend(node.mempool.values())

        rows_by_txid = {}
        for raw in raw_transactions:
            txid = txscript.txid_display(raw)
            rows_by_txid[txid] = {"txid": txid, "size_bytes": len(raw)}
        rows = list(rows_by_txid.values())
        rows.sort(key=lambda row: row["txid"])
        return {
            "size": len(rows),
            "bytes": sum(row["size_bytes"] for row in rows),
            "transactions": rows,
        }

    def submitblock(self, blk):
        """Validate a block against the active UTXO and commit atomically."""
        import txscript
        try:
            candidate = {
                "version": int(blk["version"]),
                "prev": bytes.fromhex(blk["prev"]) if isinstance(blk["prev"], str)
                        else bytes(blk["prev"]),
                "merkle": bytes.fromhex(blk["merkle"]) if isinstance(blk["merkle"], str)
                          else bytes(blk["merkle"]),
                "time": int(blk["time"]),
                "bits": int(blk["bits"], 16) if isinstance(blk["bits"], str)
                        else int(blk["bits"]),
                "nonce": int(blk["nonce"]),
                "txs": [bytes.fromhex(tx) if isinstance(tx, str) else bytes(tx)
                        for tx in blk.get("txs", [])],
            }
            auxpow = blk.get("auxpow")
            if auxpow is not None:
                candidate["auxpow"] = {
                    "parent_header": (
                        bytes.fromhex(auxpow["parent_header"])
                        if isinstance(auxpow["parent_header"], str)
                        else bytes(auxpow["parent_header"])
                    ),
                    "parent_coinbase": (
                        bytes.fromhex(auxpow["parent_coinbase"])
                        if isinstance(auxpow["parent_coinbase"], str)
                        else bytes(auxpow["parent_coinbase"])
                    ),
                    "coinbase_branch": [
                        bytes.fromhex(item) if isinstance(item, str) else bytes(item)
                        for item in auxpow["coinbase_branch"]
                    ],
                    "coinbase_index": int(auxpow["coinbase_index"]),
                }
        except (KeyError, TypeError, ValueError, OverflowError) as exc:
            return None, f"malformed block: {exc}"
        if ("auxpow" in candidate
                and (len(candidate["auxpow"]["parent_header"]) != 80
                     or not candidate["auxpow"]["parent_coinbase"]
                     or any(len(branch) != 32 for branch in
                            candidate["auxpow"]["coinbase_branch"]))):
            return None, "malformed block: invalid AuxPoW attachment"
        if not self.utxo_complete:
            return None, f"validated UTXO state unavailable: {self.utxo_error}"

        with self.lock:
            if not self.utxo_complete:
                return None, f"validated UTXO state unavailable: {self.utxo_error}"
            parent_rec = self.by_height.get(self.tip_height)
            if parent_rec is None:
                return None, "active chain tip unavailable"
            if candidate["prev"].hex() != parent_rec["hash"]:
                return None, "block must extend the validated active-chain tip"
            height = self.tip_height + 1
            chain = self._validated_headers
            if chain is None or len(chain) != height:
                return None, "validated header history unavailable"
            next_spent = set(self.spent_pairs)
            validator = (
                gf.validate_auxpow if "auxpow" in candidate
                else gf.validate_block
            )
            bad = validator(candidate, chain[-1], height, chain,
                            utxo=self.utxo, spent_pairs=next_spent)
            if bad:
                return None, bad

            header_hash = gf.sha256d(gf.ser_header(
                candidate["version"], candidate["prev"], candidate["merkle"],
                candidate["time"], candidate["bits"], candidate["nonce"]))
            hash_hex = header_hash.hex()
            new_rec = {
                "height": height, "version": candidate["version"],
                "prev": candidate["prev"].hex(),
                "merkle": candidate["merkle"].hex(),
                "time": candidate["time"], "bits": candidate["bits"],
                "nonce": candidate["nonce"], "hash": hash_hex,
                "txs": [tx.hex() for tx in candidate["txs"]],
            }
            if "auxpow" in candidate:
                auxpow = candidate["auxpow"]
                new_rec["auxpow"] = {
                    "parent_header": auxpow["parent_header"].hex(),
                    "parent_coinbase": auxpow["parent_coinbase"].hex(),
                    "coinbase_branch": [
                        item.hex() for item in auxpow["coinbase_branch"]
                    ],
                    "coinbase_index": auxpow["coinbase_index"],
                }
            encoded_record = (json.dumps(new_rec) + "\n").encode("utf-8")
            try:
                with open(self.path, "ab") as f:
                    offset = f.tell()
                    f.write(encoded_record)
                    f.flush()
                    os.fsync(f.fileno())
            except OSError as exc:
                return None, f"could not persist validated block: {exc}"

            txscript.apply_block_txs(candidate["txs"], self.utxo, height)
            self.spent_pairs = next_spent
            header_record = self._header_record(new_rec)
            if not hasattr(self, "_block_offsets"):
                self._block_offsets = {}
            self._block_offsets[hash_hex] = (
                offset, len(encoded_record),
                hashlib.sha256(encoded_record).digest(),
            )
            self.by_hash[hash_hex] = header_record
            self.by_height[height] = header_record
            self.tip_height = height
            self.tip_hash = hash_hex
            chain.append({
                key: candidate[key]
                for key in ("version", "prev", "merkle", "time", "bits", "nonce")
            } | {"txs": []})
            self._update_metrics_for_block(candidate, height)
            
            # Update checkpoint height tracking
            self._checkpoint_height = height
            self._checkpoint_hash = hash_hex
            
            # Save checkpoint immediately so height is persisted on every block
            self._save_checkpoint()
            # Pending entries are revalidated by their senders after this
            # commit, avoiding a stale view or a conflicting leaf reservation.
            self.mempool.clear()
            self.mempool_view = {key: list(entries) for key, entries in self.utxo.items()}
            self.mempool_spent_pairs = set(self.spent_pairs)

        logger.info("Block accepted: height %d, hash %s...", height, hash_hex[:16])
        return {"height": height, "status": "accepted", "hash": hash_hex}, None
    
    # --- AetherionEXCAL: Advanced Query Methods ---
    
    def getblockbyheight(self, height):
        """Get block by height instead of hash."""
        with self.lock:
            rec = self.by_height.get(height)
            if rec is None:
                return None
            rec = self._load_block_record(rec)
            return self._rec_to_rpc(rec)
    
    def getmetrics(self):
        """Return comprehensive chain metrics."""
        with self.lock:
            uptime = time.time() - self.metrics["start_time"]
            return {
                "chain_height": self.tip_height,
                "chain_hash": self.tip_hash,
                "blocks_loaded": len(self.by_hash),
                "avg_block_time": self.metrics["avg_block_time"],
                "total_difficulty": self.metrics["total_difficulty"],
                "hashrate_estimate": self.metrics["hashrate_estimate"],
                "uptime_seconds": uptime,
                "last_block_time": self.metrics["last_block_time"],
                "version": "2.0.0"
            }

    def getnetworkinfo(self):
        """Return network information and status."""
        p2p_node = getattr(ForkRPCHandler, "p2p_node", None)
        connections = p2p_node.get_peer_count() if p2p_node else 0
        return {
            "version": "2.0.0",
            "protocol_version": 70016,
            "network": "excal-fork",
            "chain": "excalibur",
            "blocks": self.tip_height,
            "time_offset": 0,
            "connections": connections,
            "network_active": p2p_node is not None,
            "features": [
                "p2p-v1",
                "header-relay",
                "pq-hash-lock-consensus"
            ]
        }

    def getwalletutxos(self, addresses):
        """Return confirmed PQH outputs only when full UTXO state is loaded."""
        if not self.utxo_complete:
            return {
                "complete": False,
                "utxos": [],
                "error": (
                    "Wallet RPC disabled: this node has no complete validated "
                    f"UTXO set ({self.utxo_error})."
                ),
            }
        import txscript
        wanted = set()
        for address in addresses:
            try:
                if (
                    not isinstance(address, str)
                    or len(address) != 40
                    or address != address.upper()
                ):
                    raise ValueError("address must be 40 uppercase hex characters")
                lock = txscript.lock_pqh(bytes.fromhex(address))
            except (AssertionError, TypeError, ValueError):
                raise ValueError(f"invalid PQH address: {address!r}")
            wanted.add(lock)

        result = []
        with self.lock:
            tip_height = self.tip_height
            for (txid, vout), entries in self.utxo.items():
                for value, script, coinbase, height in entries:
                    if script in wanted:
                        pending_spend = not bool(
                            self.mempool_view.get((txid, vout)))
                        mature = (
                            not coinbase
                            or tip_height + 1 - height
                            >= txscript.COINBASE_MATURITY
                        )
                        result.append({
                            "txid": txid.hex(),
                            "vout": vout,
                            "value": value,
                            "script": script.hex(),
                            "coinbase": coinbase,
                            "height": height,
                            "tip_height": tip_height,
                            "mature": mature,
                            "pending_spend": pending_spend,
                            "spendable": mature and not pending_spend,
                        })
        return {"complete": True, "utxos": result}

    def getwallethistory(self, addresses):
        history_lock = getattr(self, "_wallet_history_lock", None)
        if history_lock is None:
            history_lock = threading.Lock()
            self._wallet_history_lock = history_lock
        with history_lock:
            return self._getwallethistory_locked(addresses)

    def _getwallethistory_locked(self, addresses):
        """Return confirmed and pending transactions involving wallet addresses."""
        import txscript

        if not self.utxo_complete:
            return {
                "complete": False,
                "transactions": [],
                "error": (
                    "Wallet history RPC disabled: this node has no complete "
                    f"validated chain ({self.utxo_error})."
                ),
            }
        if not isinstance(addresses, list):
            raise ValueError("expected an array of wallet addresses")

        wanted = {}
        for address in addresses:
            try:
                if (not isinstance(address, str) or len(address) != 40
                        or address != address.upper()):
                    raise ValueError
                decoded_address = bytes.fromhex(address)
                if len(decoded_address) != 20:
                    raise ValueError
                lock = txscript.lock_pqh(decoded_address)
            except (AssertionError, TypeError, ValueError):
                raise ValueError(f"invalid PQH address: {address!r}")
            wanted[lock] = address

        def raw_bytes(raw):
            return bytes.fromhex(raw) if isinstance(raw, str) else bytes(raw)

        with self.lock:
            tip_height = self.tip_height
            tip_hash = getattr(self, "tip_hash", None)
            pending_raw = list(getattr(self, "mempool", {}).values())
        p2p_node = getattr(ForkRPCHandler, "p2p_node", None)
        if p2p_node is not None:
            pending_raw.extend(list(getattr(p2p_node, "mempool", {}).values()))
        try:
            pending_fingerprint = tuple(sorted(
                txscript.txid_display(raw_bytes(raw)) for raw in pending_raw
            ))
        except (TypeError, ValueError):
            pending_fingerprint = None
        address_key = tuple(sorted(wanted))
        cache_key = (
            tip_height, tip_hash, address_key, pending_fingerprint)
        cached = getattr(self, "_wallet_history_cache", None)
        if cached and cached[0] == cache_key:
            return cached[1]

        state = getattr(self, "_wallet_history_state", None)
        state_height = state.get("height", -1) if state else -1
        can_extend = bool(
            state
            and state.get("addresses") == address_key
            and state_height <= tip_height
        )
        with self.lock:
            ancestor = self.by_height.get(state_height) if can_extend else None
            can_extend = bool(
                can_extend
                and ancestor is not None
                and ancestor.get("hash") == state.get("hash")
            )
            if can_extend:
                blocks = [self.by_height.get(height)
                          for height in range(state_height + 1, tip_height + 1)]
            else:
                blocks = [self.by_height.get(height)
                          for height in range(tip_height + 1)]
        if can_extend:
            previous_hash = state["hash"]
            for block in blocks:
                if (block is None or block.get("prev") != previous_hash):
                    can_extend = False
                    break
                previous_hash = block.get("hash")
            if not can_extend:
                with self.lock:
                    blocks = [self.by_height.get(height)
                              for height in range(tip_height + 1)]
        if not can_extend:
            state = None
        if any(block is None for block in blocks):
            return {
                "complete": False,
                "transactions": [],
                "error": "validated active-chain history is incomplete",
            }

        def display_script(script):
            if len(script) == 21 and script[0] == 0x02:
                return script[1:].hex().upper()
            return script.hex()

        if state:
            rows = state["rows"]
            known_txids = state["known_txids"]
            unspent = state["unspent"]
        else:
            rows = []
            known_txids = set()
            unspent = {}
        try:
            for block_header in blocks:
                block = self._load_block_record(block_header)
                height = block["height"]
                block_time = int(block.get("time", 0))
                for tx_index, raw in enumerate(block.get("txs", [])):
                    tx = raw_bytes(raw)
                    parsed = txscript.parse_tx(tx)
                    input_outputs = []
                    if tx_index:
                        for vin in parsed["vin"]:
                            input_outputs.extend(
                                unspent.pop((vin["prev"], vin["idx"]), []))

                    txid = txscript.txid_display(tx)
                    known_txids.add(txid)
                    outputs = []
                    txid_internal = txscript.txid_internal(tx)
                    for index, vout in enumerate(parsed["vout"]):
                        output = (vout["value"], vout["script"])
                        outputs.append(output)
                        unspent[(txid_internal, index)] = [output]

                    wallet_inputs = [item for item in input_outputs
                                     if item[1] in wanted]
                    wallet_outputs = [item for item in outputs
                                      if item[1] in wanted]
                    if not wallet_inputs and not wallet_outputs:
                        continue

                    outgoing = bool(wallet_inputs)
                    visible_outputs = [
                        item for item in outputs if item[1] not in wanted
                    ] if outgoing else wallet_outputs
                    visible_inputs = [
                        item for item in input_outputs if item[1] not in wanted
                    ] if not outgoing else wallet_inputs
                    value = sum(item[0] for item in visible_outputs)
                    destinations = []
                    for _amount, script in visible_outputs:
                        destination = display_script(script)
                        if destination not in destinations:
                            destinations.append(destination)
                    sources = []
                    for _amount, script in visible_inputs:
                        source = (wanted[script] if script in wanted
                                  else display_script(script))
                        if source not in sources:
                            sources.append(source)
                    total_inputs = sum(item[0] for item in input_outputs)
                    total_outputs = sum(item[0] for item in outputs)
                    rows.append({
                        "tx_id": txid,
                        "type": "transfer" if outgoing else "receive",
                        "value": value,
                        "fee": max(0, total_inputs - total_outputs)
                               if input_outputs else 0,
                        "from": ", ".join(sources),
                        "to": ", ".join(destinations),
                        "height": height,
                        "timestamp": block_time,
                        "status": "confirmed",
                        "_order": tx_index,
                    })

            self._wallet_history_state = {
                "addresses": address_key,
                "height": tip_height,
                "hash": tip_hash,
                "rows": rows,
                "known_txids": known_txids,
                "unspent": unspent,
            }
            history_rows = [
                dict(row, confirmations=tip_height - row["height"] + 1)
                for row in rows
            ]

            pending = {}
            pending_outputs = {}
            for raw in pending_raw:
                tx = raw_bytes(raw)
                txid = txscript.txid_display(tx)
                if txid in known_txids:
                    continue
                pending[txid] = tx
                parsed = txscript.parse_tx(tx)
                for index, vout in enumerate(parsed["vout"]):
                    pending_outputs[(txscript.txid_internal(tx), index)] = [
                        (vout["value"], vout["script"])
                    ]

            pending_time = int(time.time())
            for txid, tx in pending.items():
                parsed = txscript.parse_tx(tx)
                input_outputs = []
                for vin in parsed["vin"]:
                    input_outputs.extend(
                        pending_outputs.get(
                            (vin["prev"], vin["idx"]),
                            unspent.get((vin["prev"], vin["idx"]), []),
                        )
                    )
                outputs = [(vout["value"], vout["script"])
                           for vout in parsed["vout"]]
                wallet_inputs = [item for item in input_outputs
                                 if item[1] in wanted]
                wallet_outputs = [item for item in outputs
                                  if item[1] in wanted]
                if not wallet_inputs and not wallet_outputs:
                    continue
                outgoing = bool(wallet_inputs)
                visible_outputs = [
                    item for item in outputs if item[1] not in wanted
                ] if outgoing else wallet_outputs
                visible_inputs = wallet_inputs if outgoing else [
                    item for item in input_outputs if item[1] not in wanted
                ]
                destinations = list(dict.fromkeys(
                    display_script(script) for _amount, script in visible_outputs
                ))
                sources = list(dict.fromkeys(
                    wanted[script] if script in wanted else display_script(script)
                    for _amount, script in visible_inputs
                ))
                total_inputs = sum(item[0] for item in input_outputs)
                total_outputs = sum(item[0] for item in outputs)
                history_rows.append({
                    "tx_id": txid,
                    "type": "transfer" if outgoing else "receive",
                    "value": sum(item[0] for item in visible_outputs),
                    "fee": max(0, total_inputs - total_outputs)
                           if input_outputs else 0,
                    "from": ", ".join(sources),
                    "to": ", ".join(destinations),
                    "height": None,
                    "timestamp": pending_time,
                    "confirmations": 0,
                    "status": "unconfirmed",
                    "_order": 0,
                })
        except (KeyError, TypeError, ValueError) as exc:
            self._wallet_history_state = None
            return {
                "complete": False,
                "transactions": [],
                "error": f"could not read validated transaction history: {exc}",
            }

        history_rows.sort(key=lambda row: (
            row["height"] is None,
            row["height"] if row["height"] is not None else tip_height + 1,
            row["_order"],
        ), reverse=True)
        for row in history_rows:
            row.pop("_order", None)
        result = {"complete": True, "transactions": history_rows}
        with self.lock:
            self._wallet_history_cache = (cache_key, result)
        return result

    def getutxos(self, lock_hex):
        """Return validated confirmed outputs for one exact script lock."""
        if not self.utxo_complete:
            raise RuntimeError(
                f"validated UTXO state unavailable: {self.utxo_error}")
        import txscript
        try:
            lock = bytes.fromhex(lock_hex)
        except (TypeError, ValueError) as exc:
            raise ValueError("lock must be hexadecimal") from exc
        if not lock or txscript.lock_type(lock) is None:
            raise ValueError("unrecognized script lock")
        rows = []
        with self.lock:
            tip_height = self.tip_height
            for (txid, vout), entries in self.utxo.items():
                for value, script, coinbase, height in entries:
                    if script != lock:
                        continue
                    mature = (
                        not coinbase
                        or tip_height + 1 - height
                        >= txscript.COINBASE_MATURITY
                    )
                    pending_spend = not bool(
                        self.mempool_view.get((txid, vout)))
                    rows.append({
                        "txid": txid.hex(), "vout": vout,
                        "value": value, "lock": script.hex(),
                        "coinbase": coinbase, "height": height,
                        "cb_h": height if coinbase else 0,
                        "tip_height": tip_height, "mature": mature,
                        "pending_spend": pending_spend,
                        "spendable": mature and not pending_spend,
                    })
        return rows

    def sendrawtransaction(self, raw_hex, relay=True):
        """Validate a consensus transaction against confirmed and pending UTXOs."""
        if not self.utxo_complete or self.mempool_view is None:
            raise RuntimeError(
                "Transaction submission disabled: node has no complete validated UTXO set"
            )
        try:
            tx = bytes.fromhex(raw_hex)
        except (TypeError, ValueError) as exc:
            raise ValueError("transaction must be hexadecimal") from exc
        if not tx or len(tx) > 1_000_000:
            raise ValueError("transaction size is invalid")
        import txscript
        with self.lock:
            view = {key: list(entries) for key, entries in self.mempool_view.items()}
            spent = set(self.mempool_spent_pairs)
            ok, reason, _fee = txscript.validate_tx(
                tx, self.utxo, self.tip_height + 1, view=view,
                spent_pairs=spent,
            )
            if not ok:
                raise ValueError(f"transaction rejected: {reason}")
            txid = txscript.txid_display(tx)
            self.mempool_view = view
            self.mempool_spent_pairs = spent
            self.mempool[txid] = tx
        p2p_node = getattr(ForkRPCHandler, "p2p_node", None)
        if relay and p2p_node:
            p2p_node.relay_transaction(tx)
        return txid
    
    def getgovernanceproposals(self):
        """List all governance proposals."""
        with self.lock:
            return list(self.governance_proposals.values())
    
    def submitgovernanceproposal(self, proposal):
        """Submit a new governance proposal."""
        with self.lock:
            proposal_id = hashlib.sha256(json.dumps(proposal, sort_keys=True).encode()).hexdigest()[:16]
            proposal["id"] = proposal_id
            proposal["created_at"] = int(time.time())
            proposal["votes_for"] = 0
            proposal["votes_against"] = 0
            proposal["status"] = "active"
            self.governance_proposals[proposal_id] = proposal
            return {"id": proposal_id, "status": "submitted"}
    
    def votegovernance(self, proposal_id, vote):
        """Vote on a governance proposal."""
        with self.lock:
            proposal = self.governance_proposals.get(proposal_id)
            if not proposal:
                return None, "proposal not found"
            if vote == "for":
                proposal["votes_for"] += 1
            else:
                proposal["votes_against"] += 1
            return {"status": "vote recorded"}, None
    
    def getstakingvalidators(self):
        """List all staking validators."""
        with self.lock:
            return list(self.staking_validators.values())
    
    def registerstakingvalidator(self, validator):
        """Register a new staking validator."""
        with self.lock:
            validator_id = hashlib.sha256(validator.get("pubkey", "").encode()).hexdigest()[:16]
            validator["id"] = validator_id
            validator["registered_at"] = int(time.time())
            validator["status"] = "active"
            validator["delegated_stake"] = 0
            self.staking_validators[validator_id] = validator
            return {"id": validator_id, "status": "registered"}
    
    def getsmartcontracts(self):
        """List all deployed smart contracts."""
        with self.lock:
            return list(self.smart_contracts.values())
    
    def deploysmartcontract(self, contract):
        """Deploy a new smart contract."""
        with self.lock:
            contract_address = hashlib.sha256(contract.get("code", "").encode()).hexdigest()
            contract["address"] = contract_address
            contract["deployed_at"] = int(time.time())
            contract["status"] = "active"
            self.smart_contracts[contract_address] = contract
            return {"address": contract_address, "status": "deployed"}
    
    def gettreasuryinfo(self):
        """Return treasury and burn information."""
        return {
            "treasury_balance": 0,  # Would be calculated from chain
            "total_burned": 0,       # Would be calculated from chain
            "annual_yield_rate": 0.05,
            "reserve_percentage": 5.0,
            "burn_percentage": 1.0
        }
    
    def getlightningchannels(self):
        """Return Lightning Network channel information."""
        return {
            "channels_open": 0,
            "channels_pending": 0,
            "total_capacity": 0,
            "features": [
                "htlc",
                "multi-path-payments",
                "static_remote_key"
            ]
        }

    # -----------------------------------------------------------------------
    # BTC-EXCAL Atomic Swap Operations
    # -----------------------------------------------------------------------
    def create_atomic_swap(self, direction="excal_to_btc", excal_amount=100_000_000,
                           btc_amount=10_000_000, excal_refund_addr="", btc_refund_addr="",
                           claim_pubkey_hex=None, refund_pubkey_hex=None, btc_tip=0,
                           direction_str=None, **kwargs):
        if not self.btc_bridge:
            raise RuntimeError("BTC bridge not available on this node")
        if direction_str is not None:
            direction = direction_str
        if not excal_refund_addr:
            excal_refund_addr = kwargs.get("initiator_address") or kwargs.get("excal_refund_address") or "0" * 40
        if not btc_refund_addr:
            btc_refund_addr = kwargs.get("initiator_btc_address") or kwargs.get("btc_refund_address") or "bc1q" + "0" * 38
        claim_pub = bytes.fromhex(claim_pubkey_hex) if claim_pubkey_hex else None
        refund_pub = bytes.fromhex(refund_pubkey_hex) if refund_pubkey_hex else None
        res = self.btc_bridge.create_excal_to_btc_offer(
            excal_amount_swords=int(excal_amount),
            btc_amount_sats=int(btc_amount),
            excal_refund_address=excal_refund_addr,
            btc_refund_address=btc_refund_addr,
            claim_pubkey=claim_pub,
            refund_pubkey=refund_pub,
            btc_tip_height=int(btc_tip),
        )
        if isinstance(res, dict):
            offer = res.get("offer", {})
            swap = res.get("swap", {})
            res["swap_id"] = offer.get("swap_id") or swap.get("swap_id", "")
            res["status"] = swap.get("status", "init")
            res["btc_htlc_address"] = offer.get("btc_lock_address", "")
        return res

    def list_atomic_swaps(self):
        if not self.btc_bridge:
            return []
        return self.btc_bridge.list_local_swaps()

    def get_atomic_swap(self, swap_id):
        if not self.btc_bridge:
            return None
        return self.btc_bridge.protocol.get_swap_summary(swap_id)

    def lock_atomic_swap_excal(self, swap_id, funding_txid, funding_vout=0, lock_script_hex=""):
        if not self.btc_bridge:
            raise RuntimeError("BTC bridge not available on this node")
        return self.btc_bridge.mark_excal_locked(swap_id, funding_txid, int(funding_vout), lock_script_hex)

    def lock_atomic_swap_btc(self, swap_id, funding_txid, funding_vout=0, lock_script_hex=""):
        if not self.btc_bridge:
            raise RuntimeError("BTC bridge not available on this node")
        return self.btc_bridge.mark_btc_locked(swap_id, funding_txid, int(funding_vout), lock_script_hex)

    def claim_atomic_swap(self, swap_id, chain, claim_txid, secret_preimage_hex):
        if not self.btc_bridge:
            raise RuntimeError("BTC bridge not available on this node")
        return self.btc_bridge.mark_claimed(swap_id, chain, claim_txid, secret_preimage_hex)

    def _find_confirmed_transaction(self, txid):
        import txscript

        wanted = txid.lower()
        with self.lock:
            for height, header in self.by_height.items():
                record = self._load_block_record(header)
                for encoded_tx in record.get("txs", []):
                    try:
                        raw_tx = (
                            bytes.fromhex(encoded_tx)
                            if isinstance(encoded_tx, str) else bytes(encoded_tx)
                        )
                    except (TypeError, ValueError):
                        continue
                    if txscript.txid_display(raw_tx) == wanted:
                        return raw_tx, height
        return None, None

    def _verify_excal_refund(self, swap_id, refund_txid):
        import txscript

        if not self.utxo_complete:
            raise RuntimeError(
                f"Cannot verify EXCAL refund: validated UTXO state unavailable "
                f"({self.utxo_error})"
            )
        if (not isinstance(refund_txid, str) or len(refund_txid) != 64
                or any(char not in "0123456789abcdefABCDEF"
                       for char in refund_txid)):
            raise ValueError("EXCAL refund transaction ID must be 64 hex characters")

        protocol = self.btc_bridge.protocol
        swap = protocol._swaps.get(swap_id)
        if not swap or not swap.excal_htlc:
            raise ValueError("Swap has no recorded EXCAL HTLC")
        htlc = swap.excal_htlc
        try:
            funding_txid = htlc.funding_txid
            funding_vout = htlc.funding_vout
            expected_secret_hash = swap.secret_hash
            if (len(funding_txid) != 64
                    or any(char not in "0123456789abcdefABCDEF"
                           for char in funding_txid)
                    or not isinstance(funding_vout, int)
                    or isinstance(funding_vout, bool)
                    or funding_vout < 0):
                raise ValueError
        except (AttributeError, TypeError, ValueError) as exc:
            raise ValueError("Swap has invalid EXCAL HTLC funding data") from exc

        funding_raw, funding_height = self._find_confirmed_transaction(funding_txid)
        if funding_raw is None:
            raise RuntimeError("Recorded EXCAL HTLC funding transaction is not confirmed")
        refund_raw, refund_height = self._find_confirmed_transaction(refund_txid)
        if refund_raw is None:
            raise RuntimeError("EXCAL refund transaction is not confirmed on this chain")

        try:
            funding = txscript.parse_tx(funding_raw)
            refund = txscript.parse_tx(refund_raw)
            if funding_vout >= len(funding["vout"]):
                raise ValueError("recorded HTLC funding output does not exist")
            output = funding["vout"][funding_vout]
            matching_inputs = [
                txin for txin in refund["vin"]
                if (txin["prev"] == bytes.fromhex(funding_txid)[::-1]
                    and txin["idx"] == funding_vout)
            ]
            if len(matching_inputs) != 1:
                raise ValueError(
                    "EXCAL refund does not spend the recorded HTLC output"
                )

            script_sig = matching_inputs[0]["script"]
            if (len(script_sig) != 201
                    or script_sig[0] != txscript.HTLC_REFUND
                    or script_sig[98] != txscript.SIGHASH_ALL):
                raise ValueError("EXCAL spend does not use the HTLC refund path")
            descriptor = script_sig[99:201]
            details = txscript.parse_htlc_descriptor(descriptor)
            if (script_sig[1:34] != details["refund_pubkey"]
                    or details["secret_hash"] != expected_secret_hash):
                raise ValueError("EXCAL refund does not match the recorded swap")
            if (output["script"] != txscript.lock_htlc_for_descriptor(descriptor)
                    or output["value"] != htlc.funding_amount):
                raise ValueError("Recorded funding output does not match the swap HTLC")
            if (details["timeout"] <= funding_height
                    or refund_height < details["timeout"]):
                raise ValueError("EXCAL HTLC refund timeout has not been reached")
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError(f"Invalid confirmed EXCAL refund: {exc}") from exc

    def refund_atomic_swap(self, swap_id, chain, refund_txid):
        if not self.btc_bridge:
            raise RuntimeError("BTC bridge not available on this node")
        if chain.lower() == "excal":
            self._verify_excal_refund(swap_id, refund_txid)
            swap = self.btc_bridge.protocol.refund_excal(swap_id, refund_txid)
        elif chain.lower() == "btc":
            swap = self.btc_bridge.protocol.refund_btc(swap_id, refund_txid)
        else:
            raise ValueError(f"unknown chain {chain}")
        return self.btc_bridge.protocol.get_swap_summary(swap.swap_id)

    def get_atomic_swap_health(self):
        if not self.btc_bridge:
            return {"healthy": False, "status": "unavailable"}
        rep = self.btc_bridge.health()
        rep["healthy"] = True
        return rep


# --- RPC handler ---

class ForkRPCHandler(http.server.BaseHTTPRequestHandler):
    store: ChainStore = None  # set at class level
    p2p_node = None

    def log_message(self, format, *args):
        # Suppress default logging
        pass

    def do_POST(self):
        content_length = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(content_length)
        try:
            req = json.loads(body)
        except json.JSONDecodeError:
            self._send_error(1, "invalid JSON")
            return

        method = req.get("method", "")
        params = req.get("params", [])
        req_id = req.get("id")

        result = None
        error = None

        try:
            if method == "getstartupstatus":
                result = _get_startup_progress()
            elif self.store is None:
                error = "node is still starting"
            # Core methods
            elif method == "getblockcount":
                result = self.store.getblockcount()
            elif method == "getbestblockhash":
                result = self.store.getbestblockhash()
            elif method == "getblock":
                if not params:
                    error = "missing block hash parameter"
                else:
                    block_hash = params[0]
                    rec = self.store.getblock(block_hash)
                    if rec is None:
                        error = f"block not found: {block_hash}"
                    else:
                        result = rec
            elif method == "getblockbyheight":
                if not params:
                    error = "missing height parameter"
                else:
                    height = params[0]
                    rec = self.store.getblockbyheight(height)
                    if rec is None:
                        error = f"block not found at height: {height}"
                    else:
                        result = rec
            elif method == "getblocksummary":
                if not params:
                    error = "missing block height or hash parameter"
                else:
                    result = self.store.getblocksummary(params[0])
                    if result is None:
                        error = f"block not found: {params[0]}"
            elif method == "getrecentblocks":
                result = self.store.getrecentblocks(params[0] if params else 12)
            elif method == "getmempoolinfo":
                result = self.store.getmempoolinfo()
            elif method == "getnewaddress":
                error = "Use the encrypted wallet to generate a PQH address"
            elif method == "getwalletutxos":
                if not params or not isinstance(params[0], list):
                    error = "expected an array of wallet addresses"
                else:
                    result = self.store.getwalletutxos(params[0])
            elif method == "getwallethistory":
                if not params or not isinstance(params[0], list):
                    error = "expected an array of wallet addresses"
                else:
                    result = self.store.getwallethistory(params[0])
            elif method == "getutxos":
                if not params or not isinstance(params[0], str):
                    error = "expected a script lock hex string"
                else:
                    result = self.store.getutxos(params[0])
            elif method == "sendrawtransaction":
                if not params:
                    error = "missing raw transaction"
                else:
                    result = self.store.sendrawtransaction(params[0])
            elif method == "getpeerinfo":
                node = getattr(ForkRPCHandler, "p2p_node", None)
                result = node.get_peer_stats() if node else []
            elif method == "getnetworkhealth":
                node = getattr(ForkRPCHandler, "p2p_node", None)
                result = node.get_network_health() if node else None
            elif method == "getereprstats":
                node = getattr(ForkRPCHandler, "p2p_node", None)
                result = node.get_erepr_stats() if node else None
            elif method == "submitblock":
                if not params:
                    error = "missing block parameter"
                else:
                    blk = params[0]
                    result, error = self.store.submitblock(blk)
            elif method == "getcheckpoint":
                result = self.store.get_checkpoint()
            elif method == "savecheckpoint":
                self.store.save_checkpoint()
                result = {"status": "saved", "checkpoint": self.store.get_checkpoint()}
            elif method == "shutdown":
                # Save checkpoint before shutting down
                self.store.save_checkpoint()
                result = {"status": "shutting down", "checkpoint": self.store.get_checkpoint()}
            
            # AetherionEXCAL: Advanced methods
            elif method == "getmetrics":
                result = self.store.getmetrics()
            elif method == "getnetworkinfo":
                result = self.store.getnetworkinfo()
            elif method == "getgovernanceproposals":
                result = self.store.getgovernanceproposals()
            elif method == "submitgovernanceproposal":
                if not params:
                    error = "missing proposal parameter"
                else:
                    result = self.store.submitgovernanceproposal(params[0])
            elif method == "votegovernance":
                if len(params) < 2:
                    error = "missing proposal_id or vote parameter"
                else:
                    result, error = self.store.votegovernance(params[0], params[1])
            elif method == "getstakingvalidators":
                result = self.store.getstakingvalidators()
            elif method == "registerstakingvalidator":
                if not params:
                    error = "missing validator parameter"
                else:
                    result = self.store.registerstakingvalidator(params[0])
            elif method == "getsmartcontracts":
                result = self.store.getsmartcontracts()
            elif method == "deploysmartcontract":
                if not params:
                    error = "missing contract parameter"
                else:
                    result = self.store.deploysmartcontract(params[0])
            elif method == "gettreasuryinfo":
                result = self.store.gettreasuryinfo()
            elif method == "getlightningchannels":
                result = self.store.getlightningchannels()
            
            # BTC-EXCAL Atomic Swap endpoints
            elif method in ("atomicswap_create", "createatomicswap"):
                if not params:
                    error = "missing parameters for atomic swap"
                else:
                    if isinstance(params, list) and len(params) > 0 and isinstance(params[0], dict):
                        p = params[0]
                    elif isinstance(params, dict):
                        p = params
                    elif isinstance(params, list):
                        p = {
                            "direction": params[0] if len(params) > 0 else "excal_to_btc",
                            "excal_amount": params[1] if len(params) > 1 else 100_000_000,
                            "btc_amount": params[2] if len(params) > 2 else 10_000_000,
                            "excal_refund_address": params[3] if len(params) > 3 else "",
                            "participant_address": params[4] if len(params) > 4 else "",
                            "btc_refund_address": params[5] if len(params) > 5 else "",
                            "participant_btc_address": params[6] if len(params) > 6 else "",
                        }
                    else:
                        p = {}
                    result = self.store.create_atomic_swap(
                        direction_str=p.get("direction", "excal_to_btc"),
                        excal_amount=p.get("excal_amount", 100_000_000),
                        btc_amount=p.get("btc_amount", 10_000_000),
                        excal_refund_addr=p.get("excal_refund_address", ""),
                        btc_refund_addr=p.get("btc_refund_address", ""),
                        claim_pubkey_hex=p.get("claim_pubkey"),
                        refund_pubkey_hex=p.get("refund_pubkey"),
                        btc_tip=p.get("btc_tip_height", 0),
                    )
            elif method in ("atomicswap_list", "listatomicswaps"):
                result = self.store.list_atomic_swaps()
            elif method in ("atomicswap_get", "getatomicswap"):
                if not params:
                    error = "missing swap_id"
                else:
                    result = self.store.get_atomic_swap(params[0])
                    if result is None:
                        error = f"swap not found: {params[0]}"
            elif method == "atomicswap_lockexcal":
                if not params or len(params) < 2:
                    error = "missing swap_id and funding_txid"
                else:
                    result = self.store.lock_atomic_swap_excal(
                        swap_id=params[0],
                        funding_txid=params[1],
                        funding_vout=params[2] if len(params) > 2 else 0,
                        lock_script_hex=params[3] if len(params) > 3 else "",
                    )
            elif method == "atomicswap_lockbtc":
                if not params or len(params) < 2:
                    error = "missing swap_id and funding_txid"
                else:
                    result = self.store.lock_atomic_swap_btc(
                        swap_id=params[0],
                        funding_txid=params[1],
                        funding_vout=params[2] if len(params) > 2 else 0,
                        lock_script_hex=params[3] if len(params) > 3 else "",
                    )
            elif method == "atomicswap_claim":
                if not params or len(params) < 4:
                    error = "missing swap_id, chain, claim_txid, secret_preimage"
                else:
                    result = self.store.claim_atomic_swap(
                        swap_id=params[0],
                        chain=params[1],
                        claim_txid=params[2],
                        secret_preimage_hex=params[3],
                    )
            elif method == "atomicswap_refund":
                if not params or len(params) < 3:
                    error = "missing swap_id, chain, refund_txid"
                else:
                    result = self.store.refund_atomic_swap(
                        swap_id=params[0],
                        chain=params[1],
                        refund_txid=params[2],
                    )
            elif method == "atomicswap_health":
                result = self.store.get_atomic_swap_health()
            elif method == "health":
                # Health check endpoint for monitoring
                result = {
                    "status": "healthy",
                    "version": "2.0.0",
                    "chain_height": self.store.getblockcount(),
                    "chain_hash": self.store.getbestblockhash(),
                    "uptime_seconds": int(time.time() - self.store.metrics["start_time"]),
                    "timestamp": int(time.time())
                }
            
            # Camelot Game API endpoints
            elif method == "game_get_balance":
                if not HAS_CAMELOT:
                    error = "Camelot game API not available"
                elif not params:
                    error = "missing player_id parameter"
                else:
                    result = camelot_api.rpc_game_get_balance(self.store.game_store, params[0])
            
            elif method == "game_verify_payment":
                if not HAS_CAMELOT:
                    error = "Camelot game API not available"
                elif not params:
                    error = "missing payment_hash parameter"
                else:
                    result = camelot_api.rpc_game_verify_payment(self.store.game_store, params[0])
            
            elif method == "game_register_item":
                if not HAS_CAMELOT:
                    error = "Camelot game API not available"
                elif not params or len(params) < 2:
                    error = "missing item_id and owner_id parameters"
                else:
                    result = camelot_api.rpc_game_register_item(
                        self.store.game_store,
                        params[0],  # item_id
                        params[1],  # owner_id
                        params[2] if len(params) > 2 else None,  # metadata
                    )
            
            elif method == "game_transfer_item":
                if not HAS_CAMELOT:
                    error = "Camelot game API not available"
                elif not params or len(params) < 2:
                    error = "missing item_id and new_owner_id parameters"
                else:
                    result = self.store.game_store.transfer_item(
                        params[0],  # item_id
                        params[1],  # new_owner_id
                        params[2] if len(params) > 2 else None,  # transaction_hash
                    )
            
            elif method == "game_get_item":
                if not HAS_CAMELOT:
                    error = "Camelot game API not available"
                elif not params:
                    error = "missing item_id parameter"
                else:
                    item = self.store.game_store.get_item(params[0])
                    if item:
                        result = item
                    else:
                        error = f"Item {params[0]} not found"
            
            elif method == "game_get_items":
                if not HAS_CAMELOT:
                    error = "Camelot game API not available"
                elif not params:
                    error = "missing player_id parameter"
                else:
                    items = self.store.game_store.get_items_by_owner(params[0])
                    result = {"items": items, "count": len(items)}
            
            elif method == "game_record_achievement":
                if not HAS_CAMELOT:
                    error = "Camelot game API not available"
                elif not params or len(params) < 2:
                    error = "missing player_id and achievement parameters"
                else:
                    result = self.store.game_store.record_achievement(
                        params[0],  # player_id
                        params[1],  # achievement
                        params[2] if len(params) > 2 else None,  # metadata
                    )
            
            elif method == "game_get_achievements":
                if not HAS_CAMELOT:
                    error = "Camelot game API not available"
                elif not params:
                    error = "missing player_id parameter"
                else:
                    achievements = self.store.game_store.get_achievements(params[0])
                    result = {"achievements": achievements, "count": len(achievements)}
            
            elif method == "game_gossip":
                if not HAS_CAMELOT:
                    error = "Camelot game API not available"
                elif not params:
                    error = "missing event parameters"
                else:
                    param = params[0] if isinstance(params[0], dict) else {}
                    result = camelot_api.rpc_game_gossip_event(
                        self.store.game_store,
                        param.get("event_type", 0),
                        param.get("player_id", ""),
                        param.get("amount", 0),
                        param.get("item_id"),
                        param.get("metadata"),
                    )
            
            elif method == "game_stats":
                if not HAS_CAMELOT:
                    error = "Camelot game API not available"
                else:
                    result = self.store.game_store.get_stats()
            
            elif method == "game_get_events":
                if not HAS_CAMELOT:
                    error = "Camelot game API not available"
                else:
                    limit = params[0] if params else 100
                    events = self.store.game_store.get_event_history(limit)
                    result = {"events": events, "count": len(events)}
            
            elif method == "game_register_webhook":
                if not HAS_CAMELOT:
                    error = "Camelot game API not available"
                elif not params or len(params) < 2:
                    error = "missing event_type and url parameters"
                else:
                    result = self.store.game_store.register_webhook(params[0], params[1])
            
            elif method == "game_register_guild":
                if not HAS_CAMELOT:
                    error = "Camelot game API not available"
                elif not params or len(params) < 3:
                    error = "missing guild_id, name, and founder_id parameters"
                else:
                    result = self.store.game_store.register_guild(
                        params[0],  # guild_id
                        params[1],  # name
                        params[2],  # founder_id
                        params[3] if len(params) > 3 else None,  # metadata
                    )
            
            elif method == "game_join_guild":
                if not HAS_CAMELOT:
                    error = "Camelot game API not available"
                elif not params or len(params) < 2:
                    error = "missing guild_id and player_id parameters"
                else:
                    result = self.store.game_store.join_guild(params[0], params[1])
            
            elif method == "game_record_quest":
                if not HAS_CAMELOT:
                    error = "Camelot game API not available"
                elif not params or len(params) < 4:
                    error = "missing quest_id, name, player_id, and status parameters"
                else:
                    result = self.store.game_store.record_quest(
                        params[0],  # quest_id
                        params[1],  # name
                        params[2],  # player_id
                        params[3],  # status
                    )
            else:
                pass
        except Exception as e:
            error = str(e)

        resp = {"result": result, "error": error}
        if req_id is not None:
            resp["id"] = req_id
        resp_body = json.dumps(resp).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(resp_body)))
        self.end_headers()
        self.wfile.write(resp_body)

    def _send_error(self, code, message):
        resp = {"result": None, "error": message, "id": None}
        resp_body = json.dumps(resp).encode()
        self.send_response(500)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(resp_body)))
        self.end_headers()
        self.wfile.write(resp_body)


class ThreadedHTTPServer(http.server.ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, *args, **kwargs):
        self.serving_event = threading.Event()
        super().__init__(*args, **kwargs)

    def service_actions(self):
        self.serving_event.set()


def _load_p2p_settings():
    config_path = os.environ.get("EXCAL_CONFIG_FILE")
    workspace = os.environ.get("EXCAL_WORKSPACE")
    if not config_path and workspace:
        workspace_config = os.path.join(workspace, "config.json")
        if os.path.isfile(workspace_config):
            config_path = workspace_config
    if not config_path:
        config_path = os.path.join(_HERE, "config.json")
    try:
        with open(config_path, "r", encoding="utf-8") as config_file:
            config = json.load(config_file)
        if not isinstance(config, dict):
            raise ValueError("the config root must be an object")
        settings = config.get("p2p", {})
        if not isinstance(settings, dict):
            raise ValueError("the p2p config section must be an object")
    except FileNotFoundError:
        settings = {}
    except (OSError, json.JSONDecodeError, ValueError) as exc:
        logger.warning("Could not load P2P settings from %s: %s", config_path, exc)
        settings = {}

    import p2p_layer

    listen_port = int(os.environ.get(
        "FORK_P2P_PORT", settings.get("listen_port", p2p_layer.P2P_PORT)
    ))
    listen_host = os.environ.get(
        "FORK_P2P_HOST", settings.get("listen_host", "0.0.0.0")
    )
    seed_env = os.environ.get("FORK_P2P_SEEDS")
    seed_values = seed_env.split(",") if seed_env is not None else settings.get("seed_peers", [])
    if isinstance(seed_values, str):
        seed_values = seed_values.split(",")
    seed_peers = p2p_layer.parse_seed_peers(seed_values, listen_port)
    advertise_host = os.environ.get(
        "FORK_P2P_ADVERTISE_HOST", settings.get("advertise_host") or None
    )
    allow_private_env = os.environ.get("FORK_P2P_ALLOW_PRIVATE")
    allow_private = (
        allow_private_env.lower() in {"1", "true", "yes"}
        if allow_private_env is not None
        else settings.get("allow_private_peers")
    )
    return p2p_layer, listen_host, listen_port, seed_peers, advertise_host, allow_private


def _update_prometheus_metrics(metrics, store, p2p, last_height):
    """Refresh node and live P2P gauges; return the current chain height."""
    with store.lock:
        height = store.tip_height
        tip = store.by_height.get(height)
        mempool_bytes = sum(len(tx) for tx in store.mempool.values())
        mempool_size = len(store.mempool)
        total_work = store.metrics["total_difficulty"]

    p2p_mempool = getattr(p2p, "mempool", {})
    mempool_size += len(p2p_mempool)
    mempool_bytes += sum(len(tx) for tx in p2p_mempool.values())

    metrics.chain_height.set(height)
    metrics.chain_total_work.set(total_work)
    metrics.mempool_size.set(mempool_size)
    metrics.mempool_bytes.set(mempool_bytes)

    if tip is not None:
        bits = tip["bits"]
        if isinstance(bits, str):
            bits = int(bits, 16)
        target = bits_to_target(bits)
        if target > 0:
            metrics.chain_difficulty.set(
                0x00000000FFFF0000000000000000000000000000000000000000000000000000
                / target
            )

    network = p2p.get_network_health()
    metrics.peers_connected.set(network["peer_count"])
    metrics.p2p_erepr_peers.set(network["erepr_peers"])
    metrics.p2p_erepr_v2_peers.set(network["erepr_v2_peers"])
    metrics.p2p_known_addresses.set(network["known_peer_addresses"])
    metrics.p2p_gossip_sent.set(network["erepr_gossip_sent"])
    metrics.p2p_gossip_received.set(network["erepr_gossip_received"])
    metrics.p2p_peer_latency.set(network["avg_latency_ms"] / 1000)
    metrics.update_uptime()

    if height > last_height:
        metrics.blocks_seen.inc(height - max(last_height, -1))
    return height


def _peer_discovery_loop(
    bootstrap_client,
    p2p,
    stop_event,
    local_host,
    listen_port,
    allow_private,
    interval=60,
):
    """Keep bootstrap registration fresh and reconnect to discovered peers."""
    bootstrap_client.start_multicast_listener(
        lambda node_id, host, port, services:
        p2p.add_peer(host, port, allow_private=bool(allow_private))
    )
    while not stop_event.is_set():
        try:
            if bootstrap_client.server_url:
                bootstrap_client.register()
                local_peers = bootstrap_client.discover_peers(limit=8)
            else:
                local_peers = []
            central_peers = bootstrap_client.discover_central_peers(limit=8)

            for host, port in local_peers:
                try:
                    peer = (str(host).strip().strip("[]"), int(port))
                except (TypeError, ValueError):
                    continue
                if peer != (local_host, listen_port):
                    p2p.add_peer(
                        peer[0], peer[1], allow_private=bool(allow_private)
                    )
            for host, port in central_peers:
                p2p.add_peer(host, port)
            bootstrap_client.broadcast_multicast()
        except Exception:
            logger.exception("Peer discovery cycle failed")
        if stop_event.wait(interval):
            break


def main():
    _begin_startup()
    if not os.path.exists(CHAIN_FILE):
        _fail_startup()
        print(f"ERROR: chain file not found: {CHAIN_FILE}", file=sys.stderr)
        sys.exit(1)

    rpc_host = os.environ.get("FORK_RPC_HOST", "0.0.0.0")
    ForkRPCHandler.store = None
    ForkRPCHandler.p2p_node = None
    server = ThreadedHTTPServer((rpc_host, RPC_PORT), ForkRPCHandler)
    server_thread = threading.Thread(target=server.serve_forever, daemon=True)
    server_thread.start()

    p2p = None
    try:
        if not server.serving_event.wait(timeout=5):
            raise RuntimeError("RPC startup status listener did not start")
        _set_startup_progress("loading_chain", 0, "Opening chain data")
        store = ChainStore(CHAIN_FILE)
        _set_startup_progress("starting_services", 99,
                              "Starting peer and metrics services")

        p2p_layer, p2p_host, p2p_port, seed_peers, advertise_host, allow_private = _load_p2p_settings()
        p2p_layer.setup_logging()
        p2p = p2p_layer.P2PNode(
            store,
            seed_peers=seed_peers,
            listen_host=p2p_host,
            listen_port=p2p_port,
            advertise_host=advertise_host,
            allow_private=allow_private,
        )

        from sphinx_os.prometheus_metrics import (
            PROMETHEUS_AVAILABLE,
            get_metrics,
            start_http_server,
        )

        if not PROMETHEUS_AVAILABLE:
            raise RuntimeError(
                "prometheus_client is required for the production node; "
                "install it with the Linux deployment installer"
            )
        metrics = get_metrics()
        metrics.node_info.labels(
            version="2.0.0", network="excal-fork", sword=str(gf.SWORD)
        ).info({"status": "running"})
        metrics_host = os.environ.get("EXCAL_PROMETHEUS_HOST", "127.0.0.1")
        metrics_port = int(os.environ.get("EXCAL_PROMETHEUS_PORT", "9438"))
        last_height = store.getblockcount()
    except BaseException:
        _fail_startup()
        if p2p is not None:
            p2p.stop()
        if server.serving_event.is_set():
            server.shutdown()
        server.server_close()
        server_thread.join(timeout=2)
        raise

    bootstrap_client = None
    bootstrap_thread = None
    bootstrap_stop = threading.Event()
    try:
        p2p.start()
        ForkRPCHandler.store = store
        ForkRPCHandler.p2p_node = p2p
        try:
            from sphinx_os.nexus import BootstrapClient
            import socket

            local_host = "127.0.0.1"
            try:
                probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                probe.connect(("8.8.8.8", 80))
                local_host = probe.getsockname()[0]
                probe.close()
            except OSError:
                pass

            bootstrap_client = BootstrapClient(
                server_url=os.environ.get("FORK_BOOTSTRAP_URL"),
                host=advertise_host or local_host,
                port=p2p.listen_port,
            )
            bootstrap_thread = threading.Thread(
                target=_peer_discovery_loop,
                args=(
                    bootstrap_client,
                    p2p,
                    bootstrap_stop,
                    advertise_host or local_host,
                    p2p.listen_port,
                    allow_private,
                ),
                daemon=True,
                name="fork-node-peer-discovery",
            )
            bootstrap_thread.start()
        except (ImportError, OSError, RuntimeError) as exc:
            logger.warning("P2P bootstrap discovery unavailable: %s", exc)

        start_http_server(metrics_port, metrics_host)
        print(
            f"Prometheus metrics listening on {metrics_host}:{metrics_port}/metrics",
            flush=True,
        )
        print(f"Fork node RPC listening on {rpc_host}:{RPC_PORT} (serve-only, --no-mine)", flush=True)
        print(
            f"P2P listening on {p2p_host}:{p2p.listen_port}; "
            f"seeds={seed_peers or 'none (listening only)'}",
            flush=True,
        )
        _update_prometheus_metrics(metrics, store, p2p, last_height)
        def update_metrics():
            nonlocal last_height
            while True:
                try:
                    last_height = _update_prometheus_metrics(
                        metrics, store, p2p, last_height
                    )
                except Exception:
                    logger.exception("Failed to refresh Prometheus node metrics")
                time.sleep(5)

        threading.Thread(
            target=update_metrics, daemon=True, name="prometheus-metrics"
        ).start()
        _finish_startup()
        server_thread.join()
    except KeyboardInterrupt:
        print("\nShutting down...", flush=True)
    except BaseException:
        _fail_startup()
        raise
    finally:
        bootstrap_stop.set()
        if bootstrap_thread:
            bootstrap_thread.join(timeout=3)
        if bootstrap_client:
            bootstrap_client.unregister()
        p2p.stop()
        server.shutdown()
        server.server_close()
        server_thread.join(timeout=2)


if __name__ == "__main__":
    main()
