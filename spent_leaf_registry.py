"""spent_leaf_registry.py — Persistent spent-leaf registry for Q-Day wallet safety.

Prevents Trifold leaf reuse by recording (root, index) pairs before any
signature is produced. The registry is independent of wallet files, so
restoring a wallet backup never resets it.

File format: JSON lines (one record per line) for crash safety.
Each record: {"root": "<hex>", "index": <int>, "txid": "<hex>|null",
              "height": <int>|null}
"""
import json
import os
import sys
import tempfile
from file_locks import exclusive_file_lock, fsync_directory

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))


def extract_pairs(raw_tx: bytes):
    """Return one-time Trifold (root, index) pairs revealed by a tx."""
    from txpq import decode_witness
    from txscript import parse_tx

    try:
        tx = parse_tx(raw_tx)
    except Exception:
        return []

    pairs = []
    for vin in tx["vin"]:
        script = vin["script"]
        if len(script) < 100:
            continue
        try:
            root, sig = decode_witness(script)
        except Exception:
            try:
                from txscript import parse_qhtlc_witness
                _mode, root, sig, _secret, _descriptor = \
                    parse_qhtlc_witness(script)
            except Exception:
                continue
        pairs.append((root, int(sig["index"])))
    return pairs


def extract_pairs_from_txs(txs):
    return [pair for raw_tx in txs for pair in extract_pairs(raw_tx)]


def pair_key(root: bytes, index: int) -> tuple[str, int]:
    """Return a hashable key for a Trifold (root, index) pair.

    Used by chainstate.py to deduplicate spent-leaf pairs across blocks.
    """
    return (root.hex(), index)


def _registry_path() -> str:
    """Return the path to the spent-leaf registry file."""
    workspace = os.environ.get(
        "EXCAL_WORKSPACE",
        os.path.join(os.path.expanduser("~"), "workspace")
    )
    return os.path.join(workspace, "spent_leaves.jsonl")


class SpentLeafRegistry:
    """Thread-safe spent-leaf registry backed by a JSONL file."""

    def __init__(self, path: str):
        self.path = os.path.normcase(os.path.abspath(path))
        self._cache: dict[tuple[str, int], dict] = {}
        self._load()

    def _load(self):
        """Load existing records from disk into the in-memory cache."""
        with exclusive_file_lock(self.path + ".lock"):
            self._refresh_locked()

    def _refresh_locked(self):
        """Reload under the process lock; malformed history fails closed."""
        cache = {}
        if os.path.exists(self.path):
            with open(self.path, "r", encoding="utf-8") as f:
                for line_number, line in enumerate(f, 1):
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        record = json.loads(line)
                        root = record["root"]
                        index = record["index"]
                        if (not isinstance(root, str) or len(root) != 64
                                or not isinstance(index, int)
                                or isinstance(index, bool) or index < 0):
                            raise ValueError("invalid root or index")
                        decoded_root = bytes.fromhex(root)
                        if len(decoded_root) != 32:
                            raise ValueError("root must decode to 32 bytes")
                        root = decoded_root.hex()
                    except (json.JSONDecodeError, KeyError, TypeError,
                            ValueError) as exc:
                        raise ValueError(
                            f"corrupt spent-leaf registry at line "
                            f"{line_number}: {exc}") from exc
                    record["root"] = root
                    cache.setdefault((root, index), record)
        self._cache = cache

    def is_spent(self, root: bytes, index: int) -> bool:
        """Check whether (root, index) is already recorded as spent."""
        self._validate_pair(root, index)
        with exclusive_file_lock(self.path + ".lock"):
            self._refresh_locked()
            return (root.hex(), index) in self._cache

    def first_spend(self, root: bytes, index: int) -> dict | None:
        """Return the first spend record for (root, index), or None."""
        self._validate_pair(root, index)
        with exclusive_file_lock(self.path + ".lock"):
            self._refresh_locked()
            return self._cache.get((root.hex(), index))

    def as_set(self):
        """Snapshot all reserved pairs in validate_tx's byte-tuple format."""
        with exclusive_file_lock(self.path + ".lock"):
            self._refresh_locked()
            return {(bytes.fromhex(root), index)
                    for root, index in self._cache}

    def replace_with(self, refs):
        """Replace registry contents with the authoritative active-chain view."""
        if not isinstance(refs, dict):
            raise ValueError("spent-leaf references must be a mapping")

        cache = {}
        for key, reference in refs.items():
            if not isinstance(key, tuple) or len(key) != 2:
                raise ValueError("spent-leaf reference key must be (root, index)")
            root, index = key
            try:
                root_bytes = bytes.fromhex(root) if isinstance(root, str) else b""
            except ValueError as exc:
                raise ValueError("spent-leaf root must be 32-byte hex") from exc
            self._validate_pair(root_bytes, index)
            if not isinstance(reference, dict):
                raise ValueError("spent-leaf reference metadata must be an object")

            txid = reference.get("txid")
            height = reference.get("height")
            if txid is not None:
                try:
                    txid_bytes = bytes.fromhex(txid) if isinstance(txid, str) else b""
                except ValueError as exc:
                    raise ValueError("spent-leaf txid must be 32-byte hex") from exc
                if len(txid_bytes) != 32:
                    raise ValueError("spent-leaf txid must be 32-byte hex")
            if height is not None and (
                    not isinstance(height, int) or isinstance(height, bool)
                    or height < 0):
                raise ValueError("spent-leaf height must be a non-negative integer")

            root_hex = root_bytes.hex()
            cache[(root_hex, index)] = {
                "root": root_hex, "index": index,
                "txid": txid, "height": height,
            }

        with exclusive_file_lock(self.path + ".lock"):
            directory = os.path.dirname(self.path)
            fd, temp_path = tempfile.mkstemp(
                prefix=".spent-leaf-", suffix=".tmp", dir=directory)
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as f:
                    for key in sorted(cache):
                        f.write(json.dumps(cache[key], sort_keys=True) + "\n")
                    f.flush()
                    os.fsync(f.fileno())
                os.replace(temp_path, self.path)
                fsync_directory(directory)
                self._cache = cache
            finally:
                if os.path.exists(temp_path):
                    os.unlink(temp_path)

    @staticmethod
    def _validate_pair(root, index):
        if not isinstance(root, bytes) or len(root) != 32:
            raise ValueError("Trifold root must be 32 bytes")
        if not isinstance(index, int) or isinstance(index, bool) or index < 0:
            raise ValueError("Trifold leaf index must be a non-negative integer")

    def reserve(self, root: bytes, index: int, txid: str | None = None,
                height: int | None = None) -> bool:
        """Atomically reserve a leaf across threads and wallet processes.

        Returns False when another operation already reserved this pair.
        A corrupt registry or an I/O failure raises, so callers never sign
        when they cannot establish that the leaf is fresh.
        """
        self._validate_pair(root, index)
        key = (root.hex(), index)
        with exclusive_file_lock(self.path + ".lock"):
            self._refresh_locked()
            if key in self._cache:
                return False
            record = {"root": key[0], "index": index,
                      "txid": txid, "height": height}
            directory = os.path.dirname(os.path.abspath(self.path))
            os.makedirs(directory, exist_ok=True)
            with open(self.path, "a", encoding="utf-8") as f:
                f.write(json.dumps(record) + "\n")
                f.flush()
                os.fsync(f.fileno())
            fsync_directory(directory)
            self._cache[key] = record
            return True

    def record(self, root: bytes, index: int, txid: str | None = None,
               height: int | None = None):
        """Idempotently record a pair; use reserve() when signing."""
        self.reserve(root, index, txid=txid, height=height)


def load_registry(path: str | None = None) -> SpentLeafRegistry:
    """Load or create the spent-leaf registry.

    Args:
        path: Optional custom path for tests. Defaults to the
              workspace-based registry file.

    Returns:
        A SpentLeafRegistry instance with the in-memory cache loaded.
    """
    if path is None:
        path = _registry_path()
    return SpentLeafRegistry(path)


# Quick self-test when run directly.
if __name__ == "__main__":
    import tempfile

    with tempfile.NamedTemporaryFile(mode="w", suffix=".jsonl",
                                     delete=False) as tmp:
        tmp_path = tmp.name

    try:
        reg = SpentLeafRegistry(tmp_path)
        root = b"\x00" * 32
        assert not reg.is_spent(root, 0)
        reg.record(root, 0, txid="abc", height=100)
        assert reg.is_spent(root, 1) is False  # Different index.
        assert reg.is_spent(root, 0)
        first = reg.first_spend(root, 0)
        assert first["txid"] == "abc"
        assert first["height"] == 100
        # Idempotent record.
        reg.record(root, 0, txid="def", height=200)
        assert reg.first_spend(root, 0)["txid"] == "abc"  # First wins.
        print("spent_leaf_registry self-test: PASSED")
    finally:
        os.unlink(tmp_path)
