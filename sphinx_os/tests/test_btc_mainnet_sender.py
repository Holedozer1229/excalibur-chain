import unittest
from dataclasses import replace

from sphinx_os.nexus.btc_mainnet_sender import (
    BTCMainnetSender,
    PreparedBitcoinTransaction,
)


RECIPIENT_SCRIPT = "0014" + "11" * 20
OTHER_SCRIPT = "0014" + "22" * 20
PSBT = "cHNidP8="


class FakeBitcoinCoreRPC:
    network = "main"

    def __init__(self):
        self.calls = []
        self.psbt_outputs = [
            {"value": 0.00000001,
             "scriptPubKey": {"hex": RECIPIENT_SCRIPT}},
        ]
        self.psbt_fee = 0.00001
        self.final_outputs = [
            {"value": 0.00000001,
             "scriptPubKey": {"hex": RECIPIENT_SCRIPT}},
        ]
        self.signing_complete = True

    def _check_network(self):
        self.calls.append(("_check_network", []))
        return {"chain": self.network}

    def call(self, method, params=None):
        params = params or []
        self.calls.append((method, params))
        if method == "validateaddress":
            return {
                "isvalid": True,
                "isvalidfornetwork": True,
                "scriptPubKey": RECIPIENT_SCRIPT,
            }
        if method == "decodepsbt":
            return {
                "fee": self.psbt_fee,
                "tx": {"vout": self.psbt_outputs},
            }
        if method == "decoderawtransaction":
            return {"txid": "ab" * 32, "vout": self.final_outputs}
        raise AssertionError(f"unexpected RPC call: {method}")

    def prepare_funding(self, address, amount_sats):
        self.calls.append(("prepare_funding", [address, amount_sats]))
        return {"psbt": PSBT, "fee_sats": 1_000}

    def call_wallet(self, method, params=None):
        params = params or []
        self.calls.append((method, params))
        if method == "walletprocesspsbt":
            return {"complete": self.signing_complete, "psbt": PSBT}
        if method == "finalizepsbt":
            return {"complete": True, "hex": "00"}
        raise AssertionError(f"unexpected wallet RPC call: {method}")


class BitcoinMainnetSenderTests(unittest.TestCase):
    def setUp(self):
        self.rpc = FakeBitcoinCoreRPC()
        self.sender = BTCMainnetSender(rpc=self.rpc)

    def test_create_uses_exact_satoshis_and_checks_psbt_outputs(self):
        prepared = self.sender.create_transaction("bc1qrecipient", "0.00000001")

        self.assertIsInstance(prepared, PreparedBitcoinTransaction)
        self.assertEqual(prepared.amount_sats, 1)
        self.assertEqual(prepared.fee_sats, 1_000)
        self.assertEqual(prepared.recipient_script, RECIPIENT_SCRIPT)
        self.assertIn(("prepare_funding", ["bc1qrecipient", 1]), self.rpc.calls)

    def test_create_rejects_sub_satoshi_amounts(self):
        with self.assertRaisesRegex(ValueError, "whole satoshi"):
            self.sender.create_transaction("bc1qrecipient", "0.000000001")

    def test_create_rejects_non_mainnet_rpc(self):
        self.rpc.network = "test"

        with self.assertRaisesRegex(RuntimeError, "mainnet"):
            self.sender.create_transaction("bc1qrecipient", "0.1")

        self.assertFalse(any(name == "prepare_funding" for name, _ in self.rpc.calls))

    def test_create_rejects_psbt_without_exact_recipient_output(self):
        self.rpc.psbt_outputs[0]["scriptPubKey"]["hex"] = OTHER_SCRIPT

        with self.assertRaisesRegex(RuntimeError, "recipient output"):
            self.sender.create_transaction("bc1qrecipient", "0.00000001")

    def test_create_rejects_psbt_fee_different_from_quote(self):
        self.rpc.psbt_fee = 0.00002

        with self.assertRaisesRegex(RuntimeError, "fee does not match"):
            self.sender.create_transaction("bc1qrecipient", "0.00000001")

    def test_sign_finalizes_transaction_without_broadcasting(self):
        prepared = self.sender.create_transaction("bc1qrecipient", "0.00000001")

        signed = self.sender.sign_transaction(prepared)

        self.assertEqual(signed["txid"], "ab" * 32)
        self.assertEqual(signed["hex"], "00")
        self.assertEqual(signed["fee_sats"], 1_000)
        methods = [name for name, _ in self.rpc.calls]
        self.assertIn("walletprocesspsbt", methods)
        self.assertIn("finalizepsbt", methods)
        self.assertNotIn("sendrawtransaction", methods)

    def test_sign_rejects_mutated_psbt_before_wallet_signing(self):
        prepared = self.sender.create_transaction("bc1qrecipient", "0.00000001")
        changed = replace(prepared, psbt="bm90LWF1dGhlbnRpYw==")

        with self.assertRaisesRegex(ValueError, "changed after preparation"):
            self.sender.sign_transaction(changed)

        self.assertFalse(any(name == "walletprocesspsbt" for name, _ in self.rpc.calls))

    def test_sign_rejects_incomplete_wallet_signature(self):
        prepared = self.sender.create_transaction("bc1qrecipient", "0.00000001")
        self.rpc.signing_complete = False

        with self.assertRaisesRegex(RuntimeError, "could not sign"):
            self.sender.sign_transaction(prepared)

        self.assertFalse(any(name == "finalizepsbt" for name, _ in self.rpc.calls))

    def test_sign_rejects_wrong_final_recipient_output(self):
        prepared = self.sender.create_transaction("bc1qrecipient", "0.00000001")
        self.rpc.final_outputs[0]["scriptPubKey"]["hex"] = OTHER_SCRIPT

        with self.assertRaisesRegex(RuntimeError, "recipient output"):
            self.sender.sign_transaction(prepared)


if __name__ == "__main__":
    unittest.main()