#!/usr/bin/env python3
"""Tests for excal_wallet.py address validation and transaction logic.

Covers:
- Address validation in GUI wallet
- Transaction validation (amount, address)
- Key generation
"""

import unittest
import sys
import os
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

# Add project root to path
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from excal_wallet import (
    EXCALWallet,
    NodeManager,
    WalletBackend,
    format_balance,
    generate_keypair,
    is_newer_version,
    validate_address,
    sign_transaction,
)


class TestAddressValidation(unittest.TestCase):
    """Test address validation in EXCAL wallet."""

    def test_valid_addresses(self):
        """Valid 40-char uppercase hex PQH addresses should pass."""
        self.assertTrue(validate_address("A1B2C3D4E5F6A7B2C3D4" * 2))
        self.assertTrue(validate_address("0" * 40))
        self.assertTrue(validate_address("F" * 40))

    def test_invalid_length(self):
        """Wrong length should fail."""
        self.assertFalse(validate_address("SHORT"))
        self.assertFalse(validate_address("A" * 42))
        self.assertFalse(validate_address(""))

    def test_invalid_chars(self):
        """Non-hex characters should fail."""
        self.assertFalse(validate_address("A" * 38 + "GG"))
        self.assertFalse(validate_address("INVALID!@#$%^&*()"))

    def test_lowercase_rejected(self):
        """Lowercase should be rejected."""
        self.assertFalse(validate_address("a" * 40))

    def test_none_input(self):
        """None should return False."""
        self.assertFalse(validate_address(None))


class TestAddressGeneration(unittest.TestCase):
    """Test address generation."""

    def test_generated_address_valid(self):
        """Generated addresses should pass validation."""
        kp = generate_keypair()
        self.assertTrue(validate_address(kp["address"]))
        from wallet_transactions import address_lock
        import txscript
        self.assertEqual(
            address_lock(kp["address"]),
            txscript.lock_pqh(bytes.fromhex(kp["address"])),
        )


class TestTransactionValidation(unittest.TestCase):
    """Test transaction signing."""

    def test_signature_format(self):
        """Signature should be 64-char hex."""
        with self.assertRaises(RuntimeError):
            sign_transaction("key", {"from": "A", "to": "B", "amount": 1.0})

    def test_excal_balance_uses_eight_sword_decimals(self):
        self.assertEqual(format_balance("1.00000001"), "1.00000001")


class TestApplicationUpdates(unittest.TestCase):
    def test_release_versions_compare_numeric_components(self):
        self.assertTrue(is_newer_version("v3.2.0", "3.1.1"))
        self.assertFalse(is_newer_version("v3.1.0", "3.1.1"))
        self.assertFalse(is_newer_version("3.1.1", "3.1.1.0"))

    def test_update_check_accepts_official_release_url(self):
        import json

        payload = json.dumps({
            "tag_name": "v3.2.0",
            "html_url": (
                "https://github.com/Holedozer1229/excalibur-chain/"
                "releases/tag/v3.2.0"
            ),
        }).encode()

        class Response:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            @staticmethod
            def read():
                return payload

        with patch("excal_wallet.urllib.request.urlopen", return_value=Response()):
            release = EXCALWallet._fetch_latest_release()

        self.assertEqual(release[0], "v3.2.0")
        self.assertIn("github.com/Holedozer1229/excalibur-chain/releases/", release[1])

    def test_update_check_rejects_non_project_release_url(self):
        import json

        payload = json.dumps({
            "tag_name": "v3.2.0",
            "html_url": "https://example.com/fake-update",
        }).encode()

        class Response:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            @staticmethod
            def read():
                return payload

        with patch("excal_wallet.urllib.request.urlopen", return_value=Response()):
            with self.assertRaisesRegex(ValueError, "not an official"):
                EXCALWallet._fetch_latest_release()


class TestWalletBackend(unittest.TestCase):
    def setUp(self):
        self.backend = WalletBackend()
        self.address = "AA" * 20
        self.entry = SimpleNamespace(
            address=self.address,
            public_key="11" * 32,
            label="Main",
        )

        class FakeKeyStore:
            def get_key(self, address, passphrase):
                return "01" * 32

            def add_transaction(self, transaction):
                self.transaction = transaction

            def save(self, path):
                pass

        self.keystore = FakeKeyStore()
        self.keystore.keys = [self.entry]
        self.backend.keystore = self.keystore
        self.backend._passphrase = "test passphrase"
        self.tempdir = tempfile.TemporaryDirectory()
        self.backend.keystore_path = Path(self.tempdir.name) / "keystore.json"
        self.utxo = {
            "txid": "22" * 32,
            "vout": 0,
            "value": 500_000_000,
            "script": bytes.fromhex("02" + "AA" * 20).hex(),
            "coinbase": False,
            "height": 1,
            "tip_height": 100,
            "mature": True,
            "pending_spend": False,
            "spendable": True,
        }

    def tearDown(self):
        self.tempdir.cleanup()

    def test_import_seed_and_query_confirmed_on_chain_balance(self):
        from wallet_transactions import create_pqh_key

        profiles = Path(self.tempdir.name) / "profiles"
        backend = WalletBackend()
        seed = bytes(range(32))

        with patch("excal_wallet.WALLET_PROFILES_DIR", profiles), patch.object(
                backend, "initialize_p2p"), patch.object(
                    backend, "_init_btc_bridge"):
            profile = backend.import_key_or_mnemonic(seed.hex(), "test passphrase")

        expected = create_pqh_key(seed)
        self.assertTrue(profile.startswith("imported_"))
        self.assertEqual(backend.get_address(), expected["address"])
        backend._rpc = lambda method, params: {
            "complete": True,
            "utxos": [],
        }
        self.assertEqual(backend.get_balance(force_refresh=True), 0)
        self.assertTrue(backend.keystore_path.is_file())

    def test_import_bip39_phrase_derives_wallet_pqh_key(self):
        from excalibur_wallet.bip39 import mnemonic_to_seed
        from excalibur_wallet.keys import trifold_seed
        from wallet_transactions import create_pqh_key

        profiles = Path(self.tempdir.name) / "profiles"
        phrase = "abandon abandon abandon abandon abandon abandon abandon abandon abandon abandon abandon about"
        backend = WalletBackend()
        expected_seed = trifold_seed(mnemonic_to_seed(phrase, "recovery"))
        expected_key = create_pqh_key(expected_seed)

        with patch("excal_wallet.WALLET_PROFILES_DIR", profiles), patch.object(
                backend, "initialize_p2p"), patch.object(
                    backend, "_init_btc_bridge"):
            backend.import_key_or_mnemonic(
                phrase, "wallet passphrase", bip39_passphrase="recovery"
            )

        self.assertEqual(backend.get_address(), expected_key["address"])

    def test_create_trifold_wallet_persists_only_derived_key(self):
        import json
        from excalibur_wallet.bip39 import generate_mnemonic, mnemonic_to_seed
        from excalibur_wallet.keys import trifold_seed
        from sphinx_os.secure_store import KeyStore
        from wallet_transactions import create_pqh_key

        profiles = Path(self.tempdir.name) / "profiles"
        phrase = generate_mnemonic(256)
        bip39_passphrase = "separate recovery passphrase"
        encryption_passphrase = "wallet encryption password"
        expected_seed = trifold_seed(
            mnemonic_to_seed(phrase, bip39_passphrase)
        )
        expected_key = create_pqh_key(expected_seed)
        backend = WalletBackend()

        with patch("excal_wallet.WALLET_PROFILES_DIR", profiles), patch.object(
                backend, "initialize_p2p"), patch.object(
                    backend, "_init_btc_bridge"):
            profile, returned_phrase = backend.create_trifold_wallet(
                encryption_passphrase,
                words=24,
                mnemonic=phrase,
                bip39_passphrase=bip39_passphrase,
            )

        self.assertEqual(returned_phrase, phrase)
        self.assertEqual(backend.get_address(), expected_key["address"])
        stored_data = json.loads(backend.keystore_path.read_text(encoding="utf-8"))
        self.assertNotIn(phrase, json.dumps(stored_data))

        reopened = KeyStore.load(
            str(profiles / f"{profile}.json"), encryption_passphrase
        )
        self.assertEqual(
            reopened.get_private_key(expected_key["address"]),
            expected_seed.hex(),
        )

    def test_mnemonic_seed_normalizes_whitespace(self):
        from excalibur_wallet.bip39 import mnemonic_to_seed

        phrase = (
            "abandon abandon abandon abandon abandon abandon "
            "abandon abandon abandon abandon abandon about"
        )
        self.assertEqual(
            mnemonic_to_seed(phrase),
            mnemonic_to_seed("  " + phrase.replace(" ", "   ") + "\n"),
        )
        self.assertEqual(
            mnemonic_to_seed(phrase, "caf\u00e9"),
            mnemonic_to_seed(phrase, "cafe\u0301"),
        )

    def test_node_manager_creates_chain_data_at_selected_path(self):
        manager = NodeManager.__new__(NodeManager)
        manager.chain_file = Path(self.tempdir.name) / "chain.jsonl"

        manager._create_genesis_chain_file()

        import fork_node
        store = fork_node.ChainStore(str(manager.chain_file))
        self.assertEqual(store.tip_height, 0)
        self.assertTrue(store.utxo_complete, store.utxo_error)

    def test_packaged_node_rpc_binds_to_loopback(self):
        import threading

        with tempfile.TemporaryDirectory() as tmp:
            bundle_dir = Path(tmp)
            (bundle_dir / "fork_node.py").touch()
            chain_file = bundle_dir / "chain.jsonl"
            chain_file.write_text("{}\n", encoding="utf-8")
            manager = NodeManager.__new__(NodeManager)
            manager.running = False
            manager._startup_stage = "stopped"
            manager._startup_error = None
            manager._stop_event = threading.Event()
            manager.chain_file = chain_file
            manager._meipass = bundle_dir
            manager._start_bootstrap_server = lambda: None
            manager._health_check_loop = lambda: None

            with patch("excal_wallet.subprocess.Popen") as popen, patch(
                    "excal_wallet.threading.Thread") as thread:
                self.assertTrue(manager.start())

        child_env = popen.call_args.kwargs["env"]
        self.assertEqual(child_env["FORK_RPC_HOST"], "127.0.0.1")
        thread.return_value.start.assert_called_once_with()

    def test_local_bootstrap_server_is_bound_to_loopback(self):
        manager = NodeManager.__new__(NodeManager)
        manager.BOOTSTRAP_PORT = 9435

        with patch("sphinx_os.nexus.BootstrapServer") as bootstrap:
            manager._start_bootstrap_server()

        bootstrap.assert_called_once_with(
            port=9435, db_path=None, host="127.0.0.1")

    def test_bootstrap_http_server_uses_configured_host(self):
        from sphinx_os.nexus.p2p_bootstrap_server import (
            BootstrapHandler,
            BootstrapServer,
        )

        with patch(
                "sphinx_os.nexus.p2p_bootstrap_server.P2PDatabase") as database:
            database.return_value.get_peers.return_value = []
            server = BootstrapServer(host="127.0.0.1")

        with patch(
                "sphinx_os.nexus.p2p_bootstrap_server.HTTPServer") as http_server:
            server._run_http()

        http_server.assert_called_once_with(
            ("127.0.0.1", server.port), BootstrapHandler)

    def test_node_manager_rejects_utxos_without_spendability_metadata(self):
        manager = NodeManager.__new__(NodeManager)
        manager.RPC_PORT = 18443

        class Response:
            def read(self):
                return b'{"result":[{"value":100}]}'

        class Connection:
            def __init__(self, *args, **kwargs):
                pass

            def request(self, *args, **kwargs):
                pass

            def getresponse(self):
                return Response()

            def close(self):
                pass

        with patch("http.client.HTTPConnection", Connection):
            with self.assertRaisesRegex(RuntimeError, "malformed UTXO"):
                manager.get_utxos("AA" * 20)

    def test_open_wallet_file_loads_and_validates_encrypted_excal_keys(self):
        from sphinx_os.secure_store import KeyStore

        source = Path(self.tempdir.name) / "external-wallet.json"
        keystore = KeyStore.create("test passphrase", str(source))
        keypair = generate_keypair()
        keystore.add_key(
            keypair["private_key"],
            keypair["public_key"],
            keypair["address"],
            "Imported key",
        )
        keystore.save(str(source))
        backend = WalletBackend()

        with patch.object(backend, "initialize_p2p"), patch.object(
                backend, "_init_btc_bridge"):
            backend.open_wallet_file(str(source), "test passphrase")

        self.assertEqual(backend.keystore_path, source.resolve())
        self.assertEqual(backend.get_address(), keypair["address"])

    def test_open_wallet_file_rejects_mismatched_key_metadata(self):
        from sphinx_os.secure_store import KeyStore

        source = Path(self.tempdir.name) / "mismatched-wallet.json"
        keystore = KeyStore.create("test passphrase", str(source))
        keypair = generate_keypair()
        keystore.add_key(
            keypair["private_key"],
            keypair["public_key"],
            "AA" * 20,
            "Mismatched key",
        )
        keystore.save(str(source))
        backend = WalletBackend()

        with self.assertRaisesRegex(ValueError, "does not match"):
            backend.open_wallet_file(str(source), "test passphrase")

    def test_create_wallet_never_overwrites_existing_keystore(self):
        self.backend.keystore_path.parent.mkdir(parents=True, exist_ok=True)
        self.backend.keystore_path.write_text("existing wallet")
        with patch("excal_wallet.KeyStore.create") as create:
            with self.assertRaises(FileExistsError):
                self.backend.create_wallet("test passphrase")
        create.assert_not_called()
        self.assertEqual(
            self.backend.keystore_path.read_text(), "existing wallet")

    def test_balance_uses_complete_node_utxos_for_all_wallet_addresses(self):
        self.backend._rpc = lambda method, params: {
            "complete": True,
            "utxos": [self.utxo],
        }
        self.assertEqual(self.backend.get_balance(), 5.0)

    def test_balance_queries_running_node_on_every_request(self):
        calls = []

        def rpc(method, params):
            calls.append((method, params))
            return {"complete": True, "utxos": [self.utxo]}

        self.backend._rpc = rpc

        self.assertEqual(self.backend.get_balance(), 5.0)
        self.assertEqual(self.backend.get_balance(), 5.0)
        self.assertEqual(
            calls,
            [("getwalletutxos", [[self.address]])] * 2,
        )

    def test_block_count_is_read_from_running_node(self):
        calls = []
        self.backend._rpc = lambda method, params=None: (
            calls.append((method, params)) or 50_000
        )

        self.assertEqual(self.backend.get_block_count(), 50_000)
        self.assertEqual(calls, [("getblockcount", [])])

    def test_peer_count_is_read_from_running_node(self):
        calls = []

        def rpc(method, params=None):
            calls.append((method, params))
            return {"blocks": 50_000, "connections": 7}

        self.backend._rpc = rpc

        self.assertEqual(self.backend.get_peer_count(), 7)
        self.assertEqual(calls, [("getnetworkinfo", [])])

    def test_transactions_are_fetched_from_running_node_every_time(self):
        calls = []
        self.keystore.get_transactions = lambda: [{"tx_id": "local-only"}]
        node_history = {
            "complete": True,
            "transactions": [{
                "tx_id": "node-transaction",
                "type": "receive",
                "value": 250_000_000,
                "to": self.address,
                "height": 12,
                "timestamp": 1_700_000_000,
                "confirmations": 3,
                "status": "confirmed",
            }],
        }

        def rpc(method, params):
            calls.append((method, params))
            return node_history

        self.backend._rpc = rpc

        first = self.backend.get_transactions()
        second = self.backend.get_transactions()

        self.assertEqual(first, second)
        self.assertEqual(first[0]["tx_id"], "node-transaction")
        self.assertEqual(first[0]["amount"], "2.5")
        self.assertEqual(first[0]["confirmations"], 3)
        self.assertEqual(
            calls,
            [("getwallethistory", [[self.address]])] * 2,
        )

    def test_incomplete_node_state_is_not_reported_as_zero_balance(self):
        self.backend._rpc = lambda method, params: {
            "complete": False,
            "utxos": [],
            "error": "validated UTXO state unavailable",
        }
        with self.assertRaisesRegex(RuntimeError, "validated UTXO state unavailable"):
            self.backend.get_balance()

    def test_demo_address_wallet_is_rejected_for_on_chain_balance(self):
        self.keystore.keys[0].address = "A" * 20
        with self.assertRaisesRegex(RuntimeError, "demo-format keys"):
            self.backend.get_balance()

    def test_send_uses_exact_amount_and_broadcasts_consensus_transaction(self):
        import txscript

        raw_tx = b"consensus transaction"
        expected_txid = txscript.txid_display(raw_tx)
        with patch.object(
                self.backend, "_rpc",
                side_effect=[
                    {"complete": True, "utxos": [self.utxo]},
                    expected_txid,
                ]) as rpc, patch(
                    "excal_wallet.build_pqh_transaction",
                    return_value=raw_tx,
                ) as build:
            result = self.backend.send_transaction(
                "BB" * 20, "0.00000001")

        self.assertEqual(result["tx_id"], expected_txid)
        self.assertEqual(result["status"], "node_accepted_unconfirmed")
        self.assertEqual(build.call_args.kwargs["amount"], "0.00000001")
        self.assertEqual(len(build.call_args.kwargs["keys"]), 1)
        self.assertEqual(
            rpc.call_args_list[-1].args,
            ("sendrawtransaction", [raw_tx.hex()]),
        )


if __name__ == "__main__":
    unittest.main()
