"""Read-only observations of Bitcoin mempool and local SkyNet stats at UTC midnight.

This records digital-system telemetry and wall/monotonic request timing. It
does not make or broadcast transactions, start the SkyNet beacon, or establish
that any observed anomaly is physical temporal displacement.
"""

import argparse
import json
import math
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

MEMPOOL_URL = "https://mempool.space/api/mempool"
DEFAULT_SKYNET_URL = "http://127.0.0.1:9435/stats"
MAX_RESPONSE_BYTES = 256 * 1024


def parse_midnight_target(value):
    """Parse an ISO-8601 timestamp and require exactly 00:00:00 UTC."""
    normalized = value[:-1] + "+00:00" if value.endswith("Z") else value
    try:
        target = datetime.fromisoformat(normalized)
    except ValueError as exc:
        raise ValueError("target must be an ISO-8601 timestamp") from exc
    if target.tzinfo is None or target.utcoffset() is None:
        raise ValueError("target must include a time zone, such as Z or +00:00")
    target = target.astimezone(timezone.utc)
    if (target.hour, target.minute, target.second, target.microsecond) != (0, 0, 0, 0):
        raise ValueError("target must be exactly 00:00:00 UTC")
    return target


def _normalize_target(target):
    if isinstance(target, str):
        return parse_midnight_target(target)
    if not isinstance(target, datetime) or target.tzinfo is None or target.utcoffset() is None:
        raise ValueError("target must be a timezone-aware datetime")
    target = target.astimezone(timezone.utc)
    if (target.hour, target.minute, target.second, target.microsecond) != (0, 0, 0, 0):
        raise ValueError("target must be exactly 00:00:00 UTC")
    return target


def validate_skynet_url(url):
    """Allow only the local beacon's read-only stats endpoint."""
    parsed = urlsplit(url)
    if (
        parsed.scheme != "http"
        or parsed.hostname not in {"127.0.0.1", "localhost", "::1"}
        or parsed.port != 9435
        or parsed.path != "/stats"
        or parsed.query
        or parsed.fragment
        or parsed.username
        or parsed.password
    ):
        raise ValueError("SkyNet URL must be the local read-only /stats endpoint on port 9435")
    return url


def fetch_json(url, timeout=5):
    """GET one JSON endpoint and retain timing plus its HTTP Date header."""
    started = datetime.now(timezone.utc)
    started_mono = time.monotonic_ns()
    request = Request(
        url,
        headers={"Accept": "application/json", "User-Agent": "RegalMidnightObserver/1.0"},
        method="GET",
    )
    with urlopen(request, timeout=timeout) as response:
        if response.status != 200:
            raise RuntimeError(f"HTTP status {response.status}")
        final_url = urlsplit(response.geturl())
        original_url = urlsplit(url)
        if (final_url.scheme, final_url.netloc) != (original_url.scheme, original_url.netloc):
            raise RuntimeError("endpoint redirected to a different host")
        raw = response.read(MAX_RESPONSE_BYTES + 1)
        if len(raw) > MAX_RESPONSE_BYTES:
            raise RuntimeError("JSON response exceeds the size limit")
        server_date = response.headers.get("Date")
    finished = datetime.now(timezone.utc)
    finished_mono = time.monotonic_ns()
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise RuntimeError("endpoint returned invalid JSON") from exc
    return {
        "data": data,
        "server_date": server_date,
        "request_started_utc": started.isoformat(),
        "request_finished_utc": finished.isoformat(),
        "latency_ms": (finished_mono - started_mono) / 1_000_000,
    }


def _integer_metric(data, key):
    value = data.get(key)
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"invalid {key} metric")
    return value


def _mempool_metrics(data):
    if not isinstance(data, dict):
        raise ValueError("mempool response is not a JSON object")
    count = _integer_metric(data, "count")
    vsize = _integer_metric(data, "vsize")
    total_fee = data.get("total_fee")
    if isinstance(total_fee, bool) or not isinstance(total_fee, (int, float)):
        raise ValueError("invalid total_fee metric")
    if not math.isfinite(total_fee) or total_fee < 0:
        raise ValueError("invalid total_fee metric")
    return {"count": count, "vsize": vsize, "total_fee": total_fee}


def _skynet_metrics(data):
    if not isinstance(data, dict):
        raise ValueError("SkyNet response is not a JSON object")
    running = data.get("running")
    if not isinstance(running, bool):
        raise ValueError("invalid SkyNet running metric")
    return {
        "peers_registered": _integer_metric(data, "peers_registered"),
        "peers_active": _integer_metric(data, "peers_active"),
        "running": running,
    }


def _source_sample(fetcher, url, timeout, summarize):
    try:
        response = fetcher(url, timeout=timeout)
        record = summarize(response["data"])
        record.update({
            "ok": True,
            "server_date": response.get("server_date"),
            "request_started_utc": response.get("request_started_utc"),
            "request_finished_utc": response.get("request_finished_utc"),
            "latency_ms": response.get("latency_ms"),
        })
        return record
    except Exception as exc:
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}


def collect_observation(target, skynet_url=DEFAULT_SKYNET_URL, timeout=5, fetcher=None):
    """Fetch both sources concurrently; injected fetcher enables offline tests."""
    target = _normalize_target(target)
    if not math.isfinite(timeout) or timeout <= 0:
        raise ValueError("timeout must be positive and finite")
    skynet_url = validate_skynet_url(skynet_url)
    fetcher = fetcher or fetch_json

    started = datetime.now(timezone.utc)
    started_mono = time.monotonic_ns()
    with ThreadPoolExecutor(max_workers=2) as executor:
        mempool_future = executor.submit(
            _source_sample, fetcher, MEMPOOL_URL, timeout, _mempool_metrics
        )
        skynet_future = executor.submit(
            _source_sample, fetcher, skynet_url, timeout, _skynet_metrics
        )
        mempool = mempool_future.result()
        skynet = skynet_future.result()
    finished = datetime.now(timezone.utc)
    finished_mono = time.monotonic_ns()
    midpoint = started + (finished - started) / 2
    return {
        "target_utc": target.isoformat(),
        "sample_started_utc": started.isoformat(),
        "sample_finished_utc": finished.isoformat(),
        "sample_midpoint_utc": midpoint.isoformat(),
        "target_offset_ms": (midpoint - target).total_seconds() * 1000,
        "monotonic_started_ns": started_mono,
        "monotonic_finished_ns": finished_mono,
        "monotonic_duration_ms": (finished_mono - started_mono) / 1_000_000,
        "mempool": mempool,
        "skynet": skynet,
    }


def collect_window(target, window_seconds, interval_seconds, output, skynet_url, timeout):
    if not math.isfinite(window_seconds) or window_seconds <= 0:
        raise ValueError("window must be positive and finite")
    if not math.isfinite(interval_seconds) or interval_seconds <= 0:
        raise ValueError("interval must be positive and finite")
    if not math.isfinite(timeout) or timeout <= 0:
        raise ValueError("timeout must be positive and finite")
    target = _normalize_target(target)
    skynet_url = validate_skynet_url(skynet_url)
    start = target - timedelta(seconds=window_seconds)
    stop = target + timedelta(seconds=window_seconds)
    now = datetime.now(timezone.utc)
    if now > stop:
        raise ValueError("the requested observation window has already ended")

    count = 0
    with open(output, "a", encoding="utf-8") as observations:
        while True:
            now = datetime.now(timezone.utc)
            if now < start:
                time.sleep(min((start - now).total_seconds(), 1.0))
                continue
            row = collect_observation(target, skynet_url, timeout)
            observations.write(json.dumps(row, sort_keys=True) + "\n")
            observations.flush()
            print(json.dumps(row, sort_keys=True))
            count += 1
            now = datetime.now(timezone.utc)
            if now >= stop:
                break
            time.sleep(min(interval_seconds, (stop - now).total_seconds()))
    return count


def main(argv=None):
    parser = argparse.ArgumentParser(
        description=(
            "Record read-only Bitcoin mempool and local SkyNet observations "
            "around an explicit UTC 00:00:00. This does not test or prove "
            "physical temporal displacement."
        )
    )
    parser.add_argument(
        "--at", required=True, help="UTC midnight as ISO-8601, e.g. 2026-12-06T00:00:00Z"
    )
    parser.add_argument("--window-seconds", type=float, default=60)
    parser.add_argument("--interval-seconds", type=float, default=5)
    parser.add_argument("--timeout", type=float, default=5)
    parser.add_argument("--output", default="regal_midnight_observations.jsonl")
    parser.add_argument("--skynet-url", default=DEFAULT_SKYNET_URL)
    args = parser.parse_args(argv)

    try:
        target = parse_midnight_target(args.at)
        return 0 if collect_window(
            target,
            args.window_seconds,
            args.interval_seconds,
            args.output,
            args.skynet_url,
            args.timeout,
        ) else 1
    except (OSError, ValueError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    raise SystemExit(main())