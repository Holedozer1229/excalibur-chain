import http.client
import json
import threading
import unittest
from unittest.mock import patch

import fork_node


class StartupProgressTests(unittest.TestCase):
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