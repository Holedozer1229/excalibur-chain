import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import regal_midnight_observer as observer


class RegalMidnightObserverTests(unittest.TestCase):
    def test_requires_an_explicit_utc_midnight(self):
        target = observer.parse_midnight_target("2026-12-06T00:00:00Z")
        self.assertEqual(target, datetime(2026, 12, 6, tzinfo=timezone.utc))
        self.assertEqual(
            observer.parse_midnight_target("2026-12-06T02:00:00+02:00"),
            target,
        )
        with self.assertRaisesRegex(ValueError, "time zone"):
            observer.parse_midnight_target("2026-12-06T00:00:00")
        with self.assertRaisesRegex(ValueError, "00:00:00 UTC"):
            observer.parse_midnight_target("2026-12-06T00:00:01Z")

    def test_only_allows_local_skynet_stats_endpoint(self):
        self.assertEqual(
            observer.validate_skynet_url(observer.DEFAULT_SKYNET_URL),
            observer.DEFAULT_SKYNET_URL,
        )
        with self.assertRaisesRegex(ValueError, "local read-only"):
            observer.validate_skynet_url("https://example.com/stats")

    def test_collects_mempool_and_skynet_metrics_without_live_requests(self):
        calls = []

        def fake_fetcher(url, timeout):
            calls.append((url, timeout))
            if url == observer.MEMPOOL_URL:
                return {
                    "data": {"count": 12, "vsize": 3456, "total_fee": 0.125},
                    "server_date": "Sun, 06 Dec 2026 00:00:00 GMT",
                    "latency_ms": 4.2,
                }
            return {
                "data": {"peers_registered": 7, "peers_active": 5, "running": True},
                "server_date": "Sun, 06 Dec 2026 00:00:00 GMT",
                "latency_ms": 1.1,
            }

        row = observer.collect_observation(
            "2026-12-06T00:00:00Z", fetcher=fake_fetcher
        )

        self.assertEqual({url for url, _ in calls}, {
            observer.MEMPOOL_URL,
            observer.DEFAULT_SKYNET_URL,
        })
        self.assertEqual(row["target_utc"], "2026-12-06T00:00:00+00:00")
        self.assertEqual(row["mempool"]["count"], 12)
        self.assertEqual(row["mempool"]["vsize"], 3456)
        self.assertEqual(row["skynet"]["peers_active"], 5)
        self.assertTrue(row["skynet"]["running"])

    def test_http_fetch_uses_get_and_records_server_date(self):
        response = MagicMock()
        response.status = 200
        response.geturl.return_value = observer.MEMPOOL_URL
        response.read.return_value = b'{"count":1,"vsize":2,"total_fee":0.5}'
        response.headers.get.return_value = "Sun, 06 Dec 2026 00:00:00 GMT"
        response.__enter__.return_value = response
        with patch.object(observer, "urlopen", return_value=response) as request:
            result = observer.fetch_json(observer.MEMPOOL_URL)

        self.assertEqual(request.call_args.args[0].get_method(), "GET")
        self.assertEqual(result["data"]["count"], 1)
        self.assertEqual(result["server_date"], "Sun, 06 Dec 2026 00:00:00 GMT")


if __name__ == "__main__":
    unittest.main()