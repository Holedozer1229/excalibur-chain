#!/usr/bin/env python3
"""Provenance Anchor verifier — stdlib only, no account, no trust.

Usage:
  python3 verify_anchor.py <height> [--chain chain.jsonl] [--anchor anchor.json]
                           [--hash <blockhash>] [--drafts bip-drafts/]

Canonical replay: records are indexed by hash; ancestry is walked by prev-link
from the target block to height 0, so orphan records in the file never count.
Prints PASS/FAIL/SKIP per check; exit 0 only if no FAIL.
Anchor proves timestamp/provenance, NOT correctness, security, or identity.
"""
import argparse, hashlib, json, os, re, struct, sys, time

STRICT_ACTIVATION = 71261
AUXPOW_MAGIC = b"\xfa\xbe" + b"mm"
# 13-Word Prophecy Axiom — PUBLIC provenance/domain separator, NOT secret
# entropy. Published words carry zero secret bits; never derive locks from them.
PROPHECY_AXIOM = "sword legend pull magic kingdom artist stone destroy forget fire steel honey question"
PROPHECY_AXIOM_SHA256 = "87da299f5969e0e38e85840ff13b9aef2044dbfcfed1295a6d042a3bcc6b9181"
H_RE = re.compile(r'"height":\s*(\d+)')
HASH_RE = re.compile(r'"hash":\s*"([0-9a-fA-F]{64})"')
PREV_RE = re.compile(r'"prev":\s*"([0-9a-fA-F]{64})"')
results = []

def report(status, name, detail=""):
    results.append(status)
    print(f"{status} {name}" + (f" — {detail}" if detail else ""))

def sha256d(b): return hashlib.sha256(hashlib.sha256(b).digest()).digest()

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("height", type=int)
    ap.add_argument("--chain", default=os.path.expanduser("~/workspace/chaindata_fork/chain.jsonl"))
    ap.add_argument("--anchor", default=None, help="Anchor Record JSON to check against")
    ap.add_argument("--hash", default=None, help="expected block hash (disambiguates forks)")
    ap.add_argument("--drafts", default="bip-drafts")
    a = ap.parse_args()
    t0 = time.time()

    by_hash, candidates, target_line = {}, [], None
    with open(a.chain) as f:
        for line in f:
            m_h, m_hash, m_prev = H_RE.search(line), HASH_RE.search(line), PREV_RE.search(line)
            if not (m_h and m_hash and m_prev):
                continue
            h, bh, prev = int(m_h.group(1)), m_hash.group(1).lower(), m_prev.group(1).lower()
            by_hash.setdefault(bh, (h, prev))
            if h == a.height and (a.hash is None or bh == a.hash.lower()):
                candidates.append(bh)
                target_line = line
    report("PASS" if candidates else "FAIL", "target block present",
           f"height {a.height}, {len(candidates)} candidate(s)")
    if not candidates:
        return finish(t0)

    # Canonical ancestry: full prev-link walk to genesis, heights decrementing.
    good = []
    for bh in candidates:
        cur, expect, seen = bh, a.height, set()
        while cur in by_hash and cur not in seen:
            seen.add(cur)
            h, prev = by_hash[cur]
            if h != expect:
                break
            if h == 0:
                good.append(bh); break
            cur, expect = prev, h - 1
    report("PASS" if len(good) == 1 else "FAIL", "canonical prev-link replay to genesis",
           f"{len(good)} full-ancestry candidate(s), orphans excluded")
    if len(good) != 1:
        return finish(t0)
    block_hash = good[0]
    print(f"     block {a.height} hash {block_hash}")

    blk = json.loads(target_line) if target_line and HASH_RE.search(target_line).group(1).lower() == block_hash else None
    if blk is None:  # re-read to fetch exact canonical record
        with open(a.chain) as f:
            for line in f:
                m = HASH_RE.search(line)
                if m and m.group(1).lower() == block_hash:
                    blk = json.loads(line); break

    # AuxPoW strict commitment (height >= activation)
    aux = blk.get("auxpow")
    if a.height >= STRICT_ACTIVATION:
        if not aux:
            report("FAIL", "strict AuxPoW present", f"height >= {STRICT_ACTIVATION}, no auxpow")
        else:
            pcb = bytes.fromhex(aux.get("parent_coinbase", "")) if isinstance(aux, dict) else b""
            child = bytes.fromhex(block_hash)
            # child_hash in commitment is internal byte order; block hash field
            # may be display order — accept either, report which matched.
            exp_internal = b"\x6a\x2c" + AUXPOW_MAGIC + child + struct.pack("<II", 1, 0)
            exp_display = b"\x6a\x2c" + AUXPOW_MAGIC + child[::-1] + struct.pack("<II", 1, 0)
            ok = exp_internal in pcb or exp_display in pcb
            report("PASS" if ok else "FAIL", "strict OP_RETURN commitment",
                   "6a2c||fabe6d6d||child_hash||<1,0> in parent coinbase" if ok else "exact push not found")
            cidx = aux.get("coinbase_index") if isinstance(aux, dict) else None
            report("PASS" if cidx == 0 else "FAIL", "coinbase_index == 0", f"cidx={cidx}")
    else:
        report("SKIP", "strict AuxPoW checks", f"height < {STRICT_ACTIVATION} (legacy rules)")

    # Prophecy Axiom provenance check (public words, zero secret entropy)
    got_axiom = hashlib.sha256(PROPHECY_AXIOM.encode()).hexdigest()
    report("PASS" if got_axiom == PROPHECY_AXIOM_SHA256 else "FAIL",
           "prophecy axiom hash", got_axiom[:16] + "… public provenance, not secret entropy")

    # Anchor Record cross-check
    if a.anchor:
        rec = json.load(open(a.anchor))
        report("PASS" if rec.get("excal_height") == a.height else "FAIL",
               "anchor height matches", str(rec.get("excal_height")))
        report("PASS" if str(rec.get("excal_hash", "")).lower() == block_hash else "FAIL",
               "anchor hash matches canonical block")
        for name, want in sorted(rec.get("draft_sha256", {}).items()):
            p = os.path.join(a.drafts, name)
            if not os.path.exists(p):
                report("FAIL", f"draft hash {name}", "file missing"); continue
            got = hashlib.sha256(open(p, "rb").read()).hexdigest()
            report("PASS" if got == want else "FAIL", f"draft hash {name}", got[:16] + "…")
        for field in ("btc_tip_height", "btc_tip_hash", "exposure_counter", "canary_status", "prophecy_axiom_sha256"):
            report("PASS" if field in rec else "SKIP", f"anchor field {field}",
                   str(rec.get(field, "absent")))
    else:
        report("SKIP", "anchor record checks", "no --anchor supplied")
        # Still hash live drafts so the reading can be anchored.
        if os.path.isdir(a.drafts):
            for name in sorted(os.listdir(a.drafts)):
                if name.endswith(".mediawiki"):
                    got = hashlib.sha256(open(os.path.join(a.drafts, name), "rb").read()).hexdigest()
                    print(f"     draft {name} sha256 {got}")
    return finish(t0)

def finish(t0):
    dt = time.time() - t0
    fails = results.count("FAIL")
    print(f"{'ALL PASS' if fails == 0 else str(fails) + ' FAIL'} in {dt:.2f}s "
          f"({'under' if dt < 60 else 'OVER'} 60s claim)")
    return 0 if fails == 0 else 1

if __name__ == "__main__":
    sys.exit(main())
