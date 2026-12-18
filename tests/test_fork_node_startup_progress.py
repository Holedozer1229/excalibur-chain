import http.client
import json
import threading
import unittest
from unittest.mock import patch

import fork_node


class StartupProgressTests(unittest.TestCase):
    def test_peer_discovery_refreshes_and_uses_configured_private_policy(self):
        class FakeBootstrap:
            server_url = "https://bootstrap.example"

            def __init__(self):
                self.register_calls = 0
                self.listener_callback = None

            def start_multicast_listener(self, callback):
                self.listener_callback = callback

            def register(self):
                self.register_calls += 1

            def discover_peers(self, limit):
                return [("10.0.0.2", 9433), ("node.example", 9433)]

            def discover_central_peers(self, limit):
                return [("203.0.113.9", 9433)]

            def broadcast_multicast(self):
                pass

        class TwoCycleStopEvent:
            def __init__(self):
                self.wait_calls = 0

            def is_set(self):
                return False

            def wait(self, _interval):
                self.wait_calls += 1
                return self.wait_calls >= 2

        class FakeP2P:
            def __init__(self):
                self.added = []

            def add_peer(self, host, port, **kwargs):
                self.added.append((host, port, kwargs))

        bootstrap = FakeBootstrap()
        p2p = FakeP2P()
        fork_node._peer_discovery_loop(
            bootstrap,
            p2p,
            TwoCycleStopEvent(),
            "node.example",
            9433,
            allow_private=False,
            interval=0,
        )

        self.assertEqual(bootstrap.register_calls, 2)
        self.assertEqual(
            p2p.added,
            [
                ("10.0.0.2", 9433, {"allow_private": False}),
                ("203.0.113.9", 9433, {}),
                ("10.0.0.2", 9433, {"allow_private": False}),
                ("203.0.113.9", 9433, {}),
            ],
        )
        bootstrap.listener_callback("lan-node", "192.168.1.3", 9433, 0)
        self.assertEqual(
            p2p.added[-1],
            ("192.168.1.3", 9433, {"allow_private": False}),
        )

    def test_progress_updates_stop_after_ready(self):
        startup_state = {
            "status": "starting",
            "phase": "starting",
            "progress": 0,
            "message": "Starting node",
            "current": None,
            "total": None,
            "_active": True,
        }

        with patch.object(fork_node, "_STARTUP_PROGRESS", startup_state):
            fork_node._set_startup_progress(
                "rebuilding_state", 62.5, "Rebuilding balances", 5, 8,
            )
            self.assertEqual(fork_node._get_startup_progress()["progress"], 62.5)
            fork_node._finish_startup()
            fork_node._set_startup_progress("late_update", 75, "Ignored")

        self.assertEqual(startup_state["status"], "ready")
        self.assertEqual(startup_state["progress"], 100)
        self.assertEqual(startup_state["phase"], "ready")

    def test_startup_status_rpc_is_available_before_chain_store(self):
        previous_store = fork_node.ForkRPCHandler.store
        fork_node.ForkRPCHandler.store = None
        startup_state = {
            "status": "starting",
            "phase": "rebuilding_state",
            "progress": 64,
            "message": "Validating chain and rebuilding balances",
            "current": 5,
            "total": 8,
        }
        server = fork_node.ThreadedHTTPServer(
            ("127.0.0.1", 0), fork_node.ForkRPCHandler,
        )
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with patch.object(fork_node, "_get_startup_progress",
                              return_value=startup_state):
                connection = http.client.HTTPConnection(
                    "127.0.0.1", server.server_port, timeout=2,
                )
                body = json.dumps({
                    "jsonrpc": "2.0", "id": 1,
                    "method": "getstartupstatus", "params": [],
                })
                connection.request(
                    "POST", "/", body,
                    {"Content-Type": "application/json"},
                )
                response = connection.getresponse()
                payload = json.loads(response.read())
                self.assertEqual(response.status, 200)
                self.assertEqual(payload["result"], startup_state)
                self.assertIsNone(payload["error"])

                body = json.dumps({
                    "jsonrpc": "2.0", "id": 2,
                    "method": "getmetrics", "params": [],
                })
                connection.request(
                    "POST", "/", body,
                    {"Content-Type": "application/json"},
                )
                response = connection.getresponse()
                payload = json.loads(response.read())
                self.assertEqual(payload["error"], "node is still starting")
                connection.close()
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)
            fork_node.ForkRPCHandler.store = previous_store


if __name__ == "__main__":
    unittest.main()