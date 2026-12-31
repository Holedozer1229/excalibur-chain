"""Run from the project root with the pinned Mesh api.json and jsonschema."""
import hashlib
import json
from pathlib import Path
import sys
import threading

import jsonschema

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from excal_rosetta import Lab, server
from excal_selftest import api

raw = Path(sys.argv[1]).read_bytes()
if hashlib.sha256(raw).hexdigest() != "607baf08bc501e7e51df703e99b405ba59bf5eae78ff44ba34574f7db53add23":
    raise ValueError("Expected coinbase/mesh-specifications v1.4.13 api.json")
spec = json.loads(raw)
records = []


def record(path, request, status, response):
    post = spec["paths"][path]["post"]
    def validate(schema, value):
        ref = schema["content"]["application/json"]["schema"]
        jsonschema.Draft4Validator(dict(ref, components=spec["components"])).validate(value)
    if status == 200:
        validate(post["requestBody"], request)
    validate(post["responses"][str(status)], response)
    records.append(dict(path=path, status=status, request=request, response=response))


fixture = Lab()
with server(0, fixture) as http:
    thread = threading.Thread(target=http.serve_forever, daemon=True)
    thread.start()
    try:
        api(http.server_port, record, fixture)
    finally:
        http.shutdown()
        thread.join()
print("Schema matches", len(records), "responses and", sum(x["status"] == 200 for x in records),
      "successful request bodies across", len(set(x["path"] for x in records)), "paths")
if len(sys.argv) > 2:
    Path(sys.argv[2]).write_text(json.dumps(records, indent=2))
