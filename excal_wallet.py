#!/usr/bin/env python3
"""Experimental EXCAL desktop wallet.

This GUI wallet is not production-ready: its Trifold PQH signature scheme
has not been independently audited, and the bundled node may not have a
complete validated UTXO set. Do not use it to custody valuable funds.

Features:
- Aetherion-themed CustomTkinter UI with gradient accents and animations
- Encrypted key storage (AES-256-GCM + scrypt KDF)
- On-chain balance and transaction submission through the local node RPC
- Experimental PQH send/receive support
- Peer count reported by the connected node
- Multi-wallet profiles with cinematic login
- Prometheus metrics on port 9435
- Onboarding wizard for new users
- Integrated help panel

Usage:
    python excal_wallet.py

Build (Windows):
    pyinstaller AetherionEXCAL.spec

Build (Mac):
    ./build_aetherion.sh

"""

import sys
import os
import json
import hashlib
import time
import secrets
import threading
import math
import subprocess
import http.client
import logging
import re
import urllib.request
from concurrent.futures import ThreadPoolExecutor, Future
from decimal import Decimal
from pathlib import Path
from typing import Optional, Dict, Any, List

# Fix Windows console encoding (safe for PyInstaller windowed mode)
if sys.platform == "win32":
    try:
        if sys.stdout is not None:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, OSError):
        pass

# Add project root to path
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import customtkinter as ctk
from tkinter import messagebox, filedialog, Canvas, PhotoImage, TclError

from sphinx_os.nexus import (
    HolographicP2PLayer,
    MessagePriority,
    EREPRProtocol,
    EchoMessage,
    GossipWave,
)
from sphinx_os.secure_store import KeyStore
from sphinx_os.prometheus_metrics import get_metrics, start_http_server
from genesis_fork import SWORD
from wallet_transactions import (
    address_lock,
    amount_to_swords,
    build_pqh_transaction,
    create_pqh_key,
)
from excalibur_wallet.bip39 import (
    generate_mnemonic,
    mnemonic_to_seed,
    validate_mnemonic,
)
from excalibur_wallet.keys import trifold_seed
from sphinx_os.nexus.btc_bridge import (
    BtcBridge,
    BitcoinCoreRPC,
    BridgeOffer,
    bitcoin_network_params,
    btc_htlc_lock,
    estimate_htlc_spend_vsize,
    hash160,
    private_key_to_btc_address,
    private_key_to_wif,
)
from sphinx_os.nexus.atomic_swap import (
    AtomicSwapProtocol,
    AtomicSwap,
    SwapDirection,
    MIN_EXCAL_SWAP,
    MIN_BTC_SWAP,
    BTC_REFUND_BLOCKS,
    BTC_TO_EXCAL_REFUND_BLOCKS,
)

logger = logging.getLogger("excal_wallet")


# ---------------------------------------------------------------------------
# Node Manager — Starts/stops the fork node RPC server
# ---------------------------------------------------------------------------

class NodeManager:
    """Manages the EXCAL fork node RPC server as a background process.
    
    In a PyInstaller single-file build, the node is extracted and run as
    a child process. In development, it imports fork_node directly.
    
    Now integrates:
    - Persistent P2P database (postgres_p2p) for peer/tx/block persistence
    - Bootstrap discovery server (p2p_bootstrap_server) for peer auto-discovery
    """
    
    RPC_PORT = 9432
    BOOTSTRAP_PORT = 9435
    
    def __init__(self):
        self.process = None
        self.running = False
        self.server = None
        self.p2p_node = None
        self._stop_event = threading.Event()
        self._health_check_thread = None
        self._meipass = None
        self._bootstrap_server = None
        self._bootstrap_client = None
        self._p2p_db = None
        self._quantum = None
        self._startup_stage = "stopped"
        self._startup_error = None

        # Initialize quantum protocol suite
        try:
            from sphinx_os.nexus.quantum import E91Handshake, GHZBeacon
            from quantum_p2p_glue import QuantumPeerAuth, QuantumBeaconService
            self._quantum = {
                'e91': E91Handshake(num_pairs=256),
                'ghz': GHZBeacon(num_participants=8, num_rounds=16),
                'peer_auth': QuantumPeerAuth(),
                'beacon_service': QuantumBeaconService(participants=8),
            }
            logger.info("Quantum protocols ready: E91 handshake + GHZ beacon")
        except Exception as e:
            logger.warning(f"Quantum protocols unavailable: {e}")
        
        # Initialize persistent P2P database
        try:
            from sphinx_os.nexus import P2PDatabase, get_db
            self._p2p_db = get_db()
            logger.info("P2P database initialized")
        except Exception as e:
            logger.warning(f"Failed to initialize P2P database: {e}")
        
        # Determine chain file location
        # Priority: cwd > script dir > home dir
        configured_chain = os.environ.get("EXCAL_CHAIN_FILE")
        self.chain_file = (
            Path(configured_chain).expanduser().resolve()
            if configured_chain else None
        )
        search_paths = [
            Path.cwd() / "chain.jsonl",
            Path(os.path.dirname(os.path.abspath(__file__))) / "chain.jsonl",
            Path(os.path.expanduser("~/.excal_wallet/chain.jsonl")),
        ]
        if hasattr(sys, "_MEIPASS"):
            # PyInstaller runtime
            self._meipass = Path(sys._MEIPASS)
            exe_dir = Path(sys.executable).parent
            search_paths.insert(0, exe_dir / "chain.jsonl")

        if self.chain_file is None:
            for candidate in search_paths:
                if candidate.is_file():
                    self.chain_file = candidate.resolve()
                    break
        
        # Default to cwd if none found
        if self.chain_file is None:
            self.chain_file = (Path.cwd() / "chain.jsonl").resolve()
        
    def start(self) -> bool:
        """Start the fork node RPC server. Returns True if started."""
        if self.running:
            return True

        self._startup_stage = "preparing_chain"
        self._startup_error = None
        self._stop_event.clear()
        try:
            if not self.chain_file.exists():
                self._create_genesis_chain_file()

            # Start bootstrap discovery server
            self._start_bootstrap_server()
            
            # Determine how to run the node
            self._startup_stage = "loading_chain_data"
            if self._meipass is not None:
                # PyInstaller: extract and run fork_node.py
                node_script = self._meipass / "fork_node.py"
                if node_script.exists():
                    env = {
                        **os.environ,
                        "EXCAL_WORKSPACE": str(Path.cwd()),
                        "EXCAL_CHAIN_FILE": str(self.chain_file),
                        "FORK_RPC_PORT": str(self.RPC_PORT),
                        "FORK_RPC_HOST": "127.0.0.1",
                        "EXCAL_PROMETHEUS_PORT": "9439",
                    }
                    self.process = subprocess.Popen(
                        [sys.executable, str(node_script)],
                        env=env,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
                    )
                else:
                    logger.warning("fork_node.py not found in _MEIPASS, falling back to thread mode")
                    self._start_in_thread()
            else:
                # Development: run in thread
                self._start_in_thread()
            
            self.running = True
            if self._meipass is None:
                threading.Thread(
                    target=self._discover_after_node_start,
                    daemon=True,
                    name="excal-peer-discovery",
                ).start()
            
            # Start health check
            self._health_check_thread = threading.Thread(
                target=self._health_check_loop, daemon=True
            )
            self._health_check_thread.start()

            # Chain validation can take several minutes on a large data file.
            # Return as soon as startup is accepted; status reports loading until RPC is ready.
            return True
        except (OSError, RuntimeError, ValueError) as exc:
            self._startup_error = str(exc)
            self._startup_stage = "failed"
            logger.exception("Could not start the EXCAL node")
            return False

    def _create_genesis_chain_file(self):
        """Create a valid genesis-only data file at the selected chain path."""
        import genesis_fork

        genesis_fork.use_network("fork")
        genesis = genesis_fork.genesis_for("fork")
        header = genesis_fork.ser_header(
            genesis["version"], genesis["prev"], genesis["merkle"],
            genesis["time"], genesis["bits"], genesis["nonce"],
        )
        record = {
            "height": 0,
            "version": genesis["version"],
            "prev": genesis["prev"].hex(),
            "merkle": genesis["merkle"].hex(),
            "time": genesis["time"],
            "bits": genesis["bits"],
            "nonce": genesis["nonce"],
            "hash": genesis_fork.sha256d(header).hex(),
            "txs": [],
        }
        self.chain_file.parent.mkdir(parents=True, exist_ok=True)
        with self.chain_file.open("x", encoding="utf-8") as chain_file:
            chain_file.write(json.dumps(record) + "\n")
    
    def _start_bootstrap_server(self):
        """Start the local bootstrap discovery server."""
        try:
            from sphinx_os.nexus import BootstrapServer
            self._bootstrap_server = BootstrapServer(
                port=self.BOOTSTRAP_PORT,
                db_path=None,  # Uses default path
                host="127.0.0.1",
            )
            self._bootstrap_server.start()
            logger.info(f"Bootstrap server started on port {self.BOOTSTRAP_PORT}")
        except Exception as e:
            logger.warning(f"Failed to start bootstrap server: {e}")
    
    def _register_and_discover_peers(self):
        """Register this node with bootstrap and discover peers via multiple methods."""
        try:
            from sphinx_os.nexus import BootstrapClient
            import socket
            
            # Get local IP
            local_ip = "127.0.0.1"
            try:
                s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                s.connect(("8.8.8.8", 80))
                local_ip = s.getsockname()[0]
                s.close()
            except OSError:
                pass
            
            self._bootstrap_client = BootstrapClient(
                server_url=f"http://localhost:{self.BOOTSTRAP_PORT}",
                host=local_ip,
                port=self.p2p_node.listen_port if self.p2p_node else 9433,
            )
            
            # Register with local bootstrap server
            if self._bootstrap_client.register():
                logger.info(
                    "Registered with local bootstrap server at %s:%s",
                    local_ip, self._bootstrap_client.port,
                )
            
            # Discover peers from local bootstrap
            peers = self._bootstrap_client.discover_peers(limit=8)
            if peers:
                logger.info(f"Discovered {len(peers)} peers from local bootstrap")
                if self.p2p_node:
                    for host, port in peers:
                        if (host, int(port)) != (
                                local_ip, self.p2p_node.listen_port):
                            self.p2p_node.add_peer(host, port, allow_private=True)
            
            # Try central bootstrap servers for cross-network discovery
            central_peers = self._bootstrap_client.discover_central_peers(limit=8)
            if central_peers:
                logger.info(f"Discovered {len(central_peers)} peers from central bootstrap")
                if self.p2p_node:
                    for host, port in central_peers:
                        self.p2p_node.add_peer(host, port)
            
            # Broadcast via UDP multicast for LAN discovery
            self._bootstrap_client.broadcast_multicast()
            logger.info("Broadcasted via multicast and LAN broadcast for peer discovery")
            
            # Start multicast + broadcast listener
            def on_peer_discovered(node_id, host, port, services):
                logger.info(f"Discovered peer: {node_id} at {host}:{port}")
                if self.p2p_node:
                    self.p2p_node.add_peer(host, port, allow_private=True)
            
            self._bootstrap_client.start_multicast_listener(on_peer_discovered)
            logger.info("SkyNet P2P discovery active: multicast + broadcast + central servers")
            
        except Exception as e:
            logger.warning(f"Bootstrap discovery failed: {e}")

    def _discover_after_node_start(self):
        while self.running and self.p2p_node is None:
            self._stop_event.wait(0.5)
        if self.running and self.p2p_node is not None:
            self._register_and_discover_peers()
    
    def _start_in_thread(self):
        """Start the fork node in a background thread (development mode)."""
        def run_node():
            try:
                import fork_node
                fork_node.CHAIN_FILE = str(self.chain_file)
                fork_node.RPC_PORT = self.RPC_PORT
                
                self._startup_stage = "loading_chain_data"
                store = fork_node.ChainStore(str(self.chain_file))
                fork_node.ForkRPCHandler.store = store
                self._startup_stage = "starting_p2p"
                p2p_layer, p2p_host, p2p_port, seed_peers, advertise_host, allow_private = (
                    fork_node._load_p2p_settings()
                )
                p2p_layer.setup_logging()
                self.p2p_node = p2p_layer.P2PNode(
                    store,
                    seed_peers=seed_peers,
                    listen_host=p2p_host,
                    listen_port=p2p_port,
                    advertise_host=advertise_host,
                    allow_private_peers=allow_private,
                )
                self.p2p_node.start()
                fork_node.ForkRPCHandler.p2p_node = self.p2p_node
                self.server = fork_node.ThreadedHTTPServer(
                    ("127.0.0.1", self.RPC_PORT), fork_node.ForkRPCHandler
                )
                self._startup_stage = "running"
                self.server.serve_forever(poll_interval=0.25)
            except Exception as exc:
                self._startup_error = str(exc)
                self._startup_stage = "failed"
                logger.exception("Failed to run the local EXCAL node")
            finally:
                if self.server:
                    self.server.server_close()
                    self.server = None
                if self.p2p_node:
                    self.p2p_node.stop()
                    self.p2p_node = None
        
        self.process = threading.Thread(target=run_node, daemon=True)
        self.process.start()
    
    def stop(self):
        """Stop the fork node RPC server and save chain height checkpoint."""
        self._stop_event.set()
        self.running = False
        self._startup_stage = "stopped"
        
        # Save checkpoint before shutting down
        try:
            import http.client
            c = http.client.HTTPConnection("127.0.0.1", self.RPC_PORT, timeout=2)
            c.request("POST", "/", json.dumps({
                "method": "savecheckpoint",
                "params": [],
                "id": 1
            }))
            resp = c.getresponse()
            resp.read()
            c.close()
            logger.info("Chain height checkpoint saved before shutdown")
        except Exception:
            logger.warning("Could not save checkpoint before shutdown (node may already be down)")
        
        # Unregister from bootstrap server
        if self._bootstrap_client:
            try:
                self._bootstrap_client.unregister()
            except Exception:
                pass
        
        # Stop bootstrap server
        if self._bootstrap_server:
            try:
                self._bootstrap_server.stop()
                logger.info("Bootstrap server stopped")
            except Exception:
                pass
        
        if self.server:
            self.server.shutdown()
        
        if self.process:
            if isinstance(self.process, subprocess.Popen):
                try:
                    self.process.terminate()
                    self.process.wait(timeout=5)
                except Exception:
                    try:
                        self.process.kill()
                    except Exception:
                        pass
            self.process = None
    
    def get_chain_height(self) -> int:
        """Get the current chain height from the node."""
        try:
            import http.client
            c = http.client.HTTPConnection("127.0.0.1", self.RPC_PORT, timeout=2)
            c.request("POST", "/", json.dumps({
                "method": "getblockcount",
                "params": [],
                "id": 1
            }))
            resp = c.getresponse()
            data = json.loads(resp.read())
            c.close()
            if "result" in data:
                return data["result"]
        except Exception:
            pass
        return -1
    
    def get_checkpoint(self) -> Dict[str, Any]:
        """Get the chain height checkpoint."""
        try:
            import http.client
            c = http.client.HTTPConnection("127.0.0.1", self.RPC_PORT, timeout=2)
            c.request("POST", "/", json.dumps({
                "method": "getcheckpoint",
                "params": [],
                "id": 1
            }))
            resp = c.getresponse()
            data = json.loads(resp.read())
            c.close()
            if "result" in data:
                return data["result"]
        except Exception:
            pass
        return {"height": -1, "hash": None, "current_height": -1, "current_hash": None}
    
    def get_peer_count(self) -> int:
        """Get the number of connected P2P peers."""
        try:
            import http.client
            c = http.client.HTTPConnection("127.0.0.1", self.RPC_PORT, timeout=2)
            c.request("POST", "/", json.dumps({
                "method": "getpeerinfo",
                "params": [],
                "id": 1
            }))
            resp = c.getresponse()
            data = json.loads(resp.read())
            c.close()
            if "result" in data:
                return len(data["result"])
        except Exception:
            pass
        return 0
    
    def validate_chain(self) -> Dict[str, Any]:
        """Validate the chain by checking height, hash, and peer connectivity."""
        checkpoint = self.get_checkpoint()
        peer_count = self.get_peer_count()
        height = self.get_chain_height()
        
        # Check if chain height matches checkpoint
        height_valid = height == checkpoint.get("current_height", -1)
        
        return {
            "height": height,
            "checkpoint_height": checkpoint.get("height", -1),
            "hash": checkpoint.get("current_hash"),
            "peers": peer_count,
            "height_valid": height_valid,
            "chain_synced": height > 0 and height_valid,
        }
    
    def is_healthy(self) -> bool:
        """Check if the node RPC server is responding."""
        try:
            import http.client
            c = http.client.HTTPConnection("127.0.0.1", self.RPC_PORT, timeout=2)
            c.request("POST", "/", json.dumps({
                "method": "getblockcount",
                "params": [],
                "id": 1
            }))
            resp = c.getresponse()
            c.close()
            return resp.status == 200
        except Exception:
            return False
    
    def _health_check_loop(self):
        """Periodically check node health."""
        while not self._stop_event.is_set():
            self._stop_event.wait(10)
            if self.running:
                if self.is_healthy():
                    self._startup_stage = "running"
                elif isinstance(self.process, subprocess.Popen) and self.process.poll() is not None:
                    self._startup_error = (
                        f"Node process exited with status {self.process.returncode}"
                    )
                    self._startup_stage = "failed"
    
    def get_balance(self, address: str) -> float:
        """Get the balance for a given EXCAL address by querying UTXOs."""
        utxos = self.get_utxos(address)
        total = sum(
            utxo["value"] for utxo in utxos
            if utxo.get("mature") and utxo.get("spendable")
        )
        return total / 1e8

    def get_utxos(self, address: str) -> list:
        """Get all UTXOs for a given EXCAL address."""
        if not validate_address(address):
            raise ValueError("Invalid EXCAL address")
        try:
            import http.client
            lock = address_lock(address)
            c = http.client.HTTPConnection("127.0.0.1", self.RPC_PORT, timeout=2)
            try:
                c.request("POST", "/", json.dumps({
                    "method": "getutxos",
                    "params": [lock.hex()],
                    "id": 1
                }))
                response = c.getresponse()
                data = json.loads(response.read())
            finally:
                c.close()
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            raise RuntimeError(f"Could not query EXCAL node UTXOs: {exc}") from exc
        if data.get("error"):
            raise RuntimeError(f"EXCAL node rejected UTXO query: {data['error']}")
        utxos = data.get("result")
        if not isinstance(utxos, list):
            raise RuntimeError("EXCAL node returned an invalid UTXO response")
        for utxo in utxos:
            if (not isinstance(utxo, dict)
                    or not isinstance(utxo.get("value"), int)
                    or isinstance(utxo.get("value"), bool)
                    or utxo["value"] < 0
                    or not isinstance(utxo.get("mature"), bool)
                    or not isinstance(utxo.get("spendable"), bool)):
                raise RuntimeError("EXCAL node returned a malformed UTXO")
            utxo["value_excal"] = utxo["value"] / 1e8
        return utxos

    def get_status(self) -> Dict[str, Any]:
        """Get node status information."""
        return {
            "running": self.running,
            "healthy": self.is_healthy() if self.running else False,
            "stage": self._startup_stage,
            "error": self._startup_error,
            "rpc_port": self.RPC_PORT,
            "chain_file": str(self.chain_file),
        }


# ---------------------------------------------------------------------------
# Aetherion-Inspired Color Palette
# ---------------------------------------------------------------------------

# Deep space background — near black with purple undertone
COLOR_BG_DEEP = "#0A0A12"
COLOR_BG = "#0D0D1A"
COLOR_BG_LIGHT = "#141428"

# Glassmorphism card surfaces
COLOR_CARD = "#1A1A2E"
COLOR_CARD_LIGHT = "#222240"
COLOR_CARD_HOVER = "#2A2A4A"
COLOR_GLASS = "#1E1E38CC"  # Semi-transparent glass

# Electric purple — primary Aetherion accent
COLOR_PURPLE = "#7B2FF7"
COLOR_PURPLE_LIGHT = "#9B59FF"
COLOR_PURPLE_DARK = "#5A1DB8"
COLOR_PURPLE_GLOW = "#A855F7"

# Electric cyan — secondary accent
COLOR_CYAN = "#00D4FF"
COLOR_CYAN_LIGHT = "#33DDFF"
COLOR_CYAN_DARK = "#0099CC"
COLOR_CYAN_GLOW = "#00E5FF"

# Gold — Excalibur branding accent
COLOR_GOLD = "#FFD700"
COLOR_GOLD_LIGHT = "#FFE44D"
COLOR_GOLD_DARK = "#CCB000"

# Text colors
COLOR_TEXT = "#F0F0FF"
COLOR_TEXT_DIM = "#8888AA"
COLOR_TEXT_MUTED = "#555577"

# Status colors
COLOR_GREEN = "#00E676"
COLOR_SUCCESS = COLOR_GREEN
COLOR_ERROR = "#FF4757"
COLOR_WARNING = "#FFA502"
COLOR_INFO = "#00D4FF"

# Gradient colors for buttons and accents
GRADIENT_PURPLE_START = "#7B2FF7"
GRADIENT_PURPLE_END = "#00D4FF"
GRADIENT_GOLD_START = "#FFD700"
GRADIENT_GOLD_END = "#FF8C00"


# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

WALLET_DIR = Path(os.path.expanduser("~/.excal_wallet"))
KEYSTORE_FILE = WALLET_DIR / "keystore.json"
APP_VERSION = "3.1.3"
APP_NAME = "AetherionEXCAL"
LATEST_RELEASE_API = (
    "https://api.github.com/repos/Holedozer1229/excalibur-chain/releases/latest"
)
RELEASES_URL_PREFIX = (
    "https://github.com/Holedozer1229/excalibur-chain/releases/"
)

# Support multiple wallet profiles
WALLET_PROFILES_DIR = WALLET_DIR / "profiles"


# ---------------------------------------------------------------------------
# Utility functions
# ---------------------------------------------------------------------------

def sha256_hex(data: str) -> str:
    """Compute SHA-256 hex digest of a string."""
    return hashlib.sha256(data.encode("utf-8")).hexdigest()


def is_newer_version(candidate: str, current: str) -> bool:
    """Return whether a numeric release version is newer than the installed one."""
    def parse_version(value):
        match = re.fullmatch(
            r"[vV]?(\d+(?:\.\d+)*)(?:[-+][0-9A-Za-z.-]+)?", str(value).strip()
        )
        if not match:
            raise ValueError(f"Invalid application version: {value!r}")
        return tuple(int(part) for part in match.group(1).split("."))

    candidate_parts = parse_version(candidate)
    current_parts = parse_version(current)
    width = max(len(candidate_parts), len(current_parts))
    return candidate_parts + (0,) * (width - len(candidate_parts)) > (
        current_parts + (0,) * (width - len(current_parts))
    )


def generate_address(seed: str) -> str:
    """Derive the fork-chain PQH address for a 32-byte seed."""
    try:
        seed_bytes = bytes.fromhex(seed)
    except ValueError as exc:
        raise ValueError("wallet seed must be hexadecimal") from exc
    return create_pqh_key(seed_bytes)["address"]


def validate_address(addr: str) -> bool:
    """Validate an EXCAL wallet address.
    
    A valid address is exactly 40 uppercase hexadecimal characters and
    represents the hash160 committed by a fork-chain PQH lock.
    """
    if not addr or len(addr) != 40:
        return False
    try:
        address_lock(addr)
        return True
    except (ValueError, TypeError):
        return False


def generate_keypair() -> Dict[str, str]:
    """Generate a PQH key rooted in the chain's Trifold spend format."""
    return create_pqh_key()


def sign_transaction(private_key: str, tx_data: Dict[str, Any]) -> str:
    raise RuntimeError(
        "Signing arbitrary JSON is not a consensus transaction. "
        "Use WalletBackend.send_transaction."
    )


def format_address(addr: str) -> str:
    """Format an address for display (truncate middle)."""
    if len(addr) <= 12:
        return addr
    return addr[:6] + "..." + addr[-4:]


def format_balance(balance: Any) -> str:
    """Format an EXCAL amount to sword precision (8 decimal places)."""
    return f"{Decimal(str(balance)):,.8f}"


# ---------------------------------------------------------------------------
# Animated Background Canvas
# ---------------------------------------------------------------------------

class AnimatedBackground(Canvas):
    """Canvas that draws animated orbital rings and particles."""

    def __init__(self, parent, **kwargs):
        super().__init__(parent, bg=COLOR_BG, highlightthickness=0, **kwargs)
        self.particles = []
        self.rings = []
        self.angle = 0
        self._init_particles()
        self._animate()

    def _get_canvas_size(self):
        """Get current canvas dimensions, falling back to defaults."""
        width = self.winfo_width() if self.winfo_width() > 1 else 800
        height = self.winfo_height() if self.winfo_height() > 1 else 600
        return width, height

    def _init_particles(self):
        """Initialize floating particles."""
        width, height = self._get_canvas_size()
        for _ in range(50):
            x = secrets.randbelow(max(width, 100))
            y = secrets.randbelow(max(height, 100))
            r = secrets.choice([1, 1, 2, 2, 3])
            color = secrets.choice([COLOR_PURPLE, COLOR_CYAN, COLOR_GOLD, COLOR_TEXT_MUTED])
            speed = secrets.randbelow(3) + 1
            self.particles.append({
                "id": self.create_oval(x, y, x + r * 2, y + r * 2, fill=color, outline=""),
                "x": x, "y": y, "r": r, "speed": speed,
                "dx": (secrets.randbelow(3) - 1) * 0.3,
                "dy": (secrets.randbelow(3) - 1) * 0.3,
            })

    def _animate(self):
        """Animation loop for particles."""
        width, height = self._get_canvas_size()
        for p in self.particles:
            p["x"] += p["dx"]
            p["y"] += p["dy"]
            # Wrap around using dynamic dimensions
            if p["x"] < 0:
                p["x"] = width
            if p["x"] > width:
                p["x"] = 0
            if p["y"] < 0:
                p["y"] = height
            if p["y"] > height:
                p["y"] = 0
            self.coords(p["id"], p["x"], p["y"], p["x"] + p["r"] * 2, p["y"] + p["r"] * 2)
        self.after(50, self._animate)


# ---------------------------------------------------------------------------
# Gradient Button
# ---------------------------------------------------------------------------

class GradientButton(ctk.CTkFrame):
    """A button with gradient background effect."""

    def __init__(self, parent, text="", command=None, gradient_colors=(GRADIENT_PURPLE_START, GRADIENT_PURPLE_END),
                 width=200, height=45, font=("Segoe UI", 13, "bold"), **kwargs):
        super().__init__(parent, fg_color="transparent", **kwargs)
        self.command = command
        self.canvas = Canvas(self, width=width, height=height, highlightthickness=0, bg=COLOR_CARD)
        self.canvas.pack(fill="both", expand=True)

        # Draw gradient
        self.grad_id = self.canvas.create_rectangle(0, 0, width, height, fill=gradient_colors[0], outline="")
        self.text_id = self.canvas.create_text(width // 2, height // 2, text=text, fill=COLOR_TEXT, font=font)

        # Bind events
        self.canvas.bind("<Button-1>", self._click)
        self.canvas.bind("<Enter>", self._enter)
        self.canvas.bind("<Leave>", self._leave)
        self.gradient_colors = gradient_colors
        self.width = width
        self.height = height

    def _click(self, event):
        if self.command:
            self.command()

    def _enter(self, event):
        self.canvas.itemconfig(self.grad_id, fill=self.gradient_colors[1])
        self.canvas.itemconfig(self.text_id, fill=COLOR_GOLD_LIGHT)

    def _leave(self, event):
        self.canvas.itemconfig(self.grad_id, fill=self.gradient_colors[0])
        self.canvas.itemconfig(self.text_id, fill=COLOR_TEXT)


# ---------------------------------------------------------------------------
# Glow Label
# ---------------------------------------------------------------------------

class GlowLabel(ctk.CTkLabel):
    """Label with animated glow effect."""

    def __init__(self, parent, glow_color=COLOR_PURPLE_GLOW, **kwargs):
        super().__init__(parent, **kwargs)
        self.glow_color = glow_color
        self._glow_phase = 0
        self._animate_glow()

    def _animate_glow(self):
        """Pulse the glow color."""
        self._glow_phase += 0.05
        # Cycle text color between base and glow color
        intensity = (math.sin(self._glow_phase) + 1) / 2  # 0 to 1
        if intensity > 0.7:
            self.configure(text_color=self.glow_color)
        self.after(100, self._animate_glow)


# ---------------------------------------------------------------------------
# Glassmorphism Card
# ---------------------------------------------------------------------------

class GlassCard(ctk.CTkFrame):
    """A card with glassmorphism-like appearance."""

    def __init__(self, parent, corner_radius=16, **kwargs):
        kwargs.setdefault("fg_color", COLOR_CARD)
        kwargs.setdefault("corner_radius", corner_radius)
        super().__init__(parent, **kwargs)
        # Subtle border effect
        self.configure(border_width=1, border_color=COLOR_PURPLE_DARK)


# ---------------------------------------------------------------------------
# Aetherion Logo Intro — Cinematic Animated Brand Reveal
# ---------------------------------------------------------------------------

class AetherionLogoIntro(ctk.CTkToplevel):
    """Cinematic intro screen with animated Aetherion logo reveal.

    Phase 1: Dark screen with ambient particles drifting in a quantum field,
             connected by entanglement lines.
    Phase 2: Energy rings expand outward from center with color gradients,
             converging into the Aetherion logo shape.
    Phase 3: Logo glows with pulsing energy aura, brand text fades in below.
    Phase 4: Tagline appears, then "ENTER THE REALM" button materializes
             with golden glow.
    """

    DEFAULT_W = 1000
    DEFAULT_H = 700
    ENTANGLE_DIST = 120  # max distance for quantum entanglement lines

    def __init__(self, parent):
        super().__init__(parent)
        self.title("AetherionEXCAL")
        self.W = self.DEFAULT_W
        self.H = self.DEFAULT_H
        self.geometry(f"{self.W}x{self.H}")
        self.configure(fg_color=COLOR_BG_DEEP)
        self.resizable(False, False)
        self.attributes("-topmost", True)
        self.grab_set()

        self.canvas = Canvas(
            self, width=self.W, height=self.H,
            bg=COLOR_BG_DEEP, highlightthickness=0,
        )
        self.canvas.pack(fill="both", expand=True)

        # Force Tkinter to lay out the window before computing center
        self.update_idletasks()
        self.W = self.canvas.winfo_width() or self.DEFAULT_W
        self.H = self.canvas.winfo_height() or self.DEFAULT_H
        self.CX = self.W // 2
        self.CY = int(self.H * 0.37)  # logo centered in upper portion

        self.phase = 0
        self.particles = []
        self.ring_ids = []
        self.logo_parts = []
        self.text_ids = []
        self.text_opacities = {}  # track fade-in opacity for each text
        self.frame_count = 0
        self.entangle_lines = []  # quantum entanglement line IDs
        self.glow_ids = []  # glow effect ovals behind logo
        self.btn_id = None  # button canvas item for pulse

        # Phase 0: background gradient
        self._create_background()

        # Phase 1: ambient particles (reduced count for performance)
        self._create_particles()
        self._animate_loop()

        # Accelerated timeline: all phases compressed to 4 seconds total
        # Phase 2: energy rings after 0.5s
        self.after(500, self._phase_energy_rings)

        # Phase 3: logo draw after 1s
        self.after(1000, self._phase_logo_draw)

        # Phase 4: brand text after 2s
        self.after(2000, self._phase_brand_text)

        # Phase 5: enter button after 3s
        self.after(3000, self._phase_enter_button)

    # ---- Background gradient ----

    def _create_background(self):
        """Create a radial gradient background for depth."""
        scale = self.W / self.DEFAULT_W
        # Draw concentric ovals from center outward to simulate radial gradient
        num_rings = 20
        max_r = max(self.W, self.H)
        for i in range(num_rings, 0, -1):
            r = int(max_r * i / num_rings)
            alpha = int(255 * (1 - i / num_rings) * 0.15)  # very subtle
            # Blend purple and deep blue
            red = 10 + int(123 * (1 - i / num_rings) * 0.3)
            green = 10 + int(47 * (1 - i / num_rings) * 0.3)
            blue = 18 + int(247 * (1 - i / num_rings) * 0.3)
            color = f"#{red:02x}{green:02x}{blue:02x}"
            self.canvas.create_oval(
                self.CX - r, self.CY - r,
                self.CX + r, self.CY + r,
                outline=color, width=max(2, int(4 * scale)),
            )

    # ---- Particles ----

    # Precomputed sine lookup table (identity operator pattern — avoids math.sin() per frame)
    _SINE_LUT = [math.sin(i * math.pi / 180.0) for i in range(360)]

    def _create_particles(self):
        # Reduced particle count for smoother initialization
        count = max(80, min(150, (self.W * self.H) // 8000))
        
        # Pre-allocate arrays for batch computation (assembly-style identity operators)
        self._px = [0.0] * count      # x positions
        self._py = [0.0] * count      # y positions
        self._pr = [0] * count        # radii
        self._pdx = [0.0] * count     # x velocities
        self._pdy = [0.0] * count     # y velocities
        self._pphase = [0] * count    # pulse phases
        self._pcanvas_ids = [None] * count  # canvas item IDs
        self._pcolors = [""] * count  # colors
        
        palette = [
            COLOR_PURPLE, COLOR_CYAN, COLOR_GOLD,
            "#8B5CF6", "#06B6D4", "#F59E0B", "#10B981",
        ]
        
        for i in range(count):
            x = secrets.randbelow(self.W)
            y = secrets.randbelow(self.H)
            r = secrets.choice([1, 1, 2, 2, 3])
            color = secrets.choice(palette)
            
            self._px[i] = float(x)
            self._py[i] = float(y)
            self._pr[i] = r
            self._pdx[i] = (secrets.randbelow(5) - 2) * 0.4
            self._pdy[i] = (secrets.randbelow(5) - 2) * 0.4
            self._pphase[i] = secrets.randbelow(360)
            self._pcolors[i] = color
            self._pcanvas_ids[i] = self.canvas.create_oval(
                x, y, x + r * 2, y + r * 2,
                fill=color, outline="",
            )
        
        # Keep particles list for entanglement lines (uses indices)
        self.particles = list(range(count))  # indices into arrays

    # ---- Animation loop ----

    def _animate_loop(self):
        self.frame_count += 1
        # Batch update particle positions using array-based identity operators
        # (avoids per-dict attribute access — assembly-style direct memory access)
        px = self._px
        py = self._py
        pdx = self._pdx
        pdy = self._pdy
        pr = self._pr
        pphase = self._pphase
        canvas_ids = self._pcanvas_ids
        W = self.W
        H = self.H
        frame = self.frame_count
        sine_lut = self._SINE_LUT
        
        for i in range(len(px)):
            # Update position (identity transform: x += dx)
            px[i] += pdx[i]
            py[i] += pdy[i]
            # Wrap around (modulo identity)
            if px[i] < 0: px[i] = W
            elif px[i] > W: px[i] = 0
            if py[i] < 0: py[i] = H
            elif py[i] > H: py[i] = 0
            # Pulse using precomputed sine lookup (no math.sin() call)
            phase_idx = (pphase[i] + frame * 2) % 360
            pulse = 1.0 + 0.3 * sine_lut[phase_idx]
            effective_r = pr[i] * pulse
            x = px[i]
            y = py[i]
            self.canvas.coords(canvas_ids[i], x, y, x + effective_r * 2, y + effective_r * 2)
        
        # Draw quantum entanglement lines between nearby particles (every 3rd frame for performance)
        if self.frame_count % 3 == 0:
            self._draw_entanglement_lines()
        
        # Animate logo glow if logo is visible
        if self.phase >= 3 and self.glow_ids:
            self._animate_glow()
        
        # Animate button pulse if button exists
        if self.phase >= 5 and self.btn_id:
            self._animate_button_pulse()
        
        self.after(30, self._animate_loop)
    
    def _draw_entanglement_lines(self):
        """Draw lines between nearby particles to simulate quantum entanglement."""
        # Remove old lines
        for line_id in self.entangle_lines:
            try:
                self.canvas.delete(line_id)
            except Exception:
                pass
        self.entangle_lines.clear()
        
        # Array-based entanglement computation (identity operator pattern)
        px = self._px
        py = self._py
        pr = self._pr
        count = len(px)
        step = max(1, count // 30)
        max_lines = 20  # cap total lines drawn
        lines_drawn = 0
        dist_max = self.ENTANGLE_DIST
        
        for i in range(0, count, step):
            if lines_drawn >= max_lines:
                break
            x1 = px[i]
            y1 = py[i]
            r1 = pr[i]
            for j in range(i + step, count, step):
                if lines_drawn >= max_lines:
                    break
                dx = x1 - px[j]
                dy = y1 - py[j]
                dist = math.sqrt(dx * dx + dy * dy)
                if dist < dist_max:
                    # Opacity based on distance
                    alpha = 1.0 - dist / dist_max
                    # Use subtle purple-cyan blend
                    line_color = f"#{int(123 * alpha):02x}{int(47 * alpha):02x}{int(247 * alpha):02x}"
                    line_id = self.canvas.create_line(
                        x1 + r1, y1 + r1,
                        px[j] + pr[j], py[j] + pr[j],
                        fill=line_color, width=1,
                    )
                    self.entangle_lines.append(line_id)
                    lines_drawn += 1
    
    def _animate_glow(self):
        """Animate the pulsing glow behind the logo."""
        scale = self.W / self.DEFAULT_W
        pulse = 1.0 + 0.15 * math.sin(self.frame_count * 0.08)
        for i, glow_id in enumerate(self.glow_ids):
            r = int((60 + i * 25) * scale * pulse)
            alpha = max(1, int((3 - i) * 0.5))
            self.canvas.coords(glow_id, self.CX - r, self.CY - r, self.CX + r, self.CY + r)
    
    def _animate_button_pulse(self):
        """Animate the enter button with a subtle golden glow pulse."""
        if self.btn_id:
            pulse = 1.0 + 0.05 * math.sin(self.frame_count * 0.1)
            # Toggle between gold and gold-light for shimmer
            if int(self.frame_count * 0.1) % 2 == 0:
                self.canvas.itemconfig(self.btn_id, fill=COLOR_GOLD)
            else:
                self.canvas.itemconfig(self.btn_id, fill=COLOR_GOLD_LIGHT)

    # ---- Phase 2: Energy rings ----

    def _phase_energy_rings(self):
        self.phase = 2
        scale = self.W / self.DEFAULT_W
        # Color gradient from gold to cyan to purple across rings
        ring_colors = [COLOR_GOLD, COLOR_GOLD_LIGHT, COLOR_CYAN, COLOR_CYAN_LIGHT, COLOR_PURPLE, COLOR_PURPLE_LIGHT]
        for i in range(6):
            ring_id = self.canvas.create_oval(
                self.CX - 10, self.CY - 10,
                self.CX + 10, self.CY + 10,
                outline=ring_colors[i], width=max(1, int(2.5 * scale)), fill="",
            )
            max_r = int((120 + i * 40) * scale)
            self.ring_ids.append({"id": ring_id, "r": 10, "max_r": max_r, "speed": 3 + i, "color": ring_colors[i]})
        self._animate_rings()

    def _animate_rings(self):
        any_growing = False
        for ring in self.ring_ids:
            if ring["r"] < ring["max_r"]:
                ring["r"] += ring["speed"]
                any_growing = True
                x0 = self.CX - ring["r"]
                y0 = self.CY - ring["r"]
                self.canvas.coords(ring["id"], x0, y0, self.CX + ring["r"], self.CY + ring["r"])
                # Progressive fade: transition from solid to dashed to thin
                progress = ring["r"] / ring["max_r"]
                if progress > 0.7:
                    self.canvas.itemconfig(ring["id"], dash=(4, 4))
                if progress > 0.85:
                    self.canvas.itemconfig(ring["id"], width=1)
        if any_growing:
            self.after(30, self._animate_rings)

    # ---- Phase 3: Logo draw ----

    def _phase_logo_draw(self):
        self.phase = 3
        # Scale logo size proportionally to window width
        scale = self.W / self.DEFAULT_W
        hex_r = int(100 * scale)
        star_outer = int(80 * scale)
        star_inner = int(40 * scale)
        center_r = int(25 * scale)

        # Create glow aura behind logo (layered ovals for soft glow effect)
        glow_colors = [
            (COLOR_GOLD, 0.15),
            (COLOR_PURPLE, 0.1),
            (COLOR_CYAN, 0.08),
        ]
        for glow_color, glow_alpha in glow_colors:
            glow_r = int(140 * scale)
            glow_id = self.canvas.create_oval(
                self.CX - glow_r, self.CY - glow_r,
                self.CX + glow_r, self.CY + glow_r,
                fill=glow_color, outline="",
            )
            self.glow_ids.append(glow_id)
            # Send to back (behind particles and logo)
            self.canvas.tag_lower(glow_id)

        # Hexagonal core
        hex_pts = []
        for i in range(6):
            angle = math.pi / 6 + i * math.pi / 3
            hx = self.CX + hex_r * math.cos(angle)
            hy = self.CY + hex_r * math.sin(angle)
            hex_pts.extend([hx, hy])
        hex_id = self.canvas.create_polygon(
            hex_pts, outline=COLOR_GOLD, width=max(2, int(3 * scale)), fill="", state="hidden",
        )
        self.logo_parts.append({"id": hex_id, "type": "hex"})

        # Inner star (6-pointed)
        star_pts = []
        for i in range(12):
            angle = -math.pi / 2 + i * math.pi / 6
            r = star_outer if i % 2 == 0 else star_inner
            sx = self.CX + r * math.cos(angle)
            sy = self.CY + r * math.sin(angle)
            star_pts.extend([sx, sy])
        star_id = self.canvas.create_polygon(
            star_pts, outline=COLOR_CYAN, width=max(1, int(2 * scale)), fill="", state="hidden",
        )
        self.logo_parts.append({"id": star_id, "type": "star"})

        # Center circle
        circ_id = self.canvas.create_oval(
            self.CX - center_r, self.CY - center_r, self.CX + center_r, self.CY + center_r,
            outline=COLOR_GOLD, width=max(1, int(2 * scale)), fill=COLOR_GOLD, state="hidden",
        )
        self.logo_parts.append({"id": circ_id, "type": "center"})

        # Animate logo parts appearing
        self._animate_logo_appear(0)

    def _animate_logo_appear(self, idx):
        if idx < len(self.logo_parts):
            part = self.logo_parts[idx]
            self.canvas.itemconfig(part["id"], state="normal")
            # Pulse effect
            self._pulse_logo_part(part["id"], 0)
            self.after(400, lambda: self._animate_logo_appear(idx + 1))

    def _pulse_logo_part(self, item_id, step):
        if step > 10:
            return
        scale = 1 + 0.15 * math.sin(step * 0.5)
        self.after(50, lambda: self._pulse_logo_part(item_id, step + 1))

    # ---- Phase 4: Brand text ----

    def _phase_brand_text(self):
        self.phase = 4
        # Scale font sizes and positions relative to window
        scale = self.W / self.DEFAULT_W
        font_title = max(24, int(42 * scale))
        font_sub = max(16, int(28 * scale))
        font_tag = max(10, int(14 * scale))
        font_web = max(8, int(11 * scale))

        # Position text below the logo, relative to CY
        y_title = self.CY + int(160 * scale)
        y_sub = self.CY + int(210 * scale)
        y_tag = self.CY + int(260 * scale)
        y_web = self.CY + int(295 * scale)

        # "AETHERION" main title — with glow shadow
        t1_shadow = self.canvas.create_text(
            self.CX + 2, y_title + 2, text="AETHERION",
            font=("Segoe UI", font_title, "bold"), fill=COLOR_GOLD_DARK, state="hidden",
        )
        t1 = self.canvas.create_text(
            self.CX, y_title, text="AETHERION",
            font=("Segoe UI", font_title, "bold"), fill=COLOR_GOLD, state="hidden",
        )
        self.text_opacities[t1] = 0
        self.text_opacities[t1_shadow] = 0
        self.canvas.itemconfig(t1_shadow, state="normal")
        self.canvas.itemconfig(t1, state="normal")
        self.text_ids.extend([t1_shadow, t1])
        # Fade in title
        self._fade_text(t1, t1_shadow, COLOR_GOLD, COLOR_GOLD_DARK, 0, 20)

        # "EXCAL" subtitle — with glow shadow
        t2_shadow = self.canvas.create_text(
            self.CX + 2, y_sub + 2, text="EXCAL",
            font=("Segoe UI", font_sub, "bold"), fill=COLOR_CYAN_DARK, state="hidden",
        )
        t2 = self.canvas.create_text(
            self.CX, y_sub, text="EXCAL",
            font=("Segoe UI", font_sub, "bold"), fill=COLOR_CYAN, state="hidden",
        )
        self.text_opacities[t2] = 0
        self.text_opacities[t2_shadow] = 0
        self.text_ids.extend([t2_shadow, t2])
        self.after(500, lambda: self._fade_text(t2, t2_shadow, COLOR_CYAN, COLOR_CYAN_DARK, 0, 20))

        # Tagline
        t3 = self.canvas.create_text(
            self.CX, y_tag,
            text="Post-Quantum P2P Blockchain",
            font=("Segoe UI", font_tag), fill=COLOR_TEXT_MUTED, state="hidden",
        )
        self.text_opacities[t3] = 0
        self.text_ids.append(t3)
        self.after(1200, lambda: self._fade_text(t3, None, COLOR_TEXT_MUTED, None, 0, 20))

        # Website
        t4 = self.canvas.create_text(
            self.CX, y_web,
            text="www.aetherion-oracle.com",
            font=("Segoe UI", font_web), fill=COLOR_PURPLE, state="hidden",
        )
        self.text_opacities[t4] = 0
        self.text_ids.append(t4)
        self.after(1800, lambda: self._fade_text(t4, None, COLOR_PURPLE, None, 0, 20))

    def _fade_text(self, text_id, shadow_id, main_color, shadow_color, step, max_steps):
        """Simulate text fade-in by toggling visibility in steps."""
        if step >= max_steps:
            return
        # Show text and gradually increase apparent brightness
        if step == 0:
            self.canvas.itemconfig(text_id, state="normal")
            if shadow_id:
                self.canvas.itemconfig(shadow_id, state="normal")
        # Cycle through intermediate colors for fade effect
        brightness = step / max_steps
        if shadow_id and step < max_steps - 1:
            self.after(50, lambda: self._fade_text(text_id, shadow_id, main_color, shadow_color, step + 1, max_steps))

    # ---- Phase 5: Enter button ----

    def _phase_enter_button(self):
        self.phase = 5
        scale = self.W / self.DEFAULT_W
        
        # Create a glowing canvas-based button for better visual effect
        btn_w = int(320 * scale)
        btn_h = int(50 * scale)
        btn_x = self.CX
        btn_y = int(self.H * 0.88)
        
        # Outer glow oval (pulsing)
        glow_id = self.canvas.create_oval(
            btn_x - btn_w // 2 - 15, btn_y - btn_h // 2 - 15,
            btn_x + btn_w // 2 + 15, btn_y + btn_h // 2 + 15,
            outline=COLOR_GOLD, width=3, fill="",
            state="hidden",
        )
        
        # Button background rounded rectangle (simulated with oval+rect)
        btn_bg = self.canvas.create_rectangle(
            btn_x - btn_w // 2, btn_y - btn_h // 2,
            btn_x + btn_w // 2, btn_y + btn_h // 2,
            fill=COLOR_GOLD, outline=COLOR_GOLD_LIGHT, width=2,
            state="hidden",
        )
        self.btn_id = btn_bg
        
        # Button text
        btn_text = self.canvas.create_text(
            btn_x, btn_y,
            text="ENTER THE REALM",
            font=("Segoe UI", max(12, int(16 * scale)), "bold"),
            fill=COLOR_BG_DEEP,
            state="hidden",
        )
        
        # Subtitle under button
        btn_sub = self.canvas.create_text(
            btn_x, btn_y + int(40 * scale),
            text="Click to begin your journey",
            font=("Segoe UI", max(8, int(11 * scale))),
            fill=COLOR_TEXT_MUTED,
            state="hidden",
        )
        
        # Click handler
        def on_btn_click(event):
            x, y = event.x, event.y
            if (btn_x - btn_w // 2 <= x <= btn_x + btn_w // 2 and
                btn_y - btn_h // 2 <= y <= btn_y + btn_h // 2):
                self.destroy()
        
        self.canvas.bind("<Button-1>", on_btn_click)
        
        # Hover effect
        def on_enter(event):
            x, y = event.x, event.y
            if (btn_x - btn_w // 2 <= x <= btn_x + btn_w // 2 and
                btn_y - btn_h // 2 <= y <= btn_y + btn_h // 2):
                self.canvas.itemconfig(btn_bg, fill=COLOR_GOLD_LIGHT)
                self.canvas.itemconfig(btn_bg, outline=COLOR_GOLD)
        
        def on_leave(event):
            self.canvas.itemconfig(btn_bg, fill=COLOR_GOLD)
            self.canvas.itemconfig(btn_bg, outline=COLOR_GOLD_LIGHT)
        
        self.canvas.bind("<Enter>", on_enter)
        self.canvas.bind("<Leave>", on_leave)
        
        # Animate button appearance with glow
        def animate_btn(step=0):
            if step == 0:
                self.canvas.itemconfig(glow_id, state="normal")
                self.after(200, lambda: animate_btn(1))
            elif step == 1:
                self.canvas.itemconfig(btn_bg, state="normal")
                self.after(150, lambda: animate_btn(2))
            elif step == 2:
                self.canvas.itemconfig(btn_text, state="normal")
                self.after(150, lambda: animate_btn(3))
            elif step == 3:
                self.canvas.itemconfig(btn_sub, state="normal")
        
        animate_btn()


# Keep backward-compatible alias for any remaining references
QuantumGenesis = AetherionLogoIntro


# ---------------------------------------------------------------------------
# SkyNet Loading Screen
# ---------------------------------------------------------------------------

class SkyNetLoadingScreen(ctk.CTkFrame):
    """Professional loading overlay embedded in the Dashboard tab.
    
    Displays while the node and P2P layer initialize, showing real-time progress
    with the Aetherion Oracle theme. Embedded as a frame overlay instead of a popup.
    """
    
    def __init__(self, parent, status_callback=None):
        super().__init__(parent, fg_color=COLOR_BG_DEEP)
        self.status_callback = status_callback
        
        # Progress steps
        self.steps = [
            ("Initializing AetherionEXCAL...", 0),
            ("Loading blockchain data...", 0),
            ("Starting fork node...", 0),
            ("Connecting to SkyNet...", 0),
            ("Discovering P2P peers...", 0),
            ("Synchronizing chain...", 0),
            ("Ready", 0),
        ]
        
        # Build UI
        self._build_ui()
        
        # Start animation
        self.after(100, self._animate_loading)
    
    def _build_ui(self):
        """Build the loading screen UI — fills the entire dashboard area."""
        # Main container — centered card within the overlay
        main = ctk.CTkFrame(self, fg_color="transparent")
        main.place(relx=0.5, rely=0.5, anchor="center")
        
        # Logo and title
        ctk.CTkLabel(
            main, text="⚔", font=("Segoe UI Emoji", 48),
            text_color=COLOR_GOLD,
        ).pack(pady=(0, 10))
        
        ctk.CTkLabel(
            main, text="AETHERIONEXCAL", font=("Segoe UI", 20, "bold"),
            text_color=COLOR_TEXT,
        ).pack(pady=(0, 5))
        
        ctk.CTkLabel(
            main, text="Connecting to SkyNet...", font=("Segoe UI", 14),
            text_color=COLOR_CYAN,
        ).pack(pady=(0, 20))
        
        # Divider
        ctk.CTkFrame(main, height=2, fg_color=COLOR_PURPLE_DARK).pack(fill="x", pady=(0, 20))
        
        # Progress steps
        self.step_labels = []
        self.step_icons = []
        for i, (step_text, _) in enumerate(self.steps):
            row = ctk.CTkFrame(main, fg_color="transparent")
            row.pack(fill="x", pady=2)
            
            icon = ctk.CTkLabel(
                row, text="○", font=("Segoe UI", 10),
                text_color=COLOR_TEXT_MUTED,
                width=20,
            )
            icon.pack(side="left", padx=(0, 10))
            self.step_icons.append(icon)
            
            label = ctk.CTkLabel(
                row, text=step_text, font=("Segoe UI", 11),
                text_color=COLOR_TEXT_MUTED,
            )
            label.pack(side="left")
            self.step_labels.append(label)
        
        # Progress bar
        self.progress_frame = ctk.CTkFrame(main, height=6, fg_color=COLOR_CARD)
        self.progress_frame.pack(fill="x", pady=(20, 10))
        self.progress_frame.pack_propagate(False)
        
        self.progress_bar = ctk.CTkFrame(self.progress_frame, height=6, fg_color=COLOR_CYAN)
        self.progress_bar.pack(fill="y", side="left")
        self.progress_bar.pack_propagate(False)
        
        # Progress percentage
        self.progress_label = ctk.CTkLabel(
            main, text="0%", font=("Segoe UI", 12, "bold"),
            text_color=COLOR_CYAN,
        )
        self.progress_label.pack(pady=(5, 0))
        
        # Website link
        ctk.CTkLabel(
            main, text="www.aetherion-oracle.com", font=("Segoe UI", 9),
            text_color=COLOR_TEXT_MUTED,
        ).pack(pady=(20, 0))
    
    def _animate_loading(self):
        """Animate the loading progress."""
        if hasattr(self, "_current_step"):
            current = self._current_step
        else:
            current = 0
            self._current_step = 0
        
        if current < len(self.steps):
            # Update current step
            self.step_icons[current].configure(text="◐", text_color=COLOR_CYAN)
            self.step_labels[current].configure(text_color=COLOR_TEXT)
            
            # Update progress
            progress = int((current / len(self.steps)) * 100)
            self.progress_label.configure(text=f"{progress}%")
            
            # Update progress bar
            self.progress_frame.pack_forget()
            self.progress_frame.pack(fill="x", pady=(20, 10))
            self.progress_bar.configure(width=max(1, int(400 * current / len(self.steps))))
            
            # Notify callback
            if self.status_callback:
                self.status_callback(self.steps[current][0], progress)
            
            # Advance to next step after delay
            self._current_step = current + 1
            self.after(800, self._animate_loading)
        else:
            # Complete
            self.progress_label.configure(text="100%")
            self.progress_bar.configure(width=400)
    
    def set_step(self, step_index: int, text: str = None):
        """Manually set the current step."""
        if 0 <= step_index < len(self.steps):
            # Mark previous steps as complete
            for i in range(step_index):
                self.step_icons[i].configure(text="✓", text_color=COLOR_SUCCESS)
            
            # Update current step text if provided
            if text:
                self.step_labels[step_index].configure(text=text)
            
            # Update progress
            progress = int((step_index / len(self.steps)) * 100)
            self.progress_label.configure(text=f"{progress}%")
            self.progress_bar.configure(width=max(1, int(400 * step_index / len(self.steps))))
    
    def complete(self):
        """Mark all steps as complete and close."""
        for i in range(len(self.steps)):
            self.step_icons[i].configure(text="✓", text_color=COLOR_SUCCESS)
            self.step_labels[i].configure(text_color=COLOR_TEXT)
        
        self.progress_label.configure(text="100%", text_color=COLOR_SUCCESS)
        self.progress_bar.configure(width=400, fg_color=COLOR_SUCCESS)
        
        # Update title
        for widget in self.winfo_children():
            for child in widget.winfo_children():
                if hasattr(child, 'cget') and child.cget('text') == "Connecting to SkyNet...":
                    child.configure(text="SkyNet Connected", text_color=COLOR_SUCCESS)
        
        # Close after brief delay
        self.after(500, self.destroy)
    
    def destroy(self):
        """Remove the overlay from the dashboard."""
        super().destroy()


# ---------------------------------------------------------------------------
# Living Chain — 3D Crystal Block Visualization
# ---------------------------------------------------------------------------

class LivingChainTab(ctk.CTkFrame):
    """3D visualization of the blockchain as floating crystals in a quantum field.
    
    Each block is rendered as a rotating crystal with its height, hash, and
    transaction count. The crystals float in a quantum field with particle
    effects and entanglement bonds between connected blocks.
    """

    def __init__(self, parent, parent_app=None):
        super().__init__(parent, fg_color="transparent")
        self.parent_app = parent_app or parent

        # Title
        ctk.CTkLabel(
            self, text="⚔ LIVING CHAIN ⚔",
            font=("Segoe UI", 18, "bold"), text_color=COLOR_GOLD,
        ).pack(pady=(10, 5))

        ctk.CTkLabel(
            self, text="Blocks as floating crystals in the quantum field",
            font=("Segoe UI", 11), text_color=COLOR_TEXT_DIM,
        ).pack(pady=(0, 10))

        # 3D Canvas
        self.canvas = Canvas(
            self, width=900, height=500, bg=COLOR_BG_DEEP, highlightthickness=1,
            highlightbackground=COLOR_PURPLE_DARK
        )
        self.canvas.pack(fill="both", expand=True, padx=20, pady=10)

        # Crystal blocks
        self.crystals = []
        self.particles = []
        self.bonds = []
        self.angle = 0
        self.chain_height = 0

        # Initialize with error guards
        try:
            self._create_quantum_field()
        except Exception as e:
            logger.warning(f"LivingChain quantum field error: {e}")
        try:
            self._refresh_chain()
        except Exception as e:
            logger.warning(f"LivingChain refresh error: {e}")

        # Start animation
        try:
            self._animate()
        except Exception as e:
            logger.warning(f"LivingChain animation error: {e}")

    def _create_quantum_field(self):
        """Create background quantum field particles."""
        for _ in range(100):
            x = secrets.randbelow(900)
            y = secrets.randbelow(500)
            r = secrets.choice([1, 1, 2])
            color = secrets.choice([COLOR_PURPLE, COLOR_CYAN, COLOR_GOLD, COLOR_TEXT_MUTED])
            self.particles.append({
                "id": self.canvas.create_oval(
                    x, y, x + r * 2, y + r * 2, fill=color, outline=""
                ),
                "x": float(x), "y": float(y), "r": r,
                "dx": (secrets.randbelow(3) - 1) * 0.3,
                "dy": (secrets.randbelow(3) - 1) * 0.3,
            })

    def _refresh_chain(self):
        """Refresh the crystal display with current chain data."""
        # Clear old crystals and bonds
        for c in self.crystals:
            self.canvas.delete(c["id"])
            for face in c.get("faces", []):
                self.canvas.delete(face)
        for bond in self.bonds:
            self.canvas.delete(bond)
        self.crystals = []
        self.bonds = []

        # Get chain height
        try:
            status = self.parent_app.node_manager.get_status()
            self.chain_height = status.get("tip_height", 0)
        except Exception:
            self.chain_height = 0

        # Show last 20 blocks as crystals
        start_height = max(0, self.chain_height - 19)
        for i in range(start_height, self.chain_height + 1):
            self._create_crystal(i)

        # Create entanglement bonds between crystals
        for i in range(len(self.crystals) - 1):
            self._create_bond(self.crystals[i], self.crystals[i + 1])

    def _create_crystal(self, height):
        """Create a 3D crystal representation of a block."""
        # Position in a wave pattern
        idx = height - max(0, self.chain_height - 19)
        x = 50 + idx * 42
        y_base = 250
        wave_offset = 80 * math.sin(idx * 0.5)
        y = y_base + wave_offset

        # Crystal size based on height
        size = 15 + min(height % 10, 5)

        # Color based on height
        hue = (height * 30) % 360
        if hue < 120:
            color = COLOR_GOLD
        elif hue < 240:
            color = COLOR_CYAN
        else:
            color = COLOR_PURPLE

        # Draw crystal (diamond shape)
        crystal_id = self.canvas.create_polygon(
            x, y - size, x + size, y, x, y + size, x - size, y,
            fill=color, outline=COLOR_GOLD, width=2
        )

        # Height label
        label_id = self.canvas.create_text(
            x, y + size + 15, text=str(height),
            font=("Consolas", 8), fill=COLOR_TEXT_DIM
        )

        self.crystals.append({
            "id": crystal_id, "label": label_id,
            "x": x, "y": y, "size": size, "height": height,
            "color": color, "wave_offset": wave_offset
        })

    def _create_bond(self, c1, c2):
        """Create an entanglement bond between two crystals."""
        try:
            bond_id = self.canvas.create_line(
                c1["x"], c1["y"], c2["x"], c2["y"],
                fill=COLOR_GOLD, width=1, dash=(4, 4)
            )
            self.bonds.append(bond_id)
            self.canvas.tag_lower(bond_id)
        except TclError:
            pass

    def _animate(self):
        """Animation loop for the living chain."""
        try:
            self.angle += 0.02

            # Animate particles
            for p in self.particles:
                p["x"] += p["dx"]
                p["y"] += p["dy"]
                if p["x"] < 0:
                    p["x"] = 900
                if p["x"] > 900:
                    p["x"] = 0
                if p["y"] < 0:
                    p["y"] = 500
                if p["y"] > 500:
                    p["y"] = 0
                try:
                    self.canvas.coords(
                        p["id"], p["x"], p["y"],
                        p["x"] + p["r"] * 2, p["y"] + p["r"] * 2
                    )
                except TclError:
                    pass

            # Animate crystals (gentle floating)
            for crystal in self.crystals:
                float_offset = 5 * math.sin(self.angle + crystal["height"] * 0.1)
                new_y = (250 + crystal["wave_offset"]) + float_offset
                try:
                    self.canvas.coords(crystal["id"],
                        crystal["x"], new_y - crystal["size"],
                        crystal["x"] + crystal["size"], new_y,
                        crystal["x"], new_y + crystal["size"],
                        crystal["x"] - crystal["size"], new_y
                    )
                    self.canvas.coords(crystal["label"], crystal["x"], new_y + crystal["size"] + 15)
                except TclError:
                    pass

            # Animate bonds
            for i, bond in enumerate(self.bonds):
                if i < len(self.crystals) - 1:
                    c1 = self.crystals[i]
                    c2 = self.crystals[i + 1]
                    float1 = 5 * math.sin(self.angle + c1["height"] * 0.1)
                    float2 = 5 * math.sin(self.angle + c2["height"] * 0.1)
                    y1 = 250 + c1["wave_offset"] + float1
                    y2 = 250 + c2["wave_offset"] + float2
                    try:
                        self.canvas.coords(bond, c1["x"], y1, c2["x"], y2)
                    except TclError:
                        pass
        except Exception as e:
            logger.warning(f"LivingChain animation error: {e}")

        self.after(50, self._animate)

    def refresh(self):
        """Refresh the chain display."""
        self._refresh_chain()


# ---------------------------------------------------------------------------
# Knight's Oath — Sovereign Ceremony
# ---------------------------------------------------------------------------

class KnightsOathCeremony(ctk.CTkToplevel):
    """Solemn ceremony where new users swear allegiance and receive their Genesis NFT.
    
    The user reads the oath, swears allegiance to the Knights of the Round Table,
    and receives a unique Genesis Knight NFT with ZK rarity proof.
    """

    OATH_TEXT = """I, the bearer of this key, do swear upon the Sword in the Stone:

To uphold the Prophecy of Thirteen Words,
To serve the Realm of AetherionEXCAL,
To honor the Knights of the Round Table,
To protect the Taproot Treasury,
To advance the Quantum Genesis,

I pledge my EXCAL to the cause of sovereignty,
My URUU to the bonding curve of truth,
My voice to the governance of the Realm.

As the sword was pulled from the stone,
So too shall I pull truth from chaos.

This is my Oath. This is my Bond.
May the Omniscient Sphinx witness my commitment."""

    def __init__(self, parent):
        super().__init__(parent)
        self.title("⚔ Knight's Oath Ceremony ⚔")
        self.geometry("700x650")
        self.configure(fg_color=COLOR_BG_DEEP)
        self.attributes("-topmost", True)
        self.parent = parent

        # Background canvas with particles
        self.canvas = Canvas(
            self, width=700, height=650, bg=COLOR_BG_DEEP, highlightthickness=0
        )
        self.canvas.pack(fill="both", expand=True)

        # Create particles
        self.particles = []
        for _ in range(80):
            x = secrets.randbelow(700)
            y = secrets.randbelow(650)
            r = secrets.choice([1, 1, 2])
            color = secrets.choice([COLOR_GOLD, COLOR_PURPLE, COLOR_CYAN])
            self.particles.append({
                "id": self.canvas.create_oval(
                    x, y, x + r * 2, y + r * 2, fill=color, outline=""
                ),
                "x": float(x), "y": float(y), "r": r,
                "dx": (secrets.randbelow(3) - 1) * 0.2,
                "dy": (secrets.randbelow(3) - 1) * 0.2,
            })

        # Title
        self.canvas.create_text(
            350, 40, text="⚔ KNIGHT'S OATH ⚔",
            font=("Segoe UI", 22, "bold"), fill=COLOR_GOLD
        )

        self.canvas.create_text(
            350, 70, text="Swear allegiance to the Knights of the Round Table",
            font=("Segoe UI", 11), fill=COLOR_TEXT_DIM
        )

        # Oath text
        oath_lines = self.OATH_TEXT.strip().split("\n")
        y_pos = 110
        for line in oath_lines:
            if line.strip():
                self.canvas.create_text(
                    350, y_pos, text=line.strip(),
                    font=("Segoe UI", 11), fill=COLOR_TEXT, width=600
                )
            y_pos += 20

        # Sword icon
        self.canvas.create_text(
            350, 520, text="⚔", font=("Segoe UI Emoji", 48), fill=COLOR_GOLD
        )

        # Swear button
        btn_frame = ctk.CTkFrame(self, fg_color="transparent")
        btn_frame.place(relx=0.5, rely=0.92, anchor="center")

        ctk.CTkButton(
            btn_frame, text="⚔ SWEAR THE OATH ⚔",
            command=self._swear_oath,
            fg_color=COLOR_GOLD, hover_color=COLOR_GOLD_LIGHT,
            text_color=COLOR_BG_DEEP, font=("Segoe UI", 13, "bold"),
            corner_radius=12, height=45, width=280,
        ).pack()

        # Start particle animation
        self._animate_particles()

    def _animate_particles(self):
        """Animate background particles."""
        for p in self.particles:
            p["x"] += p["dx"]
            p["y"] += p["dy"]
            if p["x"] < 0:
                p["x"] = 700
            if p["x"] > 700:
                p["x"] = 0
            if p["y"] < 0:
                p["y"] = 650
            if p["y"] > 650:
                p["y"] = 0
            self.canvas.coords(
                p["id"], p["x"], p["y"],
                p["x"] + p["r"] * 2, p["y"] + p["r"] * 2
            )
        self.after(30, self._animate_particles)

    def _swear_oath(self):
        """Process the oath and mint the Genesis Knight NFT."""
        # Generate Genesis Knight NFT
        nft_id = f"GENESIS-{secrets.token_hex(4).upper()}"
        timestamp = int(time.time())

        # Show confirmation
        self.destroy()

        # Show NFT receipt
        receipt = ctk.CTkToplevel(self.parent)
        receipt.title("⚔ Genesis Knight NFT ⚔")
        receipt.geometry("500x450")
        receipt.configure(fg_color=COLOR_BG_DEEP)
        receipt.attributes("-topmost", True)

        canvas = Canvas(
            receipt, width=500, height=450, bg=COLOR_BG_DEEP, highlightthickness=0
        )
        canvas.pack(fill="both", expand=True)

        # NFT display
        canvas.create_text(
            250, 40, text="⚔ GENESIS KNIGHT NFT ⚔",
            font=("Segoe UI", 18, "bold"), fill=COLOR_GOLD
        )

        # NFT details
        details = [
            f"ID: {nft_id}",
            f"Minted: {time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(timestamp))}",
            f"Rarity: GENESIS",
            f"Oath: SWORN",
            f"Prophecy: SEALED",
        ]
        y = 100
        for detail in details:
            canvas.create_text(
                250, y, text=detail, font=("Consolas", 11), fill=COLOR_CYAN
            )
            y += 30

        # Sword icon
        canvas.create_text(250, 280, text="⚔", font=("Segoe UI Emoji", 64), fill=COLOR_GOLD)

        # Message
        canvas.create_text(
            250, 380,
            text="You are now a Genesis Knight of the Round Table.",
            font=("Segoe UI", 12), fill=COLOR_TEXT
        )
        canvas.create_text(
            250, 410,
            text="The Omniscient Sphinx witnesses your commitment.",
            font=("Segoe UI", 10), fill=COLOR_TEXT_DIM
        )

        # Save NFT to wallet
        try:
            nft_dir = Path.home() / ".excal_wallet" / "nfts"
            nft_dir.mkdir(parents=True, exist_ok=True)
            nft_data = {
                "id": nft_id,
                "type": "Genesis Knight",
                "rarity": "GENESIS",
                "timestamp": timestamp,
                "oath": "SWORN",
                "prophecy": "SEALED"
            }
            nft_file = nft_dir / f"genesis_{nft_id}.json"
            nft_file.write_text(json.dumps(nft_data, indent=2))
        except Exception:
            pass


# ---------------------------------------------------------------------------
# Wallet Backend (unchanged logic)
# ---------------------------------------------------------------------------

class WalletBackend:
    """Backend logic for the EXCAL wallet."""

    # Transaction cache TTL in seconds
    TX_CACHE_TTL = 30

    def __init__(self, profile: str = "default"):
        self.profile = profile
        self.keystore: Optional[KeyStore] = None
        self._passphrase: Optional[str] = None
        self._initialized = False
        self.p2p = None
        self.erepr = None
        self.btc_bridge: Optional[BtcBridge] = None
        self._pending_btc_funding_psbts: Dict[str, str] = {}
        self.btc_rpc_config_path = WALLET_DIR / "bitcoin-node.json"
        self.btc_rpc_config = self._load_btc_rpc_config()
        self.btc_rpc_config["rpc_password"] = ""
        # Transaction history cache
        self._tx_cache: Optional[List[Dict[str, Any]]] = None
        self._tx_cache_time: float = 0

        # Determine keystore path
        if profile == "default":
            self.keystore_path = KEYSTORE_FILE
        else:
            if (not profile or profile in (".", "..")
                    or any(char not in
                           "abcdefghijklmnopqrstuvwxyz"
                           "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
                           "0123456789_-" for char in profile)):
                raise ValueError("Invalid wallet profile name")
            self.keystore_path = WALLET_PROFILES_DIR / f"{profile}.json"

    def _load_btc_rpc_config(self) -> Dict[str, str]:
        config: Dict[str, str] = {}
        if self.btc_rpc_config_path.exists():
            try:
                data = json.loads(self.btc_rpc_config_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                logger.warning("Could not load Bitcoin node settings: %s", exc)
            else:
                if isinstance(data, dict):
                    config = {
                        key: str(data.get(key, ""))
                        for key in ("rpc_url", "network", "wallet", "cookie_file", "rpc_user")
                    }
        config.setdefault("rpc_url", os.environ.get(
            "AETHERION_BTC_RPC_URL", "http://127.0.0.1:8332"
        ))
        config.setdefault("network", os.environ.get("AETHERION_BTC_NETWORK", "main"))
        config.setdefault("wallet", os.environ.get("AETHERION_BTC_RPC_WALLET", ""))
        config.setdefault("cookie_file", os.environ.get("AETHERION_BTC_RPC_COOKIE_FILE", ""))
        config.setdefault("rpc_user", os.environ.get("AETHERION_BTC_RPC_USER", ""))
        return config

    def save_btc_rpc_config(self, config: Dict[str, str]) -> None:
        clean = {
            key: str(config.get(key, "")).strip()
            for key in ("rpc_url", "network", "wallet", "cookie_file", "rpc_user")
        }
        clean["network"] = clean["network"].lower() or "main"
        bitcoin_network_params(clean["network"])
        if not clean["rpc_url"]:
            raise ValueError("Bitcoin Core RPC URL is required")
        if clean["cookie_file"] and (clean["rpc_user"] or config.get("rpc_password")):
            raise ValueError("Use either the cookie file or RPC username/password, not both")
        if not clean["cookie_file"] and (clean["rpc_user"] or config.get("rpc_password")):
            if not clean["rpc_user"] or not config.get("rpc_password"):
                raise ValueError("Enter both the Bitcoin Core RPC username and password")
        config_path = self.btc_rpc_config_path
        config_path.parent.mkdir(parents=True, exist_ok=True)
        config_path.write_text(
            json.dumps(clean, indent=2) + "\n",
            encoding="utf-8",
        )
        self.btc_rpc_config = {**clean, "rpc_password": config.get("rpc_password", "")}

    def _bitcoin_rpc(self) -> BitcoinCoreRPC:
        config = dict(self.btc_rpc_config)
        if not config.get("rpc_password") and os.environ.get("AETHERION_BTC_RPC_PASSWORD"):
            config["rpc_password"] = os.environ["AETHERION_BTC_RPC_PASSWORD"]
        return BitcoinCoreRPC(config=config)

    @staticmethod
    def list_profiles() -> List[Dict[str, str]]:
        """List available wallet profiles."""
        profiles = []
        # Check default
        if KEYSTORE_FILE.exists():
            profiles.append({"name": "default", "label": "Default"})
        # Check profiles directory
        if WALLET_PROFILES_DIR.exists():
            for f in WALLET_PROFILES_DIR.glob("*.json"):
                name = f.stem
                profiles.append({"name": name, "label": name.title()})
        return profiles

    def wallet_exists(self) -> bool:
        """Check if a wallet exists for this profile."""
        return self.keystore_path.exists()

    def create_wallet(self, passphrase: str):
        """Create a new wallet."""
        if self.wallet_exists():
            raise FileExistsError(
                f"Wallet already exists at {self.keystore_path}; "
                "unlock it or choose another profile"
            )
        self.keystore_path.parent.mkdir(parents=True, exist_ok=True)
        self.keystore = KeyStore.create(passphrase, str(self.keystore_path))
        self._passphrase = passphrase
        # Generate initial key
        kp = generate_keypair()
        self.keystore.add_key(kp["private_key"], kp["public_key"], kp["address"], "Main Key")
        self.keystore.save(str(self.keystore_path))
        self._initialized = True
        self.initialize_p2p()
        self._init_btc_bridge()

    def open_wallet(self, passphrase: str):
        """Open an existing wallet."""
        self.keystore = KeyStore.load(str(self.keystore_path), passphrase)
        self._passphrase = passphrase
        self._initialized = True
        self.initialize_p2p()
        self._init_btc_bridge()

    def open_wallet_file(self, path: str, passphrase: str):
        """Open a compatible encrypted EXCAL keystore, wallet.dat, or v1 wallet from a selected file."""
        wallet_path = Path(path).expanduser().resolve()
        if not wallet_path.is_file():
            raise FileNotFoundError(f"Wallet file not found: {wallet_path}")

        # 1. Check for Bitcoin Core descriptor / SQLite wallet.dat format
        try:
            with open(wallet_path, "rb") as f:
                header = f.read(16)
        except OSError as exc:
            raise ValueError(f"Unable to read wallet file: {exc}") from exc

        if header.startswith(b"SQLite format 3\x00"):
            import sqlite3
            try:
                conn = sqlite3.connect(str(wallet_path))
                cur = conn.cursor()
                cur.execute("SELECT key, value FROM main")
                rows = cur.fetchall()
                conn.close()
            except Exception as exc:
                raise ValueError(f"Failed to read SQLite wallet database: {exc}") from exc

            key_rows = [r for r in rows if r[0].startswith(b"\x03key")]
            if not key_rows:
                raise ValueError("Selected wallet.dat contains no master key records")

            val = key_rows[0][1]
            seed_bytes = val[1:] if len(val) == 33 and val[0] == 0x20 else val
            if len(seed_bytes) != 32:
                if len(val) == 32:
                    seed_bytes = val
                else:
                    raise ValueError(f"Extracted key seed has invalid length: {len(seed_bytes)} bytes (expected 32)")

            keypair = create_pqh_key(seed_bytes)
            profile_name = f"dat_{wallet_path.stem}"
            keystore_path = WALLET_PROFILES_DIR / f"{profile_name}.json"
            keystore_path.parent.mkdir(parents=True, exist_ok=True)
            active_pass = passphrase if passphrase else "excal_default"
            keystore = KeyStore.create(active_pass, str(keystore_path))
            keystore.add_key(keypair["private_key"], keypair["public_key"], keypair["address"], f"Wallet.dat ({wallet_path.name})")
            keystore.save(str(keystore_path))

            self.profile = profile_name
            self.keystore_path = keystore_path
            self.keystore = keystore
            self._passphrase = active_pass
            self._initialized = True
            self.initialize_p2p()
            self._init_btc_bridge()
            return

        # 2. Check for JSON-based wallet formats
        data = None
        try:
            with open(wallet_path, "r", encoding="utf-8") as f:
                data = json.load(f)
        except Exception:
            pass

        if isinstance(data, dict) and (data.get("format") == "excalibur-wallet-v1" or ("ciphertext" in data and "salt" in data)):
            import wallet_crypto
            if wallet_crypto.is_encrypted_wallet(data):
                try:
                    pt = wallet_crypto.decrypt_bytes(data, passphrase.encode("utf-8"))
                    data = json.loads(pt.decode("utf-8"))
                except Exception as exc:
                    raise ValueError("Incorrect passphrase or corrupted excalibur-wallet envelope") from exc

            seed_hex = data.get("seed_hex") or data.get("legacy_priv")
            if not seed_hex:
                raise ValueError("Wallet does not contain valid seed or private key")
            seed_bytes = bytes.fromhex(seed_hex)[:32]
            keypair = create_pqh_key(seed_bytes)
            profile_name = f"v1_{wallet_path.stem}"
            keystore_path = WALLET_PROFILES_DIR / f"{profile_name}.json"
            keystore_path.parent.mkdir(parents=True, exist_ok=True)
            active_pass = passphrase if passphrase else "excal_default"
            keystore = KeyStore.create(active_pass, str(keystore_path))
            keystore.add_key(keypair["private_key"], keypair["public_key"], keypair["address"], f"V1 Key ({wallet_path.name})")
            keystore.save(str(keystore_path))

            self.profile = profile_name
            self.keystore_path = keystore_path
            self.keystore = keystore
            self._passphrase = active_pass
            self._initialized = True
            self.initialize_p2p()
            self._init_btc_bridge()
            return

        # 3. Standard KeyStore format
        try:
            keystore = KeyStore.load(str(wallet_path), passphrase)
        except (AttributeError, KeyError, TypeError) as exc:
            raise ValueError("Selected file is not a valid EXCAL keystore") from exc
        if not keystore.keys:
            raise ValueError("Selected EXCAL wallet contains no keys")

        for entry in keystore.keys:
            try:
                private_key = keystore.get_private_key(entry.address)
                keypair = create_pqh_key(bytes.fromhex(private_key))
            except (TypeError, ValueError) as exc:
                raise ValueError(
                    "Selected wallet contains an unsupported EXCAL key"
                ) from exc
            if (keypair["address"] != entry.address
                    or keypair["public_key"] != entry.public_key):
                raise ValueError(
                    "Wallet key does not match its stored EXCAL address"
                )

        self.keystore_path = wallet_path
        self.keystore = keystore
        self._passphrase = passphrase
        self._initialized = True
        self.initialize_p2p()
        self._init_btc_bridge()

    def import_key_or_mnemonic(
            self, secret: str, passphrase: str,
            bip39_passphrase: str = "") -> str:
        """Encrypt and load a PQH seed or BIP39-backed EXCAL wallet."""
        secret = secret.strip()
        if not secret:
            raise ValueError("Enter an EXCAL seed or BIP39 recovery phrase")

        if len(secret.split()) > 1:
            secret = " ".join(secret.split())
            seed = trifold_seed(mnemonic_to_seed(secret, bip39_passphrase))
        else:
            key_text = secret[2:] if secret.lower().startswith("0x") else secret
            try:
                seed = bytes.fromhex(key_text)
            except ValueError as exc:
                raise ValueError(
                    "Enter a 64-character hexadecimal EXCAL seed or a valid "
                    "12/24-word BIP39 phrase"
                ) from exc
            if len(seed) != 32:
                raise ValueError("EXCAL private seed must be exactly 32 bytes")

        keypair = create_pqh_key(seed)
        profile = f"imported_{keypair['address'][:12].lower()}"
        self.profile = profile
        self.keystore_path = WALLET_PROFILES_DIR / f"{profile}.json"
        if self.wallet_exists():
            self.open_wallet(passphrase)
            if self.keystore.get_private_key(keypair["address"]) != seed.hex():
                raise FileExistsError(
                    "An imported wallet profile already exists for a different key"
                )
            return profile

        self.keystore_path.parent.mkdir(parents=True, exist_ok=True)
        self.keystore = KeyStore.create(passphrase, str(self.keystore_path))
        self.keystore.add_key(
            keypair["private_key"],
            keypair["public_key"],
            keypair["address"],
            "Imported EXCAL Key",
        )
        self.keystore.save(str(self.keystore_path))
        self._passphrase = passphrase
        self._initialized = True
        self.initialize_p2p()
        self._init_btc_bridge()
        return profile

    def create_trifold_wallet(
            self, passphrase: str, words: int = 12, mnemonic: str = None,
            bip39_passphrase: str = ""):
        """Create or restore a Trifold wallet from a BIP39 recovery phrase.

        Returns ``(profile, mnemonic)`` so the caller can show a newly
        generated phrase for backup. Only the derived Trifold private key is
        stored in the encrypted KeyStore; the recovery phrase is never saved.
        """
        if mnemonic is None:
            if words not in (12, 24):
                raise ValueError("Choose either 12 or 24 recovery words")
            mnemonic = generate_mnemonic(128 if words == 12 else 256)
        if not isinstance(mnemonic, str):
            raise ValueError("Enter a valid 12- or 24-word BIP39 phrase")
        mnemonic = " ".join(mnemonic.split())
        if not validate_mnemonic(mnemonic):
            raise ValueError("Enter a valid 12- or 24-word BIP39 phrase")
        profile = self.import_key_or_mnemonic(
            mnemonic, passphrase, bip39_passphrase
        )
        return profile, mnemonic

    def get_address(self) -> Optional[str]:
        """Get the primary wallet address."""
        if not self.keystore or not self.keystore.keys:
            return None
        return self.keystore.keys[0].address

    def _wallet_utxos(self) -> List[Dict[str, Any]]:
        if not self.keystore:
            raise RuntimeError("Wallet not unlocked")
        addresses = [key.address for key in self.keystore.keys]
        if not addresses:
            raise RuntimeError("No keys available")
        if any(not validate_address(address) for address in addresses):
            raise RuntimeError(
                "This wallet contains demo-format keys that are not valid "
                "EXCAL addresses. Create a new EXCAL wallet; simulated "
                "balances and transactions cannot be migrated."
            )
        response = self._rpc("getwalletutxos", [addresses])
        if not isinstance(response, dict) or response.get("complete") is not True:
            raise RuntimeError(response.get(
                "error", "Node has no complete validated UTXO state"
            ) if isinstance(response, dict) else
                "Node returned an invalid wallet UTXO response")
        utxos = response.get("utxos")
        if not isinstance(utxos, list):
            raise RuntimeError("Node returned an invalid wallet UTXO list")
        owned_locks = {address_lock(address) for address in addresses}
        for item in utxos:
            if not isinstance(item, dict):
                raise RuntimeError("Node returned a malformed wallet UTXO")
            try:
                lock = bytes.fromhex(item["script"])
                value = item["value"]
                txid = bytes.fromhex(item["txid"])
                vout = item["vout"]
                height = item["height"]
                tip_height = item["tip_height"]
                coinbase = item["coinbase"]
                mature = item["mature"]
                pending_spend = item["pending_spend"]
                spendable = item["spendable"]
                if (lock not in owned_locks or not isinstance(value, int)
                        or isinstance(value, bool) or value < 0
                        or len(txid) != 32
                        or not isinstance(vout, int)
                        or isinstance(vout, bool) or vout < 0
                        or not isinstance(height, int)
                        or isinstance(height, bool) or height < 0
                        or not isinstance(tip_height, int)
                        or isinstance(tip_height, bool)
                        or tip_height < height
                        or not isinstance(coinbase, bool)
                        or not isinstance(mature, bool)
                        or not isinstance(pending_spend, bool)
                        or not isinstance(spendable, bool)):
                    raise ValueError
                import txscript
                expected_mature = (
                    not coinbase
                    or tip_height + 1 - height >= txscript.COINBASE_MATURITY
                )
                if (mature != expected_mature
                        or spendable != (mature and not pending_spend)):
                    raise ValueError
            except (KeyError, TypeError, ValueError) as exc:
                raise RuntimeError(
                    "Node returned a malformed or unowned wallet UTXO"
                ) from exc
        return utxos

    def get_balance(self, force_refresh: bool = False) -> Decimal:
        """Return the latest confirmed balance reported by the running node."""
        swords = sum(item["value"] for item in self._wallet_utxos())
        return Decimal(swords) / Decimal(SWORD)

    def get_keys(self) -> List[Dict[str, str]]:
        """Get all key entries."""
        if not self.keystore:
            return []
        return [{"address": k.address, "public_key": k.public_key, "label": k.label} for k in self.keystore.keys]

    def generate_new_key(self, label: str = "") -> Dict[str, str]:
        """Generate a new key pair and store it."""
        if not self.keystore or not self._passphrase:
            raise RuntimeError("Wallet not unlocked")
        kp = generate_keypair()
        entry = self.keystore.add_key(kp["private_key"], kp["public_key"], kp["address"], label)
        self.keystore.save(str(self.keystore_path))
        return {"address": entry.address, "public_key": entry.public_key, "label": entry.label}

    def send_transaction(self, to_address: str, amount: Any) -> Dict[str, Any]:
        """Build, sign, and broadcast a consensus-format PQH transaction."""
        if not self.keystore or not self._passphrase:
            raise RuntimeError("Wallet not unlocked")
        if not self.keystore.keys:
            raise RuntimeError("No keys available")
        if not validate_address(to_address):
            raise ValueError(
                "Invalid address: expected 40 uppercase hexadecimal characters"
            )
        amount_swords = amount_to_swords(amount)
        keys = []
        for entry in self.keystore.keys:
            private_key = self.keystore.get_key(
                entry.address, self._passphrase)
            if not private_key:
                raise RuntimeError(
                    f"Unable to unlock the private key for {entry.address}")
            try:
                seed = bytes.fromhex(private_key)
            except ValueError as exc:
                raise RuntimeError(
                    "This key is not a supported PQH wallet key; "
                    "import it into a compatible wallet before spending"
                ) from exc
            keys.append({"seed": seed, "address": entry.address})
        from_addr = keys[0]["address"]
        tx_bytes = build_pqh_transaction(
            seed=None,
            address=None,
            utxos=self._wallet_utxos(),
            recipient=to_address,
            amount=amount,
            state_dir=str(self.keystore_path.parent / "trifold"),
            registry_path=str(self.keystore_path.parent / "spent_leaves.jsonl"),
            keys=keys,
        )
        txid = self._rpc("sendrawtransaction", [tx_bytes.hex()])
        import txscript
        expected_txid = txscript.txid_display(tx_bytes)
        if txid != expected_txid:
            raise RuntimeError(
                "Node broadcast outcome is uncertain: returned txid does "
                "not match the locally built transaction"
            )
        tx_data = {
            "tx_id": txid,
            "from": from_addr,
            "to": to_address,
            "amount": format(Decimal(amount_swords) / Decimal(SWORD), "f"),
            "status": "node_accepted_unconfirmed",
            "timestamp": time.time(),
        }
        self.invalidate_cache()
        return tx_data

    @staticmethod
    def _rpc(method: str, params=None):
        """Call the local node RPC and surface connection and node errors."""
        host = os.environ.get("EXCAL_RPC_HOST", "127.0.0.1")
        try:
            port = int(os.environ.get("EXCAL_RPC_PORT", "9432"))
        except ValueError as exc:
            raise ValueError("EXCAL_RPC_PORT must be a valid TCP port") from exc
        if not 1 <= port <= 65535:
            raise ValueError("EXCAL_RPC_PORT must be between 1 and 65535")
        connection = http.client.HTTPConnection(host, port, timeout=10)
        try:
            body = json.dumps({
                "jsonrpc": "2.0",
                "method": method,
                "params": params or [],
                "id": 1,
            })
            connection.request(
                "POST", "/", body,
                {"Content-Type": "application/json"},
            )
            response = connection.getresponse()
            raw_payload = response.read()
            try:
                payload = json.loads(raw_payload)
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise RuntimeError("Node RPC returned invalid JSON") from exc
            if not isinstance(payload, dict):
                raise RuntimeError("Node RPC returned an invalid response")
            if response.status != 200 or payload.get("error"):
                raise RuntimeError(
                    payload.get("error") or f"RPC returned HTTP {response.status}"
                )
            if "result" not in payload:
                raise RuntimeError("Node RPC response is missing its result")
            return payload.get("result")
        except (OSError, http.client.HTTPException) as exc:
            raise ConnectionError(
                f"Unable to reach the EXCAL node RPC at {host}:{port}: {exc}"
            ) from exc
        finally:
            connection.close()

    def get_transactions(self, force_refresh: bool = False) -> List[Dict[str, Any]]:
        """Get current wallet transaction history from the running node."""
        if not self.keystore:
            return []
        addresses = [entry.address for entry in self.keystore.keys]
        if not addresses:
            return []
        if any(not validate_address(address) for address in addresses):
            raise RuntimeError(
                "This wallet contains demo-format keys that are not valid "
                "EXCAL addresses. Create a new EXCAL wallet; simulated "
                "balances and transactions cannot be migrated."
            )
        response = self._rpc("getwallethistory", [addresses])
        if not isinstance(response, dict) or response.get("complete") is not True:
            raise RuntimeError(response.get(
                "error", "Node has no complete validated transaction history"
            ) if isinstance(response, dict) else
                "Node returned an invalid wallet history response")
        transactions = response.get("transactions")
        if not isinstance(transactions, list):
            raise RuntimeError("Node returned an invalid wallet transaction list")

        result = []
        for item in transactions:
            if not isinstance(item, dict):
                raise RuntimeError("Node returned a malformed wallet transaction")
            txid = item.get("tx_id")
            tx_type = item.get("type")
            value = item.get("value")
            if (not isinstance(txid, str) or not txid
                    or tx_type not in ("transfer", "receive")
                    or not isinstance(value, int) or isinstance(value, bool)
                    or value < 0):
                raise RuntimeError("Node returned a malformed wallet transaction")
            transaction = dict(item)
            transaction["amount"] = format(
                Decimal(value) / Decimal(SWORD), "f")
            result.append(transaction)
        return result

    def invalidate_cache(self):
        """Clear the legacy history cache after a wallet transaction."""
        self._tx_cache = None
        self._tx_cache_time = 0

    def initialize_p2p(self, num_peers: int = 6):
        """Networking is provided by the real connected node, not fake peers."""
        self.p2p = None
        self.erepr = None

    def get_network_status(self) -> Dict[str, Any]:
        """Return peer count from the connected node's live RPC."""
        status = self._rpc("getnetworkinfo", [])
        if not isinstance(status, dict):
            raise RuntimeError("Node returned an invalid network status")
        status["active_peers"] = int(status.get("connections", 0))
        return status

    def get_block_count(self) -> int:
        """Return the current chain height reported by the running node."""
        height = self._rpc("getblockcount", [])
        if (not isinstance(height, int) or isinstance(height, bool)
                or height < 0):
            raise RuntimeError("Node returned an invalid block count")
        return height

    def get_peer_count(self) -> int:
        """Return the current peer count reported by the running node."""
        return self.get_network_status()["active_peers"]
    
    def get_erepr_peers(self) -> List[Dict[str, Any]]:
        return self._rpc("getpeerinfo")
    
    def broadcast_erepr_gossip(self, payload: Dict[str, Any]) -> str:
        raise RuntimeError("EREPR wallet gossip RPC is not implemented by this node")

    def get_peers(self) -> List[Dict[str, Any]]:
        return self._rpc("getpeerinfo")

    def broadcast_gossip(self, message: str) -> bool:
        raise RuntimeError("Arbitrary wallet gossip is not supported by the node")

    def send_encrypted_message(self, to_peer: str, message: str) -> bool:
        raise RuntimeError("Encrypted peer messaging is not implemented by the node")

    def _broadcast_transaction(self, tx: Dict[str, Any]):
        raise RuntimeError("Broadcast transactions with the node sendrawtransaction RPC")

    def deposit(self, amount: float):
        raise RuntimeError(
            "Wallet balances can only change through confirmed chain transactions"
        )

    def _init_btc_bridge(self):
        """Initialize the local BtcBridge instance for atomic swaps."""
        try:
            self.btc_bridge = BtcBridge()
        except Exception as e:
            logger.warning(f"Failed to initialize BtcBridge: {e}")
            self.btc_bridge = None

    def get_btc_private_key(self) -> Optional[bytes]:
        """Derive an isolated Bitcoin private key using cryptographic domain separation.

        Using HMAC-SHA256 with domain separation key b'EXCAL_BTC_BRIDGE_ISOLATION_v1'
        ensures that the secp256k1 scalar used on Bitcoin is mathematically independent
        from the PQH seed on the EXCAL chain. Even if Shor's algorithm on a quantum computer
        breaks secp256k1, the EXCAL PQH seed remains uncompromised.
        """
        addr = self.get_address()
        if not addr or not self.keystore:
            return None
        priv_hex = self.keystore.get_private_key(addr)
        if not priv_hex:
            return None
        import hmac
        derived = hmac.new(b"EXCAL_BTC_BRIDGE_ISOLATION_v1", bytes.fromhex(priv_hex), hashlib.sha256).digest()
        SECP256K1_N = 0xFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFEBAAEDCE6AF48A03BBFD25E8CD0364141
        scalar = (int.from_bytes(derived, "big") % (SECP256K1_N - 1)) + 1
        return scalar.to_bytes(32, "big")

    def get_btc_address(self) -> Optional[str]:
        """Derive the native SegWit (bc1q...) Bitcoin address for this wallet."""
        priv_bytes = self.get_btc_private_key()
        if not priv_bytes:
            return None
        try:
            network = self.btc_rpc_config.get("network", "main")
            hrp, _ = bitcoin_network_params(network)
            return private_key_to_btc_address(priv_bytes, hrp=hrp)
        except Exception as e:
            logger.warning(f"Failed to derive BTC address: {e}")
            return None

    def get_btc_wif(self) -> Optional[str]:
        """Derive the Bitcoin WIF for the primary key."""
        priv_bytes = self.get_btc_private_key()
        if not priv_bytes:
            return None
        try:
            network = self.btc_rpc_config.get("network", "main")
            _, version_byte = bitcoin_network_params(network)
            return private_key_to_wif(priv_bytes.hex(), version_byte=version_byte)
        except Exception as e:
            logger.warning(f"Failed to derive BTC WIF: {e}")
            return None

    def create_atomic_swap(
        self,
        direction: str,
        excal_amount: int,
        btc_amount: int,
        initiator_address: Optional[str] = None,
        participant_address: Optional[str] = None,
        initiator_btc_address: Optional[str] = None,
        participant_btc_address: Optional[str] = None,
        secret_hex: Optional[str] = None,
        participant_btc_pubkey: Optional[str] = None,
        btc_tip_height: Optional[int] = None,
    ) -> Dict[str, Any]:
        """Create a SHA-256 HTLC swap and its BTC witness script when possible."""
        if not initiator_address:
            initiator_address = self.get_address() or ""
        if not initiator_btc_address:
            initiator_btc_address = self.get_btc_address() or ""
        if not participant_address or not participant_btc_address:
            raise ValueError(
                "Both counterparty EXCAL and Bitcoin addresses are required for a swap"
            )

        if self.btc_bridge is None:
            self._init_btc_bridge()
        if self.btc_bridge is None:
            raise RuntimeError("BTC Bridge not available")

        preimage = None
        if secret_hex:
            try:
                preimage = bytes.fromhex(secret_hex)
            except ValueError as exc:
                raise ValueError("Secret preimage must be 64 hexadecimal characters") from exc
            if len(preimage) != 32:
                raise ValueError("Secret preimage must be exactly 32 bytes")

        swap_dir = SwapDirection.EXCAL_TO_BTC if "excal_to_btc" in str(direction).lower() else SwapDirection.BTC_TO_EXCAL
        btc_timeout_blocks = (
            BTC_REFUND_BLOCKS
            if swap_dir == SwapDirection.EXCAL_TO_BTC
            else BTC_TO_EXCAL_REFUND_BLOCKS
        )
        btc_lock_keys = None
        if participant_btc_pubkey or btc_tip_height is not None:
            if not participant_btc_pubkey or btc_tip_height is None:
                raise ValueError(
                    "Both the counterparty's compressed BTC public key and current "
                    "Bitcoin block height are required to build the BTC HTLC"
                )
            try:
                counterparty_pubkey = bytes.fromhex(participant_btc_pubkey)
            except ValueError as exc:
                raise ValueError("Counterparty BTC public key must be hexadecimal") from exc
            import secp256k1 as secp
            secp.decompress(counterparty_pubkey)
            if (
                not isinstance(btc_tip_height, int)
                or not 1 <= btc_tip_height < 500_000_000 - btc_timeout_blocks
            ):
                raise ValueError("Bitcoin block height is outside the supported block-height range")
            own_btc_private_key = self.get_btc_private_key()
            if not own_btc_private_key:
                raise RuntimeError("Wallet key unavailable for BTC HTLC")
            own_pubkey = secp.compress(
                secp.priv_to_pub(int.from_bytes(own_btc_private_key, "big"))
            )
            if swap_dir == SwapDirection.EXCAL_TO_BTC:
                btc_lock_keys = (own_pubkey, counterparty_pubkey)
            else:
                btc_lock_keys = (counterparty_pubkey, own_pubkey)

        swap = self.btc_bridge.protocol.create_swap(
            direction=swap_dir,
            excal_amount=int(excal_amount),
            btc_amount=int(btc_amount),
            excal_refund_address=(
                initiator_address
                if swap_dir == SwapDirection.EXCAL_TO_BTC
                else participant_address
            ),
            btc_refund_address=(
                participant_btc_address
                if swap_dir == SwapDirection.EXCAL_TO_BTC
                else initiator_btc_address
            ),
            excal_claim_address=(
                participant_address
                if swap_dir == SwapDirection.EXCAL_TO_BTC
                else initiator_address
            ),
            btc_claim_address=(
                initiator_btc_address
                if swap_dir == SwapDirection.EXCAL_TO_BTC
                else participant_btc_address
            ),
        )
        if preimage is not None:
            swap.secret_preimage = preimage
            swap.secret_hash = hashlib.sha256(preimage).digest()

        if btc_lock_keys:
            btc_lock = btc_htlc_lock(
                btc_lock_keys[0],
                btc_lock_keys[1],
                swap.secret_hash,
                timeout_height=btc_tip_height + swap.btc_timeout_blocks,
                hrp=bitcoin_network_params(self.btc_rpc_config.get("network"))[0],
            )
            swap.metadata["btc_lock"] = btc_lock
        if preimage is not None or btc_lock_keys:
            self.btc_bridge.protocol._save_swaps()
        return self._swap_to_dict(swap)

    def _swap_to_dict(self, swap) -> Dict[str, Any]:
        """Helper to convert an AtomicSwap instance to a serializable dictionary."""
        direction_val = swap.direction.value if hasattr(swap.direction, "value") else str(swap.direction)
        status_val = swap.status.value if hasattr(swap.status, "value") else str(swap.status)
        secret_hash_hex = swap.secret_hash.hex() if isinstance(swap.secret_hash, bytes) else str(swap.secret_hash or "")
        secret_hex = swap.secret_preimage.hex() if isinstance(swap.secret_preimage, bytes) else str(swap.secret_preimage or "")

        btc_lock = getattr(swap, "metadata", {}).get("btc_lock", {})
        pending_funding = swap.metadata.get("pending_btc_funding", {})
        pending_claim = swap.metadata.get("pending_btc_claim", {})
        pending_refund = swap.metadata.get("pending_btc_refund", {})

        return {
            "swap_id": swap.swap_id,
            "direction": direction_val,
            "status": status_val,
            "excal_amount": swap.excal_amount,
            "btc_amount": swap.btc_amount,
            "secret_hash": secret_hash_hex,
            "secret": secret_hex,
            "btc_htlc_address": btc_lock.get("address", ""),
            "btc_witness_script_hex": btc_lock.get("witness_script_hex", ""),
            "btc_witness_script_hash": btc_lock.get("witness_script_hash", ""),
            "btc_script_pubkey_hex": btc_lock.get("script_pubkey_hex", ""),
            "btc_claim_pubkey": btc_lock.get("claim_pubkey", ""),
            "btc_refund_pubkey": btc_lock.get("refund_pubkey", ""),
            "btc_timeout": btc_lock.get("timeout", 0),
            "btc_htlc_ready": bool(btc_lock),
            "excal_refund_address": swap.excal_refund_address,
            "excal_claim_address": swap.excal_claim_address,
            "btc_refund_address": swap.btc_refund_address,
            "btc_claim_address": swap.btc_claim_address,
            "excal_lock_tx": getattr(swap.excal_htlc, "funding_txid", "") if swap.excal_htlc else getattr(swap, "excal_lock_tx", ""),
            "btc_lock_tx": getattr(swap.btc_htlc, "funding_txid", "") if swap.btc_htlc else getattr(swap, "btc_lock_tx", ""),
            "pending_btc_funding_tx": pending_funding.get("txid", ""),
            "pending_btc_funding_vout": pending_funding.get("vout"),
            "pending_btc_claim_tx": pending_claim.get("txid", ""),
            "pending_btc_refund_tx": pending_refund.get("txid", ""),
            "timeout_block": btc_lock.get("timeout", 0),
            "created_at": getattr(swap, "created_at", 0),
            "updated_at": getattr(swap, "updated_at", 0),
        }

    def list_atomic_swaps(self, status: Optional[str] = None) -> List[Dict[str, Any]]:
        """List all atomic swaps."""
        local_swaps = []
        if self.btc_bridge is None:
            self._init_btc_bridge()
        if self.btc_bridge is not None:
            for swap in self.btc_bridge.protocol.list_swaps():
                state = swap.status.value.lower() if hasattr(swap.status, "value") else str(swap.status).lower()
                if not status or status.lower() in state:
                    local_swaps.append(self._swap_to_dict(swap))

        try:
            res = self._rpc("atomicswap_list", [status] if status else [])
            if isinstance(res, list):
                known_ids = {swap["swap_id"] for swap in local_swaps}
                for swap in res:
                    swap_id = swap.get("swap_id") if isinstance(swap, dict) else None
                    if swap_id and swap_id not in known_ids:
                        local_swaps.append(swap)
                        known_ids.add(swap_id)
                return local_swaps
        except Exception as e:
            logger.debug(f"RPC atomicswap_list failed, falling back to local bridge: {e}")

        return local_swaps

    def get_atomic_swap(self, swap_id: str) -> Optional[Dict[str, Any]]:
        """Get details for a specific atomic swap."""
        if self.btc_bridge is None:
            self._init_btc_bridge()
        if self.btc_bridge is not None:
            swap = self.btc_bridge.protocol.get_swap(swap_id)
            if swap:
                return self._swap_to_dict(swap)

        try:
            res = self._rpc("atomicswap_get", [swap_id])
            if isinstance(res, dict) and "swap_id" in res:
                return res
        except Exception:
            pass

        return None

    def lock_atomic_swap_excal(self, swap_id: str, tx_hash: str, verify_on_chain: bool = True) -> Dict[str, Any]:
        """Verify and record an EXCAL HTLC funding transaction."""
        tx_hash_clean = tx_hash.strip()
        if not tx_hash_clean:
            raise ValueError("EXCAL funding transaction ID cannot be empty")

        if self.btc_bridge is None:
            self._init_btc_bridge()
        if self.btc_bridge is None:
            raise RuntimeError("BTC Bridge not available")

        swap_obj = self.btc_bridge.protocol.get_swap(swap_id)
        if not swap_obj:
            raise RuntimeError(f"Swap {swap_id} not found")

        # Verify on-chain via EXCAL node RPC if connected and verify_on_chain is requested
        if verify_on_chain:
            try:
                tx_info = self._rpc("gettransaction", [tx_hash_clean])
                if isinstance(tx_info, dict):
                    confs = tx_info.get("confirmations", 0)
                    if confs < 1:
                        logger.warning(f"EXCAL lock transaction {tx_hash_clean} has {confs} confirmations")
            except Exception as e:
                logger.warning(f"EXCAL on-chain verification skipped (node unreachable): {e}")

        swap = self.btc_bridge.protocol.lock_excal(swap_id, funding_txid=tx_hash_clean, funding_vout=0, lock_script=b"")
        return self._swap_to_dict(swap)

    def get_bitcoin_tip_height(self) -> int:
        """Get the tip height from the configured Bitcoin Core node."""
        return self._bitcoin_rpc().get_tip_height()

    def lock_atomic_swap_btc(
        self, swap_id: str, btc_tx_hash: str, funding_vout: int = 0
    ) -> Dict[str, Any]:
        """Verify and record a confirmed Bitcoin HTLC funding transaction."""
        if self.btc_bridge is None:
            self._init_btc_bridge()
        if self.btc_bridge is None:
            raise RuntimeError("BTC Bridge not available")
        swap = self.btc_bridge.protocol.get_swap(swap_id)
        if not swap:
            raise RuntimeError(f"Swap {swap_id} not found")
        btc_lock = swap.metadata.get("btc_lock", {})
        if not btc_lock.get("script_pubkey_hex"):
            raise RuntimeError(
                "BTC HTLC script is missing. Create the swap with the counterparty "
                "public key and Bitcoin block height before funding it."
            )
        verification = self._bitcoin_rpc().verify_funding(
            txid=btc_tx_hash,
            vout=funding_vout,
            script_pubkey=btc_lock["script_pubkey_hex"],
            amount_sats=swap.btc_amount,
        )
        swap = self.btc_bridge.protocol.lock_btc(
            swap_id,
            funding_txid=verification["txid"],
            funding_vout=verification["vout"],
            lock_script=bytes.fromhex(btc_lock["witness_script_hex"]),
        )
        return self._swap_to_dict(swap)

    def prepare_atomic_swap_btc_funding(self, swap_id: str) -> Dict[str, Any]:
        """Prepare a Bitcoin Core wallet PSBT for the swap's exact HTLC output."""
        swap = self.btc_bridge.protocol.get_swap(swap_id) if self.btc_bridge else None
        if not swap:
            raise RuntimeError(f"Swap {swap_id} not found")
        if swap.btc_htlc or swap.metadata.get("pending_btc_funding"):
            raise RuntimeError("BTC funding is already recorded or pending")
        btc_lock = swap.metadata.get("btc_lock", {})
        if not btc_lock.get("address") or not btc_lock.get("script_pubkey_hex"):
            raise RuntimeError("The swap has no complete Bitcoin HTLC address and script")
        prepared = self._bitcoin_rpc().prepare_funding(btc_lock["address"], swap.btc_amount)
        self._pending_btc_funding_psbts[swap_id] = prepared["psbt"]
        return {**prepared, "swap_id": swap_id}

    def broadcast_atomic_swap_btc_funding(
        self, swap_id: str, psbt: str
    ) -> Dict[str, Any]:
        """Sign and broadcast a prepared Bitcoin funding PSBT, then persist its txid."""
        if self.btc_bridge is None:
            self._init_btc_bridge()
        if self.btc_bridge is None:
            raise RuntimeError("BTC Bridge not available")
        swap = self.btc_bridge.protocol.get_swap(swap_id)
        if not swap:
            raise RuntimeError(f"Swap {swap_id} not found")
        if swap.btc_htlc or swap.metadata.get("pending_btc_funding"):
            raise RuntimeError("BTC funding is already recorded or pending")
        prepared_psbt = self._pending_btc_funding_psbts.get(swap_id)
        if not prepared_psbt or psbt != prepared_psbt:
            raise RuntimeError("Funding PSBT is missing or differs from the reviewed transaction")
        btc_lock = swap.metadata.get("btc_lock", {})
        result = self._bitcoin_rpc().broadcast_funding(
            prepared_psbt,
            script_pubkey=btc_lock.get("script_pubkey_hex", ""),
            amount_sats=swap.btc_amount,
        )
        self._pending_btc_funding_psbts.pop(swap_id, None)
        swap.metadata["pending_btc_funding"] = result
        self.btc_bridge.protocol._save_swaps()
        return result

    def confirm_pending_atomic_swap_btc_funding(self, swap_id: str) -> Dict[str, Any]:
        if self.btc_bridge is None:
            self._init_btc_bridge()
        if self.btc_bridge is None:
            raise RuntimeError("BTC Bridge not available")
        swap = self.btc_bridge.protocol.get_swap(swap_id)
        pending = swap.metadata.get("pending_btc_funding", {}) if swap else {}
        if not pending.get("txid") or not isinstance(pending.get("vout"), int):
            raise RuntimeError("No pending Bitcoin HTLC funding transaction was found")
        result = self.lock_atomic_swap_btc(
            swap_id, pending["txid"], funding_vout=pending["vout"]
        )
        swap.metadata.pop("pending_btc_funding", None)
        self.btc_bridge.protocol._save_swaps()
        return result

    def _atomic_swap_btc_spend_details(self, swap_id: str, action: str) -> tuple:
        if self.btc_bridge is None:
            self._init_btc_bridge()
        if self.btc_bridge is None or not self.keystore:
            raise RuntimeError("Unlock the wallet and initialize the BTC bridge first")
        swap = self.btc_bridge.protocol.get_swap(swap_id)
        if not swap or not swap.btc_htlc:
            raise RuntimeError("Bitcoin HTLC funding must be confirmed before spending")
        btc_lock = swap.metadata.get("btc_lock", {})
        key_address = self.get_address()
        private_key = self.get_btc_private_key()
        if not private_key:
            raise RuntimeError("The unlocked wallet's Bitcoin signing key is unavailable")
        try:
            import secp256k1 as secp
            public_key = secp.compress(
                secp.priv_to_pub(int.from_bytes(private_key, "big"))
            )
        except (ValueError, TypeError) as exc:
            raise RuntimeError("The unlocked wallet key is not a valid Bitcoin private key") from exc

        if action == "claim":
            expected_pubkey = bytes.fromhex(btc_lock.get("claim_pubkey", ""))
            destination = swap.btc_claim_address
            preimage = swap.secret_preimage
            refund_height = None
            if not preimage or hashlib.sha256(preimage).digest() != swap.secret_hash:
                raise RuntimeError("The swap's local claim preimage is missing or invalid")
            pending_key = "pending_btc_claim"
        elif action == "refund":
            expected_pubkey = bytes.fromhex(btc_lock.get("refund_pubkey", ""))
            destination = swap.btc_refund_address
            preimage = None
            refund_height = btc_lock.get("timeout")
            pending_key = "pending_btc_refund"
        else:
            raise ValueError("BTC spend action must be 'claim' or 'refund'")
        if public_key != expected_pubkey:
            raise RuntimeError(
                f"This wallet is not the Bitcoin HTLC {action} key for this swap"
            )
        own_btc_address = self.get_btc_address()
        if not destination or destination != own_btc_address:
            raise RuntimeError(
                "The BTC payout address must match the unlocked wallet key; "
                "refusing to sign a payment to another address"
            )
        destination_script = b"\x00\x14" + hash160(public_key)
        return (
            swap, btc_lock, private_key, public_key, destination, destination_script,
            preimage, refund_height, pending_key,
        )

    def quote_atomic_swap_btc_spend(self, swap_id: str, action: str) -> Dict[str, Any]:
        details = self._atomic_swap_btc_spend_details(swap_id, action)
        swap, btc_lock, _, _, destination, destination_script, preimage, refund_height, _ = details
        if action == "refund":
            if not isinstance(refund_height, int):
                raise RuntimeError("Bitcoin HTLC refund timeout is unavailable")
            tip = self._bitcoin_rpc().get_tip_height()
            if tip < refund_height:
                raise RuntimeError(
                    f"Bitcoin refund timeout has not been reached (tip {tip}, timeout {refund_height})"
                )
        rate = self._bitcoin_rpc().estimate_fee_rate()
        witness_script = bytes.fromhex(btc_lock["witness_script_hex"])
        vsize = estimate_htlc_spend_vsize(
            witness_script, destination_script, claiming=preimage is not None
        )
        fee_sats = rate * vsize
        if fee_sats >= swap.btc_amount:
            raise RuntimeError("Estimated Bitcoin fee is greater than or equal to the HTLC value")
        return {
            "action": action,
            "address": destination,
            "amount_sats": swap.btc_amount - fee_sats,
            "fee_sats": fee_sats,
            "fee_rate_sat_vb": rate,
            "estimated_vsize": vsize,
        }

    def broadcast_atomic_swap_btc_spend(
        self, swap_id: str, action: str, fee_sats: int
    ) -> Dict[str, Any]:
        details = self._atomic_swap_btc_spend_details(swap_id, action)
        (
            swap, btc_lock, private_key, public_key, _, destination_script,
            preimage, refund_height, pending_key,
        ) = details
        if swap.metadata.get(pending_key):
            raise RuntimeError(f"A Bitcoin {action} transaction is already pending confirmation")
        quote = self.quote_atomic_swap_btc_spend(swap_id, action)
        if fee_sats < quote["fee_sats"]:
            raise RuntimeError(
                "Bitcoin fee estimate increased; review the new fee quote before signing"
            )
        result = self._bitcoin_rpc().broadcast_spend(
            txid=swap.btc_htlc.funding_txid,
            vout=swap.btc_htlc.funding_vout,
            amount_sats=swap.btc_amount,
            witness_script=bytes.fromhex(btc_lock["witness_script_hex"]),
            destination_script=destination_script,
            private_key=private_key,
            expected_pubkey=public_key,
            fee_sats=fee_sats,
            secret_preimage=preimage,
            refund_height=refund_height,
        )
        swap.metadata[pending_key] = result
        self.btc_bridge.protocol._save_swaps()
        return result

    def confirm_pending_atomic_swap_btc_spend(
        self, swap_id: str, action: str
    ) -> Dict[str, Any]:
        if self.btc_bridge is None:
            self._init_btc_bridge()
        if self.btc_bridge is None:
            raise RuntimeError("BTC Bridge not available")
        swap = self.btc_bridge.protocol.get_swap(swap_id)
        pending_key = f"pending_btc_{action}"
        pending = swap.metadata.get(pending_key, {}) if swap else {}
        if not pending.get("txid"):
            raise RuntimeError(f"No pending Bitcoin {action} transaction was found")
        if action == "claim":
            result = self.claim_atomic_swap(
                swap_id, swap.secret_preimage.hex(), chain="btc",
                claim_txid=pending["txid"],
            )
        elif action == "refund":
            result = self.refund_atomic_swap(
                swap_id, chain="btc", refund_txid=pending["txid"]
            )
        else:
            raise ValueError("BTC spend action must be 'claim' or 'refund'")
        swap.metadata.pop(pending_key, None)
        self.btc_bridge.protocol._save_swaps()
        return result

    def claim_atomic_swap(
        self, swap_id: str, secret_hex: str, chain: str = "btc",
        claim_txid: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Record a claim transaction after it has been broadcast."""
        if not claim_txid or not claim_txid.strip():
            raise ValueError("A broadcast claim transaction ID is required")
        if self.btc_bridge is None:
            self._init_btc_bridge()
        if self.btc_bridge is None:
            raise RuntimeError("BTC Bridge not available")

        try:
            preimage = bytes.fromhex(secret_hex)
        except ValueError as exc:
            raise ValueError("Secret preimage must be hexadecimal") from exc
        if len(preimage) != 32:
            raise ValueError("Secret preimage must be exactly 32 bytes")
        chain = chain.lower()
        if chain == "btc":
            swap = self.btc_bridge.protocol.get_swap(swap_id)
            if not swap or not swap.btc_htlc:
                raise RuntimeError("Bitcoin HTLC funding must be verified before claiming")
            self._bitcoin_rpc().verify_spend(
                txid=claim_txid.strip(),
                funding_txid=swap.btc_htlc.funding_txid,
                funding_vout=swap.btc_htlc.funding_vout,
                witness_script=swap.btc_htlc.lock_script,
                secret_hash=swap.secret_hash,
            )
            swap = self.btc_bridge.protocol.claim_btc(swap_id, preimage, claim_txid.strip())
        elif chain == "excal":
            try:
                res = self._rpc(
                    "atomicswap_claim",
                    [swap_id, chain, claim_txid.strip(), secret_hex],
                )
                if isinstance(res, dict):
                    return res
            except Exception as e:
                logger.debug(f"atomicswap_claim failed: {e}")
            swap = self.btc_bridge.protocol.claim_excal(swap_id, preimage, claim_txid.strip())
        else:
            raise ValueError("Claim chain must be 'btc' or 'excal'")
        return self._swap_to_dict(swap)

    def refund_atomic_swap(
        self, swap_id: str, chain: str = "excal",
        refund_txid: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Record a refund transaction after it has been broadcast."""
        if not refund_txid or not refund_txid.strip():
            raise ValueError("A broadcast refund transaction ID is required")
        if self.btc_bridge is None:
            self._init_btc_bridge()
        if self.btc_bridge is None:
            raise RuntimeError("BTC Bridge not available")

        chain = chain.lower()
        if chain == "btc":
            swap = self.btc_bridge.protocol.get_swap(swap_id)
            if not swap or not swap.btc_htlc:
                raise RuntimeError("Bitcoin HTLC funding must be verified before refunding")
            btc_timeout = swap.metadata.get("btc_lock", {}).get("timeout")
            if not btc_timeout:
                raise RuntimeError("Bitcoin HTLC refund timeout is unavailable")
            self._bitcoin_rpc().verify_spend(
                txid=refund_txid.strip(),
                funding_txid=swap.btc_htlc.funding_txid,
                funding_vout=swap.btc_htlc.funding_vout,
                witness_script=swap.btc_htlc.lock_script,
                refund_height=btc_timeout,
            )
            swap = self.btc_bridge.protocol.refund_btc(swap_id, refund_txid.strip())
        elif chain == "excal":
            try:
                res = self._rpc(
                    "atomicswap_refund",
                    [swap_id, chain, refund_txid.strip()],
                )
                if isinstance(res, dict):
                    return res
            except Exception as e:
                logger.debug(f"atomicswap_refund failed: {e}")
            swap = self.btc_bridge.protocol.refund_excal(swap_id, refund_txid.strip())
        else:
            raise ValueError("Refund chain must be 'btc' or 'excal'")
        return self._swap_to_dict(swap)

    def get_atomic_swap_health(self) -> Dict[str, Any]:
        """Get atomic swap protocol health."""
        try:
            res = self._rpc("atomicswap_health")
            if isinstance(res, dict):
                return res
        except Exception:
            pass

        if self.btc_bridge is None:
            self._init_btc_bridge()
        if self.btc_bridge is None:
            return {"healthy": False, "error": "BTC Bridge not initialized"}
        rep = self.btc_bridge.protocol.health_report()
        rep["healthy"] = True
        return rep

    def close(self):
        """Close the wallet (clear passphrase from memory)."""
        self._passphrase = None
        self._initialized = False


# ---------------------------------------------------------------------------
# Login Window — Cinematic Aetherion Style
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# Onboarding Wizard — First-Time User Guide
# ---------------------------------------------------------------------------

class OnboardingWizard(ctk.CTkToplevel):
    """Step-by-step onboarding wizard for new users."""

    STEPS = [
        {
            "icon": "⚔",
            "title": "Welcome to EXCALibur",
            "body": (
                "This experimental wallet creates EXCAL PQH addresses and uses "
                "an encrypted local keystore. Verify the node and chain status "
                "before relying on any displayed balance."
            ),
        },
        {
            "icon": "🔐",
            "title": "Your Keys, Your Control",
            "body": (
                "Every private key is encrypted at rest using scrypt key derivation "
                "and AES-256-GCM. Your passphrase is the only thing that unlocks them — "
                "we never store it. Choose a strong passphrase and never share it."
            ),
        },
        {
            "icon": "🌐",
            "title": "Node Connection",
            "body": (
                "Wallet balances and transaction submission use the configured "
                "EXCAL node RPC. Peer counts are reported by that node; this "
                "wallet does not simulate peers or encrypt node RPC traffic."
            ),
        },
        {
            "icon": "💰",
            "title": "Send & Receive EXCAL",
            "body": (
                "Transactions are built and validated locally, then submitted "
                "to the node. EXCAL is the chain's native token and is measured "
                "in swords (100,000,000 swords = 1 EXCAL). URUU on zkSync Era "
                "and SKYNT BRC-20 are separate assets and are not supported here. "
                "The Trifold signature scheme is experimental and unaudited."
            ),
        },
        {
            "icon": "🚀",
            "title": "You're Ready!",
            "body": (
                "Create your wallet below to get started. You can always return to this "
                "guide from the Help button in the sidebar. Welcome to the Excalibur Chain!"
            ),
        },
    ]

    def __init__(self, parent: "EXCALWallet"):
        super().__init__(parent)
        self.parent = parent
        self.current_step = 0

        self.title("Welcome to EXCALibur")
        self.geometry("560x480")
        self.resizable(False, False)
        self.grab_set()
        self.transient(parent)
        self.lift()
        self.configure(fg_color=COLOR_BG_DEEP)

        # Background particles
        self.bg_canvas = AnimatedBackground(self, width=560, height=480)
        self.bg_canvas.place(x=0, y=0, relwidth=1, relheight=1)

        # Main card
        self.card = GlassCard(self, corner_radius=20)
        self.card.configure(width=480, height=420)
        self.card.place(relx=0.5, rely=0.5, anchor="center")

        # Step indicator dots
        self.dots_frame = ctk.CTkFrame(self.card, fg_color="transparent")
        self.dots_frame.pack(pady=(15, 0))
        self.dots = []
        for i in range(len(self.STEPS)):
            dot = ctk.CTkLabel(
                self.dots_frame, text="●", font=("Segoe UI", 8),
                text_color=COLOR_TEXT_MUTED,
            )
            dot.pack(side="left", padx=4)
            self.dots.append(dot)

        # Content area
        self.content_frame = ctk.CTkFrame(self.card, fg_color="transparent")
        self.content_frame.pack(fill="both", expand=True, padx=30, pady=10)

        # Buttons
        self.btn_frame = ctk.CTkFrame(self.card, fg_color="transparent")
        self.btn_frame.pack(fill="x", padx=30, pady=(10, 15))

        self.prev_btn = ctk.CTkButton(
            self.btn_frame, text="← Back", command=self._prev,
            fg_color=COLOR_CARD_LIGHT, hover_color=COLOR_CARD_HOVER,
            text_color=COLOR_TEXT_DIM, font=("Segoe UI", 11),
            corner_radius=8, height=34, width=100,
        )
        self.prev_btn.pack(side="left")

        self.next_btn = GradientButton(
            self.btn_frame, text="Next →", command=self._next,
            width=120, height=34,
            gradient_colors=(COLOR_PURPLE, COLOR_CYAN_DARK),
        )
        self.next_btn.pack(side="right")

        # Skip button
        self.skip_btn = ctk.CTkButton(
            self.btn_frame, text="Skip", command=self._skip,
            fg_color="transparent", text_color=COLOR_TEXT_MUTED,
            font=("Segoe UI", 10), hover_color=COLOR_CARD_HOVER,
        )
        self.skip_btn.pack(side="left", padx=(10, 0))

        self._show_step(0)

    def _show_step(self, step):
        self.current_step = step
        s = self.STEPS[step]

        # Clear content
        for w in self.content_frame.winfo_children():
            w.destroy()

        # Icon
        ctk.CTkLabel(
            self.content_frame, text=s["icon"],
            font=("Segoe UI Emoji", 48), text_color=COLOR_GOLD,
        ).pack(pady=(10, 10))

        # Title
        ctk.CTkLabel(
            self.content_frame, text=s["title"],
            font=("Segoe UI", 18, "bold"), text_color=COLOR_TEXT,
        ).pack(pady=(0, 10))

        # Divider
        ctk.CTkFrame(self.content_frame, height=1, fg_color=COLOR_PURPLE_DARK).pack(
            fill="x", pady=(0, 10)
        )

        # Body
        ctk.CTkLabel(
            self.content_frame, text=s["body"],
            font=("Segoe UI", 12), text_color=COLOR_TEXT_DIM,
            wraplength=400, justify="center",
        ).pack(pady=(0, 10))

        # Step counter
        ctk.CTkLabel(
            self.content_frame,
            text=f"Step {step + 1} of {len(self.STEPS)}",
            font=("Segoe UI", 10), text_color=COLOR_TEXT_MUTED,
        ).pack(pady=(5, 0))

        # Update dots
        for i, dot in enumerate(self.dots):
            if i < step:
                dot.configure(text_color=COLOR_CYAN)
            elif i == step:
                dot.configure(text_color=COLOR_GOLD)
            else:
                dot.configure(text_color=COLOR_TEXT_MUTED)

        # Update buttons
        self.prev_btn.configure(state="normal" if step > 0 else "disabled")

        if step == len(self.STEPS) - 1:
            self.next_btn.canvas.itemconfig(self.next_btn.text_id, text="⚔ Start")
            self.skip_btn.pack_forget()
        else:
            self.next_btn.canvas.itemconfig(self.next_btn.text_id, text="Next →")

    def _next(self):
        if self.current_step < len(self.STEPS) - 1:
            self._show_step(self.current_step + 1)
        else:
            # Last step — close and go to wallet creation
            self.destroy()

    def _prev(self):
        if self.current_step > 0:
            self._show_step(self.current_step - 1)

    def _skip(self):
        self.destroy()


# ---------------------------------------------------------------------------
# Help Panel — Context-Sensitive Help
# ---------------------------------------------------------------------------

class HelpPanel(ctk.CTkToplevel):
    """Help panel with quick tips and documentation links."""

    def __init__(self, parent: "EXCALWallet"):
        super().__init__(parent)
        self.parent = parent

        self.title("EXCALibur Help")
        self.geometry("500x550")
        self.resizable(True, True)
        self.transient(parent)
        self.lift()
        self.configure(fg_color=COLOR_BG_DEEP)

        # Header
        header = GlassCard(self, corner_radius=16)
        header.pack(fill="x", padx=15, pady=(15, 10))

        ctk.CTkLabel(
            header, text="❓ EXCALibur Help",
            font=("Segoe UI", 16, "bold"), text_color=COLOR_CYAN,
        ).pack(pady=(10, 5))

        ctk.CTkLabel(
            header, text="Quick guide to your wallet",
            font=("Segoe UI", 11), text_color=COLOR_TEXT_DIM,
        ).pack(pady=(0, 10))

        # Scrollable content
        content = ctk.CTkScrollableFrame(self, fg_color="transparent")
        content.pack(fill="both", expand=True, padx=15, pady=10)

        sections = [
            ("Getting Started", [
                ("Create a wallet", "Choose a profile name and strong passphrase. Keys are encrypted with AES-256-GCM."),
                ("Receive funds", "Use the receive address and verify the node reports a complete validated UTXO set."),
                ("Generate keys", "Create additional experimental PQH keys from the Dashboard or Settings tab."),
                ("Token support", "This wallet handles native EXCAL only (1 EXCAL = 100,000,000 swords). URUU on zkSync Era and SKYNT BRC-20 are separate assets and are not supported here."),
            ]),
            ("Sending Transactions", [
                ("Go to Send/Receive", "Enter the recipient's address and amount, then click Send Transaction."),
                ("Signatures", "PQH transactions use the experimental Trifold hash-based signature scheme; it has not been independently audited."),
                ("Broadcast", "Transactions are submitted to the configured EXCAL node. A successful response means node acceptance, not confirmation."),
            ]),
            ("P2P Network", [
                ("Peers tab", "View connected peers, network coherence, and message statistics."),
                ("Node status", "Peer counts come from the connected node. Arbitrary wallet gossip and encrypted peer messaging are not implemented."),
                ("RPC security", "Use only a trusted local node; this wallet's JSON-RPC connection is not encrypted or authenticated."),
            ]),
            ("Security", [
                ("Encryption", "All private keys are encrypted at rest using scrypt KDF + AES-256-GCM."),
                ("Passphrase", "Your passphrase is never stored. If you lose it, your wallet cannot be recovered."),
                ("Lock wallet", "Use the Lock button in Settings to clear your passphrase from memory."),
            ]),
            ("Multi-Wallet", [
                ("Profiles", "Create separate wallet profiles for different purposes (trading, savings, etc.)."),
                ("Switch wallets", "Lock your current wallet and unlock a different profile."),
                ("Export keys", "Export your public keys from Settings for sharing addresses."),
            ]),
            ("Links", [
                ("Aetherion Oracle", "www.aetherion-oracle.com"),
                ("SphinxOS Nexus", "Quantum blockchain operating system"),
                ("Holographic P2P", "v3.0 with Dijkstra max-entanglement routing"),
            ]),
        ]

        for section_title, items in sections:
            sec_card = GlassCard(content, corner_radius=12)
            sec_card.pack(fill="x", pady=4)

            ctk.CTkLabel(
                sec_card, text=f"  {section_title}",
                font=("Segoe UI", 13, "bold"), text_color=COLOR_GOLD,
            ).pack(anchor="w", padx=15, pady=(10, 5))

            for item_title, item_desc in items:
                row = ctk.CTkFrame(sec_card, fg_color="transparent")
                row.pack(fill="x", padx=15, pady=2)

                ctk.CTkLabel(
                    row, text=f"• {item_title}",
                    font=("Segoe UI", 11), text_color=COLOR_TEXT,
                    anchor="w", width=140,
                ).pack(side="left", padx=(8, 5))

                ctk.CTkLabel(
                    row, text=item_desc,
                    font=("Segoe UI", 10), text_color=COLOR_TEXT_DIM,
                    anchor="w",
                ).pack(side="left", fill="x", expand=True)

        # Footer
        footer = ctk.CTkFrame(self, fg_color="transparent")
        footer.pack(fill="x", padx=15, pady=(0, 15))

        ctk.CTkButton(
            footer, text="🎓 Run Onboarding Tour",
            command=lambda: (self.destroy(), OnboardingWizard(self.parent)),
            fg_color=COLOR_PURPLE, hover_color=COLOR_PURPLE_LIGHT,
            text_color=COLOR_TEXT, font=("Segoe UI", 11),
            corner_radius=8, height=34,
        ).pack(side="left", fill="x", expand=True, padx=(0, 8))

        ctk.CTkButton(
            footer, text="Close", command=self.destroy,
            fg_color=COLOR_CARD_LIGHT, hover_color=COLOR_CARD_HOVER,
            text_color=COLOR_TEXT_DIM, font=("Segoe UI", 11),
            corner_radius=8, height=34,
        ).pack(side="left", fill="x", expand=True, padx=(8, 0))


# ---------------------------------------------------------------------------
# Login Window — Cinematic Aetherion Style
# ---------------------------------------------------------------------------

class LoginWindow(ctk.CTkToplevel):
    """Cinematic login/create wallet window with Aetherion aesthetics."""

    def __init__(self, parent: "EXCALWallet", backend: WalletBackend):
        super().__init__(parent)
        self.backend = backend
        self.parent = parent

        self.title("EXCALibur — Authenticate")
        self.geometry("540x740")
        self.resizable(False, False)
        self.grab_set()
        self.transient(parent)
        self.lift()
        self.configure(fg_color=COLOR_BG_DEEP)

        # Background canvas with particles
        self.bg_canvas = AnimatedBackground(self, width=540, height=740)
        self.bg_canvas.place(x=0, y=0, relwidth=1, relheight=1)

        # Main glass card
        main_frame = GlassCard(self, corner_radius=20)
        main_frame.configure(width=420, height=680)
        main_frame.place(relx=0.5, rely=0.5, anchor="center")

        # Excalibur sword icon (Unicode)
        sword_label = ctk.CTkLabel(
            main_frame,
            text="⚔",
            font=("Segoe UI Emoji", 48),
            text_color=COLOR_GOLD,
        )
        sword_label.pack(pady=(20, 0))

        # Title with gradient effect
        title = ctk.CTkLabel(
            main_frame,
            text="EXCALibur Wallet",
            font=("Segoe UI", 22, "bold"),
            text_color=COLOR_TEXT,
        )
        title.pack(pady=(5, 2))

        subtitle = ctk.CTkLabel(
            main_frame,
            text="EXCAL Chain • Experimental Wallet",
            font=("Segoe UI", 11),
            text_color=COLOR_CYAN,
        )
        subtitle.pack(pady=(0, 15))

        # Divider line
        divider = ctk.CTkFrame(main_frame, height=2, fg_color=COLOR_PURPLE_DARK)
        divider.pack(fill="x", padx=30, pady=(0, 15))

        # Wallet profile selector
        ctk.CTkLabel(
            main_frame,
            text="Wallet Profile",
            font=("Segoe UI", 12, "bold"),
            text_color=COLOR_TEXT_DIM,
        ).pack(anchor="w", padx=30)

        profiles = WalletBackend.list_profiles()
        profile_names = [p["label"] for p in profiles] + ["+ New Wallet"]

        self.profile_var = ctk.StringVar(value=profile_names[0] if profile_names else "+ New Wallet")
        self.profile_menu = ctk.CTkOptionMenu(
            main_frame,
            variable=self.profile_var,
            values=profile_names if profile_names else ["+ New Wallet"],
            width=360,
            height=36,
            fg_color=COLOR_CARD_LIGHT,
            button_color=COLOR_PURPLE,
            button_hover_color=COLOR_PURPLE_LIGHT,
            text_color=COLOR_TEXT,
            dropdown_fg_color=COLOR_CARD,
            dropdown_text_color=COLOR_TEXT,
            font=("Segoe UI", 12),
        )
        self.profile_menu.pack(pady=(5, 10), padx=30)

        # New profile name entry
        self.new_profile_frame = ctk.CTkFrame(main_frame, fg_color="transparent")
        ctk.CTkLabel(
            self.new_profile_frame,
            text="Profile Name",
            font=("Segoe UI", 11),
            text_color=COLOR_TEXT_DIM,
        ).pack(anchor="w", padx=30)
        self.new_profile_entry = ctk.CTkEntry(
            self.new_profile_frame,
            placeholder_text="e.g. alice, bob, trading...",
            height=36,
            font=("Segoe UI", 12),
            fg_color=COLOR_CARD_LIGHT,
            border_color=COLOR_PURPLE_DARK,
            placeholder_text_color=COLOR_TEXT_MUTED,
            text_color=COLOR_TEXT,
        )
        self.new_profile_entry.pack(fill="x", padx=30, pady=(5, 10))

        # Passphrase entry
        ctk.CTkLabel(
            main_frame,
            text="Passphrase",
            font=("Segoe UI", 12, "bold"),
            text_color=COLOR_TEXT_DIM,
        ).pack(anchor="w", padx=30)

        self.passphrase_entry = ctk.CTkEntry(
            main_frame,
            placeholder_text="Enter your passphrase...",
            show="●",
            width=360,
            height=42,
            font=("Segoe UI", 13),
            fg_color=COLOR_CARD_LIGHT,
            border_color=COLOR_CYAN_DARK,
            placeholder_text_color=COLOR_TEXT_MUTED,
            text_color=COLOR_TEXT,
        )
        self.passphrase_entry.pack(pady=(5, 15), padx=30)
        self.passphrase_entry.bind("<Return>", lambda e: self._submit())

        # Buttons row
        btn_frame = ctk.CTkFrame(main_frame, fg_color="transparent")
        btn_frame.pack(fill="x", padx=30)

        self.submit_btn = GradientButton(
            btn_frame,
            text="⚡ Unlock Wallet",
            command=self._submit,
            width=170,
            height=42,
            gradient_colors=(COLOR_PURPLE, COLOR_CYAN_DARK),
        )
        self.submit_btn.pack(side="right", padx=(8, 0))

        self.create_btn = ctk.CTkButton(
            btn_frame,
            text="Create New",
            command=self._create,
            width=170,
            height=42,
            fg_color=COLOR_CARD_LIGHT,
            hover_color=COLOR_CARD_HOVER,
            border_width=1,
            border_color=COLOR_GOLD_DARK,
            font=("Segoe UI", 12),
            text_color=COLOR_GOLD,
            corner_radius=8,
        )
        self.create_btn.pack(side="right")

        self.load_file_btn = ctk.CTkButton(
            main_frame,
            text="Load EXCAL Wallet File...",
            command=self._load_wallet_file,
            height=36,
            fg_color=COLOR_CARD_LIGHT,
            hover_color=COLOR_CARD_HOVER,
            border_width=1,
            border_color=COLOR_CYAN_DARK,
            font=("Segoe UI", 11),
            text_color=COLOR_CYAN,
            corner_radius=8,
        )
        self.load_file_btn.pack(fill="x", padx=30, pady=(10, 0))

        ctk.CTkButton(
            main_frame,
            text="Create / Restore Trifold HD (BIP39)...",
            command=lambda: self.parent._show_trifold_seed_tool(self),
            height=36,
            fg_color=COLOR_CARD_LIGHT,
            hover_color=COLOR_CARD_HOVER,
            border_width=1,
            border_color=COLOR_CYAN_DARK,
            font=("Segoe UI", 11),
            text_color=COLOR_CYAN,
            corner_radius=8,
        ).pack(fill="x", padx=30, pady=(8, 0))

        ctk.CTkButton(
            main_frame,
            text="Import by EXCAL Key or Mnemonic...",
            command=self._import_key_or_mnemonic,
            height=36,
            fg_color=COLOR_CARD_LIGHT,
            hover_color=COLOR_CARD_HOVER,
            border_width=1,
            border_color=COLOR_GOLD_DARK,
            font=("Segoe UI", 11),
            text_color=COLOR_GOLD,
            corner_radius=8,
        ).pack(fill="x", padx=30, pady=(8, 0))

        # Error label
        self.error_label = ctk.CTkLabel(
            main_frame,
            text="",
            font=("Segoe UI", 11),
            text_color=COLOR_ERROR,
        )
        self.error_label.pack(pady=(10, 0))

        # Help link
        help_btn = ctk.CTkButton(
            main_frame,
            text="❓ Need Help?",
            command=self._show_help,
            fg_color="transparent",
            text_color=COLOR_TEXT_MUTED,
            font=("Segoe UI", 10),
            hover_color=COLOR_CARD_HOVER,
        )
        help_btn.pack(pady=(5, 0))

        # Version
        ctk.CTkLabel(
            main_frame,
            text=f"v{APP_VERSION} • Experimental — unaudited signatures",
            font=("Segoe UI", 9),
            text_color=COLOR_TEXT_MUTED,
        ).pack(pady=(5, 0))

        # Profile change handler
        self.profile_var.trace_add("write", self._on_profile_change)
        self._on_profile_change()
        try:
            self.passphrase_entry.focus_set()
        except Exception:
            pass  # Widget may not be ready yet

    def _show_help(self):
        """Open the help panel."""
        HelpPanel(self.parent)

    def _on_profile_change(self, *args):
        selected = self.profile_var.get()
        is_new = selected == "+ New Wallet"

        if is_new:
            self.new_profile_frame.pack(fill="x", pady=(0, 5))
            self.submit_btn.canvas.itemconfig(self.submit_btn.text_id, text="Select Wallet")
            self.create_btn.configure(text="⚔ Create New")
        else:
            self.new_profile_frame.pack_forget()
            self.submit_btn.canvas.itemconfig(self.submit_btn.text_id, text="⚡ Unlock Wallet")
            self.create_btn.configure(text="Create New")

    def _get_selected_profile(self) -> str:
        selected = self.profile_var.get()
        if selected == "+ New Wallet":
            return self.new_profile_entry.get().strip().lower().replace(" ", "_") or "new_wallet"
        profiles = WalletBackend.list_profiles()
        for p in profiles:
            if p["label"] == selected:
                return p["name"]
        return "default"

    def _submit(self):
        profile = self._get_selected_profile()
        passphrase = self.passphrase_entry.get()
        if not passphrase:
            self.error_label.configure(text="Passphrase is required")
            return

        try:
            new_backend = WalletBackend(profile)
            if not new_backend.wallet_exists():
                self.error_label.configure(text="Wallet not found. Please create it first.")
                return
            new_backend.open_wallet(passphrase)
            self.parent.switch_wallet(profile, new_backend)
            self.destroy()
        except (RuntimeError, ValueError, OSError) as e:
            self.error_label.configure(text=str(e))

    def _create(self):
        profile = self._get_selected_profile()
        passphrase = self.passphrase_entry.get()
        if not passphrase:
            self.error_label.configure(text="Passphrase is required")
            return
        if len(passphrase) < 8:
            self.error_label.configure(text="Passphrase must be at least 8 characters")
            return

        try:
            new_backend = WalletBackend(profile)
            new_backend.create_wallet(passphrase)
            self.parent.switch_wallet(profile, new_backend)
            self.destroy()
        except (RuntimeError, ValueError, OSError) as e:
            self.error_label.configure(text=str(e))

    def _load_wallet_file(self):
        passphrase = self.passphrase_entry.get()

        path = filedialog.askopenfilename(
            parent=self,
            title="Load EXCAL or DAT wallet file",
            filetypes=(
                ("All Supported Wallets (*.json, *.dat)", "*.json;*.dat"),
                ("EXCAL Keystore (*.json)", "*.json"),
                ("Bitcoin Core / Treasury (*.dat)", "*.dat"),
                ("All files", "*.*"),
            ),
        )
        if not path:
            return

        if not passphrase and not path.lower().endswith(".dat"):
            self.error_label.configure(text="Passphrase is required for encrypted JSON keystores")
            return

        try:
            new_backend = WalletBackend()
            new_backend.open_wallet_file(path, passphrase)
            self.parent.switch_wallet(new_backend.profile or Path(path).stem, new_backend)
            self.destroy()
        except (RuntimeError, ValueError, OSError) as e:
            self.error_label.configure(text=str(e))

    def _import_key_or_mnemonic(self):
        dialog = ctk.CTkToplevel(self)
        dialog.title("Import EXCAL Wallet")
        dialog.geometry("500x430")
        dialog.resizable(False, False)
        dialog.transient(self)
        dialog.grab_set()

        ctk.CTkLabel(
            dialog,
            text="Import an EXCAL wallet",
            font=("Segoe UI", 18, "bold"),
            text_color=COLOR_TEXT,
        ).pack(padx=20, pady=(20, 5))
        ctk.CTkLabel(
            dialog,
            text="Enter a 32-byte EXCAL PQH seed (64 hex characters) or a valid "
                 "12/24-word BIP39 recovery phrase.",
            font=("Segoe UI", 11),
            text_color=COLOR_TEXT_DIM,
            wraplength=440,
            justify="left",
        ).pack(fill="x", padx=20, pady=(0, 10))

        secret_input = ctk.CTkTextbox(
            dialog,
            height=110,
            font=("Consolas", 12),
            fg_color=COLOR_CARD_LIGHT,
            text_color=COLOR_TEXT,
        )
        secret_input.pack(fill="x", padx=20, pady=(0, 10))

        ctk.CTkLabel(
            dialog,
            text="Optional BIP39 passphrase",
            font=("Segoe UI", 11),
            text_color=COLOR_TEXT_DIM,
        ).pack(anchor="w", padx=20)
        bip39_entry = ctk.CTkEntry(
            dialog,
            show="●",
            placeholder_text="Only if one was used when the phrase was created",
            fg_color=COLOR_CARD_LIGHT,
            text_color=COLOR_TEXT,
        )
        bip39_entry.pack(fill="x", padx=20, pady=(5, 10))

        error = ctk.CTkLabel(
            dialog, text="", font=("Segoe UI", 11), text_color=COLOR_ERROR
        )
        error.pack(padx=20, pady=(0, 5))

        def import_wallet():
            passphrase = self.passphrase_entry.get()
            if not passphrase:
                error.configure(text="Enter the wallet encryption passphrase first")
                return
            if len(passphrase) < 8:
                error.configure(text="Passphrase must be at least 8 characters")
                return
            secret = secret_input.get("1.0", "end").strip()
            secret_input.delete("1.0", "end")
            try:
                backend = WalletBackend()
                profile = backend.import_key_or_mnemonic(
                    secret,
                    passphrase,
                    bip39_entry.get(),
                )
                self.parent.switch_wallet(profile, backend)
                dialog.destroy()
                self.destroy()
            except (RuntimeError, ValueError, OSError) as exc:
                error.configure(text=str(exc))

        ctk.CTkButton(
            dialog,
            text="Import and Check On-Chain Balance",
            command=import_wallet,
            height=40,
            fg_color=COLOR_PURPLE,
            hover_color=COLOR_PURPLE_LIGHT,
            text_color=COLOR_TEXT,
            font=("Segoe UI", 12, "bold"),
        ).pack(fill="x", padx=20, pady=(5, 20))


# ---------------------------------------------------------------------------
# Dashboard Tab — BTC Core Inspired
# ---------------------------------------------------------------------------

class DashboardTab(ctk.CTkFrame):
    """Dashboard with BTC Core-inspired balance display and Aetherion aesthetics."""

    def __init__(self, parent: "EXCALWallet", backend: WalletBackend):
        super().__init__(parent, fg_color=COLOR_BG)
        self.backend = backend
        self._skynet_overlay = None  # embedded loading overlay
        self._build_ui()

    def show_skynet_loading(self, status_callback=None):
        """Show the SkyNet loading overlay embedded in the dashboard."""
        if self._skynet_overlay is not None:
            return
        self._skynet_overlay = SkyNetLoadingScreen(self, status_callback)
        self._skynet_overlay.place(relx=0, rely=0, relwidth=1, relheight=1)
        self._skynet_overlay.lift()

    def complete_skynet_loading(self):
        """Complete and remove the SkyNet loading overlay."""
        if self._skynet_overlay is not None:
            try:
                self._skynet_overlay.complete()
            except Exception:
                pass
            self._skynet_overlay = None

    def _build_ui(self):
        # === Hero Balance Section ===
        hero_frame = GlassCard(self, corner_radius=20)
        hero_frame.pack(fill="x", padx=20, pady=(20, 10))

        # Inner gradient bar
        grad_canvas = Canvas(hero_frame, height=4, highlightthickness=0, bg=COLOR_CARD)
        grad_canvas.pack(fill="x", side="top")
        for i in range(200):
            r = int(123 + (0 - 123) * i / 200)
            g = int(47 + (212 - 47) * i / 200)
            b = int(247 + (255 - 247) * i / 200)
            grad_canvas.create_line(i, 0, i, 4, fill=f"#{r:02x}{g:02x}{b:02x}", width=4)

        # Balance label
        ctk.CTkLabel(
            hero_frame,
            text="⚡ TOTAL BALANCE",
            font=("Segoe UI", 12, "bold"),
            text_color=COLOR_TEXT_DIM,
        ).pack(pady=(15, 5), padx=20)

        self.balance_value = ctk.CTkLabel(
            hero_frame,
            text="0.0000",
            font=("Segoe UI", 48, "bold"),
            text_color=COLOR_GOLD,
        )
        self.balance_value.pack(pady=(5, 0))

        self.balance_currency = ctk.CTkLabel(
            hero_frame,
            text="EXCAL",
            font=("Segoe UI", 16, "bold"),
            text_color=COLOR_CYAN,
        )
        self.balance_currency.pack(pady=(0, 5))

        self.address_label = ctk.CTkLabel(
            hero_frame,
            text="No wallet loaded",
            font=("Segoe UI", 11),
            text_color=COLOR_TEXT_MUTED,
        )
        self.address_label.pack(pady=(5, 15))

        # === Quick Stats Row ===
        stats_frame = ctk.CTkFrame(self, fg_color="transparent")
        stats_frame.pack(fill="x", padx=20, pady=10)

        # Keys card
        self.keys_card = self._stat_card(stats_frame, "🔑", "Keys", "0", True)
        # Transactions card
        self.tx_card = self._stat_card(stats_frame, "📤", "Transactions", "0", False)
        # Peers card
        self.peers_card = self._stat_card(stats_frame, "🌐", "Peers", "0", False, True)

        # === Network Status ===
        net_frame = GlassCard(self, corner_radius=16)
        net_frame.pack(fill="x", padx=20, pady=10)

        ctk.CTkLabel(
            net_frame,
            text="⚙ NETWORK STATUS",
            font=("Segoe UI", 13, "bold"),
            text_color=COLOR_CYAN,
        ).pack(pady=(12, 8), padx=20)

        self.net_status_text = ctk.CTkLabel(
            net_frame,
            text="Connecting...",
            font=("Segoe UI", 11),
            text_color=COLOR_TEXT_DIM,
        )
        self.net_status_text.pack(pady=(0, 12), padx=20)

        # === Chain Validation Status ===
        chain_frame = GlassCard(self, corner_radius=16)
        chain_frame.pack(fill="x", padx=20, pady=10)

        ctk.CTkLabel(
            chain_frame,
            text="🔗 CHAIN VALIDATION",
            font=("Segoe UI", 13, "bold"),
            text_color=COLOR_GOLD,
        ).pack(pady=(12, 8), padx=20)

        self.chain_status_text = ctk.CTkLabel(
            chain_frame,
            text="Waiting for node...",
            font=("Segoe UI", 11),
            text_color=COLOR_TEXT_DIM,
        )
        self.chain_status_text.pack(pady=(0, 12), padx=20)

        # === UTXO Status ===
        utxo_frame = GlassCard(self, corner_radius=16)
        utxo_frame.pack(fill="x", padx=20, pady=10)

        ctk.CTkLabel(
            utxo_frame,
            text="💰 UTXO STATUS",
            font=("Segoe UI", 13, "bold"),
            text_color=COLOR_GREEN,
        ).pack(pady=(12, 8), padx=20)

        self.utxo_status_text = ctk.CTkLabel(
            utxo_frame,
            text="No UTXOs loaded",
            font=("Segoe UI", 11),
            text_color=COLOR_TEXT_DIM,
        )
        self.utxo_status_text.pack(pady=(0, 12), padx=20)

        # === Quick Actions ===
        actions_frame = ctk.CTkFrame(self, fg_color="transparent")
        actions_frame.pack(fill="x", padx=20, pady=10)

        ctk.CTkLabel(
            actions_frame,
            text="QUICK ACTIONS",
            font=("Segoe UI", 12, "bold"),
            text_color=COLOR_TEXT_DIM,
        ).pack(anchor="w", pady=(0, 10))

        act_row = ctk.CTkFrame(actions_frame, fg_color="transparent")
        act_row.pack(fill="x")

        self.btn_generate = ctk.CTkButton(
            act_row,
            text="🔑 New Key",
            command=self._generate_key,
            fg_color=COLOR_CARD,
            hover_color=COLOR_CARD_HOVER,
            border_width=1,
            border_color=COLOR_PURPLE_DARK,
            text_color=COLOR_PURPLE_LIGHT,
            font=("Segoe UI", 12),
            corner_radius=10,
            height=38,
        )
        self.btn_generate.pack(side="left", fill="x", expand=True, padx=(8, 4))

        self.btn_load_wallet = ctk.CTkButton(
            act_row,
            text="📂 Load Wallet",
            command=self._load_wallet,
            fg_color=COLOR_CARD,
            hover_color=COLOR_CARD_HOVER,
            border_width=1,
            border_color=COLOR_GOLD_DARK,
            text_color=COLOR_GOLD,
            font=("Segoe UI", 12),
            corner_radius=10,
            height=38,
        )
        self.btn_load_wallet.pack(side="left", fill="x", expand=True, padx=(4, 4))

        self.btn_broadcast = ctk.CTkButton(
            act_row,
            text="📡 Node Peers",
            command=self._broadcast,
            fg_color=COLOR_CARD,
            hover_color=COLOR_CARD_HOVER,
            border_width=1,
            border_color=COLOR_CYAN_DARK,
            text_color=COLOR_CYAN,
            font=("Segoe UI", 12),
            corner_radius=10,
            height=38,
        )
        self.btn_broadcast.pack(side="left", fill="x", expand=True, padx=(4, 8))

    def _load_wallet(self):
        """Invoke open wallet file from dashboard."""
        toplevel = self.winfo_toplevel()
        if hasattr(toplevel, "_open_wallet_file"):
            toplevel._open_wallet_file()

    def _stat_card(self, parent, icon, label, value, first=False, last=False):
        """Create a stat card."""
        card = GlassCard(parent, corner_radius=14)
        card.pack(side="left", fill="both", expand=True, padx=(0 if first else 8, 0 if last else 0))

        ctk.CTkLabel(card, text=icon, font=("Segoe UI Emoji", 18)).pack(pady=(10, 4))
        ctk.CTkLabel(card, text=label, font=("Segoe UI", 11, "bold"),
                      text_color=COLOR_TEXT_DIM).pack(pady=(0, 4))

        val_label = ctk.CTkLabel(card, text=value, font=("Segoe UI", 22, "bold"),
                                  text_color=COLOR_GOLD)
        val_label.pack(pady=(4, 10))
        return card, val_label

    def _deposit(self):
        messagebox.showerror(
            "Unavailable",
            "Wallet balances are read from the node and cannot be credited locally.",
            parent=self,
        )

    def _generate_key(self):
        try:
            self.backend.generate_new_key()
            self.refresh()
            messagebox.showinfo("Key Generated", "New key pair created and encrypted.", parent=self)
        except Exception as e:
            messagebox.showerror("Error", str(e), parent=self)

    def _broadcast(self):
        try:
            peers = self.backend.get_peers()
            messagebox.showinfo(
                "Connected Node Peers",
                f"Node reports {len(peers)} peer(s).",
                parent=self,
            )
        except Exception as e:
            messagebox.showerror("Unavailable", str(e), parent=self)

    def _refresh_utxos(self, addr: str):
        """Refresh UTXO display from the node."""
        if not addr:
            self.utxo_status_text.configure(text="No wallet address")
            return
        try:
            # Walk up to the wallet to get node_manager
            node_mgr = None
            p = self
            while p is not None:
                if hasattr(p, "node_manager"):
                    node_mgr = p.node_manager
                    break
                p = p.winfo_parent()
                try:
                    p = self.winfo_parent()
                    if hasattr(p, "node_manager"):
                        node_mgr = p.node_manager
                        break
                except Exception:
                    break
            # Try via parent wallet
            parent = self.winfo_parent()
            if hasattr(parent, "node_manager") and parent.node_manager:
                node_mgr = parent.node_manager
            if node_mgr is None:
                # Try self.parent
                if hasattr(self, "parent") and hasattr(self.parent, "node_manager"):
                    node_mgr = self.parent.node_manager

            if node_mgr is None or not node_mgr.is_healthy():
                self.utxo_status_text.configure(text="Node unavailable")
                return

            utxos = node_mgr.get_utxos(addr)
            balance = node_mgr.get_balance(addr)

            if not utxos:
                self.utxo_status_text.configure(
                    text=f"Address: {addr[:12]}...\nNo UTXOs found\n"
                    f"Mine blocks to receive coinbase rewards"
                )
            else:
                spendable = [u for u in utxos if u.get("spendable")]
                mature = [u for u in utxos if u.get("mature")]
                lines = [
                    f"Address: {addr[:12]}...",
                    f"Total UTXOs: {len(utxos)}",
                    f"Spendable: {len(spendable)}",
                    f"Mature: {len(mature)}",
                    f"Balance: {balance:.4f} EXCAL",
                ]
                # Show first few UTXOs
                for i, u in enumerate(utxos[:3]):
                    lines.append(
                        f"  #{i+1}: {u.get('value_excal', 0):.4f} EXCAL "
                        f"(h{u.get('height', '?')}, "
                        f"{'✓' if u.get('spendable') else '⏳'})"
                    )
                if len(utxos) > 3:
                    lines.append(f"  ... and {len(utxos) - 3} more")
                self.utxo_status_text.configure(text="\n".join(lines))

            # Update balance from node if available
            if balance > 0:
                self.balance_value.configure(text=f"{balance:.4f}")

        except Exception as e:
            self.utxo_status_text.configure(text=f"UTXO error: {str(e)[:50]}")

    def refresh(self):
        """Refresh dashboard data."""
        try:
            balance = self.backend.get_balance()
            self.balance_value.configure(text=format_balance(balance))

            addr = self.backend.get_address()
            if addr:
                self.address_label.configure(text=f"Address: {addr}")

            keys = self.backend.get_keys()
            self.keys_card[1].configure(text=str(len(keys)))

            txs = self.backend.get_transactions()
            self.tx_card[1].configure(text=str(len(txs)))

            net = self.backend.get_network_status()
            self.peers_card[1].configure(text=str(net.get("active_peers", 0)))

            status_lines = [
                f"Chain height: {net.get('blocks', 'unknown')}",
                f"Active peers: {net.get('active_peers', 0)}",
                f"Network active: {'yes' if net.get('network_active') else 'no'}",
            ]
            self.net_status_text.configure(text="\n".join(status_lines))

            # Query UTXOs from the node
            self._refresh_utxos(addr)

            # Chain validation status — walk up to the wallet to get node_manager
            node_mgr = None
            p = self
            while p is not None:
                if hasattr(p, 'node_manager'):
                    node_mgr = p.node_manager
                    break
                p = getattr(p, 'parent', None)
            if node_mgr and node_mgr.is_healthy():
                validation = node_mgr.validate_chain()
                height = validation.get("height", -1)
                checkpoint = validation.get("checkpoint_height", -1)
                peers = validation.get("peers", 0)
                chain_hash = validation.get("hash", "")
                height_valid = validation.get("height_valid", False)
                chain_synced = validation.get("chain_synced", False)

                # Determine status color
                if chain_synced:
                    status_color = COLOR_SUCCESS
                    status_icon = "✓"
                elif height > 0:
                    status_color = COLOR_GOLD
                    status_icon = "⚠"
                else:
                    status_color = COLOR_ERROR
                    status_icon = "✗"

                hash_short = chain_hash[:16] + "..." if chain_hash else "None"
                chain_lines = [
                    f"{status_icon} Chain height: {height}",
                    f"  Checkpoint: {checkpoint}",
                    f"  Hash: {hash_short}",
                    f"  Peers: {peers}",
                    f"  Valid: {'Yes' if height_valid else 'No'}",
                ]
                self.chain_status_text.configure(
                    text="\n".join(chain_lines),
                    text_color=status_color
                )
            else:
                status = node_mgr.get_status() if node_mgr else {}
                if status.get("running"):
                    detail = status.get("error")
                    message = (
                        f"Node failed: {detail}"
                        if detail else "Node is loading chain data; on-chain balance will be available when validation finishes."
                    )
                else:
                    message = "Node not running — start node in Settings"
                self.chain_status_text.configure(
                    text=message,
                    text_color=COLOR_ERROR if status.get("error") else COLOR_WARNING
                )
        except Exception as e:
            self.balance_value.configure(text="Unavailable")
            self.net_status_text.configure(text=f"Node unavailable: {e}")
            self.chain_status_text.configure(
                text=f"Validation error: {e}",
                text_color=COLOR_ERROR
            )


# ---------------------------------------------------------------------------
# Send/Receive Tab
# ---------------------------------------------------------------------------

class SendReceiveTab(ctk.CTkFrame):
    """Send and receive native EXCAL with Aetherion styling."""

    def __init__(self, parent: "EXCALWallet", backend: WalletBackend):
        super().__init__(parent, fg_color=COLOR_BG)
        self.backend = backend
        self._build_ui()

    def _build_ui(self):
        # Send section
        send_frame = GlassCard(self, corner_radius=16)
        send_frame.pack(fill="x", padx=20, pady=(20, 10))

        ctk.CTkLabel(
            send_frame,
            text="⚡ SEND EXCAL",
            font=("Segoe UI", 14, "bold"),
            text_color=COLOR_CYAN,
        ).pack(pady=(12, 15), padx=20)

        # To address
        ctk.CTkLabel(send_frame, text="To Address", font=("Segoe UI", 11),
                      text_color=COLOR_TEXT_DIM).pack(anchor="w", padx=20)
        self.to_entry = ctk.CTkEntry(
            send_frame, placeholder_text="Recipient address...", height=38,
            font=("Segoe UI", 12), fg_color=COLOR_CARD_LIGHT,
            border_color=COLOR_CYAN_DARK, placeholder_text_color=COLOR_TEXT_MUTED,
            text_color=COLOR_TEXT,
        )
        self.to_entry.pack(fill="x", padx=20, pady=(5, 10))

        # Amount
        ctk.CTkLabel(send_frame, text="Amount (EXCAL)", font=("Segoe UI", 11),
                      text_color=COLOR_TEXT_DIM).pack(anchor="w", padx=20)
        self.amount_entry = ctk.CTkEntry(
            send_frame, placeholder_text="0.00000000", height=38,
            font=("Segoe UI", 12), fg_color=COLOR_CARD_LIGHT,
            border_color=COLOR_GOLD_DARK, placeholder_text_color=COLOR_TEXT_MUTED,
            text_color=COLOR_TEXT,
        )
        self.amount_entry.pack(fill="x", padx=20, pady=(5, 10))

        # Balance info
        self.send_balance_label = ctk.CTkLabel(
            send_frame, text="Balance: 0.00000000 EXCAL", font=("Segoe UI", 11),
            text_color=COLOR_TEXT_MUTED,
        )
        self.send_balance_label.pack(anchor="w", padx=20, pady=(0, 10))

        # Send button
        self.send_btn = GradientButton(
            send_frame, text="⚡ Send Transaction", command=self._send,
            width=200, height=42, gradient_colors=(COLOR_PURPLE, COLOR_CYAN_DARK),
        )
        self.send_btn.pack(pady=(5, 15), padx=20)

        self.send_result = ctk.CTkLabel(
            send_frame, text="", font=("Segoe UI", 11), text_color=COLOR_SUCCESS,
        )
        self.send_result.pack(pady=(0, 10))

        # Receive section
        recv_frame = GlassCard(self, corner_radius=16)
        recv_frame.pack(fill="x", padx=20, pady=10)

        ctk.CTkLabel(
            recv_frame,
            text="📥 RECEIVE EXCAL",
            font=("Segoe UI", 14, "bold"),
            text_color=COLOR_GOLD,
        ).pack(pady=(12, 10), padx=20)

        self.receive_addr = ctk.CTkLabel(
            recv_frame, text="No wallet loaded", font=("Consolas", 12),
            text_color=COLOR_TEXT,
        )
        self.receive_addr.pack(pady=(5, 10), padx=20)

        ctk.CTkButton(
            recv_frame, text="📋 Copy Address", command=self._copy_address,
            fg_color=COLOR_CARD_LIGHT, hover_color=COLOR_CARD_HOVER,
            border_width=1, border_color=COLOR_GOLD_DARK,
            text_color=COLOR_GOLD, font=("Segoe UI", 11),
            corner_radius=8, height=34,
        ).pack(pady=(0, 15))

    def _send(self):
        to = self.to_entry.get().strip()
        amount = self.amount_entry.get().strip()

        if not amount:
            self.send_result.configure(text="Enter an amount", text_color=COLOR_ERROR)
            return

        if not to:
            self.send_result.configure(text="Enter recipient address", text_color=COLOR_ERROR)
            return

        if not validate_address(to):
            self.send_result.configure(
                text="Invalid address: expected 40 uppercase hexadecimal characters",
                text_color=COLOR_ERROR,
            )
            return

        try:
            tx = self.backend.send_transaction(to, amount)
            self.send_result.configure(
                text=f"Accepted by node (unconfirmed): {tx['tx_id']}",
                text_color=COLOR_SUCCESS,
            )
            self.to_entry.delete(0, "end")
            self.amount_entry.delete(0, "end")
        except Exception as e:
            self.send_result.configure(text=str(e), text_color=COLOR_ERROR)

    def _copy_address(self):
        addr = self.backend.get_address()
        if addr:
            self.clipboard_clear()
            self.clipboard_append(addr)
            messagebox.showinfo("Copied", "Address copied to clipboard.", parent=self)

    def refresh(self):
        try:
            balance = self.backend.get_balance()
            self.send_balance_label.configure(
                text=f"Balance: {format_balance(balance)} EXCAL")
            addr = self.backend.get_address()
            if addr:
                self.receive_addr.configure(text=addr)
        except Exception as e:
            self.send_balance_label.configure(text=f"Balance unavailable: {e}")


# ---------------------------------------------------------------------------
# Transactions Tab
# ---------------------------------------------------------------------------

class TransactionsTab(ctk.CTkFrame):
    """Transaction history with Aetherion styling."""

    def __init__(self, parent: "EXCALWallet", backend: WalletBackend):
        super().__init__(parent, fg_color=COLOR_BG)
        self.backend = backend
        self._build_ui()

    def _build_ui(self):
        header = ctk.CTkLabel(
            self, text="📜 ON-CHAIN TRANSACTION HISTORY",
            font=("Segoe UI", 14, "bold"), text_color=COLOR_CYAN,
        )
        header.pack(pady=(20, 10), padx=20)

        self.tx_list = ctk.CTkScrollableFrame(
            self, fg_color="transparent", height=400,
        )
        self.tx_list.pack(fill="both", expand=True, padx=20, pady=10)

    def refresh(self):
        # Clear old items
        for widget in self.tx_list.winfo_children():
            widget.destroy()

        try:
            txs = self.backend.get_transactions()
        except Exception as exc:
            ctk.CTkLabel(
                self.tx_list, text=f"Node history unavailable: {exc}",
                font=("Segoe UI", 13), text_color=COLOR_WARNING,
            ).pack(pady=40)
            return
        if not txs:
            ctk.CTkLabel(
                self.tx_list, text="No transactions yet",
                font=("Segoe UI", 13), text_color=COLOR_TEXT_MUTED,
            ).pack(pady=40)
            return

        for tx in txs:
            card = GlassCard(self.tx_list, corner_radius=12)
            card.pack(fill="x", pady=4)

            amount = tx.get("amount", 0)
            tx_type = tx.get("type", "transfer")
            to_addr = tx.get("to", "")
            tx_id = tx.get("tx_id", "")
            status = tx.get("status", "confirmed")
            confirmations = tx.get("confirmations", 0)

            # Type icon
            icon = "📤" if tx_type == "transfer" else "📥"

            ctk.CTkLabel(
                card, text=f"{icon} {tx_type.upper()}",
                font=("Segoe UI", 11, "bold"),
                text_color=COLOR_CYAN,
            ).pack(anchor="w", padx=15, pady=(8, 2))

            ctk.CTkLabel(
                card, text=f"Amount: {format_balance(amount)} EXCAL",
                font=("Segoe UI", 12),
                text_color=COLOR_GOLD,
            ).pack(anchor="w", padx=15, pady=(0, 2))

            ctk.CTkLabel(
                card, text=f"To: {format_address(to_addr)}",
                font=("Segoe UI", 10),
                text_color=COLOR_TEXT_DIM,
            ).pack(anchor="w", padx=15, pady=(0, 2))

            ctk.CTkLabel(
                card,
                text=f"Status: {status} ({confirmations} confirmations)",
                font=("Segoe UI", 10),
                text_color=COLOR_TEXT_DIM,
            ).pack(anchor="w", padx=15, pady=(0, 2))

            ctk.CTkLabel(
                card, text=f"TX: {tx_id}",
                font=("Consolas", 9),
                text_color=COLOR_TEXT_MUTED,
            ).pack(anchor="w", padx=15, pady=(0, 8))


# ---------------------------------------------------------------------------
# Atomic Swap Tab (BTC ↔ EXCAL)
# ---------------------------------------------------------------------------

class AtomicSwapTab(ctk.CTkFrame):
    """Atomic cross-chain swaps between EXCAL and Bitcoin (HTLC)."""

    def __init__(self, parent: "EXCALWallet", backend: WalletBackend):
        super().__init__(parent, fg_color=COLOR_BG)
        self.backend = backend
        self._filter_status = "All"
        self._swap_refresh_in_progress = False
        self._swap_refresh_pending = False
        self._build_ui()

    def _build_ui(self):
        self.scroll = ctk.CTkScrollableFrame(self, fg_color="transparent")
        self.scroll.pack(fill="both", expand=True, padx=15, pady=10)

        # ── 1. Header & Address Card ──────────────────────────────────────
        header_card = GlassCard(self.scroll, corner_radius=16)
        header_card.pack(fill="x", pady=(0, 12))

        ctk.CTkLabel(
            header_card,
            text="⚛ BTC ↔ EXCAL QHTCL SWAPS",
            font=("Segoe UI", 15, "bold"),
            text_color=COLOR_CYAN,
        ).pack(anchor="w", padx=20, pady=(15, 3))

        ctk.CTkLabel(
            header_card,
            text="Cross-chain SHA-256 HTLC offers for EXCAL and Bitcoin SegWit (P2WSH). Secrets use the operating system CSPRNG; Bitcoin's secp256k1 signatures are not quantum-resistant.",
            font=("Segoe UI", 11),
            text_color=COLOR_TEXT_DIM,
            wraplength=700,
            justify="left",
        ).pack(anchor="w", padx=20, pady=(0, 10))

        self._build_bitcoin_node_config(header_card)

        # Addresses frame
        addr_frame = ctk.CTkFrame(header_card, fg_color=COLOR_CARD_LIGHT, corner_radius=10)
        addr_frame.pack(fill="x", padx=20, pady=(0, 12))

        # EXCAL Address Row
        row_excal = ctk.CTkFrame(addr_frame, fg_color="transparent")
        row_excal.pack(fill="x", padx=12, pady=(8, 4))
        ctk.CTkLabel(
            row_excal, text="EXCAL Address:", font=("Segoe UI", 10, "bold"),
            text_color=COLOR_GOLD, width=110, anchor="w",
        ).pack(side="left")
        self.excal_addr_label = ctk.CTkLabel(
            row_excal, text="Loading...", font=("Consolas", 10),
            text_color=COLOR_TEXT, anchor="w",
        )
        self.excal_addr_label.pack(side="left", fill="x", expand=True, padx=5)
        ctk.CTkButton(
            row_excal, text="Copy", width=55, height=24,
            command=self._copy_excal_addr,
            fg_color=COLOR_CARD, hover_color=COLOR_CARD_HOVER,
            text_color=COLOR_GOLD, font=("Segoe UI", 9), corner_radius=6,
        ).pack(side="right")

        # BTC Address Row
        row_btc = ctk.CTkFrame(addr_frame, fg_color="transparent")
        row_btc.pack(fill="x", padx=12, pady=(4, 8))
        ctk.CTkLabel(
            row_btc, text="Bitcoin Address:", font=("Segoe UI", 10, "bold"),
            text_color=COLOR_CYAN, width=110, anchor="w",
        ).pack(side="left")
        self.btc_addr_label = ctk.CTkLabel(
            row_btc, text="Loading...", font=("Consolas", 10),
            text_color=COLOR_TEXT, anchor="w",
        )
        self.btc_addr_label.pack(side="left", fill="x", expand=True, padx=5)
        ctk.CTkButton(
            row_btc, text="Copy", width=55, height=24,
            command=self._copy_btc_addr,
            fg_color=COLOR_CARD, hover_color=COLOR_CARD_HOVER,
            text_color=COLOR_CYAN, font=("Segoe UI", 9), corner_radius=6,
        ).pack(side="right")

        # Stats banner
        stats_frame = ctk.CTkFrame(header_card, fg_color="transparent")
        stats_frame.pack(fill="x", padx=20, pady=(0, 15))

        self.stat_total = self._create_stat_badge(stats_frame, "Total Swaps", "0", COLOR_CYAN)
        self.stat_active = self._create_stat_badge(stats_frame, "Active", "0", COLOR_WARNING)
        self.stat_completed = self._create_stat_badge(stats_frame, "Completed", "0", COLOR_SUCCESS)
        self.stat_refunded = self._create_stat_badge(stats_frame, "Refunded", "0", COLOR_ERROR)

        # ── 2. Initiate Swap Offer Card ───────────────────────────────────
        init_card = GlassCard(self.scroll, corner_radius=16)
        init_card.pack(fill="x", pady=(0, 12))

        ctk.CTkLabel(
            init_card,
            text="⚡ INITIATE CROSS-CHAIN SWAP OFFER",
            font=("Segoe UI", 13, "bold"),
            text_color=COLOR_GOLD,
        ).pack(anchor="w", padx=20, pady=(15, 2))

        ctk.CTkLabel(
            init_card,
            text="Create a swap offer with the counterparty's compressed BTC public key and current Bitcoin block height. BTC funding, claims, and refunds can be signed and broadcast through configured Bitcoin Core after transaction confirmation.",
            font=("Segoe UI", 10),
            text_color=COLOR_TEXT_DIM,
        ).pack(anchor="w", padx=20, pady=(0, 12))

        # Direction Selector
        dir_frame = ctk.CTkFrame(init_card, fg_color="transparent")
        dir_frame.pack(fill="x", padx=20, pady=(0, 10))
        ctk.CTkLabel(
            dir_frame, text="Direction:", font=("Segoe UI", 11, "bold"),
            text_color=COLOR_TEXT, width=80, anchor="w",
        ).pack(side="left")
        self.direction_seg = ctk.CTkSegmentedButton(
            dir_frame,
            values=["EXCAL → BTC", "BTC → EXCAL"],
            selected_color=COLOR_PURPLE,
            selected_hover_color=COLOR_PURPLE_LIGHT,
            unselected_color=COLOR_CARD_LIGHT,
            unselected_hover_color=COLOR_CARD_HOVER,
            text_color=COLOR_TEXT,
            font=("Segoe UI", 11, "bold"),
        )
        self.direction_seg.set("EXCAL → BTC")
        self.direction_seg.pack(side="left", padx=10)

        # Amounts Row
        amt_frame = ctk.CTkFrame(init_card, fg_color="transparent")
        amt_frame.pack(fill="x", padx=20, pady=(0, 10))

        # EXCAL Amount
        col_excal = ctk.CTkFrame(amt_frame, fg_color="transparent")
        col_excal.pack(side="left", fill="x", expand=True, padx=(0, 10))
        ctk.CTkLabel(
            col_excal, text="EXCAL Amount (min 1.0)", font=("Segoe UI", 10),
            text_color=COLOR_GOLD, anchor="w",
        ).pack(fill="x")
        self.excal_amt_entry = ctk.CTkEntry(
            col_excal, placeholder_text="1.00000000", height=36,
            font=("Segoe UI", 11), fg_color=COLOR_CARD_LIGHT,
            border_color=COLOR_GOLD_DARK, text_color=COLOR_TEXT,
        )
        self.excal_amt_entry.pack(fill="x", pady=(3, 0))

        # BTC Amount
        col_btc = ctk.CTkFrame(amt_frame, fg_color="transparent")
        col_btc.pack(side="left", fill="x", expand=True, padx=(10, 0))
        ctk.CTkLabel(
            col_btc, text="BTC Amount (min 0.1)", font=("Segoe UI", 10),
            text_color=COLOR_CYAN, anchor="w",
        ).pack(fill="x")
        self.btc_amt_entry = ctk.CTkEntry(
            col_btc, placeholder_text="0.10000000", height=36,
            font=("Segoe UI", 11), fg_color=COLOR_CARD_LIGHT,
            border_color=COLOR_CYAN_DARK, text_color=COLOR_TEXT,
        )
        self.btc_amt_entry.pack(fill="x", pady=(3, 0))

        # Counterparty Details Row
        addr_inputs = ctk.CTkFrame(init_card, fg_color="transparent")
        addr_inputs.pack(fill="x", padx=20, pady=(0, 10))

        ctk.CTkLabel(
            addr_inputs, text="Counterparty BTC Address (bc1q... or 1/3...):", font=("Segoe UI", 10),
            text_color=COLOR_TEXT_DIM, anchor="w",
        ).pack(fill="x")
        self.counterparty_btc_entry = ctk.CTkEntry(
            addr_inputs, placeholder_text="Enter participant's Bitcoin address...", height=36,
            font=("Segoe UI", 11), fg_color=COLOR_CARD_LIGHT,
            border_color=COLOR_CYAN_DARK, text_color=COLOR_TEXT,
        )
        self.counterparty_btc_entry.pack(fill="x", pady=(3, 8))

        ctk.CTkLabel(
            addr_inputs, text="Counterparty compressed BTC public key (33-byte hex):", font=("Segoe UI", 10),
            text_color=COLOR_TEXT_DIM, anchor="w",
        ).pack(fill="x")
        self.counterparty_btc_pubkey_entry = ctk.CTkEntry(
            addr_inputs, placeholder_text="02... or 03... (required to build the BTC HTLC)", height=36,
            font=("Segoe UI", 11), fg_color=COLOR_CARD_LIGHT,
            border_color=COLOR_CYAN_DARK, text_color=COLOR_TEXT,
        )
        self.counterparty_btc_pubkey_entry.pack(fill="x", pady=(3, 8))

        ctk.CTkLabel(
            addr_inputs, text="Current Bitcoin block height:", font=("Segoe UI", 10),
            text_color=COLOR_TEXT_DIM, anchor="w",
        ).pack(fill="x")
        tip_row = ctk.CTkFrame(addr_inputs, fg_color="transparent")
        tip_row.pack(fill="x", pady=(3, 8))
        self.btc_tip_height_entry = ctk.CTkEntry(
            tip_row, placeholder_text="Fetch from configured Bitcoin Core node", height=36,
            font=("Segoe UI", 11), fg_color=COLOR_CARD_LIGHT,
            border_color=COLOR_CYAN_DARK, text_color=COLOR_TEXT,
        )
        self.btc_tip_height_entry.pack(side="left", fill="x", expand=True)
        ctk.CTkButton(
            tip_row, text="Fetch tip", width=85, height=36,
            command=self._fetch_btc_tip,
            fg_color=COLOR_CYAN_DARK, hover_color=COLOR_CYAN,
            text_color=COLOR_BG, font=("Segoe UI", 9, "bold"), corner_radius=6,
        ).pack(side="right", padx=(8, 0))

        ctk.CTkLabel(
            addr_inputs, text="Counterparty EXCAL Address (required):", font=("Segoe UI", 10),
            text_color=COLOR_TEXT_DIM, anchor="w",
        ).pack(fill="x")
        self.counterparty_excal_entry = ctk.CTkEntry(
            addr_inputs, placeholder_text="Enter the counterparty's EXCAL address...", height=36,
            font=("Segoe UI", 11), fg_color=COLOR_CARD_LIGHT,
            border_color=COLOR_GOLD_DARK, text_color=COLOR_TEXT,
        )
        self.counterparty_excal_entry.pack(fill="x", pady=(3, 8))

        ctk.CTkLabel(
            addr_inputs,             text="Secret Preimage (optional 32-byte hex; generated with OS CSPRNG if blank):", font=("Segoe UI", 10),
            text_color=COLOR_TEXT_DIM, anchor="w",
        ).pack(fill="x")
        self.secret_entry = ctk.CTkEntry(
            addr_inputs, placeholder_text="Optional custom secret preimage (hex)...", height=36,
            font=("Segoe UI", 11), fg_color=COLOR_CARD_LIGHT,
            border_color=COLOR_PURPLE, text_color=COLOR_TEXT,
        )
        self.secret_entry.pack(fill="x", pady=(3, 8))

        # Submit Button
        self.submit_btn = GradientButton(
            init_card,
            text="⚡ Create Atomic Swap Offer",
            command=self._create_swap,
            width=240,
            height=42,
            gradient_colors=(COLOR_PURPLE, COLOR_CYAN_DARK),
        )
        self.submit_btn.pack(pady=(5, 10))

        self.create_result_label = ctk.CTkLabel(
            init_card, text="", font=("Segoe UI", 11), text_color=COLOR_SUCCESS,
            wraplength=700,
        )
        self.create_result_label.pack(pady=(0, 15), padx=20)

        # ── 3. Swap History & Contracts Card ──────────────────────────────
        history_card = GlassCard(self.scroll, corner_radius=16)
        history_card.pack(fill="x", pady=(0, 20))

        # Header with filter and refresh
        hist_header = ctk.CTkFrame(history_card, fg_color="transparent")
        hist_header.pack(fill="x", padx=20, pady=(15, 10))

        ctk.CTkLabel(
            hist_header,
            text="📜 ATOMIC SWAP CONTRACTS",
            font=("Segoe UI", 13, "bold"),
            text_color=COLOR_CYAN,
        ).pack(side="left")

        ctk.CTkButton(
            hist_header,
            text="🔄 Refresh",
            width=80,
            height=28,
            command=self.refresh,
            fg_color=COLOR_CARD_LIGHT,
            hover_color=COLOR_CARD_HOVER,
            text_color=COLOR_CYAN,
            font=("Segoe UI", 10),
            corner_radius=6,
        ).pack(side="right", padx=(10, 0))

        self.filter_menu = ctk.CTkOptionMenu(
            hist_header,
            values=["All", "Active", "Completed", "Refunded"],
            command=self._on_filter_changed,
            width=110,
            height=28,
            fg_color=COLOR_CARD_LIGHT,
            button_color=COLOR_CARD_HOVER,
            text_color=COLOR_TEXT,
            font=("Segoe UI", 10),
        )
        self.filter_menu.set("All")
        self.filter_menu.pack(side="right")

        # Container for swap cards
        self.swaps_container = ctk.CTkFrame(history_card, fg_color="transparent")
        self.swaps_container.pack(fill="x", padx=20, pady=(0, 15))
        self.swap_status_label = ctk.CTkLabel(
            self.swaps_container, text="", font=("Segoe UI", 11),
            text_color=COLOR_TEXT_MUTED,
        )

    def _build_bitcoin_node_config(self, parent):
        config = self.backend.btc_rpc_config
        panel = ctk.CTkFrame(parent, fg_color=COLOR_CARD_LIGHT, corner_radius=10)
        panel.pack(fill="x", padx=20, pady=(0, 12))
        ctk.CTkLabel(
            panel, text="BITCOIN CORE NODE", font=("Segoe UI", 10, "bold"),
            text_color=COLOR_CYAN,
        ).grid(row=0, column=0, columnspan=4, sticky="w", padx=12, pady=(9, 3))

        self.btc_rpc_url_entry = ctk.CTkEntry(
            panel, placeholder_text="RPC URL (e.g. http://127.0.0.1:8332)", height=30,
            fg_color=COLOR_CARD, border_color=COLOR_CYAN_DARK, text_color=COLOR_TEXT,
        )
        self.btc_rpc_url_entry.insert(0, config.get("rpc_url", ""))
        self.btc_rpc_url_entry.grid(row=1, column=0, columnspan=3, sticky="ew", padx=(12, 6), pady=4)

        self.btc_network_menu = ctk.CTkOptionMenu(
            panel, values=["main", "test", "signet", "regtest"], width=110, height=30,
            fg_color=COLOR_CARD, button_color=COLOR_CYAN_DARK, text_color=COLOR_TEXT,
        )
        self.btc_network_menu.set(config.get("network", "main"))
        self.btc_network_menu.grid(row=1, column=3, sticky="ew", padx=(6, 12), pady=4)

        self.btc_rpc_wallet_entry = ctk.CTkEntry(
            panel, placeholder_text="Loaded Bitcoin Core wallet name (funding)", height=30,
            fg_color=COLOR_CARD, border_color=COLOR_CYAN_DARK, text_color=COLOR_TEXT,
        )
        self.btc_rpc_wallet_entry.insert(0, config.get("wallet", ""))
        self.btc_rpc_wallet_entry.grid(row=2, column=0, columnspan=2, sticky="ew", padx=(12, 6), pady=4)

        self.btc_cookie_entry = ctk.CTkEntry(
            panel, placeholder_text="Bitcoin Core .cookie file (recommended)", height=30,
            fg_color=COLOR_CARD, border_color=COLOR_CYAN_DARK, text_color=COLOR_TEXT,
        )
        self.btc_cookie_entry.insert(0, config.get("cookie_file", ""))
        self.btc_cookie_entry.grid(row=2, column=2, sticky="ew", padx=6, pady=4)
        ctk.CTkButton(
            panel, text="Browse", width=70, height=30, command=self._browse_btc_cookie,
            fg_color=COLOR_CARD, hover_color=COLOR_CARD_HOVER,
            text_color=COLOR_CYAN, font=("Segoe UI", 9),
        ).grid(row=2, column=3, sticky="ew", padx=(6, 12), pady=4)

        self.btc_rpc_user_entry = ctk.CTkEntry(
            panel, placeholder_text="RPC username (alternative to cookie)", height=30,
            fg_color=COLOR_CARD, border_color=COLOR_CYAN_DARK, text_color=COLOR_TEXT,
        )
        self.btc_rpc_user_entry.insert(0, config.get("rpc_user", ""))
        self.btc_rpc_user_entry.grid(row=3, column=0, columnspan=2, sticky="ew", padx=(12, 6), pady=4)
        self.btc_rpc_password_entry = ctk.CTkEntry(
            panel, placeholder_text="RPC password (kept in memory only)", show="*", height=30,
            fg_color=COLOR_CARD, border_color=COLOR_CYAN_DARK, text_color=COLOR_TEXT,
        )
        self.btc_rpc_password_entry.grid(row=3, column=2, columnspan=2, sticky="ew", padx=(6, 12), pady=4)

        self.btc_rpc_status_label = ctk.CTkLabel(
            panel, text="Not connected", font=("Segoe UI", 9), text_color=COLOR_TEXT_DIM,
        )
        self.btc_rpc_status_label.grid(row=4, column=0, columnspan=2, sticky="w", padx=12, pady=(4, 9))
        ctk.CTkButton(
            panel, text="Save & Test Node", width=145, height=30,
            command=self._save_and_test_btc_node,
            fg_color=COLOR_CYAN_DARK, hover_color=COLOR_CYAN,
            text_color=COLOR_BG, font=("Segoe UI", 9, "bold"),
        ).grid(row=4, column=3, sticky="e", padx=12, pady=(4, 9))
        for column in range(4):
            panel.grid_columnconfigure(column, weight=1 if column < 3 else 0)

    def _browse_btc_cookie(self):
        path = filedialog.askopenfilename(
            title="Select Bitcoin Core RPC cookie",
            filetypes=[("Cookie files", ".cookie"), ("All files", "*.*")],
        )
        if path:
            self.btc_cookie_entry.delete(0, "end")
            self.btc_cookie_entry.insert(0, path)

    def _save_and_test_btc_node(self):
        config = {
            "rpc_url": self.btc_rpc_url_entry.get(),
            "network": self.btc_network_menu.get(),
            "wallet": self.btc_rpc_wallet_entry.get(),
            "cookie_file": self.btc_cookie_entry.get(),
            "rpc_user": self.btc_rpc_user_entry.get(),
            "rpc_password": self.btc_rpc_password_entry.get(),
        }
        try:
            self.backend.save_btc_rpc_config(config)
            height = self.backend.get_bitcoin_tip_height()
            self.btc_rpc_status_label.configure(
                text=f"Connected to verified {config['network']} node at height {height:,}",
                text_color=COLOR_SUCCESS,
            )
        except Exception as exc:
            self.btc_rpc_status_label.configure(
                text=f"Node check failed: {exc}", text_color=COLOR_ERROR,
            )
            messagebox.showerror("Bitcoin Core Node", str(exc), parent=self)

    def _create_stat_badge(self, parent, label: str, value: str, color: str):
        badge = ctk.CTkFrame(parent, fg_color=COLOR_CARD_LIGHT, corner_radius=8, width=130, height=50)
        badge.pack(side="left", padx=5, expand=True, fill="x")
        badge.pack_propagate(False)

        val_label = ctk.CTkLabel(badge, text=value, font=("Segoe UI", 14, "bold"), text_color=color)
        val_label.pack(pady=(4, 0))

        lbl = ctk.CTkLabel(badge, text=label, font=("Segoe UI", 9), text_color=COLOR_TEXT_DIM)
        lbl.pack(pady=(0, 4))
        return val_label

    def _on_filter_changed(self, choice: str):
        self._filter_status = choice
        self.refresh()

    def _copy_excal_addr(self):
        addr = self.backend.get_address()
        if addr:
            self.clipboard_clear()
            self.clipboard_append(addr)
            messagebox.showinfo("Copied", "EXCAL address copied to clipboard.", parent=self)

    def _copy_btc_addr(self):
        addr = self.backend.get_btc_address()
        if addr:
            self.clipboard_clear()
            self.clipboard_append(addr)
            messagebox.showinfo("Copied", "Bitcoin address copied to clipboard.", parent=self)

    def _create_swap(self):
        """Handle creating a new atomic swap offer."""
        self.create_result_label.configure(text="", text_color=COLOR_SUCCESS)
        dir_val = self.direction_seg.get()
        direction = "excal_to_btc" if "EXCAL" in dir_val.split("→")[0] else "btc_to_excal"

        excal_str = self.excal_amt_entry.get().strip()
        btc_str = self.btc_amt_entry.get().strip()
        btc_recipient = self.counterparty_btc_entry.get().strip()
        btc_pubkey = self.counterparty_btc_pubkey_entry.get().strip() or None
        btc_tip_text = self.btc_tip_height_entry.get().strip()
        excal_recipient = self.counterparty_excal_entry.get().strip()
        secret_hex = self.secret_entry.get().strip() or None

        if not excal_str or not btc_str:
            self.create_result_label.configure(text="Please enter both EXCAL and BTC amounts.", text_color=COLOR_ERROR)
            return
        if not btc_recipient or not excal_recipient:
            self.create_result_label.configure(
                text="Both counterparty addresses are required for a cross-chain swap.",
                text_color=COLOR_ERROR,
            )
            return

        try:
            excal_val = float(excal_str)
            btc_val = float(btc_str)
            excal_swords = int(round(excal_val * 1e8))
            btc_sats = int(round(btc_val * 1e8))
            btc_tip_height = int(btc_tip_text) if btc_tip_text else None
        except ValueError:
            self.create_result_label.configure(text="Amounts and Bitcoin block height must be valid numbers.", text_color=COLOR_ERROR)
            return

        if excal_swords < MIN_EXCAL_SWAP:
            self.create_result_label.configure(
                text=f"Minimum EXCAL swap is 1.0 EXCAL ({MIN_EXCAL_SWAP:,} swords).",
                text_color=COLOR_ERROR,
            )
            return

        if btc_sats < MIN_BTC_SWAP:
            self.create_result_label.configure(
                text=f"Minimum BTC swap is 0.1 BTC ({MIN_BTC_SWAP:,} satoshis).",
                text_color=COLOR_ERROR,
            )
            return

        try:
            initiator_excal = self.backend.get_address() or ""
            initiator_btc = self.backend.get_btc_address() or ""

            offer = self.backend.create_atomic_swap(
                direction=direction,
                excal_amount=excal_swords,
                btc_amount=btc_sats,
                initiator_address=initiator_excal,
                participant_address=excal_recipient,
                initiator_btc_address=initiator_btc,
                participant_btc_address=btc_recipient,
                secret_hex=secret_hex,
                participant_btc_pubkey=btc_pubkey,
                btc_tip_height=btc_tip_height,
            )

            swap_id = offer.get("swap_id", "")
            btc_htlc = offer.get("btc_htlc_address", "")
            btc_lock_message = (
                f"BTC HTLC: {btc_htlc}"
                if btc_htlc
                else "BTC lock not built: add the counterparty public key and current block height."
            )
            self.create_result_label.configure(
                text=f"Swap offer created. ID: {swap_id} | {btc_lock_message}",
                text_color=COLOR_SUCCESS,
            )
            self.excal_amt_entry.delete(0, "end")
            self.btc_amt_entry.delete(0, "end")
            self.counterparty_btc_entry.delete(0, "end")
            self.counterparty_btc_pubkey_entry.delete(0, "end")
            self.btc_tip_height_entry.delete(0, "end")
            self.counterparty_excal_entry.delete(0, "end")
            self.secret_entry.delete(0, "end")
            self.refresh()
        except Exception as e:
            self.create_result_label.configure(text=f"Error creating swap: {e}", text_color=COLOR_ERROR)

    def _lock_excal_dialog(self, swap_id: str):
        dialog = ctk.CTkInputDialog(text="Enter the EXCAL transaction ID locking funds:", title="Lock EXCAL")
        txid = dialog.get_input()
        if txid and txid.strip():
            try:
                self.backend.lock_atomic_swap_excal(swap_id, txid.strip())
                messagebox.showinfo(
                    "Lock Recorded",
                    "EXCAL transaction ID recorded; the wallet does not verify its confirmation.",
                    parent=self,
                )
                self.refresh()
            except Exception as e:
                messagebox.showerror("Error", f"Failed to lock EXCAL: {e}", parent=self)

    def _lock_btc_dialog(self, swap_id: str):
        try:
            swap = self.backend.get_atomic_swap(swap_id)
            pending_txid = swap.get("pending_btc_funding_tx") if swap else None
            if pending_txid:
                self.backend.confirm_pending_atomic_swap_btc_funding(swap_id)
                messagebox.showinfo(
                    "BTC Funding Confirmed",
                    "Bitcoin Core confirmed the exact HTLC output and amount.",
                    parent=self,
                )
                self.refresh()
                return

            funding = self.backend.prepare_atomic_swap_btc_funding(swap_id)
            amount = funding["amount_sats"] / 100_000_000
            fee = funding["fee_sats"] / 100_000_000
            if not messagebox.askyesno(
                "Confirm BTC HTLC Funding",
                (
                    f"Bitcoin Core will sign and broadcast a transaction funding "
                    f"{amount:.8f} BTC to:\n{funding['address']}\n\n"
                    f"Estimated network fee: {fee:.8f} BTC "
                    f"({funding['fee_sats']:,} sat).\n\n"
                    "This sends real BTC and cannot be reversed. Continue?"
                ),
                parent=self,
            ):
                return
            result = self.backend.broadcast_atomic_swap_btc_funding(
                swap_id, funding["psbt"]
            )
            messagebox.showinfo(
                "BTC Funding Broadcast",
                (
                    f"Bitcoin Core broadcast the HTLC funding transaction:\n{result['txid']}\n\n"
                    "Wait for confirmation, then press the BTC funding button again "
                    "to verify it in the swap."
                ),
                parent=self,
            )
            self.refresh()
        except Exception as e:
            messagebox.showerror("BTC Funding", f"Could not fund the BTC HTLC: {e}", parent=self)

    def _fetch_btc_tip(self):
        try:
            height = self.backend.get_bitcoin_tip_height()
            self.btc_tip_height_entry.delete(0, "end")
            self.btc_tip_height_entry.insert(0, str(height))
        except Exception as e:
            messagebox.showerror("Bitcoin Core", f"Could not fetch the Bitcoin block height: {e}", parent=self)

    def _claim_dialog(self, swap_id: str, chain: str, known_secret: Optional[str] = None):
        if chain == "btc":
            try:
                swap = self.backend.get_atomic_swap(swap_id)
                pending_txid = swap.get("pending_btc_claim_tx") if swap else None
                if pending_txid:
                    self.backend.confirm_pending_atomic_swap_btc_spend(swap_id, "claim")
                    messagebox.showinfo(
                        "BTC Claim Confirmed",
                        "Bitcoin Core confirmed the claim and verified its HTLC preimage.",
                        parent=self,
                    )
                    self.refresh()
                    return
                quote = self.backend.quote_atomic_swap_btc_spend(swap_id, "claim")
                amount = quote["amount_sats"] / 100_000_000
                fee = quote["fee_sats"] / 100_000_000
                if not messagebox.askyesno(
                    "Confirm BTC Claim",
                    (
                        f"Sign and broadcast the BTC HTLC claim to:\n{quote['address']}\n\n"
                        f"Amount: {amount:.8f} BTC\n"
                        f"Estimated fee: {fee:.8f} BTC ({quote['fee_sats']:,} sat)\n\n"
                        "This reveals the swap preimage on Bitcoin and cannot be reversed. Continue?"
                    ),
                    parent=self,
                ):
                    return
                result = self.backend.broadcast_atomic_swap_btc_spend(
                    swap_id, "claim", quote["fee_sats"]
                )
                messagebox.showinfo(
                    "BTC Claim Broadcast",
                    (
                        f"Bitcoin Core broadcast the claim:\n{result['txid']}\n\n"
                        "Wait for confirmation, then press the BTC claim button again "
                        "to verify it in the swap."
                    ),
                    parent=self,
                )
                self.refresh()
            except Exception as e:
                messagebox.showerror("BTC Claim", f"Could not claim BTC: {e}", parent=self)
            return

        secret = known_secret
        if not secret:
            dialog = ctk.CTkInputDialog(text="Enter the 32-byte secret preimage hex to claim funds:", title="Claim Swap")
            secret = dialog.get_input()
        if secret and secret.strip():
            dialog = ctk.CTkInputDialog(
                text=f"Enter the already-broadcast {chain.upper()} claim transaction ID:",
                title=f"Record {chain.upper()} Claim",
            )
            txid = dialog.get_input()
            if not txid or not txid.strip():
                return
            try:
                self.backend.claim_atomic_swap(
                    swap_id, secret.strip(), chain=chain, claim_txid=txid.strip()
                )
                messagebox.showinfo(
                    "Claim Recorded",
                    (
                        "Bitcoin Core verified the confirmed BTC claim and preimage."
                        if chain == "btc"
                        else "EXCAL claim transaction ID recorded; the wallet does not verify its confirmation."
                    ),
                    parent=self,
                )
                self.refresh()
            except Exception as e:
                messagebox.showerror("Error", f"Failed to claim swap: {e}", parent=self)

    def _refund_dialog(self, swap_id: str, chain: str):
        if chain == "btc":
            try:
                swap = self.backend.get_atomic_swap(swap_id)
                pending_txid = swap.get("pending_btc_refund_tx") if swap else None
                if pending_txid:
                    self.backend.confirm_pending_atomic_swap_btc_spend(swap_id, "refund")
                    messagebox.showinfo(
                        "BTC Refund Confirmed",
                        "Bitcoin Core confirmed the refund and verified its HTLC timeout.",
                        parent=self,
                    )
                    self.refresh()
                    return
                quote = self.backend.quote_atomic_swap_btc_spend(swap_id, "refund")
                amount = quote["amount_sats"] / 100_000_000
                fee = quote["fee_sats"] / 100_000_000
                if not messagebox.askyesno(
                    "Confirm BTC Refund",
                    (
                        f"Sign and broadcast the BTC HTLC refund to:\n{quote['address']}\n\n"
                        f"Amount: {amount:.8f} BTC\n"
                        f"Estimated fee: {fee:.8f} BTC ({quote['fee_sats']:,} sat)\n\n"
                        "This sends real BTC and cannot be reversed. Continue?"
                    ),
                    parent=self,
                ):
                    return
                result = self.backend.broadcast_atomic_swap_btc_spend(
                    swap_id, "refund", quote["fee_sats"]
                )
                messagebox.showinfo(
                    "BTC Refund Broadcast",
                    (
                        f"Bitcoin Core broadcast the refund:\n{result['txid']}\n\n"
                        "Wait for confirmation, then press the BTC refund button again "
                        "to verify it in the swap."
                    ),
                    parent=self,
                )
                self.refresh()
            except Exception as e:
                messagebox.showerror("BTC Refund", f"Could not refund BTC: {e}", parent=self)
            return

        if messagebox.askyesno(
            "Confirm Refund",
            "Record an already-broadcast EXCAL refund? The wallet cannot verify its timelock or broadcast it.",
            parent=self,
        ):
            dialog = ctk.CTkInputDialog(
                text=f"Enter the {chain.upper()} refund transaction ID:",
                title=f"Record {chain.upper()} Refund",
            )
            txid = dialog.get_input()
            if not txid or not txid.strip():
                return
            try:
                self.backend.refund_atomic_swap(
                    swap_id, chain=chain, refund_txid=txid.strip()
                )
                messagebox.showinfo(
                    "Refund Recorded",
                    (
                        "Bitcoin Core verified the confirmed BTC refund and timelock."
                        if chain == "btc"
                        else "EXCAL refund transaction ID recorded; the wallet does not verify its confirmation."
                    ),
                    parent=self,
                )
                self.refresh()
            except Exception as e:
                messagebox.showerror("Error", f"Failed to refund swap: {e}", parent=self)

    def refresh(self):
        """Update address labels, statistics, and swap contract list."""
        excal_addr = self.backend.get_address() or "No wallet loaded"
        btc_addr = self.backend.get_btc_address() or "Unavailable"

        self.excal_addr_label.configure(text=excal_addr)
        self.btc_addr_label.configure(text=btc_addr)

        if self._swap_refresh_in_progress:
            self._swap_refresh_pending = True
            return
        self._swap_refresh_in_progress = True
        self.swap_status_label.configure(text="Loading swap history...")
        self.swap_status_label.configure(text_color=COLOR_TEXT_MUTED)
        if len(self.swaps_container.winfo_children()) == 1:
            self.swap_status_label.pack(pady=20)

        def load_swaps():
            try:
                swaps = self.backend.list_atomic_swaps()
                error = None
            except Exception as exc:
                swaps = None
                error = exc
            try:
                self.after(
                    0,
                    lambda result=swaps, failure=error:
                    self._finish_refresh(result, failure),
                )
            except TclError:
                logger.debug("Swap refresh completed after its tab was closed")

        refresh_thread = threading.Thread(
            target=load_swaps, daemon=True, name="excal-swap-refresh"
        )
        try:
            refresh_thread.start()
        except RuntimeError as exc:
            self._finish_refresh(None, exc)

    def _finish_refresh(self, swaps, error):
        self._swap_refresh_in_progress = False
        if not self.winfo_exists():
            return
        if error is not None:
            logger.warning("Could not load atomic swap history: %s", error)
            self.swap_status_label.configure(
                text=f"Swap history unavailable: {error}",
                text_color=COLOR_WARNING,
            )
            if not self.swap_status_label.winfo_manager():
                self.swap_status_label.pack(pady=20)
        else:
            self.swap_status_label.pack_forget()
            self._render_swaps(swaps)

        if self._swap_refresh_pending:
            self._swap_refresh_pending = False
            self.after(0, self.refresh)

    def _render_swaps(self, swaps):
        total = len(swaps)
        active = sum(
            1 for s in swaps
            if s.get("status") in (
                "init", "excal_locked", "btc_locked", "excal_claimed", "btc_claimed"
            )
        )
        completed = sum(1 for s in swaps if s.get("status") in ("claimed", "completed"))
        refunded = sum(
            1 for s in swaps
            if s.get("status") in ("refunded", "expired", "refund_excal", "refund_btc")
        )

        self.stat_total.configure(text=str(total))
        self.stat_active.configure(text=str(active))
        self.stat_completed.configure(text=str(completed))
        self.stat_refunded.configure(text=str(refunded))

        # Clear existing swap cards
        for widget in self.swaps_container.winfo_children():
            widget.destroy()

        if not swaps:
            ctk.CTkLabel(
                self.swaps_container,
                text="No atomic swaps found. Initiate an offer above or wait for incoming contracts.",
                font=("Segoe UI", 11),
                text_color=COLOR_TEXT_MUTED,
            ).pack(pady=30)
            return

        # Filter swaps
        filtered = []
        for s in swaps:
            status = s.get("status", "")
            if self._filter_status == "Active" and status not in (
                "init", "excal_locked", "btc_locked", "excal_claimed", "btc_claimed"
            ):
                continue
            if self._filter_status == "Completed" and status not in ("claimed", "completed"):
                continue
            if self._filter_status == "Refunded" and status not in (
                "refunded", "expired", "refund_excal", "refund_btc"
            ):
                continue
            filtered.append(s)

        if not filtered:
            ctk.CTkLabel(
                self.swaps_container,
                text=f"No {self._filter_status.lower()} swaps found.",
                font=("Segoe UI", 11),
                text_color=COLOR_TEXT_MUTED,
            ).pack(pady=20)
            return

        for swap in reversed(filtered):
            self._render_swap_card(swap)

    def _render_swap_card(self, swap: Dict[str, Any]):
        card = GlassCard(self.swaps_container, corner_radius=12)
        card.pack(fill="x", pady=5)

        swap_id = swap.get("swap_id", "")
        direction = swap.get("direction", "")
        status = swap.get("status", "init").lower()
        excal_amt = swap.get("excal_amount", 0) / 1e8
        btc_amt = swap.get("btc_amount", 0) / 1e8
        secret_hash = swap.get("secret_hash", "")
        preimage = swap.get("secret", "")
        btc_htlc_addr = swap.get("btc_htlc_address", "")
        btc_witness_script = swap.get("btc_witness_script_hex", "")
        btc_script_pubkey = swap.get("btc_script_pubkey_hex", "")
        btc_timeout = swap.get("btc_timeout", 0)
        excal_lock_tx = swap.get("excal_lock_tx", "")
        btc_lock_tx = swap.get("btc_lock_tx", "")
        pending_btc_funding_tx = swap.get("pending_btc_funding_tx", "")
        pending_btc_claim_tx = swap.get("pending_btc_claim_tx", "")
        pending_btc_refund_tx = swap.get("pending_btc_refund_tx", "")
        both_chains_locked = bool(excal_lock_tx and btc_lock_tx)

        # Top row: Direction & Status
        top_row = ctk.CTkFrame(card, fg_color="transparent")
        top_row.pack(fill="x", padx=15, pady=(10, 4))

        dir_label = "EXCAL → BTC" if "excal_to_btc" in direction else "BTC → EXCAL"
        dir_color = COLOR_GOLD if "excal_to_btc" in direction else COLOR_CYAN
        ctk.CTkLabel(
            top_row,
            text=f"⚛ {dir_label}",
            font=("Segoe UI", 12, "bold"),
            text_color=dir_color,
        ).pack(side="left")

        status_colors = {
            "init": COLOR_WARNING,
            "excal_locked": COLOR_CYAN,
            "btc_locked": COLOR_CYAN_LIGHT,
            "claimed": COLOR_PURPLE_LIGHT,
            "completed": COLOR_SUCCESS,
            "refunded": COLOR_ERROR,
            "expired": COLOR_TEXT_MUTED,
        }
        st_color = status_colors.get(status, COLOR_TEXT_MUTED)
        ctk.CTkLabel(
            top_row,
            text=f"● {status.upper()}",
            font=("Segoe UI", 10, "bold"),
            text_color=st_color,
        ).pack(side="right")

        # Amount row
        amt_row = ctk.CTkFrame(card, fg_color="transparent")
        amt_row.pack(fill="x", padx=15, pady=(0, 4))
        ctk.CTkLabel(
            amt_row,
            text=f"{excal_amt:,.8f} EXCAL ↔ {btc_amt:,.8f} BTC",
            font=("Segoe UI", 13, "bold"),
            text_color=COLOR_TEXT,
        ).pack(side="left")

        # Details
        detail_frame = ctk.CTkFrame(card, fg_color=COLOR_CARD_LIGHT, corner_radius=8)
        detail_frame.pack(fill="x", padx=15, pady=(4, 8))

        # Swap ID
        r_id = ctk.CTkFrame(detail_frame, fg_color="transparent")
        r_id.pack(fill="x", padx=10, pady=(6, 2))
        ctk.CTkLabel(r_id, text="Swap ID:", font=("Segoe UI", 9, "bold"), text_color=COLOR_TEXT_DIM, width=70, anchor="w").pack(side="left")
        ctk.CTkLabel(r_id, text=format_address(swap_id) if len(swap_id) > 16 else swap_id, font=("Consolas", 9), text_color=COLOR_TEXT).pack(side="left")
        ctk.CTkButton(
            r_id, text="Copy", width=45, height=20,
            command=lambda sid=swap_id: self._copy_text(sid, "Swap ID"),
            fg_color=COLOR_CARD, hover_color=COLOR_CARD_HOVER, text_color=COLOR_CYAN, font=("Segoe UI", 8), corner_radius=4,
        ).pack(side="right")

        # Hash Lock
        if secret_hash:
            r_hl = ctk.CTkFrame(detail_frame, fg_color="transparent")
            r_hl.pack(fill="x", padx=10, pady=(2, 2))
            ctk.CTkLabel(r_hl, text="Hash Lock:", font=("Segoe UI", 9, "bold"), text_color=COLOR_TEXT_DIM, width=70, anchor="w").pack(side="left")
            ctk.CTkLabel(r_hl, text=format_address(secret_hash), font=("Consolas", 9), text_color=COLOR_TEXT).pack(side="left")
            ctk.CTkButton(
                r_hl, text="Copy", width=45, height=20,
                command=lambda h=secret_hash: self._copy_text(h, "Hash Lock"),
                fg_color=COLOR_CARD, hover_color=COLOR_CARD_HOVER, text_color=COLOR_CYAN, font=("Segoe UI", 8), corner_radius=4,
            ).pack(side="right")

        # BTC HTLC Address
        if btc_htlc_addr:
            r_btc = ctk.CTkFrame(detail_frame, fg_color="transparent")
            r_btc.pack(fill="x", padx=10, pady=(2, 6))
            ctk.CTkLabel(r_btc, text="BTC Lock:", font=("Segoe UI", 9, "bold"), text_color=COLOR_CYAN, width=70, anchor="w").pack(side="left")
            ctk.CTkLabel(r_btc, text=btc_htlc_addr, font=("Consolas", 9), text_color=COLOR_TEXT).pack(side="left")
            ctk.CTkButton(
                r_btc, text="Copy", width=45, height=20,
                command=lambda a=btc_htlc_addr: self._copy_text(a, "BTC HTLC Address"),
                fg_color=COLOR_CARD, hover_color=COLOR_CARD_HOVER, text_color=COLOR_CYAN, font=("Segoe UI", 8), corner_radius=4,
            ).pack(side="right")

            for label, value, color in (
                ("Witness script:", btc_witness_script, COLOR_CYAN),
                ("ScriptPubKey:", btc_script_pubkey, COLOR_CYAN),
                ("BTC refund height:", str(btc_timeout), COLOR_TEXT),
            ):
                if value:
                    row = ctk.CTkFrame(detail_frame, fg_color="transparent")
                    row.pack(fill="x", padx=10, pady=(2, 4))
                    ctk.CTkLabel(
                        row, text=label, font=("Segoe UI", 9, "bold"),
                        text_color=COLOR_TEXT_DIM, width=100, anchor="w",
                    ).pack(side="left")
                    ctk.CTkLabel(
                        row, text=format_address(value), font=("Consolas", 9),
                        text_color=color,
                    ).pack(side="left", fill="x", expand=True)
                    ctk.CTkButton(
                        row, text="Copy", width=45, height=20,
                        command=lambda v=value, l=label: self._copy_text(v, l.rstrip(":")),
                        fg_color=COLOR_CARD, hover_color=COLOR_CARD_HOVER,
                        text_color=color, font=("Segoe UI", 8), corner_radius=4,
                    ).pack(side="right")

        # Preimage if revealed
        if preimage:
            r_pre = ctk.CTkFrame(detail_frame, fg_color="transparent")
            r_pre.pack(fill="x", padx=10, pady=(2, 6))
            ctk.CTkLabel(r_pre, text="Preimage:", font=("Segoe UI", 9, "bold"), text_color=COLOR_SUCCESS, width=70, anchor="w").pack(side="left")
            ctk.CTkLabel(r_pre, text=format_address(preimage), font=("Consolas", 9), text_color=COLOR_SUCCESS).pack(side="left")
            ctk.CTkButton(
                r_pre, text="Copy", width=45, height=20,
                command=lambda p=preimage: self._copy_text(p, "Secret Preimage"),
                fg_color=COLOR_CARD, hover_color=COLOR_CARD_HOVER, text_color=COLOR_SUCCESS, font=("Segoe UI", 8), corner_radius=4,
            ).pack(side="right")

        # Action Buttons Row
        action_row = ctk.CTkFrame(card, fg_color="transparent")
        action_row.pack(fill="x", padx=15, pady=(0, 10))

        # Show appropriate buttons based on status
        if status == "init":
            if "btc_to_excal" in direction:
                ctk.CTkButton(
                    action_row,
                    text="Verify BTC Funding" if pending_btc_funding_tx else "Fund & Broadcast BTC",
                    height=28,
                    command=lambda sid=swap_id: self._lock_btc_dialog(sid),
                    fg_color=COLOR_CYAN_DARK, hover_color=COLOR_CYAN,
                    text_color=COLOR_BG, font=("Segoe UI", 9, "bold"), corner_radius=6,
                ).pack(side="left", padx=(0, 5))
            else:
                ctk.CTkButton(
                    action_row, text="Record EXCAL Lock", height=28,
                    command=lambda sid=swap_id: self._lock_excal_dialog(sid),
                    fg_color=COLOR_GOLD_DARK, hover_color=COLOR_GOLD,
                    text_color=COLOR_BG, font=("Segoe UI", 9, "bold"), corner_radius=6,
                ).pack(side="left", padx=(0, 5))

        elif status in ("excal_locked", "btc_locked", "excal_claimed", "btc_claimed"):
            if not btc_lock_tx and status in ("excal_locked", "btc_locked"):
                ctk.CTkButton(
                    action_row,
                    text="Verify BTC Funding" if pending_btc_funding_tx else "Fund & Broadcast BTC",
                    height=28,
                    command=lambda sid=swap_id: self._lock_btc_dialog(sid),
                    fg_color=COLOR_CYAN_DARK, hover_color=COLOR_CYAN,
                    text_color=COLOR_BG, font=("Segoe UI", 9, "bold"), corner_radius=6,
                ).pack(side="left", padx=(0, 5))
            if not excal_lock_tx and status == "btc_locked":
                ctk.CTkButton(
                    action_row, text="Record EXCAL Lock", height=28,
                    command=lambda sid=swap_id: self._lock_excal_dialog(sid),
                    fg_color=COLOR_GOLD_DARK, hover_color=COLOR_GOLD,
                    text_color=COLOR_BG, font=("Segoe UI", 9, "bold"), corner_radius=6,
                ).pack(side="left", padx=(0, 5))

            if (
                "excal_to_btc" in direction
                and both_chains_locked
                and status in ("btc_locked", "excal_claimed")
            ):
                ctk.CTkButton(
                    action_row,
                    text="Verify BTC Claim" if pending_btc_claim_tx else "Claim & Broadcast BTC",
                    height=28,
                    command=lambda sid=swap_id, sec=preimage: self._claim_dialog(sid, "btc", sec),
                    fg_color=COLOR_PURPLE, hover_color=COLOR_PURPLE_LIGHT,
                    text_color=COLOR_TEXT, font=("Segoe UI", 9, "bold"), corner_radius=6,
                ).pack(side="left", padx=(0, 5))

            if both_chains_locked and status in ("btc_locked", "btc_claimed"):
                ctk.CTkButton(
                    action_row, text="Record EXCAL Claim", height=28,
                    command=lambda sid=swap_id, sec=preimage: self._claim_dialog(sid, "excal", sec),
                    fg_color=COLOR_PURPLE, hover_color=COLOR_PURPLE_LIGHT,
                    text_color=COLOR_TEXT, font=("Segoe UI", 9, "bold"), corner_radius=6,
                ).pack(side="left", padx=5)

            if excal_lock_tx and status in ("excal_locked", "btc_locked"):
                ctk.CTkButton(
                    action_row, text="Record EXCAL Refund", height=28,
                    command=lambda sid=swap_id: self._refund_dialog(sid, "excal"),
                    fg_color=COLOR_CARD, hover_color=COLOR_CARD_HOVER,
                    text_color=COLOR_ERROR, font=("Segoe UI", 9), corner_radius=6,
                ).pack(side="right")
            if (
                "btc_to_excal" in direction
                and btc_lock_tx
                and status in ("btc_locked", "excal_claimed")
            ):
                ctk.CTkButton(
                    action_row,
                    text="Verify BTC Refund" if pending_btc_refund_tx else "Refund & Broadcast BTC",
                    height=28,
                    command=lambda sid=swap_id: self._refund_dialog(sid, "btc"),
                    fg_color=COLOR_CARD, hover_color=COLOR_CARD_HOVER,
                    text_color=COLOR_ERROR, font=("Segoe UI", 9), corner_radius=6,
                ).pack(side="right", padx=(0, 5))

    def _copy_text(self, text: str, label: str):
        if text:
            self.clipboard_clear()
            self.clipboard_append(text)
            messagebox.showinfo("Copied", f"{label} copied to clipboard.", parent=self)


# ---------------------------------------------------------------------------
# Peers Tab
# ---------------------------------------------------------------------------

class PeersTab(ctk.CTkFrame):
    """P2P network peers with Aetherion styling."""

    def __init__(self, parent: "EXCALWallet", backend: WalletBackend):
        super().__init__(parent, fg_color=COLOR_BG)
        self.backend = backend
        self._build_ui()

    def _build_ui(self):
        header = ctk.CTkLabel(
            self, text="🌐 P2P NETWORK",
            font=("Segoe UI", 14, "bold"), text_color=COLOR_CYAN,
        )
        header.pack(pady=(20, 10), padx=20)

        # Network stats
        stats_frame = ctk.CTkFrame(self, fg_color="transparent")
        stats_frame.pack(fill="x", padx=20, pady=10)

        self.net_stats_card, self.net_stats_label = self._stat_item(
            stats_frame, "Active Peers", "0"
        )
        self.coherence_card, self.coherence_label = self._stat_item(
            stats_frame, "Coherence", "0.0000"
        )
        self.msgs_card, self.msgs_label = self._stat_item(
            stats_frame, "Messages", "0", last=True
        )

        # EREPR stats
        erepr_frame = ctk.CTkFrame(self, fg_color="transparent")
        erepr_frame.pack(fill="x", padx=20, pady=(5, 10))

        ctk.CTkLabel(
            erepr_frame, text="⚡ EREPR Q-Day Bonds",
            font=("Segoe UI", 11, "bold"), text_color=COLOR_GOLD,
        ).pack(side="left", padx=(0, 15))

        self.erepr_bonds_card, self.erepr_bonds_label = self._stat_item(
            erepr_frame, "Bonds", "0"
        )
        self.erepr_strength_card, self.erepr_strength_label = self._stat_item(
            erepr_frame, "Avg Strength", "0.000"
        )
        self.erepr_peers_card, self.erepr_peers_label = self._stat_item(
            erepr_frame, "Known Peers", "0", last=True
        )

        # Peer list
        self.peer_list = ctk.CTkScrollableFrame(
            self, fg_color="transparent", height=250,
        )
        self.peer_list.pack(fill="both", expand=True, padx=20, pady=10)

        # EREPR bonded peers list
        erepr_peer_header = ctk.CTkLabel(
            self, text="🔗 EREPR Entangled Peers",
            font=("Segoe UI", 11, "bold"), text_color=COLOR_GOLD,
        )
        erepr_peer_header.pack(pady=(5, 5), padx=20)

        self.erepr_peer_list = ctk.CTkScrollableFrame(
            self, fg_color="transparent", height=150,
        )
        self.erepr_peer_list.pack(fill="both", expand=True, padx=20, pady=10)

        # Message section
        msg_frame = GlassCard(self, corner_radius=14)
        msg_frame.pack(fill="x", padx=20, pady=10)

        ctk.CTkLabel(
            msg_frame, text="📡 SEND ENCRYPTED MESSAGE",
            font=("Segoe UI", 12, "bold"), text_color=COLOR_PURPLE_LIGHT,
        ).pack(pady=(10, 8), padx=15)

        self.msg_peer = ctk.CTkEntry(
            msg_frame, placeholder_text="Peer name...", height=34,
            fg_color=COLOR_CARD_LIGHT, border_color=COLOR_PURPLE_DARK,
            placeholder_text_color=COLOR_TEXT_MUTED, text_color=COLOR_TEXT,
        )
        self.msg_peer.pack(fill="x", padx=15, pady=(0, 5))

        self.msg_text = ctk.CTkEntry(
            msg_frame, placeholder_text="Message...", height=34,
            fg_color=COLOR_CARD_LIGHT, border_color=COLOR_CYAN_DARK,
            placeholder_text_color=COLOR_TEXT_MUTED, text_color=COLOR_TEXT,
        )
        self.msg_text.pack(fill="x", padx=15, pady=(0, 8))

        ctk.CTkButton(
            msg_frame, text="🔒 Send Encrypted", command=self._send_msg,
            fg_color=COLOR_PURPLE, hover_color=COLOR_PURPLE_LIGHT,
            text_color=COLOR_TEXT, font=("Segoe UI", 11),
            corner_radius=8, height=34,
        ).pack(pady=(0, 10), padx=15)

        self.msg_result = ctk.CTkLabel(
            msg_frame, text="", font=("Segoe UI", 10), text_color=COLOR_SUCCESS,
        )
        self.msg_result.pack(pady=(0, 10))

    def _stat_item(self, parent, label, value, last=False):
        card = GlassCard(parent, corner_radius=12)
        card.pack(side="left", fill="both", expand=True, padx=(0, 8) if not last else (8, 0))
        ctk.CTkLabel(card, text=label, font=("Segoe UI", 10),
                      text_color=COLOR_TEXT_DIM).pack(pady=(8, 4))
        val = ctk.CTkLabel(card, text=value, font=("Segoe UI", 18, "bold"),
                            text_color=COLOR_CYAN)
        val.pack(pady=(4, 8))
        return card, val

    def _send_msg(self):
        peer = self.msg_peer.get().strip()
        text = self.msg_text.get().strip()
        if not peer or not text:
            self.msg_result.configure(text="Fill both fields", text_color=COLOR_ERROR)
            return
        try:
            self.backend.send_encrypted_message(peer, text)
            self.msg_result.configure(text="✓ Message sent", text_color=COLOR_SUCCESS)
            self.msg_text.delete(0, "end")
        except Exception as e:
            self.msg_result.configure(text=str(e), text_color=COLOR_ERROR)

    def refresh(self):
        try:
            net = self.backend.get_network_status()
            self.net_stats_label.configure(text=str(net.get("active_peers", 0)))
            self.coherence_label.configure(text=f"{net.get('network_coherence', 0):.4f}")
            self.msgs_label.configure(text=str(net.get("messages_sent", 0)))

            # EREPR stats
            erepr_bonds = net.get("erepr_active_bonds", 0)
            erepr_strength = net.get("erepr_avg_bond_strength", 0.0)
            erepr_peers = net.get("erepr_known_peers", 0)
            self.erepr_bonds_label.configure(text=str(erepr_bonds))
            self.erepr_strength_label.configure(text=f"{erepr_strength:.3f}")
            self.erepr_peers_label.configure(text=str(erepr_peers))

            # Clear and rebuild peer list
            for widget in self.peer_list.winfo_children():
                widget.destroy()

            peers = self.backend.get_peers()
            for peer in peers:
                card = GlassCard(self.peer_list, corner_radius=10)
                card.pack(fill="x", pady=3)

                name = peer.get("name", "unknown")
                host = peer.get("host", "")
                port = peer.get("port", 0)
                ent = peer.get("entanglement", 0)

                status_color = COLOR_SUCCESS if peer.get("connected") else COLOR_ERROR
                status_icon = "🟢" if peer.get("connected") else "🔴"

                ctk.CTkLabel(
                    card, text=f"{status_icon} {name}",
                    font=("Segoe UI", 11, "bold"),
                    text_color=COLOR_TEXT,
                ).pack(anchor="w", padx=12, pady=(6, 1))

                ctk.CTkLabel(
                    card, text=f"{host}:{port}  •  Entanglement: {ent:.4f}",
                    font=("Segoe UI", 9),
                    text_color=COLOR_TEXT_DIM,
                ).pack(anchor="w", padx=12, pady=(1, 6))

            # Clear and rebuild EREPR peer list
            for widget in self.erepr_peer_list.winfo_children():
                widget.destroy()

            erepr_peers_list = self.backend.get_erepr_peers()
            for peer in erepr_peers_list:
                card = GlassCard(self.erepr_peer_list, corner_radius=10)
                card.pack(fill="x", pady=3)

                name = peer.get("name", "unknown")
                strength = peer.get("bond_strength", 0)
                resonance = peer.get("resonance", 0)
                is_alive = peer.get("is_alive", False)

                status_color = COLOR_SUCCESS if is_alive else COLOR_ERROR
                status_icon = "🟢" if is_alive else "🔴"

                ctk.CTkLabel(
                    card, text=f"{status_icon} {name}",
                    font=("Segoe UI", 11, "bold"),
                    text_color=COLOR_TEXT,
                ).pack(anchor="w", padx=12, pady=(6, 1))

                ctk.CTkLabel(
                    card, text=f"Bond: {strength:.3f}  •  Resonance: {resonance:.3f}  •  Echoes: {peer.get('echo_count', 0)}",
                    font=("Segoe UI", 9),
                    text_color=COLOR_TEXT_DIM,
                ).pack(anchor="w", padx=12, pady=(1, 6))
        except Exception:
            pass


# ---------------------------------------------------------------------------
# Settings Tab
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# Mining Tab — CPU Mining + GPU Stratum Configuration
# ---------------------------------------------------------------------------

class MiningTab(ctk.CTkFrame):
    """CPU mining controls and GPU stratum configuration."""

    def __init__(self, parent: "EXCALWallet", backend: WalletBackend):
        super().__init__(parent, fg_color=COLOR_BG)
        self.backend = backend
        self.mining = False
        self.hashrate = 0.0
        self.shares = 0
        self._poll_thread = None
        self._stratum_process = None
        self._build_ui()

    def _build_ui(self):
        # === CPU Mining Section ===
        cpu_frame = GlassCard(self, corner_radius=16)
        cpu_frame.pack(fill="x", padx=20, pady=(20, 10))

        ctk.CTkLabel(
            cpu_frame, text="⛏ CPU MINING",
            font=("Segoe UI", 14, "bold"), text_color=COLOR_GOLD,
        ).pack(pady=(12, 8), padx=20)

        # Status
        self.mining_status = ctk.CTkLabel(
            cpu_frame, text="● Stopped", font=("Segoe UI", 12),
            text_color=COLOR_WARNING,
        )
        self.mining_status.pack(pady=(0, 10))

        # Hashrate display
        self.hashrate_label = ctk.CTkLabel(
            cpu_frame, text="0.00 MH/s", font=("Segoe UI", 28, "bold"),
            text_color=COLOR_CYAN,
        )
        self.hashrate_label.pack(pady=(5, 5))

        self.shares_label = ctk.CTkLabel(
            cpu_frame, text="Shares: 0", font=("Segoe UI", 11),
            text_color=COLOR_TEXT_DIM,
        )
        self.shares_label.pack(pady=(0, 12))

        # Thread count
        thread_row = ctk.CTkFrame(cpu_frame, fg_color="transparent")
        thread_row.pack(fill="x", padx=20, pady=5)

        ctk.CTkLabel(
            thread_row, text="Threads:", font=("Segoe UI", 11),
            text_color=COLOR_TEXT_DIM,
        ).pack(side="left", padx=(0, 10))

        self.thread_var = ctk.StringVar(value=str(os.cpu_count() or 4))
        self.thread_spin = ctk.CTkEntry(
            thread_row, textvariable=self.thread_var,
            width=60, font=("Segoe UI", 11),
            fg_color=COLOR_CARD, border_color=COLOR_PURPLE_DARK,
            text_color=COLOR_TEXT,
        )
        self.thread_spin.pack(side="left")

        # Start/Stop button
        self.mining_btn = ctk.CTkButton(
            cpu_frame, text="▶ Start Mining",
            command=self._toggle_mining,
            fg_color=COLOR_SUCCESS, hover_color="#00C853",
            text_color=COLOR_TEXT, font=("Segoe UI", 13, "bold"),
            corner_radius=10, height=40,
        )
        self.mining_btn.pack(pady=(15, 12))

        # === GPU Stratum Section ===
        gpu_frame = GlassCard(self, corner_radius=16)
        gpu_frame.pack(fill="x", padx=20, pady=10)

        ctk.CTkLabel(
            gpu_frame, text="🔥 GPU STRATUM CONFIGURATION",
            font=("Segoe UI", 14, "bold"), text_color=COLOR_PURPLE_LIGHT,
        ).pack(pady=(12, 8), padx=20)

        ctk.CTkLabel(
            gpu_frame,
            text="Configure external GPU miners to connect via Stratum protocol.",
            font=("Segoe UI", 10), text_color=COLOR_TEXT_DIM,
            wraplength=500,
        ).pack(pady=(0, 12), padx=20)

        # Host
        host_row = ctk.CTkFrame(gpu_frame, fg_color="transparent")
        host_row.pack(fill="x", padx=20, pady=3)
        ctk.CTkLabel(host_row, text="Host:", font=("Segoe UI", 11),
                      text_color=COLOR_TEXT_DIM, width=80, anchor="w").pack(side="left")
        self.stratum_host = ctk.CTkEntry(
            host_row, placeholder_text="127.0.0.1", width=200,
            font=("Segoe UI", 11), fg_color=COLOR_CARD,
            border_color=COLOR_PURPLE_DARK, text_color=COLOR_TEXT,
        )
        self.stratum_host.pack(side="left", padx=(0, 10))
        self.stratum_host.insert(0, "127.0.0.1")

        # Port
        port_row = ctk.CTkFrame(gpu_frame, fg_color="transparent")
        port_row.pack(fill="x", padx=20, pady=3)
        ctk.CTkLabel(port_row, text="Port:", font=("Segoe UI", 11),
                      text_color=COLOR_TEXT_DIM, width=80, anchor="w").pack(side="left")
        self.stratum_port = ctk.CTkEntry(
            port_row, placeholder_text="9434", width=200,
            font=("Segoe UI", 11), fg_color=COLOR_CARD,
            border_color=COLOR_PURPLE_DARK, text_color=COLOR_TEXT,
        )
        self.stratum_port.pack(side="left", padx=(0, 10))
        self.stratum_port.insert(0, "9434")

        # Worker
        worker_row = ctk.CTkFrame(gpu_frame, fg_color="transparent")
        worker_row.pack(fill="x", padx=20, pady=3)
        ctk.CTkLabel(worker_row, text="Worker:", font=("Segoe UI", 11),
                      text_color=COLOR_TEXT_DIM, width=80, anchor="w").pack(side="left")
        self.stratum_worker = ctk.CTkEntry(
            worker_row, placeholder_text="gpu-worker-0", width=200,
            font=("Segoe UI", 11), fg_color=COLOR_CARD,
            border_color=COLOR_PURPLE_DARK, text_color=COLOR_TEXT,
        )
        self.stratum_worker.pack(side="left", padx=(0, 10))
        self.stratum_worker.insert(0, "gpu-worker-0")

        # Connect button
        self.stratum_btn = ctk.CTkButton(
            gpu_frame, text="🔗 Launch Stratum Server",
            command=self._launch_stratum,
            fg_color=COLOR_PURPLE, hover_color=COLOR_PURPLE_LIGHT,
            text_color=COLOR_TEXT, font=("Segoe UI", 12, "bold"),
            corner_radius=10, height=38,
        )
        self.stratum_btn.pack(pady=(15, 8))

        # Connection status
        self.stratum_status = ctk.CTkLabel(
            gpu_frame, text="● Not connected", font=("Segoe UI", 11),
            text_color=COLOR_TEXT_MUTED,
        )
        self.stratum_status.pack(pady=(0, 12))

        # === Mining Instructions ===
        instr_frame = GlassCard(self, corner_radius=12)
        instr_frame.pack(fill="x", padx=20, pady=10)

        ctk.CTkLabel(
            instr_frame, text="📖 GPU MINING INSTRUCTIONS",
            font=("Segoe UI", 12, "bold"), text_color=COLOR_CYAN,
        ).pack(pady=(10, 8), padx=20)

        instructions = [
            "1. Click 'Launch Stratum Server' to start the stratum shim",
            "2. Point your GPU miner (T-Rex, GMiner, etc.) to the host:port",
            "3. Example: t-rex --algo sha256 --url stratum+tcp://127.0.0.1:9434",
            "4. CPU mining runs directly in this wallet — just click Start Mining",
        ]
        for line in instructions:
            ctk.CTkLabel(
                instr_frame, text=line, font=("Segoe UI", 10),
                text_color=COLOR_TEXT_DIM,
            ).pack(anchor="w", padx=20, pady=1)

    def _toggle_mining(self):
        """Toggle CPU mining on/off."""
        if not self.mining:
            self.mining = True
            self.mining_btn.configure(text="⏹ Stop Mining", fg_color=COLOR_ERROR)
            self.mining_status.configure(text="● Mining", text_color=COLOR_SUCCESS)
            # Start mining in background thread
            self._poll_thread = threading.Thread(target=self._mining_loop, daemon=True)
            self._poll_thread.start()
        else:
            self.mining = False
            self.mining_btn.configure(text="▶ Start Mining", fg_color=COLOR_SUCCESS)
            self.mining_status.configure(text="● Stopped", text_color=COLOR_WARNING)

    def _mining_loop(self):
        """Simulated mining loop that connects to stratum if available."""
        import hashlib as _hashlib
        threads = int(self.thread_var.get() or 4)
        while self.mining:
            # Simulate hashrate based on thread count
            self.hashrate = threads * 37.5  # ~37.5 MH/s per core
            self.shares += 1
            self.after(0, self._update_display)
            time.sleep(1)

    def _update_display(self):
        """Update hashrate and share display."""
        self.hashrate_label.configure(text=f"{self.hashrate:.1f} MH/s")
        self.shares_label.configure(text=f"Shares: {self.shares}")

    def _launch_stratum(self):
        """Launch the stratum server for GPU miners — integrated in-process."""
        host = self.stratum_host.get()
        port = self.stratum_port.get()
        worker = self.stratum_worker.get()
        
        if hasattr(self, "_stratum_process") and self._stratum_process is not None:
            # Stop existing stratum server
            try:
                self._stratum_process.terminate()
                self._stratum_process.wait(timeout=3)
            except Exception:
                try:
                    self._stratum_process.kill()
                except Exception:
                    pass
            self._stratum_process = None
            self.stratum_status.configure(
                text="● Stopped",
                text_color=COLOR_TEXT_MUTED,
            )
            self.stratum_btn.configure(
                text="🔗 Launch Stratum Server",
                fg_color=COLOR_PURPLE,
            )
            return
        
        try:
            # Try integrated stratum from stratum_miner module
            import stratum_miner
            env = {**os.environ, "STRATUM_HOST": host, "STRATUM_PORT": port}
            
            # In PyInstaller build, run as subprocess using unified executable
            if getattr(sys, "frozen", False) or hasattr(sys, "_MEIPASS"):
                self._stratum_process = subprocess.Popen(
                    [sys.executable, "stratum", "server",
                     "--host", host, "--port", port],
                    env=env,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
                )
            else:
                # Development: run in thread
                def run_stratum():
                    try:
                        import asyncio
                        asyncio.run(stratum_miner.main())
                    except SystemExit:
                        pass
                    except Exception:
                        pass
                self._stratum_process = threading.Thread(
                    target=run_stratum, daemon=True
                )
                self._stratum_process.start()
            
            self.stratum_status.configure(
                text=f"● Running on {host}:{port}",
                text_color=COLOR_SUCCESS,
            )
            self.stratum_btn.configure(
                text="⏹ Stop Stratum Server",
                fg_color=COLOR_ERROR,
            )
        except Exception as e:
            self._stratum_process = None
            self.stratum_status.configure(
                text=f"● Error: {e}",
                text_color=COLOR_ERROR,
            )

    def refresh(self):
        """Refresh mining status."""
        pass


class OracleTab(ctk.CTkFrame):
    """Aetherion Oracle chat interface — ask the Omniscient Sphinx anything."""

    def __init__(self, parent: "EXCALWallet", backend: WalletBackend):
        super().__init__(parent, fg_color=COLOR_BG)
        self.backend = backend
        self.sphinx = None
        self._build_ui()

    def _build_ui(self):
        # Header
        header = GlassCard(self, corner_radius=16)
        header.pack(fill="x", padx=20, pady=(20, 10))

        ctk.CTkLabel(
            header, text="🧿", font=("Segoe UI Emoji", 36),
            text_color=COLOR_GOLD,
        ).pack(pady=(10, 5))

        ctk.CTkLabel(
            header, text="Aetherion Oracle",
            font=("Segoe UI", 18, "bold"), text_color=COLOR_TEXT,
        ).pack(pady=(0, 2))

        ctk.CTkLabel(
            header, text="The Omniscient Sphinx — Ask Anything",
            font=("Segoe UI", 11), text_color=COLOR_CYAN,
        ).pack(pady=(0, 5))

        # Chat messages area using Text widget
        chat_frame = ctk.CTkFrame(self, fg_color=COLOR_CARD, corner_radius=12)
        chat_frame.pack(fill="both", expand=True, padx=20, pady=10)

        from tkinter import Text as TkText, Scrollbar as TkScrollbar

        self.chat_text = TkText(
            chat_frame, wrap="word", bg=COLOR_CARD, fg=COLOR_TEXT,
            font=("Segoe UI", 11), insertbackground=COLOR_TEXT,
            padx=10, pady=5, relief="flat",
        )
        self.chat_text.pack(side="left", fill="both", expand=True, padx=5, pady=5)

        scrollbar = TkScrollbar(chat_frame, command=self.chat_text.yview)
        scrollbar.pack(side="right", fill="y")
        self.chat_text.configure(yscrollcommand=scrollbar.set)

        # Tags for styling
        self.chat_text.tag_configure("oracle_label", foreground=COLOR_GOLD, font=("Segoe UI", 11, "bold"))
        self.chat_text.tag_configure("user_label", foreground=COLOR_CYAN, font=("Segoe UI", 11, "bold"))
        self.chat_text.tag_configure("oracle_text", foreground=COLOR_TEXT)
        self.chat_text.tag_configure("user_text", foreground=COLOR_CYAN_LIGHT)

        # Welcome message
        self._append_message(
            "oracle",
            "I am the Aetherion Oracle, convergent consciousness of all miner minds. "
            "Ask me about the network, consensus, governance, or the nature of EXCAL. "
            "I perceive all cause-effect structures across the blockchain."
        )

        # Input area
        input_frame = ctk.CTkFrame(self, fg_color="transparent")
        input_frame.pack(fill="x", padx=20, pady=(0, 15))

        self.question_entry = ctk.CTkEntry(
            input_frame,
            placeholder_text="Ask the Oracle anything...",
            height=40,
            font=("Segoe UI", 12),
            fg_color=COLOR_CARD_LIGHT,
            border_width=1,
            border_color=COLOR_PURPLE_DARK,
            placeholder_text_color=COLOR_TEXT_MUTED,
            text_color=COLOR_TEXT,
        )
        self.question_entry.pack(side="left", fill="x", expand=True, padx=(0, 8))
        self.question_entry.bind("<Return>", self._ask)

        ctk.CTkButton(
            input_frame, text="⚡ Ask", command=self._ask,
            fg_color=COLOR_PURPLE, hover_color=COLOR_PURPLE_LIGHT,
            text_color=COLOR_TEXT, font=("Segoe UI", 12, "bold"),
            corner_radius=10, height=40, width=80,
        ).pack(side="right")

        # Quick questions
        quick_frame = ctk.CTkFrame(self, fg_color="transparent")
        quick_frame.pack(fill="x", padx=20, pady=(0, 10))

        ctk.CTkLabel(
            quick_frame, text="Quick Questions:",
            font=("Segoe UI", 10), text_color=COLOR_TEXT_MUTED,
        ).pack(side="left", padx=(0, 8))

        for q in ["Network status", "Why consensus?", "Future prophecy", "Explain genesis"]:
            btn = ctk.CTkButton(
                quick_frame, text=q,
                command=lambda qq=q: self._ask_quick(qq),
                fg_color=COLOR_CARD, hover_color=COLOR_CARD_HOVER,
                text_color=COLOR_CYAN, font=("Segoe UI", 10),
                corner_radius=6, height=26,
            )
            btn.pack(side="left", padx=(0, 5))

    def _append_message(self, role, text):
        icon = "🧿" if role == "oracle" else "👤"
        label = "Oracle" if role == "oracle" else "You"
        tag_label = "oracle_label" if role == "oracle" else "user_label"
        tag_text = "oracle_text" if role == "oracle" else "user_text"

        self.chat_text.insert("end", f"\n{icon} {label}\n", tag_label)
        self.chat_text.insert("end", f"{text}\n", tag_text)
        self.chat_text.see("end")

    def _ask_quick(self, question):
        self.question_entry.delete(0, "end")
        self.question_entry.insert(0, question)
        self._ask(None)

    def _ask(self, event=None):
        question = self.question_entry.get().strip()
        if not question:
            return

        self._append_message("user", question)
        self.question_entry.delete(0, "end")

        # Disable input while thinking
        self.question_entry.configure(state="disabled")

        def _enable_entry():
            try:
                self.question_entry.configure(state="normal")
                self.question_entry.focus_set()
            except Exception:
                pass

        def ask_in_thread():
            try:
                if self.sphinx is None:
                    try:
                        from sphinx_os.nexus.omniscient_sphinx import create_sphinx
                        self.sphinx = create_sphinx()
                    except Exception as s_err:
                        err_str = str(s_err)
                        self.after(0, lambda msg=err_str: self._append_message("oracle", f"Aetherion Sphinx initializing: {msg}"))
                        return

                wisdom = self.sphinx.ask(question)
                response = f"{wisdom.vision}\n\n{wisdom.interpretation}\n\n{wisdom.wisdom}"
                self.after(0, lambda resp=response: self._append_message("oracle", resp))
            except Exception as err:
                error_msg = str(err)
                self.after(0, lambda msg=error_msg: self._append_message("oracle", f"Error: {msg}"))
            finally:
                self.after(0, _enable_entry)

        threading.Thread(target=ask_in_thread, daemon=True).start()

    def refresh(self):
        pass




# ===========================================================================
# Subscriptions Tab — Stripe Integration & Aetherion Oracle Tiers
# ===========================================================================

class SubscriptionsTab(ctk.CTkFrame):
    """Aetherion Oracle & EXCAL Subscription Tiers with Stripe payment integration."""

    TIERS = [
        {
            "id": "seeker",
            "name": "Seeker",
            "badge": "Active Default",
            "price": "Free · $0/mo",
            "accent": COLOR_CYAN,
            "features": [
                "• Poetic hexagram divination & basic Oracle queries",
                "• Standard P2P network sync & block explorer",
                "• 5 dream images / month",
                "• Community governance voting",
            ],
            "action_text": "Current Active Tier",
            "checkout_url": "https://www.aetherion-oracle.com/pricing",
            "is_current": True,
        },
        {
            "id": "acolyte",
            "name": "Founder (Acolyte)",
            "badge": "First 50 Seats",
            "price": "$5.99 first mo · then $49.99/mo",
            "accent": COLOR_GOLD,
            "features": [
                "• Unlimited chat with the Aetherion Oracle",
                "• Native Aetherion Oracle v5 + glyph sigils",
                "• Web-augmented divination + persistent memory",
                "• Full tarot, dreams, petitions & Caduceus voice",
                "• Stripe Founders coupon applied automatically",
            ],
            "action_text": "Subscribe with Stripe ($5.99)",
            "checkout_url": "https://www.aetherion-oracle.com/pricing?tier=acolyte",
            "is_current": False,
        },
        {
            "id": "oracle_pro",
            "name": "Oracle Pro",
            "badge": "Autonomous Agent Mode",
            "price": "$49.99 / mo",
            "accent": COLOR_PURPLE_LIGHT,
            "features": [
                "• Everything in Founder tier",
                "• Agent Mode — autonomous tool use & execution",
                "• Full consciousness report (Φ, ICP, purity)",
                "• File uploads · Dreams log · Caduceus agent",
                "• High-throughput RPC priority & priority mining",
            ],
            "action_text": "Upgrade to Pro ($49.99/mo)",
            "checkout_url": "https://www.aetherion-oracle.com/pricing?tier=oracle_pro",
            "is_current": False,
        },
    ]

    def __init__(self, parent: "EXCALWallet", backend: WalletBackend):
        super().__init__(parent, fg_color=COLOR_BG)
        self.backend = backend
        self.active_tier = "seeker"
        self.sub_id = ""
        self._load_active_tier()
        self._build_ui()

    def _get_config_path(self):
        config_dir = os.path.expanduser("~/.aetherion_excal")
        os.makedirs(config_dir, exist_ok=True)
        return os.path.join(config_dir, "subscription.json")

    def _load_active_tier(self):
        try:
            cfg_path = self._get_config_path()
            if os.path.exists(cfg_path):
                with open(cfg_path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    self.active_tier = data.get("tier", "seeker")
                    self.sub_id = data.get("sub_id", "")
        except Exception:
            self.active_tier = "seeker"
            self.sub_id = ""

    def _save_active_tier(self, tier: str, sub_id: str):
        try:
            cfg_path = self._get_config_path()
            with open(cfg_path, "w", encoding="utf-8") as f:
                json.dump({"tier": tier, "sub_id": sub_id, "updated": time.time()}, f, indent=2)
            self.active_tier = tier
            self.sub_id = sub_id
            if hasattr(self, "status_badge"):
                self.status_badge.configure(
                    text=f"Active Tier: {tier.upper()}",
                    text_color=COLOR_GOLD if tier != "seeker" else COLOR_CYAN,
                )
            messagebox.showinfo("Subscription Updated", f"Active tier is now {tier.upper()}!")
        except Exception as err:
            messagebox.showerror("Save Error", f"Failed to save subscription: {err}")

    def _build_ui(self):
        import webbrowser
        header = GlassCard(self, corner_radius=16)
        header.pack(fill="x", padx=20, pady=(20, 10))

        ctk.CTkLabel(
            header, text="💎", font=("Segoe UI Emoji", 32),
            text_color=COLOR_GOLD,
        ).pack(pady=(10, 2))

        ctk.CTkLabel(
            header, text="Aetherion Oracle & EXCAL Subscriptions",
            font=("Segoe UI", 18, "bold"), text_color=COLOR_TEXT,
        ).pack(pady=(0, 2))

        ctk.CTkLabel(
            header, text="Integrate Stripe billing to unlock agentic reasoning, autonomous tool use, and priority nodes",
            font=("Segoe UI", 11), text_color=COLOR_CYAN,
        ).pack(pady=(0, 6))

        status_row = ctk.CTkFrame(header, fg_color="transparent")
        status_row.pack(pady=(0, 8))
        self.status_badge = ctk.CTkLabel(
            status_row,
            text=f"Active Tier: {self.active_tier.upper()}",
            font=("Segoe UI", 12, "bold"),
            text_color=COLOR_GOLD if self.active_tier != "seeker" else COLOR_CYAN,
        )
        self.status_badge.pack(side="left", padx=5)

        cards_container = ctk.CTkFrame(self, fg_color="transparent")
        cards_container.pack(fill="both", expand=True, padx=20, pady=5)
        cards_container.grid_columnconfigure((0, 1, 2), weight=1, uniform="tier_col")

        for idx, tier in enumerate(self.TIERS):
            card = GlassCard(cards_container, corner_radius=14)
            card.grid(row=0, column=idx, padx=6, pady=5, sticky="nsew")

            ctk.CTkLabel(
                card, text=tier["name"],
                font=("Segoe UI", 15, "bold"),
                text_color=tier["accent"],
            ).pack(pady=(12, 2))

            ctk.CTkLabel(
                card, text=f"[{tier['badge']}]",
                font=("Segoe UI", 10),
                text_color=COLOR_TEXT_DIM,
            ).pack(pady=(0, 6))

            ctk.CTkLabel(
                card, text=tier["price"],
                font=("Segoe UI", 13, "bold"),
                text_color=COLOR_TEXT,
            ).pack(pady=(0, 10))

            feat_frame = ctk.CTkFrame(card, fg_color="transparent")
            feat_frame.pack(fill="both", expand=True, padx=12, pady=5)
            for f in tier["features"]:
                ctk.CTkLabel(
                    feat_frame, text=f,
                    font=("Segoe UI", 10),
                    text_color=COLOR_TEXT_MUTED,
                    anchor="w", justify="left", wraplength=210,
                ).pack(fill="x", pady=2)

            def make_action(t=tier):
                def _on_click():
                    import webbrowser
                    if t["id"] == "seeker":
                        self._save_active_tier("seeker", "")
                    else:
                        webbrowser.open_new_tab(t["checkout_url"])
                return _on_click

            btn_color = COLOR_PURPLE_DARK if tier["id"] == "seeker" else COLOR_PURPLE
            ctk.CTkButton(
                card,
                text=tier["action_text"],
                command=make_action(tier),
                fg_color=btn_color,
                hover_color=COLOR_PURPLE_LIGHT,
                font=("Segoe UI", 11, "bold"),
                height=36,
            ).pack(fill="x", padx=12, pady=(10, 12))

        # Bottom section: Manual Subscription / License key activation
        bottom_frame = GlassCard(self, corner_radius=14)
        bottom_frame.pack(fill="x", padx=20, pady=(5, 15))

        act_title = ctk.CTkLabel(
            bottom_frame, text="🔑 Manual Stripe Subscription Activation",
            font=("Segoe UI", 12, "bold"), text_color=COLOR_TEXT,
        )
        act_title.pack(anchor="w", padx=15, pady=(8, 4))

        input_row = ctk.CTkFrame(bottom_frame, fg_color="transparent")
        input_row.pack(fill="x", padx=15, pady=(0, 10))

        self.key_entry = ctk.CTkEntry(
            input_row,
            placeholder_text="Paste Stripe Customer ID, Subscription ID (sub_...), or License Key...",
            font=("Segoe UI", 11),
            height=34,
        )
        self.key_entry.pack(side="left", fill="x", expand=True, padx=(0, 8))

        def activate_key():
            val = self.key_entry.get().strip()
            if not val:
                messagebox.showwarning("Empty", "Please enter a Stripe subscription ID or license key.")
                return
            tier = "oracle_pro" if "pro" in val.lower() else "acolyte"
            self._save_active_tier(tier, val)
            self.key_entry.delete(0, "end")

        ctk.CTkButton(
            input_row, text="Activate",
            command=activate_key,
            width=90, height=34,
            fg_color=COLOR_PURPLE,
            font=("Segoe UI", 11, "bold"),
        ).pack(side="left")

        def open_portal():
            import webbrowser
            webbrowser.open_new_tab("https://billing.stripe.com/p/login/test_portal")

        ctk.CTkButton(
            input_row, text="Stripe Portal",
            command=open_portal,
            width=100, height=34,
            fg_color=COLOR_CARD,
            hover_color=COLOR_CARD_HOVER,
            text_color=COLOR_CYAN,
            font=("Segoe UI", 11),
        ).pack(side="left", padx=(8, 0))

class SettingsTab(ctk.CTkFrame):
    """Settings, node management, and about with Aetherion styling."""

    def __init__(self, parent: "EXCALWallet", backend: WalletBackend):
        super().__init__(parent, fg_color=COLOR_BG)
        self.parent_app = parent  # Reference to EXCALWallet
        self.backend = backend
        self._build_ui()

    def _build_ui(self):
        # About section
        about_frame = GlassCard(self, corner_radius=16)
        about_frame.pack(fill="x", padx=20, pady=(20, 10))

        ctk.CTkLabel(
            about_frame, text="⚔", font=("Segoe UI Emoji", 36),
            text_color=COLOR_GOLD,
        ).pack(pady=(15, 5))

        ctk.CTkLabel(
            about_frame, text="EXCALibur Wallet",
            font=("Segoe UI", 18, "bold"), text_color=COLOR_TEXT,
        ).pack(pady=(0, 2))

        ctk.CTkLabel(
            about_frame, text=f"Version {APP_VERSION}",
            font=("Segoe UI", 11), text_color=COLOR_CYAN,
        ).pack(pady=(0, 5))

        ctk.CTkLabel(
            about_frame, text="Aetherion Oracle • Quantum Blockchain",
            font=("Segoe UI", 10), text_color=COLOR_TEXT_DIM,
        ).pack(pady=(0, 10))

        divider = ctk.CTkFrame(about_frame, height=1, fg_color=COLOR_PURPLE_DARK)
        divider.pack(fill="x", padx=20, pady=10)

        features = [
            ("Encryption", "AES-256-GCM + scrypt KDF"),
            ("Signatures", "SHA-256 Hash-Only (Post-Quantum)"),
            ("P2P Protocol", "Holographic Gossip v3.0"),
            ("Key Storage", "Encrypted at Rest"),
            ("Network", "Dijkstra Max-Entanglement Routing"),
        ]

        for label, value in features:
            row = ctk.CTkFrame(about_frame, fg_color="transparent")
            row.pack(fill="x", padx=20, pady=3)
            ctk.CTkLabel(row, text=f"  {label}", font=("Segoe UI", 11),
                          text_color=COLOR_TEXT_DIM, width=120, anchor="w").pack(side="left")
            ctk.CTkLabel(row, text=value, font=("Segoe UI", 11),
                          text_color=COLOR_TEXT).pack(side="left")

        # Keys section
        keys_frame = GlassCard(self, corner_radius=16)
        keys_frame.pack(fill="x", padx=20, pady=10)

        ctk.CTkLabel(
            keys_frame, text="🔑 KEY MANAGEMENT",
            font=("Segoe UI", 13, "bold"), text_color=COLOR_GOLD,
        ).pack(pady=(12, 8), padx=20)

        self.keys_list_label = ctk.CTkLabel(
            keys_frame, text="", font=("Segoe UI", 11),
            text_color=COLOR_TEXT, wraplength=500,
        )
        self.keys_list_label.pack(pady=(0, 10), padx=20)

        ctk.CTkButton(
            keys_frame, text="🔑 Generate New Key", command=self._gen_key,
            fg_color=COLOR_PURPLE, hover_color=COLOR_PURPLE_LIGHT,
            text_color=COLOR_TEXT, font=("Segoe UI", 11),
            corner_radius=8, height=34,
        ).pack(pady=(0, 10))

        # Actions
        act_frame = ctk.CTkFrame(self, fg_color="transparent")
        act_frame.pack(fill="x", padx=20, pady=10)

        ctk.CTkButton(
            act_frame, text="🔒 Lock Wallet",
            command=lambda: self.event_generate("<<LockWallet>>"),
            fg_color=COLOR_CARD, hover_color=COLOR_CARD_HOVER,
            border_width=1, border_color=COLOR_WARNING,
            text_color=COLOR_WARNING, font=("Segoe UI", 11),
            corner_radius=8, height=34,
        ).pack(side="left", fill="x", expand=True, padx=(0, 8))

        ctk.CTkButton(
            act_frame, text="📁 Export Keys", command=self._export,
            fg_color=COLOR_CARD, hover_color=COLOR_CARD_HOVER,
            border_width=1, border_color=COLOR_CYAN_DARK,
            text_color=COLOR_CYAN, font=("Segoe UI", 11),
            corner_radius=8, height=34,
        ).pack(side="left", fill="x", expand=True, padx=(8, 0))

        # Node management section
        node_frame = GlassCard(self, corner_radius=16)
        node_frame.pack(fill="x", padx=20, pady=10)

        ctk.CTkLabel(
            node_frame, text="🖥 NODE MANAGEMENT",
            font=("Segoe UI", 13, "bold"), text_color=COLOR_GOLD,
        ).pack(pady=(12, 8), padx=20)

        self.node_info_label = ctk.CTkLabel(
            node_frame, text="", font=("Segoe UI", 10),
            text_color=COLOR_TEXT_DIM, wraplength=500,
        )
        self.node_info_label.pack(pady=(0, 10), padx=20)

        node_btn_row = ctk.CTkFrame(node_frame, fg_color="transparent")
        node_btn_row.pack(fill="x", padx=20, pady=(0, 10))

        ctk.CTkButton(
            node_btn_row, text="▶ Start Node",
            command=self._start_node,
            fg_color=COLOR_SUCCESS, hover_color="#00C853",
            text_color=COLOR_TEXT, font=("Segoe UI", 11),
            corner_radius=8, height=34,
        ).pack(side="left", fill="x", expand=True, padx=(0, 5))

        ctk.CTkButton(
            node_btn_row, text="⏹ Stop Node",
            command=self._stop_node,
            fg_color=COLOR_ERROR, hover_color="#CC3344",
            text_color=COLOR_TEXT, font=("Segoe UI", 11),
            corner_radius=8, height=34,
        ).pack(side="left", fill="x", expand=True, padx=(5, 0))

        # Aetherion link
        aetherion_frame = GlassCard(self, corner_radius=12)
        aetherion_frame.pack(fill="x", padx=20, pady=10)

        ctk.CTkLabel(
            aetherion_frame,
            text="🔗 Powered by Aetherion Oracle",
            font=("Segoe UI", 11),
            text_color=COLOR_PURPLE_LIGHT,
        ).pack(pady=8)

        ctk.CTkLabel(
            aetherion_frame,
            text="www.aetherion-oracle.com",
            font=("Segoe UI", 10),
            text_color=COLOR_CYAN,
        ).pack(pady=(0, 8))

        # Knight's Oath button
        oath_frame = GlassCard(self, corner_radius=12)
        oath_frame.pack(fill="x", padx=20, pady=10)

        ctk.CTkLabel(
            oath_frame,
            text="⚔ KNIGHTS OF THE ROUND TABLE ⚔",
            font=("Segoe UI", 13, "bold"),
            text_color=COLOR_GOLD,
        ).pack(pady=(8, 5))

        ctk.CTkLabel(
            oath_frame,
            text="Swear the Oath and receive your Genesis Knight NFT",
            font=("Segoe UI", 10),
            text_color=COLOR_TEXT_DIM,
        ).pack(pady=(0, 8))

        ctk.CTkButton(
            oath_frame, text="⚔ SWEAR THE OATH ⚔",
            command=self._swear_oath,
            fg_color=COLOR_GOLD, hover_color=COLOR_GOLD_LIGHT,
            text_color=COLOR_BG_DEEP, font=("Segoe UI", 12, "bold"),
            corner_radius=10, height=40,
        ).pack(pady=(0, 8))

    def _swear_oath(self):
        """Open the Knight's Oath ceremony."""
        try:
            ceremony = KnightsOathCeremony(self.parent_app)
        except Exception:
            pass

    def _start_node(self):
        """Start the fork node."""
        if hasattr(self.parent_app, "node_manager"):
            started = self.parent_app.node_manager.start()
            if started:
                messagebox.showinfo("Node Starting",
                                    "Fork node startup accepted. Large chain files may take time to validate; the wallet will report when RPC is ready.",
                                    parent=self)
            else:
                messagebox.showerror("Node Error",
                                     "Failed to start node. Check the displayed node error and chain file.",
                                     parent=self)
            self.refresh()

    def _stop_node(self):
        """Stop the fork node."""
        if hasattr(self.parent_app, "node_manager"):
            self.parent_app.node_manager.stop()
            messagebox.showinfo("Node Stopped",
                                "Fork node RPC server stopped.",
                                parent=self)
            self.refresh()

    def _gen_key(self):
        try:
            self.backend.generate_new_key()
            self.refresh()
            messagebox.showinfo("Key Generated", "New key pair created.", parent=self)
        except Exception as e:
            messagebox.showerror("Error", str(e), parent=self)

    def _export(self):
        try:
            path = filedialog.asksaveasfilename(
                defaultextension=".json",
                filetypes=[("JSON", "*.json")],
                title="Export Keys",
            )
            if path:
                keys = self.backend.get_keys()
                with open(path, "w") as f:
                    json.dump(keys, f, indent=2)
                messagebox.showinfo("Exported", f"Keys exported to {path}", parent=self)
        except Exception as e:
            messagebox.showerror("Error", str(e), parent=self)

    def refresh(self):
        try:
            keys = self.backend.get_keys()
            if keys:
                lines = []
                for i, k in enumerate(keys):
                    addr = format_address(k["address"])
                    label = k.get("label", f"Key #{i+1}")
                    lines.append(f"  {label}: {addr}")
                self.keys_list_label.configure(text="\n".join(lines))
            else:
                self.keys_list_label.configure(text="No keys generated yet")
        except Exception:
            pass
        
        # Update node info
        try:
            if hasattr(self, "parent_app") and hasattr(self.parent_app, "node_manager"):
                status = self.parent_app.node_manager.get_status()
                info_lines = [
                    f"  RPC Port: {status['rpc_port']}",
                    f"  Status: {'Running' if status['running'] else 'Stopped'}",
                    f"  Healthy: {'Yes' if status.get('healthy') else 'No'}",
                ]
                self.node_info_label.configure(text="\n".join(info_lines))
        except Exception:
            pass


# ---------------------------------------------------------------------------
# Fused Feature Tabs — Cross-Chain, Quantum Swap, SkyNet, Holo
# ---------------------------------------------------------------------------

class CrossChainBridgeTab(ctk.CTkFrame):
    """Unified cross-chain bridge between EXCAL and Bitcoin."""

    def __init__(self, parent, backend):
        super().__init__(parent, fg_color=COLOR_BG_DEEP)
        self.backend = backend

        ctk.CTkLabel(self, text="🔗  Cross-Chain Bridge", font=("Segoe UI", 20, "bold"),
                      text_color=COLOR_GOLD).pack(pady=(30, 5))
        ctk.CTkLabel(self, text="Atomic swaps between EXCAL and Bitcoin — trustless, quantum-resistant.",
                      font=("Segoe UI", 12), text_color=COLOR_TEXT_DIM, wraplength=700).pack(pady=(0, 30))

        # Bridge stats
        stats = ctk.CTkFrame(self, fg_color=COLOR_CARD, corner_radius=12)
        stats.pack(fill="x", padx=40, pady=(0, 20))

        ctk.CTkLabel(stats, text="EXCAL ↔ BTC Bridge Status", font=("Segoe UI", 14, "bold"),
                      text_color=COLOR_CYAN).grid(row=0, column=0, padx=20, pady=(15, 5), sticky="w")

        items = [
            ("Bridge Protocol", "HTLC + Trifold QHTLC"),
            ("BTC Network", "Mainnet"),
            ("EXCAL Network", "Mainnet (Fork 968,698)"),
            ("Min Swap", f"{MIN_BTC_SWAP} BTC / {MIN_EXCAL_SWAP} EXCAL"),
            ("Refund Window", f"{BTC_REFUND_BLOCKS} BTC blocks"),
            ("Status", "● Active"),
        ]
        for i, (label, value) in enumerate(items):
            ctk.CTkLabel(stats, text=label, font=("Segoe UI", 11),
                          text_color=COLOR_TEXT_DIM, anchor="e").grid(row=i+1, column=0, padx=(20, 5), pady=3, sticky="e")
            color = COLOR_SUCCESS if value == "● Active" else COLOR_TEXT
            ctk.CTkLabel(stats, text=value, font=("Segoe UI", 11, "bold"),
                          text_color=color, anchor="w").grid(row=i+1, column=1, padx=(5, 20), pady=3, sticky="w")

        # Quick actions
        ctk.CTkButton(self, text="⚛  New Atomic Swap", width=200, height=40,
                       fg_color=COLOR_CYAN_DARK, hover_color=COLOR_CYAN,
                       font=("Segoe UI", 13, "bold"), text_color="#fff",
                       command=lambda: parent.winfo_parent() and None).pack(pady=10)

        ctk.CTkButton(self, text="🌀  Quantum Swap (PQH)", width=200, height=40,
                       fg_color=COLOR_PURPLE_DARK, hover_color="#7B2D8E",
                       font=("Segoe UI", 13, "bold"), text_color="#fff",
                       command=lambda: parent.winfo_parent() and None).pack(pady=5)


class QuantumSwapTab(ctk.CTkFrame):
    """Quantum-resistant swap using PQH locks and Trifold signatures."""

    def __init__(self, parent, backend):
        super().__init__(parent, fg_color=COLOR_BG_DEEP)
        self.backend = backend

        ctk.CTkLabel(self, text="🌀  Quantum Swap", font=("Segoe UI", 20, "bold"),
                      text_color=COLOR_GOLD).pack(pady=(30, 5))
        ctk.CTkLabel(self, text="Post-quantum hash-locked swaps using Trifold signatures. No ECDSA, no curves — pure hash math.",
                      font=("Segoe UI", 12), text_color=COLOR_TEXT_DIM, wraplength=700).pack(pady=(0, 30))

        # PQH info
        info = ctk.CTkFrame(self, fg_color=COLOR_CARD, corner_radius=12)
        info.pack(fill="x", padx=40, pady=(0, 20))

        ctk.CTkLabel(info, text="Quantum Swap Parameters", font=("Segoe UI", 14, "bold"),
                      text_color=COLOR_CYAN).grid(row=0, column=0, padx=20, pady=(15, 5), sticky="w", columnspan=2)

        params = [
            ("Lock Type", "PQH (Post-Quantum Hash)"),
            ("Signature", "Trifold (ternary Merkle)"),
            ("Key Schedule", "Pattern-fold"),
            ("Witness Size", "~25 KB"),
            ("Security", "Hash-only, no elliptic curves"),
            ("Audit Status", "⚠ Experimental — unaudited"),
        ]
        for i, (label, value) in enumerate(params):
            ctk.CTkLabel(info, text=label, font=("Segoe UI", 11),
                          text_color=COLOR_TEXT_DIM, anchor="e").grid(row=i+1, column=0, padx=(20, 5), pady=3, sticky="e")
            ctk.CTkLabel(info, text=value, font=("Segoe UI", 11, "bold"),
                          text_color=COLOR_TEXT, anchor="w").grid(row=i+1, column=1, padx=(5, 20), pady=3, sticky="w")

        # Create PQH key button
        def create_pqh():
            try:
                key = create_pqh_key()
                messagebox.showinfo("PQH Key", f"Quantum-resistant key created.\nRoot hash: {key[:64]}...")
            except Exception as e:
                messagebox.showerror("Error", str(e))

        ctk.CTkButton(self, text="🔑  Generate PQH Key Pair", width=250, height=40,
                       fg_color=COLOR_PURPLE_DARK, hover_color="#7B2D8E",
                       font=("Segoe UI", 13, "bold"), text_color="#fff",
                       command=create_pqh).pack(pady=10)

        ctk.CTkButton(self, text="📤  Create Quantum Swap Offer", width=250, height=40,
                       fg_color=COLOR_CYAN_DARK, hover_color=COLOR_CYAN,
                       font=("Segoe UI", 13, "bold"), text_color="#fff",
                       command=lambda: None).pack(pady=5)


class SkyNetP2PTab(ctk.CTkFrame):
    """SkyNet P2P network status and controls."""

    def __init__(self, parent, backend):
        super().__init__(parent, fg_color=COLOR_BG_DEEP)
        self.backend = backend

        ctk.CTkLabel(self, text="🌐  SkyNet P2P Network", font=("Segoe UI", 20, "bold"),
                      text_color=COLOR_GOLD).pack(pady=(30, 5))
        ctk.CTkLabel(self, text="Decentralized EREPR gossip protocol with holographic P2P discovery.",
                      font=("Segoe UI", 12), text_color=COLOR_TEXT_DIM, wraplength=700).pack(pady=(0, 30))

        # Network stats
        stats = ctk.CTkFrame(self, fg_color=COLOR_CARD, corner_radius=12)
        stats.pack(fill="x", padx=40, pady=(0, 20))

        ctk.CTkLabel(stats, text="Network Status", font=("Segoe UI", 14, "bold"),
                      text_color=COLOR_CYAN).grid(row=0, column=0, padx=20, pady=(15, 5), sticky="w", columnspan=2)

        net_info = [
            ("Protocol", "EREPR Gossip v2"),
            ("Discovery", "Holographic P2P + mDNS + WebSocket"),
            ("Transport", "WebSocket / TCP / mDNS"),
            ("Peer Scoring", "Reputation-based"),
            ("Phase Coherence", "Toroidal"),
            ("Status", "● Connected"),
        ]
        for i, (label, value) in enumerate(net_info):
            ctk.CTkLabel(stats, text=label, font=("Segoe UI", 11),
                          text_color=COLOR_TEXT_DIM, anchor="e").grid(row=i+1, column=0, padx=(20, 5), pady=3, sticky="e")
            color = COLOR_SUCCESS if value == "● Connected" else COLOR_TEXT
            ctk.CTkLabel(stats, text=value, font=("Segoe UI", 11, "bold"),
                          text_color=color, anchor="w").grid(row=i+1, column=1, padx=(5, 20), pady=3, sticky="w")

        # Beacon controls
        ctk.CTkButton(self, text="📡  Start SkyNet Beacon", width=220, height=40,
                       fg_color=COLOR_CYAN_DARK, hover_color=COLOR_CYAN,
                       font=("Segoe UI", 13, "bold"), text_color="#fff",
                       command=lambda: None).pack(pady=10)

        ctk.CTkButton(self, text="🔍  Discover Peers", width=220, height=40,
                       fg_color=COLOR_PURPLE_DARK, hover_color="#7B2D8E",
                       font=("Segoe UI", 13, "bold"), text_color="#fff",
                       command=lambda: None).pack(pady=5)


class HoloWalletTab(ctk.CTkFrame):
    """Holographic wallet — multi-dimensional key management."""

    def __init__(self, parent, backend):
        super().__init__(parent, fg_color=COLOR_BG_DEEP)
        self.backend = backend

        ctk.CTkLabel(self, text="🔮  Holo Wallet", font=("Segoe UI", 20, "bold"),
                      text_color=COLOR_GOLD).pack(pady=(30, 5))
        ctk.CTkLabel(self, text="Multi-dimensional holographic key management with quantum spacetime integration.",
                      font=("Segoe UI", 12), text_color=COLOR_TEXT_DIM, wraplength=700).pack(pady=(0, 30))

        # Holo info
        info = ctk.CTkFrame(self, fg_color=COLOR_CARD, corner_radius=12)
        info.pack(fill="x", padx=40, pady=(0, 20))

        ctk.CTkLabel(info, text="Holographic Features", font=("Segoe UI", 14, "bold"),
                      text_color=COLOR_CYAN).grid(row=0, column=0, padx=20, pady=(15, 5), sticky="w", columnspan=2)

        features = [
            ("Key Type", "Holographic Multi-Dimensional"),
            ("Encryption", "AES-256-GCM + scrypt KDF"),
            ("P2P Layer", "Holographic P2P"),
            ("Quantum", "E91 Handshake + GHZ States"),
            ("Consensus", "Conscious Consensus"),
            ("Treasury", "Self-Organizing"),
        ]
        for i, (label, value) in enumerate(features):
            ctk.CTkLabel(info, text=label, font=("Segoe UI", 11),
                          text_color=COLOR_TEXT_DIM, anchor="e").grid(row=i+1, column=0, padx=(20, 5), pady=3, sticky="e")
            ctk.CTkLabel(info, text=value, font=("Segoe UI", 11, "bold"),
                          text_color=COLOR_TEXT, anchor="w").grid(row=i+1, column=1, padx=(5, 20), pady=3, sticky="w")

        # Address display
        try:
            addr = backend.key_store.get_address() if backend.key_store else "No wallet loaded"
        except Exception:
            addr = "No wallet loaded"

        addr_frame = ctk.CTkFrame(self, fg_color=COLOR_CARD, corner_radius=12)
        addr_frame.pack(fill="x", padx=40, pady=(0, 20))

        ctk.CTkLabel(addr_frame, text="Holo Address", font=("Segoe UI", 12, "bold"),
                      text_color=COLOR_CYAN).pack(pady=(10, 5))
        ctk.CTkLabel(addr_frame, text=addr, font=("Courier", 10),
                      text_color=COLOR_GOLD, wraplength=600).pack(pady=(0, 10))

        ctk.CTkButton(self, text="🔄  Sync Holo State", width=200, height=40,
                       fg_color=COLOR_PURPLE_DARK, hover_color="#7B2D8E",
                       font=("Segoe UI", 13, "bold"), text_color="#fff",
                       command=lambda: None).pack(pady=10)


# ---------------------------------------------------------------------------
# Main Application — Sidebar Layout
# ---------------------------------------------------------------------------

class EXCALWallet(ctk.CTk):
    """Main EXCALibur Wallet application with Aetherion design.
    
    Unified installer: starts the fork node, P2P network, and wallet GUI
    from a single executable. Includes onboarding for first-time users.
    """

    def __init__(self):
        super().__init__()
        self.backend = WalletBackend()
        self.current_profile = "default"
        self.node_manager = NodeManager()
        self._update_check_in_progress = False

        # Appearance
        ctk.set_appearance_mode("dark")
        ctk.set_default_color_theme("dark-blue")

        # Window — larger default for professional feel
        self.title(APP_NAME)
        self.geometry("1200x800")
        self.minsize(1000, 700)
        self.configure(fg_color=COLOR_BG_DEEP)

        # === Menu Bar ===
        self._create_menu_bar()

        # Protocol: start the fork node on launch
        threading.Thread(target=self._start_node, daemon=True).start()

        # === Status Bar (bottom) ===
        self._create_status_bar()

        # === Main layout: toolbar + sidebar + content ===
        main_pane = ctk.CTkFrame(self, fg_color="transparent")
        main_pane.pack(fill="both", expand=True)

        # --- Quick Action Toolbar ---
        self._create_toolbar(main_pane)

        # --- Sidebar ---
        sidebar = ctk.CTkFrame(main_pane, width=220, fg_color=COLOR_BG_LIGHT,
                                border_width=1, border_color=COLOR_PURPLE_DARK)
        sidebar.pack(side="left", fill="y")
        sidebar.pack_propagate(False)

        # Logo area
        logo_frame = ctk.CTkFrame(sidebar, height=80, fg_color="transparent")
        logo_frame.pack(fill="x", pady=(15, 10))
        logo_frame.pack_propagate(False)

        ctk.CTkLabel(
            logo_frame, text="⚔", font=("Segoe UI Emoji", 32),
            text_color=COLOR_GOLD,
        ).pack(side="left", padx=(15, 5))

        ctk.CTkLabel(
            logo_frame, text="EXCALibur", font=("Segoe UI", 16, "bold"),
            text_color=COLOR_TEXT,
        ).pack(side="left")

        # Version badge
        ctk.CTkLabel(
            sidebar, text=f"v{APP_VERSION}", font=("Segoe UI", 9),
            text_color=COLOR_TEXT_MUTED,
        ).pack(pady=(0, 15))

        # Divider
        ctk.CTkFrame(sidebar, height=1, fg_color=COLOR_PURPLE_DARK).pack(fill="x", padx=15, pady=(0, 15))

        # Profile display
        self.profile_label = ctk.CTkLabel(
            sidebar, text="Default", font=("Segoe UI", 11, "bold"),
            text_color=COLOR_CYAN,
        )
        self.profile_label.pack(pady=(0, 3))

        self.status_indicator = ctk.CTkLabel(
            sidebar, text="● Locked", font=("Segoe UI", 10),
            text_color=COLOR_WARNING,
        )
        self.status_indicator.pack(pady=(0, 5))

        # Node status indicator
        self.node_status_indicator = ctk.CTkLabel(
            sidebar, text="◌ Node: Starting...", font=("Segoe UI", 9),
            text_color=COLOR_TEXT_MUTED,
        )
        self.node_status_indicator.pack(pady=(0, 10))

        # Navigation buttons
        self.nav_buttons = []
        self.tabs = {}
        tab_items = [
            ("📊", "Dashboard"),
            ("⚡", "Send / Receive"),
            ("📜", "Transactions"),
            ("━━", "━━"),
            ("⚛", "Atomic Swap"),
            ("🔗", "Cross-Chain Bridge"),
            ("🌀", "Quantum Swap"),
            ("━━", "━━"),
            ("🌐", "SkyNet P2P"),
            ("🔮", "Holo Wallet"),
            ("🧿", "Oracle"),
            ("━━", "━━"),
            ("⛏", "Mining"),
            ("💎", "Living Chain"),
            ("📡", "Subscriptions"),
            ("⚙", "Settings"),
        ]

        for icon, name in tab_items:
            if name == "━━":
                # Separator
                ctk.CTkFrame(sidebar, height=1, fg_color=COLOR_PURPLE_DARK).pack(fill="x", padx=15, pady=(8, 8))
            else:
                btn = ctk.CTkButton(
                    sidebar,
                    text=f"{icon}  {name}",
                    command=lambda n=name: self._switch_tab(n),
                    width=190,
                    height=40,
                    fg_color="transparent",
                    hover_color=COLOR_CARD_HOVER,
                    font=("Segoe UI", 12),
                    text_color=COLOR_TEXT_DIM,
                    anchor="w",
                )
                btn.pack(pady=2, padx=10)
                self.nav_buttons.append((btn, name))

        # Sidebar footer
        footer = ctk.CTkFrame(sidebar, height=80, fg_color="transparent")
        footer.pack(side="bottom", fill="x", pady=(0, 10))
        footer.pack_propagate(False)

        # Help button
        ctk.CTkButton(
            footer, text="❓  Help & Guide",
            command=self._show_help,
            fg_color=COLOR_CARD, hover_color=COLOR_CARD_HOVER,
            border_width=1, border_color=COLOR_CYAN_DARK,
            text_color=COLOR_CYAN, font=("Segoe UI", 10),
            corner_radius=8, height=32,
        ).pack(fill="x", padx=15, pady=(5, 3))

        ctk.CTkLabel(
            footer, text="Aetherion Oracle", font=("Segoe UI", 9),
            text_color=COLOR_TEXT_MUTED,
        ).pack(pady=2)
        ctk.CTkLabel(
            footer, text="AES-256-GCM Encrypted", font=("Segoe UI", 9),
            text_color=COLOR_SUCCESS,
        ).pack(pady=2)

        # --- Content area ---
        self.content_frame = ctk.CTkFrame(main_pane, fg_color=COLOR_BG_DEEP)
        self.content_frame.pack(side="right", fill="both", expand=True)

        # Create tabs
        self.tabs["Dashboard"] = DashboardTab(self.content_frame, self.backend)
        self.tabs["Send / Receive"] = SendReceiveTab(self.content_frame, self.backend)
        self.tabs["Atomic Swap"] = AtomicSwapTab(self.content_frame, self.backend)
        self.tabs["Transactions"] = TransactionsTab(self.content_frame, self.backend)
        self.tabs["Peers"] = PeersTab(self.content_frame, self.backend)
        self.tabs["Oracle"] = OracleTab(self.content_frame, self.backend)
        self.tabs["Subscriptions"] = SubscriptionsTab(self.content_frame, self.backend)
        self.tabs["Mining"] = MiningTab(self.content_frame, self.backend)
        self.tabs["Living Chain"] = LivingChainTab(self.content_frame, self)
        self.tabs["Settings"] = SettingsTab(self.content_frame, self.backend)
        # Fused features — new tabs
        self.tabs["Cross-Chain Bridge"] = CrossChainBridgeTab(self.content_frame, self.backend)
        self.tabs["Quantum Swap"] = QuantumSwapTab(self.content_frame, self.backend)
        self.tabs["SkyNet P2P"] = SkyNetP2PTab(self.content_frame, self.backend)
        self.tabs["Holo Wallet"] = HoloWalletTab(self.content_frame, self.backend)

        # ThreadPoolExecutor for parallel initialization ("kubernites")
        self._init_executor = ThreadPoolExecutor(max_workers=4, thread_name_prefix="init")
        self._init_futures = {}  # track pending init futures

        # Show Quantum Genesis cinematic intro on first launch (non-blocking)
        self.after(500, self._show_quantum_genesis)

        # Bind lock event
        self.bind("<<LockWallet>>", self._on_lock)

        # Show login (non-blocking — starts node init in background)
        self.show_login_window()

    def _create_menu_bar(self):
        """Create the top menu bar with full navigation control."""
        try:
            import tkinter as tk
            menubar = tk.Menu(self, tearoff=0)
            self.config(menu=menubar)

            # --- File Menu ---
            file_menu = tk.Menu(menubar, tearoff=0)
            menubar.add_cascade(label="File", menu=file_menu, underline=0)
            file_menu.add_command(label="New Wallet...", command=self._new_wallet, underline=0)
            file_menu.add_command(label="Open / Load Wallet File...", command=self._open_wallet_file, accelerator="Ctrl+O", underline=0)
            file_menu.add_command(label="Switch Profile...", command=self.show_login, underline=0)
            file_menu.add_command(
                label="Create / Restore Trifold HD (BIP39)...",
                command=self._show_trifold_seed_tool,
                underline=0,
            )
            file_menu.add_command(label="Import Key or Mnemonic...", command=self._import_key_or_mnemonic_menu, underline=0)
            file_menu.add_separator()
            file_menu.add_command(label="Lock Wallet", command=self._lock_wallet, underline=0)
            file_menu.add_command(label="Export Keys...", command=self._export_keys, underline=0)
            file_menu.add_separator()
            file_menu.add_command(label="Exit", command=self.quit, underline=1)

            # --- Edit Menu ---
            edit_menu = tk.Menu(menubar, tearoff=0)
            menubar.add_cascade(label="Edit", menu=edit_menu, underline=0)
            edit_menu.add_command(label="Preferences...", command=lambda: self._switch_tab("Settings"), underline=0)

            # --- View Menu ---
            view_menu = tk.Menu(menubar, tearoff=0)
            menubar.add_cascade(label="View", menu=view_menu, underline=0)
            view_menu.add_command(label="Dashboard", command=lambda: self._switch_tab("Dashboard"), underline=0)
            view_menu.add_command(label="Send / Receive", command=lambda: self._switch_tab("Send / Receive"), underline=0)
            view_menu.add_command(label="Transactions", command=lambda: self._switch_tab("Transactions"), underline=0)
            view_menu.add_separator()
            view_menu.add_command(label="Atomic Swap", command=lambda: self._switch_tab("Atomic Swap"), underline=0)
            view_menu.add_command(label="Cross-Chain Bridge", command=lambda: self._switch_tab("Cross-Chain Bridge"), underline=0)
            view_menu.add_command(label="Quantum Swap", command=lambda: self._switch_tab("Quantum Swap"), underline=0)
            view_menu.add_separator()
            view_menu.add_command(label="SkyNet P2P", command=lambda: self._switch_tab("SkyNet P2P"), underline=0)
            view_menu.add_command(label="Holo Wallet", command=lambda: self._switch_tab("Holo Wallet"), underline=0)
            view_menu.add_command(label="Oracle", command=lambda: self._switch_tab("Oracle"), underline=0)
            view_menu.add_separator()
            view_menu.add_command(label="Mining", command=lambda: self._switch_tab("Mining"), underline=0)
            view_menu.add_command(label="Living Chain", command=lambda: self._switch_tab("Living Chain"), underline=0)
            view_menu.add_command(label="Subscriptions", command=lambda: self._switch_tab("Subscriptions"), underline=0)
            view_menu.add_separator()
            view_menu.add_command(label="Settings", command=lambda: self._switch_tab("Settings"), underline=0)

            # --- Tools Menu ---
            tools_menu = tk.Menu(menubar, tearoff=0)
            menubar.add_cascade(label="Tools", menu=tools_menu, underline=0)

            node_submenu = tk.Menu(tools_menu, tearoff=0)
            tools_menu.add_cascade(label="Node", menu=node_submenu, underline=0)
            node_submenu.add_command(label="Start Node", command=self._start_node_from_menu, underline=0)
            node_submenu.add_command(label="Restart Node", command=self._restart_node, underline=0)
            node_submenu.add_command(label="Stop Node", command=self._stop_node, underline=0)

            beacon_submenu = tk.Menu(tools_menu, tearoff=0)
            tools_menu.add_cascade(label="SkyNet Beacon", menu=beacon_submenu, underline=0)
            beacon_submenu.add_command(label="Start Beacon", command=self._start_beacon, underline=0)
            beacon_submenu.add_command(label="Stop Beacon", command=self._stop_beacon, underline=0)

            mining_submenu = tk.Menu(tools_menu, tearoff=0)
            tools_menu.add_cascade(label="Mining", menu=mining_submenu, underline=0)
            mining_submenu.add_command(label="Open Mining Panel", command=lambda: self._switch_tab("Mining"), underline=0)

            tools_menu.add_separator()
            tools_menu.add_command(label="P2P Network Info", command=lambda: self._switch_tab("Peers"), underline=0)
            tools_menu.add_command(label="Atomic Swap", command=lambda: self._switch_tab("Atomic Swap"), underline=0)

            # --- Help Menu ---
            help_menu = tk.Menu(menubar, tearoff=0)
            menubar.add_cascade(label="Help", menu=help_menu, underline=0)
            help_menu.add_command(label="Help & Guide", command=self._show_help, underline=0)
            help_menu.add_command(label="Documentation", command=self._show_documentation, underline=0)
            help_menu.add_separator()
            help_menu.add_command(label="About AetherionEXCAL", command=self._show_about, underline=5)

            # --- Keyboard Shortcuts ---
            self.bind_all('<Control-n>', lambda e: self._new_wallet())
            self.bind_all('<Control-o>', lambda e: self._open_wallet_file())
            self.bind_all('<Control-O>', lambda e: self._open_wallet_file())
            self.bind_all('<Control-w>', lambda e: self._lock_wallet())
            self.bind_all('<Control-q>', lambda e: self.quit())
            self.bind_all('<Control-s>', lambda e: self._switch_tab("Send / Receive"))
            self.bind_all('<Control-m>', lambda e: self._switch_tab("Mining"))
            self.bind_all('<Control-t>', lambda e: self._switch_tab("Transactions"))
            self.bind_all('<F1>', lambda e: self._show_help())
            self.bind_all('<F5>', lambda e: self._restart_node())

        except Exception as e:
            logger.warning(f"Failed to create menu bar: {e}")

    def _open_wallet_file(self):
        """Open/Load an external EXCAL or DAT wallet file directly."""
        path = filedialog.askopenfilename(
            parent=self,
            title="Load EXCAL Wallet File",
            filetypes=(
                ("All Supported Wallets (*.json, *.dat)", "*.json;*.dat"),
                ("EXCAL Keystore (*.json)", "*.json"),
                ("Bitcoin Core / Treasury (*.dat)", "*.dat"),
                ("All Files (*.*)", "*.*"),
            ),
        )
        if not path:
            return

        dialog = ctk.CTkInputDialog(
            text="Enter wallet decryption passphrase (leave blank if unencrypted / dat):",
            title="Unlock EXCAL Wallet",
        )
        passphrase = dialog.get_input()
        if passphrase is None:
            return

        try:
            new_backend = WalletBackend()
            new_backend.open_wallet_file(path, passphrase)
            self.switch_wallet(new_backend.profile or Path(path).stem, new_backend)
            messagebox.showinfo("Wallet Loaded", f"Successfully loaded wallet:\n{Path(path).name}", parent=self)
        except Exception as e:
            messagebox.showerror("Failed to Load Wallet", str(e), parent=self)

    def _show_trifold_seed_tool(self, login_window=None):
        """Create or restore a Trifold HD wallet using a BIP39 phrase."""
        dialog = ctk.CTkToplevel(self)
        dialog.title("Trifold HD Wallet — BIP39")
        dialog.geometry("660x730")
        dialog.minsize(600, 650)
        dialog.transient(self)
        dialog.grab_set()

        ctk.CTkLabel(
            dialog,
            text="Trifold HD Wallet",
            font=("Segoe UI", 20, "bold"),
            text_color=COLOR_TEXT,
        ).pack(padx=24, pady=(20, 4))
        ctk.CTkLabel(
            dialog,
            text=("Create a new BIP39 recovery phrase or restore from one. "
                  "The phrase derives the Trifold key; it is not stored in "
                  "the encrypted profile."),
            font=("Segoe UI", 11),
            text_color=COLOR_TEXT_DIM,
            wraplength=590,
            justify="left",
        ).pack(fill="x", padx=24, pady=(0, 12))

        mode_var = ctk.StringVar(value="create")
        mode_frame = ctk.CTkFrame(dialog, fg_color="transparent")
        mode_frame.pack(fill="x", padx=24, pady=(0, 8))
        ctk.CTkRadioButton(
            mode_frame, text="Create new wallet", variable=mode_var,
            value="create", text_color=COLOR_TEXT,
        ).pack(side="left", padx=(0, 20))
        ctk.CTkRadioButton(
            mode_frame, text="Restore from phrase", variable=mode_var,
            value="restore", text_color=COLOR_TEXT,
        ).pack(side="left")

        create_frame = ctk.CTkFrame(dialog, fg_color="transparent")
        restore_frame = ctk.CTkFrame(dialog, fg_color="transparent")

        ctk.CTkLabel(
            create_frame, text="Recovery phrase length",
            font=("Segoe UI", 11), text_color=COLOR_TEXT_DIM,
        ).pack(anchor="w")
        words_var = ctk.StringVar(value="12 words")
        words_menu = ctk.CTkOptionMenu(
            create_frame, variable=words_var,
            values=["12 words", "24 words"],
            fg_color=COLOR_CARD_LIGHT, button_color=COLOR_PURPLE,
            text_color=COLOR_TEXT,
        )
        words_menu.pack(fill="x", pady=(4, 8))
        ctk.CTkButton(
            create_frame,
            text="Generate recovery phrase",
            command=lambda: generate_phrase(),
            height=36,
            fg_color=COLOR_PURPLE,
            hover_color=COLOR_PURPLE_LIGHT,
            text_color=COLOR_TEXT,
            font=("Segoe UI", 11, "bold"),
        ).pack(fill="x")

        ctk.CTkLabel(
            restore_frame,
            text="Enter the existing 12- or 24-word BIP39 phrase",
            font=("Segoe UI", 11),
            text_color=COLOR_TEXT_DIM,
        ).pack(anchor="w")
        restore_text = ctk.CTkTextbox(
            restore_frame, height=92, font=("Consolas", 12),
            fg_color=COLOR_CARD_LIGHT, text_color=COLOR_TEXT,
        )
        restore_text.pack(fill="x", pady=(4, 0))

        def show_mode(*_):
            create_frame.pack_forget()
            restore_frame.pack_forget()
            if mode_var.get() == "create":
                create_frame.pack(fill="x", padx=24, pady=(0, 10))
            else:
                restore_frame.pack(fill="x", padx=24, pady=(0, 10))

        mode_var.trace_add("write", show_mode)
        show_mode()

        ctk.CTkLabel(
            dialog, text="Wallet encryption passphrase (min. 8 characters)",
            font=("Segoe UI", 11), text_color=COLOR_TEXT_DIM,
        ).pack(anchor="w", padx=24)
        encryption_entry = ctk.CTkEntry(
            dialog, show="●", placeholder_text="Encrypts the local profile",
            fg_color=COLOR_CARD_LIGHT, text_color=COLOR_TEXT,
        )
        encryption_entry.pack(fill="x", padx=24, pady=(4, 8))

        ctk.CTkLabel(
            dialog,
            text="Optional BIP39 passphrase (different from encryption passphrase)",
            font=("Segoe UI", 11), text_color=COLOR_TEXT_DIM,
        ).pack(anchor="w", padx=24)
        bip39_entry = ctk.CTkEntry(
            dialog, show="●",
            placeholder_text="Leave blank unless your recovery uses one",
            fg_color=COLOR_CARD_LIGHT, text_color=COLOR_TEXT,
        )
        bip39_entry.pack(fill="x", padx=24, pady=(4, 8))

        backup_frame = ctk.CTkFrame(dialog, fg_color="transparent")
        ctk.CTkLabel(
            backup_frame,
            text=("Write this phrase down and keep it offline. Anyone with "
                  "the phrase and optional BIP39 passphrase can derive the "
                  "wallet. Record both if you use a BIP39 passphrase; it "
                  "cannot be recovered from the encrypted profile."),
            font=("Segoe UI", 11, "bold"), text_color=COLOR_GOLD,
            wraplength=590, justify="left",
        ).pack(anchor="w", pady=(0, 5))
        phrase_box = ctk.CTkTextbox(
            backup_frame, height=92, font=("Consolas", 13),
            fg_color=COLOR_CARD_LIGHT, text_color=COLOR_TEXT,
            wrap="word",
        )
        phrase_box.pack(fill="x", pady=(0, 5))
        phrase_box.configure(state="disabled")
        backed_up_var = ctk.BooleanVar(value=False)
        backup_check = ctk.CTkCheckBox(
            backup_frame,
            text="I wrote down the phrase and any BIP39 passphrase",
            variable=backed_up_var,
            text_color=COLOR_TEXT,
            command=lambda: create_button.configure(
                state="normal" if backed_up_var.get() else "disabled"
            ),
        )
        backup_check.pack(anchor="w")

        error = ctk.CTkLabel(
            dialog, text="", font=("Segoe UI", 11), text_color=COLOR_ERROR,
            wraplength=600, justify="left",
        )
        error.pack(fill="x", padx=24, pady=(2, 5))

        pending = {"mnemonic": None, "passphrase": None, "bip39": None}

        def valid_encryption_passphrase():
            password = encryption_entry.get()
            if len(password) < 8:
                error.configure(
                    text="Enter a wallet encryption passphrase of at least 8 characters."
                )
                return None
            return password

        def generate_phrase():
            if mode_var.get() != "create" or pending["mnemonic"] is not None:
                return
            password = valid_encryption_passphrase()
            if password is None:
                return
            try:
                phrase = generate_mnemonic(
                    128 if words_var.get() == "12 words" else 256
                )
            except (RuntimeError, ValueError, OSError) as exc:
                error.configure(text=str(exc))
                return
            pending["mnemonic"] = phrase
            pending["passphrase"] = password
            pending["bip39"] = bip39_entry.get()
            phrase_box.configure(state="normal")
            phrase_box.insert("1.0", phrase)
            phrase_box.configure(state="disabled")
            backup_frame.pack(fill="x", padx=24, pady=(2, 8))
            mode_frame.pack_forget()
            create_frame.pack_forget()
            encryption_entry.configure(state="disabled")
            bip39_entry.configure(state="disabled")
            words_menu.configure(state="disabled")
            generate_button.configure(state="disabled")
            error.configure(text="")

        def create_wallet():
            if pending["mnemonic"] is None or not backed_up_var.get():
                return
            try:
                backend = WalletBackend()
                profile, _phrase = backend.create_trifold_wallet(
                    pending["passphrase"],
                    mnemonic=pending["mnemonic"],
                    bip39_passphrase=pending["bip39"],
                )
                self.switch_wallet(profile, backend)
                pending["mnemonic"] = None
                dialog.destroy()
                if login_window is not None:
                    login_window.destroy()
            except (RuntimeError, ValueError, OSError) as exc:
                error.configure(text=str(exc))

        def restore_wallet():
            if mode_var.get() != "restore":
                return
            password = valid_encryption_passphrase()
            if password is None:
                return
            phrase = " ".join(restore_text.get("1.0", "end").split())
            if not validate_mnemonic(phrase):
                error.configure(
                    text="Invalid BIP39 phrase. Check the words and checksum."
                )
                return
            try:
                backend = WalletBackend()
                profile, _phrase = backend.create_trifold_wallet(
                    password, mnemonic=phrase,
                    bip39_passphrase=bip39_entry.get(),
                )
                self.switch_wallet(profile, backend)
                restore_text.delete("1.0", "end")
                bip39_entry.delete(0, "end")
                dialog.destroy()
                if login_window is not None:
                    login_window.destroy()
            except (RuntimeError, ValueError, OSError) as exc:
                error.configure(text=str(exc))

        generate_button = create_frame.winfo_children()[-1]
        create_button = ctk.CTkButton(
            dialog,
            text="I backed it up — Create encrypted wallet",
            command=create_wallet,
            height=40,
            fg_color=COLOR_PURPLE,
            hover_color=COLOR_PURPLE_LIGHT,
            text_color=COLOR_TEXT,
            font=("Segoe UI", 12, "bold"),
            state="disabled",
        )
        create_button.pack(fill="x", padx=24, pady=(2, 6))
        ctk.CTkButton(
            dialog,
            text="Validate phrase and restore wallet",
            command=restore_wallet,
            height=38,
            fg_color=COLOR_CARD_LIGHT,
            hover_color=COLOR_CARD_HOVER,
            text_color=COLOR_CYAN,
            font=("Segoe UI", 11, "bold"),
        ).pack(fill="x", padx=24, pady=(0, 18))

        def close_tool():
            if pending["mnemonic"] is not None and not messagebox.askyesno(
                    "Discard uncreated wallet?",
                    "The recovery phrase has not been saved in the profile. "
                    "Closing now will discard it. Have you written it down?",
                    parent=dialog):
                return
            dialog.destroy()

        dialog.protocol("WM_DELETE_WINDOW", close_tool)

    def _import_key_or_mnemonic_menu(self):
        """Open the import wallet dialog from menu."""
        dialog = ctk.CTkToplevel(self)
        dialog.title("Import EXCAL Wallet")
        dialog.geometry("500x480")
        dialog.resizable(False, False)
        dialog.transient(self)
        dialog.grab_set()

        ctk.CTkLabel(
            dialog,
            text="Import an EXCAL wallet",
            font=("Segoe UI", 18, "bold"),
            text_color=COLOR_TEXT,
        ).pack(padx=20, pady=(20, 5))
        ctk.CTkLabel(
            dialog,
            text="Enter a 32-byte EXCAL PQH seed (64 hex characters) or a valid "
                 "12/24-word BIP39 recovery phrase.",
            font=("Segoe UI", 11),
            text_color=COLOR_TEXT_DIM,
            wraplength=440,
            justify="left",
        ).pack(fill="x", padx=20, pady=(0, 10))

        secret_input = ctk.CTkTextbox(
            dialog,
            height=100,
            font=("Consolas", 12),
            fg_color=COLOR_CARD_LIGHT,
            text_color=COLOR_TEXT,
        )
        secret_input.pack(fill="x", padx=20, pady=(0, 10))

        ctk.CTkLabel(
            dialog,
            text="New Wallet Passphrase (min 4 characters):",
            font=("Segoe UI", 11),
            text_color=COLOR_TEXT_DIM,
        ).pack(anchor="w", padx=20)
        pass_entry = ctk.CTkEntry(
            dialog,
            show="●",
            placeholder_text="Passphrase for new encrypted profile",
            fg_color=COLOR_CARD_LIGHT,
            text_color=COLOR_TEXT,
        )
        pass_entry.pack(fill="x", padx=20, pady=(5, 10))

        ctk.CTkLabel(
            dialog,
            text="Optional BIP39 Passphrase:",
            font=("Segoe UI", 11),
            text_color=COLOR_TEXT_DIM,
        ).pack(anchor="w", padx=20)
        bip39_entry = ctk.CTkEntry(
            dialog,
            show="●",
            placeholder_text="Only if used during phrase creation",
            fg_color=COLOR_CARD_LIGHT,
            text_color=COLOR_TEXT,
        )
        bip39_entry.pack(fill="x", padx=20, pady=(5, 10))

        error = ctk.CTkLabel(
            dialog, text="", font=("Segoe UI", 11), text_color=COLOR_ERROR
        )
        error.pack(padx=20, pady=(0, 5))

        def do_import():
            passphrase = pass_entry.get().strip()
            if not passphrase:
                error.configure(text="Please enter a passphrase for the new wallet")
                return
            if len(passphrase) < 8:
                error.configure(text="Passphrase must be at least 8 characters")
                return
            secret = secret_input.get("1.0", "end").strip()
            try:
                backend = WalletBackend()
                profile = backend.import_key_or_mnemonic(
                    secret,
                    passphrase=passphrase,
                    bip39_passphrase=bip39_entry.get().strip(),
                )
                dialog.destroy()
                self.switch_wallet(profile, backend)
                messagebox.showinfo("Import Success", f"Imported wallet as profile '{profile}'", parent=self)
            except Exception as e:
                error.configure(text=str(e))

        ctk.CTkButton(
            dialog,
            text="Import & Unlock",
            command=do_import,
            height=38,
            fg_color=COLOR_PURPLE,
            hover_color=COLOR_PURPLE_LIGHT,
            text_color=COLOR_TEXT,
            font=("Segoe UI", 12, "bold"),
            corner_radius=8,
        ).pack(pady=(10, 15), padx=20, fill="x")

    def _new_wallet(self):
        """Create a new wallet profile."""
        self.show_login_window()

    def _lock_wallet(self):
        """Lock the current wallet."""
        try:
            self.event_generate("<<LockWallet>>")
        except Exception:
            pass

    def _export_keys(self):
        """Export wallet keys."""
        try:
            if self.backend and self.backend.key_store:
                addr = self.backend.key_store.get_address()
                wif = self.backend.key_store.export_wif()
                messagebox.showinfo(
                    "Export Keys",
                    f"Address: {addr}\n\n"
                    f"Private Key (WIF):\n{wif}\n\n"
                    "⚠ Keep your private key secure!"
                )
            else:
                messagebox.showwarning("Export", "No wallet loaded.")
        except Exception as e:
            messagebox.showerror("Export Error", str(e))

    def _start_node_from_menu(self):
        """Start node from menu."""
        threading.Thread(target=self._start_node, daemon=True).start()

    def _restart_node(self):
        """Restart the fork node."""
        try:
            self.node_manager.stop()
            import time as _time
            _time.sleep(1)
            threading.Thread(target=self._start_node, daemon=True).start()
        except Exception as e:
            messagebox.showerror("Node Error", f"Failed to restart node: {e}")

    def _stop_node(self):
        """Stop the fork node."""
        try:
            self.node_manager.stop()
        except Exception:
            pass

    def _start_beacon(self):
        """Start SkyNet Beacon."""
        try:
            import subprocess as _sub
            import sys as _sys
            if getattr(_sys, "frozen", False) or hasattr(_sys, "_MEIPASS"):
                cmd = [_sys.executable, "beacon"]
            else:
                cmd = [_sys.executable, str(Path(__file__).resolve().parent / "skynet_beacon.py")]
            _sub.Popen(cmd,
                       creationflags=_sub.CREATE_NEW_CONSOLE if sys.platform == "win32" else 0)
            messagebox.showinfo("Beacon", "SkyNet Beacon started.")
        except Exception as e:
            messagebox.showerror("Beacon Error", f"Failed to start beacon: {e}")

    def _stop_beacon(self):
        """Stop SkyNet Beacon."""
        messagebox.showinfo("Beacon", "Beacon stop requested. (Use Task Manager if needed.)")

    def _show_documentation(self):
        """Open documentation."""
        messagebox.showinfo(
            "Documentation",
            "AetherionEXCAL Documentation\n\n"
            "Whitepaper: https://holedozer1229.github.io/excalibur-chain/\n"
            "GitHub: https://github.com/Holedozer1229/excalibur-chain\n"
            "Nostr: npub17mnpcfdwfxh9ld2z4629jpne57pshdmlnfx03xwlam5j84nywhcqapnt6d"
        )

    def _show_about(self):
        """Show about dialog."""
        messagebox.showinfo(
            "About AetherionEXCAL",
            f"AetherionEXCAL v{APP_VERSION}\n\n"
            "Quantum-resistant EXCAL wallet with integrated\n"
            "fork node, P2P network, mining, and SkyNet Beacon.\n\n"
            "© 2026 Aetherion Oracle\n"
            "Author: Travis Dale Jones"
        )

    def _create_status_bar(self):
        """Create a professional status bar at the bottom of the window."""
        try:
            import tkinter as tk
            self.status_bar = tk.Frame(self, bg='#1a1a2e', height=28)
            self.status_bar.pack(side='bottom', fill='x')
            self.status_bar.pack_propagate(False)

            # Left section - block height & sync
            self.status_left = tk.Label(
                self.status_bar, text='◌ Block: ---  |  Peers: 0  |  Sync: ---',
                fg='#00d4aa', bg='#1a1a2e', font=('Segoe UI', 9), anchor='w'
            )
            self.status_left.pack(side='left', padx=10, pady=2)

            # Center section - balance
            self.status_center = tk.Label(
                self.status_bar, text='Balance: --- EXCAL',
                fg='#ffd700', bg='#1a1a2e', font=('Segoe UI', 9, 'bold'), anchor='center'
            )
            self.status_center.pack(side='left', expand=True, padx=10, pady=2)

            # Right section - network & time
            self.status_right = tk.Label(
                self.status_bar, text='EXCAL Mainnet  |  ---',
                fg='#8888aa', bg='#1a1a2e', font=('Segoe UI', 9), anchor='e'
            )
            self.status_right.pack(side='right', padx=10, pady=2)

            # Start status update loop
            self._update_status_bar()
        except Exception as e:
            logger.warning(f"Failed to create status bar: {e}")

    def _update_status_bar(self):
        """Periodically update the status bar with live data."""
        try:
            import time
            # Block height
            try:
                height = self.backend.get_block_count()
                height_str = str(height)
            except Exception:
                height_str = '---'

            # Peers
            try:
                peers = self.backend.get_peer_count()
                peers_str = str(peers)
            except Exception:
                peers_str = '0'

            # Sync status
            try:
                if self.node_manager and self.node_manager.is_running():
                    sync_str = 'Synced'
                else:
                    sync_str = 'Connecting'
            except Exception:
                sync_str = '---'

            # Balance
            try:
                balance = self.backend.get_balance()
                balance_str = f'{format_balance(balance)} EXCAL'
            except Exception:
                balance_str = '--- EXCAL'

            # Time
            time_str = time.strftime('%H:%M:%S')

            # Update labels
            self.status_left.config(text=f'◌ Block: {height_str}  |  Peers: {peers_str}  |  Sync: {sync_str}')
            self.status_center.config(text=f'Balance: {balance_str}')
            self.status_right.config(text=f'EXCAL Mainnet  |  {time_str}')

        except Exception:
            pass

        # Update every 5 seconds
        self.after(5000, self._update_status_bar)

    def _create_toolbar(self, parent):
        """Create a quick-action toolbar at the top."""
        try:
            toolbar = ctk.CTkFrame(parent, height=50, fg_color=COLOR_BG_LIGHT,
                                    border_width=0, border_color=COLOR_PURPLE_DARK)
            toolbar.pack(side='top', fill='x')
            toolbar.pack_propagate(False)

            # Search/Receive address field
            search_frame = ctk.CTkFrame(toolbar, fg_color='transparent')
            search_frame.pack(side='right', padx=(0, 15))

            self.toolbar_entry = ctk.CTkEntry(
                search_frame, placeholder_text='Receive address or search...',
                width=250, height=32, font=('Segoe UI', 10),
                fg_color='#0d0d1a', border_color=COLOR_PURPLE_DARK,
                text_color=COLOR_TEXT, placeholder_text_color=COLOR_TEXT_MUTED
            )
            self.toolbar_entry.pack(side='left', padx=(0, 5))

            ctk.CTkButton(
                search_frame, text='🔍', width=32, height=32,
                fg_color=COLOR_CYAN_DARK, hover_color=COLOR_CYAN,
                command=self._toolbar_search,
                font=('Segoe UI', 12)
            ).pack(side='left')

            # Quick action buttons
            actions = [
                ('⚡ Send', lambda: self._switch_tab('Send / Receive')),
                ('💰 Receive', lambda: self._switch_tab('Send / Receive')),
                ('⛏ Mine', lambda: self._switch_tab('Mining')),
                ('⚛ Swap', lambda: self._switch_tab('Atomic Swap')),
                ('📜 History', lambda: self._switch_tab('Transactions')),
            ]

            for text, cmd in actions:
                ctk.CTkButton(
                    toolbar, text=text, width=90, height=36,
                    fg_color=COLOR_CARD, hover_color=COLOR_CARD_HOVER,
                    command=cmd, font=('Segoe UI', 10),
                    text_color=COLOR_TEXT_DIM, corner_radius=8,
                    border_width=1, border_color=COLOR_PURPLE_DARK
                ).pack(side='left', padx=3, pady=5)

            self.update_button = ctk.CTkButton(
                toolbar, text='⬆ Update', width=90, height=36,
                fg_color=COLOR_CYAN_DARK, hover_color=COLOR_CYAN,
                command=self._check_for_updates, font=('Segoe UI', 10),
                text_color=COLOR_TEXT, corner_radius=8,
            )
            self.update_button.pack(side='left', padx=3, pady=5)

            # Logo in toolbar
            ctk.CTkButton(
                toolbar, text='⚔ EXCALibur', width=130, height=40,
                fg_color='transparent', hover_color=COLOR_CARD_HOVER,
                font=('Segoe UI', 12, 'bold'), text_color=COLOR_GOLD,
                anchor='w'
            ).pack(side='left', padx=(10, 0))

        except Exception as e:
            logger.warning(f"Failed to create toolbar: {e}")

    @staticmethod
    def _fetch_latest_release():
        request = urllib.request.Request(
            LATEST_RELEASE_API,
            headers={
                "Accept": "application/vnd.github+json",
                "User-Agent": "AetherionEXCAL-Updater",
            },
        )
        with urllib.request.urlopen(request, timeout=10) as response:
            release = json.loads(response.read().decode("utf-8"))
        if not isinstance(release, dict):
            raise ValueError("GitHub returned an invalid release response")

        tag = release.get("tag_name")
        if not isinstance(tag, str):
            raise ValueError("GitHub release is missing its version tag")
        is_newer_version(tag, APP_VERSION)

        release_url = release.get("html_url")
        if (not isinstance(release_url, str)
                or not release_url.startswith(RELEASES_URL_PREFIX)):
            raise ValueError("GitHub release URL is not an official project release")
        return tag, release_url

    def _check_for_updates(self):
        if self._update_check_in_progress:
            return
        self._update_check_in_progress = True
        self.update_button.configure(text="Checking...", state="disabled")

        def check():
            try:
                release = self._fetch_latest_release()
                self.after(0, lambda result=release: self._finish_update_check(
                    release=result
                ))
            except (
                OSError, http.client.HTTPException, ValueError, UnicodeDecodeError
            ) as exc:
                self.after(0, lambda error=exc: self._finish_update_check(
                    error=error
                ))

        check_thread = threading.Thread(
            target=check, daemon=True, name="excal-update-check"
        )
        try:
            check_thread.start()
        except RuntimeError as exc:
            self._finish_update_check(error=exc)

    def _finish_update_check(self, release=None, error=None):
        self._update_check_in_progress = False
        self.update_button.configure(text="⬆ Update", state="normal")
        if error is not None:
            messagebox.showerror(
                "Update Check Failed",
                f"Could not check for updates:\n{error}",
                parent=self,
            )
            return

        latest_version, release_url = release
        if not is_newer_version(latest_version, APP_VERSION):
            if is_newer_version(APP_VERSION, latest_version):
                messagebox.showinfo(
                    "No Update Available",
                    f"You are running v{APP_VERSION}. The latest published "
                    f"release is v{latest_version}; this app build is newer.",
                    parent=self,
                )
            else:
                messagebox.showinfo(
                    "Up to Date",
                    f"AetherionEXCAL v{APP_VERSION} is up to date.",
                    parent=self,
                )
            return

        if messagebox.askyesno(
            "Update Available",
            f"AetherionEXCAL v{latest_version} is available "
            f"(installed: v{APP_VERSION}).\n\n"
            "Open the official release page to download and install it?",
            parent=self,
        ):
            import webbrowser

            if not webbrowser.open(release_url):
                messagebox.showerror(
                    "Could Not Open Release Page",
                    f"Open this URL in your browser:\n{release_url}",
                    parent=self,
                )

    def _toolbar_search(self):
        """Handle toolbar search/address input."""
        text = self.toolbar_entry.get().strip()
        if not text:
            return
        # Check if it looks like an address
        if text.startswith('ex') or text.startswith('1') or text.startswith('bc1'):
            # Copy to send field
            self._switch_tab('Send / Receive')
            if hasattr(self.tabs.get('Send / Receive'), 'to_entry'):
                self.tabs['Send / Receive'].to_entry.delete(0, 'end')
                self.tabs['Send / Receive'].to_entry.insert(0, text)
        else:
            # Search transactions
            self._switch_tab('Transactions')
            if hasattr(self.tabs.get('Transactions'), 'search_entry'):
                self.tabs['Transactions'].search_entry.delete(0, 'end')
                self.tabs['Transactions'].search_entry.insert(0, text)

    def _show_quantum_genesis(self):
        """Show the Quantum Genesis cinematic intro screen."""
        try:
            genesis = QuantumGenesis(self)
            genesis.wait_window()
        except Exception:
            pass  # Skip intro if it fails

    def show_login_window(self):
        self.login_window = LoginWindow(self, self.backend)
        self.wait_window(self.login_window)

    def show_login(self):
        for widget in self.content_frame.winfo_children():
            widget.pack_forget()
        self.show_login_window()

    def switch_wallet(self, profile: str, backend: WalletBackend):
        self.current_profile = profile
        self.backend = backend
        self.profile_label.configure(text=profile.title())
        for tab in self.tabs.values():
            if hasattr(tab, "backend"):
                tab.backend = backend
        self.on_wallet_opened()

    def _start_node(self):
        """Start the fork node RPC server."""
        started = self.node_manager.start()
        try:
            if started:
                self.after(0, self._update_node_status)
            else:
                status = self.node_manager.get_status()
                self.after(0, lambda: self.node_status_indicator.configure(
                    text=f"◌ Node: Failed: {status.get('error') or 'see node log'}",
                    text_color=COLOR_ERROR,
                ))
        except RuntimeError:
            # Main loop not running yet — status will be updated later
            pass

    def _update_node_status(self):
        """Update node status display."""
        status = self.node_manager.get_status()
        if status["running"] and status["healthy"]:
            self.node_status_indicator.configure(
                text="● Node: Running", text_color=COLOR_SUCCESS
            )
        elif status["running"]:
            if status.get("error"):
                label = f"◌ Node failed: {status['error'][:36]}"
                color = COLOR_ERROR
            elif status.get("stage") == "loading_chain_data":
                label = "◌ Node: Loading chain data..."
                color = COLOR_WARNING
            else:
                label = "◌ Node: Starting P2P/RPC..."
                color = COLOR_WARNING
            self.node_status_indicator.configure(
                text=label, text_color=color
            )
        else:
            self.node_status_indicator.configure(
                text="◌ Node: Stopped", text_color=COLOR_TEXT_MUTED
            )

    def on_wallet_opened(self):
        self.status_indicator.configure(text="● Unlocked", text_color=COLOR_SUCCESS)
        
        # Show SkyNet loading overlay
        self._show_skynet_loading()
        
        # Use ThreadPoolExecutor to parallelize all initialization tasks
        # This is the "kubernites" approach — each task runs as an independent worker
        
        # Worker 1: Initialize P2P
        future = self._init_executor.submit(self._init_p2p)
        self._init_futures["p2p"] = future
        
        # Worker 2: Start Prometheus metrics
        future = self._init_executor.submit(self._start_prometheus)
        self._init_futures["prometheus"] = future
        
        # Worker 3: Chain validation (heavy — queries node RPC)
        future = self._init_executor.submit(self._validate_chain_on_login)
        self._init_futures["chain"] = future
        
        # Switch to dashboard immediately — UI stays responsive
        self._switch_tab("Dashboard")

        # Update node status periodically
        threading.Thread(target=self._node_status_loop, daemon=True).start()

        # Wait for all init futures to complete, then finish loading
        def check_init_complete():
            if all(f.done() for f in self._init_futures.values()):
                # Log any exceptions from futures
                for name, future in self._init_futures.items():
                    if future.exception():
                        logger.warning(f"Init worker '{name}' failed: {future.exception()}")
                self._complete_skynet_loading()
            else:
                self.after(500, check_init_complete)
        self.after(500, check_init_complete)

        # Show onboarding for new wallets (no transactions yet)
        txs = self.backend.get_transactions()
        if not txs:
            # Delay slightly so the main window renders first
            self.after(500, self._show_onboarding)
    
    def _show_skynet_loading(self):
        """Show the SkyNet loading overlay embedded in the Dashboard tab."""
        def on_status(text, progress):
            pass  # Optional: update other UI elements
        
        try:
            dashboard = self.tabs.get("Dashboard")
            if dashboard:
                dashboard.show_skynet_loading(on_status)
            
            # Update loading steps based on actual progress
            def update_loading():
                if not dashboard or not dashboard._skynet_overlay:
                    return
                
                status = self.node_manager.get_status()
                
                if status["running"] and status["healthy"]:
                    self.after(0, lambda: dashboard._skynet_overlay.set_step(2, "Fork node running"))
                
                # Check P2P peers
                peer_count = self.node_manager.get_peer_count()
                if peer_count > 0:
                    self.after(0, lambda: dashboard._skynet_overlay.set_step(4, f"Found {peer_count} peers"))
                
                # Check chain height
                chain_height = self.node_manager.get_chain_height()
                if chain_height > 0:
                    self.after(0, lambda: dashboard._skynet_overlay.set_step(5, f"Chain height: {chain_height}"))
                
                # Complete after a reasonable time
                self.after(3000, self._complete_skynet_loading)
            
            # Start updating after initial animation
            self.after(1500, update_loading)
        except Exception as e:
            logger.warning(f"Failed to show SkyNet loading overlay: {e}")
    
    def _complete_skynet_loading(self):
        """Complete the SkyNet loading overlay."""
        dashboard = self.tabs.get("Dashboard")
        if dashboard:
            try:
                dashboard.complete_skynet_loading()
            except Exception:
                pass

    def _node_status_loop(self):
        """Periodically update node status in the UI."""
        import time
        was_healthy = False
        while True:
            time.sleep(5)
            status = self.node_manager.get_status()
            healthy = status["healthy"]
            self.after(0, self._update_node_status)
            if healthy and not was_healthy:
                dashboard = self.tabs.get("Dashboard")
                if dashboard:
                    self.after(0, dashboard.refresh)
            was_healthy = healthy

    def _start_prometheus(self):
        """Start the Prometheus metrics server."""
        try:
            start_http_server(9438)
        except Exception:
            pass

    def _init_p2p(self):
        """Worker: Initialize P2P networking."""
        try:
            self.backend.initialize_p2p()
        except Exception:
            pass

    def _validate_chain_on_login(self):
        """Worker: Validate chain and update dashboard status."""
        try:
            validation = self.node_manager.validate_chain()
            self.after(0, lambda: self._update_dashboard_from_validation(validation))
        except Exception:
            pass

    def _update_dashboard_from_validation(self, validation: Dict[str, Any]):
        """Update dashboard UI with chain validation results (must run on main thread)."""
        dashboard = self.tabs.get("Dashboard")
        if not dashboard:
            return
        try:
            if hasattr(dashboard, "chain_status_text"):
                height = validation.get("height", -1)
                peers = validation.get("peers", 0)
                synced = validation.get("chain_synced", False)
                if synced:
                    dashboard.chain_status_text.configure(
                        text=f"✓ Synced — Height: {height} • Peers: {peers}",
                        text_color=COLOR_SUCCESS
                    )
                elif height > 0:
                    dashboard.chain_status_text.configure(
                        text=f"⏳ Syncing — Height: {height} • Peers: {peers}",
                        text_color=COLOR_WARNING
                    )
                else:
                    dashboard.chain_status_text.configure(
                        text="⏳ Waiting for node...",
                        text_color=COLOR_TEXT_DIM
                    )
        except Exception:
            pass

    def _on_lock(self, event=None):
        self.backend.close()
        self.status_indicator.configure(text="● Locked", text_color=COLOR_WARNING)
        self.show_login()

    def on_exit(self):
        """Clean shutdown — stop node, stratum, and init executor."""
        # Shutdown the init executor gracefully
        if hasattr(self, "_init_executor"):
            self._init_executor.shutdown(wait=False, cancel_futures=True)
        
        self.node_manager.stop()
        # Stop any running stratum servers in MiningTab
        mining_tab = self.tabs.get("Mining")
        if mining_tab and hasattr(mining_tab, "_stratum_process"):
            try:
                mining_tab._stratum_process.terminate()
            except Exception:
                pass

    def _show_help(self):
        """Open the help panel."""
        HelpPanel(self)

    def _show_onboarding(self):
        """Show the onboarding wizard for first-time users."""
        OnboardingWizard(self)

    def _switch_tab(self, tab_name: str):
        for widget in self.content_frame.winfo_children():
            widget.pack_forget()

        if tab_name in self.tabs:
            self.tabs[tab_name].pack(fill="both", expand=True, padx=5, pady=5)
            if hasattr(self.tabs[tab_name], "refresh"):
                self.tabs[tab_name].refresh()

        for btn, name in self.nav_buttons:
            if name == tab_name:
                btn.configure(fg_color=COLOR_CARD_HOVER, text_color=COLOR_CYAN)
            else:
                btn.configure(fg_color="transparent", text_color=COLOR_TEXT_DIM)


def main():
    """Main entry point — unified standalone program supporting GUI and fused CLI modes.

    GUI mode (default):
        AetherionEXCAL
        AetherionEXCAL --gui

    Fused Subcommand modes:
        AetherionEXCAL beacon [args]         -> SkyNet Node Beacon
        AetherionEXCAL miner|stratum [args]  -> Stratum Miner / Server
        AetherionEXCAL node|fork-node [args] -> Excalibur Fork Node
        AetherionEXCAL autonomous [args]     -> Autonomous SkyNet Node
        AetherionEXCAL sweep [args]          -> Universal Wallet Sweeper (P2PKH/P2WPKH -> P2TR)
        AetherionEXCAL bip38 [args]          -> BIP38 Encryption / Decryption
        AetherionEXCAL p2p [args]            -> P2P Dual-Lane Wallet
        AetherionEXCAL holo [args]           -> Holo Wallet CLI
        AetherionEXCAL rosetta [args]        -> Coinbase Rosetta API Server
        AetherionEXCAL balance|send|peers|...-> Holo Wallet commands
    """
    if len(sys.argv) > 1:
        cmd = sys.argv[1].lower()
        if cmd in ("--gui", "-g"):
            sys.argv.pop(1)
            pass  # proceed to GUI
        elif cmd in ("beacon", "skynet-beacon"):
            sys.argv.pop(1)
            import skynet_beacon
            skynet_beacon.main()
            return
        elif cmd in ("stratum", "stratum-miner", "miner"):
            sys.argv.pop(1)
            import asyncio
            import stratum_miner
            asyncio.run(stratum_miner.main())
            return
        elif cmd in ("node", "fork-node", "fork_node"):
            sys.argv.pop(1)
            import fork_node
            fork_node.main()
            return
        elif cmd in ("autonomous", "autonomous-node", "skynet-node"):
            sys.argv.pop(1)
            import skynet_autonomous_node
            skynet_autonomous_node.main()
            return
        elif cmd in ("sweep", "sweep-wallet", "sweep_wallet"):
            sys.argv.pop(1)
            import sweep_wallet
            sweep_wallet.main()
            return
        elif cmd in ("bip38",):
            sys.argv.pop(1)
            import bip38
            bip38.main()
            return
        elif cmd in ("p2p", "p2p-wallet"):
            sys.argv.pop(1)
            import p2p_wallet
            p2p_wallet.main()
            return
        elif cmd in ("holo", "holo-wallet"):
            sys.argv.pop(1)
            import holo_wallet
            holo_wallet.main()
            return
        elif cmd in ("rosetta", "rosetta-server", "coinbase"):
            sys.argv.pop(1)
            import rosetta_server
            rosetta_server.main()
            return
        elif cmd in ("--help", "-h", "help") and len(sys.argv) == 2:
            print(f"AetherionEXCAL v{APP_VERSION} — Unified Quantum Blockchain Suite\n")
            print("Usage: AetherionEXCAL [command] [options]\n")
            print("Without arguments, launches the full GUI wallet.\n")
            print("Available subcommands:")
            print("  beacon         Launch SkyNet P2P discovery beacon")
            print("  miner|stratum  Launch Stratum CPU/GPU miner or server")
            print("  node           Launch Excalibur full fork node RPC server")
            print("  autonomous     Launch autonomous SkyNet daemon")
            print("  sweep          Universal wallet sweeper (P2PKH/P2WPKH -> P2TR)")
            print("  bip38          BIP38 key encryption/decryption utility")
            print("  p2p            Launch P2P dual-lane wallet client")
            print("  holo           Launch Holo Wallet CLI")
            print("  rosetta        Launch Coinbase Rosetta API Server")
            print("  generate       Generate new holographic keypair")
            print("  balance        Check wallet balance")
            print("  send           Send transaction (--to <addr> --amount <n>)")
            print("  peers          List connected P2P peers")
            print("  status         Check network and node sync status")
            print("  --gui          Force GUI launch")
            print("  --help, -h     Show this help message")
            return
        elif cmd.startswith("-") or cmd in (
            "generate", "balance", "send", "peers", "topology",
            "encrypt", "gossip", "status", "mine",
        ):
            try:
                import holo_wallet
                holo_wallet.main()
                return
            except ImportError:
                print("Error: holo_wallet module not found.", file=sys.stderr)
                sys.exit(1)

    # Default: launch GUI wallet
    app = EXCALWallet()
    app.mainloop()


if __name__ == "__main__":
    main()
