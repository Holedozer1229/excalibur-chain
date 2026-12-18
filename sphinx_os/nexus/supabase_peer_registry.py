"""Supabase-backed peer directory for the EXCAL bootstrap server."""
from datetime import datetime, timezone
import json
import urllib.error
import urllib.parse
import urllib.request


class SupabasePeerRegistry:
    """Persist bootstrap peer metadata through the Supabase PostgREST API."""

    def __init__(self, project_url, service_role_key, timeout=5, urlopen=None):
        parsed = urllib.parse.urlsplit(project_url)
        if (
            parsed.scheme != "https"
            or not parsed.netloc
            or parsed.path not in ("", "/")
            or parsed.query
            or parsed.fragment
            or parsed.username
            or parsed.password
        ):
            raise ValueError("Supabase project URL must be a base HTTPS URL")
        if not service_role_key:
            raise ValueError("Supabase service-role key is required")
        if timeout <= 0:
            raise ValueError("timeout must be positive")

        self._endpoint = project_url.rstrip("/") + "/rest/v1/excal_peer_registry"
        self._service_role_key = service_role_key
        self._timeout = timeout
        self._urlopen = urlopen or urllib.request.urlopen

    def _request(self, method, query="", payload=None, prefer=None):
        url = self._endpoint
        if query:
            url += "?" + query

        headers = {
            "apikey": self._service_role_key,
            "Authorization": "Bearer " + self._service_role_key,
            "Accept": "application/json",
        }
        data = None
        if payload is not None:
            data = json.dumps(payload).encode("utf-8")
            headers["Content-Type"] = "application/json"
        if prefer:
            headers["Prefer"] = prefer

        request = urllib.request.Request(
            url, data=data, headers=headers, method=method
        )
        try:
            with self._urlopen(request, timeout=self._timeout) as response:
                body = response.read()
                result = json.loads(body.decode("utf-8")) if body else None
                return result, response.headers
        except urllib.error.HTTPError as exc:
            raise RuntimeError(
                f"Supabase peer registry returned HTTP {exc.code} for {method}"
            ) from exc

    @staticmethod
    def _peer_from_row(row):
        peer = dict(row)
        last_seen = peer.get("last_seen")
        if isinstance(last_seen, str):
            timestamp = datetime.fromisoformat(
                last_seen.replace("Z", "+00:00")
            )
            if timestamp.tzinfo is None:
                timestamp = timestamp.replace(tzinfo=timezone.utc)
            peer["last_seen"] = timestamp.timestamp()
        return peer

    @staticmethod
    def _validate_peer(node_id, host, port):
        if not isinstance(node_id, str) or not node_id.strip() or len(node_id) > 128:
            raise ValueError("node_id must contain 1 to 128 characters")
        if not isinstance(host, str) or not host.strip() or len(host) > 253:
            raise ValueError("host must contain 1 to 253 characters")
        if any(character.isspace() for character in host) or "/" in host:
            raise ValueError("host must be an IP address or hostname")
        host = host.strip().strip("[]")
        if not host:
            raise ValueError("host must be an IP address or hostname")
        try:
            port = int(port)
        except (TypeError, ValueError) as exc:
            raise ValueError("port must be an integer from 1 to 65535") from exc
        if not 0 < port <= 65535:
            raise ValueError("port must be an integer from 1 to 65535")
        return node_id.strip(), host, port

    def get_peers(self, connected=None, limit=128):
        if not isinstance(limit, int) or not 1 <= limit <= 1000:
            raise ValueError("limit must be between 1 and 1000")
        query = urllib.parse.urlencode({
            "select": "node_id,host,port,services,user_agent,version,last_seen",
            "order": "last_seen.desc",
            "limit": str(limit),
        })
        rows, _headers = self._request("GET", query=query)
        if not isinstance(rows, list):
            raise RuntimeError("Supabase peer registry returned an invalid peer list")
        return [self._peer_from_row(row) for row in rows]

    def add_peer(self, node_id, host, port, services=0, user_agent="", version=0):
        node_id, host, port = self._validate_peer(node_id, host, port)
        row = {
            "node_id": node_id,
            "host": host,
            "port": port,
            "services": int(services),
            "user_agent": str(user_agent)[:256],
            "version": int(version),
            "last_seen": datetime.now(timezone.utc).isoformat(),
        }
        query = urllib.parse.urlencode({"on_conflict": "node_id"})
        result, _headers = self._request(
            "POST",
            query=query,
            payload=row,
            prefer="resolution=merge-duplicates,return=representation",
        )
        if not isinstance(result, list) or not result:
            raise RuntimeError("Supabase peer registry did not confirm peer registration")
        return self._peer_from_row(result[0])

    def prune_stale_peers(self, max_age=604800.0):
        if max_age <= 0:
            raise ValueError("max_age must be positive")
        cutoff = datetime.fromtimestamp(
            datetime.now(timezone.utc).timestamp() - max_age,
            timezone.utc,
        ).isoformat()
        query = urllib.parse.urlencode({"last_seen": "lt." + cutoff})
        _result, _headers = self._request(
            "DELETE", query=query, prefer="return=minimal"
        )
