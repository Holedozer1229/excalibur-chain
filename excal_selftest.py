"""Run only from the isolated executable mode. Never load an existing wallet."""
import json
import secrets
import sys
import tempfile
import threading
import types
from http.client import HTTPConnection
from unittest.mock import patch

import txpq
from trifold_lockbox import TrifoldKey
from excal_rosetta import (Lab, NET, HEIGHT, VALUE, FEE, CUR, account, amount,
                           ec, payment, public, server, tx)


def check(value, label):
    if not value:
        raise RuntimeError(label)
    print("PASS", label)


def native(lab):
    def validate(raw, lock, pairs=None, h=HEIGHT):
        state = {(lab.prev, 0): [(VALUE, lock, True, 0)]}
        return tx.validate_block_txs([lab.cb, raw], state, h, VALUE,
                                     spent_pairs=set() if pairs is None else pairs)

    check("immature" in validate(lab.spend, lab.source, h=1)[1], "immature reward rejected")
    point = ec.priv_to_pub(1)
    uncompressed = b"\x04"+b"".join(i.to_bytes(32, "big") for i in point)
    for form, lock in [("compressed", lab.source), ("uncompressed", tx.lock_pkh(tx.hash160(uncompressed))),
                       ("P2PK", tx.p2pk_script(public(1)))]:
        t = payment(lab.prev, lab.dest)
        sig = (tx.sign_input(t, 0, lock, 1) if form == "P2PK" else
               tx.sign_pkh_input(t, 0, lock, 1, compressed=form == "compressed"))
        t["vin"][0]["script"] = sig
        result = validate(tx.ser_tx(t), lock)
        check(result == (True, "ok", FEE), form+" native spend "+str(result))
        t["vout"][0]["value"] += 1
        invalid = validate(tx.ser_tx(t), lock)
        check(not invalid[0] and "input 0" in invalid[1], form+" altered payment rejected "+str(invalid))
    other = payment(lab.prev, lab.miner)
    other["vin"][0]["script"] = tx.sign_pkh_input(other, 0, lab.source, 1)
    result = tx.validate_block_txs([lab.cb, lab.spend, tx.ser_tx(other)], lab.initial,
                                    HEIGHT, VALUE, spent_pairs=set())
    check("missing UTXO" in result[1], "distinct double spend rejected")
    with tempfile.TemporaryDirectory() as tmp:
        key = TrifoldKey(secrets.token_bytes(32), 1, state_dir=tmp)
        lock = tx.lock_pqh_for_root(key.root)
        t = payment(lab.prev, lab.dest)
        witness = txpq.encode_witness(key.root, key.sign(tx.sighash_all(t, 0, lock)), 1)
        t["vin"][0]["script"] = witness
        raw = tx.ser_tx(t)
        pairs = set()
        check(validate(raw, lock, pairs)[0] and len(pairs) == 1, "Trifold native block transaction")
        check("spent leaf" in validate(raw, lock, pairs.copy())[1], "Trifold leaf replay rejected")
        t["vin"][0]["script"] = witness[:-1]+bytes([witness[-1]^1])
        scratch = set()
        result = validate(tx.ser_tx(t), lock, scratch)
        check("bad PQH signature" in result[1] and not scratch, "invalid Trifold rejected "+result[1])


def skynet():
    # Prevent the client's import-time vault initialization. Never start its threads.
    vault = types.ModuleType("sphinx_os.nexus.genesis_vault")
    vault.ensure_vault = lambda *_: "synthetic"
    vault.get_genesis_seed = lambda: "synthetic"
    with patch.dict(sys.modules, {vault.__name__: vault}):
        import skynet_client as client
        c = client.SkyNetClient(advertise_host="127.0.0.1", central_servers=["http://127.0.0.1"])
        a = dict(host="192.0.2.1", port=9433)
        b = dict(host="192.0.2.2", port=9433)
        with patch.object(client, "_http_json", side_effect=[dict(peers=[a, a]), None,
                                                             None, None, None, dict(peers=[a, b])]):
            check(len(c.fetch_peers()) == 1, "Skynet deduplicates peers")
            check(len(c.fetch_peers()) == 1, "Skynet retains cache during mock outage")
            check(len(c.fetch_peers()) == 2, "Skynet merges peers after mock recovery")


def api(port, record=None, fixture=None):
    def post(path, error=None, **body):
        if path != "/network/list":
            body.setdefault("network_identifier", NET)
        conn = HTTPConnection("127.0.0.1", port, timeout=10)
        try:
            conn.request("POST", path, json.dumps(body), {"Content-Type": "application/json"})
            response = conn.getresponse()
            data = json.loads(response.read())
        finally:
            conn.close()
        if record:
            record(path, body, response.status, data)
        if response.status != (500 if error else 200) or data.get("code") != error:
            raise RuntimeError((path, response.status, data))
        return data

    lab = Lab()
    check(post("/network/list")["network_identifiers"] == [NET], "fixture identity")
    post("/network/status", 2, network_identifier=dict(NET, network="mainnet"))
    post("/network/status", 2, network_identifier=dict(NET, network="testnet"))
    post("/network/options")
    tip = post("/network/status")["current_block_identifier"]
    first = post("/block", block_identifier=dict(index=0))["block"]
    last = post("/block", block_identifier=tip)["block"]
    check(last["parent_block_identifier"] == first["block_identifier"] == first["parent_block_identifier"],
          "parent and genesis")
    post("/block", 3, block_identifier=dict(tip, index=0))
    post("/block", 1, block_identifier=dict(index=True))
    item = last["transactions"][1]
    tid = item["transaction_identifier"]
    check(post("/block/transaction", block_identifier=tip, transaction_identifier=tid)["transaction"] == item,
          "transaction lookup")
    check(sum(int(op["amount"]["value"]) for op in item["operations"]) == -FEE, "fee accounted once")
    balances = {}
    for block in [first, last]:
        for transaction in block["transactions"]:
            for op in transaction["operations"]:
                addr = op["account"]["address"]
                balances[addr] = balances.get(addr, 0)+int(op["amount"]["value"])
        for addr, value in balances.items():
            got = post("/account/balance", block_identifier=block["block_identifier"],
                       account_identifier=dict(address=addr))
            check(got["balances"] == [amount(value)], "historical replay "+str(value))
    coins = post("/account/coins", account_identifier=account(lab.dest), include_mempool=False)["coins"]
    check(coins == [dict(coin_identifier=dict(identifier=tid["hash"]+":0"), amount=amount(VALUE-FEE))],
          "destination UTXO")
    check(not post("/mempool")["transaction_identifiers"], "confirmed transaction absent from pool")
    post("/mempool/transaction", 4, transaction_identifier=tid)
    if fixture:
        fixture.rollback()
        check(post("/mempool")["transaction_identifiers"] == [tid], "pending identifier")
        check(post("/mempool/transaction", transaction_identifier=tid)["transaction"] == item,
              "pending transaction lookup")
        post("/block", 3, block_identifier=tip)
        fixture.mine()
    def build(method, *args, **kwargs):
        return post("/construction/"+method, *args, **kwargs)
    pk = dict(curve_type="secp256k1", hex_bytes=public(1).hex())
    check(build("derive", public_key=pk)["account_identifier"] == account(lab.source), "derive PKH")
    options = build("preprocess", operations=lab.ops)["options"]
    build("preprocess", 5, operations=[])
    metadata = build("metadata", options=options)["metadata"]
    p = build("payloads", operations=lab.ops, metadata=metadata)
    unsigned = p["unsigned_transaction"]
    check(build("parse", transaction=unsigned, signed=False)["operations"] == lab.ops, "unsigned parse")
    payload = p["payloads"][0]
    sig = dict(signing_payload=payload, public_key=pk, signature_type="ecdsa",
               hex_bytes=ec.sign(1, bytes.fromhex(payload["hex_bytes"])).hex())
    build("combine", 6, unsigned_transaction=unsigned, signatures=[dict(sig, hex_bytes="00"*64)])
    signed = build("combine", unsigned_transaction=unsigned, signatures=[sig])["signed_transaction"]
    check(build("parse", transaction=signed, signed=True)["account_identifier_signers"] == [account(lab.source)],
          "signed parse")
    check(build("hash", signed_transaction=signed)["transaction_identifier"] == tid and
          signed == lab.spend.hex(), "native serialization and transaction ID")
    build("hash", 6, signed_transaction=signed+"00")
    build("submit", 7, signed_transaction=signed)
    check(post("/network/status")["current_block_identifier"] == tip, "submission disabled, tip unchanged")


def run():
    from excal_blocktest import run_blocks
    run_blocks(check)
    lab = Lab()
    native(lab)
    skynet()
    tip = lab.chain[-1]
    lab.rollback()
    tid = dict(hash=tx.txid_display(lab.spend))
    pending = lab.route("/mempool/transaction", dict(network_identifier=NET, transaction_identifier=tid))
    check(lab.views[-1] == lab.initial and pending["transaction"] == tip["transactions"][1], "fixture rollback")
    lab.mine()
    check(lab.chain[-1] == tip and not lab.pool, "fixture replay")
    with server(0, lab) as http:
        worker = threading.Thread(target=http.serve_forever, daemon=True)
        worker.start()
        try:
            api(http.server_port, fixture=lab)
        finally:
            http.shutdown()
            worker.join()
    print("Synthetic checks passed. E-08 remains NOT VERIFIED.")
    return 0
