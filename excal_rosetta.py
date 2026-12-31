"""Isolated Rosetta 1.4.13 fixture. No production RPC or wallet interface."""
import hashlib
import json
import struct
from http.server import BaseHTTPRequestHandler, HTTPServer

import txscript as tx
import secp256k1 as ec

NET = dict(blockchain="excal", network="synthetic")
CUR = dict(symbol="TEXCAL", decimals=8)
HEIGHT = 60001  # native validator context only, not a claimed tip
VALUE = 100000000
FEE = 1234
ERRORS = [dict(code=i, message=m, retriable=False) for i, m in enumerate((
    "invalid request", "unknown network", "block unavailable", "transaction unavailable",
    "unsupported operation", "invalid transaction or signature", "synthetic submission disabled",
    "internal fixture error"), 1)]


class Reject(Exception):
    pass


def require(condition, code=1):
    if not condition:
        raise Reject(code)


def amount(n):
    return dict(value=str(n), currency=CUR)


def account(script):
    return dict(address="script:" + script.hex())


def payment(prev, lock, value=VALUE-FEE):
    return dict(version=1, locktime=0,
                vin=[dict(prev=prev, idx=0, script=b"", seq=0xffffffff)],
                vout=[dict(value=value, script=lock)])


def reward(index, lock, value):
    t = payment(bytes(32), lock, value)
    t["vin"][0].update(idx=0xffffffff, script=bytes([2, index, 0]))
    return tx.ser_tx(t)


def public(key):
    return ec.compress(ec.priv_to_pub(key))


def operations(source, dest, raw=None, mint=False):
    rows = [(dest, VALUE)] if mint else [(source, -VALUE), (dest, VALUE-FEE)]
    result = []
    for i, (script, value) in enumerate(rows):
        op = dict(operation_identifier=dict(index=i), account=account(script),
                  type="coinbase" if mint else "transfer", amount=amount(value))
        if i:
            op["related_operations"] = [dict(index=0)]
        if raw:
            op["status"] = "success"
        result.append(op)
    return result


def pubkey(key):
    require(key["curve_type"] == "secp256k1", 5)
    pk = bytes.fromhex(key["hex_bytes"])
    require(len(pk) == 33 and pk[0] in (2, 3) and pk.hex() == key["hex_bytes"])
    require(ec.compress(ec.decompress(pk)) == pk)
    return pk


class Lab:
    def __init__(self):
        self.source, self.dest, self.miner = [tx.lock_pkh_for_pubkey(public(i)) for i in (1, 2, 3)]
        self.ops = operations(self.source, self.dest)
        self.funding = reward(0, self.source, VALUE)
        self.prev = tx.txid_internal(self.funding)
        self.initial = {}
        tx.apply_block_txs([self.funding], self.initial, 0)
        self.plan = payment(self.prev, self.dest)
        self.unsigned = tx.ser_tx(self.plan).hex()
        self.payload = dict(account_identifier=account(self.source), signature_type="ecdsa",
                            hex_bytes=tx.sighash_all(self.plan, 0, self.source).hex())
        self.meta = dict(prevout=self.prev[::-1].hex()+":0", fee=str(FEE), fixture="synthetic")
        self.chain = []
        self.views = []
        self.pool = {}
        self.append([self.funding], VALUE)
        signed = tx.parse_tx(bytes.fromhex(self.unsigned))
        signed["vin"][0]["script"] = tx.sign_pkh_input(signed, 0, self.source, 1)
        self.spend = tx.ser_tx(signed)
        self.cb = reward(1, self.miner, VALUE+FEE)
        self.mine()

    def mine(self):
        self.append([self.cb, self.spend], VALUE)
        self.pool.clear()

    def append(self, raws, subsidy):
        index = len(self.chain)
        before = self.views[-1] if index else {}
        ok, reason, fees = tx.validate_block_txs(raws, before, HEIGHT+index, subsidy, spent_pairs=set())
        if not ok:
            raise ValueError(reason)
        view = {k: list(v) for k, v in before.items()}
        tx.apply_block_txs(raws, view, HEIGHT+index if index else 0)
        parent = self.chain[-1]["block_identifier"] if index else None
        digest = hashlib.sha256(b"EXCAL-FIXTURE"+json.dumps(parent).encode()+b"".join(raws)).hexdigest()
        ident = dict(index=index, hash=digest)
        items = [self.describe(r, before, i == 0) for i, r in enumerate(raws)]
        self.chain.append(dict(block_identifier=ident, parent_block_identifier=parent or ident,
                               timestamp=1700000000000+60000*index, transactions=items))
        self.views.append(view)

    def rollback(self):
        require(len(self.chain) == 2)
        self.chain.pop()
        self.views.pop()
        self.pool[tx.txid_display(self.spend)] = self.describe(self.spend, self.initial, False)

    @staticmethod
    def describe(raw, before, mint):
        t = tx.parse_tx(raw)
        tid = tx.txid_display(raw)
        ops = []
        for v in ([] if mint else t["vin"]):
            value, lock, _, _ = before[v["prev"], v["idx"]][0]
            ops.append((lock, -value, v["prev"][::-1].hex()+":"+str(v["idx"])))
        for i, out in enumerate(t["vout"]):
            ops.append((out["script"], out["value"], tid+":"+str(i)))
        rows = []
        for i, (lock, n, coin) in enumerate(ops):
            item = dict(operation_identifier=dict(index=i), account=account(lock), status="success",
                        type="coinbase" if mint else "transfer", amount=amount(n),
                        coin_change=dict(coin_identifier=dict(identifier=coin),
                                         coin_action="coin_spent" if n < 0 else "coin_created"))
            if not mint and n > 0:
                item["related_operations"] = [dict(index=0)]
            rows.append(item)
        return dict(transaction_identifier=dict(hash=tid), operations=rows)

    def signed(self, value):
        raw = bytes.fromhex(value)
        require(raw.hex() == value and len(raw) == len(self.unsigned)//2+98, 6)
        t = tx.parse_tx(raw)
        require(tx.ser_tx(t) == raw and len(t["vin"]) == 1, 6)
        t["vin"][0]["script"] = b""
        require(tx.ser_tx(t).hex() == self.unsigned, 6)
        require(tx.validate_tx(raw, self.initial, HEIGHT+1, spent_pairs=set())[0], 6)
        return raw

    def construct(self, method, r):
        if method == "submit":
            raise Reject(7)
        if method == "derive":
            return dict(account_identifier=account(tx.lock_pkh_for_pubkey(pubkey(r["public_key"]))))
        if method in ("preprocess", "payloads"):
            require(r["operations"] == self.ops and not r.get("max_fee") and "suggested_fee_multiplier" not in r, 5)
            if method == "preprocess":
                return dict(options=self.meta, required_public_keys=[account(self.source)])
            require(r["metadata"] == self.meta)
            if r.get("public_keys"):
                require(len(r["public_keys"]) == 1 and pubkey(r["public_keys"][0]) == public(1))
            return dict(unsigned_transaction=self.unsigned, payloads=[self.payload])
        if method == "metadata":
            require(r["options"] == self.meta)
            return dict(metadata=self.meta, suggested_fee=[amount(FEE)])
        if method == "combine":
            require(r["unsigned_transaction"] == self.unsigned and len(r["signatures"]) == 1)
            sig = r["signatures"][0]
            require(sig["signing_payload"] == self.payload and sig["signature_type"] == "ecdsa", 6)
            pk = pubkey(sig["public_key"])
            signature = bytes.fromhex(sig["hex_bytes"])
            require(pk == public(1) and len(signature) == 64, 6)
            t = tx.parse_tx(bytes.fromhex(self.unsigned))
            t["vin"][0]["script"] = pk + signature + bytes([tx.SIGHASH_ALL])
            return dict(signed_transaction=self.signed(tx.ser_tx(t).hex()).hex())
        if method == "parse":
            require(type(r["signed"]) is bool)
            if r["signed"]:
                self.signed(r["transaction"])
            else:
                require(r["transaction"] == self.unsigned)
            return dict(operations=self.ops, account_identifier_signers=[account(self.source)] if r["signed"] else [])
        if method == "hash":
            return dict(transaction_identifier=dict(hash=tx.txid_display(self.signed(r["signed_transaction"]))))
        raise Reject(5)

    def route(self, path, r):
        require(isinstance(r, dict))
        if path == "/network/list":
            return dict(network_identifiers=[NET])
        require(r.get("network_identifier") == NET, 2)
        tip = self.chain[-1]
        if path == "/network/status":
            return dict(current_block_identifier=tip["block_identifier"], current_block_timestamp=tip["timestamp"],
                        genesis_block_identifier=self.chain[0]["block_identifier"], peers=[])
        if path == "/network/options":
            return dict(version=dict(rosetta_version="1.4.13", node_version="excal-synthetic-1"),
                        allow=dict(operation_types=["coinbase", "transfer"], errors=ERRORS,
                                   operation_statuses=[dict(status="success", successful=True)],
                                   historical_balance_lookup=True, call_methods=[], balance_exemptions=[],
                                   mempool_coins=False))
        if path.startswith("/construction/"):
            return self.construct(path[len("/construction/"):], r)
        if path == "/mempool":
            return dict(transaction_identifiers=[dict(hash=k) for k in self.pool])
        if path == "/mempool/transaction":
            key = r["transaction_identifier"]["hash"]
            require(key in self.pool, 4)
            return dict(transaction=self.pool[key])
        if path in ("/block", "/block/transaction"):
            require("block_identifier" in r)
        query = r.get("block_identifier", {})
        require(isinstance(query, dict) and set(query) <= {"index", "hash"})
        if "index" in query:
            require(type(query["index"]) is int and query["index"] >= 0)
        block = next((b for b in reversed(self.chain) if query.items() <= b["block_identifier"].items()), None)
        require(block, 3)
        ident = block["block_identifier"]
        if path == "/block":
            return dict(block=block)
        if path == "/block/transaction":
            require(query == ident)
            for item in block["transactions"]:
                if r["transaction_identifier"] == item["transaction_identifier"]:
                    return dict(transaction=item)
            raise Reject(4)
        if path in ("/account/balance", "/account/coins"):
            require(not r.get("currencies") or r["currencies"] == [CUR])
            if path.endswith("coins"):
                require(r["include_mempool"] is False and not query, 5)
            a = r["account_identifier"]
            require(a in [account(x) for x in (self.source, self.dest, self.miner)], 5)
            coins, total = [], 0
            for (tid, idx), entries in self.views[ident["index"]].items():
                for n, lock, _, _ in entries:
                    if account(lock) == a:
                        total += n
                        coins.append(dict(coin_identifier=dict(identifier=tid[::-1].hex()+":"+str(idx)), amount=amount(n)))
            if path.endswith("coins"):
                return dict(block_identifier=ident, coins=coins)
            return dict(block_identifier=ident, balances=[amount(total)])
        raise Reject(5)


def server(port, fixture=None):
    lab = fixture or Lab()

    class Handler(BaseHTTPRequestHandler):
        timeout = 5

        def log_message(self, *args):
            pass

        def do_POST(self):
            status = 500
            try:
                n = int(self.headers["Content-Length"])
                require(0 < n <= 65536 and not self.headers.get("Transfer-Encoding"))
                data = lab.route(self.path, json.loads(self.rfile.read(n)))
                status = 200
            except Reject as exc:
                data = ERRORS[exc.args[0]-1]
            except (KeyError, ValueError, TypeError, IndexError, RecursionError, struct.error):
                data = ERRORS[0]
            except Exception:
                data = ERRORS[-1]
            body = json.dumps(data).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    return HTTPServer(("127.0.0.1", port), Handler)


def main(args):
    if args == ["--rosetta-selftest"]:
        from excal_selftest import run
        return run()
    if args == ["--rosetta-synthetic"]:
        with server(18087) as http:
            print("EXCAL synthetic fixture on 127.0.0.1:18087", flush=True)
            http.serve_forever()
    return 2
