"""Safety checks for the legacy, non-production Bitcoin sender."""

import io
import sys
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import Mock, patch
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import demo_send_btc
from sphinx_os.nexus.btc_mainnet_sender import BTCMainnetSender


class TestLegacyBitcoinSenderSafety(unittest.TestCase):
    def test_demo_prepares_unsigned_psbt_without_prompting_or_signing(self):
        argv = ["demo_send_btc.py", "--to", "bc1qexample", "--amount", "0.001"]
        prepared = SimpleNamespace(
            address="bc1qexample",
            amount_sats=100_000,
            fee_sats=1_000,
            outputs=(("0014" + "00" * 20, 100_000),),
            psbt="test-psbt",
        )
        sender = Mock()
        sender.create_transaction.return_value = prepared
        output = io.StringIO()
        with patch.object(sys, "argv", argv), patch(
                "demo_send_btc.BTCMainnetSender", return_value=sender
        ), patch("builtins.input", side_effect=AssertionError("unexpected prompt")) as prompt:
            with redirect_stdout(output):
                result = demo_send_btc.main()

        self.assertEqual(result, 0)
        self.assertIn("Unsigned only", output.getvalue())
        sender.create_transaction.assert_called_once_with("bc1qexample", "0.001")
        sender.sign_transaction.assert_not_called()
        sender.broadcast.assert_not_called()
        prompt.assert_not_called()

    def test_signer_does_not_accept_a_mnemonic_as_a_transaction(self):
        rpc = Mock()
        sender = BTCMainnetSender(rpc=rpc)
        with self.assertRaises(TypeError):
            sender.sign_transaction("not-a-real-mnemonic")
        rpc.assert_not_called()

    def test_broadcast_refuses_without_network_request(self):
        rpc = Mock()
        sender = BTCMainnetSender(rpc=rpc)
        with self.assertRaises(NotImplementedError):
            sender.broadcast("00")
        rpc.assert_not_called()


if __name__ == "__main__":
    unittest.main()