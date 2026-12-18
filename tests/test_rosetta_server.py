"""Unit and integration tests for Coinbase Rosetta API Server."""

import json
import threading
import time
import unittest
import urllib.request
from http.server import ThreadingHTTPServer
from unittest.mock import MagicMock
from rosetta_server import (
    RosettaNodeClient,
    RosettaServer,
    RosettaHTTPRequestHandler,
    BLOCKCHAIN_NAME,
    NETWORK_MAINNET,
)


class TestRosettaServer(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Create lightweight mock client to test API protocol quickly
        cls.node_client = RosettaNodeClient(chain_path="")
        cls.node_client.call_rpc = MagicMock()
        cls.node_client.call_rpc.side_effect = cls._mock_rpc

        cls.engine = RosettaServer(node_client=cls.node_client, network=NETWORK_MAINNET)

        class TestHandler(RosettaHTTPRequestHandler):
            server_engine = cls.engine

        cls.port = 8998
        cls.server = ThreadingHTTPServer(("127.0.0.1", cls.port), TestHandler)
        cls.server_thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.server_thread.start()
        time.sleep(0.1)

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    @staticmethod
    def _mock_rpc(method: str, params: list = None):
        params = params or []
        if method == "getblockcount":
            return 25000
        elif method == "getbestblockhash":
            return "000000000019d6689c085ae165831e934ff763ae46a2a6c172b3f1b60a8ce26f"
        elif method == "getblocksummary":
            return {
                "height": 25000,
                "hash": "000000000019d6689c085ae165831e934ff763ae46a2a6c172b3f1b60a8ce26f",
                "prev": "000000000019d6689c085ae165831e934ff763ae46a2a6c172b3f1b60a8ce26e",
                "time": 1700000000,
                "bits": "1f000100",
                "nonce": 12345,
            }
        elif method == "getblock":
            return {
                "height": 25000,
                "hash": "000000000019d6689c085ae165831e934ff763ae46a2a6c172b3f1b60a8ce26f",
                "txs": [],
            }
        elif method == "getnetworkinfo":
            return {"connections": 8, "network": "excal-fork"}
        elif method == "getwalletutxos":
            return {
                "complete": True,
                "utxos": [
                    {
                        "txid": "aa" * 32,
                        "vout": 0,
                        "value": 500000000,
                        "spendable": True,
                    }
                ],
            }
        elif method == "getmempoolinfo":
            return {"transactions": [{"txid": "bb" * 32}]}
        elif method == "sendrawtransaction":
            return "cc" * 32
        return None

    def _post(self, path: str, data: dict) -> dict:
        url = f"http://127.0.0.1:{self.port}{path}"
        req = urllib.request.Request(
            url,
            data=json.dumps(data).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req) as resp:
            self.assertEqual(resp.status, 200)
            return json.loads(resp.read().decode("utf-8"))

    def test_network_list(self):
        resp = self._post("/network/list", {})
        self.assertIn("network_identifiers", resp)
        nets = resp["network_identifiers"]
        self.assertEqual(len(nets), 1)
        self.assertEqual(nets[0]["blockchain"], BLOCKCHAIN_NAME)
        self.assertEqual(nets[0]["network"], NETWORK_MAINNET)

    def test_network_options(self):
        resp = self._post("/network/options", {
            "network_identifier": {"blockchain": BLOCKCHAIN_NAME, "network": NETWORK_MAINNET}
        })
        self.assertIn("version", resp)
        self.assertIn("allow", resp)
        self.assertEqual(resp["version"]["rosetta_version"], "1.4.14")
        self.assertIn("transfer", resp["allow"]["operation_types"])
        self.assertIn("coinbase", resp["allow"]["operation_types"])

    def test_network_status(self):
        resp = self._post("/network/status", {
            "network_identifier": {"blockchain": BLOCKCHAIN_NAME, "network": NETWORK_MAINNET}
        })
        self.assertIn("current_block_identifier", resp)
        self.assertIn("genesis_block_identifier", resp)
        self.assertEqual(resp["current_block_identifier"]["index"], 25000)

    def test_block_retrieval(self):
        resp = self._post("/block", {
            "network_identifier": {"blockchain": BLOCKCHAIN_NAME, "network": NETWORK_MAINNET},
            "block_identifier": {"index": 25000},
        })
        self.assertIn("block", resp)
        self.assertEqual(resp["block"]["block_identifier"]["index"], 25000)

    def test_account_balance(self):
        resp = self._post("/account/balance", {
            "network_identifier": {"blockchain": BLOCKCHAIN_NAME, "network": NETWORK_MAINNET},
            "account_identifier": {"address": "A" * 40},
        })
        self.assertIn("balances", resp)
        self.assertEqual(resp["balances"][0]["value"], "500000000")

    def test_construction_derive(self):
        pubkey_hex = "02" + "11" * 32
        resp = self._post("/construction/derive", {
            "network_identifier": {"blockchain": BLOCKCHAIN_NAME, "network": NETWORK_MAINNET},
            "public_key": {"hex_bytes": pubkey_hex, "curve_type": "secp256k1"},
        })
        self.assertIn("account_identifier", resp)
        addr = resp["account_identifier"]["address"]
        self.assertEqual(len(addr), 40)
        self.assertEqual(addr, addr.upper())

    def test_construction_lifecycle(self):
        net_id = {"blockchain": BLOCKCHAIN_NAME, "network": NETWORK_MAINNET}
        ops = [
            {
                "operation_identifier": {"index": 0},
                "type": "transfer",
                "account": {"address": "A" * 40},
                "amount": {"value": "-100000000", "currency": {"symbol": "EXCAL", "decimals": 8}},
            },
            {
                "operation_identifier": {"index": 1},
                "type": "transfer",
                "account": {"address": "B" * 40},
                "amount": {"value": "100000000", "currency": {"symbol": "EXCAL", "decimals": 8}},
            },
        ]

        # 1. Preprocess
        pre_resp = self._post("/construction/preprocess", {
            "network_identifier": net_id,
            "operations": ops,
        })
        self.assertIn("options", pre_resp)

        # 2. Metadata
        meta_resp = self._post("/construction/metadata", {
            "network_identifier": net_id,
            "options": pre_resp["options"],
        })
        self.assertIn("metadata", meta_resp)

        # 3. Payloads
        pay_resp = self._post("/construction/payloads", {
            "network_identifier": net_id,
            "operations": ops,
            "metadata": meta_resp["metadata"],
        })
        self.assertIn("unsigned_transaction", pay_resp)
        self.assertIn("payloads", pay_resp)
        self.assertEqual(len(pay_resp["payloads"]), 1)

        # 4. Combine
        comb_resp = self._post("/construction/combine", {
            "network_identifier": net_id,
            "unsigned_transaction": pay_resp["unsigned_transaction"],
            "signatures": [
                {
                    "signing_payload": pay_resp["payloads"][0],
                    "public_key": {"hex_bytes": "02" + "22" * 32},
                    "signature_type": "sha256",
                    "hex_bytes": "ff" * 64,
                }
            ],
        })
        self.assertIn("signed_transaction", comb_resp)
        signed_tx = comb_resp["signed_transaction"]

        # 5. Parse
        parse_resp = self._post("/construction/parse", {
            "network_identifier": net_id,
            "signed": True,
            "transaction": signed_tx,
        })
        self.assertIn("operations", parse_resp)
        self.assertEqual(len(parse_resp["operations"]), 2)

        # 6. Hash
        hash_resp = self._post("/construction/hash", {
            "network_identifier": net_id,
            "signed_transaction": signed_tx,
        })
        self.assertIn("transaction_identifier", hash_resp)
        self.assertEqual(len(hash_resp["transaction_identifier"]["hash"]), 64)

        # 7. Submit
        sub_resp = self._post("/construction/submit", {
            "network_identifier": net_id,
            "signed_transaction": signed_tx,
        })
        self.assertIn("transaction_identifier", sub_resp)
        self.assertEqual(sub_resp["transaction_identifier"]["hash"], "cc" * 32)

    def test_call_bridge_status(self):
        resp = self._post("/call", {
            "network_identifier": {"blockchain": BLOCKCHAIN_NAME, "network": NETWORK_MAINNET},
            "method": "get_bridge_status",
            "parameters": {},
        })
        self.assertIn("result", resp)
        self.assertIn("healthy", resp["result"])


if __name__ == "__main__":
    unittest.main()
