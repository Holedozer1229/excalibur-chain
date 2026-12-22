"""Offline conformance tests for EXCAL wallet-owned Trifold restore policy."""
import contextlib
import io
import pathlib
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from excalibur_wallet import cli
from excalibur_wallet.bip39 import mnemonic_to_seed
from excalibur_wallet.wallet import Wallet, WalletError

TEST_PW = b"disposable-test-password"


class TrifoldRestorePolicy(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.tmp.cleanup)
        cls.base = pathlib.Path(cls.tmp.name)
        cls.original, cls.words = Wallet.create(cls.base / "fresh", TEST_PW)
        cls.words_restore, _ = Wallet.create(
            cls.base / "words", TEST_PW, mnemonic=cls.words)
        cls.seed_restore = Wallet.create_from_seed(
            cls.base / "seed", TEST_PW, mnemonic_to_seed(cls.words))
        old, _ = Wallet.create(cls.base / "old", TEST_PW)
        old._data.pop("trifold_signer_origin")
        old.save(TEST_PW)

    def load(self, name):
        return Wallet.load(self.base / name, TEST_PW)

    def test_original_can_reserve_and_sign(self):
        wallet = self.load("fresh")
        self.assertTrue(wallet.trifold_signing_available)
        key = wallet.trifold_key()
        from trifold_lockbox import verify
        payload = b"offline conformance fixture"
        sig = key.sign(payload)
        self.assertTrue(verify(key.root, payload, sig))
        self.assertEqual(self.load("fresh").trifold_key().next_index, 1)

    def test_both_restores_keep_addresses_but_not_signing(self):
        expected = self.original.pqh_address()
        for name in ("words", "seed"):
            with self.subTest(name=name):
                wallet = self.load(name)
                self.assertEqual(wallet.receive_address(),
                                 self.original.receive_address())
                self.assertEqual(wallet.pqh_address(), expected)
                self.assertFalse(wallet.trifold_signing_available)
                with patch.object(wallet, "_derive_trifold_key") as derive:
                    with self.assertRaisesRegex(WalletError, "restored"):
                        wallet.trifold_key()
                    derive.assert_not_called()
                self.assertFalse((self.base / name / "trifold_state.json").exists())

    def test_unclassified_wallet_denied_but_remains_readable(self):
        wallet = self.load("old")
        self.assertTrue(wallet.pqh_address().startswith("02"))
        with self.assertRaisesRegex(WalletError, "unknown signer provenance"):
            wallet.trifold_key()

    def test_pqh_and_qhtlc_cli_deny_before_network_or_signing(self):
        wallet = self.load("words")
        with (patch.object(cli, "_load_wallet", return_value=(wallet, TEST_PW)),
              patch.object(cli, "_find_wallet_utxo") as lookup,
              patch.object(cli, "build_pqh_spend") as pqh,
              patch.object(cli, "build_qhtlc_claim") as claim,
              patch.object(cli, "build_qhtlc_refund") as refund):
            with self.assertRaisesRegex(SystemExit, "pqh spend refused"):
                cli.cmd_wallet_pqh_spend(SimpleNamespace(yes=True))
            for mode in ("claim", "refund"):
                with self.subTest(mode=mode):
                    with self.assertRaisesRegex(SystemExit, f"qhtlc {mode} refused"):
                        cli._qhtlc_spend(SimpleNamespace(
                            claim_seed=None, refund_seed=None), mode)
            for not_called in (lookup, pqh, claim, refund):
                not_called.assert_not_called()

    def test_actual_mnemonic_restore_command_notices_restriction(self):
        args = SimpleNamespace(
            shares=None, mnemonic=self.words, datadir=str(self.base / "cli"))
        out = io.StringIO()
        with patch.object(cli, "_get_passphrase", return_value=TEST_PW):
            with contextlib.redirect_stdout(out):
                cli.cmd_wallet_restore(args)
        self.assertIn("Trifold signing is disabled", out.getvalue())
        self.assertFalse(self.load("cli").trifold_signing_available)


if __name__ == "__main__":
    unittest.main()
