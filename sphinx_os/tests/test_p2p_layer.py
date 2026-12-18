import asyncio
import importlib.util
import socket
import time
import threading
import unittest

from p2p_layer import (
    EREPR_EXTENSION,
    EREPR_MAX_HOPS,
    EREPR_MESSAGE_TTL,
    MAX_MESSAGE_SIZE,
    NODE_EREPR,
    NODE_EREPR_V2,
    PeerHandler,
    P2PNode,
    _parse_block_payload,
    _serialize_block_payload,
    decode_message,
    encode_message,
)
from p2p_transports import LocalPeerDiscovery


class EmptyChain:
    def getblockcount(self):
        return 0

    def getbestblockhash(self):
        return None

    def getblock(self, block_hash):
        return None


class BlockCaptureChain(EmptyChain):
    def __init__(self):
        self.submitted = None

    def submitblock(self, block):
        self.submitted = block
        return {"hash": "ab" * 32, "height": 1}, None


class RejectingChain(EmptyChain):
    def submitblock(self, block):
        return None, "invalid test block"


def unused_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class TestP2PWire(unittest.TestCase):
    def test_message_round_trip_and_size_limit(self):
        message = encode_message("ping", b"12345678")
        command, payload = decode_message(message)
        self.assertEqual((command, payload), ("ping", b"12345678"))

        oversized = (
            b"\x03\x46\x53\x47"
            + b"block".ljust(12, b"\x00")
            + (MAX_MESSAGE_SIZE + 1).to_bytes(4, "little")
        )
        with self.assertRaisesRegex(ValueError, "message too large"):
            decode_message(oversized)

    def test_mdns_discovery_accepts_valid_lan_peers(self):
        found = []
        discovery = LocalPeerDiscovery(
            b"local-node", 9433,
            lambda host, port, node_id: found.append((host, port, node_id)),
        )
        discovery._added_state = "Added"
        discovery._updated_state = "Updated"

        class Info:
            properties = {
                b"protocol": b"excal-p2p-v1",
                b"node_id": b"remote-node",
            }
            port = 9434

            def parsed_addresses(self):
                return ["192.168.1.25", "127.0.0.1"]

        class ZeroconfStub:
            @staticmethod
            def get_service_info(service_type, name, timeout):
                return Info()

        discovery._on_change(
            ZeroconfStub(), "_excal-p2p._tcp.local.", "remote._excal-p2p._tcp.local.",
            "Added",
        )
        self.assertEqual(found, [("192.168.1.25", 9434, "remote-node")])

    def test_full_block_body_is_parsed_and_sent_to_consensus_store(self):
        store = BlockCaptureChain()
        node = P2PNode(store, listen_host="127.0.0.1", listen_port=unused_port())
        header = bytes(range(80))
        tx = b"raw transaction"
        payload = header + len(tx).to_bytes(4, "little") + tx

        node._on_new_block("peer", payload)

        self.assertEqual(store.submitted["version"], int.from_bytes(header[:4], "little"))
        self.assertEqual(store.submitted["prev"], header[4:36].hex())
        self.assertEqual(store.submitted["txs"], [tx])

    def test_auxpow_block_body_round_trips_over_p2p_encoding(self):
        block = {
            "version": 1,
            "prev": b"\x01" * 32,
            "merkle": b"\x02" * 32,
            "time": 1_700_000_000,
            "bits": 0x207FFFFF,
            "nonce": 7,
            "txs": [b"coinbase transaction"],
            "auxpow": {
                "parent_header": b"\x03" * 80,
                "parent_coinbase": b"parent coinbase",
                "coinbase_branch": [b"\x04" * 32],
                "coinbase_index": 1,
            },
        }

        decoded = _parse_block_payload(_serialize_block_payload(block))

        self.assertEqual(decoded["version"], block["version"])
        self.assertEqual(decoded["prev"], block["prev"].hex())
        self.assertEqual(decoded["merkle"], block["merkle"].hex())
        self.assertEqual(decoded["txs"], block["txs"])
        self.assertEqual(decoded["auxpow"], block["auxpow"])

    def test_rejected_sync_block_clears_queued_batch(self):
        node = P2PNode(
            RejectingChain(), listen_host="127.0.0.1", listen_port=unused_port()
        )
        node.peers["peer"] = PeerHandler("peer", None, None, node)
        node._sync_queues["peer"] = [b"\x00" * 80]
        node._sync_more["peer"] = True
        tx = b"raw transaction"
        payload = b"\x00" * 80 + len(tx).to_bytes(4, "little") + tx

        node._on_new_block("peer", payload)

        self.assertNotIn("peer", node._sync_queues)
        self.assertNotIn("peer", node._sync_more)

    def test_getblocks_serves_headers_after_the_common_locator(self):
        import genesis_fork as gf

        gf.use_network("fork")
        genesis = gf.genesis_for("fork")
        genesis_header = gf.ser_header(
            genesis["version"], genesis["prev"], genesis["merkle"],
            genesis["time"], genesis["bits"], genesis["nonce"],
        )
        genesis_hash = gf.sha256d(genesis_header).hex()
        next_header = gf.ser_header(
            1, bytes.fromhex(genesis_hash), b"\x11" * 32,
            genesis["time"] + 1, genesis["bits"], 1,
        )
        next_hash = gf.sha256d(next_header).hex()

        class Chain:
            lock = threading.Lock()
            tip_height = 1
            by_height = {
                0: {
                    "height": 0, "hash": genesis_hash,
                    "version": genesis["version"], "prev": genesis["prev"],
                    "merkle": genesis["merkle"], "time": genesis["time"],
                    "bits": genesis["bits"], "nonce": genesis["nonce"],
                },
                1: {
                    "height": 1, "hash": next_hash, "version": 1,
                    "prev": bytes.fromhex(genesis_hash), "merkle": b"\x11" * 32,
                    "time": genesis["time"] + 1, "bits": genesis["bits"],
                    "nonce": 1,
                },
            }
            by_hash = {block["hash"]: block for block in by_height.values()}

            def getbestblockhash(self):
                return next_hash

            def getblock(self, block_hash):
                return self.by_hash.get(block_hash)

        sent = []

        class Peer:
            async def _send(self, command, payload):
                sent.append((command, payload))

        class Loop:
            def call_soon_threadsafe(self, callback):
                callback()

            @staticmethod
            def create_task(coroutine):
                return asyncio.run(coroutine)

        node = P2PNode(Chain(), listen_host="127.0.0.1", listen_port=unused_port())
        node._loop = Loop()
        node.peers["peer"] = Peer()

        node._send_headers_to("peer", [genesis_hash])

        self.assertEqual(len(sent), 1)
        command, payload = sent[0]
        self.assertEqual(command, "headers")
        self.assertEqual(int.from_bytes(payload[:4], "little"), 1)
        self.assertEqual(payload[4:], next_header)

    def test_erepr_accepts_legacy_and_v2_and_rejects_expired_v2(self):
        node = P2PNode(EmptyChain(), listen_host="127.0.0.1", listen_port=unused_port())
        peer = PeerHandler("peer", None, None, node)
        peer.score.services = NODE_EREPR | NODE_EREPR_V2

        v2_payload = node._new_erepr_payload()
        self.assertEqual(len(v2_payload), 52 + EREPR_EXTENSION.size)
        asyncio.run(peer._on_erepr(v2_payload))
        self.assertEqual(node.get_erepr_stats()["gossip_waves_received"], 1)

        legacy_payload = node._new_erepr_payload(extended=False)
        self.assertEqual(len(legacy_payload), 52)
        asyncio.run(peer._on_erepr(legacy_payload))
        self.assertEqual(node.get_erepr_stats()["gossip_waves_received"], 2)

        expired_payload = bytearray(node._new_erepr_payload())
        extension_offset = 52
        fields = list(EREPR_EXTENSION.unpack_from(expired_payload, extension_offset))
        fields[4] = int(time.time()) - EREPR_MESSAGE_TTL - 1
        EREPR_EXTENSION.pack_into(expired_payload, extension_offset, *fields)
        asyncio.run(peer._on_erepr(bytes(expired_payload)))
        self.assertEqual(node.get_erepr_stats()["gossip_waves_received"], 2)

    def test_erepr_relay_increments_hop_and_stops_at_limit(self):
        node = P2PNode(EmptyChain(), listen_host="127.0.0.1", listen_port=unused_port())
        source = PeerHandler("source", None, None, node)
        target = PeerHandler("target", None, None, node)
        source.score.services = NODE_EREPR | NODE_EREPR_V2
        target.score.services = NODE_EREPR | NODE_EREPR_V2
        node.peers = {"source": source, "target": target}
        sent = []
        node._send_erepr_to = lambda peer_id, payload: sent.append((peer_id, payload))

        payload = node._new_erepr_payload()
        resonance_id = payload[:32].hex()
        extension = EREPR_EXTENSION.unpack_from(payload, 52)
        node._on_erepr_resonance(
            "source", resonance_id, 1.0, 0.8,
            origin_node_id=extension[2], sequence=extension[3],
            issued_at=extension[4], hops=0,
        )
        self.assertEqual(len(sent), 1)
        self.assertEqual(sent[0][0], "target")
        relayed = EREPR_EXTENSION.unpack_from(sent[0][1], 52)
        self.assertEqual(relayed[2:5], extension[2:5])
        self.assertEqual(relayed[5], 1)

        second_payload = node._new_erepr_payload()
        second_extension = EREPR_EXTENSION.unpack_from(second_payload, 52)
        node._on_erepr_resonance(
            "source", second_payload[:32].hex(), 1.0, 0.8,
            origin_node_id=second_extension[2], sequence=second_extension[3],
            issued_at=second_extension[4], hops=EREPR_MAX_HOPS,
        )
        self.assertEqual(len(sent), 1)


class TestP2PHandshake(unittest.TestCase):
    def test_seed_and_inbound_peer_complete_handshake(self):
        first = P2PNode(
            EmptyChain(), listen_host="127.0.0.1", listen_port=unused_port(),
            enable_mdns=False,
        )
        second = P2PNode(
            EmptyChain(),
            seed_peers=[("127.0.0.1", first.listen_port)],
            listen_host="127.0.0.1",
            listen_port=unused_port(),
            enable_mdns=False,
        )
        try:
            first.start()
            second.seed_peers = [("127.0.0.1", first.listen_port)]
            second.start()
            deadline = time.time() + 5
            while time.time() < deadline:
                if (
                    first.get_peer_count()
                    and second.get_peer_count()
                    and all(peer.score.user_agent for peer in first.peers.values())
                    and all(peer.score.user_agent for peer in second.peers.values())
                    and first.get_erepr_stats()["gossip_waves_received"]
                    and second.get_erepr_stats()["gossip_waves_received"]
                ):
                    break
                time.sleep(0.05)
            self.assertEqual(first.get_peer_count(), 1)
            self.assertEqual(second.get_peer_count(), 1)
            self.assertTrue(next(iter(first.peers.values())).score.user_agent)
            self.assertTrue(next(iter(second.peers.values())).score.user_agent)
            self.assertTrue(first.get_erepr_stats()["gossip_waves_received"])
            self.assertTrue(second.get_erepr_stats()["gossip_waves_received"])
            self.assertTrue(
                next(iter(first.peers.values())).score.services & NODE_EREPR_V2
            )
        finally:
            second.stop()
            first.stop()

    def test_discovered_private_peer_connects_immediately(self):
        first = P2PNode(
            EmptyChain(), listen_host="127.0.0.1", listen_port=unused_port(),
            enable_mdns=False,
        )
        second = P2PNode(
            EmptyChain(), listen_host="127.0.0.1", listen_port=unused_port(),
            enable_mdns=False,
        )
        try:
            first.start()
            second.start()
            second.add_peer("127.0.0.1", first.listen_port, allow_private=True)
            deadline = time.time() + 5
            while time.time() < deadline and not second.get_peer_count():
                time.sleep(0.05)
            self.assertEqual(second.get_peer_count(), 1)
        finally:
            second.stop()
            first.stop()

    def test_peer_sync_downloads_and_applies_missing_block(self):
        import genesis_fork as gf

        gf.use_network("fork")
        genesis = gf.genesis_for("fork")
        genesis_header = gf.ser_header(
            genesis["version"], genesis["prev"], genesis["merkle"],
            genesis["time"], genesis["bits"], genesis["nonce"],
        )
        genesis_hash = gf.sha256d(genesis_header).hex()
        bits = 0x207FFFFF
        nonce = 0
        while True:
            next_header = gf.ser_header(
                1, bytes.fromhex(genesis_hash), b"\x11" * 32,
                genesis["time"] + 1, bits, nonce,
            )
            next_hash = gf.sha256d(next_header).hex()
            if int(next_hash, 16) <= gf.bits_to_target(bits):
                break
            nonce += 1
        genesis_record = {
            "height": 0, "hash": genesis_hash,
            "version": genesis["version"], "prev": genesis["prev"],
            "merkle": genesis["merkle"], "time": genesis["time"],
            "bits": genesis["bits"], "nonce": genesis["nonce"], "txs": [],
        }
        next_record = {
            "height": 1, "hash": next_hash, "version": 1,
            "prev": bytes.fromhex(genesis_hash), "merkle": b"\x11" * 32,
            "time": genesis["time"] + 1, "bits": bits, "nonce": nonce,
            "txs": ["01"],
        }

        class Chain:
            def __init__(self, blocks):
                self.lock = threading.Lock()
                self.by_height = {block["height"]: block for block in blocks}
                self.by_hash = {block["hash"]: block for block in blocks}
                self.tip_height = max(self.by_height)

            def getblockcount(self):
                return self.tip_height

            def getbestblockhash(self):
                return self.by_height[self.tip_height]["hash"]

            def getblockbyheight(self, height):
                return self.by_height.get(height)

            def getblock(self, block_hash):
                return self.by_hash.get(block_hash)

            def submitblock(self, block):
                if block["prev"] != self.getbestblockhash():
                    return None, "block does not extend current tip"
                record = {
                    **block,
                    "height": self.tip_height + 1,
                    "hash": gf.sha256d(gf.ser_header(
                        block["version"], bytes.fromhex(block["prev"]),
                        bytes.fromhex(block["merkle"]), block["time"],
                        block["bits"], block["nonce"],
                    )).hex(),
                }
                record["txs"] = [tx.hex() for tx in block["txs"]]
                self.by_height[record["height"]] = record
                self.by_hash[record["hash"]] = record
                self.tip_height = record["height"]
                return {"hash": record["hash"], "height": record["height"]}, None

        server = P2PNode(
            Chain([genesis_record, next_record]),
            listen_host="127.0.0.1", listen_port=unused_port(),
            enable_mdns=False,
        )
        client_chain = Chain([genesis_record])
        client = P2PNode(
            client_chain,
            listen_host="127.0.0.1", listen_port=unused_port(),
            enable_mdns=False,
        )
        try:
            server.start()
            client.start()
            client.add_peer("127.0.0.1", server.listen_port, allow_private=True)
            deadline = time.time() + 8
            while time.time() < deadline and client_chain.getblockcount() < 1:
                time.sleep(0.05)
            self.assertEqual(client_chain.getblockcount(), 1)
            self.assertEqual(client_chain.getbestblockhash(), next_hash)
        finally:
            client.stop()
            server.stop()

    @unittest.skipUnless(importlib.util.find_spec("aiortc"), "aiortc is not installed")
    def test_webrtc_data_channel_carries_p2p_messages(self):
        first = P2PNode(
            EmptyChain(), listen_host="127.0.0.1", listen_port=unused_port(),
            enable_mdns=False,
        )
        second = P2PNode(
            EmptyChain(),
            seed_peers=[("127.0.0.1", first.listen_port)],
            listen_host="127.0.0.1",
            listen_port=unused_port(),
            enable_mdns=False,
        )
        try:
            first.start()
            second.start()
            deadline = time.time() + 20
            while time.time() < deadline:
                peers = list(first.peers.values()) + list(second.peers.values())
                if len(peers) == 2 and all(
                    peer._rtc_channel and peer._rtc_channel.readyState == "open"
                    for peer in peers
                ):
                    break
                time.sleep(0.05)

            peers = list(first.peers.values()) + list(second.peers.values())
            self.assertEqual(len(peers), 2)
            self.assertTrue(all(
                peer._rtc_channel and peer._rtc_channel.readyState == "open"
                for peer in peers
            ))

            sender = next(iter(first.peers.values()))
            sender._pong_time = time.time()
            asyncio.run_coroutine_threadsafe(
                sender._send("ping", b"testping"), first._loop
            ).result(timeout=2)
            deadline = time.time() + 5
            while time.time() < deadline and sender.score.latency_count == 0:
                time.sleep(0.05)
            self.assertGreater(sender.score.latency_count, 0)
        finally:
            second.stop()
            first.stop()


if __name__ == "__main__":
    unittest.main()
