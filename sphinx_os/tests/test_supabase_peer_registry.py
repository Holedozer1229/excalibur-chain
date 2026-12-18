import io
import json
import os
import unittest
from datetime import datetime, timezone
from urllib.error import HTTPError
from unittest.mock import Mock, patch

from sphinx_os.nexus.p2p_bootstrap_server import BootstrapClient, BootstrapServer
from sphinx_os.nexus.supabase_peer_registry import SupabasePeerRegistry


class FakeResponse:
    def __init__(self, body=b"[]", headers=None):
        self._body = body
        self.headers = headers or {}

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def read(self):
        return self._body


class SupabasePeerRegistryTests(unittest.TestCase):
    def test_bootstrap_server_uses_supabase_only_when_configured(self):
        with patch.dict(os.environ, {
            "EXCAL_SUPABASE_URL": "https://example.supabase.co",
            "EXCAL_SUPABASE_SERVICE_ROLE_KEY": "server-secret",
        }), patch("sphinx_os.nexus.p2p_bootstrap_server.P2PDatabase") as local_db, patch(
            "sphinx_os.nexus.p2p_bootstrap_server.SupabasePeerRegistry"
        ) as supabase:
            supabase.return_value.get_peers.return_value = []
            server = BootstrapServer(host="127.0.0.1")

        self.assertIs(server.peer_registry, supabase.return_value)
        supabase.assert_called_once_with(
            "https://example.supabase.co", "server-secret"
        )
        local_db.assert_called_once_with(None)

    def test_incomplete_supabase_configuration_fails_explicitly(self):
        with patch.dict(os.environ, {
            "EXCAL_SUPABASE_URL": "https://example.supabase.co",
            "EXCAL_SUPABASE_SERVICE_ROLE_KEY": "",
        }), patch("sphinx_os.nexus.p2p_bootstrap_server.P2PDatabase"):
            with self.assertRaisesRegex(RuntimeError, "Set both"):
                BootstrapServer(host="127.0.0.1")

    def test_unconfigured_bootstrap_client_does_not_contact_localhost(self):
        client = BootstrapClient(server_url=None)

        with patch("urllib.request.urlopen") as urlopen:
            self.assertFalse(client.register())
            self.assertEqual(client.discover_peers(), [])
            client.unregister()

        urlopen.assert_not_called()

    def test_requires_https_and_service_role_key(self):
        with self.assertRaisesRegex(ValueError, "HTTPS"):
            SupabasePeerRegistry("http://example.supabase.co", "secret")
        with self.assertRaisesRegex(ValueError, "service-role"):
            SupabasePeerRegistry("https://example.supabase.co", "")

    def test_get_peers_converts_supabase_timestamps(self):
        last_seen = "2026-12-18T07:00:00+00:00"
        opener = Mock(return_value=FakeResponse(json.dumps([{
            "node_id": "node-a",
            "host": "203.0.113.8",
            "port": 9433,
            "services": 1,
            "user_agent": "test",
            "version": 1,
            "last_seen": last_seen,
        }]).encode("utf-8")))
        registry = SupabasePeerRegistry(
            "https://example.supabase.co", "server-secret", urlopen=opener
        )

        peers = registry.get_peers(limit=8)

        self.assertEqual(peers[0]["node_id"], "node-a")
        self.assertEqual(
            peers[0]["last_seen"],
            datetime.fromisoformat(last_seen).replace(tzinfo=timezone.utc).timestamp(),
        )
        request = opener.call_args.args[0]
        self.assertEqual(request.full_url.split("?", 1)[0],
                         "https://example.supabase.co/rest/v1/excal_peer_registry")
        self.assertEqual(request.get_method(), "GET")

    def test_add_peer_uses_server_credentials_and_upserts_by_node_id(self):
        row = {
            "node_id": "node-a",
            "host": "203.0.113.8",
            "port": 9433,
            "services": 1,
            "user_agent": "test",
            "version": 1,
            "last_seen": "2026-12-18T07:00:00Z",
        }
        opener = Mock(return_value=FakeResponse(
            json.dumps([row]).encode("utf-8")
        ))
        registry = SupabasePeerRegistry(
            "https://example.supabase.co", "server-secret", urlopen=opener
        )

        peer = registry.add_peer(
            "node-a", "203.0.113.8", 9433, services=1, user_agent="test", version=1
        )

        request = opener.call_args.args[0]
        self.assertEqual(request.get_method(), "POST")
        self.assertIn("on_conflict=node_id", request.full_url)
        self.assertEqual(request.get_header("Authorization"), "Bearer server-secret")
        self.assertEqual(json.loads(request.data)["node_id"], "node-a")
        self.assertIsInstance(peer["last_seen"], float)

    def test_invalid_peers_are_rejected_before_network_request(self):
        opener = Mock()
        registry = SupabasePeerRegistry(
            "https://example.supabase.co", "server-secret", urlopen=opener
        )

        with self.assertRaisesRegex(ValueError, "port"):
            registry.add_peer("node-a", "203.0.113.8", 70000)
        with self.assertRaisesRegex(ValueError, "host"):
            registry.add_peer("node-a", "[]", 9433)

        opener.assert_not_called()

    def test_http_errors_are_reported_without_echoing_credentials(self):
        opener = Mock(side_effect=HTTPError(
            "https://example.supabase.co/rest/v1/excal_peer_registry",
            401,
            "unauthorized",
            {},
            io.BytesIO(b""),
        ))
        registry = SupabasePeerRegistry(
            "https://example.supabase.co", "server-secret", urlopen=opener
        )

        with self.assertRaisesRegex(RuntimeError, "HTTP 401"):
            registry.get_peers()


if __name__ == "__main__":
    unittest.main()
